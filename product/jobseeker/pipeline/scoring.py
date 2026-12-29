"""Judging a listing against one person's search.

The rule that shapes everything here: **the question is not "could they do
this job" but "is this better than what they have".** For somebody already in
work, a perfect trade match at their current salary is worth nothing, and a
scorer that does not know their salary cannot tell the difference.

The original's rubric was written in prose about one man - in work on £30,000,
Aberdeen neutral, penalise chartered roles. All of that is now derived from
the profile, so the same code scores a Sheffield fitter and a Bristol lab
technician correctly without either of them editing a prompt.

Two guards sit in front of the AI, because an AI call costs money and quota:

  - a deterministic pay floor, which rejects only listings that STATE their
    pay and state it too low - and only for somebody who asked for a strict
    floor (pay_rule "strict"); otherwise pay is weighed, and estimated where
    the advert is silent, by the model
  - batching, so one call covers a dozen listings rather than one

The AI itself is injected as a callable. That keeps the network out of the
tests and lets the caller decide about retries, rate limits and which model.
"""

from __future__ import annotations

import json

from .. import settings
from . import rank as ranking

BATCH_SIZE = 15
# The most listings one run sends to the model. The free tier allows a few
# hundred calls a day and three full sweeps share them with letter-writing,
# so a run that tried to score 343 listings in batches of 12 was spending a
# day's allowance on one search. Whatever is left over is not marked seen,
# so the next run picks it up if it is still fresh. SCORING_TOP_N overrides.
MAX_SCORED_PER_RUN = 60
# How much of each advert the model reads. Most are cut to 500 characters by
# the board anyway; this is for the ones read in full (harvest.reader), where
# the shift pattern, the travel and the digs are well past the first 900.
ADVERT_CHARS = 2500


def top_n() -> int:
    return max(1, settings.number("SCORING_TOP_N", MAX_SCORED_PER_RUN))
# Two batches in a row failing means the model is refusing, not blinking.
# Carrying on only spends more of the allowance on refusals.
STOP_AFTER_FAILURES = 2
DEFAULT_THRESHOLD = 70


def stated_pay(listing) -> tuple[float | None, str | None]:
    """(amount, unit) from a listing's salary fields, or (None, None).

    Units are guessed from the size of the number, because the boards do not
    say which they mean and the same field carries all three. The case that
    makes this necessary is real: £30.81 is an hourly rate, and read as a
    salary it is thirty-one pounds a year - the best-paid thing in the queue,
    thrown out as the worst.
    """
    values = [v for v in (getattr(listing, "salary_max", None),
                          getattr(listing, "salary_min", None))
              if isinstance(v, (int, float)) and v > 0]
    if not values:
        return None, None

    # The top of an advertised range, so a listing is only rejected when even
    # its best case is too little.
    amount = float(max(values))

    # 100 rather than 200, because the hour/day band genuinely overlaps and
    # the two readings are not equally likely. A day rate of £120 is common
    # and poor; an hourly rate of £120 would be a quarter of a million a year
    # and does not exist in these trades. Guessing "hour" up there would pass
    # every bad day rate in the market.
    if amount < 100:
        return amount, "hour"
    if amount <= 2000:
        return amount, "day"
    return amount, "year"


def strict(profile) -> bool:
    """The pay figure as a cut-off (the old way) rather than a target."""
    return getattr(profile, "pay_rule", "prefer") == "strict"


def pays_enough(listing, profile) -> bool:
    """False only when a listing STATES its pay and that pay is too low.

    Silence has to pass. Most adverts never print a figure, the whole contract
    market quotes on application, and a filter treating "unstated" as "too
    little" would delete the best-paid half of the market to save a few AI
    calls.
    """
    amount, unit = stated_pay(listing)
    if amount is None:
        return True

    hourly = profile.min_rate_hourly
    annual = profile.min_salary_annual
    if unit == "hour":
        return amount >= hourly if hourly else True
    if unit == "day":
        return amount >= hourly * 8 if hourly else True
    return amount >= annual if annual else True


def score_guide(profile) -> str:
    """The rubric, written from this person's actual position."""
    lines = []

    if profile.situation == "employed" and profile.current_salary:
        earn = f"GBP {profile.current_salary:,}"
        lines.append(
            f"They are IN WORK on {earn} a year, so the question is not "
            f"'could they do this' but 'is this better than what they have'.")
        top = (f"85+  clearly better paid than {earn}")
    else:
        lines.append(
            "They are looking for work, so a solid match in their trade at or "
            "above their floor is a good result.")
        top = ("85+  the work they asked for, under whatever title, at or "
               "above their floor")

    wants = []
    if profile.wants_travel:
        wants.append("states overseas travel, field service abroad, client "
                     "sites in other countries, or a rotational pattern")
    if profile.wants_contract:
        wants.append("is contract, day rate, or a shift pattern they said "
                     "they want")
    if wants:
        top += ", AND/OR " + ", or ".join(wants)
    lines.append(top + ".")

    lines.append(
        "Read pay in whatever unit the advert uses - GBP 30 an hour is roughly "
        "GBP 60,000 a year, not GBP 30. Day rates and shift allowances count.")
    if profile.situation == "employed" and profile.current_salary:
        lines.append("70-84 a clear step up in pay or responsibility in "
                     "their trade.")
        lines.append("40-69 partial match, or a step up they could not "
                     "obviously make.")
    else:
        # Somebody out of work wants a job they can start, not a step up:
        # under the old bands a plain shop or restaurant job could never
        # reach 70 for the person who asked for exactly that.
        lines.append("Judge the WORK an advert describes, not its exact "
                     "title: a 'team member', 'crew', 'colleague' or "
                     "'customer assistant' advert can be the job they asked "
                     "for under another name.")
        lines.append("70-84 the same kind of work they asked for under a "
                     "different title, or the second-choice work from their "
                     "own history, that they could start now.")
        lines.append("40-69 related work they could do but did not ask for.")

    floor = []
    if profile.min_salary_annual:
        floor.append(f"GBP {profile.min_salary_annual:,} a year")
    if profile.min_rate_hourly:
        floor.append(f"GBP {profile.min_rate_hourly} an hour")
    if strict(profile):
        lines.append(
            "<40  pays below " + (" or ".join(floor) if floor else "their floor")
            + " however well the trade fits, or is the wrong field entirely.")
    else:
        # Pay as a preference (2 December): a good job a little under the
        # figure is still worth a letter, and most adverts never say.
        target = (" or ".join(floor) + " (a target, not a cut-off)") if floor \
            else "no figure given: judge against the usual rate for this work"
        lines.append(
            f"PAY. Their target: {target}. If the advert states pay, compare "
            "it. If it does not, ESTIMATE what this job usually pays in that "
            "area from the title, seniority, sector and location, and return "
            "it as pay_estimate (GBP a year). Clearly better paid: add up to "
            "10. About the same: no change. Clearly below: take off 10 to 25. "
            "Never score a job below 40 for pay alone.")
        lines.append("<40  the wrong field entirely, or work they said they "
                     "do not want.")

    if profile.level:
        lines.append(
            "Their career level is given above. A job pitched well below it "
            "(trainee, apprentice) or well above it (director) loses 10 to 20.")
    if profile.work_style:
        lines.append(
            "They said how they want to work (remote, hybrid or on-site). An "
            "advert offering that: add 5. One plainly the other way: take off 10.")
    if profile.look_for or profile.sectors:
        lines.append("Things they would like, and industries they prefer, are "
                     "a bonus of up to 10, never a requirement.")
    if profile.avoid:
        lines.append("An advert that is mainly something they said they do "
                     "not want scores below 40.")

    # Their own patch is neutral, not a bonus. They already live there; a
    # local job is not better for being local, and rewarding it quietly
    # buries the better-paid one an hour away.
    if profile.locations:
        where = ", ".join(profile.locations)
        lines.append(
            f"{where} are NEUTRAL - not a bonus and not a penalty. They live "
            "and work there already. Do not reward a listing for being local.")

    if profile.wants_travel and profile.locations:
        lines.append(
            f"FAR AWAY. A job more than {profile.radius_miles} miles from "
            f"{where} is only any use if the work itself travels, or they are "
            "put up: field service, several sites, offshore, a rotation, or "
            "digs or lodging paid. One fixed site far away with none of that "
            "in the advert scores below 40, permanent or contract, however "
            "well the trade fits. One far-off region they would have to live "
            "in loses 15.")

    if profile.exclude_titles:
        lines.append("They have ruled out: " + ", ".join(profile.exclude_titles) + ".")

    lines.append(
        "Do NOT penalise senior, lead or principal titles in their trade - "
        "those are a step up, which is the point.")

    return "\n".join(lines)


def _how_far(listing) -> str:
    miles = getattr(listing, "distance_miles", None)
    return f" (about {miles} miles from home)" if miles is not None else ""


def build_prompt(batch, profile) -> str:
    listings = "\n\n".join(
        f"--- LISTING {i} ---\n"
        f"Title: {l.title}\n"
        f"Company: {l.company}\n"
        f"Location: {l.location}{_how_far(l)}\n"
        f"Salary: {l.salary_min}-{l.salary_max}\n"
        f"Description: {(l.description or '')[:ADVERT_CHARS]}"
        for i, l in enumerate(batch))

    return (
        f"Screen these {len(batch)} job listings for the candidate. Respond "
        "ONLY with a JSON array, one object per listing, in the same order: "
        '[{"listing": <index>, "score": <0-100>, "reason": "<one short sentence>", '
        '"pay_estimate": <GBP a year, 0 if not needed>}]\n\n'
        f"CANDIDATE:\n{profile.prompt_block()}\n\n"
        f"SCORE GUIDE.\n{score_guide(profile)}\n\n"
        f"{listings}")


def parse_scores(raw, batch_size: int) -> dict:
    """{index: (score, reason)} from whatever the model actually returned.

    Models return a bare array, an object wrapping one, or a lone object.
    Anything unparseable is dropped rather than guessed at: a listing with no
    score stays unscored and gets another go, which is cheaper than acting on
    a number nobody produced.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}

    if isinstance(raw, dict):
        raw = raw.get("results") or raw.get("listings") or [raw]
    if not isinstance(raw, list):
        return {}

    out = {}
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        index = entry.get("listing", entry.get("index", i))
        try:
            index = int(index)
            score = max(0, min(100, int(float(entry.get("score", 0)))))
        except (TypeError, ValueError):
            continue
        if 0 <= index < batch_size:
            reason = str(entry.get("reason", ""))[:300]
            # The model's guess at the pay, where the advert gave none. Shown
            # with the reason, as a guess, never as a stated figure.
            try:
                guess = int(float(entry.get("pay_estimate") or 0))
            except (TypeError, ValueError):
                guess = 0
            if 5000 <= guess <= 500000 and "est" not in reason.lower():
                reason = (reason + f" (pay est. £{round(guess / 1000)}k)").strip()
            out[index] = (score, reason)
    return out


def score(listings, profile, ai, *, threshold: int = DEFAULT_THRESHOLD,
          batch_size: int = BATCH_SIZE, on_batch=None, embed=None,
          read=None, limit: int | None = None) -> dict:
    """Score every listing. Returns {"passed": [...], "rejected": [...]}.

    `ai` is any callable taking a prompt and returning the model's text. Kept
    injectable so tests never touch the network and the caller owns retries
    and rate limiting.

    Each returned listing carries `.score` and `.score_reason`, so a user can
    always be told why something did or did not reach them.

    `on_batch(done, total)` is called after each batch comes back. This is by
    far the slowest part of a run - a free-tier model answers one batch at a
    time with seconds between calls - so it is the part a person watching most
    needs to see moving. Optional, and the scheduled sweep passes nothing.

    `read(listing)` is called on each listing the model is about to judge -
    after the cut, so only on those - to fill in the rest of a shortened
    advert. A reason in return drops the listing, with no score, because
    nobody judged it. See harvest.reader.

    `limit` is how many to judge this time, when it is not top_n().
    """
    passed, rejected = [], []
    to_score = []

    for listing in listings:
        # The deterministic floor runs first: it costs nothing, and there is
        # no sense paying a model to read an advert that states a wage below
        # what this person already earns.
        if strict(profile) and not pays_enough(listing, profile):
            amount, unit = stated_pay(listing)
            listing.skipped = f"states {amount:g} per {unit}, below your floor"
            listing.score = 0
            listing.score_reason = listing.skipped
            rejected.append(listing)
        else:
            to_score.append(listing)

    def report(done):
        if on_batch:
            try:
                on_batch(done, len(to_score))
            except Exception:
                # Never let the commentary break the scoring it describes.
                pass

    cap = limit or top_n()
    deferred = len(to_score) - cap
    if deferred > 0:
        # More than the model can read today, so read the likeliest first.
        # The rest are not rejected, only left for the next run.
        to_score = ranking.rank(to_score, profile, embed=embed)
        print(f"[scoring] {deferred} left for the next run to keep inside "
              f"the free model allowance")
        to_score = to_score[:cap]

    if read is not None:
        kept = []
        for listing in to_score:
            listing.skipped = read(listing) or ""
            (rejected if listing.skipped else kept).append(listing)
        to_score = kept

    failures = 0
    report(0)
    for start in range(0, len(to_score), batch_size):
        batch = to_score[start:start + batch_size]
        # Reported before the call, not after: the whole point is to say what
        # is happening DURING the wait, and the wait is the call itself.
        report(start)
        try:
            scores = parse_scores(ai(build_prompt(batch, profile)), len(batch))
        except Exception as exc:
            # A failed batch is not a rejection. These stay unscored so the
            # next run picks them up; silently binning them would lose good
            # jobs to a network blip.
            print(f"[scoring] batch failed, leaving unscored: {exc}")
            failures += 1
            if (type(exc).__name__ == "QuotaExhausted"
                    or failures >= STOP_AFTER_FAILURES):
                print("[scoring] stopping: the model is refusing; the rest "
                      "waits for the next run")
                break
            continue
        failures = 0

        for i, listing in enumerate(batch):
            if i not in scores:
                continue
            value, reason = scores[i]
            listing.score = value
            listing.score_reason = reason
            if value >= threshold:
                passed.append(listing)
            else:
                listing.skipped = f"scored {value}: {reason}"
                rejected.append(listing)

    report(len(to_score))
    passed.sort(key=lambda l: l.score, reverse=True)
    return {"passed": passed, "rejected": rejected}

"""One run of the machine, for one user.

harvest -> score -> find a real address -> write the letter -> a draft on
their screen. This is the file that turns four tested stages into a product.

Three things it is careful about, all for the same reason - the person on the
other end of the letter is real:

  - an employer already written to is never written to again
  - an employer who asked to be left alone is never written to at all
  - no letter is produced without an address somebody published

And one thing it is careful about for the user's sake: **every listing that
does not become a draft is recorded with the reason.** "Nothing today" is a
perfectly normal outcome, and a user who cannot see why stops trusting it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from jobseeker import companies_house, geo, mx, roles
from jobseeker.names import company_key
from jobseeker.pipeline import (compose, discover, harvest, pay, proofread,
                                scoring)
from jobseeker.profile import Profile, ProfileError

from . import config, db, learning

# The sweep's reads of company sites feed the same crawl memory as /find.
discover.CRAWL_MEMORY = learning

DEFAULT_DRAFT_CAP = 20


@dataclass
class RunReport:
    harvested: int = 0
    already_seen: int = 0
    prefiltered: int = 0
    scored_out: int = 0
    no_address: int = 0
    already_contacted: int = 0
    blocked: int = 0
    compose_failed: int = 0
    fallback_used: int = 0
    undeliverable: int = 0
    too_far: int = 0
    dissolved: int = 0
    other_kind: int = 0        # agency/employer or terms the user didn't pick
    unscored: int = 0          # the model failed; kept for the next run
    failed_searches: int = 0   # searches a job board did not answer
    drafted: int = 0
    errors: list = field(default_factory=list)

    @property
    def boards_down(self) -> bool:
        """Too many searches went unanswered for "nothing new" to mean it."""
        return self.failed_searches > 2

    def summary(self) -> str:
        """Every listing accounted for. It used to name only three reasons,
        so "2 drafted from 5 (1 had no real address)" left two jobs
        unexplained to the person reading it, and the honest reason - a
        domain that takes no mail, a firm that has closed - was the one
        they most needed to see."""
        reasons = [f"{self.no_address} had no real address",
                   f"{self.scored_out} scored too low",
                   f"{self.already_contacted} already contacted"]
        for count, words in ((self.prefiltered, "below your pay floor, asking for something "
                                                "you ruled out, or not a real vacancy"),
                             (self.undeliverable, "the email domain takes no mail"),
                             (self.too_far, "too far away"),
                             (self.dissolved, "the company has closed"),
                             (self.other_kind, "not the kind of job you picked"),
                             (self.blocked, "on your never-write-to list"),
                             (self.compose_failed, "the letter could not be written"),
                             (self.unscored, "not scored yet because the scoring "
                                             "service was busy; tried again next run"),
                             (self.failed_searches, "searches the job boards did "
                                                    "not answer; tried again next run")):
            if count:
                reasons.append(f"{count}: {words}")
        return (f"{self.drafted} drafted from {self.harvested} listings "
                f"({', '.join(reasons)})")


def wanted(listing, settings: dict) -> bool:
    """Whether this advert is the kind the person asked to write to: from an
    employer, a recruitment agency or either, and on the terms they picked.
    An advert that doesn't say its terms is kept; unknown is never hidden."""
    audience = settings.get("audience") or "both"
    kind = getattr(listing, "advertiser", "") or "employer"
    if audience == "employers" and kind == "agency":
        return False
    if audience == "recruiters" and kind != "agency":
        return False
    terms = [t for t in (settings.get("work_types") or "").split(",") if t]
    contract = getattr(listing, "contract", "") or ""
    if terms and contract and contract not in terms:
        return False
    return True


def plan_search(user_id: int, profile, ai) -> dict:
    """Attach the titles to search for this person to their profile.

    Worked out by the model from what they asked for, their history and
    their CV (jobseeker/roles.py), kept against the profile in site_meta, and
    asked again only when the profile or CV changes - one model call per
    change, not per run. When the model is unavailable the rules answer for
    this run and the model is asked again next time."""
    cv_text = ""
    try:
        cv = db.get_cv(user_id)
        cv_text = (cv["extracted"] or "") if cv else ""
    except Exception:
        pass
    key = f"search_plan:{user_id}"
    mark = roles.fingerprint(profile, cv_text)
    found = None
    try:
        kept = json.loads(db.get_meta(key) or "{}")
        if kept.get("for") == mark and kept.get("by") == "model":
            found = kept
    except (ValueError, TypeError, AttributeError):
        pass
    if found is None:
        found = roles.plan(profile, ai, cv_text)
        if found.get("by") == "model":
            try:
                db.set_meta(key, json.dumps(dict(found, **{"for": mark})))
            except Exception:
                pass
    profile.search_titles = list(found.get("asked") or [])
    profile.experience_titles = list(found.get("from_history") or [])
    profile.wanted_work = str(found.get("work") or "")
    return found


def credentials() -> harvest.Credentials:
    return harvest.Credentials(adzuna_app_id=config.ADZUNA_APP_ID,
                               adzuna_app_key=config.ADZUNA_APP_KEY,
                               reed_api_key=config.REED_API_KEY)


def run_for_user(user_id: int, *, ai=None, session=None,
                 cap: int = DEFAULT_DRAFT_CAP, delay: float | None = None,
                 interactive: bool = False, on_step=None) -> RunReport:
    """Produce drafts for one user. Never raises for one bad listing.

    `interactive` says a person is waiting on this. It picks the model caller
    that refuses to sit out a rate limit, because the server has one worker
    and a sleeping request blocks the whole app.

    `on_step(text, done=, total=, drafted=)` is called as the run moves
    between stages, so a screen can say what is happening. A callback rather
    than anything this module knows about: the scheduled sweep passes nothing
    and behaves exactly as it always has, and nothing in here has to learn
    what a web page is.
    """
    report = RunReport()

    def step(text, **counts):
        if on_step:
            try:
                on_step(text, **counts)
            except Exception:
                # Reporting is not the work. If the commentary breaks, the
                # letters still get written.
                pass

    raw = db.load_profile(user_id)
    if not raw:
        report.errors.append("no profile yet")
        return report
    try:
        profile = Profile.from_dict(raw)
    except ProfileError as exc:
        report.errors.append(f"profile unusable: {exc}")
        return report

    if ai is None:
        from .ai import gemini, gemini_now, scorer, scorer_now
        ai = gemini_now if interactive else gemini
        score_ai = scorer_now if interactive else scorer
    else:
        # A caller that brings its own model means it for everything.
        score_ai = ai
    kwargs = {} if delay is None else {"delay": delay}

    step("Working out which job titles to search for")
    plan_search(user_id, profile, score_ai)

    reopen_wrongly_binned(user_id, profile)
    seen = db.seen_ids(user_id)
    # How far back to look is the user's call. Two days by default, because a
    # listing posted this morning has ten applicants and one from three weeks
    # ago has three hundred - but a new account with an empty queue has every
    # reason to widen it once and catch up on what it missed.
    settings = db.get_send_settings(user_id)
    days = search_days(user_id, settings["search_days"])
    catching = catching_up(user_id)
    if catching:
        days = max(days, CATCH_UP_DAYS)
        room = 2 * max(1, settings["daily_cap"]) - db.waiting_drafts(user_id)
        if room <= 0:
            # Two days of letters are already queued. More would be written
            # now and sent about adverts that had gone by then.
            step("Two days of letters are already waiting to go")
            return report
        cap = min(cap, room)
    step(f"Searching the job boards for the last {days} days"
         + (f" (nothing new in the last {settings['search_days']})"
            if days > settings["search_days"] else ""))
    found = harvest.harvest(profile, credentials(), session=session,
                            known_ids=seen,
                            pages=CATCH_UP_PAGES if catching else 1,
                            exclude_titles=profile.exclude_titles,
                            max_age_hours=days * 24)
    report.harvested = len(found["keep"]) + len(found["dropped"])
    report.prefiltered = len(found["dropped"])
    report.failed_searches = found.get("failed", 0)
    db.mark_all_seen(user_id, {l.external_id: l.skipped
                               for l in found["dropped"]})

    # Drop anything belonging to an employer already written to, or blocked,
    # BEFORE scoring. There is no sense paying a model to judge a listing that
    # could never be sent.
    step(f"Found {report.harvested} listings. Setting aside employers you "
         f"have already written to")
    candidates, aside = [], {}
    blocked, written_to = db.off_limits(user_id)
    for listing in found["keep"]:
        key = company_key(listing.company)
        # Not marked seen: the person can change who they write to, and a job
        # set aside for that reason should come back if they do.
        if not wanted(listing, settings):
            report.other_kind += 1
            continue
        if key in blocked:
            report.blocked += 1
            aside[listing.external_id] = ("you asked never to contact this "
                                          "employer")
        elif key in written_to and not (
                getattr(listing, "advertiser", "") == "agency"
                and db.agency_may_hear_again(user_id, listing.company, "",
                                             listing.title)):
            report.already_contacted += 1
            aside[listing.external_id] = ("you have already written to this "
                                          "employer")
        else:
            candidates.append(listing)
    db.mark_all_seen(user_id, aside)

    candidates = _measure(user_id, candidates, profile, session, report)
    candidates = _still_trading(user_id, candidates, report, session)

    judged = scoring.score(
        candidates, profile, score_ai,
        threshold=db.match_bar(settings.get("min_score")),
        read=harvest.reader(credentials(), profile.exclude_titles,
                            session=session),
        limit=max(CATCH_UP_SCORED, scoring.top_n()) if catching else None,
        on_batch=lambda done, total: step(
            f"Scoring {total} job{'' if total == 1 else 's'} against your "
            f"profile", done=done, total=total))
    for listing in judged["rejected"]:
        if listing.score is None:
            report.prefiltered += 1      # its own small print, not a score
        else:
            report.scored_out += 1
    db.mark_all_seen(user_id, {l.external_id: l.skipped
                               for l in judged["rejected"]})
    # Neither passed nor rejected: the model was busy (a 503 left ten of the
    # first ChatGPT sign-up's jobs out of "0 drafted from 11", unexplained).
    report.unscored = max(0, len(candidates) - len(judged["passed"])
                          - len(judged["rejected"]))

    # Asked once, before the loop, because it cannot change mid-run and the
    # sign-off has to state it truthfully on every letter. A CV is NOT
    # required to get this far - run_for_user needs a profile and nothing
    # else - and the setup screen used to demand one first anyway, which is
    # where nine accounts out of nine stopped.
    cv_attached = bool(db.get_cv(user_id))

    # No more letters written than can go out today: each one is a model
    # call, and a letter written tomorrow is written about a fresher advert.
    cap = min(cap, max(1, settings["daily_cap"]))
    # Some of the best matches will have no address to write to. They used to
    # use up the day's places, so a run of 22 could end in three letters;
    # now the next match down takes the place. Not while somebody is waiting.
    shortlist = judged["passed"][:cap if interactive else cap * 2]
    tried = 0
    for i, listing in enumerate(shortlist):
        if report.drafted >= cap:
            break
        tried += 1
        # Named, because "Writing to Kestrel Foods" is the moment somebody
        # watching stops wondering whether it works. A bare percentage never
        # does that.
        step(f"Finding a real address at {listing.company or 'the employer'}",
             done=i, total=len(shortlist), drafted=report.drafted)
        try:
            _draft_one(user_id, listing, profile, ai, session, report,
                       cv_attached=cv_attached, **kwargs)
        except Exception as exc:
            # One bad listing must never lose the rest of the run.
            report.errors.append(f"{listing.external_id}: {exc}")
            db.mark_seen(user_id, listing.external_id, f"error: {exc}"[:200])

    step("Finishing up", done=len(shortlist), total=len(shortlist),
         drafted=report.drafted)
    note_run(user_id, report)
    if catching:
        left = report.unscored + max(0, len(judged["passed"]) - tried)
        note_catch_up(user_id, report, left)
    return report


# ----------------------------------------------------------------------
# Looking further back when there is nothing new.
#
# Two days is the default because a fresh advert has fewer applicants. But
# for entry-level shop and restaurant work within 25 miles, two days held
# nothing new for the first ChatGPT sign-up, run after run (October). After
# WIDEN_AFTER runs in a row that drafted nothing - and not because the model
# was busy - the search looks back WIDE_DAYS instead, until one drafts.
# ----------------------------------------------------------------------
WIDEN_AFTER = 3
WIDE_DAYS = 7


def _quiet_key(user_id: int) -> str:
    return f"quiet_runs:{user_id}"


def quiet_runs(user_id: int) -> int:
    try:
        return int(db.get_meta(_quiet_key(user_id)) or 0)
    except (ValueError, TypeError):
        return 0


def search_days(user_id: int, chosen: int) -> int:
    """How far back to look: the person's choice, or a week once their
    runs have come back empty WIDEN_AFTER times in a row."""
    if quiet_runs(user_id) >= WIDEN_AFTER:
        return max(chosen, WIDE_DAYS)
    return chosen


# ----------------------------------------------------------------------
# Catching up on a month of adverts, then going back to each day's.
#
# Switched on for one account by setting catch_up:<user id> to "on" in
# site_meta. Each run then reads CATCH_UP_DAYS back and several pages deep.
# Once CATCH_UP_CLEAR runs in a row leave nothing suitable unread or
# unwritten - enough runs for the rotating countrywide titles to all have had
# a turn - it switches itself off and the search goes back to DAILY_DAYS.
# Three, not one: sweeps run Monday to Friday, so Monday's has to reach back
# over the weekend.
# ----------------------------------------------------------------------
CATCH_UP_DAYS = 31
CATCH_UP_PAGES = 3
CATCH_UP_SCORED = 300      # the first run found 829 and read the usual 60
CATCH_UP_CLEAR = 4
DAILY_DAYS = 3


def _catch_up_key(user_id: int) -> str:
    return f"catch_up:{user_id}"


def catching_up(user_id: int) -> bool:
    return db.get_meta(_catch_up_key(user_id)).startswith("on")


def note_catch_up(user_id: int, report, left: int) -> None:
    """`left` is what this run found suitable or unread and did not reach. A
    run the job boards did not answer proves nothing either way: four of
    those in a row must not end the catching up."""
    if report.errors or report.boards_down:
        return
    state = db.get_meta(_catch_up_key(user_id))
    clear = int(state[3:] or 0) if state[3:].isdigit() else 0
    clear = 0 if left else clear + 1
    if clear >= CATCH_UP_CLEAR:
        db.save_send_settings(user_id, search_days=DAILY_DAYS)
        db.set_meta(_catch_up_key(user_id), "done")
    else:
        db.set_meta(_catch_up_key(user_id), f"on:{clear}")


def note_run(user_id: int, report) -> None:
    """Count a run that found nothing; a letter resets the count. A run cut
    short by a busy model is not evidence that there is nothing to find."""
    try:
        if report.drafted:
            db.set_meta(_quiet_key(user_id), "0")
        elif not report.unscored and not report.errors:
            db.set_meta(_quiet_key(user_id), str(quiet_runs(user_id) + 1))
    except Exception:
        pass


TOO_FAR = "miles from where you search, beyond your"
NO_ADDRESS = "no real email address could be found"


def reopen_wrongly_binned(user_id: int, profile) -> int:
    """Once per person who works away: forget the listings the distance rule
    binned out of the countrywide search (519 in December for one account),
    and the ones given up on before addresses were looked for more widely.
    Whatever is still advertised is found again and judged properly."""
    if not profile.wants_travel:
        return 0
    key = f"reopened_far:{user_id}"
    if db.get_meta(key):
        return 0
    try:
        count = db.forget_seen(user_id, (TOO_FAR, NO_ADDRESS))
    except Exception as exc:
        print(f"[runner] could not reopen listings for {user_id}: {exc}")
        return 0
    db.set_meta(key, str(count) + " reopened")
    return count


def _measure(user_id, listings, profile, session, report) -> list:
    """Put a distance on every listing, and set aside the ones the boards
    leaked from well beyond the person's travel radius.

    The radius is measured from each place they search, not only home: a
    person in Aberdeen who also searches Edinburgh wants Edinburgh jobs, and
    those are 120 miles from home. The number on the card is from home,
    because that is the journey that matters to them.

    Nothing is set aside unless every place they search could be found - a
    search area of "United Kingdom" has no centre to measure from - or unless
    the job itself could be found. Unknown is shown, never hidden.

    Nor is a job from the countrywide search, for somebody who said they want
    travel: it was looked for BECAUSE it is far away, and measuring it from
    home threw every one of them out again. The radius still decides what
    counts as local.
    """
    if not geo.enabled() or not listings:
        return listings
    get = session.get if session is not None else None
    home = geo.locate(profile.location, get=get)
    areas = [geo.locate(place, get=get) for place in profile.locations]
    can_filter = bool(areas) and all(areas)
    limit = profile.radius_miles + geo.slack(profile.radius_miles)

    kept, aside = [], {}
    for listing in listings:
        where = geo.where_listing_is(listing, get=get)
        if where and home:
            listing.distance_miles = round(geo.miles(home, where))
        away = (profile.wants_travel
                and listing.search_location == harvest.NATIONAL)
        if where and can_filter and not away:
            nearest = min(geo.miles(a, where) for a in areas)
            if nearest > limit:
                report.too_far += 1
                aside[listing.external_id] = (
                    f"about {round(nearest)} {TOO_FAR} "
                    f"{profile.radius_miles}-mile limit")
                continue
        kept.append(listing)
    db.mark_all_seen(user_id, aside)
    return kept


def _still_trading(user_id, listings, report, session) -> list:
    """Set aside adverts from employers Companies House says are gone -
    dissolved, in liquidation - before a model is paid to read them. Only a
    single exact name match counts; anything less keeps the job. Dormant
    without a Companies House key."""
    if not companies_house.enabled() or not listings:
        return listings
    get = session.get if session is not None else None
    kept = []
    for listing in listings:
        status = companies_house.gone(listing.company or "", get=get)
        if status:
            report.dissolved += 1
            db.mark_seen(user_id, listing.external_id,
                         f"Companies House lists the employer as {status}")
            continue
        kept.append(listing)
    return kept


def _draft_one(user_id, listing, profile, ai, session, report,
               cv_attached=True, **kwargs):
    contact = discover.discover(listing, profile, session=session, **kwargs)
    if not contact:
        report.no_address += 1
        db.mark_seen(user_id, listing.external_id,
                     f"{NO_ADDRESS} - nothing is guessed")
        return
    # The address is only known now, and a second name for an employer
    # already written to (an agency's trading name, a parent company) is
    # caught here, before a model is paid to write to them again.
    if db.mail_contacted(user_id, contact.get("email") or "") and not (
            getattr(listing, "advertiser", "") == "agency"
            and db.agency_may_hear_again(user_id, listing.company,
                                         contact.get("email") or "",
                                         listing.title)):
        report.already_contacted += 1
        db.mark_seen(user_id, listing.external_id,
                     "you have already written to this address or domain")
        return

    # A domain that takes no mail would bounce, and a bounce is counted
    # against the user's own mailbox. Checked before the model is paid to
    # write, and the job is kept - marked, with no model call spent on it -
    # so the user can see why it will not go and find another address.
    if mx.undeliverable(contact.get("email") or ""):
        letter = compose.plain_letter(listing, contact, profile, cv_attached)
        draft_id = _save_draft(user_id, listing, letter)
        db.mark_draft(user_id, draft_id, "undeliverable")
        db.mark_seen(user_id, listing.external_id,
                     "the employer's email domain does not accept mail")
        report.undeliverable += 1
        return

    letter = compose.compose(listing, contact, profile, ai,
                             cv_attached=cv_attached)
    if letter is None:
        # A quota is a daily ceiling and hitting it is a normal Tuesday. A
        # plainer letter to a verified address beats no letter at all.
        letter = compose.plain_letter(listing, contact, profile, cv_attached)
        report.fallback_used += 1

    # British spelling, fixed only where the fix is not a judgement call.
    # Grammar and style are logged, never applied. See proofread.py.
    letter = proofread.letter(letter)

    # At a small firm a director is often the person hiring. Names only, as
    # a pointer on the card; never used to make an address.
    get = session.get if session is not None else None
    directors = ", ".join(companies_house.directors(listing.company or "",
                                                    get=get))
    _save_draft(user_id, listing, letter, directors)
    db.mark_seen(user_id, listing.external_id, "drafted")
    report.drafted += 1


def _save_draft(user_id, listing, letter, directors: str = "") -> int:
    return db.add_draft(
        user_id,
        job_title=listing.title, company=listing.company,
        location=listing.location, listing_url=listing.url,
        salary_text=_salary_text(listing), score=listing.score,
        score_reason=getattr(listing, "score_reason", "") or "",
        to_email=letter["to_email"], to_name=letter.get("to_name"),
        contact_tier=letter.get("contact_tier"),
        distance_miles=listing.distance_miles,
        directors=directors,
        advertiser=getattr(listing, "advertiser", "") or "",
        contract=getattr(listing, "contract", "") or "",
        subject=letter["subject"], body=letter["body"])


def _salary_text(listing) -> str:
    amount, unit = scoring.stated_pay(listing)
    if amount is None:
        # The boards' fields are empty on most adverts; the figure is often
        # in the text instead. Display only - see pay.py.
        found = pay.from_text(f"{listing.title}\n{listing.description or ''}")
        return pay.describe(*found) if found else ""
    if unit == "year":
        return f"£{amount:,.0f}"
    return f"£{amount:g} per {unit}"

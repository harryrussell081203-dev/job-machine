"""Finding listings worth looking at, for one person's search.

Two boards, Adzuna and Reed, swept per location and per target role, then
collapsed to one row per opportunity and filtered before anything expensive
happens to it.

The port from the original changed one thing fundamentally. That machine
carried four hardcoded keyword sets and a list of title exclusions written for
one man's trade - "sales executive", "care assistant", "hgv" - which is
exactly right for him and actively wrong for anybody else. Excluding sales
roles is a bug if your user sells for a living.

So exclusions here come in two kinds:

  - **universal**: a training course dressed up as a vacancy is never a job,
    for anyone. Those stay hardcoded, because they are a property of the
    advert rather than of the reader.
  - **personal**: anything else is the user's own `exclude_titles`, empty by
    default. A filter nobody asked for is a filter that silently hides the
    job they wanted.

Freshness is the other rule worth keeping: nothing over 48 hours old. A
week-old advert has a shortlist already.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .. import agencies, roles
from ..names import company_key

UA = {"User-Agent": "Mozilla/5.0 (compatible; recruited/1.0; +job search)"}

MAX_AGE_HOURS = 48
RESULTS_PER_PAGE = 50

TAG_RE = re.compile(r"<[^>]+>")

# Course adverts dressed up as vacancies. In the original's real queue these
# arrived five at a time - "Trainee Incident Response Engineer, job
# guarantee", "IT Technician, no experience needed!" - all from training
# providers selling a course, all scoring just under the bar because the trade
# words matched. Writing to the seller of one is a wasted approach for anyone.
NOT_A_VACANCY = re.compile(
    r"job guarantee|guaranteed job|no experience needed|"
    r"course fee|tuition|payment plan|enrol|bootcamp|"
    r"training (provider|programme|program|academy|course)|"
    r"funded training|traineeship|study (with|at) us|"
    r"once qualified we|after completing the course", re.I)


class HarvestError(RuntimeError):
    pass


@dataclass
class Credentials:
    """Board keys. Passed in rather than read from the environment so one
    process can run a harvest for several people without global state."""
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    reed_api_key: str = ""

    def has_adzuna(self) -> bool:
        return bool(self.adzuna_app_id and self.adzuna_app_key)

    def has_reed(self) -> bool:
        return bool(self.reed_api_key)


@dataclass
class Listing:
    external_id: str
    source: str
    title: str
    company: str
    location: str
    url: str
    description: str
    search_location: str = ""
    salary_min: float | None = None
    salary_max: float | None = None
    posted_at: str | None = None

    # Filled in by later stages. Declared here rather than bolted on at
    # runtime so as_dict() carries them and nothing has to guess whether a
    # listing has been scored yet.
    score: int | None = None
    score_reason: str = ""
    skipped: str = ""          # why it was dropped, if it was
    raw_emails: list = field(default_factory=list)
    # Where the job is, when the board says (Adzuna usually does), and how
    # far that is from the person. See jobseeker/geo.py.
    latitude: float | None = None
    longitude: float | None = None
    distance_miles: int | None = None
    # Who placed the advert (agencies.AGENCY or EMPLOYER) and on what terms
    # (permanent, contract, temp, or "" when it doesn't say). See agencies.py.
    advertiser: str = ""
    contract: str = ""

    def as_dict(self) -> dict:
        return dict(self.__dict__)


# ----------------------------------------------------------------------
# text and time
# ----------------------------------------------------------------------
def strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text or "")
    text = TAG_RE.sub(" ", text)
    text = (text.replace("&amp;", "&").replace("&nbsp;", " ")
                .replace("&#39;", "'").replace("&quot;", '"')
                .replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"\s+", " ", text).strip()


def parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def reed_date(value):
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d %b %Y"):
        try:
            return datetime.strptime(str(value), fmt).replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


def fresh_enough(posted, granularity: str = "hours",
                 max_age_hours: int = MAX_AGE_HOURS, now=None) -> bool:
    """True if a listing is recent enough to be worth an application."""
    if posted is None:
        return True      # the source gave no date; let the scorer judge it
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max_age_hours)
    if granularity == "hours":
        return posted >= cutoff
    # Date-only sources (Reed) give a day, not a time. A job dated D could
    # have gone up at 00:00 that day, so only accept D if the whole day sits
    # inside the window. At 48 hours that works out as today or yesterday.
    threshold = cutoff.date()
    if cutoff.time() != datetime.min.time():
        threshold += timedelta(days=1)
    return posted.date() >= threshold


# ----------------------------------------------------------------------
# what to search for
# ----------------------------------------------------------------------
NATIONAL = "UK"           # search_location of every countrywide result
NATIONAL_PER_RUN = 8       # countrywide searches per run; Adzuna's free
                           # allowance is shared by every account


def national_titles(profile, turn: int | None = None) -> list[str]:
    """What to search for across the whole UK on this run.

    Somebody who works away is searched under their own titles, a few at a
    time: there are too many for one run, so each run takes the next few and
    a day's sweeps get round them all. `turn` numbers the run; by default it
    moves on every four hours, which is how far apart the sweeps are.

    This used to be "field service" stuck on the front of the first three
    roles, with every word required in the advert's title - and nobody
    advertises for a "field service field service engineer".
    """
    if profile.wants_travel:
        fixed = ["commissioning engineer", "installation engineer"]
        own = [t for t in roles.titles(profile) if t.lower() not in fixed]
        if turn is None:
            turn = int(time.time() // (4 * 3600))
        room = min(NATIONAL_PER_RUN - len(fixed), len(own))
        start = turn * room % len(own) if own else 0
        return fixed + [own[(start + i) % len(own)] for i in range(room)]
    if profile.wants_contract:
        return [f"contract {r}" for r in profile.target_roles[:3]]
    return []


def searches(profile, turn: int | None = None):
    """(where, radius, keywords) for every sweep this run should make.

    The local sweep is every target role against every location the user
    named. When they have said they want paid travel or contract work, a
    second national sweep runs for those, because field-service and
    rotational work is advertised against a site or a vessel rather than a
    town, and a radius search around one city never sees it.
    """
    for location in profile.locations:
        for role in roles.titles(profile):
            yield location, profile.radius_miles, role

    for kw in national_titles(profile, turn):
        yield NATIONAL, 100, kw


# ----------------------------------------------------------------------
# filters
# ----------------------------------------------------------------------
def km(miles) -> int:
    return max(1, round(float(miles or 0) * 1.609344))


def title_excluded(title: str, exclusions) -> str | None:
    low = f" {(title or '').lower()} "
    return next((x for x in exclusions if x.lower() in low), None)


def is_course_advert(title: str, description: str) -> bool:
    return bool(NOT_A_VACANCY.search(f"{title or ''} {(description or '')[:1500]}"))


# Security clearance asked for in the advert's TEXT. Excluding "SC cleared"
# as a title words catches almost nothing: the title says "Field Service
# Engineer" and the requirement is in the third paragraph.
CLEARANCE_ASKED = re.compile(
    r"\bsecurity[\s-]+clear(?:ed|ance)\b|"
    r"\b(?:e?DV|SC|NPPV\s*\d?|CTC)\b[\s/-]*(?:\(?[a-z ]*\)?\s*)?"
    r"(?:clear(?:ed|ance)|vett(?:ed|ing)|level|required|essential|eligib)|"
    r"\b(?:developed|enhanced|national security|police)\s+vetting\b|"
    r"\b(?:obtain|gain|achieve|hold|undergo|attain)\s+(?:an?\s+|current\s+|"
    r"active\s+)?(?:e?DV|SC|NPPV)\b|"
    r"\b(?:active|current|valid|live)\s+(?:e?DV|SC)\b",
    re.I)


def clearance_asked(listing: Listing) -> bool:
    return bool(CLEARANCE_ASKED.search(f"{listing.title}\n{listing.description}"))


def excludes_clearance(exclusions) -> bool:
    """The person has said no to jobs that need clearance."""
    return any(re.search(r"clear|vett", x, re.I) for x in exclusions or ())


# A driving licence asked for in the text, and not merely liked.
LICENCE_ASKED = re.compile(
    r"\b(?:driving|driver[\u2019']?s?)\s+licen[cs]e\b(?!.{0,40}\b(?:not\s+"
    r"(?:required|essential|needed)|desirable|preferred|preferable|"
    r"advantage|beneficial|a bonus)\b)", re.I | re.S)


# The same said the other way round: "ideally with a driving licence".
LICENCE_LIKED = re.compile(
    r"\b(?:ideally|preferably|desirable\s*:)[^.;]{0,60}$", re.I)


def licence_asked(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.description}"
    return any(not LICENCE_LIKED.search(text[:m.start()])
               for m in LICENCE_ASKED.finditer(text))


def excludes_licence(exclusions) -> bool:
    """The person has said no to jobs that need a driving licence."""
    return any(re.search(r"driv\w*\W+licen[cs]e", x, re.I)
               for x in exclusions or ())


def small_print(listing: Listing, exclusions=()) -> str | None:
    """A requirement in the advert's own text that rules this person out."""
    if excludes_clearance(exclusions) and clearance_asked(listing):
        return "the advert asks for security clearance"
    if excludes_licence(exclusions) and licence_asked(listing):
        return "the advert asks for a driving licence"
    return None


def not_worth_applying(listing: Listing, exclusions=()) -> str | None:
    """A reason to bin this listing before it costs an AI call or a send."""
    hit = title_excluded(listing.title, exclusions)
    if hit:
        return f"title excluded ({hit})"
    asks = small_print(listing, exclusions)
    if asks:
        return asks
    if is_course_advert(listing.title, listing.description):
        return "a training course being sold, not a vacancy"
    if not listing.company.strip():
        return "no employer named"
    return None


def dedupe_key(listing: Listing) -> str:
    """Same role at the same company from two boards is one opportunity."""
    title = re.sub(r"[^a-z0-9 ]", " ", (listing.title or "").lower())
    title = re.sub(r"\s+", " ", title).strip()
    return company_key(listing.company) + "|" + title


# ----------------------------------------------------------------------
# the boards
# ----------------------------------------------------------------------
def adzuna(profile, creds: Credentials, *, pages: int = 1, session=None,
           max_age_hours: int = MAX_AGE_HOURS,
           failed: list | None = None) -> list[Listing]:
    """`failed` collects the searches the board did not answer, so that an
    outage can be told apart from a quiet day. The same goes for reed()."""
    if not creds.has_adzuna():
        return []
    import requests
    session = session or requests
    out: list[Listing] = []
    max_days = max(1, -(-max_age_hours // 24))

    for location, radius, kw in searches(profile):
        for page in range(1, pages + 1):
            try:
                r = session.get(
                    f"https://api.adzuna.com/v1/api/jobs/gb/search/{page}",
                    params={"app_id": creds.adzuna_app_id,
                            "app_key": creds.adzuna_app_key,
                            "results_per_page": RESULTS_PER_PAGE,
                            # Every word, in the advert's TITLE: "shop
                            # keeper" as any word found herd keepers, and
                            # "retail assistant" anywhere in the text found
                            # SAP architects for retail clients (28 October).
                            "title_only": kw, "where": location,
                            # Adzuna's distance is in KILOMETRES and the
                            # person chose miles: 50 was searching 31.
                            "distance": km(radius), "max_days_old": max_days,
                            "sort_by": "date",
                            "content-type": "application/json"},
                    headers=UA, timeout=30)
                r.raise_for_status()
                results = r.json().get("results", [])
            except Exception as exc:
                # One bad sweep must not lose the other forty.
                print(f"[harvest] adzuna {location} '{kw}' p{page}: {exc}")
                if failed is not None:
                    failed.append(kw)
                break

            for j in results:
                posted = parse_ts(j.get("created"))
                if not fresh_enough(posted, "hours", max_age_hours):
                    continue
                out.append(Listing(
                    external_id=f"adzuna_{j.get('id')}",
                    source="adzuna",
                    title=j.get("title") or "",
                    company=(j.get("company") or {}).get("display_name", "") or "",
                    location=(j.get("location") or {}).get("display_name", "") or "",
                    search_location=location,
                    url=j.get("redirect_url") or "",
                    description=strip_html(j.get("description") or "")[:4000],
                    # Adzuna fills these with its OWN estimate when the
                    # advert gives no pay, and says so in salary_is_predicted.
                    # An estimate is not what the employer said: shown as
                    # "listed" it misleads, and fed to the pay floor it can
                    # reject a job on a guess.
                    salary_min=_stated(j, "salary_min"),
                    salary_max=_stated(j, "salary_max"),
                    latitude=_coordinate(j.get("latitude")),
                    longitude=_coordinate(j.get("longitude")),
                    contract=agencies.contract(
                        j.get("title") or "", j.get("description") or "",
                        j.get("contract_type") or ""),
                    posted_at=posted.isoformat() if posted else None))

            if len(results) < RESULTS_PER_PAGE:
                break
    return out


def _stated(job: dict, key: str):
    if str(job.get("salary_is_predicted") or "0") == "1":
        return None
    return job.get(key)


def _coordinate(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def reed(profile, creds: Credentials, *, pages: int = 1, session=None,
         max_age_hours: int = MAX_AGE_HOURS,
         failed: list | None = None) -> list[Listing]:
    if not creds.has_reed():
        return []
    import requests
    session = session or requests
    out: list[Listing] = []

    # The same searches as Adzuna, the countrywide ones included: Reed was
    # only ever asked about the person's own area. Left out, a place means
    # everywhere.
    for location, radius, kw in searches(profile):
        place = {} if location == NATIONAL else {
            "locationName": location, "distanceFromLocation": radius}
        for page in range(pages):
            try:
                r = session.get(
                    "https://www.reed.co.uk/api/1.0/search",
                    auth=(creds.reed_api_key, ""),
                    params={"keywords": kw, **place,
                            "resultsToTake": RESULTS_PER_PAGE,
                            "resultsToSkip": page * RESULTS_PER_PAGE},
                    headers=UA, timeout=30)
                r.raise_for_status()
                results = r.json().get("results", [])
            except Exception as exc:
                print(f"[harvest] reed {location} '{kw}' p{page}: {exc}")
                if failed is not None:
                    failed.append(kw)
                break

            for j in results:
                posted = reed_date(j.get("date"))
                if not fresh_enough(posted, "date", max_age_hours):
                    continue
                out.append(Listing(
                    external_id=f"reed_{j.get('jobId')}",
                    source="reed",
                    title=j.get("jobTitle") or "",
                    company=j.get("employerName") or "",
                    location=j.get("locationName") or "",
                    search_location=location,
                    url=j.get("jobUrl") or "",
                    description=strip_html(j.get("jobDescription") or "")[:4000],
                    salary_min=j.get("minimumSalary"),
                    salary_max=j.get("maximumSalary"),
                    posted_at=posted.isoformat() if posted else None))

            if len(results) < RESULTS_PER_PAGE:
                break
    return out


# ----------------------------------------------------------------------
# the rest of the advert
#
# Search results are cut off: Adzuna's at 500 characters, Reed's at about 450.
# What rules a job out (a driving licence, clearance) and what makes a far-off
# one possible (digs, a rotation) is further down, and so is the recruiter's
# own address. Reed gives the whole advert to anybody with a key. Adzuna does
# not, and turned away 83 visits in 103 when the machine before this one
# followed its links, so its adverts stay short.
# ----------------------------------------------------------------------
REED_ADVERT = "https://www.reed.co.uk/api/1.0/jobs/"
WHOLE_ADVERT = 8000        # characters kept
STOP_AFTER_MISSES = 3      # a board that is down is not asked sixty times


def reader(creds: Credentials, exclusions=(), *, session=None):
    """A function that fills in one listing's advert, for scoring.score to
    call on each one the model is about to judge. It answers with the reason
    the small print rules the job out, or None."""
    import requests
    session = session or requests
    misses = 0

    def read(listing: Listing) -> str | None:
        nonlocal misses
        if (listing.source != "reed" or not creds.has_reed()
                or misses >= STOP_AFTER_MISSES):
            return None
        try:
            r = session.get(REED_ADVERT + listing.external_id.split("_", 1)[-1],
                            auth=(creds.reed_api_key, ""), headers=UA,
                            timeout=20)
            r.raise_for_status()
            text = strip_html(r.json().get("jobDescription") or "")
        except Exception as exc:
            print(f"[harvest] reed advert {listing.external_id}: {exc}")
            misses += 1
            return None
        misses = 0
        if len(text) > len(listing.description or ""):
            listing.description = text[:WHOLE_ADVERT]
            if agencies.STATED.search(text):
                listing.advertiser = agencies.AGENCY
        return small_print(listing, exclusions)

    return read


# ----------------------------------------------------------------------
# the run
# ----------------------------------------------------------------------
def harvest(profile, creds: Credentials, *, pages: int = 1, session=None,
            known_ids=(), exclude_titles=(),
            max_age_hours: int = MAX_AGE_HOURS) -> dict:
    """Sweep both boards and return what is worth scoring.

    Returns {"keep": [...], "dropped": [...], "failed": n} rather than only
    the winners, so the caller can show a user why a listing they expected
    never arrived. Silence is the worst possible answer to "why did nothing
    come through?". "failed" is how many searches a board did not answer.
    """
    failed: list = []
    found = (adzuna(profile, creds, pages=pages, session=session,
                    max_age_hours=max_age_hours, failed=failed)
             + reed(profile, creds, pages=pages, session=session,
                    max_age_hours=max_age_hours, failed=failed))

    known = set(known_ids)
    seen_keys: set[str] = set()
    keep: list[Listing] = []
    dropped: list[Listing] = []

    for listing in found:
        if listing.external_id in known:
            continue
        listing.advertiser = agencies.advertiser(listing.company,
                                                 listing.description)
        if not listing.contract:
            listing.contract = agencies.contract(listing.title,
                                                 listing.description)

        key = dedupe_key(listing)
        if key in seen_keys:
            # The same job on both boards. Not an error, and not worth
            # reporting to the user as a rejection.
            continue
        seen_keys.add(key)

        reason = not_worth_applying(listing, exclude_titles)
        if reason:
            listing.skipped = reason
            dropped.append(listing)
        else:
            keep.append(listing)

    # Freshest first: being an early applicant beats being a well-matched one.
    keep.sort(key=lambda l: l.posted_at or "", reverse=True)
    return {"keep": keep, "dropped": dropped, "failed": len(failed)}

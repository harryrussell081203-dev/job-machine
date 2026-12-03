"""One person's job search, described in a file instead of hardcoded.

The original machine carried its candidate as a 40-line string literal near the
top of `job_machine.py`, which is exactly right when the machine has one user
and wrong the moment it has two. This module is that string literal turned into
something a stranger can fill in without reading any Python.

Two things come out of a Profile and they are the only two the engine needs:

  - `prompt_block()`  - the CANDIDATE section handed to the scorer and the
                        composer, in the same shape the engine already expects
  - `signoff()`       - the fixed sign-off line every letter ends with

Everything else here exists to stop a half-filled profile reaching an employer.
A bad profile does not fail loudly at send time - it quietly produces plausible,
wrong letters - so validation runs at load and refuses rather than warns.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

# Priorities the scorer understands. A user can order these however they like,
# but inventing a new one means nothing downstream reads it, so the set is
# closed and an unknown value is an error rather than a silent no-op.
KNOWN_PRIORITIES = ("money", "travel", "contract", "progression", "stability",
                    "hours", "location", "training")


def readable_phone(raw: str) -> str:
    """A UK mobile written the way people say it: 07398 530978.

    Eleven digits run together is the number a recruiter misdials when they
    copy it off a phone screen. Anything that is not plainly a UK mobile is
    left exactly as typed, because a landline's spacing depends on its area
    code and getting that wrong is worse than leaving it alone.
    """
    text = (raw or "").strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("+") and digits.startswith("447") and len(digits) == 12:
        digits = "0" + digits[2:]
    if digits.startswith("07") and len(digits) == 11:
        return f"{digits[:5]} {digits[5:]}"
    return text

# A UK mobile or landline, loosely. Deliberately permissive: the point is to
# catch an empty box or an obvious typo, not to police formatting of a number
# the user will see in every letter they send anyway.
PHONE_RE = re.compile(r"^[0-9+][0-9\s()+-]{8,19}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Situations that change how the whole search behaves. `employed` is not a
# cosmetic flag - it is what makes a sideways move worthless, and it is what
# licenses the "I am not desperate" note in a follow-up.
SITUATIONS = ("employed", "unemployed", "notice_period", "student")

# How the pay figure is used (2 December). "prefer": a target - better-paid
# work ranks higher, lower pay costs points, and a job that does not say is
# given an estimate - but nothing is thrown away for pay alone. "strict": the
# old floor, where an advert that STATES less is skipped unread.
PAY_RULES = ("prefer", "strict")

# Optional ways to shape the search. Every one is a nudge to the scorer,
# never a filter, so leaving them empty costs nothing.
LEVELS = ("", "entry", "mid", "senior", "lead")
LEVEL_WORDS = {"entry": "ENTRY level (0 to 2 years)",
               "mid": "MID level (3 to 5 years)",
               "senior": "SENIOR (6 to 10 years)",
               "lead": "LEAD (10+ years, runs a team)"}
WORK_STYLES = ("remote", "hybrid", "onsite")

# The real case this was written for: somebody typed
#
#     locations = ["United Kingdom europe oil hotspots"]
#
# which went to Adzuna as `where=United+Kingdom+europe+oil+hotspots`, matched
# nothing, and produced one letter from a hundred and nineteen listings. No
# error anywhere. It reads as "there are no jobs".
#
# The test is shape, not a gazetteer. Checking entries against a list of real
# places would reject the Scottish village nobody put in the list, and being
# wrong in that direction is worse - it blocks a legitimate search rather than
# a nonsensical one. Word count catches a description; a place is short.
# "Newcastle upon Tyne" and "Kingston upon Thames" are three, so four is the
# ceiling and the sentence above is five.
MAX_PLACE_WORDS = 4
MAX_PLACE_CHARS = 40
PLACE_CHARS_RE = re.compile(r"^[A-Za-z0-9 ,.'’()/-]+$")

# A job title is a title. A sentence in this box is somebody describing the
# work they want rather than naming it, and it searches just as badly.
MAX_TITLE_WORDS = 6
MAX_TITLE_CHARS = 60


def _not_a_place(value: str) -> str:
    """Why this is not a searchable place, or '' if it is fine."""
    text = (value or "").strip()
    if not text:
        return "is blank"
    if len(text) > MAX_PLACE_CHARS:
        return f"is {len(text)} characters, and a place name is not that long"
    if not PLACE_CHARS_RE.match(text):
        return "has characters a place name would not"
    if len(text.split()) > MAX_PLACE_WORDS:
        return "reads like a sentence rather than a place"
    return ""


# Answers that name no job at all. Sent to a job board they match every advert
# or none, and either way the scorer has nothing to judge against.
TOO_GENERAL = frozenset({
    "any", "anything", "any job", "any jobs", "any work", "anything going",
    "job", "jobs", "work", "a job", "whatever", "something", "everything",
    "all", "not sure", "unsure", "dont know", "don't know", "idk", "n/a",
    "na", "none", "open", "open to anything", "general", "full time",
    "part time", "full-time", "part-time", "manual", "manual work", "office",
    "office work", "entry level", "no experience"})


def _not_a_job_title(value: str) -> str:
    """Why this is not a job title, or '' if it is fine."""
    text = (value or "").strip()
    if not text:
        return "is blank"
    if text.lower().strip(" .!?") in TOO_GENERAL or len(text) < 3:
        return "is too general to search for"
    if len(text) > MAX_TITLE_CHARS:
        return f"is {len(text)} characters, and a job title is not that long"
    if len(text.split()) > MAX_TITLE_WORDS:
        return "reads like a sentence rather than a job title"
    return ""


class ProfileError(ValueError):
    """A profile that would produce wrong letters. Always fatal."""


@dataclass
class Role:
    """One line of history. `detail` is what actually earns replies."""
    title: str
    org: str
    start: str = ""
    end: str = ""
    detail: str = ""

    def render(self) -> str:
        span = ""
        if self.start or self.end:
            span = f" {self.start}-{self.end or 'present'}".rstrip("-")
        head = f"{self.title} at {self.org}{span}"
        return f"{head}: {self.detail}" if self.detail else head


@dataclass
class Profile:
    # --- identity -----------------------------------------------------
    name: str
    location: str
    phone: str
    email: str = ""

    # --- where they stand ---------------------------------------------
    situation: str = "unemployed"
    current_salary: int = 0
    # Naming your current employer to another employer in the same town is how
    # a quiet search stops being quiet. Off by default, on only deliberately.
    may_name_employer: bool = False

    # --- the floor ----------------------------------------------------
    min_salary_annual: int = 0
    min_rate_hourly: int = 0
    pay_rule: str = "prefer"

    # --- what they want -----------------------------------------------
    priorities: list[str] = field(default_factory=list)
    target_roles: list[str] = field(default_factory=list)
    wants_travel: bool = False
    wants_contract: bool = False

    # --- what they have -----------------------------------------------
    history: list[Role] = field(default_factory=list)
    qualifications: list[str] = field(default_factory=list)

    # --- what they must never say -------------------------------------
    # The single most important field here. The original had one instance of
    # it - never claim a security clearance that lapsed - and generalising it
    # is what keeps this honest for everyone else: never claim a licence, a
    # ticket, a degree or a right to work you do not currently hold. A model
    # asked to sell someone will reach for these unprompted.
    never_claim: list[str] = field(default_factory=list)

    # --- search shape --------------------------------------------------
    locations: list[str] = field(default_factory=list)
    radius_miles: int = 25

    # Titles to bin unseen. Empty by default and deliberately so: the machine
    # this came from excluded "sales executive" and "care assistant", which is
    # right for one man's trade and actively wrong for anybody who works in
    # either. A filter nobody asked for hides the job they wanted.
    exclude_titles: list[str] = field(default_factory=list)

    # The titles worked out from the whole person (jobseeker/roles.py): what
    # employers advertise the work they asked for as, and a second choice
    # from their own history. Filled in at run time, never typed.
    search_titles: list[str] = field(default_factory=list)
    experience_titles: list[str] = field(default_factory=list)
    wanted_work: str = ""

    # --- optional shaping (all nudges to the scorer) -------------------
    level: str = ""
    work_style: list[str] = field(default_factory=list)
    look_for: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    sectors: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.validate()

    # ------------------------------------------------------------------
    # validation
    # ------------------------------------------------------------------
    def validate(self) -> None:
        problems: list[str] = []

        if not self.name.strip():
            problems.append("name is empty - it signs every letter")
        if not self.location.strip():
            problems.append("location is empty - employers ask first")
        if not PHONE_RE.match(self.phone.strip() or ""):
            problems.append(
                f"phone {self.phone!r} does not look like a number - it is "
                "printed in every sign-off, so a typo costs you the reply")
        if self.email and not EMAIL_RE.match(self.email.strip()):
            problems.append(f"email {self.email!r} is not an address")

        if self.situation not in SITUATIONS:
            problems.append(
                f"situation {self.situation!r} unknown - one of {list(SITUATIONS)}")

        if self.situation == "employed" and self.current_salary <= 0:
            problems.append(
                "situation is 'employed' but current_salary is 0 - without it "
                "nothing can tell whether a listing is a rise or a pay cut")

        if self.pay_rule not in PAY_RULES:
            problems.append(
                f"pay_rule {self.pay_rule!r} unknown - one of {list(PAY_RULES)}")
        # A floor is required only where it throws things away. As a target
        # it can be left out: better-paid work still ranks first.
        if (self.pay_rule == "strict" and not self.min_salary_annual
                and not self.min_rate_hourly):
            problems.append(
                "set min_salary_annual or min_rate_hourly - with no floor the "
                "machine will write to jobs that pay less than you earn now")
        if self.level not in LEVELS:
            problems.append(f"level {self.level!r} unknown - one of {list(LEVELS)}")
        for w in self.work_style:
            if w not in WORK_STYLES:
                problems.append(
                    f"work_style {w!r} unknown - one of {list(WORK_STYLES)}")

        # A floor below what you already earn is almost always a typo, and it
        # is an expensive one: it opens the gate to every sideways move going.
        if (self.situation == "employed" and self.min_salary_annual
                and self.current_salary
                and self.min_salary_annual < self.current_salary):
            problems.append(
                f"min_salary_annual ({self.min_salary_annual}) is below "
                f"current_salary ({self.current_salary}) - that accepts a pay cut")

        for p in self.priorities:
            if p not in KNOWN_PRIORITIES:
                problems.append(
                    f"priority {p!r} is not understood - one of {list(KNOWN_PRIORITIES)}")

        if not self.target_roles:
            problems.append("target_roles is empty - nothing to search for")
        if not self.history:
            problems.append(
                "history is empty - the letters have no proof points to make")
        if not self.locations:
            problems.append("locations is empty - nowhere to search")

        # Each of these goes to a job board as a literal query parameter, so a
        # sentence in the box is not a cosmetic problem: it is a search that
        # cannot match anything, and the failure is silent. It looks exactly
        # like a quiet market.
        #
        # This is here rather than in the web form on purpose. A profile can
        # arrive from the form, from a JSON file, or prefilled by a model
        # reading a CV, and all three have to be held to the same rule - the
        # pipeline is what cannot cope, so the pipeline's own type is where it
        # belongs.
        for place in self.locations:
            why = _not_a_place(place)
            if why:
                problems.append(
                    f"location {place!r} {why}. One place per line - "
                    "'Aberdeen', 'Edinburgh', 'United Kingdom' - not a "
                    "description of where you would like to work")
        for role in self.target_roles:
            why = _not_a_job_title(role)
            if why:
                problems.append(
                    f"target role {role!r} {why}. Use the job title an "
                    "employer would advertise - 'field service engineer', "
                    "'maintenance technician'")

        if problems:
            raise ProfileError(
                "profile is not usable yet:\n  - " + "\n  - ".join(problems))

    # ------------------------------------------------------------------
    # rendering
    # ------------------------------------------------------------------
    def signoff(self, cv_attached: bool = True) -> str:
        """The fixed last line. Same shape the engine already enforces."""
        bits = [self.name, readable_phone(self.phone)]
        if cv_attached:
            bits.append("CV attached")
        return " / ".join(bits)

    def prompt_block(self) -> str:
        """The CANDIDATE section for the scorer and composer.

        Written as instructions to a model, because that is what it is. The
        ordering matters: money and the floor come first, since the most
        common failure is a technically-good match that pays less than the
        job the user already has.
        """
        out: list[str] = [f"{self.name}, {self.location}."]

        if self.situation == "employed":
            earning = f" on GBP {self.current_salary:,} a year" if self.current_salary else ""
            out.append(
                f"- IN WORK{earning}. They are not looking for a job, they are "
                "looking for a BETTER one. A role that matches the trade but "
                "pays the same or less is worth nothing however good the fit.")
            if not self.may_name_employer:
                out.append(
                    "- NEVER NAME THEIR CURRENT EMPLOYER - not in a letter, not "
                    "in a subject line, not anywhere. It gets back to them.")
        elif self.situation == "notice_period":
            out.append("- Currently working a notice period and available shortly.")
        elif self.situation == "student":
            out.append("- Studying, and looking for the first role in the trade.")
        else:
            out.append("- Available to start now.")

        for role in self.history:
            out.append(f"- {role.render()}")

        for qual in self.qualifications:
            out.append(f"- {qual}")

        for claim in self.never_claim:
            out.append(
                f"- NEVER STATE, IMPLY OR HINT: {claim}. It would be a false "
                "claim to an employer and it would be found out.")

        out.append("- WHAT THEY ARE AFTER, in order of priority:")
        for i, p in enumerate(self.priorities, 1):
            out.append(f"  {i}. {self._priority_line(p)}")

        if self.target_roles:
            from .roles import describe
            out.append("- TARGET ROLES: " + describe(self) + ".")

        if self.level:
            out.append(f"- CAREER LEVEL: {LEVEL_WORDS[self.level]}.")
        if self.work_style:
            words = {"remote": "remote", "hybrid": "hybrid", "onsite": "on-site"}
            out.append("- HOW THEY WANT TO WORK: "
                       + ", ".join(words[w] for w in self.work_style) + ".")
        if self.look_for:
            out.append("- THEY WOULD LIKE: " + "; ".join(self.look_for) + ".")
        if self.sectors:
            out.append("- INDUSTRIES THEY PREFER: " + ", ".join(self.sectors) + ".")
        if self.avoid:
            out.append("- THEY DO NOT WANT: " + "; ".join(self.avoid) + ".")

        return "\n".join(out)

    def _priority_line(self, p: str) -> str:
        if p == "money":
            floor = []
            if self.min_salary_annual:
                floor.append(f"at least GBP {self.min_salary_annual:,} a year")
            if self.min_rate_hourly:
                floor.append(f"GBP {self.min_rate_hourly} an hour on a contract")
            if self.pay_rule != "strict":
                target = (" Aiming for " + ", or ".join(floor).replace(
                    "at least ", "") + "." if floor else "")
                return (f"MONEY.{target} Better-paid work comes first; less "
                        "is not ruled out.")
            joined = ", or ".join(floor) if floor else "a rise on what they earn now"
            return f"MONEY. {joined}. Below that is not of interest."
        if p == "travel":
            return ("TRAVEL. Paid work abroad - field service, installation and "
                    "commissioning overseas, rotational or fly-in-fly-out. A "
                    "stated requirement, not a nice-to-have.")
        if p == "contract":
            return ("CONTRACT WORK IS WANTED. Day rate, umbrella, fixed-term, "
                    "shift patterns - actively of interest, not a compromise.")
        if p == "progression":
            return "PROGRESSION. A step up in responsibility or title."
        if p == "stability":
            return "STABILITY. A permanent role with an established employer."
        if p == "hours":
            return "HOURS. Predictable hours, no unplanned weekends."
        if p == "location":
            return "LOCATION. Close to home, or genuinely remote."
        if p == "training":
            return "TRAINING. An employer who will pay for tickets and courses."
        return p

    # ------------------------------------------------------------------
    # loading
    # ------------------------------------------------------------------
    @classmethod
    def from_dict(cls, raw: dict) -> "Profile":
        if not isinstance(raw, dict):
            raise ProfileError("profile file must be a mapping at the top level")

        known = {f for f in cls.__dataclass_fields__}
        unknown = set(raw) - known - {"history"}
        if unknown:
            raise ProfileError(
                f"profile has fields nothing reads: {sorted(unknown)} - "
                "a typo here fails silently, so it is refused instead")

        history = []
        for i, entry in enumerate(raw.get("history") or []):
            if not isinstance(entry, dict):
                raise ProfileError(f"history[{i}] must be a mapping")
            bad = set(entry) - {"title", "org", "start", "end", "detail"}
            if bad:
                raise ProfileError(f"history[{i}] has unknown fields: {sorted(bad)}")
            if not entry.get("title") or not entry.get("org"):
                raise ProfileError(f"history[{i}] needs both title and org")
            history.append(Role(**entry))

        kwargs = {k: v for k, v in raw.items() if k != "history"}
        kwargs["history"] = history
        try:
            return cls(**kwargs)
        except TypeError as exc:
            raise ProfileError(f"profile could not be read: {exc}") from exc

    @classmethod
    def load(cls, path: str) -> "Profile":
        if not os.path.exists(path):
            raise ProfileError(
                f"no profile at {path} - run `python -m jobseeker.wizard` to make one")
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()

        if path.endswith((".yaml", ".yml")):
            try:
                import yaml
            except ImportError as exc:  # pragma: no cover - environment dependent
                raise ProfileError(
                    "reading a .yaml profile needs PyYAML (pip install pyyaml), "
                    "or save your profile as .json instead") from exc
            raw = yaml.safe_load(text)
        else:
            try:
                raw = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ProfileError(f"{path} is not valid JSON: {exc}") from exc

        return cls.from_dict(raw or {})

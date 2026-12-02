"""Words about HOW somebody wants to work, typed where a job title goes.

An account made on 11 November answered "What job are you after?" with
"remote". The search went to the job boards for adverts titled "remote",
found nothing worth a letter, and nothing ever went. "Remote", "part time",
"anything" are real answers to a different question. Taken as job titles they
quietly produce a search that can never work, and the person never learns why.

So they are taken out of the titles. A title left beside them ("electrician,
part time") is searched as normal. When nothing else was typed, the form asks
again and offers real titles to tap, starting with the job they last did.
"""

from __future__ import annotations

import re

# What was typed (lower case, tidied) -> what kind of answer it is.
_WAYS = {
    "remote": "remote", "remotely": "remote", "remote work": "remote",
    "remote working": "remote", "remote job": "remote", "remote jobs": "remote",
    "work from home": "remote", "working from home": "remote", "wfh": "remote",
    "home": "remote", "from home": "remote", "home based": "remote",
    "home working": "remote", "online": "remote",
    "hybrid": "hybrid",
    "part time": "part time", "parttime": "part time", "part time work": "part time",
    "part time job": "part time", "evenings": "part time", "weekends": "part time",
    "full time": "full time", "fulltime": "full time",
    "contract": "contract", "contractor": "contract", "temp": "temp",
    "temporary": "temp", "permanent": "permanent", "flexible": "flexible",
}
# "Anything", "any job", "not sure" are not here on purpose: they name no job
# AND no way of working, and the Profile already sends them back as too
# general, with an example (jobseeker/profile.py TOO_GENERAL).

# Titles that are advertised in volume, as a start for somebody who gave none.
# Real advert titles, so the search they produce finds real adverts.
_SUGGEST = {
    "remote": ["customer service advisor", "administrator", "data entry clerk",
               "sales advisor"],
    "hybrid": ["customer service advisor", "administrator", "sales advisor"],
    "part time": ["retail assistant", "customer service advisor",
                  "kitchen assistant", "cleaner"],
}
_GENERAL = ["warehouse operative", "customer service advisor", "administrator",
            "retail assistant"]


def _key(text: str) -> str:
    text = text.lower().replace("-", " ").replace("’", "'")
    text = re.sub(r"[^a-z' /]+", " ", text)
    return " ".join(text.split())


def kind(entry: str) -> str:
    """'remote', 'part time', 'anything'... or '' for a real job title."""
    return _WAYS.get(_key(entry), "")


def split(roles: list[str]) -> tuple[list[str], list[str]]:
    """(the real titles, the ways of working), in the order typed."""
    titles, ways = [], []
    for role in roles:
        way = kind(role)
        if way:
            if way not in ways:
                ways.append(way)
        elif role.strip():
            titles.append(role.strip())
    return titles, ways


def suggestions(ways: list[str], last_title: str = "") -> list[str]:
    """A few titles to tap, the one they last did first."""
    out = []
    last = (last_title or "").strip()
    if last and not kind(last):
        out.append(last.lower())
    for way in ways:
        out += _SUGGEST.get(way, [])
    out += _GENERAL
    seen, picked = set(), []
    for title in out:
        if title not in seen:
            seen.add(title)
            picked.append(title)
    return picked[:4]


def problem(roles: list[str]) -> str:
    """The sentence to show when every entry was a way of working, else ''."""
    titles, ways = split(roles)
    if titles or not ways:
        return ""
    named = [f"“{w.capitalize()}”" for w in ways]
    said = " and ".join(named)
    verb = "is" if len(named) == 1 else "are"
    return (f"{said} {verb} how you'd like to work, not a job title, so "
            "there's nothing to search the job boards for yet. Which job do "
            "you want? Tap one below or type your own.")

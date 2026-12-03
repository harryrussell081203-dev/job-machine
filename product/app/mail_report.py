"""What the mail service did with our emails, per account - and unblocking.

WHY. On 2 December an account asked for its sign-in email seven times in
two hours. The site handed every one to Brevo without an error and none
arrived. Brevo answers "accepted" before it delivers anything, and it
silently drops mail to an address on its block list - one that once
bounced, or once pressed "report spam" - so from the site's side a blocked
address and a delivered one look exactly the same.

Two jobs, run on the website (site_jobs.py), because the mail service only
answers the site's own address:

  mail_report   read only. For each account: Brevo's events for the last
                week (requested, delivered, opened, bounced, blocked,
                spam...) and whether the address is on the block list.
  mail_unblock  takes an account's address OFF the block list, only when
                that account asked for a sign-in in the last day. The
                person is at the screen asking for this email; the block
                is what stands between them and their own account.

The output is read in a public GitHub Actions log, so it names accounts by
number only. Addresses are never printed, and any address inside a bounce
message is replaced before it is.
"""

from __future__ import annotations

import re
import time

import httpx

from . import config, db

API = "https://api.brevo.com/v3"
DAYS = 7
_ADDRESS = re.compile(r"[^\s<>\"']+@[^\s<>\"']+")


def _scrub(text: str) -> str:
    return _ADDRESS.sub("<address>", str(text or ""))[:160]


def _headers() -> dict:
    return {"api-key": config.BREVO_API_KEY, "accept": "application/json"}


def _accounts() -> list[tuple[int, str]]:
    with db.connect() as c:
        rows = c.execute("SELECT id, email FROM users ORDER BY id").fetchall()
    return [(int(r["id"]), (r["email"] or "").strip().lower()) for r in rows]


def _blocked(get=httpx.get) -> dict[str, str]:
    """address -> why Brevo blocks it, for every blocked address."""
    out, offset = {}, 0
    while True:
        r = get(f"{API}/smtp/blockedContacts", headers=_headers(),
                params={"limit": 100, "offset": offset}, timeout=30)
        r.raise_for_status()
        contacts = r.json().get("contacts") or []
        for c in contacts:
            reason = c.get("reason") or {}
            out[(c.get("email") or "").lower()] = (
                reason.get("code") or reason.get("message") or "blocked")
        if len(contacts) < 100 or offset > 2000:
            return out
        offset += 100


def _events(address: str, get=httpx.get) -> list[str]:
    r = get(f"{API}/smtp/statistics/events", headers=_headers(),
            params={"email": address, "days": DAYS, "limit": 50, "sort": "desc"},
            timeout=30)
    r.raise_for_status()
    lines = []
    for e in (r.json().get("events") or [])[:20]:
        line = f"{str(e.get('date', ''))[:16]} {e.get('event', '?')}"
        if e.get("reason"):
            line += f" - {_scrub(e['reason'])}"
        lines.append(line)
    return lines


FREEMAIL = ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com",
            "hotmail.co.uk", "live.com", "live.co.uk", "yahoo.com",
            "yahoo.co.uk", "icloud.com", "me.com", "aol.com", "proton.me",
            "protonmail.com")


def sender(get=httpx.get) -> dict:
    """Where our email says it comes from, and whether that can be trusted
    by the inbox receiving it. Domains only: the address may be personal.

    The usual reason a delivered email is never seen: a From address at
    gmail.com (or any free mail) sent by a service that is not Gmail fails
    the checks Gmail runs on its own domain, and since 2024 Gmail files that
    in Spam. The fix is a From address at a domain we own, authenticated in
    Brevo (DKIM and DMARC records in its DNS)."""
    domain = (config.SMTP_ADDRESS or "").rsplit("@", 1)[-1].lower()
    out = {"from_domain": domain, "from_is_free_mail": domain in FREEMAIL}
    try:
        r = get(f"{API}/senders/domains", headers=_headers(), timeout=30)
        r.raise_for_status()
        out["brevo_domains"] = [
            {"domain": d.get("domain_name") or d.get("domain"),
             "authenticated": d.get("authenticated"),
             "verified": d.get("verified")}
            for d in (r.json().get("domains") or [])]
    except Exception as exc:
        out["brevo_domains"] = f"could not ask: {_scrub(exc)}"
    try:
        r = get(f"{API}/senders", headers=_headers(), timeout=30)
        r.raise_for_status()
        out["brevo_senders"] = [
            {"domain": (x.get("email") or "").rsplit("@", 1)[-1],
             "active": x.get("active")}
            for x in (r.json().get("senders") or [])]
    except Exception as exc:
        out["brevo_senders"] = f"could not ask: {_scrub(exc)}"
    return out


def report(*, get=httpx.get) -> dict:
    if not config.BREVO_API_KEY:
        return {"error": "BREVO_API_KEY is not set on this site"}
    blocked = _blocked(get)
    accounts = {}
    for uid, address in _accounts():
        try:
            events = _events(address, get)
        except Exception as exc:
            events = [f"could not ask: {_scrub(exc)}"]
        entry = {"events": events}
        if address in blocked:
            entry["BLOCKED"] = blocked[address]
        accounts[str(uid)] = entry
    return {"sender": sender(get), "days": DAYS, "blocked_accounts": sorted(
                int(k) for k, v in accounts.items() if "BLOCKED" in v),
            "accounts": accounts}


def _asked_today(address: str, now: float) -> bool:
    """A sign-in asked for this address in the last day (ratelimit rows)."""
    with db.connect() as c:
        row = c.execute(
            "SELECT 1 FROM rate_hits WHERE bucket = ? AND window_at >= ?",
            (f"login:email:{address}", int(now) - 86400)).fetchone()
    return row is not None


def unblock(*, get=httpx.get, delete=httpx.delete, now: float | None = None) -> dict:
    if not config.BREVO_API_KEY:
        return {"error": "BREVO_API_KEY is not set on this site"}
    now = time.time() if now is None else now
    blocked = _blocked(get)
    done, left = {}, {}
    for uid, address in _accounts():
        if address not in blocked:
            continue
        if not _asked_today(address, now):
            left[str(uid)] = f"{blocked[address]} (no sign-in asked today)"
            continue
        r = delete(f"{API}/smtp/blockedContacts/{address}", headers=_headers(),
                   timeout=30)
        if r.status_code in (200, 204):
            done[str(uid)] = f"unblocked (was: {blocked[address]})"
        else:
            left[str(uid)] = f"Brevo refused ({r.status_code}): {_scrub(r.text)}"
    return {"unblocked": done, "still_blocked": left}

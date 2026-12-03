"""Our own domain in Brevo, so mail stops claiming to be from gmail.com.

WHY (3 December). The From address was a gmail.com address sent through
Brevo, and no domain of ours was authenticated there. Gmail files mail that
claims its own domain but is sent by another service in Spam, so sign-in
codes were "delivered" and never seen.

The fix is a From address at recruited.org.uk with the domain authenticated
in Brevo: Brevo's own code, DKIM and DMARC records in our DNS. This job does
Brevo's half, safely repeatable:

  - adds the domain to Brevo if it is not there,
  - returns the DNS records Brevo wants (public values: they end up in DNS),
  - asks Brevo to check them (authenticate),
  - once authenticated, adds a "Recruited <hello@domain>" sender.

The DNS half is done in Cloudflare. Run on the website (site_jobs: Brevo
answers only the site's address), by hand from mail_check.yml.
"""

from __future__ import annotations

from urllib.parse import urlparse

import httpx

from . import config

API = "https://api.brevo.com/v3"


def domain() -> str:
    host = urlparse(config.BASE_URL or "").hostname or ""
    return host[4:] if host.startswith("www.") else host


def sender_address() -> str:
    return f"hello@{domain()}"


def _headers() -> dict:
    return {"api-key": config.BREVO_API_KEY, "accept": "application/json",
            "content-type": "application/json"}


def _details(name: str, get) -> dict | None:
    r = get(f"{API}/senders/domains/{name}", headers=_headers(), timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def run(*, get=httpx.get, post=httpx.post, put=httpx.put) -> dict:
    if not config.BREVO_API_KEY:
        return {"error": "BREVO_API_KEY is not set on this site"}
    name = domain()
    if not name or "." not in name:
        return {"error": f"no domain to add (BASE_URL is {config.BASE_URL!r})"}
    out = {"domain": name}

    info = _details(name, get)
    if info is None:
        r = post(f"{API}/senders/domains", headers=_headers(),
                 json={"name": name}, timeout=30)
        out["added"] = r.status_code in (200, 201)
        if not out["added"]:
            out["error"] = f"Brevo refused to add it ({r.status_code}): {r.text[:300]}"
            return out
        info = _details(name, get) or {}

    if not info.get("authenticated"):
        r = put(f"{API}/senders/domains/{name}/authenticate", headers=_headers(),
                timeout=30)
        out["authenticate_answer"] = f"{r.status_code} {r.text[:200]}"
        info = _details(name, get) or info

    out["authenticated"] = bool(info.get("authenticated"))
    out["verified"] = bool(info.get("verified"))
    out["dns_records"] = info.get("dns_records") or {}

    if out["authenticated"]:
        address = sender_address()
        r = get(f"{API}/senders", headers=_headers(), timeout=30)
        r.raise_for_status()
        have = {(s.get("email") or "").lower() for s in r.json().get("senders") or []}
        if address in have:
            out["sender"] = f"{address} already a sender"
        else:
            r = post(f"{API}/senders", headers=_headers(),
                     json={"name": "Recruited", "email": address}, timeout=30)
            out["sender"] = (f"{address} added" if r.status_code in (200, 201)
                             else f"Brevo refused the sender ({r.status_code}): "
                                  f"{r.text[:200]}")
    return out

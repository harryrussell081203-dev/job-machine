"""Daily emailing jobs, run ON THE WEBSITE when GitHub's schedule says so.

The mail service (Brevo) only takes mail from addresses it has approved, and
a GitHub runner has a different one every run. The first live nudge, on 2
December, was refused for exactly that ("unrecognised IP address") - the
same thing that stopped outreach on 16 October. The weekly tips had the same
flaw, unnoticed only because nobody had been due one yet.

So the GitHub job does not send. It asks the website to run the job, and the
website, whose address is approved because it sends every sign-in link,
does the work with its own database and its own mail route. The caller
holds a token derived from the site's secret, and can only say WHICH of a
fixed list of jobs to run: no addresses, subjects or bodies cross the wire,
so this is not a relay for anything.

  python -m app.site_jobs nudge      (needs BASE_URL and SECRET_KEY)
"""

from __future__ import annotations

import hashlib
import hmac
import sys
import time

from . import config

PATH = "/internal/run/{}"


def _nudge():
    from . import nudge
    return nudge.send_due()


def _tips():
    from . import tips
    return tips.send_due()


def _mailbox():
    from . import mailbox_check
    return mailbox_check.send_due()


def _welcome_back():
    from . import welcome_back
    return welcome_back.send_due()


def _mail_report():
    from . import mail_report
    return mail_report.report()


def _mail_unblock():
    from . import mail_report
    return mail_report.unblock()


def _mail_domain():
    from . import mail_domain
    return mail_domain.run()


def _apology():
    from . import apology
    return apology.send_due()


JOBS = {"nudge": _nudge, "tips": _tips, "mailbox": _mailbox,
        "apology": _apology, "mail_domain": _mail_domain,
        "welcome_back": _welcome_back, "mail_report": _mail_report,
        "mail_unblock": _mail_unblock}


def token(job: str) -> str:
    return hmac.new((config.SECRET_KEY or "").encode(),
                    f"site-job-{job}-v1".encode(), hashlib.sha256).hexdigest()


def run_here(job: str) -> dict:
    """The site end. Raises KeyError for a job that is not on the list."""
    return JOBS[job]()


def ask_site(job: str, *, post=None, pause: float = 20) -> dict:
    """Ask the website to run one job. The free instance may be asleep, so
    the first call can take a minute and is retried."""
    if job not in JOBS:
        raise KeyError(job)
    if post is None:
        import requests
        post = requests.post
    url = config.BASE_URL.rstrip("/") + PATH.format(job)
    last = ""
    for _ in range(3):
        try:
            r = post(url, headers={"Authorization": f"Bearer {token(job)}"},
                     timeout=180)
            status = getattr(r, "status_code", 0)
            if status == 200:
                return r.json()
            last = f"{status} {(getattr(r, 'text', '') or '')[:200]}"
            if status < 500:
                break           # refused on purpose: retrying will not help
        except Exception as exc:
            last = str(exc)
        if pause:
            time.sleep(pause)
    raise RuntimeError(f"the site would not run {job}: {last}")


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in JOBS:
        print(f"usage: python -m app.site_jobs {{{','.join(JOBS)}}}")
        return 2
    if not config.SECRET_KEY or not config.BASE_URL:
        print("::error::SECRET_KEY and BASE_URL must be repository secrets.")
        return 1
    try:
        print(f"[{argv[1]}] {ask_site(argv[1])}")
    except Exception as exc:
        print(f"::error::{exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

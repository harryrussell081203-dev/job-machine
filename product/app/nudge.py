"""One email, the day after sign-up, to an account that never said what job.

Two accounts in November signed in by link and stopped there: no profile, so
no search, so nothing ever happened and nobody told them why. The machine
cannot look for work for somebody who has not said what work, and they had
no way to know that was the one thing missing.

So, once: a short note the day after, saying what is missing and linking
straight back to the six questions. It goes only to the address that made
the account, about that account, which is a service message rather than
marketing. And it goes at most once, ever:

  - only accounts between a day and a week old. A reminder a month later is
    noise, not help.
  - only addresses proved by a sign-in link. An address typed on /start and
    never confirmed may be somebody else's.
  - marked BEFORE sending, and not sent if the mark did not stick. A
    reminder that never arrives costs one sign-up; one that arrives every
    day costs the domain its reputation.
  - a send the mail service REFUSED is tried again on the next run, while
    the account is still inside its week: a refusal means nothing left. A
    send that was cut off halfway, with no answer either way, is not.

Run daily on the website, asked for by .github/workflows/nudge.yml (see
site_jobs.py: the mail service refuses GitHub's addresses). Off:
NUDGE_ENABLED=0.
"""

from __future__ import annotations

from jobseeker import settings

from . import auth, config, db

DAY = 86400
AFTER = 20 * 3600          # "the next day", for a job that fires early
UNTIL = 7 * DAY
KEY = "profile_nudge:{}"

SUBJECT = "Recruited hasn't started looking for you yet"


def enabled() -> bool:
    return settings.flag("NUDGE_ENABLED")


def body(link: str) -> str:
    site = config.BASE_URL
    return f"""You made a Recruited account, but it doesn't know what job you're after yet, so it hasn't searched for anything.

Six quick answers and it starts: the job you want, where you live, your last job, and the least you'd work for. About a minute.

Tap here to answer them (this link signs you in; it works once, for a day):
{link}

If it has expired: {site}/login

Every step in order, with the settings that work best: {site}/guide

This is the only reminder we'll send. If you've changed your mind, ignore it and nothing else will come."""


def due(now: int) -> list[dict]:
    """Accounts a day to a week old with no profile and no nudge yet."""
    with db.connect() as c:
        rows = c.execute(
            "SELECT u.* FROM users u WHERE u.created_at <= ? AND "
            "u.created_at > ? AND NOT EXISTS (SELECT 1 FROM profiles p "
            "WHERE p.user_id = u.id)", (now - AFTER, now - UNTIL)).fetchall()
    out = []
    for row in rows:
        user = dict(row)
        if db.email_unconfirmed(user):
            continue
        mark = db.get_meta(KEY.format(user["id"]))
        if mark and not mark.startswith("failed:"):
            # "sent", or "sending": a send cut off with no answer, which
            # may have arrived, so it is never tried twice.
            continue
        out.append(user)
    return out


def send_due(*, now: int | None = None, send=None) -> dict:
    if not enabled():
        return {"sent": 0, "failed": 0, "reason": "off"}
    now = db.now() if now is None else now
    sent = failed = skipped = 0
    for user in due(now):
        key = KEY.format(user["id"])
        db.set_meta(key, f"sending:{now}")
        if not db.get_meta(key):
            # The mark did not stick, so tomorrow would send it again.
            skipped += 1
            continue
        try:
            link = auth.make_login_link(user["email"], long=True)
            (send or auth.send_app_email)(user["email"], SUBJECT, body(link))
            db.set_meta(key, f"sent:{now}")
            sent += 1
        except Exception as exc:
            db.set_meta(key, f"failed:{now}")
            failed += 1
            print(f"[nudge] could not send to user {user['id']}: {exc}")
    return {"sent": sent, "failed": failed, "skipped": skipped}


def main() -> int:
    db.init()
    print(f"[nudge] {send_due()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

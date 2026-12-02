"""Tell somebody, once, when their mailbox has never let us send.

An account that came from ChatGPT on 22 October did everything right:
profile, CV, its own Gmail connected, automatic sending on. Every check of
that Gmail since has ended "could not reach smtp.gmail.com on port 465:
Connection unexpectedly closed". That is the "could not ask" kind of failure
rather than "wrong password", so the sender quite properly blamed nobody and
tried again next sweep - for six weeks, while sixteen letters piled up
unsent and the person, who had not been back, had no way to know.

Trying again is right for an afternoon. After three days it is a problem
only they can fix, so they are told: one email, saying what is wrong, how
many letters are waiting, and the two ways to fix it.

  - only for a mailbox never once proved to work, with an error recorded,
    connected three or more days ago;
  - once per connection: entering the details again starts a new clock and
    earns one more email if that fails too;
  - marked before sending; a send the mail service refused is tried again
    next run, one cut off with no answer never is (as nudge.py).

Run daily on the website, asked for by .github/workflows/nudge.yml through
site_jobs.py. Off: MAILBOX_CHECK_ENABLED=0.
"""

from __future__ import annotations

from jobseeker import settings

from . import auth, config, db

AFTER = 3 * 86400
KEY = "mailbox_problem:{}:{}"

SUBJECT = "Your job letters are waiting: Recruited can't send from your email"


def enabled() -> bool:
    return settings.flag("MAILBOX_CHECK_ENABLED")


def body(*, address: str, host: str, waiting: int, link: str,
         managed: bool) -> str:
    site = config.BASE_URL
    gmail = "gmail" in (host or "").lower() or "google" in (host or "").lower()
    letters = (f"{waiting} letter{'' if waiting == 1 else 's'} it has written "
               f"for you {'is' if waiting == 1 else 'are'} waiting unsent"
               if waiting else "nothing has been sent from it")
    fix = ("Gmail only lets an app like this in with an app password, not "
           "your normal one. In your Google Account go to Security, then "
           "2-Step Verification, then App passwords. Make one and paste it "
           "in place of your password." if gmail else
           "Check the password. Many email providers need an app password "
           "for this rather than your normal one; your provider's help pages "
           "will say where to make one.")
    other = ("\n\nOr skip the password altogether: on the same page choose to "
             "send from a Recruited address, and replies come to you as "
             "normal." if managed else "")
    return f"""You connected {address} to Recruited so it could send your job letters from your own email. Since then your email provider hasn't let it in, so {letters}.

The fix takes a couple of minutes. {fix}

Sign in here (the link works once, for a day), then open Setup and Mail:
{link}

If it has expired: {site}/login{other}

The whole setup, step by step, with the settings that work best: {site}/guide

Letters more than a couple of weeks old may be for jobs that have gone; you can clear them from your dashboard.

This is the only email we'll send about it."""


def due(now: int) -> list[dict]:
    with db.connect() as c:
        rows = c.execute(
            "SELECT m.user_id, m.address, m.host, m.updated_at, u.email "
            "FROM mail_accounts m JOIN users u ON u.id = m.user_id "
            "WHERE m.verified_at IS NULL AND COALESCE(m.last_error, '') <> '' "
            "AND m.updated_at <= ?", (now - AFTER,)).fetchall()
    out = []
    for row in rows:
        row = dict(row)
        mark = db.get_meta(KEY.format(row["user_id"], row["updated_at"]))
        if mark and not mark.startswith("failed:"):
            continue
        out.append(row)
    return out


def _waiting(user_id: int) -> int:
    with db.connect() as c:
        return int(c.execute("SELECT COUNT(*) AS n FROM drafts WHERE "
                             "user_id = ? AND status = 'draft'",
                             (user_id,)).fetchone()["n"])


def send_due(*, now: int | None = None, send=None) -> dict:
    if not enabled():
        return {"sent": 0, "failed": 0, "reason": "off"}
    now = db.now() if now is None else now
    sent = failed = skipped = 0
    for row in due(now):
        key = KEY.format(row["user_id"], row["updated_at"])
        db.set_meta(key, f"sending:{now}")
        if not db.get_meta(key):
            skipped += 1
            continue
        try:
            text = body(address=row["address"], host=row["host"],
                        waiting=_waiting(row["user_id"]),
                        link=auth.make_login_link(row["email"], long=True),
                        managed=config.managed_mail_available())
            (send or auth.send_app_email)(row["email"], SUBJECT, text)
            db.set_meta(key, f"sent:{now}")
            sent += 1
        except Exception as exc:
            db.set_meta(key, f"failed:{now}")
            failed += 1
            print(f"[mailbox] could not tell user {row['user_id']}: {exc}")
    return {"sent": sent, "failed": failed, "skipped": skipped}

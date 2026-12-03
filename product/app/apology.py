"""One apology to every account, with a way in that works (3 December).

Sign-in emails were reaching Gmail and being filed where people did not look:
an account asked for its code seven times on 2 December, and the mail service
recorded every one as delivered and none as opened. Whatever the cause in a
given inbox, the person on the other end only saw that nothing came.

So every account gets one email: sorry, a sign-in code that works on any
device for a day (typed with the address at /login), a link that does the
same, and how to stop the next one landing in Spam.

Once per account, ever: marked before sending, not sent if the mark did not
stick, a refusal tried again on the next run. Run on the website (site_jobs:
the mail service only takes the site's address), by hand from
.github/workflows/mail_check.yml. Off: APOLOGY_ENABLED=0.
"""

from __future__ import annotations

import html

from jobseeker import settings

from . import auth, config, db

KEY = "apology_2026_12_03:{}"
DAY = 86400
MOST_PER_RUN = 100


def enabled() -> bool:
    return settings.flag("APOLOGY_ENABLED")


def subject(code: str) -> str:
    return f"Sorry - your Recruited sign-in code is {auth.spaced(code)}"


def body(link: str, code: str) -> str:
    site = config.BASE_URL
    return f"""Sorry. Some of our sign-in emails haven't been reaching people - they were landing in Spam or never showing up at all. If you asked for a code and nothing came, that was us, not you.

Here is a way in that works on any device, the app included, for the next 24 hours:

    {auth.spaced(code)}

Go to {site}/login, tap "Already got a code?", and type your email and this code.

Or just tap this link (it works once):
{link}

So the next one arrives: if this email is in Spam or Promotions, mark it "Not spam" or move it to your inbox. From now on every sign-in email has a code you can type on any device.

Sorry again. If you'd rather not have an account any more, delete it here and everything goes: {site}/account/delete"""


def html_body(link: str, code: str) -> str:
    site = html.escape(config.BASE_URL)
    p = 'style="margin:0 0 16px;font-size:16px;line-height:1.5"'
    return (
        '<div style="background:#f5f1e8;padding:28px 18px;font-family:'
        '-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#141414">'
        '<div style="max-width:480px;margin:0 auto">'
        '<p style="margin:0 0 18px;font-weight:800;font-size:20px">recruit'
        '<span style="font-weight:400;color:#56514a">ed</span></p>'
        f'<p {p}><b>Sorry.</b> Some of our sign-in emails haven&rsquo;t been '
        'reaching people. If you asked for a code and nothing came, that was '
        'us, not you.</p>'
        f'<p {p}>Here is a way in that works on any device, the app included, '
        'for the next 24 hours:</p>'
        '<p style="margin:0 0 8px;font:900 36px/1.1 -apple-system,Segoe UI,'
        'Roboto,Helvetica,Arial,sans-serif;letter-spacing:4px">'
        f'{html.escape(auth.spaced(code))}</p>'
        f'<p {p}>At <a href="{site}/login" style="color:#141414">{site}/login</a>, '
        'tap &ldquo;Already got a code?&rdquo; and type your email and this code.</p>'
        f'<p style="margin:0 0 22px"><a href="{html.escape(link)}" '
        'style="display:inline-block;background:#141414;color:#f5f1e8;'
        'text-decoration:none;font-weight:700;font-size:17px;padding:16px 30px;'
        'border-radius:30px">Or just sign in</a></p>'
        f'<p {p}>So the next one arrives: if this is in Spam or Promotions, '
        'mark it &ldquo;Not spam&rdquo; or move it to your inbox.</p>'
        '<p style="margin:22px 0 0;font-size:13px;line-height:1.5;color:#56514a">'
        'Sorry again. If you&rsquo;d rather not have an account any more, '
        f'<a href="{site}/account/delete" style="color:#56514a">delete it '
        'here</a> and everything goes.</p>'
        '</div></div>')


def due() -> list[dict]:
    with db.connect() as c:
        rows = c.execute("SELECT * FROM users ORDER BY id").fetchall()
    out = []
    for row in rows:
        user = dict(row)
        mark = db.get_meta(KEY.format(user["id"]))
        if mark and not mark.startswith("failed:"):
            continue
        out.append(user)
    return out[:MOST_PER_RUN]


def send_due(*, now: int | None = None, send=None) -> dict:
    if not enabled():
        return {"sent": 0, "failed": 0, "reason": "off"}
    now = db.now() if now is None else now
    sent = failed = skipped = 0
    for user in due():
        key = KEY.format(user["id"])
        db.set_meta(key, f"sending:{now}")
        if not db.get_meta(key):
            skipped += 1
            continue
        try:
            jti = auth.new_link_id()
            link = auth.make_login_link(user["email"], jti, long=True)
            code = auth.issue_code(user["email"], jti, ttl=DAY)
            (send or auth.send_app_email)(user["email"], subject(code),
                                          body(link, code),
                                          html_body=html_body(link, code))
            db.set_meta(key, f"sent:{now}")
            sent += 1
        except Exception as exc:
            db.set_meta(key, f"failed:{now}")
            failed += 1
            print(f"[apology] could not send to user {user['id']}: {exc}")
    return {"sent": sent, "failed": failed, "skipped": skipped}

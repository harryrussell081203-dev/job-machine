"""One email to every existing account: a way back in, and what changed.

Written 2 December, when the sign-up, the sign-in and the settings were all
rebuilt in one evening. Fourteen people had accounts; most had not been
back since September and had no easy way to know the door had moved: a
sign-in that now gives a code to type (so it works in the app on the home
screen), and one page to change every setting.

It is a service message about their own account, sent once:

  - only to addresses proved by a sign-in link. One typed on /start and
    never confirmed may be somebody else's.
  - never to the operator (ADMIN_EMAILS); he has seen it.
  - at most once per account, ever: marked BEFORE sending, and not sent if
    the mark did not stick. A refusal from the mail service is tried again
    on the next run; a send cut off with no answer is not.
  - it says how to delete the account, and that nothing like it follows.

Run on the website (site_jobs.py: the mail service refuses GitHub's
addresses), by hand from .github/workflows/welcome_back.yml.
Off: WELCOME_BACK_ENABLED=0.
"""

from __future__ import annotations

import html

from jobseeker import settings

from . import auth, config, db

KEY = "welcome_back_2026_12:{}"
MOST_PER_RUN = 60

SUBJECT = "Signing in to Recruited is easier now"


def enabled() -> bool:
    return settings.flag("WELCOME_BACK_ENABLED")


def body(link: str, has_search: bool) -> str:
    site = config.BASE_URL
    state = ("Your search is set up. You can now change every part of it on "
             f"one page, with sliders: {site}/settings"
             if has_search else
             "It hasn't started looking for you yet, because it doesn't know "
             "the job you want. Five quick taps and it starts.")
    return f"""You have a Recruited account, so here is a quick way back in, and what has changed.

Tap this link and you are signed in (it works once, for a day):
{link}

After that, signing in is a 6-digit code: put your email in at {site}/login, and type the code we send. It works in the app on your home screen too, which a link did not. You stay signed in for six months.

{state}

Every step, with the settings that work best: {site}/guide

This is the only email like this. If you'd rather not have an account any more, delete it here and everything goes: {site}/account/delete"""


def html_body(link: str, has_search: bool) -> str:
    site = html.escape(config.BASE_URL)
    state = (f'Your search is set up. You can now change every part of it on '
             f'<a href="{site}/settings" style="color:#141414">one page, with '
             f'sliders</a>.' if has_search else
             "It hasn&rsquo;t started looking for you yet, because it "
             "doesn&rsquo;t know the job you want. Five quick taps and it "
             "starts.")
    p = 'style="margin:0 0 16px;font-size:16px;line-height:1.5"'
    return (
        '<div style="background:#f5f1e8;padding:28px 18px;font-family:'
        '-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#141414">'
        '<div style="max-width:480px;margin:0 auto">'
        '<p style="margin:0 0 18px;font-weight:800;font-size:20px">recruit'
        '<span style="font-weight:400;color:#56514a">ed</span></p>'
        f'<p {p}>You have a Recruited account, so here is a quick way back '
        'in, and what has changed.</p>'
        f'<p style="margin:0 0 22px"><a href="{html.escape(link)}" '
        'style="display:inline-block;background:#141414;color:#f5f1e8;'
        'text-decoration:none;font-weight:700;font-size:17px;padding:16px 30px;'
        'border-radius:30px">Sign in</a></p>'
        f'<p {p}><b>After that, signing in is a 6-digit code.</b> Put your '
        f'email in at <a href="{site}/login" style="color:#141414">{site}/login</a> '
        'and type the code we send. It works in the app on your home screen '
        'too. You stay signed in for six months.</p>'
        f'<p {p}>{state}</p>'
        f'<p style="margin:22px 0 0;font-size:13px;line-height:1.5;color:#56514a">'
        'The button works once, for a day. This is the only email like this. '
        f'If you&rsquo;d rather not have an account any more, '
        f'<a href="{site}/account/delete" style="color:#56514a">delete it '
        'here</a> and everything goes.</p>'
        '</div></div>')


def due() -> list[dict]:
    with db.connect() as c:
        rows = c.execute("SELECT u.*, EXISTS (SELECT 1 FROM profiles p WHERE "
                         "p.user_id = u.id) AS has_search FROM users u "
                         "ORDER BY u.id").fetchall()
    out = []
    for row in rows:
        user = dict(row)
        if db.email_unconfirmed(user) or config.is_admin(user["email"]):
            continue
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
            link = auth.make_login_link(user["email"], long=True)
            has = bool(user.get("has_search"))
            (send or auth.send_app_email)(user["email"], SUBJECT, body(link, has),
                                          html_body=html_body(link, has))
            db.set_meta(key, f"sent:{now}")
            sent += 1
        except Exception as exc:
            db.set_meta(key, f"failed:{now}")
            failed += 1
            print(f"[welcome_back] could not send to user {user['id']}: {exc}")
    return {"sent": sent, "failed": failed, "skipped": skipped}

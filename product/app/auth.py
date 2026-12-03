"""Sign-in by emailed link. There are no passwords in this system.

A one-person product cannot afford a password breach, and the cheapest way to
never have one is to never hold a password. A link is signed, mailed, valid
for fifteen minutes, and usable once.

Two properties matter and both are enforced rather than assumed:

  - **expiry**, from itsdangerous' timestamp signer
  - **single use**, from a token id burned in the database on first use,
    because a signed link stays valid until it expires and mail gets
    forwarded, scanned and left in browser histories
"""

from __future__ import annotations

import hashlib
import hmac
import html
import re
import secrets
import time
import smtplib
import ssl
from email.message import EmailMessage

import httpx

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from . import config, db

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")

_login_signer = URLSafeTimedSerializer(config.SECRET_KEY, salt="login")
_session_signer = URLSafeTimedSerializer(config.SECRET_KEY, salt="session")


def valid_email(address: str) -> bool:
    return bool(EMAIL_RE.match((address or "").strip()))


# ----------------------------------------------------------------------
# magic links
# ----------------------------------------------------------------------
CONFIRM_LINK_MAX_AGE = 86400


def new_link_id() -> str:
    return secrets.token_urlsafe(16)


def make_login_link(email: str, jti: str = "", *, long: bool = False) -> str:
    """`jti` is passed when something is filed under the link's id first -
    /start's answers - so the link and what it unlocks share one key.

    `long` is for the confirm link sent after an instant sign-up. Nobody is
    waiting on that one with the page open, so fifteen minutes would mostly
    expire unread; it lasts a day instead. It is still single use."""
    payload = {"email": email.strip().lower(), "jti": jti or new_link_id()}
    if long:
        payload["long"] = 1
    token = _login_signer.dumps(payload)
    return f"{config.BASE_URL}/auth/verify?token={token}"


def consume_login_token(token: str) -> str | None:
    """Return the email a valid, unused, unexpired token belongs to."""
    return consume_login(token)[0]


def consume_login(token: str) -> tuple[str | None, str]:
    """(email, link id) for a valid, unused, unexpired token; (None, "")
    otherwise. The id finds anything /start filed under it."""
    try:
        payload, signed_at = _login_signer.loads(
            token, max_age=CONFIRM_LINK_MAX_AGE, return_timestamp=True)
    except SignatureExpired:
        return None, ""
    except BadSignature:
        return None, ""
    if not isinstance(payload, dict):
        return None, ""
    age = time.time() - signed_at.timestamp()
    if not payload.get("long") and age > config.MAGIC_LINK_MAX_AGE:
        return None, ""
    jti, email = payload.get("jti"), payload.get("email")
    if not jti or not email:
        return None, ""
    if not db.claim_token(jti):      # already used
        return None, ""
    return email, jti


# ----------------------------------------------------------------------
# sign-in codes: the same link, as six digits to type
# ----------------------------------------------------------------------
# WHY. A link tapped in a mail app opens the phone's browser, and on an
# iPhone the app on the home screen keeps its own cookies apart from Safari,
# so tapping the link signed people in somewhere they were not. Six digits
# typed into the screen they asked from works anywhere: the app, a laptop
# with the email on a phone, a browser with links switched off.
#
# The code is not a second secret to store. It is derived from the link's
# own id, and the screen that asked holds a signed cookie naming that id,
# so a code only works in the browser that asked for it, for fifteen
# minutes, once - spending it spends the link too, and the other way round.
# Five wrong tries and that code is finished (main.py).
CODE_COOKIE = "login_code"
_code_signer = URLSafeTimedSerializer(config.SECRET_KEY, salt="login-code")


def login_code(email: str, jti: str) -> str:
    mac = hmac.new(config.SECRET_KEY.encode(),
                   f"code:{email.strip().lower()}:{jti}".encode(),
                   hashlib.sha256).digest()
    return f"{int.from_bytes(mac[:8], 'big') % 1_000_000:06d}"


def spaced(code: str) -> str:
    """482913 -> "482 913": easier to read off one screen onto another."""
    return f"{code[:3]} {code[3:]}" if len(code) == 6 else code


def code_cookie(email: str, jti: str) -> str:
    return _code_signer.dumps({"email": email.strip().lower(), "jti": jti})


def read_code_cookie(value: str | None) -> tuple[str, str] | None:
    """(email, link id) the browser is waiting on, or None once it is stale."""
    if not value:
        return None
    try:
        data = _code_signer.loads(value, max_age=config.MAGIC_LINK_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict) or not data.get("email") or not data.get("jti"):
        return None
    return data["email"], data["jti"]


def check_code(email: str, jti: str, typed: str) -> bool:
    digits = re.sub(r"\D", "", typed or "")
    return len(digits) == 6 and hmac.compare_digest(digits, login_code(email, jti))


def issue_code(email: str, jti: str, ttl: int | None = None) -> str:
    """The code for this link, recorded so it also works typed with the
    email address on ANY device (3 December: a code that only worked in the
    window that asked was no use to somebody reading it on their phone and
    signing in on the app). Spent with the link, as one key."""
    ttl = config.MAGIC_LINK_MAX_AGE if ttl is None else ttl
    try:
        db.save_login_code(jti, email, int(time.time()) + int(ttl))
    except Exception:
        pass        # the cookie path still works; never block the email
    return login_code(email, jti)


def find_code(email: str, typed: str) -> str:
    """The link id a code typed with this address belongs to, or ""."""
    for jti in db.live_login_codes(email):
        if check_code(email, jti, typed):
            return jti
    return ""


# ----------------------------------------------------------------------
# sessions
# ----------------------------------------------------------------------
def make_session(user_id: int, epoch: int = 0) -> str:
    return _session_signer.dumps({"uid": user_id, "sv": epoch})


def read_session(cookie: str | None) -> int | None:
    return read_session_epoch(cookie)[0]


def read_session_epoch(cookie: str | None) -> tuple[int | None, int]:
    """(user id, the epoch it was issued in). A cookie made before epochs
    existed reads as epoch 0, which every existing account is still in."""
    if not cookie:
        return None, 0
    try:
        payload = _session_signer.loads(cookie, max_age=config.SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None, 0
    if not isinstance(payload, dict):
        return None, 0
    uid, epoch = payload.get("uid"), payload.get("sv", 0)
    if not isinstance(uid, int):
        return None, 0
    return uid, epoch if isinstance(epoch, int) else 0


# ----------------------------------------------------------------------
# sending the link
# ----------------------------------------------------------------------
SUBJECT = "Your sign-in link"


def subject_for(code: str = "") -> str:
    """The code in the subject, so it can be read off the notification
    without opening the email at all."""
    return f"{spaced(code)} is your Recruited sign-in code" if code else SUBJECT


def _body(link: str, waiting: str = "", code: str = "") -> str:
    """Written for somebody who tapped a link on their phone two minutes ago.

    The old version opened with "Here is your sign-in link", which assumes the
    reader already knows what Recruited is. Plenty do not: they came off a
    story or a forwarded message, gave an address, and are now looking at an
    email from a name they have seen once. Saying what it is, in the first
    line, is the difference between a tap and a report-as-spam - and a spam
    complaint on a young sending domain costs every other customer's link too.
    """
    # Somebody who answered the questions on /start is told the link
    # finishes the job they started, in their own words, which is both the
    # reason to tap it and proof that the email is the one they asked for.
    opening = (f"Tap the link below and your search for {waiting} starts. "
               "There is no password to make up.\n\n" if waiting else
               "Tap the link below and you are signed in to Recruited. There "
               "is no password to make up.\n\n")
    typed = (f"Or sign in anywhere - the app included - with your email and "
             f"this code:\n\n    {spaced(code)}\n\n" if code else "")
    return (opening +
            f"{link}\n\n" + typed +
            "It works once, and it runs out after fifteen minutes. If that "
            "happens, just ask for another one - they are free.\n\n"
            "Recruited finds the real person hiring at a company and writes "
            "to them for you, from your own email address.\n\n"
            "If you did not ask for this, you can ignore it. Nobody can get "
            "in without the link, and it expires on its own.\n")


def _html(link: str, code: str = "", waiting: str = "") -> str:
    """The same email with a button, for mail apps that show HTML.

    The plain text goes too, and says everything this does: the button is a
    convenience over a long address that wraps across four lines on a phone,
    not a second message."""
    head = (f"Tap the button and your search for {html.escape(waiting)} starts."
            if waiting else "Tap the button and you are signed in to Recruited.")
    code_block = (
        '<p style="margin:26px 0 6px;font-size:15px;color:#56514a">Or sign in '
        'anywhere, the app included, with your email and this code at '
        f'{html.escape(config.BASE_URL)}/login:</p>'
        '<p style="margin:0;font:900 34px/1.1 -apple-system,Segoe UI,Roboto,'
        'Helvetica,Arial,sans-serif;letter-spacing:4px;color:#141414">'
        f'{html.escape(spaced(code))}</p>' if code else "")
    return (
        '<div style="background:#f5f1e8;padding:28px 18px;font-family:'
        '-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#141414">'
        '<div style="max-width:460px;margin:0 auto">'
        '<p style="margin:0 0 18px;font-weight:800;font-size:20px;'
        'letter-spacing:-0.5px">recruit<span style="font-weight:400;'
        'color:#56514a">ed</span></p>'
        f'<p style="margin:0 0 22px;font-size:17px;line-height:1.45">{head} '
        'There is no password to make up.</p>'
        f'<a href="{html.escape(link)}" style="display:inline-block;'
        'background:#141414;color:#f5f1e8;text-decoration:none;font-weight:700;'
        'font-size:17px;padding:16px 30px;border-radius:30px">Sign in</a>'
        + code_block +
        '<p style="margin:26px 0 0;font-size:14px;line-height:1.5;color:#56514a">'
        'It works once and runs out after fifteen minutes. If you did not ask '
        'for this, ignore it: nobody can get in without it.</p>'
        '</div></div>')


def _send_over_https(address: str, body: str, *, subject: str = SUBJECT,
                     headers: dict | None = None, reply_to: str = "",
                     sender_name: str = "Recruited", html_body: str = "") -> None:
    """Brevo's transactional endpoint, on 443.

    Exists because a free host may block every SMTP port outright, and a
    blocked port is indistinguishable from a broken mail server until you
    know to look for it.
    """
    try:
        r = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": config.BREVO_API_KEY,
                     "accept": "application/json",
                     "content-type": "application/json"},
            json={"sender": {"email": config.SMTP_ADDRESS,
                             "name": sender_name},
                  "to": [{"email": address}],
                  "subject": subject,
                  "textContent": body,
                  **({"htmlContent": html_body} if html_body else {}),
                  **({"replyTo": {"email": reply_to}} if reply_to else {}),
                  **({"headers": headers} if headers else {})},
            timeout=30)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"could not reach Brevo: {exc}") from exc
    if r.status_code not in (200, 201, 202):
        # The body carries the actual reason - an unverified sender is the
        # usual one, and it is worth seeing rather than guessing.
        raise RuntimeError(
            f"Brevo refused the message ({r.status_code}): {r.text[:300]}")


def _send_over_smtp(address: str, body: str, *, subject: str = SUBJECT,
                    headers: dict | None = None, reply_to: str = "",
                    sender_name: str = "Recruited", html_body: str = "") -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    for name, value in (headers or {}).items():
        msg[name] = value
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["From"] = f"{sender_name} <{config.SMTP_ADDRESS}>"
    msg["To"] = address
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT,
                          context=context, timeout=30) as s:
        s.login(config.SMTP_ADDRESS, config.SMTP_PASSWORD)
        s.send_message(msg)


def send_login_email(address: str, link: str, waiting: str = "",
                     code: str = "") -> None:
    """In development the link goes to the console, so no mail setup is
    needed to work on the app. In production a missing mail configuration is
    an error rather than a silently unsent link."""
    route = config.mail_route()

    if config.DEV and not route:
        print(f"\n  [dev] sign-in link for {address}:\n  {link}\n"
              f"  code: {code}\n", flush=True)
        return
    if not route:
        raise RuntimeError(
            "No way to send mail is configured. Set BREVO_API_KEY with "
            "APP_SMTP_ADDRESS to send over HTTPS, or APP_SMTP_ADDRESS with "
            "APP_SMTP_PASSWORD to send over SMTP. Note that a free Render "
            "web service cannot reach an SMTP port at all.")

    body = _body(link, waiting, code)
    extra = {"subject": subject_for(code), "html_body": _html(link, code, waiting)}
    if route == "brevo":
        _send_over_https(address, body, **extra)
    else:
        _send_over_smtp(address, body, **extra)


CONFIRM_SUBJECT = "Your search has started"


def _confirm_body(link: str, waiting: str = "", code: str = "") -> str:
    """Sent once, after an account was made on /start without a link.

    The person is already in and their search is running, so this asks for
    nothing urgent. It has to work just as well for somebody who never
    signed up - an address anybody can type - so it says plainly that
    ignoring it is safe and that nothing else will follow.
    """
    what = f"Your search for {waiting}" if waiting else "Your job search"
    return (f"{what} has started on Recruited.\n\n"
            "One tap confirms this is your email. It also signs you in on "
            "any other phone or computer:\n\n"
            f"{link}\n\n"
            + (f"Or sign in anywhere - the app included - with your email "
               f"and this code, at {config.BASE_URL}/login:\n\n"
               f"    {spaced(code)}\n\n" if code else "") +
            "The link works once and lasts a day. You can keep using "
            "Recruited without it; you need it before letters go out from a "
            "Recruited address, because employers' replies come here.\n\n"
            "If you did not sign up, ignore this. Nothing else will be sent "
            "to this address unless the link is tapped.\n")


def send_confirm_email(address: str, link: str, waiting: str = "",
                       code: str = "") -> None:
    """The one email an instant sign-up gets, by the same route as links.
    Carries a sign-in code too (3 December): every sign-up gets one."""
    subject = (f"{spaced(code)} is your Recruited sign-in code - your search "
               "has started" if code else CONFIRM_SUBJECT)
    send_app_email(address, subject, _confirm_body(link, waiting, code),
                   html_body=_html(link, code, waiting))


def send_app_email(address: str, subject: str, body: str, *,
                   headers: dict | None = None, reply_to: str = "",
                   sender_name: str = "Recruited", html_body: str = "") -> None:
    """Any email the app sends, by the same route as sign-in links. Raises
    if no route is configured; prints it in development. `reply_to` sends
    answers somewhere a person reads, for mail a person signs."""
    route = config.mail_route()
    if config.DEV and not route:
        print(f"\n  [dev] email to {address}: {subject}\n{body}\n", flush=True)
        return
    if not route:
        raise RuntimeError("No way to send mail is configured.")
    extra = {"reply_to": reply_to, "sender_name": sender_name,
             "html_body": html_body}
    if route == "brevo":
        _send_over_https(address, body, subject=subject, headers=headers,
                         **extra)
    else:
        _send_over_smtp(address, body, subject=subject, headers=headers,
                        **extra)

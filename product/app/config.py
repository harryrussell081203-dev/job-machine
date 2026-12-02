"""Everything the app needs from its environment, in one place.

Nothing here has a default that would let the app run in a state its operator
did not choose. A missing Stripe key is not a reason to quietly hand out free
accounts, and a missing signing secret is not a reason to sign with a
guessable one, so both refuse at import in production instead.
"""

from __future__ import annotations

import os
import secrets


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _flag(name: str, default: bool = False) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


# --- how the app is running -------------------------------------------
# DEV loosens exactly two things: the signing secret may be generated, and
# magic links are printed to the console instead of emailed. Neither is
# survivable in production, so both are gated on this one flag.
DEV = _flag("DEV_MODE", False)

BASE_URL = _env("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
DB_PATH = _env("DB_PATH", "jobmachine.db")

# --- signing ----------------------------------------------------------
# Sessions and magic links are both signed with this. Rotating it logs
# everyone out, which is the correct behaviour after a suspected leak.
SECRET_KEY = _env("SECRET_KEY")
if not SECRET_KEY:
    if not DEV:
        raise RuntimeError(
            "SECRET_KEY is not set. Generate one with:\n"
            "  python -c \"import secrets; print(secrets.token_urlsafe(48))\"")
    SECRET_KEY = secrets.token_urlsafe(48)

MAGIC_LINK_MAX_AGE = 900        # 15 minutes
# Six months. People sign in on a phone and come back weeks later from the
# app on the home screen; every time a session runs out is an email to wait
# for. "Sign out everywhere" (session epochs, db.py) is the way to end one
# early, so a long session is not a session that cannot be ended.
SESSION_MAX_AGE = 60 * 60 * 24 * 182

# --- email that the app itself sends (magic links, receipts) ----------
# Separate from anything a user sends about a job. This is the app talking
# to its own customers.
SMTP_ADDRESS = _env("APP_SMTP_ADDRESS")
SMTP_PASSWORD = _env("APP_SMTP_PASSWORD")
SMTP_HOST = _env("APP_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(_env("APP_SMTP_PORT", "465"))

# Sending over HTTPS instead of SMTP, because a free host may not let the app
# reach an SMTP port at all. Render blocks outbound 25, 465 and 587 on free
# web services, and the failure is a silent thirty-second hang rather than a
# refusal, so it reads as "email is broken" rather than "this plan cannot
# send mail".
#
# Set this and sign-in links go over the Brevo API on 443. Leave it unset and
# the app falls back to SMTP, which is right locally and on a paid instance.
# APP_SMTP_ADDRESS is still required either way: it is the From address, and
# it must be a sender you have verified with Brevo.
BREVO_API_KEY = _env("BREVO_API_KEY")


def mail_route() -> str:
    """Which way sign-in email leaves the app, or "" if it cannot."""
    if BREVO_API_KEY and SMTP_ADDRESS:
        return "brevo"
    if SMTP_ADDRESS and SMTP_PASSWORD:
        return "smtp"
    return ""

# --- billing ----------------------------------------------------------
STRIPE_SECRET_KEY = _env("STRIPE_SECRET_KEY")
STRIPE_PRICE_ID = _env("STRIPE_PRICE_ID")
STRIPE_WEBHOOK_SECRET = _env("STRIPE_WEBHOOK_SECRET")

# A Stripe Payment Link (https://buy.stripe.com/...), configured in the Stripe
# dashboard rather than in code. Setting this is the shortest route to taking
# money: no secret key is needed, because the app never calls the Stripe API -
# it just sends the customer to a page Stripe already hosts.
#
# The webhook secret is still required. Access is granted only by a verified
# webhook, and that does not change because the checkout page came from a link.
STRIPE_PAYMENT_LINK = _env("STRIPE_PAYMENT_LINK")

# How long a ONE-OFF payment buys. Ignored for subscriptions, which carry
# their own period end from Stripe.
#
# There is no right answer Stripe can tell us here: a single payment says
# nothing about how long it was meant to last. Thirty days is the assumption,
# and it is deliberately not "forever" - granting lifetime access to one
# payment is the expensive way to discover the link was set up wrong.
ONE_OFF_ACCESS_DAYS = int(_env("ONE_OFF_ACCESS_DAYS", "30"))

# With billing switched off every signed-in account is treated as paid. It
# exists so the app can be developed and demoed without Stripe, and it is
# refused in production precisely because "the paywall was off" is not a
# mistake anyone notices from the outside.
BILLING_ENABLED = _flag("BILLING_ENABLED", True)

# People you have simply given the app to: friends, testers, the first few
# users who were never going to be charged. Their email addresses go here, in
# one comma-separated list, and the paywall opens for them.
#
# It lives in the environment rather than the database on purpose. Stripe
# owns every other route into subscription_status, so a comp written into
# that column can be quietly overwritten by a later webhook for the same
# person. Nothing writes here except a human, which is what "permanent"
# has to mean. It is also one list you can read, so you can always answer
# "who is not paying me" without a query.
FREE_ACCESS_EMAILS = frozenset(
    part.strip().lower()
    for part in _env("FREE_ACCESS_EMAILS").split(",")
    if part.strip()
)

# Who may see /admin, which lists every customer by email alongside what they
# have and have not done. Same shape as the list above and for the same
# reasons, but this one grants sight of other people rather than access for
# oneself, so it is deliberately a separate setting: being given the app free
# is not a reason to be shown everybody else's account.
#
# Empty means nobody, including the person who deployed it. A page that lists
# your customers must fail closed - the failure mode of a default is that it
# is never noticed until it is found by somebody else.
ADMIN_EMAILS = frozenset(
    part.strip().lower()
    for part in _env("ADMIN_EMAILS").split(",")
    if part.strip()
)


def is_admin(email: str) -> bool:
    return bool(email) and email.strip().lower() in ADMIN_EMAILS


# How many people may sign up free before the paywall applies to everybody
# else. Unlike FREE_ACCESS_EMAILS, which names people you already know, these
# are places rather than invitations: the first N accounts to exist take them,
# whoever they turn out to be, and then they are gone.
#
# It exists so a launch can be opened and closed without anybody watching it.
# Zero, the default, means the paywall applies from the first signup.
FREE_SPOTS = int(_env("FREE_SPOTS", "0") or 0)


# --- how hard the machine is allowed to go ----------------------------
# The most letters a day the plain control offers. It is not a licence tier
# and it is not meanness: it is the number above which the user's own mailbox
# starts to look compromised. Gmail will accept five hundred; Gmail's spam
# scoring will not forgive them. A personal address sending cold mail all day
# gets its reputation shot, and the person who pays for that is the customer,
# whose letters then land in spam for every employer including the good ones.
#
# It also never binds in practice. One trade, a handful of towns, listings
# under a couple of days old - that is five to fifteen a day on a good day,
# not twenty-five. Anybody who needs more than this is casting so wide that
# the extra letters are going to generic inboxes, which the app's own numbers
# say reply at 10% against 38% for a named human. Volume past this point
# lowers the reply rate and the sender's reputation at the same time.
MAX_DAILY_CAP = 25

# Past the recommended number, but only for somebody who said so on purpose.
# It is their mailbox and their call, and a product that refuses a considered
# decision is being paternalistic rather than careful. What it must not be is
# a number somebody reaches by mistyping, so it costs a deliberate tick and
# carries the warning next to it.
#
# There is still a ceiling, because past a provider's own daily limit the
# sends simply fail: Gmail cuts a free account off at 500 a day and locks it
# for 24 hours, Outlook at 300. A hundred stays clear of both even alongside
# the person's ordinary use of their own mailbox, so the worst case is a
# reputation they chose to risk rather than an account they cannot get into.
ABSOLUTE_DAILY_CAP = 100

# The furthest back a search may reach. A month is already generous: a listing
# that old is usually filled or buried, and the reply rate falls off with age
# the same way it falls off with a generic inbox. It exists for the new
# account with an empty queue that wants to catch up once.
MAX_SEARCH_DAYS = 30

# What the "how far back" control offers. Days, and the label beside each.
SEARCH_WINDOWS = [
    (1, "Today and yesterday"),
    (2, "Last 2 days"),
    (3, "Last 3 days"),
    (7, "Last week"),
    (14, "Last 2 weeks"),
    (30, "Last month"),
]

# How good a match a listing must score (out of 100) before a letter is
# written. 70 is what the scorer has always used. Somebody after stopgap work
# while they wait on something else wants the near misses too: a 60 is
# usually a fair fit whose advert left the pay out. Below 50 the scorer is
# saying "wrong job", and a letter for one of those does the person harm.
DEFAULT_MATCH_BAR = 70
MIN_MATCH_BAR = 50
MAX_MATCH_BAR = 90
MATCH_BARS = [
    (80, "Close matches only"),
    (70, "Good matches (recommended)"),
    (60, "Wider: near misses too, for stopgap or interim work"),
]


def check_billing_config() -> None:
    """Refuse to start the WEB APP if it can take money but cannot honour it.

    Called from main.py at import, so a misconfigured website still dies at
    boot rather than at the moment somebody tries to pay. That protection is
    the point and it has not changed.

    What changed is who it applies to. This used to run at the bottom of this
    module, so it fired for anything that imported config at all - including
    the scheduled sweep, which does not sell anything. It sends letters for
    people who have ALREADY paid, on hardware that has no business holding a
    Stripe secret key. Requiring one there would have meant copying the keys
    to a second place for a process that never calls Stripe, and every extra
    copy of a payment credential is a place it can leak from.

    Note what is deliberately NOT relaxed: BILLING_ENABLED itself. The sweep
    still reads it, and is_paid() and paid_user_ids() still turn on it. If the
    sweep ran with the paywall off while the website had it on, every account
    would count as paid and letters would go out for people who never paid -
    so the sweep prints which mode it is in, and the two must agree.
    """
    if not BILLING_ENABLED or DEV:
        return
    if STRIPE_PAYMENT_LINK:
        # Link mode: no API calls, so no secret key. The webhook is still what
        # opens the app, so it is still mandatory.
        required = (("STRIPE_WEBHOOK_SECRET", STRIPE_WEBHOOK_SECRET),)
    else:
        required = (("STRIPE_SECRET_KEY", STRIPE_SECRET_KEY),
                    ("STRIPE_PRICE_ID", STRIPE_PRICE_ID),
                    ("STRIPE_WEBHOOK_SECRET", STRIPE_WEBHOOK_SECRET))
    missing = [n for n, v in required if not v]
    if missing:
        raise RuntimeError(
            f"billing is on but {', '.join(missing)} not set. Set them, or set "
            "STRIPE_PAYMENT_LINK to use a Stripe Payment Link instead, or "
            "BILLING_ENABLED=0 to run without a paywall.")


def payment_link_for(user_id: int) -> str:
    """The payment link with this user stamped on it.

    client_reference_id is how a Payment Link payment gets tied back to an
    account: Stripe echoes it on checkout.session.completed, which is the only
    thing that opens the app. Without it a payment arrives from nobody in
    particular and cannot be honoured.
    """
    join = "&" if "?" in STRIPE_PAYMENT_LINK else "?"
    return f"{STRIPE_PAYMENT_LINK}{join}client_reference_id={user_id}"

# --- the job search itself --------------------------------------------
ADZUNA_APP_ID = _env("ADZUNA_APP_ID")
ADZUNA_APP_KEY = _env("ADZUNA_APP_KEY")
REED_API_KEY = _env("REED_API_KEY")
GEMINI_API_KEY = _env("GEMINI_API_KEY")

# --- delivery ---------------------------------------------------------
# "handoff"  - the app drafts; the user sends from their own mail client.
# "smtp"     - the app sends using credentials the user supplied.
#
# handoff is the default on purpose. See delivery.py for why that is a
# product decision rather than a limitation.
DELIVERY_MODE = _env("DELIVERY_MODE", "handoff")

PRICE_LABEL = _env("PRICE_LABEL", "£9 a month")

# --- who is responsible for the data ----------------------------------
# UK GDPR requires the controller to be identifiable and contactable on the
# privacy notice. These are configuration rather than constants because the
# operator is a person: hard-coding a name and a home address into a public
# repository is how one ends up indexed.
#
# An email address is enough for the notice itself. The full trading address
# is a separate matter between the operator and the ICO register.
CONTROLLER_NAME = _env("CONTROLLER_NAME", "the operator of this site")
CONTACT_EMAIL = _env("CONTACT_EMAIL")
CONTROLLER_LOCATION = _env("CONTROLLER_LOCATION", "the United Kingdom")

# The ICO data protection register entry, e.g. "ZB123456".
#
# Optional, and empty until there is a real one, because the number is the
# whole value of printing it: anybody can look it up on the ICO's public
# register and see the registration is genuine. A made-up or placeholder one
# on a page asking for a CV and a mailbox password would be worse than saying
# nothing at all - it is the same rule as never guessing an email address,
# applied to a claim about ourselves.
ICO_REGISTRATION = _env("ICO_REGISTRATION")

# The date the published terms and privacy notice last changed in substance.
# Set by hand when they do - a notice that silently rewrites itself is worse
# than one that is out of date, because nobody can say what they agreed to.
LEGAL_UPDATED = _env("LEGAL_UPDATED", "6 September 2026")

# --- a Recruited sending address -------------------------------------
# The alternative to handing us an app password for the mailbox you use for
# everything. We issue you an address here, letters send from it, and replies
# go straight to your real inbox because Reply-To carries it. Your own address
# is never used to send, so it cannot be damaged by this.
#
# A SUBDOMAIN, not the apex, and that is the important part. Sending
# reputation is per-domain, so a bad run by one user must not be able to take
# down the marketing site's mail, the operator's own address, or the sign-in
# links that let anybody in at all. mail.recruited.org.uk can be burned and
# replaced; recruited.org.uk cannot.
MANAGED_MAIL_DOMAIN = _env("MANAGED_MAIL_DOMAIN")

# Resend speaks SMTP - smtp.resend.com, username "resend", password the API
# key - so this reuses the same send path as a user's own mailbox rather than
# adding a second one that could drift from it.
MANAGED_MAIL_HOST = _env("MANAGED_MAIL_HOST", "smtp.resend.com")
MANAGED_MAIL_PORT = int(_env("MANAGED_MAIL_PORT", "465"))
MANAGED_MAIL_USERNAME = _env("MANAGED_MAIL_USERNAME", "resend")
MANAGED_MAIL_KEY = _env("MANAGED_MAIL_KEY")

# The provider's own ceiling, not a product decision. Resend's free tier
# allows 100 a day across the whole account, and going over it does not
# degrade politely - it rejects. Every user sending from a Recruited
# address draws on this one pool, so it is enforced before the send rather
# than discovered from a bounce.
MANAGED_MAIL_DAILY_CAP = int(_env("MANAGED_MAIL_DAILY_CAP", "100"))


def managed_mail_available() -> bool:
    """Whether we can issue addresses at all.

    Both halves are needed and neither has a safe default: without the domain
    there is nowhere to issue an address, and without the key nothing can be
    sent from it. Unset, the option is simply not offered - the same way
    automatic sending hides itself when there is no CREDENTIAL_KEY, rather
    than presenting a choice that fails later.
    """
    return bool(MANAGED_MAIL_DOMAIN and MANAGED_MAIL_KEY)


# IndexNow: an open protocol for telling Bing, Yandex and Seznam that a page
# changed, instead of waiting for a crawl. No account and no registration -
# the key is any 8-128 character hex string you choose, served as
# <key>.txt at the site root so the engine can confirm you own the domain.
#
#   python -c "import secrets; print(secrets.token_hex(16))"
#
# The key is public by design (it is served at /<key>.txt for anyone to
# read), so it lives here rather than in a secret: the web app and the daily
# directory builder on GitHub then use the same one without either needing a
# setting. It was unset on the live site until 16 October 2026, and every
# boot logged "[indexnow] off". INDEXNOW_KEY overrides it; set it to an empty
# string to switch the feature off.
INDEXNOW_DEFAULT_KEY = "110281611218a7bf3df0c75b3eeb98f0"
_indexnow_raw = os.environ.get("INDEXNOW_KEY")
INDEXNOW_KEY = (INDEXNOW_DEFAULT_KEY if _indexnow_raw is None
                else _indexnow_raw.strip())

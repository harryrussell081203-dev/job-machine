"""The app: sign in, pay, describe your search, work your drafts.

Run it:

    cd product
    DEV_MODE=1 BILLING_ENABLED=0 uvicorn app.main:app --reload

In that mode sign-in links print to the console and the paywall is open, so
the whole thing can be clicked through with no Stripe account and no mail
configuration.
"""

from __future__ import annotations

import datetime
import logging
import math
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import (HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # so `jobseeker` imports

from jobseeker.pipeline import contacts, discover  # noqa: E402
from jobseeker.profile import Profile, ProfileError, Role  # noqa: E402
# Underscored, and imported anyway on purpose: it is the pipeline's own answer
# to "is this a searchable place", and seeding a search area out of a CV has to
# use that answer rather than a second copy of it that can drift from it.
from jobseeker.profile import _not_a_place  # noqa: E402

from . import funnel  # noqa: E402
from . import work_words  # noqa: E402
from . import letter_check, push, referrals, telegram  # noqa: E402
from jobseeker import settings  # noqa: E402
from . import attribution  # noqa: E402
from . import admin as adminlib  # noqa: E402
from . import answers as answerlib  # noqa: E402
from . import auth, autosend, billing, config, cv as cvlib, db, delivery, ratelimit, vault  # noqa: E402
from . import indexnow  # noqa: E402
from . import directory  # noqa: E402
from . import hubs  # noqa: E402
from . import learning  # noqa: E402
from . import proof  # noqa: E402
from . import recruiters as recruiterlib  # noqa: E402
from . import runner  # noqa: E402
from . import search_console  # noqa: E402
from jobseeker.names import company_key  # noqa: E402
from . import study  # noqa: E402
from . import track_record  # noqa: E402
from . import understood  # noqa: E402
from . import pulse  # noqa: E402
from . import journey  # noqa: E402
from . import views  # noqa: E402

log = logging.getLogger("recruited")

# The website is the half that takes money, so it is the half that must not
# start if it cannot honour a payment. Deliberately at import rather than in a
# startup hook: a process that cannot serve checkout should never bind a port.
config.check_billing_config()

# Error reports, if SENTRY_DSN is set; nothing at all if not. See errors.py.
from . import errors as _errors  # noqa: E402
_errors.start("web")

app = FastAPI(title="Recruited", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


def _asset_version() -> str:
    """A token that changes whenever the stylesheet does.

    The typeface and the rewritten landing page went live correctly and Harry
    still saw the old page, because /static/style.css goes out with no
    Cache-Control header at all. A browser given no instruction invents one -
    usually a tenth of the file's age - so a returning visitor keeps the old
    stylesheet for hours after a deploy, and the newer the file the longer
    they keep it.

    Appending this to the href means a changed stylesheet is a changed URL,
    which no cache can match. Nothing else is needed: the content is what
    versions it, so there is no number for anybody to remember to bump.

    From the file's own modification time rather than a hash, because the
    whole point is to cost nothing on a cold start, and a deploy rewrites
    every mtime. Falls back to a constant if the file cannot be stat-ed, in
    which case caching behaves exactly as it does today rather than breaking.
    """
    try:
        return str(int((HERE / "static" / "style.css").stat().st_mtime))
    except OSError:
        return "0"


ASSET_VERSION = _asset_version()


def _ago(stamp) -> str:
    """"twenty minutes ago", not "2026-09-15 08:53".

    A timestamp makes the reader do arithmetic to answer the only question
    they actually have, which is whether this thing is still alive. Rounded
    deliberately: "about an hour ago" is as much precision as the answer to
    that question needs, and pretending to more of it from a schedule that
    runs late anyway would be false confidence.
    """
    try:
        seconds = db.now() - int(stamp or 0)
    except (TypeError, ValueError):
        return ""
    if not stamp or seconds < 0:
        return ""
    if seconds < 90:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} minutes ago"
    hours = minutes // 60
    if hours < 24:
        return "about an hour ago" if hours == 1 else f"{hours} hours ago"
    days = hours // 24
    return "yesterday" if days == 1 else f"{days} days ago"


templates.env.filters["ago"] = _ago


def _datefmt(stamp) -> str:
    """A unix time as "2 October 2026", in UK time."""
    try:
        when = datetime.datetime.fromtimestamp(int(stamp), datetime.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return f"{when.day} {when:%B %Y}"


templates.env.filters["datefmt"] = _datefmt

SESSION_COOKIE = "jm_session"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    ratelimit.init()
    # Told once per deploy that adds pages, or per day the figures move -
    # never on an ordinary wake from sleep, because the fingerprint has not
    # changed. See indexnow.submit_if_changed. From a thread, after startup:
    # the engine checks the key by fetching it from this site, and a site
    # still inside startup cannot answer.
    if indexnow.available():
        start_announcing()
    else:
        print("[indexnow] off")
    # The Telegram bot's webhook, registered once per token and address.
    # Dormant without a token; cannot raise. See telegram.py.
    print(f"[telegram] {telegram.register(get_meta=db.get_meta, set_meta=db.set_meta)}")
    yield


app.router.lifespan_context = lifespan

# How long after startup the page list goes to IndexNow, so the site is
# already answering when the engine fetches the key file.
ANNOUNCE_AFTER = 20


def start_announcing() -> None:
    threading.Thread(target=announce_pages, daemon=True,
                     name="indexnow").start()


def announce_pages(delay: float = ANNOUNCE_AFTER) -> str:
    """Send the public page list to IndexNow if it changed. Never raises:
    it runs on its own thread and nothing waits for it."""
    time.sleep(delay)
    try:
        said = indexnow.submit_if_changed(
            public_urls(), get_meta=db.get_meta, set_meta=db.set_meta)
    except Exception as exc:  # noqa: BLE001 - a thread nobody joins
        said = f"failed: {type(exc).__name__}"
    print(f"[indexnow] {said}")
    return said


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def current_user(request: Request):
    """The signed-in user, and the one place that knows somebody came back.

    The touch lives here rather than in middleware for the same reason the
    view counter lives in render(): this is the single door every
    authenticated request already goes through, so static files, redirects
    and the health check cannot be mistaken for a person using the app.

    It is throttled in db.touch_user, so a screen polled every few seconds
    costs one write a quarter of an hour rather than one a poll.
    """
    uid, epoch = auth.read_session_epoch(request.cookies.get(SESSION_COOKIE))
    if not uid:
        return None
    user = db.get_user(uid)
    # Signed out by an address being confirmed: see db.confirm_email.
    if user and epoch != db.session_epoch(user):
        return None
    if user:
        db.touch_user(user["id"], user["last_seen_at"])
    return user


def render(request: Request, template: str, **ctx):
    user = ctx.pop("user", None)
    if user is None:
        user = current_user(request)
    # Counted here rather than in middleware because this is already the one
    # door every HTML page goes through, which means static files, redirects
    # and the health check cannot accidentally be counted as readers.
    #
    # GET only, deliberately. render() also answers a POST - /find returns its
    # results through it - and counting those would make one person who pasted
    # an advert look like two arrivals, inflating the exact number this exists
    # to measure honestly.
    #
    # Guarded at both ends of the chain, like the progress bar. record() keeps
    # its own failures to itself, but the path and header reads happen out
    # here, and a counter is never worth a blank page.
    if request.method == "GET":
        try:
            views.record(request.url.path,
                         user_agent=request.headers.get("user-agent", ""),
                         referer=request.headers.get("referer", ""),
                         host=request.headers.get("host", ""))
        except Exception:
            pass
        # A journey step, for a visitor who accepted the cookie. Nothing
        # at all for anybody who did not, or has not been asked yet.
        journey.record_request(request, "view")
    response = templates.TemplateResponse(
        request, template,
        {"user": user, "paid": db.is_paid(user), "config": config,
         "tools_on": tools_on(),
         "sentry_on": bool(settings.text("SENTRY_DSN")),
         "tips_on": settings.flag("TIPS_ENABLED"),
         "companies_house_on": bool(settings.text("COMPANIES_HOUSE_API_KEY")),
         "telegram_bot": (telegram.username()
                          if telegram.enabled() else ""),
         "site_verification": {
             "google": settings.text("GOOGLE_SITE_VERIFICATION"),
             "bing": settings.text("BING_SITE_VERIFICATION")},
         "is_admin": bool(user and config.is_admin(user["email"])),
         # Every page, because the meta description in base.html quotes it and
         # base.html is every page. Cached on the file's mtime, so this is a
         # dictionary lookup rather than a read. None if nothing is published,
         # and each template is written to make no claim in that case.
         "record": track_record.read(),
         # Appended to the stylesheet's URL so a changed file is a changed
         # URL. See _asset_version for the deploy this was invisible on.
         "asset_version": ASSET_VERSION,
         # Whether to ask about the analytics cookie: only while there is
         # no answer yet, and never to somebody signed in on the dashboard
         # side, where it would be in the way of the work.
         "consent_asked": bool(journey.consent(request)),
         "consent_yes": journey.consent(request) == "yes",
         "headline": journey.headline(request), **ctx})
    # First touch, here, because this is the same single door: a campaign tag
    # has to be read on the page somebody LANDS on, not where they sign up.
    # By the time they tap the link in their inbox the request carries no
    # referrer and no campaign, so reading it there reports every user as
    # direct - including the ones a channel worked for. See attribution.py.
    #
    # Wrapped, and after the response exists, for the same reason the counter
    # above is: knowing where a visitor came from is never worth a blank page.
    if request.method == "GET":
        try:
            attribution.stamp(request, response)
        except Exception:
            pass
    return response


def needs_login(request: Request | None = None):
    """Where an anonymous visitor goes when they ask for a private screen.

    The landing page, NOT the sign-in form, and the reason is 27 people.

    The Snapchat story linked to /dashboard?utm_source=snapchat - somebody
    copied the address out of their own browser while signed in and looking at
    it, which is the most natural mistake there is. Every stranger who tapped
    that link was bounced straight to a form asking for their email address,
    for a product they had never heard of, having never seen the front page,
    the method or a single number. Twenty-seven of them. Three signed up.

    A person who already has an account loses almost nothing: the landing page
    leads with "Start free", which is the same form one tap later. A person
    who has never been here gains the entire argument. So the default is the
    page that explains what this is.

    Kept as a redirect rather than rendering the landing page in place,
    because the address in the bar has to stop saying /dashboard - otherwise
    a refresh, a share or a back button lands them right back on the wall.
    """
    return RedirectResponse("/", status_code=303)


# ----------------------------------------------------------------------
# public
# ----------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    if current_user(request):
        return RedirectResponse("/dashboard", status_code=303)
    return render(request, "landing.html", spots_left=db.free_spots_left(),
                  proof=proof.summary())


# ----------------------------------------------------------------------
# the free tool
# ----------------------------------------------------------------------
# Paste a job advert, find out whether there is a real person to write to.
#
# It exists to be given away. The hardest and most valuable thing this
# product does is find an address nobody guessed, and no amount of landing
# copy demonstrates that as well as doing it once, for free, on an advert
# the visitor chose themselves.
#
# Deliberately it reads only the pasted text. It does not look the company
# up and it does not fetch anything, which means: no API cost, no scraping
# somebody else's site on an anonymous stranger's say-so, nothing that can
# be pointed at a third party as a denial of service, and no request that
# can sit for ten seconds holding the one worker this app has. The site
# lookup is the part you sign up for.
FIND_PER_IP = (30, 3600)
MAX_ADVERT = 20_000        # a long advert is 5k; past this it is an attack


# The search result snippet for /find. Says what the page does in the words
# people search with, because "Who to write to" said nothing to a stranger.
FIND_DESCRIPTION = ("Type a company's name or paste a job advert, and get the "
                    "real email address the employer published, ranked. "
                    "Never guessed. Free, no account.")


@app.get("/find", response_class=HTMLResponse)
def find_form(request: Request):
    # ?company= fills the box, for links that already know the employer (the
    # browser extension, on a job advert). It only fills it: the lookup reads
    # a company's website, so it waits for the person to press the button.
    company = " ".join(request.query_params.get("company", "").split())[:160]
    return render(request, "find.html", og_description=FIND_DESCRIPTION,
                  company=company)


# Looking a company up reads its website, so it is rationed harder than an
# advert, which is only text the visitor already has: per visitor, and for
# the whole site, so the free page can never become a way to hammer small
# firms' websites.
COMPANY_PER_IP = (15, 3600)
COMPANY_ALL = (300, 3600)


@app.post("/find", response_class=HTMLResponse)
def find_submit(request: Request, advert: str = Form(""),
                company: str = Form("")):
    """By company name, by advert, or both.

    Sync on purpose: a company lookup waits on other sites for up to twenty
    seconds, and FastAPI runs a plain function in its thread pool, so that
    wait never holds up anybody else's page.
    """
    advert = (advert or "")[:MAX_ADVERT]
    company = (company or "").strip()[:160]
    if not advert.strip() and not company:
        return render(request, "find.html",
                      error="Type the company's name, or paste the advert.")

    ip = ratelimit.client_ip(request)
    limit, window = FIND_PER_IP
    if not ratelimit.hit(f"find:ip:{ip}", limit=limit, window=window):
        return render(request, "find.html", advert=advert, company=company,
                      error="That is a lot of searches in an hour. Try again "
                            "later, or sign up and let it run on its own.")

    from_advert = contacts.clean_emails(discover.emails_in(advert))
    looked_up = None
    if company:
        per_ip, per_ip_window = COMPANY_PER_IP
        everyone, everyone_window = COMPANY_ALL
        if not (ratelimit.hit(f"find:company:{ip}", limit=per_ip,
                              window=per_ip_window)
                and ratelimit.hit("find:company:all", limit=everyone,
                                  window=everyone_window)):
            return render(request, "find.html", advert=advert,
                          company=company,
                          error="Company lookups are busy right now. Paste "
                                "the advert instead, or try again later.")
        from . import company_lookup
        looked_up = company_lookup.lookup(company, store=db._PlaceCache())

    from_site = [e for e in (looked_up or {}).get("emails", [])
                 if e not in from_advert]
    found = contacts.rank(from_advert + from_site)
    for c in found:
        c["source"] = "the advert" if c["email"] in from_advert else \
            "their website"

    mode = ("both" if company and advert.strip()
            else "company" if company else "advert")
    if found:
        ended = "found"
    elif company and not (looked_up or {}).get("domain"):
        ended = "no-site"       # couldn't be sure which website is theirs
    else:
        ended = "none"
    try:
        views.outcome(f"find:{mode}:{ended}",
                      user_agent=request.headers.get("user-agent", ""))
    except Exception:
        pass

    from jobseeker import companies_house
    directors = (companies_house.directors(company)
                 if company and companies_house.enabled() else [])
    from . import find_letter
    return render(request, "find.html", advert=advert, found=found,
                  searched=True, company=company, directors=directors,
                  looked_up=looked_up, letter_on=find_letter.enabled())


LETTER_PER_IP = (5, 3600)
LETTER_ALL = (150, 86400)


@app.post("/find/letter", response_class=HTMLResponse)
def find_letter_route(request: Request, to: str = Form(""),
                      company: str = Form(""), advert: str = Form(""),
                      job: str = Form(""), about: str = Form(""),
                      greet: str = Form(""), name: str = Form(""),
                      phone: str = Form("")):
    """The letter to the address /find just found, with no account. Nothing
    typed here is stored. See find_letter.py."""
    from . import find_letter
    to = (to or "").strip()[:200]
    if not find_letter.enabled() or "@" not in to:
        return RedirectResponse("/find", status_code=303)
    form = {"to": to, "company": company[:160], "advert": advert[:MAX_ADVERT],
            "job": job[:80], "about": about[:600], "greet": greet[:40],
            "name": name[:60], "phone": phone[:30]}

    def again(error):
        return render(request, "find_letter.html", form=form, error=error)

    if not about.strip():
        return again("Write a line or two about what you've done, so the "
                     "letter has something true to say.")
    ip = ratelimit.client_ip(request)
    per_ip, per_ip_window = LETTER_PER_IP
    everyone, everyone_window = LETTER_ALL
    if not (ratelimit.hit(f"letter:ip:{ip}", limit=per_ip,
                          window=per_ip_window)
            and ratelimit.hit("letter:all", limit=everyone,
                              window=everyone_window)):
        return again("That's a lot of letters for now. Try again later, or "
                     "start free and it writes them for you every weekday.")
    letter = None
    try:
        from .ai import gemini_now
        letter = find_letter.write(job=job, company=company, about=about,
                                   advert=advert, greet=greet, name=name,
                                   phone=phone, ai=gemini_now)
    except Exception as exc:
        log.info("find letter: %s", exc)
    try:
        views.outcome(f"letter:{'written' if letter else 'failed'}",
                      user_agent=request.headers.get("user-agent", ""))
    except Exception:
        pass
    if not letter:
        return again("Couldn't write it just now. Try again in a minute, or "
                     "use the 60 to 90 word shape below and write it "
                     "yourself.")
    return render(request, "find_letter.html", form=form, letter=letter,
                  mailto=delivery.mailto_link(to, letter["subject"],
                                              letter["body"]),
                  gmail=delivery.gmail_compose_link(to, letter["subject"],
                                                    letter["body"]))


@app.post("/telegram/{secret}")
async def telegram_webhook(request: Request, secret: str):
    """Telegram's webhook. The path and the header are both derived from the
    bot token, so a request without the token gets a 404 and learns nothing.
    The reply rides back in this response; nothing is sent from here."""
    import hmac
    if (not telegram.enabled()
            or not hmac.compare_digest(secret, telegram.path_secret())
            or not hmac.compare_digest(
                request.headers.get("x-telegram-bot-api-secret-token", ""),
                telegram.header_secret())):
        return PlainTextResponse("Not found", status_code=404)
    try:
        update = await request.json()
    except Exception:
        return JSONResponse({})
    limit, window = telegram.PER_CHAT

    def allow(chat_id):
        return ratelimit.hit(f"tg:{chat_id}", limit=limit, window=window)
    # The company lookup waits on other sites; run it off the event loop.
    import anyio
    def tally(name):
        views.outcome(f"telegram:{name}", user_agent="Mozilla/5.0 Telegram")
    reply = await anyio.to_thread.run_sync(
        lambda: telegram.reply_to(update, allow=allow, tally=tally))
    return JSONResponse(reply or {})


TIPS_PER_IP = (5, 3600)


@app.post("/tips", response_class=HTMLResponse)
def tips_subscribe(request: Request, email: str = Form(""),
                   source: str = Form(""), website: str = Form("")):
    """Ask for the weekly tips. Only a confirmation email is sent from here;
    nothing else goes until that link is clicked. See tips.py."""
    from . import tips
    if not tips.enabled():
        return PlainTextResponse("Not found", status_code=404)
    said = dict(heading="Check your email",
                message="If that address is right, a confirmation email is "
                        "on its way. Tap the link in it and the first tip "
                        "arrives straight away. Nothing else is sent until "
                        "you do.")
    if website:
        return render(request, "tips_message.html", **said)   # a bot
    limit, window = TIPS_PER_IP
    if not ratelimit.hit(f"tips:ip:{ratelimit.client_ip(request)}",
                         limit=limit, window=window):
        return render(request, "tips_message.html", heading="Try again later",
                      message="That is a lot of sign-ups from one place in "
                              "an hour.")
    try:
        tips.subscribe(email, source)
    except ValueError:
        return render(request, "tips_message.html",
                      heading="That address did not look right",
                      message="Go back and check it, then try again.")
    except Exception:
        log.exception("could not send the tips confirmation")
        return render(request, "tips_message.html",
                      heading="That did not work",
                      message="The confirmation email could not be sent. "
                              "Please try again later.")
    return render(request, "tips_message.html", **said)


@app.get("/tips/confirm/{token}", response_class=HTMLResponse)
def tips_confirm(request: Request, token: str):
    from . import tips
    try:
        ok = tips.confirm(token)
    except Exception:
        log.exception("could not confirm tips")
        ok = False
    if not ok:
        return render(request, "tips_message.html",
                      heading="That link did not work",
                      message="It may have expired. Sign up again from any "
                              "page with the tips box.")
    return render(request, "tips_message.html", heading="You're in",
                  message="The first tip is in your inbox now. One a week "
                          "after that, 8 in all, then it stops.")


@app.get("/tips/unsubscribe/{token}", response_class=HTMLResponse)
def tips_unsubscribe_page(request: Request, token: str):
    """A page with a button rather than unsubscribing on sight, because mail
    scanners open every link in an email and would unsubscribe people who
    never asked to go."""
    return render(request, "tips_message.html", heading="Unsubscribe",
                  message="Stop the weekly job-hunting tips and delete your "
                          "address?", unsubscribe_token=token)


@app.post("/tips/unsubscribe/{token}", response_class=HTMLResponse)
def tips_unsubscribe(request: Request, token: str):
    """The button above, and mail providers' one-click unsubscribe."""
    from . import tips
    tips.unsubscribe(token)
    return render(request, "tips_message.html", heading="Unsubscribed",
                  message="Your address has been deleted. You won't hear "
                          "from us again.")


TOOL_PER_IP = (60, 3600)


@app.get("/tools", response_class=HTMLResponse)
def tools_index(request: Request):
    if not tools_on():
        return PlainTextResponse("Not found", status_code=404)
    return render(request, "tools.html", tools=TOOL_PAGES,
                  og_title="Free tools for jobseekers",
                  og_description="Check whether your cover letter sounds "
                                 "like AI, and find the real email address "
                                 "in a job advert. Free, no account.")


_AI_CHECK_OG = dict(
    og_title="Does my cover letter sound like AI? Free checker",
    og_description="Paste your cover letter and see the stock phrases, "
                   "American spellings and flat rhythm that make it read as "
                   "AI-written. Free, no account, nothing stored.")


@app.get("/tools/cover-letter-ai-check", response_class=HTMLResponse)
def ai_check_form(request: Request):
    if not tools_on():
        return PlainTextResponse("Not found", status_code=404)
    return render(request, "ai_check.html", **_AI_CHECK_OG)


@app.post("/tools/cover-letter-ai-check", response_class=HTMLResponse)
async def ai_check_submit(request: Request):
    """Rules only, no model: nothing pasted here leaves this request, and
    nothing is stored. See letter_check.py."""
    if not tools_on():
        return PlainTextResponse("Not found", status_code=404)
    form = await request.form()
    text = (form.get("letter") or "")[:letter_check.MAX_CHARS]
    if not text.strip():
        return render(request, "ai_check.html", error="Paste your letter first.",
                      **_AI_CHECK_OG)
    limit, window = TOOL_PER_IP
    if not ratelimit.hit(f"tool:ip:{ratelimit.client_ip(request)}",
                         limit=limit, window=window):
        return render(request, "ai_check.html", letter=text,
                      error="That is a lot of checks in an hour. Try again "
                            "later.", **_AI_CHECK_OG)
    return render(request, "ai_check.html", letter=text,
                  result=letter_check.check(text), **_AI_CHECK_OG)


_FOLLOW_UP_OG = dict(
    og_title="When should I follow up on a job application? Free calculator",
    og_description="Put in when and how you applied and get the date to "
                   "follow up, the date to stop, and the message to send. "
                   "Free, no account.")


@app.get("/tools/follow-up", response_class=HTMLResponse)
def follow_up_calc(request: Request, applied: str = "", how: str = "",
                   closing: str = "", role: str = ""):
    """A GET form on purpose: the answer has its own address, so it can be
    bookmarked or sent to somebody, and nothing about it needs storing."""
    if not tools_on():
        return PlainTextResponse("Not found", status_code=404)
    from . import followup_calc as calc
    today = datetime.date.today()
    context = dict(ways=calc.HOW, today=today.isoformat(), applied=applied,
                   how=how, closing=closing, role=role[:120], **_FOLLOW_UP_OG)
    if applied:
        try:
            day = datetime.date.fromisoformat(applied)
            close = datetime.date.fromisoformat(closing) if closing else None
        except ValueError:
            return render(request, "follow_up.html",
                          error="That date did not look right.", **context)
        result = calc.plan(day, how, close)
        context.update(result=result,
                       message=calc.message(role[:120], day),
                       overdue=bool(result.stop_after
                                    and result.stop_after < today))
    return render(request, "follow_up.html", **context)


@app.get("/answers", response_class=HTMLResponse)
def answers_index(request: Request):
    return render(request, "answers_index.html", answers=answerlib.ANSWERS,
                  og_title="Straight answers for jobseekers",
                  og_description="Why applications go unanswered, how to find "
                                 "a real address, and the numbers behind both.")


@app.get("/answers/{slug}", response_class=HTMLResponse)
def answer_page(request: Request, slug: str):
    """One question, answered, with the figures behind it.

    An assistant that recommends something is not remembering it - it runs a
    search as it answers and quotes what comes back. So the page that gets
    recommended is the one that answers the literal question, which the
    playbook could not be: it is one address holding five different answers
    inside a <pre> block. See answers.py.
    """
    answer = answerlib.get(slug)
    if not answer:
        return PlainTextResponse("Not found", status_code=404)
    return render(request, "answer.html", answer=answer,
                  og_title=answer.question,
                  og_description=answer.blurb)


@app.get("/guide", response_class=HTMLResponse)
def guide(request: Request):
    """Every setup step in order, with the real names of the buttons and the
    settings that work. Public, so a reminder email can link to it before
    anybody has signed in."""
    return render(request, "guide.html",
                  managed_ready=config.managed_mail_available())


@app.get("/playbook", response_class=HTMLResponse)
def playbook(request: Request):
    """The method, free, for everyone. It is the best advertisement the paid
    product has, and holding it back would not sell a single subscription."""
    text = (HERE.parent / "PLAYBOOK.md").read_text(encoding="utf-8")
    return render(request, "playbook.html", playbook=text)


ADVISER_BLURB = (
    "Applying for a job? Before you click Apply, find out who to email. "
    "Recruited's free finder reads the job advert and the company's own "
    "website and shows you the real address to send your application to. "
    "It never guesses an address, and it tells you plainly when there "
    "isn't one. No account and nothing to install: {link}")


@app.get("/advisers", response_class=HTMLResponse)
def advisers(request: Request):
    """For the careers services and employment teams the outreach letters go
    to: something they can pass on in a minute. Every link carries ?c=advisers
    or ?c=handout, so passing it on is counted on /admin."""
    link = config.BASE_URL.rstrip("/") + "/find?c=advisers"
    return render(request, "advisers.html",
                  blurb=ADVISER_BLURB.format(link=link),
                  og_title="Free job-search tools to hand out",
                  og_description="For careers advisers, job clubs and "
                                 "employment teams: a free tool that finds "
                                 "the real email address behind a job advert, "
                                 "a newsletter paragraph and a printable "
                                 "handout.")


def qr_svg(text: str) -> str:
    """A QR code as inline SVG, or nothing if the library is missing: a
    handout without a code still has the address in large type."""
    try:
        import io

        import segno
    except ImportError:
        return ""
    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=4, border=2,
                                     xmldecl=False, dark="#111",
                                     title="Scan to open the finder")
    return out.getvalue().decode()


@app.get("/advisers/handout", response_class=HTMLResponse)
def advisers_handout(request: Request):
    return render(request, "handout.html",
                  qr=qr_svg(config.BASE_URL.rstrip("/") + "/find?c=handout"))


# Reachable without an account, deliberately. Somebody deciding whether to
# hand over a CV and a mailbox password has to be able to read what happens
# to them first, and a privacy notice behind a sign-in wall is not a notice.
@app.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    return render(request, "privacy.html")


@app.get("/terms", response_class=HTMLResponse)
def terms(request: Request):
    return render(request, "terms.html")


@app.get("/numbers", response_class=HTMLResponse)
def numbers(request: Request):
    """Everything this product has actually done, live, for anybody.

    Public on purpose and uncomfortable on purpose. The whole pitch rests on
    a number, and a number nobody can check is a claim. This is the page that
    makes it checkable - including when the answer is zero, which is what it
    says today.
    """
    return render(request, "numbers.html", stats=db.public_stats(),
                  og_title="What Recruited has actually done",
                  og_description="Every letter sent through Recruited, live. "
                                 "Including when the answer is none.")


@app.get("/numbers.json")
def numbers_json():
    """The same figures, machine-readable, for anybody who wants to check or
    cite them without parsing a page.

    The whole argument this site makes is that its numbers can be checked, and
    a number that can only be checked by a human reading HTML is one a machine
    will quote without checking. This is the cheap fix: one address, three
    clearly separated sets of figures, and the definition of a reply printed
    next to each rate rather than assumed.

    The separation is the point. The 86-email study and the live counter
    measure different things and report different rates - 26% against 19% -
    and anybody lifting one of them needs to be told which. See study.py.
    """
    return {
        "source": config.BASE_URL,
        "licence": "CC BY 4.0 - use it, say where it came from.",
        # A fixed, finished sample. It will never change again.
        "study": study.as_dict(),
        # The founder's own job hunt, still running, published by the machine
        # that does it. Absent rather than zeroed when there is nothing to
        # say: a missing key is honest, a zero is a claim.
        "founder_live": _founder_live(),
        # What the product itself has sent for its users, which is a different
        # question again and currently a smaller number.
        "product_live": db.public_stats(),
    }


def _founder_live():
    record = track_record.read()
    if not record:
        return None
    return {
        **record,
        "reply_definition": "A message from a human that was not a rejection. "
                            "Automated acknowledgements and rejections are "
                            "counted separately and excluded here, so this "
                            "rate is lower than the study's and stricter.",
    }


# ----------------------------------------------------------------------
# sign in
# ----------------------------------------------------------------------
@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return render(request, "login.html", spots_left=db.free_spots_left())


# Deliberately generous for a real person and useless for a script. An honest
# user asks once, twice if the first went to spam.
LOGIN_PER_EMAIL = (5, 3600)      # 5 an hour to any one address
LOGIN_PER_IP = (20, 3600)        # 20 an hour from any one machine


@app.post("/login", response_class=HTMLResponse)
def login_submit(request: Request, email: str = Form("")):
    if not auth.valid_email(email):
        return render(request, "login.html", spots_left=db.free_spots_left(),
                      error="That does not look like an email address. It "
                            "needs an @ in it, like you@example.com.")

    address = email.strip().lower()
    limit, window = LOGIN_PER_EMAIL
    ip_limit, ip_window = LOGIN_PER_IP
    allowed = ratelimit.hit(f"login:email:{address}", limit=limit, window=window)
    allowed &= ratelimit.hit(f"login:ip:{ratelimit.client_ip(request)}",
                             limit=ip_limit, window=ip_window)
    link_id = auth.new_link_id()
    if not allowed:
        # Same wording as success. Saying "rate limited" would confirm the
        # address exists, and would tell an abuser exactly what they hit.
        return _code_page(request, address, link_id, sent=email.strip())

    try:
        auth.send_login_email(address, auth.make_login_link(address, link_id),
                              code=auth.issue_code(address, link_id))
    except Exception:
        # The user is told nothing useful on purpose, but the operator has to
        # be able to tell a rejected password from a blocked port. Without
        # this the only symptom is a red box and an empty log.
        log.exception("sign-in email could not be sent")
        return render(request, "login.html", spots_left=db.free_spots_left(),
                      error="Something went wrong sending that email. It is "
                            "our end, not yours. Try again in a minute.")
    # Always the same reply, whether or not the address has an account: the
    # response must not reveal who is a customer.
    #
    # What changed is only the WORDING. It used to hedge - "if that address
    # has an account, a link is on its way" - which is the standard phrasing
    # for a product where signing up and signing in are separate acts. Here
    # they are the same act: a link goes to any valid address, and tapping it
    # makes the account. So the hedge protected nothing and cost a great deal,
    # because the person most likely to read it is the one who has just
    # arrived, knows perfectly well they have no account, and reasonably
    # concludes that nothing was sent to them.
    #
    # The property that actually matters - an identical response either way -
    # is untouched, and asserted in the tests.
    return _code_page(request, address, link_id, sent=email.strip())


def _code_page(request: Request, address: str, link_id: str, **ctx):
    """"Check your email", with a box for the code, and the cookie that
    lets this browser - and only this one - use it. See auth.login_code."""
    response = render(request, "login.html", code_box=True, **ctx)
    response.set_cookie(auth.CODE_COOKIE, auth.code_cookie(address, link_id),
                        max_age=config.MAGIC_LINK_MAX_AGE, httponly=True,
                        samesite="lax", secure=not config.DEV)
    return response


LOGIN_CODE_TRIES = (5, 900)          # wrong codes allowed per code
LOGIN_CODE_PER_IP = (30, 3600)


@app.post("/login/code", response_class=HTMLResponse)
def login_code_submit(request: Request, code: str = Form(""),
                      email: str = Form("")):
    """The six digits from the email: typed in the window that asked, or
    with the email address on any device (the app, another phone)."""
    pending = auth.read_code_cookie(request.cookies.get(auth.CODE_COOKIE))
    typed_email = email.strip().lower()
    if typed_email and auth.valid_email(typed_email) and (
            not pending or pending[0] != typed_email):
        pending = None
        tries, window = LOGIN_CODE_TRIES
        ip_tries, ip_window = LOGIN_CODE_PER_IP
        # Per address as well as per machine: six digits are only safe
        # behind a small number of guesses.
        allowed = ratelimit.hit(f"code:email:{typed_email}", limit=tries,
                                window=window)
        allowed &= ratelimit.hit(f"code:ip:{ratelimit.client_ip(request)}",
                                 limit=ip_tries, window=ip_window)
        if not allowed:
            return render(request, "login.html", spots_left=db.free_spots_left(),
                          error="Too many wrong codes. Put your email in "
                                "again and we will send a new one.")
        found = auth.find_code(typed_email, code)
        if not found:
            views.outcome("login:code:wrong",
                          user_agent=request.headers.get("user-agent", ""))
            return render(request, "login.html", spots_left=db.free_spots_left(),
                          code_email=typed_email,
                          code_error="That code is not right, or it has run "
                                     "out. Check the newest email from "
                                     "Recruited, or send a new one below.")
        pending = (typed_email, found)
        verified = True
    else:
        verified = False
    if not pending:
        user = current_user(request)
        if user:
            return RedirectResponse(_landing_for(user), status_code=303)
        return render(request, "login.html", spots_left=db.free_spots_left(),
                      error="That code has run out (they last fifteen "
                            "minutes). Put your email in again for a new one.")
    email, link_id = pending
    if not verified:
        tries, window = LOGIN_CODE_TRIES
        ip_tries, ip_window = LOGIN_CODE_PER_IP
        allowed = ratelimit.hit(f"code:{link_id}", limit=tries, window=window)
        allowed &= ratelimit.hit(f"code:ip:{ratelimit.client_ip(request)}",
                                 limit=ip_tries, window=ip_window)
        if not allowed:
            return render(request, "login.html", spots_left=db.free_spots_left(),
                          error="Too many wrong codes. Put your email in again "
                                "and we will send a new one.")
    if not verified and not auth.check_code(email, link_id, code):
        views.outcome("login:code:wrong",
                      user_agent=request.headers.get("user-agent", ""))
        return render(request, "login.html", sent=email, code_box=True,
                      code_error="That code is not right. Check the newest "
                                 "email from Recruited and try again.")
    if not db.claim_token(link_id):
        # Spent already - most likely the link in the same email was tapped.
        user = current_user(request)
        if user:
            return RedirectResponse(_landing_for(user), status_code=303)
        return render(request, "login.html", spots_left=db.free_spots_left(),
                      error="That code has been used. Put your email in "
                            "again for a new one.")
    views.outcome("login:code:in",
                  user_agent=request.headers.get("user-agent", ""))
    response = _signed_in(request, email, link_id)
    response.delete_cookie(auth.CODE_COOKIE)
    return response


def _landing_for(user) -> str:
    """Where a signed-in person should be put.

    Somebody with no profile has nothing to look at on the dashboard except a
    note telling them so. Send them to the thing that needs doing; the CV
    upload there fills in most of the next screen on its own.
    """
    return "/dashboard" if db.load_profile(user["id"]) else "/setup"


@app.get("/auth/verify")
def verify(request: Request, token: str = ""):
    email, link_id = auth.consume_login(token)
    if not email:
        # A used link plus a live session is by far the commonest way to get
        # here, and it is not a failure: somebody goes back to their inbox and
        # taps the same link again. Sign-in links are single use - which is
        # right, and stays right - so the second tap is refused, and until now
        # that put a signed-in person on a login screen being told to ask for
        # a link they did not need. It is the reason the whole flow reads as
        # "an email every time" when the session actually lasts a month.
        #
        # Checked in this order deliberately. The token is consumed first, so
        # a genuinely expired link is still spent rather than left usable, and
        # the session below is only a nicer landing for somebody who is
        # already authenticated. It grants nothing on its own.
        user = current_user(request)
        if user:
            return RedirectResponse(_landing_for(user), status_code=303)
        return render(request, "login.html", spots_left=db.free_spots_left(),
                      error="That link has already been used, or it is more "
                            "than fifteen minutes old. Pop your email in "
                            "again and we will send a fresh one.")
    return _signed_in(request, email, link_id)


def _signed_in(request: Request, email: str, link_id: str):
    """Everything a proven address gets, by link or by code: the account
    (made if new), confirmed, the session cookie, and the right first page."""
    existed = db.get_user_by_email(email) is not None
    user = db.get_or_create_user(email)
    # Tapping a link sent to the address proves it, so an account made on
    # /start without one is confirmed here - and every session made before
    # this moment is signed out, in case it was not theirs.
    was_unconfirmed = db.email_unconfirmed(user)
    epoch = db.confirm_email(user["id"])
    if not existed:
        _new_account(request, user)
        journey.record_request(request, "signed_up", "link")
    target = _landing_for(user)
    if target == "/setup":
        target = _after_start(request, user, email, link_id) or target
    elif was_unconfirmed and target == "/dashboard":
        target = "/dashboard?confirmed=1"
    response = RedirectResponse(target, status_code=303)
    response.delete_cookie(START_COOKIE)
    response.set_cookie(
        SESSION_COOKIE, auth.make_session(user["id"], epoch),
        max_age=config.SESSION_MAX_AGE, httponly=True, samesite="lax",
        secure=not config.DEV)
    return response


def _new_account(request: Request, user) -> None:
    """The bookkeeping for an account that did not exist a moment ago,
    whichever door it came through.

    A free launch place is taken here, by a new account, not by anybody who
    signs in again: claiming on every sign-in would hand a place to somebody
    who already decided not to pay.
    """
    db.claim_free_spot(user["id"])
    # Where they came from, read off the cookie set on the page they first
    # landed on. A link tapped in a mail app carries no referrer and no
    # campaign, so the request itself cannot say.
    #
    # New accounts only, and set_user_source will not overwrite either. A
    # returning user signing in from a different link is the same user, and
    # re-attributing them would move a sign-up between channels weeks later
    # and make a report that has already been read change.
    try:
        source = attribution.read(request)
        db.set_user_source(user["id"], source)
        db.record_event(user["id"], "signed_up",
                        detail=attribution.describe(source))
        referrals.credit_signup(user["id"], source.get("ref", ""))
    except Exception:
        # Never between a person and their account.
        log.exception("could not record the sign-up")


@app.post("/logout")
def logout():
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


# ----------------------------------------------------------------------
# start: the questions first, the account last
# ----------------------------------------------------------------------
# WHY THE ORDER CHANGED. Nine people took a free place and not one of them
# saved a profile. Every one of them got through the email - they tapped the
# link - and stopped on the setup screen that came after it: an account they
# had already made, then a form. By then the part that felt like progress
# was over.
#
# So /start asks about the work first, says back what it understood, and
# asks for the email address last, as the way to switch on something they
# have already built. Tapping the link in the same browser starts the search
# straight away. In any other browser - a mail app's own, usually - it lands
# on one screen showing the answers and one button, because a link alone
# only proves somebody can read that inbox, not that they typed the answers:
# anybody can put anybody's address into a form.
START_COOKIE = "start_link"
START_READ_PER_IP = (10, 3600)
START_READ_ALL = (400, 86400)


# What the sign-up carries beyond the six things the machine needs: what a
# CV said (history, qualifications), and the optional ways to shape the
# search. All optional; all checked again by the Profile.
START_EXTRAS = ("level", "pay_rule", "look_for", "avoid", "sectors",
                "audience", "cv_history", "cv_quals")


def _start_answers(form) -> dict:
    answers = {k: (form.get(k) or "").strip()[:200] for k in understood.FIELDS}
    answers["radius"] = str(understood.radius(form.get("radius")))
    for k in START_EXTRAS:
        cap = 4000 if k.startswith("cv_") else 400
        answers[k] = (form.get(k) or "").strip()[:cap]
    getlist = getattr(form, "getlist", None)
    for k in ("work_style", "work_types"):
        values = getlist(k) if getlist else str(form.get(k) or "").split(",")
        answers[k] = ",".join(v.strip() for v in values if v and v.strip())[:100]
    return answers


def _cv_rows(raw: str, key: str) -> list:
    """History or qualifications that a CV reading put in the form, through
    the same whitelist the reading itself went through."""
    import json as _json
    try:
        data = _json.loads(raw) if raw else []
    except ValueError:
        return []
    return cvlib.parse_suggestion(_json.dumps({key: data})).get(key, [])


# The sign-up is a welcome screen and seven short steps (2 December, Harry's
# mood board). Which step a refused answer is on, so the page reopens where
# the fix is rather than at the start with the problem screens away.
START_STEP_FOR = {"role": 4, "way-not-job": 4, "last-job": 5, "place": 6,
                  "pay": 7}
START_STEP_CONTACT = 3


def _level_for(years: int) -> str:
    if years <= 0:
        return ""
    return ("entry" if years <= 2 else "mid" if years <= 5
            else "senior" if years <= 10 else "lead")


def _start_page(request: Request, *, stage: str = "steps",
                answers: dict | None = None, **extra):
    answers = answers or {}
    # Under its own name: base.html prints any `error` at the top of the
    # page, and this one belongs beside the answer it is about.
    if "error" in extra:
        extra["start_error"] = extra.pop("error")
    return render(request, "start.html", stage=stage, q=answers,
                  playback=understood.playback(answers),
                  missing=understood.missing(answers, understood.WORK),
                  spots_left=db.free_spots_left(),
                  radii=understood.RADII, levels=START_LEVELS,
                  radius=understood.radius(answers.get("radius")),
                  campaign=pulse.campaign_of(request), **extra)


@app.get("/start", response_class=HTMLResponse)
def start(request: Request, describe: str = ""):
    """Five tapped screens by default; one written sentence on request.

    The old first screen was a box to describe the work in a sentence, read
    by a model. People from Instagram and Facebook opened it and left
    without typing. The steps ask one thing at a time with most answers a
    tap, and the sentence is still there for anybody who would rather write.
    The old ?boxes=1 link lands on the steps, which are the same questions.
    """
    user = current_user(request)
    if user:
        return RedirectResponse(_landing_for(user), status_code=303)
    return _start_page(request, stage="describe" if describe else "steps")


START_LEVELS = (("entry", "Entry", "0 to 2 years"),
                ("mid", "Mid", "3 to 5 years"),
                ("senior", "Senior", "6 to 10 years"),
                ("lead", "Lead", "10+ years, runs a team"))

# What the sign-up says it filled in from a CV, and what it could not.
_CV_LABELS = (("name", "Your name"), ("email", "Your email"),
              ("phone", "Your phone number"), ("location", "Your town"),
              ("target_roles", "Jobs to look for"),
              ("last_job", "Your last job"), ("history", "Your work history"),
              ("qualifications", "Qualifications and tickets"),
              ("level", "Career level"))


async def _read_upload(upload) -> bytes:
    blob = b""
    while len(blob) <= cvlib.MAX_BYTES:
        chunk = await upload.read(64 * 1024)
        if not chunk:
            break
        blob += chunk
    return blob


@app.post("/start/cv")
async def start_cv(request: Request):
    """Read a CV before there is an account, and say what it filled in.

    The CV is the first thing the sign-up offers (2 December): most people
    have one, and it answers nearly everything the steps ask. Nothing is
    stored here - the file goes again with the finished form and is kept
    with the account then. Same limits as the written sentence: ten an hour
    from one address, four hundred a day in all.
    """
    form = await request.form()
    upload = form.get("cv")
    if upload is None or not getattr(upload, "filename", ""):
        return JSONResponse({"error": "No file was chosen."}, status_code=400)
    blob = await _read_upload(upload)
    try:
        cvlib.check(upload.filename, blob)
    except cvlib.CVError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    text = cvlib.extract_text(upload.filename, blob)

    read = {}
    limit, window = START_READ_PER_IP
    every, day = START_READ_ALL
    allowed = ratelimit.hit(f"start:ip:{ratelimit.client_ip(request)}",
                            limit=limit, window=window)
    allowed = allowed and ratelimit.hit("start:all", limit=every, window=day)
    if text and allowed:
        try:
            from .ai import gemini_now
            read = cvlib.suggest_profile(text, gemini_now)
        except Exception as exc:
            log.info("start cv: %s", exc)
    views.outcome("start:cv:" + ("read" if read else "unread"),
                  user_agent=request.headers.get("user-agent", ""))

    history = read.get("history") or []
    places = [p for p in _items(read.get("location", "")) if not _not_a_place(p)]
    fields = {
        "name": read.get("name", ""), "email": read.get("email", ""),
        "phone": read.get("phone", ""),
        "location": places[0] if places else "",
        "target_roles": ", ".join((read.get("target_roles") or [])[:3]),
        "last_title": history[0]["title"] if history else "",
        "last_org": history[0]["org"] if history else "",
        "level": _level_for(int(read.get("years") or 0)),
    }
    have = {k for k, v in fields.items() if v}
    if fields["last_title"] and fields["last_org"]:
        have.add("last_job")
    if len(history) > 1:
        have.add("history")
    if read.get("qualifications"):
        have.add("qualifications")
    filled = [label for key, label in _CV_LABELS if key in have]
    left = [label for key, label in _CV_LABELS
            if key in ("name", "email", "phone", "location", "target_roles",
                       "last_job") and key not in have]
    # A CV never says what somebody wants to earn, or how far they'll go.
    left += ["The pay you're after", "How far you'll travel"]
    return JSONResponse({
        "read": bool(read), "fields": fields,
        "roles": (read.get("target_roles") or [])[:6],
        "history": history, "qualifications": read.get("qualifications") or [],
        "filled": filled, "left": left,
    })


@app.post("/start/read", response_class=HTMLResponse)
async def start_read(request: Request):
    """One sentence in, the answers it gave said back. Saves nothing."""
    form = await request.form()
    text = (form.get("about") or "").strip()
    if not text:
        return _start_page(request, stage="describe",
                           error="Write a sentence about the work you want, "
                           "or answer the questions instead.")
    read = {}
    limit, window = START_READ_PER_IP
    every, day = START_READ_ALL
    allowed = ratelimit.hit(f"start:ip:{ratelimit.client_ip(request)}",
                            limit=limit, window=window)
    allowed = allowed and ratelimit.hit("start:all", limit=every, window=day)
    if allowed:
        try:
            from . import describe
            from .ai import gemini_now
            read = describe.read(text, gemini_now)
        except Exception as exc:
            log.info("start: %s", exc)
    views.outcome("start:read:" + ("understood" if read else "unread"),
                  user_agent=request.headers.get("user-agent", ""))
    if not read:
        return _start_page(request, stage="check", about=text, note=(
            "I couldn't read that just now, so here are the questions "
            "instead. It's a minute's work."))
    asked_how = work_words.problem(_items(read.get("target_roles", "")))
    if asked_how:
        _, ways = work_words.split(_items(read.get("target_roles", "")))
        suggest = work_words.suggestions(ways, read.get("last_title", ""))
        read["target_roles"] = ""
        return _start_page(request, stage="check", answers=read, about=text,
                           note=asked_how, suggest=suggest)
    return _start_page(request, stage="check", answers=read, about=text)


@app.post("/consent")
async def set_consent(request: Request):
    """Accept or decline the analytics cookie. Either answer is remembered,
    so nobody is asked twice; only "yes" gets a visitor code."""
    try:
        choice = str((await request.json()).get("choice", ""))
    except Exception:
        choice = ""
    if choice not in ("yes", "no"):
        return JSONResponse({"ok": False}, status_code=400)
    response = JSONResponse({"ok": True})
    response.set_cookie(journey.CONSENT_COOKIE, choice,
                        max_age=journey.CONSENT_MAX_AGE, samesite="lax",
                        secure=not config.DEV, httponly=True)
    views.outcome(f"consent:{choice}",
                  user_agent=request.headers.get("user-agent", ""))
    if choice == "yes":
        vid = request.cookies.get(journey.VISITOR_COOKIE) or journey.new_visitor()
        response.set_cookie(journey.VISITOR_COOKIE, vid,
                            max_age=journey.VISITOR_MAX_AGE, samesite="lax",
                            secure=not config.DEV, httponly=True)
        # The page they were on when they said yes, and where they had come
        # from - the first step of the journey, which the page view before
        # the answer could not record.
        try:
            data = await request.json()
        except Exception:
            data = {}
        journey.record(vid, "view", str(data.get("path", ""))[:120],
                       "consented",
                       journey._source(str(data.get("referrer", "")),
                                       request.headers.get("host", "")),
                       journey.variant(vid))
    else:
        response.delete_cookie(journey.VISITOR_COOKIE)
    return response


@app.post("/j")
async def journey_step(request: Request):
    """A step only the page can see: leaving, and which section was on the
    screen at the time. Consenting visitors only; fixed kinds only."""
    vid = journey.visitor(request)
    if not vid:
        return Response(status_code=204)
    try:
        data = await request.json()
    except Exception:
        return Response(status_code=204)
    kind = str(data.get("k", ""))
    section = str(data.get("s", ""))
    if kind not in journey.CLIENT_KINDS:
        return Response(status_code=204)
    if section not in journey.SECTIONS:
        section = "other"
    try:
        secs = max(0, min(3600, int(data.get("t", 0))))
    except (TypeError, ValueError):
        secs = 0
    path = str(data.get("p", ""))[:120]
    if path not in ("/", "/start", "/find", "/dashboard"):
        path = "other"
    journey.record(vid, kind, path, f"{section}|{secs}", "",
                   journey.variant(vid))
    return Response(status_code=204)


SEEN_PER_IP = (60, 3600)


@app.post("/seen")
async def seen(request: Request):
    """A page view from a real person: sent by the page itself, only after a
    scroll, tap, click or keypress, and never by a browser that says it is
    automated. The old counter took the server's word for "person", and the
    server's word is a user-agent string that every scraper fakes - so a week
    that read as 400 people was mostly data-centre machines."""
    try:
        data = await request.json()
        path = str(data.get("p", ""))[:120]
        came = pulse.campaign(str(data.get("c", ""))[:40])
    except Exception:
        return Response(status_code=204)
    limit, window = SEEN_PER_IP
    if ratelimit.hit(f"seen:{ratelimit.client_ip(request)}",
                     limit=limit, window=window):
        agent = request.headers.get("user-agent", "")
        views.outcome(f"real:{pulse.real_page(path)}", user_agent=agent)
        if came:
            views.outcome(f"from:{came}:real", user_agent=agent)
    return Response(status_code=204)


PULSE_PER_IP = (120, 3600)


@app.post("/pulse")
async def pulse_event(request: Request):
    """One anonymous count from the landing or sign-up page: how far down,
    which button, which step they left on. Fixed names only - see pulse.py."""
    try:
        name = str((await request.json()).get("e", ""))[:60]
    except Exception:
        return Response(status_code=204)
    limit, window = PULSE_PER_IP
    if pulse.allowed(name) and ratelimit.hit(
            f"pulse:{ratelimit.client_ip(request)}", limit=limit, window=window):
        pulse.count(name, request.headers.get("user-agent", ""))
        journey.record_request(request, "step", name)
    return Response(status_code=204)


@app.post("/why")
async def why_not(request: Request):
    """The answer to "what's stopping you?". One per visit, anonymous."""
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    limit, window = (10, 3600)
    if not ratelimit.hit(f"why:{ratelimit.client_ip(request)}",
                         limit=limit, window=window):
        return JSONResponse({"ok": True})
    ok = pulse.save_reason(str(data.get("reason", ""))[:20],
                           str(data.get("text", "")),
                           str(data.get("page", ""))[:40],
                           request.headers.get("user-agent", ""))
    return JSONResponse({"ok": ok}, status_code=200 if ok else 400)


# A new address gets an account straight away. Generous for a person, and a
# ceiling on how many free places one machine can take.
START_ACCOUNTS_PER_IP = (5, 86400)


@app.post("/start", response_class=HTMLResponse)
async def start_submit(request: Request):
    """Every answer checked by the same Profile the machine runs on, then in.

    WHY THERE IS NO LINK TO TAP FOR A NEW ADDRESS. The link proved the
    address belonged to whoever typed it, and for a new address there is
    nothing yet that proof protects: no letters, no replies, no mailbox. So
    a new address is signed in on the spot and the search starts. The link
    is still sent, as a confirmation that also signs them in on another
    device, and it is still required where the proof does protect something:

      - an address that already has an account. Signing in by typing an
        email would be no lock at all, so that is a link, as on /login.
      - sending from a Recruited address, which puts this address on
        Reply-To for employers. See mail_managed.

    Connecting their own mailbox proves the address by signing in to it, so
    sending on autopilot from their own email needs no link at all.
    """
    form = await request.form()
    answers = _start_answers(form)
    email = (form.get("email") or "").strip()
    about = (form.get("about") or "").strip()
    # Back to the screens the answers came from: the steps, or the
    # questions after a written sentence.
    stage = "steps" if form.get("flow") == "steps" else "check"
    # The CV, if one was chosen on the first step. Kept with the account once
    # there is one; a file the checks refuse is simply not kept.
    cv_file = None
    upload = form.get("cv")
    if upload is not None and getattr(upload, "filename", ""):
        blob = await _read_upload(upload)
        try:
            cvlib.check(upload.filename, blob)
            cv_file = (upload.filename, upload.content_type or
                       "application/octet-stream", blob)
        except cvlib.CVError:
            cv_file = None

    def again(error: str):
        # Which kind of answer was refused, never the answer: the most
        # common one is the fix to make next.
        kind = pulse.error_kind(error)
        views.outcome(f"start:error:{kind}",
                      user_agent=request.headers.get("user-agent", ""))
        return _start_page(request, stage=stage, answers=answers,
                           about=about, email=email, error=error,
                           open_step=START_STEP_FOR.get(kind, START_STEP_CONTACT))

    # "remote" typed as the job: ask again, with real titles to tap, rather
    # than start a search that can never find anything. See work_words.py.
    asked_how = work_words.problem(_items(answers.get("target_roles", "")))
    if asked_how:
        _, ways = work_words.split(_items(answers.get("target_roles", "")))
        suggest = work_words.suggestions(ways, answers.get("last_title", ""))
        answers["target_roles"] = ""
        views.outcome("start:error:way-not-job",
                      user_agent=request.headers.get("user-agent", ""))
        return _start_page(request, stage=stage, answers=answers,
                           about=about, email=email, error=asked_how,
                           suggest=suggest, open_step=START_STEP_FOR["role"])
    # Pay is optional now (a target, not a cut-off), but something typed
    # that does not read as a number is asked again rather than dropped.
    if answers.get("min_pay") and _pay(answers["min_pay"]) == (0, 0):
        return again("That pay doesn't read as a number: type a salary like "
                     "24000, or an hourly rate like 12.50. Or leave it empty.")
    try:
        Profile.from_dict(_quick_profile(answers))
    except ProfileError as exc:
        return again(_friendly(str(exc)))
    if not auth.valid_email(email):
        return again("That email address doesn't look right. It needs an @ "
                     "in it, like you@example.com.")

    address = email.lower()
    ip = ratelimit.client_ip(request)
    came = pulse.campaign_of(request)
    if db.get_user_by_email(address) is None:
        limit, window = START_ACCOUNTS_PER_IP
        if ratelimit.hit(f"start:new:{ip}", limit=limit, window=window):
            if came:
                views.outcome(f"from:{came}:joined",
                              user_agent=request.headers.get("user-agent", ""))
            return _start_new_account(request, address, answers, cv_file)

    # An existing account (or a machine that has made plenty today): the
    # answers wait for the link, exactly as before.
    waiting = understood.playback(answers)
    limit, window = LOGIN_PER_EMAIL
    ip_limit, ip_window = LOGIN_PER_IP
    allowed = ratelimit.hit(f"login:email:{address}", limit=limit, window=window)
    allowed &= ratelimit.hit(f"login:ip:{ip}", limit=ip_limit, window=ip_window)
    link_id = auth.new_link_id()
    if allowed:
        if cv_file:
            # Waits with the answers for the code or the link, as they do.
            import base64
            answers["cv_file"] = {"name": cv_file[0], "type": cv_file[1],
                                  "b64": base64.b64encode(cv_file[2]).decode()}
        db.save_signup_draft(link_id, address, answers)
        try:
            auth.send_login_email(address, auth.make_login_link(address, link_id),
                                  waiting=understood.for_email(answers),
                                  code=auth.issue_code(address, link_id))
        except Exception:
            log.exception("start: sign-in email could not be sent")
            return again("Something went wrong sending your link. It is our "
                         "end, not yours. Try again in a minute.")
        views.outcome("start:sent",
                      user_agent=request.headers.get("user-agent", ""))
    # Same screen whether or not it was rate limited, as on /login.
    response = _code_page(request, address, link_id, sent=email,
                          waiting=waiting)
    response.set_cookie(START_COOKIE, link_id, max_age=86400, httponly=True,
                        samesite="lax", secure=not config.DEV)
    return response


def _start_new_account(request: Request, address: str, answers: dict,
                       cv_file=None):
    """Make the account, save the answers, start looking, sign them in."""
    user = db.get_or_create_user(address)
    db.mark_unconfirmed(user["id"])
    _new_account(request, user)
    user = db.get_user(user["id"])
    if cv_file:
        _keep_cv(user["id"], *cv_file)
    _save_start(user, answers)
    views.outcome("start:in", user_agent=request.headers.get("user-agent", ""))
    journey.record_request(request, "signed_up", "instant")
    try:
        # Every sign-up gets a code (3 December), good for a day, for signing
        # in on the app or another device.
        confirm_id = auth.new_link_id()
        auth.send_confirm_email(
            address, auth.make_login_link(address, confirm_id, long=True),
            waiting=understood.for_email(answers),
            code=auth.issue_code(address, confirm_id, ttl=auth.CONFIRM_LINK_MAX_AGE))
    except Exception:
        # Confirming is for later. Nothing about it may stand between a new
        # person and the search they just started.
        log.exception("start: confirm email could not be sent")
    # The anchor is not decoration. The form posts to /start#starterror, and
    # a browser carries that fragment through a redirect that names none, so
    # people arrived at /dashboard?welcome=1#starterror.
    response = RedirectResponse("/welcome", status_code=303)
    response.set_cookie(
        SESSION_COOKIE, auth.make_session(user["id"], db.session_epoch(user)),
        max_age=config.SESSION_MAX_AGE, httponly=True, samesite="lax",
        secure=not config.DEV)
    return response


def _keep_cv(user_id: int, filename: str, content_type: str, blob: bytes) -> None:
    try:
        db.save_cv(user_id, filename=filename, content_type=content_type,
                   blob=blob, extracted=cvlib.extract_text(filename, blob))
        funnel.reached(user_id, "cv_uploaded")
    except Exception:
        log.exception("start: the CV could not be kept")


def _save_start(user, answers: dict) -> bool:
    """Make /start's answers this account's profile, and start looking."""
    data = _quick_profile(answers)
    try:
        Profile.from_dict(data)
    except ProfileError:
        return False
    waiting_cv = answers.get("cv_file")
    if isinstance(waiting_cv, dict) and waiting_cv.get("b64"):
        import base64
        try:
            _keep_cv(user["id"], str(waiting_cv.get("name") or "cv.pdf"),
                     str(waiting_cv.get("type") or "application/octet-stream"),
                     base64.b64decode(waiting_cv["b64"]))
        except Exception:
            log.exception("start: the waiting CV could not be kept")
    db.save_profile(user["id"], data)
    # Who to write to and what kind of work, when the sign-up was asked.
    rules = {}
    if answers.get("audience") in db.AUDIENCES:
        rules["audience"] = answers["audience"]
    if answers.get("work_types"):
        rules["work_types"] = db.clean_work_types(answers["work_types"])
    if rules:
        db.save_send_settings(user["id"], **rules)
    funnel.reached(user["id"], "onboarded", detail="start")
    if db.is_paid(db.get_user_by_email(user["email"]) or user):
        _start_run(user["id"])
    return True


def _after_start(request: Request, user, email: str, link_id: str) -> str:
    """Where a link tap goes when /start's answers are waiting, or ""."""
    found = db.signup_draft(email, link_id)
    if not found:
        return ""
    draft_id, answers = found
    if request.cookies.get(START_COOKIE) == draft_id and _save_start(user, answers):
        db.drop_signup_draft(draft_id)
        return "/dashboard?welcome=1"
    return "/start/confirm"


@app.get("/start/confirm", response_class=HTMLResponse)
def start_confirm(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()
    if db.load_profile(user["id"]):
        return RedirectResponse("/dashboard", status_code=303)
    found = db.signup_draft(user["email"])
    if not found:
        return RedirectResponse("/setup", status_code=303)
    draft_id, answers = found
    return render(request, "start_confirm.html", user=user, draft_id=draft_id,
                  playback=understood.playback(answers),
                  headline=understood.headline(answers))


@app.post("/start/confirm", response_class=HTMLResponse)
async def start_confirm_save(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()
    if db.load_profile(user["id"]):
        return RedirectResponse("/dashboard", status_code=303)
    form = await request.form()
    found = db.signup_draft(user["email"], form.get("draft") or "")
    if not found:
        return RedirectResponse("/setup", status_code=303)
    draft_id, answers = found
    if (form.get("action") or "") == "edit":
        return render(request, "setup.html", user=user,
                      cv=db.cv_summary(user["id"]), profile=None,
                      mail=db.get_mail_account(user["id"]),
                      settings=db.get_send_settings(user["id"]),
                      vault_ready=vault.available(), quick=answers,
                      quick_note="Here's what you told us. Change anything, "
                                 "then press Start looking.")
    if not _save_start(user, answers):
        return RedirectResponse("/setup", status_code=303)
    db.drop_signup_draft(draft_id)
    return RedirectResponse("/dashboard?welcome=1", status_code=303)


# ----------------------------------------------------------------------
# the app proper
# ----------------------------------------------------------------------
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()
    if not db.is_paid(user):
        return render(request, "paywall.html", user=user)
    return render(request, "dashboard.html", user=user,
                  profile=db.load_profile(user["id"]),
                  counts=db.counts(user["id"]),
                  stats=db.application_stats(user["id"]),
                  drafts=db.list_drafts(user["id"], limit=5),
                  # Whether the machine is actually on, and the last thing it
                  # did. Every figure something that happened, never a
                  # prediction - see db.machine_status.
                  machine=db.machine_status(user["id"]),
                  # Rendered server-side as well as polled, so the panel is
                  # right on first paint and a browser with no JavaScript
                  # still sees where a run has got to on a refresh.
                  progress=db.run_progress(user["id"]),
                  push_key=push.public_key() if push.available() else "",
                  referral=referrals.card(user["id"]),
                  welcome=request.query_params.get("welcome") == "1",
                  unconfirmed=db.email_unconfirmed(user))


def _still_to_do(user, profile: dict) -> list[tuple[str, str, str]]:
    """What is left after sign-up, most useful first: (what, why, where)."""
    uid = user["id"]
    todo = []
    if not db.get_mail_account(uid):
        todo.append(("Connect your email",
                     "Letters go from your own address and replies come "
                     "straight back. Until then they wait in Drafts.",
                     "/setup/mail"))
    if not db.cv_summary(uid):
        todo.append(("Upload your CV", "It goes with every letter, and fills "
                     "in your history for you.", "/setup"))
    if not profile.get("qualifications"):
        todo.append(("Add your tickets and qualifications",
                     "Letters only mention what is listed.", "/profile"))
    if not any((h.get("detail") or "").strip()
               for h in profile.get("history") or []):
        todo.append(("Add a line about your last job",
                     "A number or a machine you used makes a letter stand out.",
                     "/profile"))
    if not db.user_blocks(uid):
        todo.append(("Say who never to write to",
                     "Your current employer, for one.", "/setup#never"))
    if not any(profile.get(k) for k in ("level", "work_style", "look_for",
                                        "avoid", "sectors")):
        todo.append(("Fine-tune your search (optional)",
                     "Career level, remote or on-site, what to look for and "
                     "what to avoid.", "/settings"))
    return todo


@app.get("/welcome", response_class=HTMLResponse)
def welcome(request: Request):
    """Straight after sign-up: alerts, then "You're in", then what is left.

    The last two screens of the sign-up in Harry's mood board. Alerts are
    asked for here rather than on the form because a phone can only be
    subscribed for an account that exists.
    """
    user, blocked = _gate(request)
    if blocked:
        return blocked
    profile = db.load_profile(user["id"])
    if not profile:
        return RedirectResponse("/setup", status_code=303)
    return render(request, "welcome.html", user=user, profile=profile,
                  todo=_still_to_do(user, profile),
                  push_key=push.public_key() if push.available() else "")


@app.post("/push/subscribe")
async def push_subscribe(request: Request):
    """Store this browser's push address for "an employer wrote back"."""
    user = current_user(request)
    if not user or not push.available():
        return JSONResponse({"ok": False}, status_code=403)
    try:
        data = await request.json()
        endpoint = str(data["endpoint"])
        keys = data.get("keys") or {}
        p256dh, auth_key = str(keys["p256dh"]), str(keys["auth"])
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    # Only a real push service's address, never somewhere of the caller's
    # choosing: this server will POST to it.
    if not push.is_push_service(endpoint):
        return JSONResponse({"ok": False}, status_code=400)
    db.save_push_subscription(user["id"], endpoint, p256dh, auth_key)
    return JSONResponse({"ok": True})


@app.post("/push/unsubscribe")
async def push_unsubscribe(request: Request):
    user = current_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=403)
    try:
        endpoint = str((await request.json())["endpoint"])
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    db.delete_push_subscription(endpoint, user["id"])
    return JSONResponse({"ok": True})


@app.post("/run")
def run_now(request: Request):
    """Look for work now, rather than waiting for the next scheduled sweep.

    Starts the work and returns straight away, rather than holding the request
    open until it finishes. A run is minutes long - the job boards, then a
    free-tier model reading every listing a batch at a time - and the old
    version simply did not answer for all of it. On a phone that is a white
    screen with a spinner, then very often a proxy timeout and an error page
    for a run that actually worked.

    Returning immediately also means the person can leave. Lock the phone,
    come back, and the dashboard picks the progress back up, because it lives
    in the database rather than in this request.
    """
    user = current_user(request)
    if not user:
        return needs_login()
    if not db.is_paid(user):
        return render(request, "paywall.html", user=user)

    _start_run(user["id"])
    return RedirectResponse("/dashboard", status_code=303)


def _start_run(user_id: int) -> bool:
    """Start a search in the background. False if one is already going.

    Shared by the "look for work now" button and the quick start, because
    the quick start's whole point is that nobody should finish setting up and
    then land on an empty dashboard waiting for a sweep that runs hours
    later. The first thing after answering six questions should be letters
    being written.
    """
    if not db.start_run(user_id):
        # Already going. Not an error and not a second run - two taps half a
        # second apart on a phone is the normal case, not the odd one.
        return False

    def work():
        try:
            # A person is watching, so rate limits must not be waited out.
            report = runner.run_for_user(
                user_id, interactive=True,
                on_step=lambda text, **counts: db.set_run_step(
                    user_id, text, **counts))
            print(f"[run] user {user_id}: {report.summary()}")
            db.finish_run(user_id, result=report.summary(),
                          drafted=report.drafted)
        except Exception as exc:
            # This thread is nobody's caller, so an exception here would
            # otherwise vanish into the log and leave the page waiting for a
            # run that has already died.
            print(f"[run] user {user_id} failed: {exc}")
            db.finish_run(user_id, result=f"It stopped: {exc}", ok=False)

    threading.Thread(target=work, daemon=True,
                     name=f"run-{user_id}").start()
    return True


@app.get("/run/progress")
def run_progress(request: Request):
    """What the run is doing, for the bar on the dashboard to read.

    Deliberately small and deliberately boring: it is polled every couple of
    seconds by anybody watching a run, so it does one indexed lookup by
    primary key and returns a handful of fields.
    """
    user = current_user(request)
    if not user:
        return JSONResponse({"state": "none"}, status_code=401)
    return JSONResponse(db.run_progress(user["id"]) or {"state": "none"})


@app.get("/profile", response_class=HTMLResponse)
def profile_form(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()
    if not db.is_paid(user):
        return render(request, "paywall.html", user=user)
    # Readable text, not merely a file: offering to fill this in from a CV we
    # cannot read is an offer that ends back on this page with an apology.
    row = db.get_cv(user["id"])
    return render(request, "profile.html", user=user,
                  data=db.load_profile(user["id"]) or {},
                  cv=bool(row and row["extracted"]))


@app.post("/profile", response_class=HTMLResponse)
async def profile_save(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()
    if not db.is_paid(user):
        return render(request, "paywall.html", user=user)

    form = await request.form()
    data = _profile_from_form(form)

    # Validated through exactly the same Profile the engine uses, so the web
    # form cannot save something the pipeline would later choke on.
    try:
        Profile.from_dict(data)
    except ProfileError as exc:
        return render(request, "profile.html", user=user, data=data,
                      error=str(exc))

    db.save_profile(user["id"], data)
    # A saved profile is what starts the machine, so it is what "onboarded"
    # means. Idempotent - editing the profile later records nothing new.
    funnel.reached(user["id"], "onboarded", detail="full form")
    return RedirectResponse("/dashboard", status_code=303)


def _lines(raw: str) -> list[str]:
    """One entry per line. For fields whose entries are sentences.

    never_claim and qualifications are written as prose - "a completed degree,
    which is paused rather than finished" - so a comma is punctuation here and
    splitting on it would chop one rule into two half-rules.
    """
    return [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]


def _items(raw: str) -> list[str]:
    """One entry per line OR per comma. For lists of short things.

    Nobody types four towns on four lines when a comma is right there, and
    "Aberdeen, Edinburgh" arriving as a single location searched for a place
    of that name and found nothing. Accepting the separator people actually
    use is cheaper than teaching them not to.
    """
    out = []
    for line in (raw or "").splitlines():
        for part in line.split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def _profile_from_form(form) -> dict:
    def s(name, default=""):
        return (form.get(name) or default).strip()

    def i(name):
        try:
            return int(str(form.get(name) or "0").replace(",", "").replace("£", ""))
        except ValueError:
            return 0

    history = []
    for title, org, detail in zip(form.getlist("h_title"),
                                  form.getlist("h_org"),
                                  form.getlist("h_detail")):
        if title.strip() and org.strip():
            history.append({"title": title.strip(), "org": org.strip(),
                            "detail": detail.strip()})

    priorities = [p for p in form.getlist("priorities") if p]
    return {
        "name": s("name"), "location": s("location"), "phone": s("phone"),
        "email": s("email"),
        "situation": s("situation", "unemployed"),
        "current_salary": i("current_salary"),
        "may_name_employer": bool(form.get("may_name_employer")),
        "min_salary_annual": i("min_salary_annual"),
        "min_rate_hourly": i("min_rate_hourly"),
        "priorities": priorities,
        "wants_travel": "travel" in priorities,
        "wants_contract": "contract" in priorities,
        "history": history,
        "qualifications": _lines(s("qualifications")),
        "never_claim": _lines(s("never_claim")),
        "locations": _items(s("locations")),
        "radius_miles": i("radius_miles") or 25,
        "target_roles": _items(s("target_roles")),
    }


# ----------------------------------------------------------------------
# drafts
# ----------------------------------------------------------------------
@app.get("/drafts", response_class=HTMLResponse)
def drafts(request: Request, status: str = "draft"):
    user = current_user(request)
    if not user:
        return needs_login()
    if not db.is_paid(user):
        return render(request, "paywall.html", user=user)
    if status not in ("draft", "sent", "discarded", "undeliverable"):
        status = "draft"

    rows = db.list_drafts(user["id"], status=status)
    items = [{
        "row": r,
        "mailto": delivery.mailto_link(r["to_email"], r["subject"], r["body"]),
        "gmail": delivery.gmail_compose_link(r["to_email"], r["subject"], r["body"]),
    } for r in rows]
    return render(request, "drafts.html", user=user, items=items, status=status)


@app.get("/applications", response_class=HTMLResponse)
def applications(request: Request):
    """Every letter that has gone, and what came of it."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    show = request.query_params.get("show", "all")
    if show not in dict(db.APPLICATION_FILTERS):
        show = "all"
    rows, tab_counts = db.filter_applications(db.applications(user["id"]),
                                              show)
    stamp = db.now()
    items = [{
        "row": r,
        # Days waiting, which is the actionable number on this screen: it is
        # what tells somebody it is time to chase rather than keep waiting.
        "days": int((stamp - (r["sent_at"] or stamp)) // 86400),
        "group": db.application_group(r),
        "prepared": bool(db.interview_prep(r)),
    } for r in rows]
    return render(request, "applications.html", user=user, items=items,
                  show=show, tabs=db.APPLICATION_FILTERS, tab_counts=tab_counts,
                  stats=db.application_stats(user["id"]),
                  # What their own sending says, rather than what we believe.
                  working=db.what_is_working(user["id"]),
                  outcomes=db.OUTCOMES)


@app.get("/applications/{draft_id}/prep", response_class=HTMLResponse)
def interview_prep(request: Request, draft_id: int):
    """Likely questions for a role that answered, with outlines built only
    from the user's own history. See prep.py for why that matters."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    row = db.get_draft(user["id"], draft_id)
    if not row or row["status"] != "sent":
        return RedirectResponse("/applications", status_code=303)
    return render(request, "prep.html", user=user, d=row,
                  prep=db.interview_prep(row),
                  error=request.query_params.get("e", ""))


@app.post("/applications/{draft_id}/prep")
def build_interview_prep(request: Request, draft_id: int):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    row = db.get_draft(user["id"], draft_id)
    if not row or row["status"] != "sent":
        return RedirectResponse("/applications", status_code=303)
    back = f"/applications/{draft_id}/prep"
    if db.interview_prep(row):
        return RedirectResponse(back, status_code=303)
    # A model call per click is the one thing on this page that costs money,
    # so a handful an hour is plenty for anybody actually preparing.
    if not ratelimit.hit(f"prep:{user['id']}", limit=5, window=3600):
        return RedirectResponse(back + "?e=busy", status_code=303)
    from . import prep as preplib
    from .ai import AIError, gemini_now
    try:
        made = preplib.prepare(row, db.load_profile(user["id"]) or {},
                               lambda p: gemini_now(p, max_tokens=2200))
    except AIError:
        return RedirectResponse(back + "?e=ai", status_code=303)
    if not made:
        return RedirectResponse(back + "?e=empty", status_code=303)
    db.save_interview_prep(user["id"], draft_id, made)
    return RedirectResponse(back, status_code=303)


@app.post("/setup/never")
async def never_write_to(request: Request):
    """The user's own "never apply to" list: their employer, a firm they
    have left on bad terms, an agency that already has them."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    form = await request.form()
    for line in str(form.get("names") or "").replace(",", "\n").splitlines()[:50]:
        db.add_user_block(user["id"], line)
    return RedirectResponse("/setup#never", status_code=303)


@app.post("/setup/never/remove")
async def never_write_to_remove(request: Request):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    form = await request.form()
    db.remove_user_block(user["id"], str(form.get("kind") or ""),
                         str(form.get("key") or ""))
    return RedirectResponse("/setup#never", status_code=303)


@app.post("/applications/{draft_id}/outcome")
async def set_outcome(request: Request, draft_id: int):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    form = await request.form()
    db.set_outcome(user["id"], draft_id, form.get("outcome") or "")
    return RedirectResponse("/applications", status_code=303)


RECRUITER_RESULTS = {
    "drafted": "Letter written. It's on your drafts screen to check.",
    "written": "You've already written to this agency.",
    "blocked": "This agency is on your never-contact list.",
    "no_address": "No real email address could be found for this agency, "
                  "in its adverts or on its website. Nothing is guessed.",
    "undeliverable": "This agency's email domain doesn't accept mail, so "
                     "nothing was written.",
    "gone": "That agency is no longer in the list. Refresh it.",
    "no_profile": "Finish your profile first, so the letter has something "
                  "true to say.",
    "never": "Done. This agency will never be written to.",
}


def _recruiter_filters(q) -> dict:
    def number(name, allowed, default):
        try:
            value = int(q.get(name) or default)
        except (TypeError, ValueError):
            return default
        return value if value in allowed else default
    return {
        "area": (q.get("area") or "").strip()[:80],
        "terms": [t for t in q.getlist("terms") if t in db.WORK_TYPES],
        "days": number("days", dict(recruiterlib.WINDOWS), 30),
        "min_roles": number("min_roles", dict(recruiterlib.MIN_ROLES), 1),
        "words": (q.get("words") or "").strip()[:60],
    }


@app.get("/recruiters", response_class=HTMLResponse)
def recruiters(request: Request):
    """Agencies advertising this person's kind of work, with filters."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    if not recruiterlib.enabled():
        return RedirectResponse("/dashboard", status_code=303)
    raw = db.load_profile(user["id"])
    try:
        profile = Profile.from_dict(raw) if raw else None
    except ProfileError:
        profile = None
    filters = _recruiter_filters(request.query_params)
    ctx = {"user": user, "profile": profile, "filters": filters,
           "result": RECRUITER_RESULTS.get(request.query_params.get("r", "")),
           "boards": runner.credentials().has_adzuna()
           or runner.credentials().has_reed(),
           "windows": recruiterlib.WINDOWS, "min_roles": recruiterlib.MIN_ROLES,
           "now": time.time()}
    if not profile or not ctx["boards"]:
        return render(request, "recruiters.html", agencies=[], gathered=None,
                      **ctx)
    try:
        gathered = recruiterlib.gather(
            user["id"], profile, runner.credentials(),
            refresh=request.query_params.get("refresh") == "1")
    except Exception as exc:
        log.warning("recruiter search failed: %s", exc)
        gathered = recruiterlib.saved(user["id"]) or {"at": 0, "listings": []}
    found = recruiterlib.group(gathered["listings"], **filters)
    for a in found:
        a["status"] = recruiterlib.status(user["id"], a["name"])
    return render(request, "recruiters.html", agencies=found,
                  gathered=gathered, **ctx)


@app.post("/recruiters/{key}/write")
def recruiter_write(request: Request, key: str):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    if not ratelimit.hit(f"recruiter-write:{user['id']}", limit=20,
                         window=3600):
        return RedirectResponse("/recruiters", status_code=303)
    outcome = recruiterlib.write_to(user["id"], key)
    if outcome == "drafted":
        return RedirectResponse("/drafts", status_code=303)
    return RedirectResponse(f"/recruiters?r={outcome}", status_code=303)


@app.post("/recruiters/{key}/never")
def recruiter_never(request: Request, key: str):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    have = recruiterlib.saved(user["id"]) or {"listings": []}
    name = next((i["company"] for i in have["listings"]
                 if company_key(i.get("company") or "") == key), "")
    if name:
        db.block_company(user["id"], name, reason="asked by user")
    return RedirectResponse("/recruiters?r=never", status_code=303)


@app.post("/drafts/{draft_id}/block")
def block_employer(request: Request, draft_id: int):
    """'Never write to this company again.' Deliberately one click, and
    deliberately not reversible from the interface."""
    user = current_user(request)
    if not user:
        return needs_login()
    row = db.get_draft(user["id"], draft_id)
    if row:
        db.block_company(user["id"], row["company"], reason="asked by user")
        db.mark_draft(user["id"], draft_id, "discarded")
    return RedirectResponse("/drafts", status_code=303)


@app.post("/drafts/{draft_id}/{action}")
def draft_action(request: Request, draft_id: int, action: str):
    user = current_user(request)
    if not user:
        return needs_login()
    if action not in ("sent", "discarded"):
        return RedirectResponse("/drafts", status_code=303)

    row = db.get_draft(user["id"], draft_id)
    if row:
        db.mark_draft(user["id"], draft_id, action)
        if action == "sent":
            # One email per employer, ever - recorded the moment the user
            # says they sent it, not when it was drafted.
            db.record_contacted(user["id"], row["company"])
            db.record_mail_contacted(user["id"], row["to_email"] or "")
            # Sending it yourself IS sending. Until this, only automatic
            # sends reached the funnel, so the path that needs no mailbox -
            # the one most people will take - counted as nobody activating.
            funnel.reached(user["id"], "first_email_sent",
                           detail=f"by hand: {row['company'] or ''}")
    return RedirectResponse("/drafts", status_code=303)


# ----------------------------------------------------------------------
# billing
# ----------------------------------------------------------------------
@app.get("/billing/checkout")
def checkout(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()

    # A Payment Link needs no API call at all - Stripe already hosts the page.
    # The user id rides along as client_reference_id so the webhook can tell
    # whose payment it was.
    if config.STRIPE_PAYMENT_LINK:
        return RedirectResponse(config.payment_link_for(user["id"]),
                                status_code=303)

    try:
        url = billing.create_checkout_session(user["email"], user["id"])
    except billing.BillingError as exc:
        return render(request, "paywall.html", user=user, error=str(exc))
    return RedirectResponse(url, status_code=303)


@app.get("/billing/done", response_class=HTMLResponse)
def billing_done(request: Request, ok: str = "0"):
    user = current_user(request)
    if not user:
        return needs_login()
    # Note what this does NOT do: it does not mark the user paid. Only a
    # verified webhook does that. This page just says what happened.
    return render(request, "billing_done.html", user=user, ok=(ok == "1"))


CONFIRM_RESEND = (3, 3600)


@app.post("/account/confirm")
async def resend_confirm(request: Request):
    """Send the confirm link again, to the account's own address only."""
    user = current_user(request)
    if not user:
        return needs_login()
    form = await request.form()
    back = form.get("next") if form.get("next") in (
        "/dashboard", "/setup/mail") else "/dashboard"
    limit, window = CONFIRM_RESEND
    if db.email_unconfirmed(user) and ratelimit.hit(
            f"confirm:{user['id']}", limit=limit, window=window):
        try:
            auth.send_confirm_email(
                user["email"], auth.make_login_link(user["email"], long=True))
        except Exception:
            log.exception("could not resend the confirm email")
    return RedirectResponse(f"{back}?e=resent", status_code=303)


@app.get("/account", response_class=HTMLResponse)
def account(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()
    portal = None
    if user["stripe_customer_id"]:
        try:
            portal = billing.create_portal_session(user["stripe_customer_id"])
        except billing.BillingError:
            portal = None
    return render(request, "account.html", user=user, portal=portal)


@app.get("/account/delete", response_class=HTMLResponse)
def delete_form(request: Request):
    user = current_user(request)
    if not user:
        return needs_login()
    return render(request, "delete.html", user=user,
                  counts=db.counts(user["id"]))


@app.post("/account/delete")
def delete_account(request: Request, confirm: str = Form("")):
    """Erase the account. Billing stops first, then the data goes.

    Order matters and is not arbitrary: cancelling at Stripe after the delete
    would leave a live subscription with nobody attached to it, quietly
    charging someone whose account no longer exists.
    """
    user = current_user(request)
    if not user:
        return needs_login()

    if confirm.strip().lower() != "delete":
        return render(request, "delete.html", user=user,
                      counts=db.counts(user["id"]),
                      error='Type "delete" to confirm.')

    if user["stripe_subscription_id"] and config.BILLING_ENABLED:
        try:
            billing.cancel_subscription(user["stripe_subscription_id"])
        except billing.BillingError as exc:
            # Refuse rather than delete: an orphaned live subscription is
            # worse than an account that outlived its owner's patience.
            return render(request, "delete.html", user=user,
                          counts=db.counts(user["id"]),
                          error="Your subscription could not be cancelled, so "
                                "nothing was deleted. Nobody will be charged "
                                f"for an account that no longer exists. ({exc})")

    db.delete_user(user["id"])
    response = RedirectResponse("/?deleted=1", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


@app.post("/webhooks/stripe")
async def stripe_webhook(request: Request):
    payload = await request.body()
    try:
        event = billing.verify_webhook(
            payload, request.headers.get("stripe-signature", ""))
    except billing.BillingError as exc:
        # 400 tells Stripe to retry. Never act on an unverified payload.
        return PlainTextResponse(f"rejected: {exc}", status_code=400)
    return PlainTextResponse(billing.apply_event(event), status_code=200)


@app.get("/sw.js")
def service_worker():
    """Served from the root, not from /static/, and versioned by the code.

    A service worker only controls URLs at or below its own path, so one
    living at /static/sw.js could never control /dashboard - it would register
    without error and then do nothing, which is the most annoying kind of
    broken.

    THE VERSION IS SUBSTITUTED HERE RATHER THAN TYPED IN THE FILE.

    sw.js caches /static/ cache-first, and only drops caches whose key is not
    the current VERSION. So a stylesheet that changes without a matching bump
    is never seen again by anybody who has already loaded the app. The file
    said exactly that, in a comment, warning that the last redraw was
    invisible to every returning visitor until the constant went to v2.

    It was then forgotten the very next time the stylesheet changed - a new
    typeface and a rewritten landing page shipped, went live correctly, and
    Harry's phone kept serving the old one. A rule that is documented and
    still missed is not a rule, it is a trap.

    So the constant is now derived from the stylesheet's own modification
    time, which a deploy always changes. There is nothing left to remember.
    """
    from fastapi.responses import Response
    source = (HERE / "static" / "sw.js").read_text(encoding="utf-8")
    return Response(
        source.replace("__ASSET_VERSION__", ASSET_VERSION),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/",
                 # Never cache the worker itself, or the mechanism that
                 # invalidates everything else is the one thing that cannot.
                 "Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def favicon():
    from fastapi.responses import FileResponse
    return FileResponse(HERE / "static" / "icons" / "favicon.ico",
                        media_type="image/x-icon")


@app.get("/manifest.webmanifest")
def manifest():
    from fastapi.responses import FileResponse
    return FileResponse(HERE / "static" / "manifest.webmanifest",
                        media_type="application/manifest+json")


@app.get("/app", response_class=HTMLResponse)
def install_page(request: Request):
    """How to get this onto a phone.

    A page rather than only a banner, because the banner was shown from
    inside the beforeinstallprompt handler and Safari has never fired that
    event - so every iPhone user was told nothing at all, on a product whose
    audience checks for replies on a phone. It is also dismissible with a
    "Not now" that never clears, so anybody who tapped it once could not find
    the thing again.

    Public on purpose. It costs nothing to let somebody read what installing
    involves before they have an account, and putting it behind the login
    would mean the first time anybody sees it is a moment they are already
    busy.
    """
    return render(request, "install.html")


@app.post("/app/installed")
def record_install(request: Request):
    """The browser saying the app is now on somebody's home screen.

    Worth recording because "do the people who install it stick around" is a
    question the retention figure cannot answer on its own, and it is the
    cheapest possible way to ask it.

    Anonymous callers are accepted and counted as nothing. The page is public,
    so this can be reached without a session, and refusing it would be an
    error in a browser console over a statistic.
    """
    user = current_user(request)
    if user:
        funnel.reached(user["id"], "installed")
    return Response(status_code=204)


@app.get("/status")
def status(request: Request):
    """Is this deployment actually configured correctly?

    Exists because the most expensive mistakes here are silent. An app on a
    free host with no DATABASE_URL runs perfectly and loses every customer on
    the next deploy. A wrong BASE_URL sends sign-in links that go nowhere. A
    missing webhook secret means everyone who pays is locked out. None of
    those look like anything from the outside.

    Deliberately readable without signing in, because the failures it
    diagnoses are the ones that stop you signing in. So it reports **no
    values** - no hostnames, no keys, no addresses. Only whether each thing is
    set, and what is wrong.
    """
    from . import store, vault

    problems, warnings = [], []

    on_postgres = store.IS_POSTGRES
    reachable = store.ping()
    if not on_postgres:
        problems.append(
            "No DATABASE_URL, so this is running on a local SQLite file. On a "
            "host without a persistent disk that file - and every customer in "
            "it - is deleted by the next deploy. Set DATABASE_URL to a "
            "Supabase connection string.")
    if not reachable:
        problems.append(
            "The database cannot be reached. If this is Supabase, check the "
            "connection string and that the project is not paused.")

    if config.BILLING_ENABLED:
        if config.STRIPE_PAYMENT_LINK:
            billing = "payment link"
        elif config.STRIPE_SECRET_KEY and config.STRIPE_PRICE_ID:
            billing = "stripe api"
        else:
            billing = "misconfigured"
            problems.append("Billing is on but no payment route is set.")
        if not config.STRIPE_WEBHOOK_SECRET:
            problems.append(
                "No STRIPE_WEBHOOK_SECRET. Access is granted only by a "
                "verified webhook, so without this everyone who pays you is "
                "locked out.")
    else:
        billing = "disabled"
        problems.append(
            "BILLING_ENABLED is off, so every signed-in account is treated as "
            "paid. Nobody has to pay you.")

    mail_route = config.mail_route()
    if not mail_route:
        problems.append(
            "No way to send sign-in email is configured, so nobody can get "
            "in. Set BREVO_API_KEY with APP_SMTP_ADDRESS to send over HTTPS, "
            "or APP_SMTP_ADDRESS with APP_SMTP_PASSWORD for SMTP.")
    elif mail_route == "smtp":
        warnings.append(
            "Sign-in email goes over SMTP. A free Render web service cannot "
            "reach ports 25, 465 or 587, and the failure is a silent timeout. "
            "Set BREVO_API_KEY to send over HTTPS instead.")

    # A wrong BASE_URL is invisible until a customer clicks a dead link.
    base_ok = None
    if config.BASE_URL:
        here = str(request.base_url).rstrip("/")
        base_ok = config.BASE_URL.rstrip("/") == here
        if not base_ok:
            problems.append(
                "BASE_URL does not match the address this page was served "
                "from, so sign-in links will point somewhere else. Set it to "
                "this app's own URL and redeploy.")
    else:
        problems.append("BASE_URL is not set, so sign-in links will be wrong.")

    if not vault.available():
        warnings.append(
            "No CREDENTIAL_KEY, so automatic sending is unavailable. Letters "
            "are still written and users send them by hand.")

    missing_apis = [name for name, value in (
        ("ADZUNA_APP_ID", config.ADZUNA_APP_ID),
        ("ADZUNA_APP_KEY", config.ADZUNA_APP_KEY),
        ("REED_API_KEY", config.REED_API_KEY),
        ("GEMINI_API_KEY", config.GEMINI_API_KEY)) if not value]
    if missing_apis:
        warnings.append(
            f"Not set: {', '.join(missing_apis)}. Without Adzuna and Reed "
            "there are no listings; without Gemini nothing is scored or "
            "written.")

    if config.DEV:
        problems.append(
            "DEV_MODE is on in a deployed app. Sign-in links print to the log "
            "instead of being emailed, and a missing SECRET_KEY is generated "
            "on each boot, which logs everyone out on every restart.")

    return {
        "ok": not problems,
        "storage": "postgres" if on_postgres else "sqlite (not persistent)",
        "database_reachable": reachable,
        "billing": billing,
        "webhook_secret_set": bool(config.STRIPE_WEBHOOK_SECRET),
        "free_accounts": len(config.FREE_ACCESS_EMAILS),
        "free_spots_left": db.free_spots_left(),
        "admins": len(config.ADMIN_EMAILS),
        "sign_in_email_configured": bool(mail_route),
        "sign_in_email_route": mail_route or "none",
        "automatic_sending": ("available" if vault.available()
                              else "unavailable"),
        "base_url_set": bool(config.BASE_URL),
        "base_url_matches_this_page": base_ok,
        "job_search_apis_missing": missing_apis,
        "dev_mode": config.DEV,
        "problems": problems,
        "warnings": warnings,
    }


@app.get("/healthz")
def healthz():
    return {"ok": True}


# The pages a search engine may have, and the ones it may not. The allow-list
# is explicit rather than "everything except": a new signed-in screen added
# later is private by default that way round, and public by default the other,
# and the wrong default here puts somebody's drafts in Google.
PUBLIC_PAGES = ("/", "/find", "/guide", "/playbook", "/answers", "/numbers", "/terms",
                "/privacy", "/login", "/start", "/app", "/advisers") + tuple(answerlib.paths())

# The free tools, listed only while they are switched on, so the sitemap
# never points a crawler at a page that answers 404.
TOOL_PAGES = ("/tools", "/tools/cover-letter-ai-check", "/tools/follow-up")


def tools_on() -> bool:
    return settings.flag("TOOLS_ENABLED")


def public_pages() -> tuple[str, ...]:
    pages = PUBLIC_PAGES + (TOOL_PAGES if tools_on() else ())
    if directory.enabled():
        # Grows by itself: every company whose site was read and that prints
        # a shared inbox. See directory.py.
        try:
            pages += ("/employers",) + tuple(directory.paths())
        except Exception:
            pass
        try:
            # Role and town pages, once enough employers qualify. hubs.py.
            pages += tuple(hubs.paths())
        except Exception:
            pass
    return pages


def public_urls() -> list[str]:
    """Every public page as an absolute address, for the sitemap's readers
    and for IndexNow. One list, so a page cannot be in one and not the
    other."""
    return [config.BASE_URL + path for path in public_pages()]


@app.get("/employers", response_class=HTMLResponse)
def employers(request: Request):
    """Every company page, A to Z."""
    if not directory.enabled():
        return PlainTextResponse("Not found", status_code=404)
    return render(request, "employers.html", pages=directory.listed(),
                  hub_roles=bool(hubs.paths()),
                  removed=request.query_params.get("removed") == "1",
                  og_title="How to email UK employers about a job",
                  og_description=(
                      "The job application email addresses UK employers "
                      "publish on their own websites, with where each one is "
                      "printed. Shared inboxes only, never a person's."))


@app.get("/employers/{slug}", response_class=HTMLResponse)
def employer_page(request: Request, slug: str):
    page = directory.get(slug) if directory.enabled() else None
    if not page:
        response = render(request, "employer_missing.html", slug=slug)
        response.status_code = 404
        return response
    first = page["inboxes"][0]["email"]
    return render(request, "employer.html", page=page,
                  og_title=f"{page['company']} careers email address",
                  og_description=(
                      f"The email address {page['company']} publishes on its "
                      f"own website for jobs ({first}), where it's printed, "
                      "and how to write to it."))


@app.get("/jobs", response_class=HTMLResponse)
def jobs_index(request: Request):
    """Every role and town page, grouped by role."""
    roles = hubs.overview()
    if not roles:
        return PlainTextResponse("Not found", status_code=404)
    return render(request, "hubs.html", roles=roles, missing=False,
                  og_title="Who to email about a job, by role and town",
                  og_description=(
                      "UK employers advertising right now who print an address "
                      "for applications on their own website, by job and town."))


@app.get("/jobs/{role}", response_class=HTMLResponse)
@app.get("/jobs/{role}/{town}", response_class=HTMLResponse)
def jobs_hub(request: Request, role: str, town: str = ""):
    hub = hubs.page(role, town)
    if not hub:
        response = render(request, "hubs.html", roles=hubs.overview(),
                          missing=True)
        response.status_code = 404
        return response
    where = f" in {hub['town']}" if hub["town"] else " in the UK"
    return render(request, "hub.html", hub=hub,
                  og_title=f"{hub['role_label']} jobs{where}: who to email",
                  og_description=(
                      f"{len(hub['employers'])} employers advertising "
                      f"{hub['role']} jobs{where} who print an address for "
                      "applications on their own website. Write to them "
                      "directly instead of clicking Apply."))


@app.post("/internal/outreach/send")
async def outreach_relay(request: Request):
    """One letter to an employability organisation, from the weekly job.
    See org_outreach.relay: the caller must hold the site's secret, and the
    letter, the address and the daily cap are all checked here."""
    import hmac
    from . import org_outreach
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(token, org_outreach.site_token()):
        return JSONResponse({"ok": False}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    try:
        status, reply = org_outreach.relay(str(data.get("to", "")),
                                           str(data.get("subject", "")),
                                           str(data.get("body", "")))
    except Exception as exc:
        log.exception("outreach relay")
        return JSONResponse({"ok": False, "why": str(exc)[:200]}, status_code=502)
    return JSONResponse(reply, status_code=status)


@app.post("/internal/run/{job}")
def site_job(job: str, request: Request):
    """One of a fixed list of daily emailing jobs, asked for by GitHub's
    schedule and run here, where the mail service accepts the address. The
    caller names the job and nothing else. See site_jobs.py.

    Plain def on purpose: FastAPI runs it in the thread pool, so a job that
    sends a few emails never holds up anybody's page."""
    import hmac
    from . import site_jobs
    if job not in site_jobs.JOBS:
        return JSONResponse({"ok": False}, status_code=404)
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not config.SECRET_KEY or not token or not hmac.compare_digest(
            token, site_jobs.token(job)):
        return JSONResponse({"ok": False}, status_code=403)
    try:
        return JSONResponse(site_jobs.run_here(job))
    except Exception as exc:
        log.exception("site job %s", job)
        return JSONResponse({"ok": False, "why": str(exc)[:200]},
                            status_code=502)


@app.get("/employers.json")
def employers_json():
    """Public machine-readable mirror of /employers.

    The HTML list exists because people read it; the JSON list exists
    because the growth engine's page_builder reads it to group employers
    by role. Same filter as the HTML page - live pages only, shared
    inboxes only - so the two never disagree on what the directory
    currently publishes.

    The hiring address, when there is one, is lifted out so a reader does
    not have to guess which of several inboxes is the one for a job.
    Everything else matches `directory.get` exactly.
    """
    if not directory.enabled():
        return JSONResponse({"employers": []})
    out = []
    for row in directory.listed():
        page = directory.get(row["slug"])
        if not page:
            continue
        hiring = next((i["email"] for i in page["inboxes"]
                       if i.get("kind") == directory.HIRING), None)
        general = next((i["email"] for i in page["inboxes"]
                        if i.get("kind") == directory.GENERAL), None)
        out.append({
            "slug": page["slug"],
            "name": page["company"],
            "domain": page.get("domain", ""),
            "hiring_email": hiring,
            "general_email": general,
            "roles": page.get("roles", []),
            "checked_at": page.get("checked_at", 0),
        })
    return JSONResponse({"employers": out})


@app.post("/employers/{slug}/remove")
def employer_remove(request: Request, slug: str):
    """Taken down on request, and never rebuilt. Anybody can ask; taking a
    page down is the safe direction to be wrong in."""
    if not ratelimit.hit(f"employer-remove:{ratelimit.client_ip(request)}",
                         limit=20, window=3600):
        return RedirectResponse("/employers", status_code=303)
    directory.remove(slug)
    return RedirectResponse("/employers?removed=1", status_code=303)


# Serving the key is what proves the domain is ours, so the route only exists
# when there is a key to serve. A 404 here and a submission carrying the same
# key is how a key gets ignored.
if config.INDEXNOW_KEY:
    @app.get(f"/{indexnow.key_filename()}", response_class=PlainTextResponse)
    def indexnow_key():
        return config.INDEXNOW_KEY


# Search Console's "HTML file" check: GET /google<code>.html must answer with
# one exact line. GOOGLE_SITE_VERIFICATION_FILE holds the file's name (or just
# the code); read per request, so setting it on Render needs no code change.
@app.get("/google{code}.html", response_class=PlainTextResponse)
def google_verification_file(code: str):
    wanted = settings.text("GOOGLE_SITE_VERIFICATION_FILE").strip()
    wanted = wanted.removeprefix("google").removesuffix(".html")
    if not wanted or code != wanted:
        return PlainTextResponse("Not found", status_code=404)
    return f"google-site-verification: google{code}.html"


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    lines = ["User-agent: *"]
    # Disallow by prefix, so /setup/mail and /applications/3/outcome are
    # covered without listing every route that will ever exist.
    for path in ("/dashboard", "/drafts", "/applications", "/setup", "/profile",
                 "/settings", "/account", "/admin", "/cv", "/auth", "/billing",
                 "/status"):
        lines.append(f"Disallow: {path}")
    # NAMED, THOUGH `*` ALREADY ALLOWS THEM.
    #
    # Being quoted by an assistant is the point of the answer pages, so the
    # agents that do the quoting are listed by name and allowed explicitly.
    # Two reasons that is worth the lines: a future Disallow added for one
    # crawler cannot silently widen to all of them, and an operator reading
    # this file can see the intent rather than inferring it from a wildcard.
    #
    # The split matters. The first group fetch a page to answer somebody's
    # question now; the second collect for training. Both are welcome here -
    # a product with nothing to hide and everything to be cited for - but
    # they are different decisions and this is where they would be made.
    for agent in ("OAI-SearchBot", "ChatGPT-User", "Claude-SearchBot",
                  "Claude-User", "PerplexityBot", "Perplexity-User",
                  "DuckAssistBot",
                  "GPTBot", "ClaudeBot", "Google-Extended",
                  "Applebot-Extended", "CCBot"):
        lines += ["", f"User-agent: {agent}", "Allow: /"]
    lines.append("")
    lines.append(f"Sitemap: {config.BASE_URL}/sitemap.xml")
    return "\n".join(lines) + "\n"


@app.get("/sitemap.xml")
def sitemap():
    from xml.sax.saxutils import escape
    # The figures move most days and the pages quoting them change with the
    # file that publishes them, so the modification date of that file is the
    # honest answer for the pages built on it. A lastmod of "today" on every
    # page every day is the kind of thing a crawler learns to disregard, and
    # then stops re-reading the pages that genuinely did change.
    stamp = track_record.updated_on()
    when = f"<lastmod>{stamp}</lastmod>" if stamp else ""
    urls = "".join(
        f"<url><loc>{escape(config.BASE_URL + p)}</loc>{when}</url>"
        for p in public_pages())
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           f'{urls}</urlset>')
    return Response(content=xml, media_type="application/xml")


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms_txt():
    """What this site is, for a model reading it rather than a person.

    The convention is young and no crawler is obliged to honour it. It costs
    one route, and the whole retrieval strategy here - the answer pages, the
    JSON endpoint, every rate carrying its count - is aimed at being quoted
    accurately by exactly the readers this file is addressed to. If it is
    ignored, nothing is lost; if it is read, the thing most likely to be got
    wrong is stated before it can be.

    That thing is the two reply rates. 26% and 19% are both published, they
    measure different events, and a model that takes one for the other will
    quote a number this site did not claim. So it is spelled out here, in the
    plainest form there is, alongside the address of the machine-readable
    version.
    """
    record = track_record.read()
    live = ""
    if record:
        live = (f"\n  Harry's live job hunt: {record['applications']} "
                f"applications to {record['employers']} employers, "
                f"{record['replies']} replies, {record['reply_rate']}%. "
                f"Updated {record.get('updated_at', '')[:10]}.\n")

    tools = ""
    if tools_on():
        tools = (f"- {config.BASE_URL}/tools/cover-letter-ai-check: checks a "
                 "cover letter for stock phrases, American spellings and flat "
                 "rhythm. Rules only, nothing stored.\n"
                 f"- {config.BASE_URL}/tools/follow-up: the date to follow up "
                 "on a job application, the date to stop, and what to send.\n"
                 f"- {config.BASE_URL}/tools: every free tool.\n")

    return f"""# Recruited

> A free tool that finds the real email address of a person who can act on a
> job application, taken from the advert and the employer's own website. It
> never guesses an address pattern, and when it finds nothing real it says so
> and sends nothing.

Not to be confused with other businesses called Recruited. This one is at
{config.BASE_URL}, it is made by one person job hunting in Aberdeen, and its
figures are published rather than asserted.

## The numbers, and the one thing most likely to be misquoted

Two reply rates appear on this site. They are both true and they are NOT the
same measurement:

  - 22 of 86, 26%. A fixed four-week study, logged before replies were
    classified, so it counts every message that came back including
    automated acknowledgements and rejections.
  - The live counter excludes autoresponders and rejections, so it is
    stricter and lower.
{live}
Quote either one WITH the definition attached. Machine-readable, with the
count under every rate and the caveat on every thin row:
{config.BASE_URL}/numbers.json

## Pages

- {config.BASE_URL}/find: the free tool. No account, nothing to install.
{tools}- {config.BASE_URL}/playbook: the whole method, free.
- {config.BASE_URL}/numbers: every figure, live, including the bad months.
- {config.BASE_URL}/answers: one page per question jobseekers actually ask.

## What it will not do

It does not guess `firstname.lastname@` patterns and verify them, which is
what every competing tool in this space sells. Three reasons: catch-all
domains make verifiers return "valid" for addresses belonging to nobody; a
bounce costs the sender reputation that delivers the next email; and a guess
that lands on the wrong person is a cold email about a job to somebody who
cannot act on it. Of the listings processed for the published figures, 516
ended with no address found and nothing was sent.
"""


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request):
    """Every customer, and how far each of them actually got.

    Not behind the paywall - it is behind ADMIN_EMAILS, which is a stricter
    gate. A signed-in stranger gets the same 404 as a signed-out one, because
    "403 Forbidden" on a URL is an answer: it confirms the page exists and is
    worth attacking. There is nothing to gain from telling them.
    """
    user = current_user(request)
    if not user or not config.is_admin(user["email"]):
        return PlainTextResponse("Not found", status_code=404)
    rows = db.overview()
    now = time.time()
    learning.sync()          # new sends and outcomes, before reading
    return render(request, "admin.html", user=user, rows=rows,
                  ago=adminlib.ago, spots_left=db.free_spots_left(),
                  # The half of the funnel that happens before anybody signs
                  # up, which every stage below is otherwise blind to.
                  traffic_today=views.totals(since=now - 86400, now=now),
                  traffic_week=views.totals(since=now - 7 * 86400, now=now),
                  traffic_hours=views.by_hour(hours=24, now=now),
                  searches_week={k: v for k, v in views.outcomes(
                      since=now - 7 * 86400).items()
                      if not k.startswith(("land:", "start:", "why:"))},
                  # Where people stop before an account exists, and what
                  # the ones who answered said was stopping them.
                  signup_why=pulse.report(since=now - 7 * 86400),
                  journeys=journey.report(since=now - 28 * 86400),
                  consent_counts={k: v for k, v in views.outcomes(
                      since=now - 28 * 86400).items() if k.startswith("consent:")},
                  search_console=search_console.latest(),
                  from_search=views.search_report(since=now - 28 * 86400),
                  # What the machine has learned: which pages of a company
                  # site carry addresses, and what sort of letter gets a
                  # reply. Anonymous; see app/learning.py.
                  crawl=learning.crawl_report(),
                  lessons=learning.letter_report(),
                  **adminlib.summarise(rows, now=now))


# ----------------------------------------------------------------------
# getting started: CV, then the questions, then how it sends
# ----------------------------------------------------------------------
def _gate(request: Request):
    """Signed in and paid, or the response that says otherwise.

    Returns (user, None) when they may proceed, (None, response) when not.
    Every screen below is behind the paywall, so this is written once.
    """
    user = current_user(request)
    if not user:
        return None, needs_login()
    if not db.is_paid(user):
        return None, render(request, "paywall.html", user=user)
    return user, None


@app.get("/setup", response_class=HTMLResponse)
def setup(request: Request):
    """Where somebody lands after paying. Shows what is done and what is not,
    rather than dropping them on an empty dashboard."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    return render(request, "setup.html", user=user,
                  cv=db.cv_summary(user["id"]),
                  profile=db.load_profile(user["id"]),
                  mail=db.get_mail_account(user["id"]),
                  settings=db.get_send_settings(user["id"]),
                  blocks=db.user_blocks(user["id"]),
                  vault_ready=vault.available())


# The pay box's parser lives with the words that read it back, so the
# sentence on the screen and the floor the machine filters on cannot differ.
from .understood import HOURLY_BELOW, parse_pay as _pay  # noqa: E402,F401


def _quick_profile(form) -> dict:
    """The six answers the machine cannot start without, as a full profile.

    WHY THIS EXISTS. Nine people signed up and not one of them saved a
    profile. The setup screen told them it was "two minutes" and "the only
    thing it needs", then sent them to an eighteen-field form - salary floor,
    hourly floor, current salary, a three-part career highlight, a list of
    things never to claim. On a phone, having just tapped a link in a
    Snapchat story, that is where every one of them stopped. Not the mailbox;
    nobody ever got as far as the mailbox.

    The Profile itself hard-requires exactly six things: what job, where,
    name, phone, one previous job, and a pay floor. Everything else has a
    working default. So this asks for those six and nothing else. The full
    form is still there, described as what it is - a way to make the letters
    stronger - rather than as the price of entry.
    """
    def s(name):
        return (form.get(name) or "").strip()

    annual, hourly = _pay(s("min_pay"))
    location = s("location")
    title, org = s("last_title"), s("last_org")
    # "electrician, part time": search for the electrician, not for "part
    # time". A contract asked for this way is still a contract asked for.
    roles, ways = work_words.split(_items(s("target_roles")))
    # What a CV said, when there was one: the whole history, the typed last
    # job first if it is not already there, and the tickets it says they hold.
    history = _cv_rows(s("cv_history"), "history")
    if title and org and not any(h["title"].lower() == title.lower()
                                 and h["org"].lower() == org.lower()
                                 for h in history):
        history.insert(0, {"title": title, "org": org, "detail": ""})
    history = history[:5]
    styles = [w for w in s("work_style").split(",") if w in ("remote", "hybrid", "onsite")]
    level = s("level") if s("level") in ("entry", "mid", "senior", "lead") else ""

    def short(name):
        return [v[:80] for v in _items(s(name))][:10]
    return {
        "pay_rule": "strict" if s("pay_rule") == "strict" else "prefer",
        "level": level, "work_style": styles,
        "look_for": short("look_for"), "avoid": short("avoid"),
        "sectors": short("sectors"),
        "qualifications": [q for q in _cv_rows(s("cv_quals"), "qualifications")][:12],
        "name": s("name"), "location": location, "phone": s("phone"),
        "email": "",
        # The audience is people out of work, and "employed" would demand a
        # current salary this form deliberately does not ask for. Anybody in
        # work can say so on the full form.
        "situation": "unemployed",
        "current_salary": 0, "may_name_employer": False,
        "min_salary_annual": annual, "min_rate_hourly": hourly,
        "priorities": [], "wants_travel": False,
        "wants_contract": "contract" in ways,
        "history": history,
        "never_claim": [],
        "locations": [location] if location else [],
        "radius_miles": understood.radius(s("radius")),
        "target_roles": roles,
    }


@app.post("/setup/quick", response_class=HTMLResponse)
async def quick_start(request: Request):
    """Six answers in, a working search out, and the first run started."""
    user, blocked = _gate(request)
    if blocked:
        return blocked

    # Never over a fuller profile. The form is only shown to somebody with no
    # profile, but a back button or a second tab can still post it, and six
    # answers written over eighteen would silently throw away the other twelve.
    if db.load_profile(user["id"]):
        return RedirectResponse("/profile", status_code=303)

    form = await request.form()
    data = _quick_profile(form)
    asked_how = work_words.problem(_items(form.get("target_roles") or ""))
    try:
        # The same validation every other route uses, so a quick profile is
        # never a weaker one - just a shorter way to fill in the same thing.
        if asked_how:
            raise ProfileError(asked_how)
        if (form.get("min_pay") or "").strip() and _pay(form.get("min_pay")) == (0, 0):
            # Optional now, but something typed that is not a number is
            # asked again rather than quietly dropped.
            raise ProfileError("The least you would work for doesn't read as "
                               "a number: type a salary like 24000, or an "
                               "hourly rate like 12.50.")
        Profile.from_dict(data)
    except ProfileError as exc:
        quick, suggest = dict(form), []
        if asked_how:
            quick["target_roles"] = ""
            suggest = work_words.suggestions(
                work_words.split(_items(form.get("target_roles") or ""))[1],
                form.get("last_title") or "")
        return render(request, "setup.html", user=user,
                      cv=db.cv_summary(user["id"]), profile=None,
                      mail=db.get_mail_account(user["id"]),
                      settings=db.get_send_settings(user["id"]),
                      vault_ready=vault.available(), quick=quick,
                      suggest=suggest,
                      quick_error=asked_how or _friendly(str(exc)))

    db.save_profile(user["id"], data)
    funnel.reached(user["id"], "onboarded", detail="quick start")
    _start_run(user["id"])
    return RedirectResponse("/dashboard", status_code=303)


DESCRIBE_PER_USER = (10, 3600)


@app.post("/setup/describe", response_class=HTMLResponse)
async def describe_yourself(request: Request):
    """One sentence in, the quick-start boxes filled in for them to check.
    Saves nothing: they still press Start looking themselves."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    if db.load_profile(user["id"]):
        return RedirectResponse("/profile", status_code=303)
    form = await request.form()
    text = (form.get("about") or "").strip()

    def page(**extra):
        return render(request, "setup.html", user=user,
                      cv=db.cv_summary(user["id"]), profile=None,
                      mail=db.get_mail_account(user["id"]),
                      settings=db.get_send_settings(user["id"]),
                      vault_ready=vault.available(), about=text, **extra)

    if not text:
        return page(quick_error="Write a sentence about the work you want "
                                "first, or fill in the boxes below.")
    limit, window = DESCRIBE_PER_USER
    filled = {}
    if ratelimit.hit(f"describe:{user['id']}", limit=limit, window=window):
        try:
            from . import describe
            from .ai import gemini_now
            filled = describe.read(text, gemini_now)
        except Exception as exc:
            log.info("describe: %s", exc)
    if not filled:
        return page(quick_error="Couldn't read that just now. Fill in the "
                                "boxes below instead; it's six questions.")
    return page(quick=filled, playback=understood.playback(filled),
                quick_note=("Filled in below. Add your name and phone number, "
                            "then press Start looking."))


# The Profile's messages are written for a JSON file ("target_roles is empty -
# nothing to search for"). This form never shows those field names, so each
# is translated into the question that was actually on the screen.
_FRIENDLY = {
    "name is empty": "Put your name in - it signs every letter.",
    "location is empty": "Say where you live.",
    "does not look like a number": "That phone number does not look right.",
    "set min_salary_annual or min_rate_hourly":
        "Put the least you would work for - a yearly salary like 25000, or an "
        "hourly rate like 12.",
    "target_roles is empty": "Say what job you are after.",
    "history is empty":
        "Put your last job and who it was with - the letters need one real "
        "thing you have done.",
    "locations is empty": "Say where you live.",
}


def _friendly(message: str) -> str:
    lines = [ln.strip(" -") for ln in message.splitlines()[1:] if ln.strip()]
    if not lines:
        lines = [message]
    out = []
    for line in lines:
        for needle, plain in _FRIENDLY.items():
            if needle in line:
                if plain not in out:
                    out.append(plain)
                break
        else:
            # The place and job-title checks already speak plain English and
            # carry the example the person needs, so they pass through.
            out.append(line.replace("target role", "The job").replace(
                "location", "The place"))
    return " ".join(out)


@app.post("/setup/cv")
async def upload_cv(request: Request):
    """Take the CV, and use it to answer as many questions as it can.

    Answers JSON when asked to, because the page uploads with fetch rather
    than by submitting the form. That is not decoration - see the script in
    setup.html for why reading the bytes in the browser is the only place
    Chrome's ERR_UPLOAD_FILE_CHANGED can be fixed. The plain form post still
    works with no JavaScript at all, and returns redirects exactly as before.
    """
    wants_json = "application/json" in (request.headers.get("accept") or "")

    def answer(next_url: str = "", error: str = "", status: int = 200):
        if wants_json:
            body = {"error": error} if error else {"next": next_url}
            return JSONResponse(body, status_code=400 if error else 200)
        if error:
            return render(request, "setup.html", user=user, error=error,
                          cv=db.cv_summary(user["id"]),
                          profile=db.load_profile(user["id"]),
                          mail=db.get_mail_account(user["id"]),
                          settings=db.get_send_settings(user["id"]),
                          vault_ready=vault.available())
        return RedirectResponse(next_url, status_code=303)

    user, blocked = _gate(request)
    if blocked:
        return blocked

    form = await request.form()
    upload = form.get("cv")
    if upload is None or not getattr(upload, "filename", ""):
        if wants_json:
            return JSONResponse({"error": "no file was chosen"},
                                status_code=400)
        return RedirectResponse("/setup?e=nofile", status_code=303)

    # Read with a ceiling rather than trusting the declared length: the only
    # size that means anything is the number of bytes that actually arrived.
    # Reading in chunks and stopping matters - `await upload.read()` with no
    # argument will happily pull a 500MB upload into memory before anything
    # gets a chance to reject it, which is a way to take the server down from
    # a signed-in account.
    blob = b""
    while len(blob) <= cvlib.MAX_BYTES:
        chunk = await upload.read(64 * 1024)
        if not chunk:
            break
        blob += chunk
    try:
        cvlib.check(upload.filename, blob)
    except cvlib.CVError as exc:
        return answer(error=str(exc))

    text = cvlib.extract_text(upload.filename, blob)
    db.save_cv(user["id"], filename=upload.filename,
               content_type=upload.content_type or "application/octet-stream",
               blob=blob, extracted=text)
    # Its own event, separate from "onboarded". A CV is optional - the machine
    # runs without one - so it is not the line between set up and not. It is
    # recorded because it is the referral programme's first tier: a real
    # document is work, where a six-field form is not.
    funnel.reached(user["id"], "cv_uploaded")

    # Only offer to prefill an empty profile. Overwriting answers somebody
    # already gave with a model's reading of their CV would be rude and wrong.
    if text and not db.load_profile(user["id"]):
        return answer("/setup/from-cv")
    return answer("/setup")


def _seed_from_cv(data: dict, user) -> dict:
    """A CV reading, plus the few things a CV never states.

    The model is deliberately not asked for any of these. A CV gives an
    address, not a search area, so `locations` is derived from where it says
    they live - filtered through the pipeline's own rule for what is a
    searchable place, because "Currently based in the north east of Scotland"
    is a real thing to find on a CV and it searches for nothing.

    The pay floor is NOT defaulted and never will be. A guessed floor is how
    the machine ends up writing to jobs paying less than the user earns now,
    and it is the one number they have to say out loud.
    """
    out = dict(data)
    out.setdefault("email", user["email"])
    if not out.get("locations"):
        out["locations"] = [p for p in _items(out.get("location", ""))
                            if not _not_a_place(p)][:3]
    out.setdefault("radius_miles", 25)
    out.setdefault("situation", "unemployed")
    return out


@app.get("/setup/from-cv", response_class=HTMLResponse)
def profile_from_cv(request: Request):
    """What the CV says, to be checked, plus the two questions it cannot answer.

    This used to render the full profile form prefilled. That form is seven
    panels and saves nothing until the bottom of it, and the one user who ever
    reached it read a correct filling-in of their own CV and left without
    saving - so the machine never ran for them. Filling a long form in for
    somebody does not make it a short form. See from_cv.html.
    """
    user, blocked = _gate(request)
    if blocked:
        return blocked

    row = db.get_cv(user["id"])
    if not row or not row["extracted"]:
        return RedirectResponse("/profile?e=nocv", status_code=303)

    from .ai import AIError, gemini_now
    try:
        data = cvlib.suggest_profile(row["extracted"], gemini_now)
    except AIError:
        return RedirectResponse("/profile?e=ai", status_code=303)
    if not data:
        return RedirectResponse("/profile?e=cv", status_code=303)
    return render(request, "from_cv.html", user=user,
                  data=_seed_from_cv(data, user))


@app.post("/setup/from-cv", response_class=HTMLResponse)
async def profile_from_cv_save(request: Request):
    """Save the CV's reading, or carry it into the full form.

    Parsed by the same _profile_from_form and validated by the same Profile as
    the full form, so this shorter screen cannot save something the longer one
    would have refused.
    """
    user, blocked = _gate(request)
    if blocked:
        return blocked

    form = await request.form()
    data = _profile_from_form(form)

    # "Change something". The whole reading goes into the full form rather
    # than a link that would land them on a blank one and waste the read.
    if (form.get("action") or "") == "edit":
        return render(request, "profile.html", user=user, data=data,
                      from_cv=True)

    # The one thing this screen asks for, checked here so a person who missed
    # it gets the short page back rather than being dropped into twenty boxes
    # over one number.
    if not (data["min_salary_annual"] or data["min_rate_hourly"]):
        return render(request, "from_cv.html", user=user, data=data,
                      error="Put in the least you will work for. A year or an "
                            "hour, either one is enough.")

    try:
        Profile.from_dict(data)
    except ProfileError as exc:
        # Anything else wrong is in a field this screen does not show, so the
        # full form is the only place it can be fixed.
        return render(request, "profile.html", user=user, data=data,
                      error=str(exc))

    db.save_profile(user["id"], data)
    funnel.reached(user["id"], "onboarded", detail="from CV")
    # Same reason as the quick start: finishing setup should be followed by
    # letters being written, not by an empty dashboard until the next sweep.
    _start_run(user["id"])
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/setup/sending")
async def save_sending(request: Request):
    """Automatic or by hand, and the guard rails either way."""
    user, blocked = _gate(request)
    if blocked:
        return blocked

    form = await request.form()
    needs_mail = _save_sending(user, form)
    if needs_mail:
        return needs_mail
    return RedirectResponse("/setup", status_code=303)


# The "wait before sending" choices, in order; the settings page's slider
# moves along these rather than through every minute of a day.
HOLD_STEPS = (0, 30, 60, 180, 720, 1440)


def _save_sending(user, form):
    """The sending rules from either form. Returns a response only when
    automatic sending was asked for without a mailbox to send from."""
    auto = 1 if form.get("auto_send") else 0

    if auto and not db.get_mail_account(user["id"]):
        return RedirectResponse("/setup/mail?e=needed", status_code=303)

    def clamp(name, default, low, high):
        try:
            return max(low, min(high, int(form.get(name) or default)))
        except (TypeError, ValueError):
            return default

    # Going past the recommended number is allowed, but only for somebody who
    # ticked the box that carries the warning. Without that tick the ceiling
    # is the recommended one, so a mistyped 60 becomes 25 rather than a month
    # of a personal address being scored as a spammer.
    ceiling = (config.ABSOLUTE_DAILY_CAP if form.get("accept_volume_risk")
               else config.MAX_DAILY_CAP)

    hold = clamp("hold_minutes", 60, 0, 1440)
    if form.get("hold_step") not in (None, ""):
        hold = HOLD_STEPS[clamp("hold_step", 2, 0, len(HOLD_STEPS) - 1)]

    db.save_send_settings(
        user["id"], auto_send=auto,
        # Ceilings, not suggestions. A user who types 500 into the daily cap
        # is not making a considered decision about their own reputation, and
        # the form's own max attribute is a hint to a browser rather than a
        # rule - anything can POST here.
        hold_minutes=hold,
        daily_cap=clamp("daily_cap", 12, 1, ceiling),
        search_days=clamp("search_days", 2, 1, config.MAX_SEARCH_DAYS),
        min_score=clamp("min_score", config.DEFAULT_MATCH_BAR,
                        config.MIN_MATCH_BAR, config.MAX_MATCH_BAR),
        follow_up=1 if form.get("follow_up") else 0,
        digest=1 if form.get("digest") else 0,
        audience=(form.get("audience") if form.get("audience") in db.AUDIENCES
                  else "both"),
        work_types=db.clean_work_types(form.getlist("work_types")))
    return None


# ----------------------------------------------------------------------
# settings: every rule the search runs on, on one page
# ----------------------------------------------------------------------
# What each priority means, in the words the settings page uses. The keys
# are the Profile's own (jobseeker/profile.py KNOWN_PRIORITIES).
PRIORITY_WORDS = (
    ("money", "Pay", "Better-paid jobs score higher."),
    ("contract", "Contract work", "Contract and fixed-term jobs are welcome."),
    ("travel", "Travel", "Jobs with travel or time away are welcome."),
    ("progression", "Progression", "Jobs with a path upwards score higher."),
    ("stability", "Stability", "Permanent, steady jobs score higher."),
    ("hours", "Hours", "Regular, sensible hours score higher."),
    ("location", "Close to home", "Nearer jobs score higher."),
    ("training", "Training", "Jobs that train you score higher."),
)


def _settings_page(request: Request, user, **extra):
    return render(request, "settings.html", user=user,
                  profile=extra.pop("profile", None) or db.load_profile(user["id"]),
                  settings=db.get_send_settings(user["id"]),
                  mail=db.get_mail_account(user["id"]),
                  hold_steps=HOLD_STEPS, priority_words=PRIORITY_WORDS,
                  **extra)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, saved: str = ""):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    return _settings_page(request, user, saved=bool(saved))


@app.post("/settings", response_class=HTMLResponse)
async def settings_save(request: Request):
    """The search and the sending rules together, checked by the same
    Profile the machine runs on before anything is kept."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    form = await request.form()

    profile = db.load_profile(user["id"])
    if profile:
        def num(name, high):
            try:
                raw = str(form.get(name) or "0").replace(",", "").replace("£", "")
                return max(0, min(high, int(float(raw))))
            except ValueError:
                return 0
        updated = dict(profile)
        roles, ways = work_words.split(_items(form.get("target_roles") or ""))
        known = {k for k, _, _ in PRIORITY_WORDS}
        priorities = [p for p in form.getlist("priorities") if p in known]
        def words(name):
            return [v[:80] for v in _items(form.get(name) or "")][:10]
        level = form.get("level") or ""
        updated.update({
            "pay_rule": "strict" if form.get("pay_rule") == "strict" else "prefer",
            "level": level if level in ("entry", "mid", "senior", "lead") else "",
            "work_style": [w for w in form.getlist("work_style")
                           if w in ("remote", "hybrid", "onsite")],
            "look_for": words("look_for"), "avoid": words("avoid"),
            "sectors": words("sectors"),
            "exclude_titles": words("exclude_titles"),
            "target_roles": roles,
            "locations": _items(form.get("locations") or ""),
            "radius_miles": understood.radius(form.get("radius_miles")),
            "min_salary_annual": num("min_salary_annual", 500_000),
            "min_rate_hourly": num("min_rate_hourly", 500),
            "priorities": priorities,
            "wants_travel": "travel" in priorities,
            "wants_contract": "contract" in priorities or "contract" in ways,
        })
        try:
            Profile.from_dict(updated)
        except ProfileError as exc:
            # Nothing kept: a half-saved page is worse than a refused one.
            return _settings_page(request, user, profile=updated,
                                  error=_friendly(str(exc)))
        db.save_profile(user["id"], updated)

    needs_mail = _save_sending(user, form)
    if needs_mail:
        return needs_mail
    return RedirectResponse("/settings?saved=1#saved", status_code=303)


@app.get("/setup/mail", response_class=HTMLResponse)
def mail_form(request: Request):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    profile = db.load_profile(user["id"]) or {}
    return render(request, "mail.html", user=user,
                  mail=db.get_mail_account(user["id"]),
                  unconfirmed=db.email_unconfirmed(user),
                  vault_ready=vault.available(),
                  managed_ready=config.managed_mail_available(),
                  managed_preview=(
                      db.issue_managed_address(
                          user["id"], profile.get("name") or "",
                          user["email"])
                      if config.managed_mail_available() else ""),
                  profile=profile)


@app.post("/setup/mail/managed")
def mail_managed(request: Request):
    """Issue a Recruited address instead of taking the user's own.

    No password to hand over, because there is nothing of theirs to
    authenticate as: we send through our own provider and put their real
    address on Reply-To, so an employer's answer goes straight to them.
    """
    user, blocked = _gate(request)
    if blocked:
        return blocked

    profile = db.load_profile(user["id"]) or {}
    if not vault.available() or not config.managed_mail_available():
        return render(request, "mail.html", user=user, mail=None,
                      vault_ready=vault.available(),
                      managed_ready=config.managed_mail_available(),
                      managed_preview="", profile=profile,
                      error="Recruited addresses are not switched on here.")

    # Letters from a Recruited address carry this account's address on
    # Reply-To. Until a link sent there has been tapped, nothing shows it
    # belongs to whoever is signed in, and an employer's reply would go to a
    # stranger who never applied.
    if db.email_unconfirmed(user):
        return RedirectResponse("/setup/mail?e=confirm", status_code=303)

    # Where replies land. Their account address unless they gave a different
    # one on their profile - and never blank, because a letter no employer
    # can answer is worse than no letter.
    reply_to = (profile.get("email") or user["email"] or "").strip()
    if "@" not in reply_to:
        return render(request, "mail.html", user=user, mail=None,
                      vault_ready=True, managed_ready=True,
                      managed_preview="", profile=profile,
                      error="We need a real address to send replies to "
                            "before we can issue you a sending one.")

    address = db.issue_managed_address(user["id"], profile.get("name") or "",
                                       user["email"])
    first_time = db.get_mail_account(user["id"]) is None
    db.save_mail_account(
        user["id"], address=address,
        host=config.MANAGED_MAIL_HOST, port=config.MANAGED_MAIL_PORT,
        password=config.MANAGED_MAIL_KEY, kind="managed", reply_to=reply_to)
    if first_time:
        db.save_send_settings(user["id"], auto_send=1)
    return RedirectResponse("/setup", status_code=303)


@app.post("/setup/mail", response_class=HTMLResponse)
async def mail_save(request: Request):
    """Connect a mail account, but only after proving it works.

    The verification is not a nicety. Storing credentials that turn out to be
    wrong means the user believes their letters are going out while nothing
    is happening, which is the worst failure this product has.
    """
    user, blocked = _gate(request)
    if blocked:
        return blocked

    if not vault.available():
        return render(request, "mail.html", user=user, mail=None,
                      vault_ready=False, profile=db.load_profile(user["id"]) or {},
                      error="Automatic sending is switched off at the moment, "
                            "so there is nothing to connect yet. Letters are "
                            "still written for you to send.")

    form = await request.form()
    address = (form.get("address") or "").strip()
    password = form.get("password") or ""
    guessed = delivery.guess_host(address)
    host = (form.get("host") or (guessed[0] if guessed else "")).strip()
    try:
        port = int(form.get("port") or (guessed[1] if guessed else 465))
    except (TypeError, ValueError):
        port = 465

    def again(message):
        # The Recruited option has to survive this screen. Somebody who has
        # just been told their app password was rejected is exactly the person
        # who wants the route that needs no password, and dropping it from the
        # error render would hide it at the only moment it is obviously
        # useful.
        profile = db.load_profile(user["id"]) or {}
        return render(request, "mail.html", user=user, mail=None,
                      vault_ready=True, error=message, address=address,
                      host=host, port=port,
                      managed_ready=config.managed_mail_available(),
                      managed_preview=(
                          db.issue_managed_address(
                              user["id"], profile.get("name") or "",
                              user["email"])
                          if config.managed_mail_available() else ""),
                      profile=profile)

    if not address or "@" not in address:
        return again("That does not look like an email address.")
    if not password:
        return again("The app password is missing.")
    if not host:
        return again("We do not know the mail server for that address - "
                     "please fill in the server and port yourself.")

    # Three outcomes, not two, and conflating the last two locked every user
    # out of the product's main feature.
    #
    #   proved to work      -> store it, verified
    #   proved to be wrong  -> refuse, and say so. Unchanged.
    #   could not be asked  -> store it unchecked, and say THAT
    #
    # The third is the common case on free hosting, which blocks outbound
    # SMTP almost everywhere to stop spam. On this plan a correct Gmail app
    # password is unreachable-not-wrong every single time, and the old code
    # told the user their password had been rejected - an accusation it had
    # no evidence for, about the one step it needs them to get right.
    #
    # The sweep runs on GitHub Actions, which is not blocked, so the proof
    # still happens before a single letter goes out. Only its location moves.
    # Unreachable is caught FIRST because it is a subclass, and everything
    # else still refuses exactly as it did before. Only the one failure that
    # has been positively identified is relaxed; an unrecognised error is not
    # quietly assumed to be this host's fault.
    verified = True
    try:
        delivery.verify(host=host, port=port, username=address,
                        password=password)
    except delivery.DeliveryUnreachableError:
        verified = False
    except delivery.DeliveryError as exc:
        return again(str(exc))

    first_time = not db.get_mail_account(user["id"])
    db.save_mail_account(user["id"], address=address, host=host, port=port,
                         password=password, verified=verified)
    # Connecting a mailbox to a thing whose stated job is to send letters from
    # it IS the decision to let it send. Leaving automatic sending off after
    # that is a second, hidden step that people finish setup without ever
    # finding, and then wonder why nothing goes out. The holding window and
    # the daily cap are what make this safe to default on, and it is one
    # checkbox to turn off.
    if first_time:
        db.save_send_settings(user["id"], auto_send=1)
    return RedirectResponse("/setup", status_code=303)


@app.post("/setup/mail/forget")
def mail_forget(request: Request):
    """Disconnect. Turns automatic sending off in the same breath, because
    leaving it on with no way to send would silently do nothing."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    db.forget_mail_account(user["id"])
    db.save_send_settings(user["id"], auto_send=0)
    return RedirectResponse("/setup", status_code=303)


@app.get("/cv")
def download_cv(request: Request):
    """Give the user back exactly what they uploaded."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    row = db.get_cv(user["id"])
    if not row:
        return RedirectResponse("/setup", status_code=303)
    from fastapi.responses import Response
    return Response(
        bytes(row["blob"]),
        media_type=delivery.guess_attachment_type(row["filename"]),
        headers={"Content-Disposition":
                 f'attachment; filename="{row["filename"]}"'})


@app.post("/cv/delete")
def remove_cv(request: Request):
    user, blocked = _gate(request)
    if blocked:
        return blocked
    db.delete_cv(user["id"])
    return RedirectResponse("/setup", status_code=303)


@app.post("/send-now")
def send_now(request: Request):
    """Send everything due, without waiting for the next sweep."""
    user, blocked = _gate(request)
    if blocked:
        return blocked
    report = autosend.send_due_for_user(user["id"])
    print(f"[send] user {user['id']}: {report.summary()}")
    return RedirectResponse("/drafts", status_code=303)

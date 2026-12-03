"""Storage that runs on SQLite locally and Postgres in production.

One interface, two backends, chosen by whether DATABASE_URL is set. The point
is not portability for its own sake - it is that the tests stay fast and
offline while the deployed app keeps its data somewhere that survives a
redeploy.

Why this exists at all: every free app host either sleeps or has no persistent
disk. A SQLite file on such a host is wiped by the next deploy, taking the
customer table with it. Supabase gives a free Postgres that outlives the app
process, so the app can be disposable and the data cannot.

The SQL is written once, in the dialect both understand. Only three things
actually differ, and each is handled in one place:

  - placeholders: `?` here, rewritten to `%s` for Postgres
  - auto-increment keys: AUTOINCREMENT against GENERATED ... AS IDENTITY
  - RETURNING on insert, which SQLite gained late enough that lastrowid is
    still the safer route there
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager

from . import config

# A Supabase connection string. When absent, everything falls back to the
# local file, which is what the tests and `--reload` development use.
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()
IS_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))

_PLACEHOLDER = re.compile(r"\?")

# psycopg prepares a statement automatically once it has seen it a few times,
# which is a straight win against a real server and a bug against a
# transaction pooler: the pooler hands the next query to a different backend
# that has never heard of the prepared statement, and it fails with
# "prepared statement does not exist" - intermittently, under load, which is
# the worst way to find out.
#
# Supabase's transaction pooler listens on 6543 and its session pooler on
# 5432. Only the former reassigns backends mid-session, so preparation is
# disabled for that one alone rather than everywhere.
def _prepare_threshold():
    if ":6543" in DATABASE_URL:
        return None
    return 5


_PREPARE_THRESHOLD = _prepare_threshold()


def _sql(query: str) -> str:
    """`?` is the placeholder everywhere in this codebase; Postgres wants %s."""
    return _PLACEHOLDER.sub("%s", query) if IS_POSTGRES else query


# ----------------------------------------------------------------------
# schema
# ----------------------------------------------------------------------
def _schema() -> str:
    key = ("INTEGER PRIMARY KEY GENERATED ALWAYS AS IDENTITY" if IS_POSTGRES
           else "INTEGER PRIMARY KEY AUTOINCREMENT")
    # Postgres spells a byte string BYTEA; SQLite calls it BLOB and would
    # otherwise store it with TEXT affinity, which mangles a PDF.
    blob = "BYTEA" if IS_POSTGRES else "BLOB"
    return f"""
CREATE TABLE IF NOT EXISTS users (
    id              {key},
    email           TEXT    NOT NULL UNIQUE,
    created_at      BIGINT  NOT NULL,
    last_seen_at    BIGINT,
    stripe_customer_id     TEXT,
    stripe_subscription_id TEXT,
    -- Took one of the free launch places. A column rather than a count of
    -- early user ids, because "the first three" has to stay the same three
    -- after somebody deletes their account.
    free_spot       INTEGER NOT NULL DEFAULT 0,
    -- 'none' until Stripe says otherwise on a verified webhook. Never
    -- inferred from a redirect: anyone can arrive at a success page.
    subscription_status    TEXT NOT NULL DEFAULT 'none',
    paid_until      BIGINT
);

CREATE TABLE IF NOT EXISTS profiles (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    data        TEXT    NOT NULL,
    updated_at  BIGINT  NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    id           {key},
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_title    TEXT NOT NULL,
    company      TEXT NOT NULL,
    location     TEXT,
    listing_url  TEXT,
    salary_text  TEXT,
    score        INTEGER,
    to_email     TEXT,
    to_name      TEXT,
    contact_tier INTEGER,
    subject      TEXT,
    body         TEXT,
    status       TEXT NOT NULL DEFAULT 'draft',
    created_at   BIGINT NOT NULL,
    sent_at      BIGINT
);

CREATE INDEX IF NOT EXISTS drafts_by_user
    ON drafts(user_id, status, created_at DESC);

-- One email per employer, ever. Enforced in the schema because the cost of
-- getting it wrong is a real person receiving the same pitch twice.
CREATE TABLE IF NOT EXISTS contacted (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    company_key TEXT    NOT NULL,
    first_at    BIGINT  NOT NULL,
    PRIMARY KEY (user_id, company_key)
);

CREATE TABLE IF NOT EXISTS do_not_contact (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    company_key TEXT    NOT NULL,
    reason      TEXT,
    added_at    BIGINT  NOT NULL,
    PRIMARY KEY (user_id, company_key)
);

-- Everywhere a letter has gone, by where it went rather than who it was for.
-- `contacted` remembers COMPANY NAMES, and a name is a weak handle: TMM
-- Recruitment and Thorpe Molloy McCulloch are one agency with two names, and
-- an advert naming "Protea" and a reply signed "Protea Recruitment" key
-- differently. The address does not change with the spelling. mail_key is a
-- business domain, or the whole address at a shared provider (gmail.com is
-- a million strangers, not one employer). reason is empty for "written to"
-- and says why for a block. Either way the answer is the same: not again.
CREATE TABLE IF NOT EXISTS contacted_mail (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    mail_key    TEXT    NOT NULL,
    first_at    BIGINT  NOT NULL,
    reason      TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, mail_key)
);

CREATE TABLE IF NOT EXISTS seen_listings (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    external_id TEXT    NOT NULL,
    outcome     TEXT,
    seen_at     BIGINT  NOT NULL,
    PRIMARY KEY (user_id, external_id)
);

-- The user's own mail account, so letters can be sent as them rather than
-- as this service. The password is always ciphertext; see vault.py. It is a
-- separate table from users so that a dump of the user list - the thing most
-- likely to be shared around for support or analytics - carries no secrets.
-- How a user's letters get sent. Two kinds, and `kind` says which:
--
--   'own'      their own mailbox, their own credentials, From = address.
--              The default, and the one that reads best to an employer.
--   'managed'  an address we issued at MANAGED_MAIL_DOMAIN. `address` is
--              that address, `secret` is the shared provider key, and
--              `reply_to` is the user's real inbox so answers reach them
--              without their own address ever being used to send.
CREATE TABLE IF NOT EXISTS mail_accounts (
    user_id      INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    address      TEXT    NOT NULL,
    host         TEXT    NOT NULL,
    port         INTEGER NOT NULL,
    secret       TEXT    NOT NULL,
    kind         TEXT    NOT NULL DEFAULT 'own',
    reply_to     TEXT    NOT NULL DEFAULT '',
    verified_at  BIGINT,
    last_error   TEXT,
    updated_at   BIGINT  NOT NULL
);

-- Every letter sent from a Recruited address, so the provider's shared
-- daily allowance can be counted before a send rather than discovered from a
-- rejection. One row per send, dated, across all users - because the cap is
-- across all users.
CREATE TABLE IF NOT EXISTS managed_sends (
    id       {key},
    user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sent_at  BIGINT  NOT NULL
);
CREATE INDEX IF NOT EXISTS managed_sends_by_day ON managed_sends(sent_at);

-- The CV lives in the database rather than on disk, for the same reason
-- everything else does: the app process is disposable and free hosts have no
-- persistent disk. A CV is a couple of hundred kilobytes, which a database
-- carries without complaint.
CREATE TABLE IF NOT EXISTS cvs (
    user_id      INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    filename     TEXT    NOT NULL,
    content_type TEXT    NOT NULL,
    blob         {blob}  NOT NULL,
    extracted    TEXT,
    uploaded_at  BIGINT  NOT NULL
);

-- How this user wants letters to go out. Separate row per user because it is
-- the setting most likely to differ between two people paying the same money.
CREATE TABLE IF NOT EXISTS send_settings (
    user_id        INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    auto_send      INTEGER NOT NULL DEFAULT 0,
    -- Minutes a draft waits before it goes. Automatic still means automatic;
    -- this is the window in which a letter that should not go out can be
    -- stopped, and it costs nothing because employers do not read email in
    -- the ninety seconds after it is written.
    hold_minutes   INTEGER NOT NULL DEFAULT 60,
    daily_cap      INTEGER NOT NULL DEFAULT 12,
    -- How far back a sweep looks for listings. Two days is the default
    -- because a job posted this morning has ten applicants and one posted
    -- three weeks ago has three hundred, but a new account with an empty
    -- queue has every reason to widen it once and catch up.
    search_days    INTEGER NOT NULL DEFAULT 2,
    paused_until   BIGINT,
    updated_at     BIGINT  NOT NULL
);

-- One row per letter that actually left. Kept even when the draft is deleted,
-- because "did we already write to this person" must outlive tidying up.
CREATE TABLE IF NOT EXISTS sent_log (
    id         {key},
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    draft_id   INTEGER,
    to_email   TEXT NOT NULL,
    company    TEXT,
    sent_at    BIGINT NOT NULL,
    ok         INTEGER NOT NULL DEFAULT 1,
    error      TEXT
);

CREATE INDEX IF NOT EXISTS sent_by_user ON sent_log(user_id, sent_at DESC);

-- What a "Look for work now" run is doing, right now, for one user.
--
-- In the database rather than in memory on purpose. The work happens on a
-- background thread and the person watching it reloads pages, locks their
-- phone, and comes back - so the progress has to be somewhere any request can
-- read, not somewhere only the request that started it can see.
--
-- One row per user: a user has at most one run in flight, and starting a
-- second while the first is going is the thing this row exists to prevent.
CREATE TABLE IF NOT EXISTS run_progress (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    -- 'running', 'done' or 'failed'. Never a fourth thing: a page that cannot
    -- tell which of those it is has nothing useful to show.
    state       TEXT    NOT NULL,
    -- The sentence shown to the person waiting, in their language, saying
    -- what is happening now - not a percentage on its own, which tells
    -- somebody nothing about whether it is stuck.
    step        TEXT    NOT NULL DEFAULT '',
    -- Where it has got to. total 0 means "no idea yet", which is honest
    -- during the harvest: nothing knows how many listings exist until the job
    -- boards have answered.
    done        INTEGER NOT NULL DEFAULT 0,
    total       INTEGER NOT NULL DEFAULT 0,
    drafted     INTEGER NOT NULL DEFAULT 0,
    -- What it ended up doing, or what went wrong. Shown once it finishes.
    result      TEXT    NOT NULL DEFAULT '',
    started_at  BIGINT  NOT NULL,
    updated_at  BIGINT  NOT NULL
);

CREATE TABLE IF NOT EXISTS login_tokens (
    jti        TEXT PRIMARY KEY,
    used_at    BIGINT
);

-- Which sign-in links also have a six-digit code, for whom, and until when.
-- The code itself is never stored: it is worked out from the link id with
-- the site's secret (auth.login_code). Spent through login_tokens, like the
-- link it belongs to.
CREATE TABLE IF NOT EXISTS login_codes (
    jti        TEXT PRIMARY KEY,
    email      TEXT NOT NULL,
    expires_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS rate_hits (
    bucket     TEXT    NOT NULL,
    window_at  BIGINT  NOT NULL,
    hits       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (bucket, window_at)
);

-- How many people reached each page. A tally and nothing else: no cookie, no
-- address, no marker of any kind that could pick one reader out of it or
-- follow them from one page to the next. See views.py for why that limit is
-- deliberate and what it costs.
CREATE TABLE IF NOT EXISTS page_views (
    path       TEXT    NOT NULL,
    -- The referring HOST, or '' for an app tap with no referrer, or 'self'
    -- for moving around inside the site.
    source     TEXT    NOT NULL DEFAULT '',
    -- 'person' or 'robot'. Every share is fetched by a link preview before a
    -- human sees it, so a page that did not separate them would report a
    -- crawler as an audience.
    kind       TEXT    NOT NULL DEFAULT 'person',
    hour_at    BIGINT  NOT NULL,
    views      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (path, source, kind, hour_at)
);

-- The funnel, one row per thing that happened to somebody for the first time.
--
-- WHY A TABLE RATHER THAN COUNTING THE OTHER TABLES. Most of these can be
-- derived today: "has a CV" is a row in cvs, "has sent" is a row in sent_log.
-- What cannot be derived is WHEN, once the row is deleted or replaced, and
-- every retention question is a question about when. A user who uploaded a CV
-- on day one and a user who uploaded one this morning look identical in cvs
-- and are completely different facts about the product.
--
-- WHY IT IS ONLY FIRSTS. A log of every send would be a second copy of
-- sent_log that can disagree with it. This records the transitions - the
-- first time each thing ever happened to an account - which is what a funnel
-- is, and nothing else.
CREATE TABLE IF NOT EXISTS events (
    id       {key},
    user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    -- signed_up, onboarded, first_email_sent, first_reply, first_interview,
    -- referred_user.
    kind     TEXT    NOT NULL,
    -- Empty for the once-ever events, which is what makes the uniqueness
    -- below do the idempotency for free: recording first_email_sent twice is
    -- a no-op rather than a second row nobody notices.
    --
    -- referred_user is the exception and the reason this column exists: it
    -- happens once per person referred, so it carries that person's id and
    -- the same pair can never be counted twice.
    ref      TEXT    NOT NULL DEFAULT '',
    at       BIGINT  NOT NULL,
    detail   TEXT    NOT NULL DEFAULT '',
    UNIQUE (user_id, kind, ref)
);

-- Where to send "an employer wrote back" to a phone, one row per browser a
-- person switched it on in. The endpoint is the push service's address for
-- that browser; p256dh and auth are the keys the message is encrypted to, so
-- the push service can deliver it but never read it. Deleted with the user,
-- and deleted when the push service says the browser has gone.
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id          {key},
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint    TEXT    NOT NULL UNIQUE,
    p256dh      TEXT    NOT NULL,
    auth        TEXT    NOT NULL,
    created_at  BIGINT  NOT NULL
);

-- People who asked for the weekly job-hunting tips, and nobody else. A row
-- is made when somebody types their address, but nothing is sent to it
-- except the one confirmation email until they click it (confirmed_at).
-- Unsubscribing deletes the row: there is nothing to keep. Unconfirmed rows
-- are deleted after a week. See tips.py.
CREATE TABLE IF NOT EXISTS tip_subscribers (
    id            {key},
    email         TEXT    NOT NULL UNIQUE,
    token         TEXT    NOT NULL UNIQUE,
    source        TEXT    NOT NULL DEFAULT '',
    created_at    BIGINT  NOT NULL,
    confirmed_at  BIGINT,
    sent_count    INTEGER NOT NULL DEFAULT 0,
    last_sent_at  BIGINT
);

-- The public employer directory: one page per company, showing only the
-- shared inboxes it publishes on its own website (careers@, jobs@, info@),
-- never a person's address or name. See app/directory.py.
CREATE TABLE IF NOT EXISTS employer_pages (
    slug        TEXT    PRIMARY KEY,
    company     TEXT    NOT NULL,
    domain      TEXT    NOT NULL,
    -- JSON list of objects with email, kind (hiring or general), found_on
    inboxes     TEXT    NOT NULL DEFAULT '[]',
    -- JSON list of recent adverts, if known: title, location, posted_at
    roles       TEXT    NOT NULL DEFAULT '[]',
    created_at  BIGINT  NOT NULL,
    checked_at  BIGINT  NOT NULL,
    -- Set when the company asks for the page to go. The row stays so the
    -- page is never rebuilt.
    removed_at  BIGINT
);

-- Every organisation the weekly outreach has looked at, keyed by its web
-- address, so each one is written to once, ever. outcome is sent or
-- no_address. See app/org_outreach.py.
CREATE TABLE IF NOT EXISTS outreach_log (
    org_key   TEXT    PRIMARY KEY,
    name      TEXT    NOT NULL DEFAULT '',
    address   TEXT    NOT NULL DEFAULT '',
    outcome   TEXT    NOT NULL,
    at        BIGINT  NOT NULL
);

-- Answers given on /start before an account exists, keyed by the id of the
-- sign-in link they were sent with. Kept server side so nothing personal
-- rides in the link itself, taken (and deleted) when that link is tapped,
-- and pruned after a couple of days if it never is.
CREATE TABLE IF NOT EXISTS signup_drafts (
    jti        TEXT    PRIMARY KEY,
    email      TEXT    NOT NULL,
    data       TEXT    NOT NULL,
    created_at BIGINT  NOT NULL
);

-- What a visitor leaving without an account said was stopping them, when
-- they chose to type something. Anonymous: no address, no cookie, nothing
-- tying a row to a person. The choice itself is counted in page_views; this
-- keeps only the optional line of text. See app/pulse.py.
CREATE TABLE IF NOT EXISTS feedback (
    id      {key},
    at      BIGINT  NOT NULL,
    page    TEXT    NOT NULL DEFAULT '',
    reason  TEXT    NOT NULL DEFAULT '',
    text    TEXT    NOT NULL DEFAULT ''
);

-- Steps of a visitor's journey, ONLY for visitors who accepted the
-- analytics cookie. vid is a random code naming a browser, never a person,
-- and is never joined to an account. Deleted after 90 days. See journey.py.
CREATE TABLE IF NOT EXISTS journey_events (
    vid     TEXT    NOT NULL,
    at      BIGINT  NOT NULL,
    kind    TEXT    NOT NULL,
    path    TEXT    NOT NULL DEFAULT '',
    detail  TEXT    NOT NULL DEFAULT '',
    source  TEXT    NOT NULL DEFAULT '',
    variant TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS journey_events_at ON journey_events (at);

-- One row per fact the site needs to remember about itself between restarts.
-- Deliberately not a settings table: nothing a human sets belongs here, only
-- things a process wrote down so a later process does not repeat work. The
-- first of them is which set of URLs was last submitted to IndexNow, so a
-- free instance waking from sleep does not resubmit the whole site.
CREATE TABLE IF NOT EXISTS site_meta (
    key        TEXT    PRIMARY KEY,
    value      TEXT    NOT NULL DEFAULT '',
    updated_at BIGINT  NOT NULL DEFAULT 0
);

-- What reading a company's website taught us, one row per site, so the
-- next read skips pages that do not exist and leaves alone a site that
-- refused us. pages is JSON {{path: [kind, when]}}. See app/learning.py.
CREATE TABLE IF NOT EXISTS crawl_facts (
    domain      TEXT    PRIMARY KEY,
    found_by    TEXT    NOT NULL DEFAULT '',
    pages       TEXT    NOT NULL DEFAULT '{{}}',
    rest_until  BIGINT  NOT NULL DEFAULT 0,
    agency      INTEGER NOT NULL DEFAULT 0,
    reads       INTEGER NOT NULL DEFAULT 0,
    read_at     BIGINT  NOT NULL DEFAULT 0
);

-- What each sent letter was like and what came back. Counts and categories
-- only: never the text, a name, an address or the account. draft_id is the
-- only link, and it goes with the draft when an account is deleted.
CREATE TABLE IF NOT EXISTS letter_lessons (
    draft_id      BIGINT  PRIMARY KEY,
    words         INTEGER,
    length        TEXT,
    asks_question INTEGER,
    subject_kind  TEXT,
    address_kind  TEXT,
    advertiser    TEXT,
    weekday       TEXT,
    send_hour     TEXT,
    followed_up   INTEGER,
    outcome       TEXT    NOT NULL DEFAULT '',
    outcome_days  INTEGER,
    synced_at     BIGINT
);
"""


# ----------------------------------------------------------------------
# connections
# ----------------------------------------------------------------------
class Row(dict):
    """Rows behave like the sqlite3.Row the rest of the code expects."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


@contextmanager
def connect():
    if IS_POSTGRES:
        import psycopg
        from psycopg.rows import dict_row
        conn = psycopg.connect(DATABASE_URL, row_factory=dict_row,
                               connect_timeout=15,
                               prepare_threshold=_PREPARE_THRESHOLD)
        try:
            yield _PgWrapper(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        import sqlite3
        conn = sqlite3.connect(config.DB_PATH, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


class _PgWrapper:
    """Gives a psycopg connection the handful of sqlite3 habits used here."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, query, args=()):
        cur = self._conn.cursor()
        cur.execute(_sql(query), tuple(args))
        return _PgCursor(cur)

    def executescript(self, script):
        cur = self._conn.cursor()
        cur.execute(script)
        return _PgCursor(cur)


class _PgCursor:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        row = self._cur.fetchone()
        return Row(row) if row else None

    def fetchall(self):
        return [Row(r) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def rowcount(self) -> int:
        """Rows an UPDATE or DELETE touched, as sqlite3 reports it. Missing
        until 2 October, when the tips job's clean-up asked for it and the
        Postgres path raised where SQLite had passed every test."""
        return self._cur.rowcount

    @property
    def lastrowid(self):
        # Callers that need the new id use insert_returning_id instead; this
        # exists so an accidental read fails loudly rather than silently
        # handing back the wrong number.
        raise NotImplementedError(
            "use insert_returning_id() - lastrowid has no meaning on Postgres")


def insert_returning_id(conn, table: str, columns, values) -> int:
    """Insert one row and return its new id, on either backend."""
    cols = ", ".join(columns)
    marks = ", ".join("?" * len(columns))
    if IS_POSTGRES:
        row = conn.execute(
            f"INSERT INTO {table} ({cols}) VALUES ({marks}) RETURNING id",
            values).fetchone()
        return int(row["id"])
    return conn.execute(
        f"INSERT INTO {table} ({cols}) VALUES ({marks})", values).lastrowid


# Columns added after a table already existed somewhere. CREATE TABLE IF NOT
# EXISTS does nothing to a table that is already there, so a new column needs
# its own ALTER - and SQLite has no ADD COLUMN IF NOT EXISTS, so the only
# portable test for "is it there already" is to try it and see.
#
# Each attempt gets its own connection on purpose: Postgres aborts the whole
# transaction on a failed statement, so sharing one would mean the first
# already-applied migration silently killed every migration after it.
_ADDED_COLUMNS = [
    ("send_settings", "search_days", "INTEGER NOT NULL DEFAULT 2"),
    # Where a row came from when it was not written here. Empty for everything
    # the product produced itself; the personal machine's own listing id for
    # an application carried across from the founder's history.
    #
    # It exists to make that import repeatable. Without a handle on the row,
    # running the importer twice doubles somebody's application count and
    # halves their reply rate, and there is no way to tell the copies apart
    # afterwards to undo it.
    ("drafts", "imported_ref", "TEXT NOT NULL DEFAULT ''"),
    ("users", "free_spot", "INTEGER NOT NULL DEFAULT 0"),
    # How this mailbox sends. 'own' is a user's own SMTP credentials and is
    # the default precisely because every row that existed before this column
    # did was one of those - a default of 'managed' would have silently
    # rerouted every existing customer's letters through a domain they never
    # agreed to send from.
    ("mail_accounts", "kind", "TEXT NOT NULL DEFAULT 'own'"),
    # Where replies go. Empty on an 'own' account, where the From address is
    # already the user's and needs no redirect.
    ("mail_accounts", "reply_to", "TEXT NOT NULL DEFAULT ''"),
    # WHY a listing scored what it did. The scorer has always produced this
    # and the drafts table had nowhere to put it, so the screen showed a bare
    # "scored 78" and threw the reasoning away. A number with no reasoning is
    # something to be suspicious of; the same number with "matches subsea
    # cable testing, pays above your floor, 40 minutes from Aberdeen" is
    # something to act on.
    ("drafts", "score_reason", "TEXT NOT NULL DEFAULT ''"),
    # What came back. A SEPARATE column from `status` on purpose: status says
    # where a letter is (drafted, sent, discarded) and outcome says what the
    # employer did about it. Folding them together would mean a reply
    # overwriting the record that it was ever sent.
    #
    # Empty until the user says otherwise. The machine can now NOTICE that an
    # employer has been in touch - see reply_seen_at below - but noticing is
    # not the same as knowing what it was, so this column still only ever
    # holds what a person said.
    ("drafts", "outcome", "TEXT NOT NULL DEFAULT ''"),
    ("drafts", "outcome_at", "BIGINT"),
    # When something arrived in the user's inbox FROM the address we wrote to.
    #
    # Deliberately not `outcome`. An IMAP search can prove a message exists;
    # it cannot tell a real reply from "thank you for your application, please
    # use our portal". The landing page promises out loud that autoresponders
    # are not counted, and the whole argument for this product is that its
    # numbers are checkable - so a FROM match sets this, the user taps what it
    # actually was, and the published reply rate keeps coming from the person
    # who read the thing.
    ("drafts", "reply_seen_at", "BIGINT"),
    # Where this account came from, captured on the FIRST page they landed on
    # rather than at sign-up. Sign-in here is a link in an email, so by the
    # time the account exists the request carries no referrer and no campaign
    # - every user would be recorded as "direct", including the ones a channel
    # actually worked for. See attribution.py.
    ("users", "utm_source", "TEXT NOT NULL DEFAULT ''"),
    ("users", "utm_campaign", "TEXT NOT NULL DEFAULT ''"),
    ("users", "landing_path", "TEXT NOT NULL DEFAULT ''"),
    # The referral code they arrived on, kept as the raw string, and the user
    # it resolved to. Both, because they answer different questions: the code
    # survives even if that account is later deleted, and the id is what the
    # reward is paid to.
    ("users", "ref_code", "TEXT NOT NULL DEFAULT ''"),
    ("users", "referred_by", "INTEGER"),
    # This account's OWN code, the one they hand out. Generated on demand
    # rather than at sign-up, so the column is empty for anybody who has never
    # opened the referral screen and the codes in circulation are only the
    # ones somebody asked for.
    ("users", "referral_code", "TEXT NOT NULL DEFAULT ''"),
    # One polite nudge on a letter nobody has answered. Off unless the user
    # turns it on: it is a second email in their name, and nobody should find
    # out from a recruiter that their account sends those.
    ("send_settings", "follow_up", "INTEGER NOT NULL DEFAULT 0"),
    # Who the sweep writes to: 'both' (employers and recruitment agencies,
    # which is what it always did), 'employers' or 'recruiters'. And on what
    # terms: '' for any, else a comma list of permanent, contract, temp. An
    # advert that doesn't say is never filtered out. See jobseeker/agencies.py.
    ("send_settings", "audience", "TEXT NOT NULL DEFAULT 'both'"),
    ("send_settings", "work_types", "TEXT NOT NULL DEFAULT ''"),
    # Who placed the advert a draft answers, and on what terms, so the card
    # can say "recruitment agency" and "contract" rather than leave it to be
    # worked out from the letter.
    ("drafts", "advertiser", "TEXT NOT NULL DEFAULT ''"),
    ("drafts", "contract", "TEXT NOT NULL DEFAULT ''"),
    ("drafts", "followup_sent_at", "BIGINT"),
    # What a sent_log row was. The daily cap counts every email that left,
    # because the user's mailbox does; /numbers counts only applications,
    # because a nudge is not a second letter and must not look like one.
    ("sent_log", "kind", "TEXT NOT NULL DEFAULT 'letter'"),
    # The end-of-day email to the user themselves, and when it last went.
    ("send_settings", "digest", "INTEGER NOT NULL DEFAULT 0"),
    ("send_settings", "last_digest_at", "BIGINT"),
    # The score (out of 100) a listing must reach before a letter is
    # written. 70 is what every account used before this column existed.
    ("send_settings", "min_score", "INTEGER NOT NULL DEFAULT 70"),
    # Interview questions and answer outlines for this application, as JSON,
    # built once when the user asks. See prep.py.
    ("drafts", "interview_prep", "TEXT NOT NULL DEFAULT ''"),
    # Straight-line miles from the person's home, when both ends could be
    # found. Empty means unknown, never zero. See jobseeker/geo.py.
    ("drafts", "distance_miles", "INTEGER"),
    # Current directors of a small employer, from Companies House: names
    # only, comma-separated, as a pointer to who is likely hiring. Empty
    # when the firm is not small, not matched, or the key is not set.
    ("drafts", "directors", "TEXT NOT NULL DEFAULT ''"),
    # 1 for an account made on /start without a sign-in link, until a link
    # sent to that address is tapped. Every account before this column came
    # through a link, so the default is confirmed. See main.py's start_submit.
    ("users", "email_unconfirmed", "INTEGER NOT NULL DEFAULT 0"),
    # Bumped when an unconfirmed address is confirmed, which signs out every
    # session made before that. Otherwise somebody who typed another
    # person's address first would keep a way into the account its real owner
    # goes on to use.
    ("users", "session_epoch", "INTEGER NOT NULL DEFAULT 0"),
]


def _add_missing_columns() -> None:
    for table, column, spec in _ADDED_COLUMNS:
        try:
            with connect() as c:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")
        except Exception:
            pass                      # already there, which is the normal case


def init() -> None:
    """Create the schema if it is not there. Safe to call on every boot: every
    statement in _schema() is IF NOT EXISTS, and every migration is retried
    until it fails as a duplicate."""
    with connect() as c:
        c.executescript(_schema())
    _add_missing_columns()
    _lock_tables()


def _lock_tables() -> None:
    """Row-level security on every table, on Supabase.

    The app connects as the tables' owner, which RLS does not restrict, so
    this changes nothing for it. What it closes is the project's public API:
    a table with RLS off is readable by anybody holding the project's
    publishable key if the role is ever granted on it, and Supabase flags
    every such table. Several of these were created without it; any table
    added later gets it on the next boot."""
    if not IS_POSTGRES:
        return
    import re as _re
    for table in _re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", _schema()):
        try:
            with connect() as c:
                c.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        except Exception:
            pass


def describe() -> str:
    """A one-line description safe to print in a log or a health page.

    Parsed rather than split on "@", so the password in the connection string
    can never end up in output. Only the host is ever shown.
    """
    if IS_POSTGRES:
        from urllib.parse import urlsplit
        host = urlsplit(DATABASE_URL).hostname or "a local socket"
        return f"postgres at {host}"
    return f"sqlite at {config.DB_PATH}"


def ping() -> bool:
    """Touch the database. Used by the scheduled run to keep a free-tier
    Supabase project from pausing itself after a quiet week - a paused
    database means nobody can sign in, and it fails silently."""
    try:
        with connect() as c:
            c.execute("SELECT 1")
        return True
    except Exception as exc:
        print(f"[store] ping failed: {exc}")
        return False

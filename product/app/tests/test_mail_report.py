"""What the mail service did with our emails, and lifting its block.

  1. Accounts by number only: no address in the output, even inside a
     bounce message.
  2. A block is lifted only for an account that asked for a sign-in today.
"""

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app.tests.test_app import AppTestCase  # noqa: E402


class NoLeak(AppTestCase):
    """build_app leaves what it sets in os.environ; a Brevo key left behind
    makes every later test try to send real mail."""

    def setUp(self):
        for k in ("BREVO_API_KEY", "APP_SMTP_ADDRESS"):
            self.addCleanup(os.environ.pop, k, None)
        super().setUp()


class Resp:
    def __init__(self, data=None, status=200, text=""):
        self._data, self.status_code, self.text = data or {}, status, text

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class Fake:
    def __init__(self, blocked):
        self.blocked, self.deleted = blocked, []

    def get(self, url, headers=None, params=None, timeout=None):
        if url.endswith("/smtp/blockedContacts"):
            return Resp({"contacts": [{"email": e, "reason": {"code": why}}
                                      for e, why in self.blocked.items()]})
        return Resp({"events": [
            {"date": "2026-12-02T20:01:00", "event": "requests"},
            {"date": "2026-12-02T20:01:01", "event": "blocked",
             "reason": f"blocked: {params['email']} flagged earlier"}]})

    def delete(self, url, headers=None, timeout=None):
        self.deleted.append(url.rsplit("/", 1)[1])
        return Resp(status=204)


class MailReport(NoLeak):
    env = {"BREVO_API_KEY": "test-key", "APP_SMTP_ADDRESS": "hello@example.org"}

    def setUp(self):
        super().setUp()
        from app import mail_report
        self.mr = mail_report
        db = self.main.db
        self.willow = db.get_or_create_user("willow@example.com")
        self.other = db.get_or_create_user("other@example.com")

    def test_the_report_names_numbers_never_addresses(self):
        fake = Fake({"willow@example.com": "contactFlaggedAsSpam"})
        out = self.mr.report(get=fake.get)
        text = repr(out)
        self.assertNotIn("@example.com", text)
        self.assertIn("<address>", text)
        self.assertEqual(out["blocked_accounts"], [self.willow["id"]])
        self.assertEqual(out["accounts"][str(self.willow["id"])]["BLOCKED"],
                         "contactFlaggedAsSpam")

    def test_unblock_only_for_an_account_asking_today(self):
        fake = Fake({"willow@example.com": "hardBounce",
                     "other@example.com": "hardBounce"})
        self.main.ratelimit.hit("login:email:willow@example.com",
                                limit=5, window=3600)
        out = self.mr.unblock(get=fake.get, delete=fake.delete)
        self.assertEqual(fake.deleted, ["willow@example.com"])
        self.assertIn(str(self.willow["id"]), out["unblocked"])
        self.assertIn(str(self.other["id"]), out["still_blocked"])
        self.assertNotIn("@", repr(out))

    def test_an_old_request_does_not_count(self):
        fake = Fake({"willow@example.com": "hardBounce"})
        self.main.ratelimit.hit("login:email:willow@example.com",
                                limit=5, window=3600)
        out = self.mr.unblock(get=fake.get, delete=fake.delete,
                              now=time.time() + 3 * 86400)
        self.assertEqual(fake.deleted, [])
        self.assertIn(str(self.willow["id"]), out["still_blocked"])

    def test_they_are_jobs_the_site_will_run(self):
        from app import site_jobs
        self.assertIn("mail_report", site_jobs.JOBS)
        self.assertIn("mail_unblock", site_jobs.JOBS)


class Sender(NoLeak):
    env = {"BREVO_API_KEY": "test-key", "APP_SMTP_ADDRESS": "someone@gmail.com"}

    def test_it_names_the_domain_never_the_address(self):
        from app import mail_report

        def get(url, headers=None, params=None, timeout=None):
            if url.endswith("/senders/domains"):
                return Resp({"domains": [{"domain_name": "example.org",
                                          "authenticated": False,
                                          "verified": True}]})
            if url.endswith("/senders"):
                return Resp({"senders": [{"email": "someone@gmail.com",
                                          "active": True}]})
            return Resp({})
        out = mail_report.sender(get)
        self.assertEqual(out["from_domain"], "gmail.com")
        self.assertTrue(out["from_is_free_mail"])
        self.assertEqual(out["brevo_domains"][0]["authenticated"], False)
        self.assertNotIn("someone", repr(out))


class Domain(NoLeak):
    env = {"BREVO_API_KEY": "test-key", "APP_SMTP_ADDRESS": "someone@gmail.com",
           "BASE_URL": "https://www.recruited.example"}

    def fake(self, authenticated):
        calls = {"post": [], "put": []}
        state = {"exists": False}

        def get(url, headers=None, params=None, timeout=None):
            if url.endswith("/senders/domains/recruited.example"):
                if not state["exists"]:
                    return Resp(status=404)
                return Resp({"domain": "recruited.example",
                             "authenticated": authenticated, "verified": True,
                             "dns_records": {"dkim_record": {
                                 "type": "TXT", "host_name": "mail._domainkey",
                                 "value": "k=rsa;p=abc"}}})
            if url.endswith("/senders"):
                return Resp({"senders": []})
            return Resp({})

        def post(url, headers=None, json=None, timeout=None):
            calls["post"].append((url, json))
            state["exists"] = True
            return Resp(status=201)

        def put(url, headers=None, timeout=None):
            calls["put"].append(url)
            return Resp(status=200)
        return get, post, put, calls

    def test_it_adds_the_domain_and_says_what_dns_wants(self):
        from app import mail_domain
        get, post, put, calls = self.fake(authenticated=False)
        out = mail_domain.run(get=get, post=post, put=put)
        self.assertEqual(out["domain"], "recruited.example")
        self.assertEqual(calls["post"][0][1], {"name": "recruited.example"})
        self.assertEqual(len(calls["put"]), 1)
        self.assertFalse(out["authenticated"])
        self.assertEqual(out["dns_records"]["dkim_record"]["host_name"],
                         "mail._domainkey")
        self.assertNotIn("sender", out)

    def test_once_authenticated_it_adds_the_sender(self):
        from app import mail_domain
        get, post, put, calls = self.fake(authenticated=True)
        out = mail_domain.run(get=get, post=post, put=put)
        self.assertTrue(out["authenticated"])
        self.assertEqual(out["sender"], "hello@recruited.example added")
        self.assertIn(({"name": "Recruited", "email": "hello@recruited.example"}),
                      [j for _, j in calls["post"]])

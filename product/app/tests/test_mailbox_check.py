"""One email when a connected mailbox has never let us send.

  1. ONLY a mailbox never proved to work, with an error, connected three or
     more days ago.
  2. ONCE per connection. Entering the details again earns one more.
  3. It says how many letters are waiting and how to fix it.
"""

import os
import sys
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app.tests.test_app import AppTestCase  # noqa: E402

DAY = 86400
GMAIL_ERROR = ("could not reach smtp.gmail.com on port 465: Connection "
               "unexpectedly closed")


class Case(AppTestCase):
    def setUp(self):
        super().setUp()
        from app import mailbox_check
        self.check = mailbox_check
        self.db = self.main.db
        self.outbox = []

    def send(self, to, subject, body, headers=None):
        self.outbox.append({"to": to, "subject": subject, "body": body})

    def mailbox(self, *, days_ago=6, error=GMAIL_ERROR, verified=False,
                host="smtp.gmail.com", email="ivy@example.com", waiting=3):
        uid = self.db.get_or_create_user(email)["id"]
        at = self.db.now() - days_ago * DAY
        with self.db.connect() as c:
            c.execute("DELETE FROM mail_accounts WHERE user_id = ?", (uid,))
            c.execute("INSERT INTO mail_accounts (user_id, address, host, port, "
                      "secret, kind, verified_at, last_error, updated_at) "
                      "VALUES (?, ?, ?, 465, '', 'own', ?, ?, ?)",
                      (uid, email, host, at if verified else None, error, at))
        for i in range(waiting):
            self.db.add_draft(uid, company=f"Firm {i}", job_title="Fitter",
                              to_email=f"hr@firm{i}.example", status="draft",
                              subject="s", body="b")
        return uid

    def run_now(self, now=None):
        return self.check.send_due(now=now, send=self.send)


class WhoIsTold(Case):
    def test_six_days_of_failed_checks_gets_one_email(self):
        self.mailbox()
        self.assertEqual(self.run_now()["sent"], 1)
        mail = self.outbox[0]
        self.assertEqual(mail["to"], "ivy@example.com")
        self.assertIn("3 letters it has written for you are waiting unsent",
                      mail["body"])
        self.assertIn("app password", mail["body"])
        self.assertIn("/auth/verify?token=", mail["body"])
        self.assertIn("only email", mail["body"])

    def test_only_once(self):
        self.mailbox()
        self.run_now()
        self.run_now(now=self.db.now() + DAY)
        self.assertEqual(len(self.outbox), 1)

    def test_not_in_the_first_three_days(self):
        self.mailbox(days_ago=1)
        self.assertEqual(self.run_now()["sent"], 0)

    def test_not_when_it_works(self):
        self.mailbox(verified=True, error="")
        self.assertEqual(self.run_now()["sent"], 0)

    def test_not_when_nothing_has_gone_wrong_yet(self):
        self.mailbox(error="")
        self.assertEqual(self.run_now()["sent"], 0)

    def test_entering_the_details_again_earns_one_more(self):
        uid = self.mailbox(days_ago=10)
        self.run_now()
        with self.db.connect() as c:
            c.execute("UPDATE mail_accounts SET updated_at = ? WHERE "
                      "user_id = ?", (self.db.now() - 4 * DAY, uid))
        self.run_now()
        self.assertEqual(len(self.outbox), 2)

    def test_another_provider_is_not_told_about_google(self):
        self.mailbox(host="smtp.office365.com")
        self.run_now()
        self.assertNotIn("Google", self.outbox[0]["body"])

    def test_off_means_off(self):
        self.mailbox()
        with patch.dict(os.environ, {"MAILBOX_CHECK_ENABLED": "0"}):
            self.assertEqual(self.run_now()["reason"], "off")
        self.assertEqual(self.outbox, [])


class FromTheWebsite(Case):
    def test_the_site_job_runs_it(self):
        from app import site_jobs
        self.mailbox()
        with patch.object(self.main.auth, "send_app_email", self.send):
            r = self.client.post("/internal/run/mailbox", headers={
                "Authorization": f"Bearer {site_jobs.token('mailbox')}"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["sent"], 1)

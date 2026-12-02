"""The one email to existing accounts: a way back in, and what changed.

  1. ONCE PER ACCOUNT, EVER - including across runs.
  2. ONLY TO A PROVED ADDRESS, and never to the operator.
  3. IF THE "SENT" MARK CANNOT BE WRITTEN, NOTHING IS SENT.
  4. A REFUSAL IS TRIED AGAIN; the link in it signs the person in.
"""

import os
import sys
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app.tests.test_app import AppTestCase  # noqa: E402


class WelcomeBack(AppTestCase):
    env = {"ADMIN_EMAILS": "boss@example.com"}

    def setUp(self):
        super().setUp()
        from app import welcome_back
        self.wb = welcome_back
        self.outbox = []

    def send(self, to, subject, body, headers=None, html_body=""):
        self.outbox.append({"to": to, "subject": subject, "body": body,
                            "html": html_body})

    def run_now(self, send=None):
        return self.wb.send_due(send=send or self.send)

    def test_every_proved_account_gets_one_once(self):
        db = self.main.db
        db.get_or_create_user("ivy@example.com")
        db.get_or_create_user("joe@example.com")
        self.assertEqual(self.run_now()["sent"], 2)
        self.run_now()
        self.assertEqual(sorted(m["to"] for m in self.outbox),
                         ["ivy@example.com", "joe@example.com"])

    def test_not_the_operator_and_not_an_unproved_address(self):
        db = self.main.db
        db.get_or_create_user("boss@example.com")
        typed = db.get_or_create_user("typed@example.com")
        db.mark_unconfirmed(typed["id"])
        self.assertEqual(self.run_now()["sent"], 0)

    def test_what_it_says(self):
        db = self.main.db
        db.get_or_create_user("ivy@example.com")
        self.run_now()
        mail = self.outbox[0]
        self.assertIn("/auth/verify?token=", mail["body"])
        self.assertIn("6-digit code", mail["body"])
        self.assertIn("/account/delete", mail["body"])
        self.assertIn("only email like this", mail["body"])
        self.assertIn(">Sign in</a>", mail["html"])
        # No search yet: it says so, rather than pointing at settings.
        self.assertIn("doesn't know the job", mail["body"])

    def test_its_link_signs_the_person_in(self):
        self.main.db.get_or_create_user("ivy@example.com")
        self.run_now()
        link = self.outbox[0]["body"].split("/auth/verify?token=", 1)[1].split()[0]
        r = self.client.get(f"/auth/verify?token={link}", follow_redirects=False)
        self.assertEqual(r.status_code, 303)

    def test_a_refusal_is_tried_again(self):
        self.main.db.get_or_create_user("ivy@example.com")

        def refuse(*a, **k):
            raise RuntimeError("Brevo refused the message (400)")
        self.assertEqual(self.run_now(send=refuse)["failed"], 1)
        self.assertEqual(self.run_now()["sent"], 1)

    def test_no_mark_no_send(self):
        self.main.db.get_or_create_user("ivy@example.com")
        with patch.object(self.main.db, "get_meta", return_value=None), \
             patch.object(self.main.db, "set_meta", return_value=None):
            result = self.run_now()
        self.assertEqual(result["sent"], 0)
        self.assertEqual(self.outbox, [])

    def test_off_switch(self):
        self.main.db.get_or_create_user("ivy@example.com")
        with patch.dict(os.environ, {"WELCOME_BACK_ENABLED": "0"}):
            self.assertEqual(self.run_now()["reason"], "off")
        self.assertEqual(self.outbox, [])

    def test_it_is_a_job_the_site_will_run(self):
        from app import site_jobs
        self.assertIn("welcome_back", site_jobs.JOBS)

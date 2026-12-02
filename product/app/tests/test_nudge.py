"""The day-after nudge to an account that never said what job.

  1. ONE EMAIL, EVER, per account, and only between a day and a week old.
  2. ONLY WITH NO PROFILE. An account that answered the questions is
     already being searched for and has nothing to be reminded of.
  3. ONLY TO A PROVED ADDRESS. One typed on /start and never confirmed may be
     somebody else's.
  4. IF THE "ALREADY SENT" MARK CANNOT BE WRITTEN, NOTHING IS SENT, because
     tomorrow's run could not know and would send it again.
"""

import os
import sys
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app.tests.test_app import AppTestCase  # noqa: E402

DAY = 86400


class Case(AppTestCase):
    def setUp(self):
        super().setUp()
        from app import nudge
        self.nudge = nudge
        self.outbox = []

    def send(self, to, subject, body, headers=None):
        self.outbox.append({"to": to, "subject": subject, "body": body})

    def account(self, email="ivy@example.com", age_days=1.5):
        db = self.main.db
        user = db.get_or_create_user(email)
        with db.connect() as c:
            c.execute("UPDATE users SET created_at = ? WHERE id = ?",
                      (db.now() - int(age_days * DAY), user["id"]))
        return user

    def run_now(self, now=None):
        return self.nudge.send_due(now=now, send=self.send)


class WhoGetsOne(Case):
    def test_a_day_old_account_with_no_profile_gets_one(self):
        self.account()
        self.assertEqual(self.run_now()["sent"], 1)
        mail = self.outbox[0]
        self.assertEqual(mail["to"], "ivy@example.com")
        self.assertIn("/auth/verify?token=", mail["body"])
        self.assertIn("only reminder", mail["body"])

    def test_only_once_ever(self):
        self.account()
        self.run_now()
        self.run_now()
        self.run_now(now=self.main.db.now() + DAY)
        self.assertEqual(len(self.outbox), 1)

    def test_not_on_the_day_they_signed_up(self):
        self.account(age_days=0.2)
        self.assertEqual(self.run_now()["sent"], 0)

    def test_not_a_month_later(self):
        self.account(age_days=30)
        self.assertEqual(self.run_now()["sent"], 0)

    def test_not_when_they_already_have_a_profile(self):
        user = self.account()
        self.main.db.save_profile(user["id"], {"name": "Ivy"})
        self.assertEqual(self.run_now()["sent"], 0)

    def test_not_to_an_address_nobody_has_proved(self):
        user = self.account()
        self.main.db.mark_unconfirmed(user["id"])
        self.assertEqual(self.run_now()["sent"], 0)

    def test_off_means_off(self):
        self.account()
        with patch.dict(os.environ, {"NUDGE_ENABLED": "0"}):
            self.assertEqual(self.run_now()["reason"], "off")
        self.assertEqual(self.outbox, [])


class AtMostOnce(Case):
    def test_nothing_is_sent_if_the_mark_cannot_be_written(self):
        self.account()
        with patch.object(self.main.db, "set_meta", lambda k, v: None):
            result = self.run_now()
        self.assertEqual((result["sent"], result["skipped"]), (0, 1))
        self.assertEqual(self.outbox, [])

    def test_a_refused_send_is_tried_again_next_run(self):
        """2 December: Brevo refused GitHub's address and nothing left."""
        self.account()

        def refused(*a, **k):
            raise RuntimeError("Brevo refused the message (401)")
        self.assertEqual(self.nudge.send_due(send=refused)["failed"], 1)
        self.assertEqual(self.run_now()["sent"], 1)
        self.run_now()
        self.assertEqual(len(self.outbox), 1)

    def test_a_send_cut_off_halfway_is_never_repeated(self):
        user = self.account()
        self.main.db.set_meta(self.nudge.KEY.format(user["id"]), "sending:1")
        self.assertEqual(self.run_now()["sent"], 0)

    def test_a_refusal_after_the_week_is_up_is_left_alone(self):
        self.account(age_days=6.5)

        def refused(*a, **k):
            raise RuntimeError("refused")
        self.nudge.send_due(send=refused)
        self.run_now(now=self.main.db.now() + DAY)
        self.assertEqual(self.outbox, [])


class SentFromTheWebsite(Case):
    """The mail service refuses GitHub's addresses, so GitHub only asks."""

    def setUp(self):
        super().setUp()
        from app import site_jobs
        self.jobs = site_jobs

    def test_the_site_runs_the_job_for_the_right_token(self):
        self.account()
        with patch.object(self.main.auth, "send_app_email", self.send):
            r = self.client.post("/internal/run/nudge", headers={
                "Authorization": f"Bearer {self.jobs.token('nudge')}"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["sent"], 1)
        self.assertEqual(len(self.outbox), 1)

    def test_a_wrong_token_runs_nothing(self):
        self.account()
        with patch.object(self.main.auth, "send_app_email", self.send):
            r = self.client.post("/internal/run/nudge", headers={
                "Authorization": f"Bearer {self.jobs.token('tips')}"})
            none = self.client.post("/internal/run/nudge")
        self.assertEqual((r.status_code, none.status_code), (403, 403))
        self.assertEqual(self.outbox, [])

    def test_only_jobs_on_the_list(self):
        r = self.client.post("/internal/run/anything", headers={
            "Authorization": f"Bearer {self.jobs.token('anything')}"})
        self.assertEqual(r.status_code, 404)

    def test_the_github_end_sends_nothing_itself(self):
        calls = []

        class Reply:
            status_code = 200

            def json(self):
                return {"sent": 0}

        def post(url, headers, timeout):
            calls.append((url, headers))
            return Reply()
        self.assertEqual(self.jobs.ask_site("nudge", post=post, pause=0),
                         {"sent": 0})
        url, headers = calls[0]
        self.assertTrue(url.endswith("/internal/run/nudge"))
        self.assertEqual(headers["Authorization"],
                         f"Bearer {self.jobs.token('nudge')}")

    def test_a_refusal_from_the_site_is_not_retried(self):
        calls = []

        class Reply:
            status_code = 403
            text = "no"

        def post(url, headers, timeout):
            calls.append(url)
            return Reply()
        with self.assertRaises(RuntimeError):
            self.jobs.ask_site("nudge", post=post, pause=0)
        self.assertEqual(len(calls), 1)

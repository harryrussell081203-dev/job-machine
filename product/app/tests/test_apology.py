"""3 December: every account gets one apology with a code that works on any
device, and every sign-up from now on gets a code too."""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app.tests.test_app import AppTestCase  # noqa: E402


def code_in(text):
    return re.search(r"\b(\d{3}) (\d{3})\b", text).group(0).replace(" ", "")


class Apology(AppTestCase):
    def setUp(self):
        super().setUp()
        from app import apology
        self.apology = apology
        self.outbox = []

    def send(self, to, subject, body, headers=None, html_body=""):
        self.outbox.append({"to": to, "subject": subject, "body": body})

    def test_every_account_once(self):
        db = self.main.db
        db.get_or_create_user("willow@example.com")
        typed = db.get_or_create_user("typed@example.com")
        db.mark_unconfirmed(typed["id"])
        self.assertEqual(self.apology.send_due(send=self.send)["sent"], 2)
        self.apology.send_due(send=self.send)
        self.assertEqual(len(self.outbox), 2)

    def test_its_code_works_on_any_device(self):
        self.main.db.get_or_create_user("willow@example.com")
        self.apology.send_due(send=self.send)
        mail = self.outbox[0]
        self.assertIn("Sorry", mail["subject"])
        code = code_in(mail["subject"])
        self.assertIn("Not spam", mail["body"])
        # A brand-new browser, no cookie: email and code are enough.
        r = self.client.post("/login/code", data={"email": "willow@example.com",
                                                  "code": code},
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)

    def test_the_code_and_the_link_are_one_key(self):
        self.main.db.get_or_create_user("willow@example.com")
        self.apology.send_due(send=self.send)
        mail = self.outbox[0]
        token = mail["body"].split("/auth/verify?token=", 1)[1].split()[0]
        self.client.get(f"/auth/verify?token={token}", follow_redirects=False)
        self.client.cookies.clear()
        r = self.client.post("/login/code", data={"email": "willow@example.com",
                                                  "code": code_in(mail["subject"])},
                             follow_redirects=False)
        self.assertNotEqual(r.status_code, 303)

    def test_a_wrong_code_with_an_email_is_refused_and_limited(self):
        self.main.db.get_or_create_user("willow@example.com")
        self.apology.send_due(send=self.send)
        right = code_in(self.outbox[0]["subject"])
        wrong = "000000" if right != "000000" else "111111"
        for _ in range(5):
            r = self.client.post("/login/code", data={"email": "willow@example.com",
                                                      "code": wrong})
            self.assertNotEqual(r.status_code, 303)
        r = self.client.post("/login/code", data={"email": "willow@example.com",
                                                  "code": right},
                             follow_redirects=False)
        self.assertNotEqual(r.status_code, 303, "a sixth guess was allowed")

    def test_it_is_a_job_the_site_will_run(self):
        from app import site_jobs
        self.assertIn("apology", site_jobs.JOBS)


class EverySignUpGetsACode(AppTestCase):
    def test_the_sign_up_email_has_a_code_that_works_anywhere(self):
        sent = []
        self.main.auth.send_confirm_email = (
            lambda address, link, waiting="", code="": sent.append((address, code)))
        self.client.post("/start", data={
            "flow": "steps", "target_roles": "warehouse operative",
            "location": "Leeds", "last_title": "Picker", "last_org": "Tesco",
            "min_pay": "12", "name": "Sam", "phone": "07700 900123",
            "email": "new.person@example.com"})
        self.assertEqual(len(sent), 1)
        address, code = sent[0]
        self.assertRegex(code, r"^\d{6}$")
        self.client.cookies.clear()
        r = self.client.post("/login/code", data={"email": address, "code": code},
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)

    def test_a_sign_in_code_works_on_another_device(self):
        sent = []
        self.main.auth.send_login_email = (
            lambda a, l, waiting="", code="": sent.append(code))
        self.client.post("/login", data={"email": "back@example.com"})
        self.client.cookies.clear()
        r = self.client.post("/login/code", data={"email": "back@example.com",
                                                  "code": sent[-1]},
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)

    def test_the_sign_in_page_offers_the_code_box(self):
        page = self.client.get("/login").text
        self.assertIn("Already got a code?", page)
        self.assertIn('action="/login/code"', page)

"""A recruitment agency may hear again; an employer may not.

  1. AN EMPLOYER IS WRITTEN TO ONCE, EVER. Unchanged.
  2. AN AGENCY MAY BE WRITTEN TO AGAIN about a DIFFERENT role, two weeks or
     more after the last letter, never with a letter to it already waiting.
  3. A BLOCKED AGENCY IS NEVER WRITTEN TO, whatever else is true.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app.tests.test_app import AppTestCase  # noqa: E402

DAY = 86400


class Case(AppTestCase):
    def setUp(self):
        super().setUp()
        self.db = self.main.db
        self.uid = self.db.get_or_create_user("sam@example.com")["id"]

    def letter(self, company="Pin Point Recruitment", title="Maintenance Engineer",
               to="jobs@pinpoint.example", days_ago=20, status="sent",
               advertiser="agency"):
        at = self.db.now() - days_ago * DAY
        draft_id = self.db.add_draft(
            self.uid, company=company, job_title=title, to_email=to,
            status=status, advertiser=advertiser, subject="s", body="b")
        with self.db.connect() as c:
            c.execute("UPDATE drafts SET created_at = ?, sent_at = ? "
                      "WHERE id = ?", (at, at if status == "sent" else None,
                                       draft_id))
        if status == "sent":
            self.db.record_contacted(self.uid, company)
            self.db.record_mail_contacted(self.uid, to)
        return draft_id

    def may(self, title="Field Service Engineer", company="Pin Point Recruitment",
            to="jobs@pinpoint.example", advertiser="agency", draft_id=None):
        return self.db.may_contact(self.uid, company, to, advertiser=advertiser,
                                   title=title, draft_id=draft_id)


class AnAgency(Case):
    def test_a_different_role_after_two_weeks_is_allowed(self):
        self.letter(days_ago=20)
        self.assertTrue(self.may())

    def test_not_inside_two_weeks(self):
        self.letter(days_ago=5)
        self.assertFalse(self.may())

    def test_not_about_the_same_role_again(self):
        self.letter(days_ago=40, title="Field Service Engineer")
        self.assertFalse(self.may(title="Field  service engineer"))

    def test_not_while_a_letter_to_it_is_waiting(self):
        self.letter(days_ago=40)
        self.letter(days_ago=0, status="draft", title="Test Technician")
        self.assertFalse(self.may())

    def test_the_waiting_letter_itself_may_go(self):
        self.letter(days_ago=40)
        waiting = self.letter(days_ago=0, status="draft",
                              title="Field Service Engineer")
        self.assertTrue(self.may(draft_id=waiting))

    def test_not_when_it_is_blocked(self):
        self.letter(days_ago=40)
        with self.db.connect() as c:
            c.execute("INSERT INTO do_not_contact (user_id, company_key, "
                      "reason, added_at) VALUES (?, ?, '', ?)",
                      (self.uid, self.db.company_key("Pin Point Recruitment"),
                       self.db.now()))
        self.assertFalse(self.may())

    def test_written_to_with_no_letter_to_measure_from_stays_closed(self):
        self.db.record_contacted(self.uid, "Pin Point Recruitment")
        self.assertFalse(self.may())


    def test_history_with_no_letter_opens_again_after_three_months(self):
        """Most of the agencies one account knew came across from an older
        system with no letters attached, and were shut out for good."""
        self.db.record_contacted(self.uid, "Pin Point Recruitment")
        for days, allowed in ((60, False), (100, True)):
            with self.db.connect() as c:
                c.execute("UPDATE contacted SET first_at = ?",
                          (self.db.now() - days * DAY,))
            self.assertEqual(self.may(), allowed)
        self.assertFalse(self.may(advertiser="employer"))


class AnEmployer(Case):
    def test_is_still_written_to_once_ever(self):
        self.letter(company="Envipco", to="hr@envipco.example", days_ago=90,
                    advertiser="employer")
        self.assertFalse(self.may(company="Envipco", to="hr@envipco.example",
                                  advertiser="employer"))
        self.assertFalse(self.may(company="Envipco", to="hr@envipco.example",
                                  advertiser=""))

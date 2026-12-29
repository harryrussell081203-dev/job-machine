"""One full run, end to end, with no network.

This is the test that proves the four stages are actually joined up — the
thing that was missing when the drafts screen stayed empty.
"""

import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app.tests.test_app import build_app  # noqa: E402

PROFILE = {
    "name": "Sam Doherty", "location": "Sheffield", "phone": "07700 900123",
    "situation": "employed", "current_salary": 32000,
    "min_salary_annual": 38000, "min_rate_hourly": 20,
    "priorities": ["money"], "target_roles": ["maintenance technician"],
    "locations": ["Sheffield"], "radius_miles": 25,
    "qualifications": ["Level 3 NVQ"],
    "never_claim": ["that they hold a current 17th Edition certificate"],
    "history": [{"title": "Maintenance Technician", "org": "Brightwater",
                 "detail": "planned and reactive maintenance on packaging lines"}],
}

GOOD_BODY = (
    "Saw your maintenance technician role covering the packaging lines at "
    "Rotherham. That is the work I do now.\n\n"
    "1. Four years of planned and reactive maintenance on high-speed packaging "
    "lines, fault finding on PLC-controlled conveyors and fillers there.\n"
    "2. Cut unplanned downtime on our primary line by about a third across two "
    "years of shift work on that same site.\n\n"
    "Would it help if I sent over my availability for a call this week?")


def adzuna_payload(**over):
    job = {"id": "1", "title": "Maintenance Technician",
           "company": {"display_name": "Pennine Foods"},
           "location": {"display_name": "Rotherham"},
           "redirect_url": "https://example.com/1",
           "description": "Packaging lines. Send your CV to claire@pennine.co.uk",
           "salary_min": 40000, "salary_max": 44000}
    job.update(over)
    return {"results": [job]}


class Resp:
    def __init__(self, payload=None, text="", status=200):
        self._payload, self.text, self.status_code = payload, text, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class Session:
    """Adzuna returns one job; everything else is empty."""

    def __init__(self, adzuna=None):
        self.adzuna = adzuna if adzuna is not None else adzuna_payload()
        self.urls = []
        self.asked = []

    def get(self, url, **kw):
        self.urls.append(url)
        self.asked.append((url, kw.get("params") or {}))
        if "adzuna" in url:
            return Resp(payload=self.adzuna)
        if "reed" in url:
            return Resp(payload={"results": []})
        if "clearbit" in url:
            return Resp(payload=[])
        return Resp(text="", status=404)


def scripted_ai(score=88, subject="Maintenance technician, packaging lines",
                body=GOOD_BODY):
    """Answers scoring calls with a score and composing calls with a letter."""
    def ai(prompt):
        if "SCORE GUIDE" in prompt:
            return json.dumps([{"listing": 0, "score": score, "reason": "strong"}])
        return json.dumps({"subject": subject, "body": body})
    return ai


class RunnerTestCase(unittest.TestCase):
    def setUp(self):
        self.main, self.db_path = build_app(DEV_MODE="1", BILLING_ENABLED="0",
                                            ADZUNA_APP_ID="a", ADZUNA_APP_KEY="b")
        self.addCleanup(lambda: os.path.exists(self.db_path)
                        and os.unlink(self.db_path))
        import importlib
        self.runner = importlib.reload(importlib.import_module("app.runner"))
        self.db = self.main.db
        self.db.init()
        self.user = self.db.get_or_create_user("sam@example.com")
        self.db.save_profile(self.user["id"], PROFILE)

    def run_once(self, **kw):
        kw.setdefault("session", Session())
        kw.setdefault("ai", scripted_ai())
        kw.setdefault("delay", 0)
        return self.runner.run_for_user(self.user["id"], **kw)


class TestAFullRun(RunnerTestCase):
    def test_a_listing_becomes_a_draft_on_the_screen(self):
        report = self.run_once()
        self.assertEqual(report.drafted, 1, report.errors)

        drafts = self.db.list_drafts(self.user["id"])
        self.assertEqual(len(drafts), 1)
        d = drafts[0]
        self.assertEqual(d["company"], "Pennine Foods")
        self.assertEqual(d["to_email"], "claire@pennine.co.uk")
        self.assertEqual(d["to_name"], "Claire")
        self.assertEqual(d["contact_tier"], 3)
        self.assertEqual(d["score"], 88)
        self.assertTrue(d["body"].startswith("Hi Claire,"))
        self.assertIn("07700 900123", d["body"])
        self.assertEqual(d["salary_text"], "£44,000")

    def test_pay_written_in_the_advert_reaches_the_card(self):
        self.run_once(session=Session(adzuna=adzuna_payload(
            salary_min=None, salary_max=None,
            description="Packaging lines, £19.50 per hour. Send your CV to "
                        "claire@pennine.co.uk")))
        d = self.db.list_drafts(self.user["id"])[0]
        self.assertEqual(d["salary_text"], "£19.50 an hour")

    def test_an_adzuna_estimate_is_salary_not_listed(self):
        self.run_once(session=Session(adzuna=adzuna_payload(
            salary_min=41000, salary_max=41000, salary_is_predicted="1")))
        d = self.db.list_drafts(self.user["id"])[0]
        self.assertEqual(d["salary_text"], "")

    def test_a_second_run_does_not_redo_the_same_listing(self):
        self.run_once()
        again = self.run_once()
        self.assertEqual(again.drafted, 0)
        self.assertEqual(again.already_seen + again.harvested, 0,
                         "the listing should not even be harvested again")
        self.assertEqual(len(self.db.list_drafts(self.user["id"])), 1)


class TestItProtectsThePersonReceiving(RunnerTestCase):
    def test_an_employer_already_written_to_is_skipped_before_any_ai_call(self):
        self.db.record_contacted(self.user["id"], "Pennine Foods")
        calls = []
        report = self.run_once(ai=lambda p: (calls.append(p), "[]")[1])
        self.assertEqual(report.already_contacted, 1)
        self.assertEqual(report.drafted, 0)
        # Working out what to search for is about the person, once per
        # profile, not about this listing.
        from jobseeker.roles import is_planning
        about_listings = [c for c in calls if not is_planning(c)]
        self.assertEqual(about_listings, [],
                         "an AI call was spent on an unsendable listing")

    def test_a_blocked_employer_is_never_drafted(self):
        self.db.block_company(self.user["id"], "Pennine Foods", reason="asked")
        report = self.run_once()
        self.assertEqual(report.blocked, 1)
        self.assertEqual(report.drafted, 0)

    def test_the_same_employer_under_a_different_name_is_still_skipped(self):
        self.db.record_contacted(self.user["id"], "Pennine Foods Group Ltd")
        report = self.run_once()
        self.assertEqual(report.already_contacted, 1)

    def test_hundreds_of_adverts_do_not_mean_hundreds_of_database_trips(self):
        """Each check on each advert opened its own connection, and a month
        of adverts took 47 minutes to get past."""
        uid, firms = self.user["id"], [f"Kestrel Works {n}" for n in range(250)]
        for firm in firms[:240]:
            self.db.record_contacted(uid, firm)
        for firm in firms[240:]:
            self.db.block_company(uid, firm)
        session = Session(adzuna={"results": [
            dict(adzuna_payload()["results"][0], id=str(n),
                 company={"display_name": firm})
            for n, firm in enumerate(firms)]})
        trips, connect = [], self.db.connect
        with patch.object(self.db, "connect",
                          lambda: trips.append(1) or connect()):
            report = self.run_once(session=session)
        self.assertEqual((report.already_contacted, report.blocked), (240, 10))
        self.assertLess(len(trips), 40)
        self.assertEqual(len(self.db.seen_ids(uid)), 250)

    def test_no_address_means_no_draft_and_nothing_guessed(self):
        s = Session(adzuna_payload(description="No contact details in this advert."))
        report = self.run_once(session=s)
        self.assertEqual(report.no_address, 1)
        self.assertEqual(report.drafted, 0)
        self.assertEqual(self.db.list_drafts(self.user["id"]), [])


class TestItExplainsItself(RunnerTestCase):
    def test_every_rejection_is_recorded_with_a_reason(self):
        # "Nothing today" needs a reason or the user stops trusting it.
        s = Session(adzuna_payload(description="No contact details."))
        self.run_once(session=s)
        outcomes = self.db.recent_outcomes(self.user["id"])
        self.assertEqual(len(outcomes), 1)
        self.assertIn("no real email address", outcomes[0]["outcome"])

    def test_a_low_score_is_recorded_with_the_models_reason(self):
        self.run_once(ai=scripted_ai(score=20))
        outcomes = self.db.recent_outcomes(self.user["id"])
        self.assertTrue(any("scored 20" in o["outcome"] for o in outcomes))

    def test_the_report_reads_as_a_sentence(self):
        self.assertIn("drafted from", self.run_once().summary())


class TestItSurvivesFailure(RunnerTestCase):
    def test_a_composing_failure_falls_back_rather_than_sending_nothing(self):
        def scoring_ok_composing_broken(prompt):
            if "SCORE GUIDE" in prompt:
                return json.dumps([{"listing": 0, "score": 88, "reason": "ok"}])
            raise RuntimeError("daily quota exhausted")

        report = self.run_once(ai=scoring_ok_composing_broken)
        self.assertEqual(report.fallback_used, 1)
        self.assertEqual(report.drafted, 1)
        body = self.db.list_drafts(self.user["id"])[0]["body"]
        self.assertIn("Brightwater", body, "the fallback uses their own history")

    def test_a_missing_profile_is_reported_not_crashed(self):
        other = self.db.get_or_create_user("nobody@example.com")
        report = self.runner.run_for_user(other["id"], ai=scripted_ai(),
                                          session=Session(), delay=0)
        self.assertEqual(report.drafted, 0)
        self.assertIn("no profile", report.errors[0])

    def test_the_draft_cap_is_honoured(self):
        # Names without digits: a digit in the local part fails the
        # is-this-a-person check, which is the original's deliberate caution.
        names = ["jane", "robert", "carol", "priya", "stephen", "amelia"]
        many = {"results": [
            {"id": str(i), "title": "Maintenance Technician",
             "company": {"display_name": f"Kestrel {n.title()} Works"},
             "location": {"display_name": "Rotherham"},
             "redirect_url": "", "salary_min": 40000, "salary_max": 44000,
             "description": f"Send your CV to {n}@kestrel{n}.co.uk"}
            for i, n in enumerate(names)]}

        def ai_scoring_all(prompt):
            if "SCORE GUIDE" in prompt:
                return json.dumps([{"listing": i, "score": 90, "reason": "ok"}
                                   for i in range(6)])
            return json.dumps({"subject": "Maintenance technician, packaging lines",
                               "body": GOOD_BODY})

        report = self.run_once(session=Session(many), ai=ai_scoring_all, cap=3)
        self.assertEqual(report.drafted, 3, report.errors)
        self.assertEqual(len(self.db.list_drafts(self.user["id"])), 3)

    def test_a_digit_in_the_address_makes_it_unusable(self):
        # Faithful to the original: parts must be alphabetic to count as a
        # person. It costs some real addresses and never invents one.
        from jobseeker.pipeline import contacts
        self.assertEqual(contacts.classify("jane0@acme.com")[0], 0)
        self.assertEqual(contacts.classify("jane@acme.com")[0], 3)


if __name__ == "__main__":
    unittest.main()


class TestWhoItWritesTo(RunnerTestCase):
    AGENCY_AD = dict(company={"display_name": "Apex Recruitment"},
                     description="Our client needs a fitter. Send your CV to "
                                 "claire@pennine.co.uk")

    def test_by_default_an_agency_advert_is_written_to_and_labelled(self):
        prompts = []
        ai = scripted_ai()

        def watching(prompt):
            prompts.append(prompt)
            return ai(prompt)
        report = self.run_once(session=Session(
            adzuna=adzuna_payload(**self.AGENCY_AD)), ai=watching)
        self.assertEqual(report.drafted, 1, report.errors)
        d = self.db.list_drafts(self.user["id"])[0]
        self.assertEqual(d["advertiser"], "agency")
        self.assertTrue(any("RECRUITMENT AGENCY" in p for p in prompts))

    def test_an_employer_letter_has_no_agency_note(self):
        prompts = []
        ai = scripted_ai()
        self.run_once(ai=lambda p: prompts.append(p) or ai(p))
        self.assertFalse(any("RECRUITMENT AGENCY" in p for p in prompts))
        self.assertEqual(self.db.list_drafts(self.user["id"])[0]["advertiser"],
                         "employer")

    def test_employers_only_skips_the_agency_and_can_change_its_mind(self):
        self.db.save_send_settings(self.user["id"], audience="employers")
        session = Session(adzuna=adzuna_payload(**self.AGENCY_AD))
        report = self.run_once(session=session)
        self.assertEqual((report.drafted, report.other_kind), (0, 1))
        # Not marked seen, so switching back picks it up.
        self.db.save_send_settings(self.user["id"], audience="both")
        self.assertEqual(self.run_once(session=session).drafted, 1)

    def test_recruiters_only_skips_the_employer(self):
        self.db.save_send_settings(self.user["id"], audience="recruiters")
        report = self.run_once()
        self.assertEqual((report.drafted, report.other_kind), (0, 1))

    def test_terms_filter_keeps_adverts_that_do_not_say(self):
        self.db.save_send_settings(self.user["id"], work_types="permanent")
        self.assertEqual(self.run_once().drafted, 1)

    def test_terms_filter_drops_the_wrong_terms(self):
        self.db.save_send_settings(self.user["id"], work_types="permanent")
        report = self.run_once(session=Session(adzuna=adzuna_payload(
            title="Maintenance Technician - 6 month contract")))
        self.assertEqual((report.drafted, report.other_kind), (0, 1))


class TestItWorksOutWhatToSearchFor(RunnerTestCase):
    """The first ChatGPT sign-up typed "shop keeper restraunt waiter" and had
    been a landscaper; their runs found herd keepers and welders."""

    PLAN = {"asked": ["Retail Assistant", "Waiter"],
            "from_history": ["Landscape Gardener"]}

    def planning_ai(self, answer=None):
        self.asked = 0
        letters = scripted_ai()

        def ai(prompt):
            if "You choose the job titles" in prompt:
                self.asked += 1
                if isinstance(answer, Exception):
                    raise answer
                return json.dumps(answer or self.PLAN)
            return letters(prompt)
        return ai

    def searched(self, session):
        return [p.get("title_only") for u, p in session.asked if "adzuna" in u]

    def test_the_person_is_read_once_and_their_titles_searched(self):
        ai = self.planning_ai()
        first = Session()
        self.run_once(ai=ai, session=first)
        self.run_once(ai=ai, session=Session())
        self.assertEqual(self.asked, 1, "asked again with nothing changed")
        self.assertEqual(self.searched(first),
                         ["retail assistant", "waiter", "landscape gardener"])

    def test_a_changed_profile_is_read_again(self):
        ai = self.planning_ai()
        self.run_once(ai=ai)
        self.db.save_profile(self.user["id"], dict(PROFILE,
                                                   target_roles=["electrician"]))
        self.run_once(ai=ai)
        self.assertEqual(self.asked, 2)

    def test_a_busy_model_falls_back_to_the_rules_and_is_asked_next_time(self):
        ai = self.planning_ai(RuntimeError("HTTP 503"))
        session = Session()
        self.run_once(ai=ai, session=session)
        self.run_once(ai=ai, session=Session())
        self.assertEqual(self.asked, 2)
        self.assertEqual(self.searched(session), ["maintenance technician"])


class TestItLooksFurtherBackWhenThereIsNothingNew(RunnerTestCase):
    """Two days held nothing new for the first ChatGPT sign-up, run after
    run. After three empty runs the search looks back a week."""

    def ages(self, session):
        return [p.get("max_days_old") for u, p in session.asked if "adzuna" in u]

    def empty_run(self, **kw):
        return self.run_once(session=Session(adzuna={"results": []}), **kw)

    def test_three_empty_runs_then_a_week(self):
        for _ in range(3):
            self.assertEqual(self.empty_run().drafted, 0)
        session = Session()
        said = []
        self.run_once(session=session,
                      on_step=lambda text, **c: said.append(text))
        self.assertEqual(self.ages(session), [7])
        self.assertIn("Searching the job boards for the last 7 days (nothing "
                      "new in the last 2)", said)

    def test_a_letter_puts_it_back_to_their_own_choice(self):
        for _ in range(3):
            self.empty_run()
        self.assertEqual(self.run_once().drafted, 1)
        session = Session()
        self.run_once(session=session)
        self.assertEqual(self.ages(session), [2])

    def test_two_empty_runs_are_not_enough(self):
        for _ in range(2):
            self.empty_run()
        session = Session()
        self.run_once(session=session)
        self.assertEqual(self.ages(session), [2])

    def test_a_busy_model_is_not_an_empty_run(self):
        def busy(prompt):
            if "SCORE GUIDE" in prompt:
                raise RuntimeError("HTTP 503")
            return scripted_ai()(prompt)
        for _ in range(3):
            self.run_once(ai=busy, session=Session())
        self.assertEqual(self.runner.quiet_runs(self.user["id"]), 0)

    def test_a_longer_choice_of_their_own_is_kept(self):
        self.db.save_send_settings(self.user["id"], search_days=14)
        for _ in range(3):
            self.empty_run()
        session = Session()
        self.run_once(session=session)
        self.assertEqual(self.ages(session), [14])


class TestTheSettings(RunnerTestCase):
    def test_defaults_and_cleaning(self):
        s = self.db.get_send_settings(self.user["id"])
        self.assertEqual((s["audience"], s["work_types"]), ("both", ""))
        self.db.save_send_settings(self.user["id"], audience="nonsense",
                                   work_types="temp,permanent,junk")
        s = self.db.get_send_settings(self.user["id"])
        self.assertEqual((s["audience"], s["work_types"]),
                         ("both", "permanent,temp"))
        self.db.save_send_settings(self.user["id"],
                                   work_types="permanent,contract,temp")
        self.assertEqual(self.db.get_send_settings(self.user["id"])
                         ["work_types"], "")


class TestTheRestOfAReedAdvert(RunnerTestCase):
    """Reed's search stops at about 450 characters. The licence line and the
    recruiter's own address are usually below that."""

    def run_reed(self, below_the_cut, **profile):
        self.db.save_profile(self.user["id"], dict(PROFILE, **profile))
        start = "Packaging lines on days in Rotherham. " * 12
        session = Session(adzuna={"results": []})
        boards = session.get

        def get(url, **kw):
            if url.endswith("/jobs/77"):
                return Resp(payload={"jobDescription": start + below_the_cut})
            if "reed" in url:
                return Resp(payload={"results": [{
                    "jobId": 77, "jobTitle": "Maintenance Technician",
                    "employerName": "Pennine Foods",
                    "locationName": "Rotherham", "jobDescription": start,
                    "minimumSalary": 40000, "maximumSalary": 44000}]})
            return boards(url, **kw)

        session.get = get
        with patch.object(self.runner.config, "REED_API_KEY", "k"):
            return self.run_once(session=session)

    def test_an_address_further_down_is_the_one_written_to(self):
        report = self.run_reed("Send your CV to claire@pennine.co.uk")
        self.assertEqual(report.drafted, 1, report.errors)
        self.assertEqual(self.db.list_drafts(self.user["id"])[0]["to_email"],
                         "claire@pennine.co.uk")

    def test_a_licence_further_down_stops_the_letter(self):
        report = self.run_reed(
            "Full UK driving licence essential. CV to claire@pennine.co.uk",
            exclude_titles=["driving licence"])
        self.assertEqual((report.drafted, report.prefiltered), (0, 1))
        self.assertIn("driving licence",
                      self.db.recent_outcomes(self.user["id"])[0]["outcome"])

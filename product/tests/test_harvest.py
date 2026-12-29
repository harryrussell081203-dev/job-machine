"""Harvest: what reaches the queue, and what is binned before it costs anything.

No network. A fake session returns canned board responses, so these run
offline and assert on behaviour rather than on whether Adzuna is up.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.pipeline import harvest as h  # noqa: E402
from jobseeker.profile import Profile, Role  # noqa: E402

# Deliberately the real clock, not a fixed date.
#
# This was datetime(2026, 8, 30, 12, 0) and the suite went red a week later
# without a line of code changing. adzuna_job() builds a listing three hours
# before NOW and the harvester drops anything past the search window, so once
# the wall clock moved on the fixture aged out and three tests failed.
#
# A test that rots on a calendar is worse than no test: it fails when nothing
# is wrong, and everybody learns to ignore it. Freshness here is relative -
# "three hours ago" - so relative is what the fixture should say. The tests
# that genuinely need a fixed instant pass NOW explicitly as `now=`.
NOW = datetime.now(timezone.utc)


def profile(**over):
    base = dict(
        name="Sam Doherty", location="Sheffield", phone="07700 900123",
        situation="unemployed", min_salary_annual=30000,
        priorities=["money"], target_roles=["maintenance technician"],
        locations=["Sheffield"], radius_miles=25,
        history=[Role(title="Tech", org="Acme", detail="fixed things")],
    )
    base.update(over)
    return Profile(**base)


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeSession:
    """Returns queued payloads in order; records every call."""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def get(self, url, **kw):
        self.calls.append({"url": url, **kw})
        if not self.payloads:
            return FakeResponse({"results": []})
        nxt = self.payloads.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return FakeResponse(nxt)


def adzuna_job(**over):
    job = {"id": "1", "title": "Maintenance Technician",
           "company": {"display_name": "Pennine Foods"},
           "location": {"display_name": "Rotherham"},
           "redirect_url": "https://example.com/1",
           "description": "<p>Maintain the <b>packaging</b> lines.</p>",
           "salary_min": 38000, "salary_max": 42000,
           "created": (NOW - timedelta(hours=3)).isoformat()}
    job.update(over)
    return job


CREDS = h.Credentials(adzuna_app_id="a", adzuna_app_key="b", reed_api_key="c")


class TestFreshness(unittest.TestCase):
    def test_a_recent_listing_is_fresh(self):
        self.assertTrue(h.fresh_enough(NOW - timedelta(hours=5), "hours", now=NOW))

    def test_an_old_listing_is_not(self):
        self.assertFalse(h.fresh_enough(NOW - timedelta(hours=80), "hours", now=NOW))

    def test_no_date_is_allowed_through_for_the_scorer_to_judge(self):
        self.assertTrue(h.fresh_enough(None, "hours", now=NOW))

    def test_date_only_sources_need_the_whole_day_inside_the_window(self):
        # Reed gives a day, not a time. A job dated D could have gone up at
        # 00:00, so D only counts if the entire day is within the window.
        two_days = NOW - timedelta(days=2)
        self.assertFalse(h.fresh_enough(two_days, "date", now=NOW))
        self.assertTrue(h.fresh_enough(NOW - timedelta(days=1), "date", now=NOW))


class TestSearches(unittest.TestCase):
    def test_every_role_is_searched_in_every_location(self):
        p = profile(locations=["Sheffield", "Leeds"],
                    target_roles=["fitter", "welder"])
        got = list(h.searches(p))
        self.assertEqual(len(got), 4)
        self.assertIn(("Sheffield", 25, "fitter"), got)
        self.assertIn(("Leeds", 25, "welder"), got)

    def test_wanting_travel_adds_a_national_sweep(self):
        # Field service work is advertised against a site, not a town, so a
        # radius search around one city never sees it.
        p = profile(wants_travel=True, priorities=["money", "travel"])
        national = [s for s in h.searches(p) if s[0] == "UK"]
        self.assertTrue(national)
        self.assertTrue(any("commissioning" in s[2] for s in national))

    def test_the_national_sweep_uses_the_persons_own_titles(self):
        """"field service field service engineer" is a title nobody uses."""
        p = profile(wants_travel=True, target_roles=["field service engineer"])
        national = [s[2] for s in h.searches(p) if s[0] == "UK"]
        self.assertEqual(sorted(national), [
            "commissioning engineer", "field service engineer",
            "installation engineer"])

    def test_a_days_sweeps_get_round_every_title(self):
        roles = [f"trade{i} engineer" for i in range(17)]
        p = profile(wants_travel=True, target_roles=roles)
        p.search_titles = roles
        seen = set()
        for turn in (7, 8, 9):
            run = h.national_titles(p, turn)
            self.assertEqual(len(run), h.NATIONAL_PER_RUN)
            self.assertEqual(len(set(run)), len(run))
            seen |= set(run)
        self.assertTrue(set(roles) <= seen)

    def test_reed_is_asked_about_the_whole_country_too(self):
        s = FakeSession([])
        h.reed(profile(wants_travel=True), CREDS, session=s)
        national = [c["params"] for c in s.calls
                    if "locationName" not in c["params"]]
        self.assertIn("commissioning engineer",
                      [p["keywords"] for p in national])
        self.assertTrue(all("distanceFromLocation" not in p for p in national))

    def test_no_national_sweep_when_neither_is_wanted(self):
        self.assertFalse([s for s in h.searches(profile()) if s[0] == "UK"])


class TestWhatTheJobIsAdvertisedAs(unittest.TestCase):
    """The first sign-up from ChatGPT asked for "shop keeper" and was shown
    a herd manager and a welding supervisor (22 October)."""

    def test_an_everyday_title_also_searches_the_advertised_ones(self):
        got = [kw for _, _, kw in h.searches(profile(target_roles=["shop keeper"]))]
        self.assertEqual(got, ["shop keeper", "retail assistant", "sales assistant"])

    def test_each_title_is_searched_once(self):
        got = [kw for _, _, kw in h.searches(
            profile(target_roles=["Shop Keeper", "retail assistant"]))]
        self.assertEqual(got, ["shop keeper", "retail assistant", "sales assistant"])

    def test_jobs_run_together_and_misspelt_are_split_and_corrected(self):
        """What the first ChatGPT sign-up actually typed. As any-word it
        found herd keepers; as all-words it would find nothing."""
        got = [kw for _, _, kw in h.searches(
            profile(target_roles=["shop keeper restraunt waiter"]))]
        self.assertEqual(got, ["shop keeper", "retail assistant", "sales assistant",
                               "waiter", "waiting staff", "front of house"])

    def test_the_titles_worked_out_for_the_person_are_what_is_searched(self):
        p = profile(target_roles=["shop keeper restraunt waiter"])
        p.search_titles = ["retail assistant", "waiter"]
        p.experience_titles = ["landscape gardener", "waiter"]
        self.assertEqual([kw for _, _, kw in h.searches(p)],
                         ["retail assistant", "waiter", "landscape gardener"])

    def test_a_title_with_no_everyday_twin_is_searched_alone(self):
        got = [kw for _, _, kw in h.searches(profile())]
        self.assertEqual(got, ["maintenance technician"])

    def test_adzuna_wants_every_word_and_in_the_title(self):
        """As any word, "shop keeper" matched workshops and herd keepers; as
        words anywhere in the advert, "retail assistant" matched SAP
        architects for retail clients."""
        s = FakeSession([])
        h.adzuna(profile(target_roles=["shop keeper"]), CREDS, session=s)
        params = [c["params"] for c in s.calls]
        self.assertTrue(params)
        self.assertTrue(all("what_or" not in p and "what" not in p
                            for p in params))
        self.assertEqual([p["title_only"] for p in params],
                         ["shop keeper", "retail assistant", "sales assistant"])

    def test_reed_searches_the_advertised_titles_too(self):
        s = FakeSession([])
        h.reed(profile(target_roles=["carer"]), CREDS, session=s)
        self.assertEqual([c["params"]["keywords"] for c in s.calls],
                         ["carer", "care assistant", "support worker"])

    def test_the_scorer_is_told_they_are_the_same_job(self):
        text = " ".join(profile(target_roles=["shop keeper"]).prompt_block().split())
        self.assertIn("TARGET ROLES: shop keeper. These are the same jobs as "
                      "advertised, and count as what they asked for: retail "
                      "assistant, sales assistant", text)

    def test_the_scorer_is_told_the_second_choice_is_a_second_choice(self):
        p = profile(target_roles=["shop keeper restraunt waiter"])
        p.search_titles = ["retail assistant", "waiter"]
        p.experience_titles = ["landscape gardener"]
        text = " ".join(p.prompt_block().split())
        self.assertIn("count as what they asked for: retail assistant, waiter",
                      text)
        self.assertIn("from work they have done (a second choice): landscape "
                      "gardener", text)


class TestExclusions(unittest.TestCase):
    def test_course_adverts_are_binned_for_everyone(self):
        listing = h.Listing(
            external_id="x", source="adzuna", title="Trainee Engineer",
            company="Skills Co", location="Leeds", url="",
            description="Job guarantee on completion. Course fee applies.")
        self.assertIn("training course", h.not_worth_applying(listing))

    def test_the_users_own_exclusions_are_applied(self):
        listing = h.Listing(external_id="x", source="adzuna",
                            title="Sales Executive", company="Acme",
                            location="Leeds", url="", description="")
        self.assertIsNone(h.not_worth_applying(listing))
        self.assertIn("sales executive",
                      h.not_worth_applying(listing, ["sales executive"]))

    def test_a_licence_is_only_ruled_out_when_asked_for(self):
        def why(text, exclusions=("driving licence",)):
            return h.not_worth_applying(h.Listing(
                external_id="x", source="reed", title="Service Engineer",
                company="Acme", location="Leeds", url="",
                description=text), exclusions)
        for text in ("A full UK driving licence is essential.",
                     "Must hold a valid driver's licence",
                     "Clean Driving License required",
                     "Ideally local. A full driving licence is essential."):
            self.assertIn("driving licence", why(text))
            self.assertIsNone(why(text, ()))
        for text in ("A driving licence is desirable.",
                     "Ideally you will have a full UK driving licence",
                     "Desirable: full UK driving licence",
                     "Driving licence not required",
                     "Counterbalance forklift licence needed"):
            self.assertIsNone(why(text))

    def test_nothing_trade_specific_is_excluded_by_default(self):
        # The original binned "sales executive" and "care assistant". That is
        # right for one man and wrong for anyone who does either for a living.
        for title in ("Sales Executive", "Care Assistant", "HGV Driver",
                      "Chef de Partie", "Head of Engineering"):
            listing = h.Listing(external_id="x", source="adzuna", title=title,
                                company="Acme", location="Leeds", url="",
                                description="")
            self.assertIsNone(h.not_worth_applying(listing), title)

    def test_a_listing_with_no_employer_is_useless(self):
        listing = h.Listing(external_id="x", source="adzuna", title="Fitter",
                            company="  ", location="Leeds", url="",
                            description="")
        self.assertIn("no employer", h.not_worth_applying(listing))


class TestAdzuna(unittest.TestCase):
    def test_a_listing_is_mapped_and_its_html_stripped(self):
        s = FakeSession([{"results": [adzuna_job()]}])
        got = h.adzuna(profile(), CREDS, session=s)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].company, "Pennine Foods")
        self.assertEqual(got[0].description, "Maintain the packaging lines.")
        self.assertEqual(got[0].external_id, "adzuna_1")

    def test_stale_listings_are_dropped_at_the_source(self):
        old = adzuna_job(created=(datetime.now(timezone.utc)
                                  - timedelta(days=9)).isoformat())
        s = FakeSession([{"results": [old]}])
        self.assertEqual(h.adzuna(profile(), CREDS, session=s), [])

    def test_no_credentials_means_no_calls_rather_than_a_crash(self):
        s = FakeSession([{"results": [adzuna_job()]}])
        self.assertEqual(h.adzuna(profile(), h.Credentials(), session=s), [])
        self.assertEqual(s.calls, [])

    def test_one_failed_sweep_does_not_lose_the_others(self):
        p = profile(locations=["Sheffield", "Leeds"])
        s = FakeSession([RuntimeError("boom"), {"results": [adzuna_job(id="2")]}])
        got = h.adzuna(p, CREDS, session=s)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].external_id, "adzuna_2")


class TestReed(unittest.TestCase):
    def test_a_reed_listing_is_mapped(self):
        payload = {"results": [{
            "jobId": 77, "jobTitle": "Shift Engineer",
            "employerName": "Aldwarke Steel", "locationName": "Rotherham",
            "jobUrl": "https://example.com/77",
            "jobDescription": "<p>Nights.</p>",
            "minimumSalary": 39500, "maximumSalary": 41000,
            "date": datetime.now(timezone.utc).strftime("%d/%m/%Y")}]}
        got = h.reed(profile(), CREDS, session=FakeSession([payload]))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].external_id, "reed_77")
        self.assertEqual(got[0].description, "Nights.")

    def test_reed_dates_parse_in_uk_order(self):
        self.assertEqual(h.reed_date("05/03/2026").month, 3)


class TestHarvestRun(unittest.TestCase):
    def test_the_same_job_on_both_boards_is_collapsed(self):
        a = {"results": [adzuna_job()]}
        r = {"results": [{"jobId": 9, "jobTitle": "Maintenance Technician",
                          "employerName": "Pennine Foods Ltd",
                          "locationName": "Rotherham", "jobUrl": "",
                          "jobDescription": "same job",
                          "date": datetime.now(timezone.utc).strftime("%d/%m/%Y")}]}
        out = h.harvest(profile(), CREDS, session=FakeSession([a, r]))
        self.assertEqual(len(out["keep"]), 1)

    def test_already_known_listings_are_skipped(self):
        s = FakeSession([{"results": [adzuna_job()]}])
        out = h.harvest(profile(), CREDS, session=s, known_ids=["adzuna_1"])
        self.assertEqual(out["keep"], [])

    def test_dropped_listings_are_returned_with_a_reason(self):
        # Silence is the worst answer to "why did nothing come through?".
        job = adzuna_job(title="Trainee Fitter",
                         description="Course fee applies, job guarantee.")
        out = h.harvest(profile(), CREDS, session=FakeSession([{"results": [job]}]))
        self.assertEqual(out["keep"], [])
        self.assertEqual(len(out["dropped"]), 1)
        self.assertIn("training course", out["dropped"][0].skipped)

    def test_freshest_first(self):
        old = adzuna_job(id="old", title="Older Role",
                         created=(datetime.now(timezone.utc)
                                  - timedelta(hours=30)).isoformat())
        new = adzuna_job(id="new", title="Newer Role",
                         created=(datetime.now(timezone.utc)
                                  - timedelta(hours=1)).isoformat())
        out = h.harvest(profile(), CREDS,
                        session=FakeSession([{"results": [old, new]}]))
        self.assertEqual([l.title for l in out["keep"]],
                         ["Newer Role", "Older Role"])

    def test_no_credentials_at_all_is_an_empty_run_not_an_error(self):
        out = h.harvest(profile(), h.Credentials(), session=FakeSession([]))
        self.assertEqual(out, {"keep": [], "dropped": [], "failed": 0})

    def test_searches_a_board_did_not_answer_are_counted(self):
        """An outage used to look the same as a day with nothing new."""
        out = h.harvest(profile(), CREDS, session=FakeSession(
            [RuntimeError("down"), RuntimeError("down")]))
        self.assertEqual(out["failed"], 2)
        out = h.harvest(profile(), CREDS, session=FakeSession(
            [{"results": [adzuna_job()]}]))
        self.assertEqual(out["failed"], 0)


class TestTheWholeAdvert(unittest.TestCase):
    """The boards cut an advert off after 450 to 500 characters. The licence,
    the digs and the recruiter's address are all further down."""

    NO_LICENCE = ["driving licence"]

    def listing(self, **over):
        base = dict(external_id="reed_77", source="reed",
                    title="Service Engineer", company="Aldwarke Steel",
                    location="Rotherham", url="", description="Nights. Fault")
        base.update(over)
        return h.Listing(**base)

    def read(self, text, exclusions=(), **over):
        listing = self.listing(**over)
        session = FakeSession([text if isinstance(text, Exception)
                               else {"jobDescription": text}])
        why = h.reader(CREDS, exclusions, session=session)(listing)
        return why, listing, session

    def test_a_reed_advert_is_read_in_full(self):
        why, listing, session = self.read(
            "<p>Nights. Fault finding.</p><p>Digs paid. CV to jo@acme.co.uk</p>")
        self.assertIsNone(why)
        self.assertEqual(listing.description,
                         "Nights. Fault finding. Digs paid. CV to jo@acme.co.uk")
        self.assertTrue(session.calls[0]["url"].endswith("/jobs/77"))

    def test_a_licence_below_the_cut_rules_the_job_out(self):
        text = "Nights. Fault finding. " * 40 + "Full UK driving licence essential."
        self.assertIn("driving licence", self.read(text, self.NO_LICENCE)[0])
        self.assertIsNone(self.read(text)[0])

    def test_adzuna_is_not_asked(self):
        _, listing, session = self.read("x" * 900, source="adzuna",
                                        external_id="adzuna_1")
        self.assertEqual(session.calls, [])
        self.assertEqual(listing.description, "Nights. Fault")

    def test_no_answer_keeps_what_there_was_and_the_board_is_left_alone(self):
        why, listing, _ = self.read(RuntimeError("down"))
        self.assertIsNone(why)
        self.assertEqual(listing.description, "Nights. Fault")
        session = FakeSession([RuntimeError("down")] * 10)
        read = h.reader(CREDS, session=session)
        for _ in range(10):
            read(self.listing())
        self.assertEqual(len(session.calls), h.STOP_AFTER_MISSES)

    def test_only_the_legal_wording_makes_it_an_agency(self):
        agency = self.read("Nights. Fault finding. We are acting as an "
                           "Employment Agency for this vacancy.")[1]
        self.assertEqual(agency.advertiser, "agency")
        employer = self.read("Nights. Fault finding on our client's site.")[1]
        self.assertEqual(employer.advertiser, "")


class TestCompanyKey(unittest.TestCase):
    def test_suffixes_and_punctuation_collapse(self):
        for a, b in (("Kestrel Foods Ltd", "Kestrel Foods"),
                     ("ACME Limited", "acme"),
                     ("Pennine Group", "pennine")):
            self.assertEqual(h.company_key(a), h.company_key(b), f"{a} vs {b}")


if __name__ == "__main__":
    unittest.main()


class TestClearanceInTheAdvertText(unittest.TestCase):
    """Excluding "SC cleared" as a title caught almost nothing: the title
    says "Field Service Engineer" and the requirement is three paragraphs
    down."""

    NO_CLEARANCE = ["sc clearance", "dv cleared", "security clearance"]

    def advert(self, text):
        return h.Listing(external_id="x", source="adzuna",
                         title="Field Service Engineer", company="Acme",
                         location="Aberdeen", url="", description=text)

    def test_an_advert_asking_for_sc_is_skipped(self):
        for text in ("Candidates must be able to obtain SC clearance.",
                     "Active SC required for site access.",
                     "DV cleared engineers only", "NPPV3 vetting applies"):
            self.assertIn("clearance",
                          h.not_worth_applying(self.advert(text),
                                               self.NO_CLEARANCE) or "", text)

    def test_lookalikes_are_not(self):
        for text in ("SCADA and PLC experience", "a DVLA licence",
                     "BPSS checks apply", "PVG membership needed"):
            self.assertIsNone(h.not_worth_applying(self.advert(text),
                                                   self.NO_CLEARANCE), text)

    def test_only_for_people_who_said_no_to_clearance_jobs(self):
        """Somebody who holds SC wants exactly these adverts."""
        self.assertIsNone(h.not_worth_applying(
            self.advert("Active SC required."), ["sales executive"]))


class TestTheRadiusIsInTheBoardsUnits(unittest.TestCase):
    def test_adzuna_is_asked_in_kilometres(self):
        """Adzuna's distance is km: a 50-mile choice was searching 31."""
        s = FakeSession([])
        h.adzuna(profile(target_roles=["electrician"], radius_miles=50,
                         wants_travel=False, wants_contract=False),
                 CREDS, session=s)
        self.assertTrue(s.calls)
        self.assertTrue(all(c["params"]["distance"] == 80 for c in s.calls))

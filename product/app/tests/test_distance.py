"""Distance on the job card, and jobs the boards leaked from too far away.

  1. A DRAFT CARRIES "N miles from you" when both ends can be found.
  2. A LISTING WELL PAST THE RADIUS is set aside before any model call.
  3. UNKNOWN IS SHOWN, NEVER HIDDEN: a job or a search area that cannot be
     found keeps the job.
  4. THE SWITCH turns it all off.
"""

import os
import sys
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from jobseeker import geo  # noqa: E402
from app.tests.test_runner import (RunnerTestCase, Resp, Session,  # noqa: E402
                                   adzuna_payload)

SHEFFIELD = {"latitude": 53.3811, "longitude": -1.4701, "country": "England"}
ROTHERHAM = {"latitude": 53.4326, "longitude": -1.3635, "country": "England"}


class GeoSession(Session):
    """The runner's fake boards, plus postcodes.io."""

    def __init__(self, places, **kw):
        super().__init__(**kw)
        self.places = places

    def get(self, url, **kw):
        if "postcodes.io" in url:
            self.urls.append(url)
            for name, answer in self.places.items():
                if f"q={name}" in url:
                    return Resp(payload={"result": [answer]})
            return Resp(payload={"result": []})
        return super().get(url, **kw)


class DistanceCase(RunnerTestCase):
    def setUp(self):
        super().setUp()
        geo._memory.clear()
        self.addCleanup(geo._memory.clear)
        patcher = patch.dict(os.environ, {"DISTANCE": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_with(self, places, **job):
        return self.run_once(session=GeoSession(
            places, adzuna=adzuna_payload(**job)))


class OnTheCard(DistanceCase):
    def test_the_draft_says_how_far(self):
        report = self.run_with({"Sheffield": SHEFFIELD,
                                "Rotherham": ROTHERHAM})
        self.assertEqual(report.drafted, 1, report.errors)
        d = self.db.list_drafts(self.user["id"])[0]
        self.assertEqual(d["distance_miles"], 6)

    def test_board_coordinates_need_no_lookup_for_the_job(self):
        self.run_with({"Sheffield": SHEFFIELD}, latitude=53.4326,
                      longitude=-1.3635, location={"display_name": "Nowhere"})
        d = self.db.list_drafts(self.user["id"])[0]
        self.assertEqual(d["distance_miles"], 6)


class TooFar(DistanceCase):
    def test_a_job_far_past_the_radius_costs_no_model_call(self):
        prompts = []
        report = self.run_once(
            session=GeoSession({"Sheffield": SHEFFIELD},
                               adzuna=adzuna_payload(latitude=57.15,
                                                     longitude=-2.09)),
            ai=lambda p: (prompts.append(p), "[]")[1])
        self.assertEqual(report.too_far, 1)
        from jobseeker.roles import is_planning
        self.assertEqual([p for p in prompts if not is_planning(p)], [])

    def test_an_unknown_job_location_is_kept(self):
        report = self.run_with({"Sheffield": SHEFFIELD})
        self.assertEqual(report.too_far, 0)
        self.assertEqual(report.drafted, 1, report.errors)
        self.assertIsNone(
            self.db.list_drafts(self.user["id"])[0]["distance_miles"])

    def test_an_area_with_no_centre_filters_nothing(self):
        profile = dict(self.db.load_profile(self.user["id"]))
        profile["locations"] = ["Sheffield", "United Kingdom"]
        self.db.save_profile(self.user["id"], profile)
        report = self.run_once(session=GeoSession(
            {"Sheffield": SHEFFIELD},
            adzuna=adzuna_payload(latitude=57.15, longitude=-2.09)))
        self.assertEqual(report.too_far, 0)

    def works_away(self):
        profile = dict(self.db.load_profile(self.user["id"]))
        profile["wants_travel"] = True
        self.db.save_profile(self.user["id"], profile)

    def far_away(self):
        return GeoSession({"Sheffield": SHEFFIELD},
                          adzuna=adzuna_payload(latitude=57.15,
                                                longitude=-2.09))

    def only_nationally(self):
        """A board that has the job in its countrywide results only."""
        session = self.far_away()
        everything = session.get
        session.get = lambda url, **kw: (
            Resp(payload={"results": []})
            if "adzuna" in url and kw["params"]["where"] != "UK"
            else everything(url, **kw))
        return session

    def test_a_countrywide_result_is_kept_for_somebody_who_works_away(self):
        """519 jobs in December were searched for across the UK and then
        thrown out for being across the UK."""
        self.works_away()
        report = self.run_once(session=self.only_nationally())
        self.assertEqual(report.too_far, 0)
        self.assertEqual(report.drafted, 1, report.errors)

    def test_the_radius_still_holds_for_the_local_search(self):
        self.works_away()
        report = self.run_once(session=self.far_away())
        self.assertEqual(report.too_far, 1)

    def test_what_the_old_rule_binned_is_looked_at_again_once(self):
        uid = self.user["id"]
        self.db.mark_seen(uid, "far", "about 300 miles from where you search, "
                                      "beyond your 25-mile limit")
        self.db.mark_seen(uid, "low", "scored 20: wrong trade")
        profile = self.runner.Profile.from_dict(self.db.load_profile(uid))
        self.assertEqual(self.runner.reopen_wrongly_binned(uid, profile), 0)
        profile.wants_travel = True
        self.assertEqual(self.runner.reopen_wrongly_binned(uid, profile), 1)
        self.assertEqual(self.db.seen_ids(uid), {"low"})
        self.db.mark_seen(uid, "far", "about 300 miles from where you search, "
                                      "beyond your 25-mile limit")
        self.assertEqual(self.runner.reopen_wrongly_binned(uid, profile), 0)

    # -- catching up on a month, then back to each day's -----------------
    def test_catching_up_looks_back_further_and_then_switches_itself_off(self):
        uid = self.user["id"]
        self.db.set_meta(f"catch_up:{uid}", "on")
        pages, days = [], []
        real = self.runner.harvest.harvest

        def watched(*a, **kw):
            pages.append(kw["pages"])
            days.append(kw["max_age_hours"] // 24)
            return real(*a, **kw)

        with patch.object(self.runner.harvest, "harvest", watched):
            for _ in range(self.runner.CATCH_UP_CLEAR):
                self.assertTrue(self.runner.catching_up(uid))
                self.run_once(session=GeoSession({"Sheffield": SHEFFIELD}))
            self.assertFalse(self.runner.catching_up(uid))
            self.run_once(session=GeoSession({"Sheffield": SHEFFIELD}))
        self.assertEqual(set(pages[:-1]), {self.runner.CATCH_UP_PAGES})
        self.assertEqual(set(days[:-1]), {self.runner.CATCH_UP_DAYS})
        self.assertEqual(pages[-1], 1)
        self.assertEqual(self.db.get_send_settings(uid)["search_days"],
                         self.runner.DAILY_DAYS)

    def test_catching_up_reads_more_adverts_in_one_run(self):
        """829 were found on the first morning and the usual 60 read."""
        limits = []
        real = self.runner.scoring.score

        def watched(*a, **kw):
            limits.append(kw["limit"])
            return real(*a, **kw)

        with patch.object(self.runner.scoring, "score", watched):
            self.run_once(session=GeoSession({"Sheffield": SHEFFIELD}))
            self.db.set_meta(f"catch_up:{self.user['id']}", "on")
            self.run_once(session=GeoSession({"Sheffield": SHEFFIELD}))
        self.assertEqual(limits, [None, self.runner.CATCH_UP_SCORED])

    def test_work_left_over_keeps_it_catching_up(self):
        uid = self.user["id"]
        self.db.set_meta(f"catch_up:{uid}", "on:3")
        self.runner.note_catch_up(uid, self.runner.RunReport(), left=5)
        self.assertEqual(self.db.get_meta(f"catch_up:{uid}"), "on:0")

    def test_a_board_that_is_down_does_not_end_the_catching_up(self):
        """Four runs with no answer would have read as four with nothing
        left to find."""
        uid = self.user["id"]
        self.db.set_meta(f"catch_up:{uid}", "on:3")
        profile = dict(self.db.load_profile(uid),
                       target_roles=["fitter", "welder", "electrician"])
        self.db.save_profile(uid, profile)
        session = GeoSession({"Sheffield": SHEFFIELD})
        answer = session.get
        session.get = lambda url, **kw: (Resp(status=503) if "adzuna" in url
                                         else answer(url, **kw))
        report = self.run_once(session=session)
        self.assertGreater(report.failed_searches, 2)
        self.assertIn("did not answer", report.summary())
        self.assertEqual(self.db.get_meta(f"catch_up:{uid}"), "on:3")

    def test_no_more_letters_while_two_days_worth_are_waiting(self):
        uid = self.user["id"]
        self.db.set_meta(f"catch_up:{uid}", "on")
        self.db.save_send_settings(uid, daily_cap=1)
        for n in range(2):
            self.db.add_draft(uid, job_title="Fitter", company=f"Firm {n}",
                              to_email=f"a@firm{n}.co.uk", subject="s",
                              body="b", status="draft")
        self.assertEqual(self.run_once().drafted, 0)
        self.assertEqual(self.db.waiting_drafts(uid), 2)

    def test_switched_off_nothing_is_asked(self):
        session = GeoSession({"Sheffield": SHEFFIELD})
        with patch.dict(os.environ, {"DISTANCE": "0"}):
            self.run_once(session=session)
        self.assertFalse([u for u in session.urls if "postcodes.io" in u])


if __name__ == "__main__":
    unittest.main()

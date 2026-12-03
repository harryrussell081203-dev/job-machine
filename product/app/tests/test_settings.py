"""The settings page: every rule the search runs on, on one page.

The page is only worth having if what it shows is what the machine uses and
what it saves is checked by the same Profile as every other route. So these
post the page's own fields and read back the stored profile and settings.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)

from test_app import AppTestCase  # noqa: E402
from test_sending_rules import PROFILE, VAULT_ENV  # noqa: E402


class SettingsPage(AppTestCase):
    env = dict(VAULT_ENV)

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.user = self.main.db.get_or_create_user("sam@example.com")
        self.main.db.save_profile(self.user["id"], dict(PROFILE))

    FORM = {"target_roles": "technician, maintenance engineer",
            "locations": "Aberdeen, Inverness", "radius_miles": "50",
            "min_salary_annual": "38000", "min_rate_hourly": "0",
            "priorities": ["money", "contract"],
            "min_score": "60", "search_days": "7", "audience": "employers",
            "work_types": ["permanent", "contract"], "daily_cap": "20",
            "hold_step": "1", "digest": "1"}

    def save(self, **change):
        data = dict(self.FORM, **change)
        return self.client.post("/settings", data=data, follow_redirects=False)

    def test_the_page_shows_every_setting(self):
        page = self.client.get("/settings").text
        for name in ("target_roles", "locations", "radius_miles",
                     "min_salary_annual", "min_rate_hourly", "priorities",
                     "min_score", "search_days", "audience", "work_types",
                     "auto_send", "daily_cap", "hold_step", "follow_up",
                     "digest", "pay_rule", "level", "work_style", "look_for",
                     "avoid", "sectors", "exclude_titles"):
            self.assertIn(f'name="{name}"', page, name)
        self.assertGreaterEqual(page.count('type="range"'), 7)

    def test_it_saves_the_search_and_keeps_the_rest_of_the_profile(self):
        self.assertEqual(self.save().status_code, 303)
        p = self.main.db.load_profile(self.user["id"])
        self.assertEqual(p["target_roles"], ["technician", "maintenance engineer"])
        self.assertEqual(p["locations"], ["Aberdeen", "Inverness"])
        self.assertEqual(p["radius_miles"], 50)
        self.assertEqual(p["min_salary_annual"], 38000)
        self.assertTrue(p["wants_contract"])
        self.assertFalse(p["wants_travel"])
        # Not on this page, so untouched.
        self.assertEqual(p["history"], PROFILE["history"])
        self.assertEqual(p["name"], "Sam")

    def test_it_saves_the_sending_rules(self):
        self.save()
        s = self.main.db.get_send_settings(self.user["id"])
        self.assertEqual(s["min_score"], 60)
        self.assertEqual(s["search_days"], 7)
        self.assertEqual(s["audience"], "employers")
        self.assertEqual(s["work_types"], "permanent,contract")
        self.assertEqual(s["daily_cap"], 20)
        self.assertEqual(s["hold_minutes"], 30)

    def test_the_numbers_are_held_to_their_ranges_on_the_server(self):
        self.save(daily_cap="500", radius_miles="9000", hold_step="99",
                  min_score="5")
        s = self.main.db.get_send_settings(self.user["id"])
        self.assertEqual(s["daily_cap"], self.main.config.MAX_DAILY_CAP)
        self.assertEqual(s["hold_minutes"], 1440)
        self.assertEqual(s["min_score"], self.main.config.MIN_MATCH_BAR)
        self.assertEqual(self.main.db.load_profile(self.user["id"])["radius_miles"], 100)

    def test_a_search_that_cannot_run_is_refused_and_nothing_kept(self):
        r = self.save(target_roles="", min_score="80")
        self.assertEqual(r.status_code, 200)
        self.assertIn('class="note bad"', r.text)
        self.assertEqual(self.main.db.load_profile(self.user["id"])["target_roles"],
                         ["technician"])
        self.assertNotEqual(self.main.db.get_send_settings(self.user["id"])["min_score"], 80)

    def test_no_pay_figure_is_fine_as_a_preference(self):
        self.assertEqual(self.save(min_salary_annual="0",
                                   min_rate_hourly="0").status_code, 303)

    def test_no_pay_figure_is_refused_as_a_strict_floor(self):
        r = self.save(min_salary_annual="0", min_rate_hourly="0",
                      pay_rule="strict")
        self.assertEqual(r.status_code, 200)
        self.assertIn('class="note bad"', r.text)

    def test_the_optional_shaping_is_saved(self):
        self.save(level="mid", work_style=["remote", "onsite"],
                  look_for="training, van", avoid="nights",
                  sectors="food", exclude_titles="trainee",
                  pay_rule="strict")
        p = self.main.db.load_profile(self.user["id"])
        self.assertEqual(p["level"], "mid")
        self.assertEqual(p["work_style"], ["remote", "onsite"])
        self.assertEqual(p["look_for"], ["training", "van"])
        self.assertEqual(p["avoid"], ["nights"])
        self.assertEqual(p["sectors"], ["food"])
        self.assertEqual(p["exclude_titles"], ["trainee"])
        self.assertEqual(p["pay_rule"], "strict")

    def test_automatic_sending_needs_a_mailbox(self):
        r = self.save(auto_send="1")
        self.assertIn("/setup/mail", r.headers.get("location", ""))

    def test_signed_out_is_sent_to_sign_in(self):
        self.client.cookies.clear()
        r = self.client.get("/settings", follow_redirects=False)
        self.assertNotEqual(r.status_code, 200)

    def test_it_is_in_the_menu_and_kept_out_of_search_engines(self):
        self.assertIn('href="/settings"', self.client.get("/dashboard").text)
        self.assertIn("Disallow: /settings", self.client.get("/robots.txt").text)

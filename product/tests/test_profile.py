"""The profile is the only thing standing between a stranger and a wrong letter.

These tests are mostly about refusal. A profile that loads but is subtly wrong
does not crash - it sends confident, inaccurate mail to real employers - so the
interesting cases here are all the ones that should fail.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.profile import Profile, ProfileError, Role  # noqa: E402


def good(**overrides):
    base = dict(
        name="Sam Doherty",
        location="Sheffield",
        phone="07700 900123",
        situation="employed",
        current_salary=32000,
        min_salary_annual=38000,
        priorities=["money", "progression"],
        target_roles=["maintenance technician"],
        locations=["Sheffield"],
        history=[Role(title="Maintenance Technician", org="Brightwater",
                      detail="fault finding on PLC-controlled lines")],
    )
    base.update(overrides)
    return base


class TestValidation(unittest.TestCase):
    def test_a_complete_profile_loads(self):
        p = Profile(**good())
        self.assertEqual(p.name, "Sam Doherty")

    def test_floor_below_current_salary_is_refused(self):
        # The expensive typo: it quietly opens the gate to every pay cut going.
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(min_salary_annual=28000))
        self.assertIn("pay cut", str(ctx.exception))

    def test_employed_without_a_salary_is_refused(self):
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(current_salary=0))
        self.assertIn("current_salary", str(ctx.exception))

    def test_no_floor_at_all_is_refused_when_the_floor_is_strict(self):
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(min_salary_annual=0, min_rate_hourly=0,
                           pay_rule="strict"))
        self.assertIn("floor", str(ctx.exception))

    def test_no_figure_is_fine_when_pay_is_a_preference(self):
        """Pay is a target by default (2 December): with no figure, the
        scorer ranks better-paid work first against the usual rate."""
        Profile(**good(min_salary_annual=0, min_rate_hourly=0))

    def test_bad_phone_is_refused(self):
        with self.assertRaises(ProfileError):
            Profile(**good(phone="ask me"))

    def test_unknown_priority_is_refused(self):
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(priorities=["money", "vibes"]))
        self.assertIn("vibes", str(ctx.exception))

    def test_empty_history_is_refused(self):
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(history=[]))
        self.assertIn("proof points", str(ctx.exception))

    def test_all_problems_are_reported_at_once(self):
        # A buyer who has to fix one field per run gives up and asks for a
        # refund, so validation collects rather than short-circuits.
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(phone="", target_roles=[], locations=[]))
        msg = str(ctx.exception)
        self.assertIn("phone", msg)
        self.assertIn("target_roles", msg)
        self.assertIn("locations", msg)


class TestRendering(unittest.TestCase):
    def test_signoff_matches_the_engines_shape(self):
        p = Profile(**good())
        self.assertEqual(p.signoff(), "Sam Doherty / 07700 900123 / CV attached")
        self.assertEqual(p.signoff(cv_attached=False), "Sam Doherty / 07700 900123")

    def test_employed_profile_warns_the_model_off_naming_the_employer(self):
        block = Profile(**good()).prompt_block()
        self.assertIn("NEVER NAME THEIR CURRENT EMPLOYER", block)
        self.assertIn("looking for a BETTER one", block)

    def test_employer_may_be_named_when_explicitly_allowed(self):
        block = Profile(**good(may_name_employer=True)).prompt_block()
        self.assertNotIn("NEVER NAME THEIR CURRENT EMPLOYER", block)

    def test_unemployed_profile_says_available_now(self):
        block = Profile(**good(situation="unemployed", current_salary=0)).prompt_block()
        self.assertIn("Available to start now", block)

    def test_never_claim_becomes_an_explicit_prohibition(self):
        p = Profile(**good(never_claim=["that they hold a current 17th Edition"]))
        block = p.prompt_block()
        self.assertIn("NEVER STATE, IMPLY OR HINT", block)
        self.assertIn("17th Edition", block)

    def test_the_money_floor_reaches_the_prompt(self):
        block = Profile(**good(min_rate_hourly=20)).prompt_block()
        self.assertIn("38,000", block)
        self.assertIn("20 an hour", block)

    def test_priorities_are_numbered_in_the_users_order(self):
        block = Profile(**good(priorities=["travel", "money"])).prompt_block()
        self.assertLess(block.index("TRAVEL"), block.index("MONEY"))


class TestLoading(unittest.TestCase):
    def _write(self, payload, suffix=".json"):
        fh = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False,
                                         encoding="utf-8")
        json.dump(payload, fh)
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_round_trip_through_json(self):
        raw = good()
        raw["history"] = [{"title": "Maintenance Technician", "org": "Brightwater",
                           "detail": "fault finding"}]
        p = Profile.load(self._write(raw))
        self.assertEqual(p.name, "Sam Doherty")
        self.assertEqual(p.history[0].org, "Brightwater")

    def test_a_typo_in_a_field_name_is_refused_not_ignored(self):
        raw = good()
        raw["history"] = []
        raw["min_salery_annual"] = 38000  # the silent-failure case
        with self.assertRaises(ProfileError) as ctx:
            Profile.load(self._write(raw))
        self.assertIn("min_salery_annual", str(ctx.exception))

    def test_missing_file_points_at_the_wizard(self):
        with self.assertRaises(ProfileError) as ctx:
            Profile.load("/nonexistent/profile.yaml")
        self.assertIn("wizard", str(ctx.exception))

    def test_history_entry_missing_org_is_refused(self):
        raw = good()
        raw["history"] = [{"title": "Technician"}]
        with self.assertRaises(ProfileError) as ctx:
            Profile.load(self._write(raw))
        self.assertIn("title and org", str(ctx.exception))


class TestShippedExample(unittest.TestCase):
    def test_the_example_profile_is_valid(self):
        # If the file we ship as the starting point does not load, every buyer
        # hits the error before they have written a line of their own.
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "profile.example.yaml")
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        p = Profile.load(path)
        self.assertTrue(p.never_claim, "the example must demonstrate never_claim")
        self.assertIn("Sheffield", p.prompt_block())




class TestWizardRoundTrip(unittest.TestCase):
    """A wizard that writes YAML the loader rejects is worse than no wizard."""

    def test_yaml_the_wizard_writes_loads_back_identically(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        from jobseeker.wizard import to_yaml

        original = Profile(**good(
            email="sam@example.com",
            min_rate_hourly=20,
            qualifications=["Level 3 NVQ", "18th Edition"],
            never_claim=["that they hold a current 17th Edition certificate"],
            priorities=["money", "travel", "training"],
            locations=["Sheffield", "Rotherham"],
            target_roles=["maintenance technician", "shift engineer"],
        ))

        fh = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False,
                                         encoding="utf-8")
        fh.write(to_yaml(original))
        fh.close()
        self.addCleanup(os.unlink, fh.name)

        reloaded = Profile.load(fh.name)
        self.assertEqual(reloaded.name, original.name)
        self.assertEqual(reloaded.phone, original.phone)
        self.assertEqual(reloaded.priorities, original.priorities)
        self.assertEqual(reloaded.never_claim, original.never_claim)
        self.assertEqual(reloaded.qualifications, original.qualifications)
        self.assertEqual(reloaded.locations, original.locations)
        self.assertEqual(reloaded.target_roles, original.target_roles)
        self.assertEqual(reloaded.current_salary, original.current_salary)
        self.assertEqual(len(reloaded.history), len(original.history))
        self.assertEqual(reloaded.history[0].org, original.history[0].org)
        # and the thing the engine actually consumes must survive the trip
        self.assertEqual(reloaded.prompt_block(), original.prompt_block())
        self.assertEqual(reloaded.signoff(), original.signoff())

    def test_a_quote_in_a_name_does_not_break_the_yaml(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        from jobseeker.wizard import to_yaml

        p = Profile(**good(name="Sam O'Doherty"))
        fh = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False,
                                         encoding="utf-8")
        fh.write(to_yaml(p))
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        self.assertEqual(Profile.load(fh.name).name, "Sam O'Doherty")


class TestASearchTermHasToBeSearchable(unittest.TestCase):
    """The failure this class exists for produced no error at all.

    A real profile carried locations = ["United Kingdom europe oil hotspots"].
    It went to Adzuna as `where=United+Kingdom+europe+oil+hotspots`, matched
    nothing, and one letter came out of 119 listings. Nothing logged, nothing
    raised. It reads exactly like a quiet market, which is why it survived
    long enough to be believed.
    """

    def test_the_sentence_that_caused_this(self):
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(locations=["United Kingdom europe oil hotspots"]))
        self.assertIn("reads like a sentence", str(ctx.exception))

    def test_real_places_are_not_collateral_damage(self):
        # The rule is shape, not a list of known towns - a gazetteer would
        # reject the village nobody remembered to add, and blocking a real
        # search is worse than allowing an odd one.
        for place in ("Aberdeen", "United Kingdom", "Newcastle upon Tyne",
                      "Kingston upon Thames", "Stoke-on-Trent", "Isle of Man",
                      "Bury St Edmunds"):
            Profile(**good(locations=[place]))

    def test_several_places_are_fine(self):
        Profile(**good(locations=["Aberdeen", "Edinburgh", "Glasgow"]))

    def test_a_blank_location_is_refused(self):
        with self.assertRaises(ProfileError):
            Profile(**good(locations=["   "]))

    def test_a_job_title_that_is_really_a_sentence_is_refused(self):
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(target_roles=[
                "something in engineering where I can travel and earn more"]))
        self.assertIn("job title", str(ctx.exception))

    def test_ordinary_job_titles_still_pass(self):
        for title in ("field service engineer", "maintenance technician",
                      "instrumentation and control technician",
                      "installation and commissioning engineer",
                      "HGV class 2 driver"):
            Profile(**good(target_roles=[title]))

    def test_the_message_says_what_to_type_instead(self):
        # An error that only says "invalid" leaves somebody typing variations
        # of the same wrong thing.
        with self.assertRaises(ProfileError) as ctx:
            Profile(**good(locations=["anywhere I can get to on the train"]))
        message = str(ctx.exception)
        self.assertIn("One place per line", message)
        self.assertIn("Aberdeen", message)


class TooGeneralTitles(unittest.TestCase):
    def test_answers_that_name_no_job_are_refused_with_the_reason(self):
        import jobseeker.profile as p
        for vague in ("anything", "Any job", "work", "idk", "not sure",
                      "full time", "ok"):
            self.assertIn("too general", p._not_a_job_title(vague), vague)
        for real in ("labourer", "forklift driver", "HGV driver", "nurse",
                     "chef", "IT support"):
            self.assertEqual(p._not_a_job_title(real), "", real)


if __name__ == "__main__":
    unittest.main()


class TestThePhoneReadsLikeAPhone(unittest.TestCase):
    def test_a_uk_mobile_gets_its_space(self):
        from jobseeker.profile import readable_phone
        self.assertEqual(readable_phone("07398530978"), "07398 530978")
        self.assertEqual(readable_phone("07398 530978"), "07398 530978")
        self.assertEqual(readable_phone("+44 7398 530978"), "07398 530978")

    def test_anything_else_is_left_as_typed(self):
        from jobseeker.profile import readable_phone
        self.assertEqual(readable_phone("01224 123456"), "01224 123456")
        self.assertEqual(readable_phone("+1 555 0100"), "+1 555 0100")

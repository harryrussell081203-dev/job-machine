"""/guide: every setup step, with the real names of the buttons.

A walkthrough that names a button the screen no longer has is worse than
none: somebody follows it, cannot find the thing, and stops. So the names
the guide tells people to tap are checked against the templates they are on,
and a renamed button fails here first.
"""

import html
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from app.tests.test_app import AppTestCase  # noqa: E402

TEMPLATES = os.path.join(ROOT, "app", "templates")

# What the guide tells people to look for, and the screen it is on.
ON_SCREEN = {
    "profile.html": ["Your history", "Job title", "Employer",
                     "What you actually did", "What must never be said about you",
                     "Your floor", "What you want", "Towns and cities",
                     "Job titles to search for",
                     "Furthest you will travel, in miles"],
    "setup.html": ["Get it running", "Your CV", "Upload", "Never write to",
                   "Add", "Sending rules", "Send automatically",
                   "Who to write to", "Employers and recruiters",
                   "What kind of work", "One follow-up", "End-of-day email",
                   "Letters a day", "How far back to look",
                   "Which jobs to write to", "Wait before sending", "Save"],
    "mail.html": ["Connect your email", "Use your own mailbox",
                  "Your email address", "App password", "Check and connect",
                  "Mail server settings"],
    "dashboard.html": ["Look for work now"],
    "drafts.html": ["Discard", "Never this company"],
}


def flat(text):
    """Line breaks and indentation in the HTML are not on the screen."""
    return " ".join(html.unescape(text).split())


def template(name):
    with open(os.path.join(TEMPLATES, name), encoding="utf-8") as f:
        return f.read()


class TheGuide(AppTestCase):
    def page(self):
        r = self.client.get("/guide")
        self.assertEqual(r.status_code, 200)
        return flat(r.text)

    def test_it_is_public_and_has_every_step(self):
        page = self.page()
        for n, step in enumerate(["Make your account", "Fill in your full profile",
                                  "Add your CV", "Connect your email",
                                  "Set the sending rules",
                                  "Say who never to write to", "Start it"], 1):
            self.assertIn(f"{n}. {step}", page)

    def test_every_name_it_mentions_is_on_that_screen(self):
        page = self.page()
        for screen, names in ON_SCREEN.items():
            source = flat(template(screen))
            for name in names:
                self.assertIn(name, page, f"guide no longer mentions {name!r}")
                self.assertIn(name, source,
                              f"{screen} has no {name!r}, but the guide says to "
                              "look for it there")

    def test_the_settings_it_recommends_are_offered(self):
        page = self.page()
        labels = [label for _, label in self.main.config.MATCH_BARS]
        self.assertTrue(any(label.startswith("Good matches") for label in labels))
        self.assertTrue(any(label.startswith("Wider") for label in labels))
        self.assertIn("Last week", [l for _, l in self.main.config.SEARCH_WINDOWS])
        self.assertIn("Last 2 days", [l for _, l in self.main.config.SEARCH_WINDOWS])
        self.assertIn(str(self.main.config.MAX_DAILY_CAP), page)

    def test_the_gmail_steps_say_normal_passwords_fail(self):
        page = self.page()
        self.assertIn("myaccount.google.com/apppasswords", page)
        self.assertIn("Your normal Gmail password will not work", page)

    def test_every_link_goes_somewhere(self):
        import re
        self.sign_in()
        for path in sorted(set(re.findall(r'href="(/[^"#?]*)', self.page()))):
            r = self.client.get(path, follow_redirects=False)
            self.assertLess(r.status_code, 400, path)

    def test_it_is_linked_from_setup_dashboard_and_both_emails(self):
        from app import mailbox_check, nudge
        self.assertIn('href="/guide"', template("setup.html"))
        self.assertIn('href="/guide"', template("dashboard.html"))
        self.assertIn("/guide", nudge.body("https://x/auth/verify?token=t"))
        self.assertIn("/guide", mailbox_check.body(
            address="a@gmail.com", host="smtp.gmail.com", waiting=2,
            link="https://x", managed=False))

    def test_it_is_in_the_sitemap(self):
        self.assertIn("/guide", self.client.get("/sitemap.xml").text)

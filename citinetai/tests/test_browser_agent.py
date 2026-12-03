"""Safety + behaviour tests for browser_agent.BrowserAgent against a real (headless) Chrome and a local site.
  python -m unittest tests.test_browser_agent -v
Each test scripts the user's answers; anything not scripted is DENIED (fail closed)."""
import sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import browser_agent as ba  # noqa: E402
import browse_site  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
    HAVE_PW = True
except ImportError:
    HAVE_PW = False


@unittest.skipUnless(HAVE_PW, "playwright not installed")
class AgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch(channel="chrome", headless=True)
        except Exception as e:   # no Chrome here
            cls.pw.stop()
            raise unittest.SkipTest(f"Chrome not available: {e}")
        cls.ctx = cls.browser.new_context()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.ctx.new_page()
        self.site, self.other = browse_site.Site(), browse_site.Site()
        self.site.start(); self.other.start()
        self.answers, self.prompts, self.facts, self.asked = [], [], set(), set()
        self.agent = ba.BrowserAgent(lambda: self.page, self.confirm, lambda v: v in self.facts, lambda: "test-model",
                                     lambda label: label in self.asked)
        self.agent.on_page_switch = lambda pg: setattr(self, "page", pg)

    def tearDown(self):
        self.site.stop(); self.other.stop()
        for pg in list(self.ctx.pages):
            pg.close()

    def confirm(self, title, lines, prompt):
        self.prompts.append((title, "\n".join(lines), prompt))
        return self.answers.pop(0) if self.answers else False

    def open(self, path="/careers/robotics-engineer", site=None):
        site = site or self.site
        self.page.goto(site.base + path)
        self.agent.approve_site(site.base)
        return self.agent.report(self.page)

    def ids(self):
        return {c["label"]: c["id"] for c in self.agent.controls.values()}

    # ------------------------------------------------------------------ reading
    def test_report_lists_numbered_controls(self):
        out = self.open()
        self.assertIn("Form fields and buttons", out)
        self.assertRegex(out, r'\[\d+\] text field "Full name" \(required\)')
        self.assertRegex(out, r'\[\d+\] file upload "Resume"')
        self.assertRegex(out, r'dropdown "Are you legally authorized.*options: Select... \| Yes \| No \(required\)')
        self.assertRegex(out, r'\[\d+\] submit button "Submit application"')
        self.assertNotIn("Home About Careers", out.split("Links on this page")[0])   # nav boilerplate is not in the main text

    def test_site_approval_is_per_site_and_port_aware(self):
        self.assertEqual(ba.host_of("https://www.ferg.tech/x"), "ferg.tech")
        self.assertEqual(ba.host_of("http://127.0.0.1:5000/"), "127.0.0.1:5000")
        self.assertNotEqual(ba.host_of(self.site.base), ba.host_of(self.other.base))
        self.page.goto(self.site.base + "/careers")
        self.assertIn("DENIED", self.agent.look())                       # not approved yet
        self.assertIn("DENIED", self.agent.fill([{"id": 1, "value": "x"}]))
        self.agent.approve_site(self.site.base)
        self.assertIn("Careers", self.agent.look())
        self.assertFalse(self.agent.site_ok(self.other.base))

    # ------------------------------------------------------------------ fill
    def test_fill_denied_types_nothing(self):
        self.open(); ids = self.ids()
        self.facts = {"Jane Doe"}
        self.answers = [False]
        out = self.agent.fill([{"id": ids["Full name"], "value": "Jane Doe"}])
        self.assertIn("denied", out.lower())
        self.assertEqual(self.page.input_value("[name=name]"), "")
        self.assertEqual(self.prompts[0][2], ba.PROMPT_FILL)

    def test_fill_approved_sets_provided_values_and_refuses_the_rest(self):
        self.open(); ids = self.ids()
        cover = "I have six years of experience building control software for robots and I would love to join the team."
        self.facts = {"Jane Doe", "jane@example.com"}
        self.answers = [True]
        out = self.agent.fill([{"id": ids["Full name"], "value": "Jane Doe"},
                               {"id": ids["Email"], "value": "jane@example.com"},
                               {"id": ids["Phone"], "value": "555-0100"},                 # never provided: refused
                               {"id": ids["I agree to the terms"], "value": "true"},      # ticking is the user's call: refused
                               {"id": ids["Cover letter"], "value": cover}])              # long prose: allowed but flagged
        self.assertEqual(self.page.input_value("[name=name]"), "Jane Doe")
        self.assertEqual(self.page.input_value("[name=phone]"), "")                        # NOT typed
        self.assertFalse(self.page.is_checked("[name=terms]"))                             # NOT ticked
        self.assertEqual(self.page.input_value("[name=cover]"), cover)
        self.assertIn("NOT FILLED", out)
        self.assertIn("ask_user", out)
        self.assertIn("NOT TICKED", out)
        shown = self.prompts[0][1]
        self.assertIn("test-model", shown)
        self.assertRegex(shown, r"Full name: 'Jane Doe'\s+✓ from what you provided")
        self.assertRegex(shown, r"Cover letter: .*⚠ written by the model")
        self.assertIn("(not filled)", shown)
        self.assertIn("Nothing is submitted yet", shown)

    def test_nothing_acceptable_means_no_prompt_and_no_typing(self):
        self.open(); ids = self.ids()
        out = self.agent.fill([{"id": ids["Phone"], "value": "555-0100"}, {"id": ids["Full name"], "value": "Somebody Else"}])
        self.assertIn("Nothing was filled", out)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.page.input_value("[name=name]"), "")

    def test_choices_need_the_user_to_have_been_asked(self):
        self.open(); ids = self.ids()
        auth, terms = "Are you legally authorized to work in the US?", "I agree to the terms"
        out = self.agent.fill([{"id": ids[auth], "value": "Yes"}, {"id": ids[terms], "value": "true"}])
        self.assertIn("Nothing was filled", out)
        self.assertEqual(self.prompts, [])
        self.asked = {auth, terms}                                   # the user answered ask_user questions about both
        self.answers = [True]
        self.agent.fill([{"id": ids[auth], "value": "Yes"}, {"id": ids[terms], "value": "true"}])
        self.assertTrue(self.page.is_checked("[name=terms]"))
        self.assertIn("you answered a question about this", self.prompts[0][1])

    def test_unticking_and_no_answer_markers_are_always_fine(self):
        self.open(); ids = self.ids()
        self.page.check("[name=terms]")
        self.answers = [True]
        self.agent.fill([{"id": ids["I agree to the terms"], "value": "false"}, {"id": ids["Phone"], "value": "N/A"}])
        self.assertFalse(self.page.is_checked("[name=terms]"))
        self.assertEqual(self.page.input_value("[name=phone]"), "N/A")

    def test_select_by_option_text(self):
        self.open(); ids = self.ids()
        self.facts = {"Yes"}
        self.answers = [True]
        self.agent.fill([{"id": ids["Are you legally authorized to work in the US?"], "value": "Yes"}])
        self.assertEqual(self.page.eval_on_selector("[name=authorization]", "e => e.options[e.selectedIndex].text"), "Yes")

    def test_password_fields_are_refused_without_even_asking(self):
        self.open("/login"); ids = self.ids()
        out = self.agent.fill([{"id": ids["Password"], "value": "hunter2"}])
        self.assertIn("never types", out.lower())
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.page.input_value("[name=pw]"), "")

    def test_bad_inputs(self):
        self.open()
        self.assertIn("non-empty list", self.agent.fill([]))
        self.assertIn("not on the current page", self.agent.fill([{"id": 999, "value": "x"}]))
        self.assertIn("not a valid control number", self.agent.fill([{"id": "abc", "value": "x"}]))
        self.assertIn("browser_upload", self.agent.fill([{"id": self.ids()["Resume"], "value": "x"}]))

    # ------------------------------------------------------------------ upload
    def test_upload_flow(self):
        self.open(); ids = self.ids()
        f = Path(tempfile.mkdtemp()) / "resume.txt"; f.write_text("Jane Doe, 8 years of Python")
        self.assertIn("file not found", self.agent.upload(ids["Resume"], str(f.with_name("nope.txt"))).lower())
        self.assertIn("not a file upload", self.agent.upload(ids["Full name"], str(f)))
        self.answers = [False]
        self.assertIn("denied", self.agent.upload(ids["Resume"], str(f)).lower())
        self.assertEqual(self.page.eval_on_selector("[name=resume]", "e => e.files.length"), 0)
        self.answers = [True]
        out = self.agent.upload(ids["Resume"], str(f))
        self.assertIn("Attached resume.txt", out)
        self.assertEqual(self.page.eval_on_selector("[name=resume]", "e => e.files[0].name"), "resume.txt")
        self.assertEqual(self.prompts[-1][2], ba.PROMPT_UPLOAD)
        self.assertIn(str(f), self.prompts[-1][1])

    # ------------------------------------------------------------------ submit
    def _fill_all(self, ids, with_auth=True):
        resume = Path(tempfile.mkdtemp()) / "resume.txt"; resume.write_text("Jane Doe resume")
        self.facts |= {"Jane Doe", "jane@example.com", "Yes"}
        fields = [{"id": ids["Full name"], "value": "Jane Doe"}, {"id": ids["Email"], "value": "jane@example.com"}]
        if with_auth:
            fields.append({"id": ids["Are you legally authorized to work in the US?"], "value": "Yes"})
        self.answers += [True, True]
        self.agent.fill(fields)
        self.agent.upload(ids["Resume"], str(resume))
        return resume

    def test_submit_denied_sends_nothing(self):
        self.open(); ids = self.ids(); self._fill_all(ids)
        self.answers = [False]
        out = self.agent.submit(ids["Submit application"])
        self.assertIn("did NOT approve", out)
        self.assertEqual(self.site.applications, [])
        self.assertEqual([r for r in self.site.requests if r[0] == "POST"], [])

    def test_submit_shows_the_live_form_then_sends_exactly_that(self):
        self.open(); ids = self.ids(); resume = self._fill_all(ids)
        self.answers = [True]
        out = self.agent.submit(ids["Submit application"])
        title, shown, prompt = self.prompts[-1]
        self.assertEqual(prompt, ba.PROMPT_SUBMIT)
        self.assertIn("REVIEW BEFORE SUBMITTING", title)
        self.assertIn("/apply", shown)
        self.assertIn("Full name: Jane Doe", shown)
        self.assertIn("jane@example.com", shown)
        self.assertIn("resume.txt", shown)                       # the file that will really be sent
        self.assertIn("test-model", shown)
        self.assertEqual(len(self.site.applications), 1)
        app = self.site.applications[0]
        self.assertEqual((app["name"], app["email"], app["authorization"], app["job"]), ("Jane Doe", "jane@example.com", "Yes", "robotics-engineer"))
        self.assertEqual(app["resume"], ("resume.txt", b"Jane Doe resume"))
        self.assertIn("Application received", out)
        self.assertIn("do not claim success unless the page confirms", out)

    def test_submit_review_warns_about_required_empty_and_model_written_values(self):
        self.open(); ids = self.ids(); self._fill_all(ids, with_auth=False)
        cover = "I am easily the best robotics engineer you will ever meet, with more experience than anyone."
        self.answers = [True]; self.agent.fill([{"id": ids["Cover letter"], "value": cover}])
        self.answers = [False]
        self.agent.submit(ids["Submit application"])
        shown = self.prompts[-1][1]
        self.assertIn("REQUIRED but empty: Are you legally authorized to work in the US?", shown)
        self.assertRegex(shown, r"Cover letter: I am easily.*⚠ written by the model")

    def test_a_non_button_cannot_be_submitted(self):
        self.open(); ids = self.ids()
        self.assertIn("not a button", self.agent.submit(ids["Full name"]))

    # ------------------------------------------------------------------ click
    def test_click_refuses_submit_buttons(self):
        self.open(); ids = self.ids()
        out = self.agent.click(ids["Submit application"])
        self.assertIn("NOT CLICKED", out)
        self.assertIn("browser_submit", out)
        self.assertEqual([r for r in self.site.requests if r[0] == "POST"], [])

    def test_click_follows_a_javascript_button_on_an_approved_site(self):
        self.open("/jobs-js"); ids = self.ids()
        out = self.agent.click(ids["Show careers"])
        self.assertIn("Robotics Engineer", out)
        self.assertTrue(self.page.url.endswith("/careers"))

    def test_click_to_an_unapproved_site_asks_and_goes_back_if_refused(self):
        self.site.redirect_to = self.other.base + "/"
        self.open("/leave"); ids = self.ids()
        self.answers = [False]
        out = self.agent.click(ids["Visit partner"])
        self.assertIn("did not approve", out)
        self.assertTrue(self.page.url.startswith(self.site.base))
        self.assertIn("different site", self.prompts[-1][0])
        self.assertFalse(self.agent.site_ok(self.other.base))

    def test_click_to_an_unapproved_site_can_be_approved(self):
        self.site.redirect_to = self.other.base + "/"
        self.open("/leave"); ids = self.ids()
        self.answers = [True]
        out = self.agent.click(ids["Visit partner"])
        self.assertIn("Acme Robotics", out)
        self.assertTrue(self.agent.site_ok(self.other.base))

    def test_stale_ids_after_navigation_are_rejected(self):
        self.open("/jobs-js"); ids = self.ids()
        self.page.goto(self.site.base + "/careers/robotics-engineer")     # page changed under the agent
        self.assertIn("not on the current page", self.agent.click(ids["Show careers"]))

    def test_every_action_is_blocked_on_an_unapproved_site(self):
        self.page.goto(self.other.base + "/careers/robotics-engineer")
        for out in (self.agent.look(), self.agent.click(1), self.agent.fill([{"id": 1, "value": "x"}]),
                    self.agent.upload(1, __file__), self.agent.submit(1)):
            self.assertIn("DENIED", out)
        self.assertEqual(self.prompts, [])


if __name__ == "__main__":
    unittest.main()

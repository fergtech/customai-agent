"""Guards for open-ended Q&A: brevity hint, the false "I can't browse" correction, and page-text cleanup.
  python -m unittest tests.test_qa_guards -v"""
import sys, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
_argv = sys.argv
sys.argv = ["citinetai"]
import citinetai as c  # noqa: E402
sys.argv = _argv


class BrevityHint(unittest.TestCase):
    def test_added_to_the_latest_user_message_in_a_copy_only(self):
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "first"}, {"role": "assistant", "content": "a"},
                {"role": "user", "content": "how do I become a content creator?"}]
        out = c.with_brevity_hint(msgs)
        self.assertTrue(out[-1]["content"].startswith("how do I become a content creator?"))
        self.assertIn("250 words", out[-1]["content"])
        self.assertEqual(out[1]["content"], "first")                      # earlier messages untouched
        self.assertEqual(msgs[-1]["content"], "how do I become a content creator?")   # the stored history is never modified

    def test_applies_through_tool_rounds_to_the_users_message(self):
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "summarize ferg.tech"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "browse_web", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "PAGE"}]
        self.assertIn("250 words", c.with_brevity_hint(msgs)[1]["content"])

    def test_not_added_to_system_notes_summaries_or_slash_payloads(self):
        for text in ("[system note] do the thing", c.SUMMARY_MARKER + "\nnotes", "[I ran /browse x]\npage", "[I pasted an image ...] what is it?"):
            msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": text}]
            self.assertEqual(c.with_brevity_hint(msgs), msgs, text)

    def test_reaches_the_request_payload_but_not_the_history(self):
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "what is TCP?"}]
        sent = {}

        def fake_post(url, headers=None, json=None, timeout=None):
            sent.update(json)
            r = mock.Mock(); r.raise_for_status = lambda: None
            r.json = lambda: {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
            return r
        with mock.patch.object(c.requests, "post", fake_post):
            c.call_model(msgs, None)
        self.assertIn("250 words", sent["messages"][-1]["content"])
        self.assertEqual(msgs[-1]["content"], "what is TCP?")


class RecencyHint(unittest.TestCase):
    def hint(self, text):
        return c.with_brevity_hint([{"role": "system", "content": "S"}, {"role": "user", "content": text}])[-1]["content"]

    def test_time_dependent_questions_must_open_with_a_recency_caveat(self):
        for q in ("whats the best way to build an ide in 2026", "how to become a content creator today?", "what is the latest python version",
                  "what are people using nowadays for web apps", "best laptop right now", "is rust trending this year"):
            self.assertIn("knowledge may not include recent developments", self.hint(q), q)

    def test_it_forbids_inventing_a_cutoff_date(self):
        # regression: the model once opened with "My knowledge is up to date only through 2026-11-03" (today's date, not a cutoff)
        h = self.hint("best way to build an ide in 2026")
        self.assertIn("Do not state a specific cutoff date", h)
        self.assertNotIn("out of date", h)
        self.assertIn("NOT your cutoff", c.build_system_prompt(Path.cwd()))

    def test_timeless_questions_do_not(self):
        for q in ("what is a hash map", "explain TCP vs UDP", "how does git merge work", "write a haiku about rain"):
            h = self.hint(q)
            self.assertNotIn("recent developments", h, q)
            self.assertIn("250 words", h)

    def test_the_hint_stays_one_well_formed_parenthetical(self):
        h = self.hint("best way to build an ide in 2026")
        extra = h[len("best way to build an ide in 2026"):]
        self.assertTrue(extra.startswith("\n\n(") and extra.endswith(")") and extra.count("(") == 1 and extra.count(")") == 1, extra)


class CannotBrowseDetector(unittest.TestCase):
    def test_catches_false_capability_claims(self):
        for t in ("I cannot browse the web to check current prices.",
                  "I can't access the internet, so I can't tell you.",
                  "Unfortunately I am unable to search the web.",
                  "I do not have the ability to browse live sites.",
                  "I don't have access to real-time data.",
                  "I do not have real-time information about that.",
                  "I'm sorry, but I cannot directly browse websites."):
            self.assertTrue(c.claims_cannot_browse(t), t)

    def test_leaves_honest_and_unrelated_statements_alone(self):
        for t in ("I can browse the web for that. Let me open a search page.",
                  "My knowledge ends in 2024, so this may be out of date.",
                  "You cannot browse to that page without logging in.",
                  "Browsers cannot run this code.",
                  "I can't find that file in the folder.",
                  "The site blocked the request, so I could not read it.",
                  ""):
            self.assertFalse(c.claims_cannot_browse(t), t)


class CorrectionLoop(unittest.TestCase):
    """run_chat: a model that wrongly says it can't browse gets ONE system note telling it that it can."""

    def chat(self, replies, user="what is the current price of bitcoin right now?", tool_output=None):
        sys.argv = ["citinetai"]
        seen, it = [], iter(replies)

        class FakeReader:
            def __init__(self, grab): self.once = True
            def read(self, prompt=">> "):
                if self.once:
                    self.once = False
                    return user, []
                raise EOFError

        def fake_model(messages, tools=None):
            seen.append([dict(m) for m in messages])
            return next(it)
        with mock.patch.object(c.ui, "InputReader", FakeReader), mock.patch.object(c, "call_model", fake_model), \
                mock.patch.object(c, "print_backend_banner"), mock.patch("builtins.print"), \
                mock.patch.object(c, "execute_tool_call", return_value=tool_output or "PAGE TEXT") as ex, \
                mock.patch.object(c.ui, "reply") as reply:
            c.run_chat()
        return seen, reply, ex

    def test_false_claim_is_corrected_once_and_the_retry_is_used(self):
        tool_call = {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function",
                     "function": {"name": "browse_web", "arguments": '{"url": "https://html.duckduckgo.com/html/?q=bitcoin"}'}}]}
        seen, reply, ex = self.chat([{"role": "assistant", "content": "I cannot browse the web, sorry."}, tool_call,
                                     {"role": "assistant", "content": "Per coindesk.com it is about $X."}])
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[1][-1]["content"], c.BROWSE_CORRECTION)
        ex.assert_called_once()
        self.assertEqual(ex.call_args.args[0], "browse_web")
        self.assertIn("coindesk.com", reply.call_args.args[0])
        self.assertNotIn("cannot browse", reply.call_args.args[0])        # the false claim was never shown to the user

    def test_only_one_correction_per_message(self):
        seen, reply, ex = self.chat([{"role": "assistant", "content": "I cannot browse the web."},
                                     {"role": "assistant", "content": "I cannot browse the internet."}])
        self.assertEqual(len(seen), 2)                                   # no endless loop
        self.assertEqual(reply.call_count, 1)

    def test_no_correction_for_a_normal_answer(self):
        seen, reply, ex = self.chat([{"role": "assistant", "content": "TCP is a reliable transport protocol."}], user="what is TCP?")
        self.assertEqual(len(seen), 1)

    def test_no_correction_after_a_denied_browse(self):   # trying browse_web (even if refused) means it did not wrongly give up
        tool_call = {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function",
                     "function": {"name": "browse_web", "arguments": '{"url": "https://x.example"}'}}]}
        seen, reply, ex = self.chat([tool_call, {"role": "assistant", "content": "I was unable to browse because you denied it. I cannot browse without approval."}],
                                    tool_output="User denied the action.")
        self.assertEqual(len(seen), 2)
        self.assertNotIn(c.BROWSE_CORRECTION, [m["content"] for m in seen[1]])
        self.assertEqual(reply.call_count, 1)

    def test_no_correction_if_it_already_browsed_this_turn(self):
        tool_call = {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function",
                     "function": {"name": "browse_web", "arguments": '{"url": "https://x.example"}'}}]}
        seen, reply, ex = self.chat([tool_call, {"role": "assistant", "content": "The page had nothing; I cannot browse further without a URL."}])
        self.assertEqual(len(seen), 2)


class PageText(unittest.TestCase):
    def test_dropdown_menus_do_not_bury_the_page(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")
        import browser_agent as ba
        pw = sync_playwright().start()
        try:
            try:
                br = pw.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"Chrome not available: {e}")
            page = br.new_page()
            opts = "".join(f"<option>Country {i}</option>" for i in range(60))
            page.set_content(f"<html><body><select>{opts}</select><p>The real content is here.</p><select><option>Pick</option></select></body></html>")
            data = page.evaluate(ba.PAGE_JS)
            self.assertIn("The real content is here.", data["text"])
            self.assertNotIn("Country 30", data["text"])
            self.assertTrue(page.is_visible("select"))                    # and the page itself is left as it was
            br.close()
        finally:
            pw.stop()


if __name__ == "__main__":
    unittest.main()

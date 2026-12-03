"""Tests for keeping long conversations inside the model's context (compact_history / call_model_with_room).
  python -m unittest tests.test_history -v          (no network, no model)"""
import io, json, sys, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_argv = sys.argv
sys.argv = ["citinetai"]
import citinetai as c  # noqa: E402
import citinetai_ui as ui  # noqa: E402
sys.argv = _argv


def turn(i, answer_chars=1500, tool_chars=0):
    """One user turn: question, (optionally an assistant tool call + bulky tool output), answer."""
    msgs = [{"role": "user", "content": f"question {i}: tell me about topic {i}"}]
    if tool_chars:
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"call{i}", "type": "function", "function": {"name": "browse_web", "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": f"call{i}", "content": f"PAGE{i} " + "x" * tool_chars})
    msgs.append({"role": "assistant", "content": f"answer {i}: " + "y" * answer_chars})
    return msgs


def convo(n_turns, **kw):
    m = [{"role": "system", "content": "SYSTEM PROMPT"}]
    for i in range(n_turns):
        m += turn(i, **kw)
    m.append({"role": "user", "content": "LATEST: ok, build it now"})
    return m


def valid(messages):
    """Structural validity: system first; every tool message follows an assistant tool_call with its id; no two users in a row."""
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user", "the conversation must start with a user message"
    open_ids = set()
    prev = "system"
    for m in messages[1:]:
        if m["role"] == "assistant":
            assert prev in ("user", "tool"), f"assistant after {prev}"
            open_ids = {tc["id"] for tc in (m.get("tool_calls") or [])}
        elif m["role"] == "tool":
            assert prev in ("assistant", "tool") and m["tool_call_id"] in open_ids, f"orphan tool message {m['tool_call_id']}"
        else:
            assert prev in ("system", "assistant"), f"two user messages in a row ({prev} -> user)"
            open_ids = set()
        prev = m["role"]
    return True


class Compaction(unittest.TestCase):
    def budget(self, n):
        return mock.patch.object(c, "history_budget", return_value=n)

    def test_under_budget_is_untouched(self):
        m = convo(2)
        before = json.dumps(m)
        with self.budget(100000):
            self.assertEqual(c.compact_history(m), "")
        self.assertEqual(json.dumps(m), before)

    def test_stage1_shortens_old_tool_outputs_only(self):
        m = convo(3, answer_chars=100, tool_chars=6000)
        m[-2]["content"] += ""   # last assistant answer stays
        with self.budget(c.history_tokens(m) - 3000):
            note = c.compact_history(m, summarize=lambda old: self.fail("must not summarize when shortening is enough"))
        self.assertIn("shortened", note)
        tools = [x for x in m if x["role"] == "tool"]
        self.assertTrue(all(len(t["content"]) < 700 for t in tools))
        self.assertEqual(m[-1]["content"], "LATEST: ok, build it now")
        self.assertTrue(valid(m))

    def test_stage2_summarizes_older_turns_and_keeps_the_latest_intact(self):
        m = convo(8, answer_chars=1500)
        latest = m[-1]["content"]
        with self.budget(1500):
            note = c.compact_history(m, summarize=lambda old: "NOTES: user wants a markdown notes app; use Flask + SQLite")
        self.assertIn("summarized", note)
        self.assertEqual(m[0]["content"], "SYSTEM PROMPT")
        self.assertTrue(m[1]["content"].startswith(c.SUMMARY_MARKER))
        self.assertIn("Flask + SQLite", m[1]["content"])
        self.assertEqual(m[2]["role"], "assistant")
        self.assertEqual(m[-1]["content"], latest)
        self.assertLessEqual(c.history_tokens(m), 1500)
        self.assertEqual([x["role"] for x in m], ["system", "user", "assistant", "user"])
        self.assertTrue(valid(m))

    def test_tool_call_pairs_are_never_split(self):
        m = convo(6, answer_chars=800, tool_chars=3000)
        with self.budget(900):
            c.compact_history(m, summarize=lambda old: (_ for _ in ()).throw(RuntimeError("down")))   # force stage 3
        self.assertTrue(valid(m))
        self.assertEqual(m[-1]["content"], "LATEST: ok, build it now")

    def test_summarizer_failure_falls_back_to_dropping_old_turns(self):
        m = convo(8, answer_chars=1500)
        with self.budget(1200):
            note = c.compact_history(m, summarize=lambda old: (_ for _ in ()).throw(RuntimeError("model down")))
        self.assertIn("dropped", note)
        self.assertEqual(m[0]["content"], "SYSTEM PROMPT")
        self.assertEqual(m[-1]["content"], "LATEST: ok, build it now")
        self.assertLessEqual(c.history_tokens(m), 1200)
        self.assertTrue(valid(m))

    def test_empty_summary_also_falls_back(self):
        m = convo(6)
        with self.budget(1000):
            note = c.compact_history(m, summarize=lambda old: "")
        self.assertIn("dropped", note)

    def test_a_latest_turn_that_alone_exceeds_the_budget_is_kept(self):
        m = [{"role": "system", "content": "S"}] + turn(0, tool_chars=30000)[:-1]   # question + call + huge tool result, no answer yet
        m[-1]["content"] = "PAGE0 " + "x" * 30000
        with self.budget(500):
            c.compact_history(m, summarize=lambda old: "n/a")
        self.assertEqual(m[1]["content"], "question 0: tell me about topic 0")        # the user's request survives
        self.assertLessEqual(len(m[-1]["content"]), 2600)                              # but the bulky output was cut
        self.assertTrue(valid(m))

    def test_idempotent(self):
        m = convo(8)
        with self.budget(1500):
            c.compact_history(m, summarize=lambda old: "NOTES")
            self.assertEqual(c.compact_history(m, summarize=lambda old: self.fail("again")), "")

    def test_a_second_round_summarizes_the_first_summary_too(self):
        m = convo(8)
        with self.budget(1500):
            c.compact_history(m, summarize=lambda old: "NOTES ONE")
        for i in range(20, 28):
            m[-1:-1] = []   # keep structure; append new turns after the latest user message
            m += [{"role": "assistant", "content": "z" * 1500}] + turn(i)
        m.append({"role": "user", "content": "LATEST 2"})
        seen = {}
        with self.budget(1500):
            c.compact_history(m, summarize=lambda old: seen.setdefault("old", old) and "NOTES TWO")
        self.assertIn("NOTES ONE", json.dumps(seen["old"]))     # the earlier notes were part of what got re-summarized
        self.assertEqual(m[-1]["content"], "LATEST 2")


class SummarizeMessages(unittest.TestCase):
    def test_request_contains_the_conversation_and_returns_the_notes(self):
        captured = {}

        def fake(messages, tools=None):
            captured["req"] = messages
            return {"role": "assistant", "content": "  the notes  "}
        old = turn(1) + turn(2, tool_chars=5000)
        with mock.patch.object(c, "call_model", fake):
            out = c.summarize_messages(old)
        self.assertEqual(out, "the notes")
        body = captured["req"][1]["content"]
        self.assertIn("question 1", body)
        self.assertIn("called tools: browse_web", body)
        self.assertNotIn("x" * 400, body)            # bulky tool output is cut to a snippet

    def test_huge_history_is_trimmed_to_fit_the_summarizing_request(self):
        old = []
        for i in range(60):
            old += turn(i, answer_chars=2400)
        with mock.patch.object(c, "call_model", return_value={"content": "ok"}) as cm:
            c.summarize_messages(old)
        body = cm.call_args.args[0][1]["content"]
        self.assertLessEqual(len(body), 3 * (c.MODEL_CONTEXT_LENGTH - 3500) + 1500)
        self.assertIn("question 59", body)           # the most recent part is what is kept

    def test_empty_reply_raises(self):
        with mock.patch.object(c, "call_model", return_value={"content": ""}):
            with self.assertRaises(ValueError):
                c.summarize_messages(turn(1))


class CallWithRoom(unittest.TestCase):
    def test_compacts_before_calling_when_over_budget_and_tells_the_user(self):
        m = convo(8)
        with mock.patch.object(c, "history_budget", return_value=1500), \
                mock.patch.object(c, "summarize_messages", return_value="NOTES"), \
                mock.patch.object(c, "call_model", return_value={"role": "assistant", "content": "ok"}) as cm, \
                mock.patch("builtins.print") as pr:
            out = c.call_model_with_room(m, None)
        self.assertEqual(out["content"], "ok")
        sent = cm.call_args.args[0]
        self.assertTrue(sent[1]["content"].startswith(c.SUMMARY_MARKER))
        self.assertIn("conversation shortened", " ".join(str(a) for call in pr.call_args_list for a in call.args))

    def test_no_compaction_and_no_message_when_it_fits(self):
        m = convo(1, answer_chars=50)
        with mock.patch.object(c, "call_model", return_value={"content": "ok"}), mock.patch("builtins.print") as pr:
            c.call_model_with_room(m, None)
        pr.assert_not_called()

    def test_context_error_from_the_server_triggers_a_harder_retry(self):
        m = convo(8, answer_chars=2400)      # fits the normal budget (so no pre-compaction) but not 60% of it
        self_budget = c.history_budget()
        self.assertLess(c.history_tokens(m), self_budget)
        self.assertGreater(c.history_tokens(m), int(self_budget * 0.6))
        calls = []

        def fake(messages, tools=None):
            calls.append(len(messages))
            if len(calls) == 1:
                raise RuntimeError("400: maximum context length exceeded")
            return {"role": "assistant", "content": "ok"}
        with mock.patch.object(c, "call_model", fake), mock.patch.object(c, "summarize_messages", return_value="N"), \
                mock.patch("builtins.print"):
            out = c.call_model_with_room(m, None)
        self.assertEqual(out["content"], "ok")
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[1], calls[0])

    def test_other_errors_propagate_unchanged(self):
        with mock.patch.object(c, "call_model", side_effect=RuntimeError("401 unauthorized")):
            with self.assertRaises(RuntimeError):
                c.call_model_with_room(convo(1), None)

    def test_budget_accounts_for_tools_and_reply_space(self):
        self.assertEqual(c.history_budget(), c.MODEL_CONTEXT_LENGTH - c.HISTORY_OUTPUT_RESERVE - c._tokens(json.dumps(c.AGENT_TOOLS)))
        self.assertGreater(c.history_budget(), 3000)    # still room for a real conversation on the 12k local context


class SpinnerNesting(unittest.TestCase):
    def test_nested_spinners_do_not_raise_in_styled_mode(self):
        from rich.console import Console
        old = (ui.FANCY, ui.console)
        ui.FANCY, ui.console = True, Console(force_terminal=True, file=io.StringIO(), width=80)
        try:
            with ui.thinking("outer"):
                with ui.thinking("inner"):
                    ui.note("inside")
            with ui.thinking("again"):
                pass
        finally:
            ui.FANCY, ui.console = old
            ui._STATUS["on"] = False


if __name__ == "__main__":
    unittest.main()

"""Tests for the prompt line (citinetai_ui.InputReader) using prompt_toolkit's pipe input, no real terminal needed.
  python -m unittest tests.test_ui_input -v"""
import sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import citinetai_ui as ui  # noqa: E402

try:
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from prompt_toolkit.document import Document
    from prompt_toolkit.history import InMemoryHistory, FileHistory
    HAVE = True
except ImportError:
    HAVE = False


def read(keys, grab=lambda: None, history=None, reader=None):
    """Feed `keys` to a fresh fancy reader and return (reader, result)."""
    with create_pipe_input() as inp:
        inp.send_text(keys)
        r = reader or ui.InputReader(grab, fancy=True, input=inp, output=DummyOutput(), history=history or InMemoryHistory())
        return r, r.read(">> ")


class PlainReader(unittest.TestCase):
    def test_plain_uses_input_and_never_attaches(self):
        r = ui.InputReader(lambda: "x.png", fancy=False)
        self.assertIsNone(r.session)
        with mock.patch("builtins.input", return_value="  hello  "):
            self.assertEqual(r.read(">> "), ("hello", []))

    def test_plain_eof_propagates(self):
        r = ui.InputReader(lambda: None, fancy=False)
        with mock.patch("builtins.input", side_effect=EOFError):
            with self.assertRaises(EOFError):
                r.read(">> ")


@unittest.skipUnless(HAVE, "prompt_toolkit not installed")
class FancyReader(unittest.TestCase):
    def test_enter_submits(self):
        self.assertEqual(read("hello world\r")[1], ("hello world", []))

    def test_alt_enter_and_ctrl_j_make_new_lines(self):
        self.assertEqual(read("line1\x1b\rline2\nline3\r")[1][0], "line1\nline2\nline3")

    def test_alt_v_attaches_clipboard_image(self):
        _, (text, att) = read("\x1bvwhat error?\r", grab=lambda: r"C:\tmp\shot.png")
        self.assertEqual((text, att), ("what error?", [r"C:\tmp\shot.png"]))

    def test_ctrl_v_attaches_and_attachments_clear_after_read(self):
        r, (text, att) = read("\x16\r", grab=lambda: "a.png")
        self.assertEqual((text, att), ("", ["a.png"]))
        self.assertEqual(r.attachments, [])

    def test_alt_v_with_no_image_attaches_nothing(self):
        self.assertEqual(read("\x1bvhi\r", grab=lambda: None)[1], ("hi", []))

    def test_alt_x_removes_attachments(self):
        self.assertEqual(read("\x1bv\x1bxhi\r", grab=lambda: "a.png")[1], ("hi", []))

    def test_two_images(self):
        self.assertEqual(read("\x1bv\x1bv\r", grab=lambda: "a.png")[1][1], ["a.png", "a.png"])

    def test_ctrl_d_quits_and_ctrl_c_cancels(self):
        with self.assertRaises(EOFError):
            read("\x04")
        with self.assertRaises(KeyboardInterrupt):
            read("\x03")

    def test_toolbar_reflects_attachments(self):
        with create_pipe_input() as inp:
            r = ui.InputReader(lambda: None, fancy=True, input=inp, output=DummyOutput(), history=InMemoryHistory())
            self.assertIn("Alt+V", r._toolbar())
            r.attachments.append("a.png")
            self.assertIn("1 image attached", r._toolbar())
            r.attachments.append("b.png")
            self.assertIn("2 images attached", r._toolbar())

    def test_history_persists_across_sessions(self):
        hist = str(Path(tempfile.mkdtemp()) / "hist")
        read("first message\r", history=FileHistory(hist))
        # prompt_toolkit loads history in the background, so a human-speed Up arrow (not an instant one) recalls it
        with create_pipe_input() as inp:
            r = ui.InputReader(lambda: None, fancy=True, input=inp, output=DummyOutput(), history=FileHistory(hist))
            threading.Timer(0.5, lambda: inp.send_text("\x1b[A\r")).start()
            text, _ = r.read(">> ")
        self.assertEqual(text, "first message")

    def test_slash_completion(self):
        c = ui._SlashCompleter()
        names = lambda t: [x.text for x in c.get_completions(Document(t), None)]
        self.assertEqual(names("/"), ["/paste", "/browse"])
        self.assertEqual(names("/pa"), ["/paste"])
        self.assertEqual(names("/BR"), ["/browse"])
        self.assertEqual(names("hello"), [])
        self.assertEqual(names("/browse http"), [])   # only the command word completes
        self.assertEqual(names("/paste\nmore"), [])

    def test_multiline_paste_is_one_message(self):
        # bracketed paste of two lines must not submit at the first newline
        self.assertEqual(read("\x1b[200~one\ntwo\x1b[201~\r")[1][0], "one\ntwo")


@unittest.skipUnless(HAVE, "prompt_toolkit not installed")
class WithPlaywrightRunning(unittest.TestCase):
    """Regression: after the first /browse, Playwright's sync API leaves an asyncio loop running in the main thread.
    The prompt must still work (it crashed with 'asyncio.run() cannot be called from a running event loop')."""

    def test_prompt_works_while_playwright_is_running(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")
        pw = sync_playwright().start()
        try:
            self.assertEqual(read("still works\r")[1], ("still works", []))
            with self.assertRaises(EOFError):
                read("\x04")
            with self.assertRaises(KeyboardInterrupt):
                read("\x03")
        finally:
            pw.stop()


class RunChatIntegration(unittest.TestCase):
    """run_chat turns images attached at the prompt into a message the agent can act on."""

    def _chat(self, script):
        sys.argv = ["citinetai"]
        import citinetai as c
        sent = []
        it = iter(script)

        class FakeReader:
            def __init__(self, grab): pass
            def read(self, prompt=">> "):
                try:
                    v = next(it)
                except StopIteration:
                    raise EOFError
                if isinstance(v, BaseException):
                    raise v
                return v

        def fake_model(messages, tools=None):
            sent.append(messages[-1]["content"])
            return {"role": "assistant", "content": "ok"}

        with mock.patch.object(c.ui, "InputReader", FakeReader), mock.patch.object(c, "call_model", fake_model),                 mock.patch.object(c, "print_backend_banner"):
            c.run_chat()
        return sent

    def test_attached_image_becomes_message(self):
        sent = self._chat([("what error?", ["C:/t/shot.png"])])
        self.assertEqual(len(sent), 1)
        self.assertIn("saved at C:/t/shot.png", sent[0])
        self.assertTrue(sent[0].endswith("what error?"))

    def test_image_only_gets_default_question(self):
        self.assertTrue(self._chat([("", ["a.png"])])[0].endswith("Describe this image."))

    def test_two_images_two_notes(self):
        self.assertEqual(self._chat([("compare", ["a.png", "b.png"])])[0].count("[I pasted an image"), 2)

    def test_ctrl_c_cancels_line_and_chat_continues(self):
        self.assertEqual(self._chat([KeyboardInterrupt(), ("hello", [])]), ["hello"])

    def test_empty_line_is_ignored(self):
        self.assertEqual(self._chat([("", []), ("hi", [])]), ["hi"])


if __name__ == "__main__":
    unittest.main()

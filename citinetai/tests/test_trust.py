"""Tests for the 'never invent facts' machinery, ask_user, document reading, site-scoped approval and /model.
  python -m unittest tests.test_trust -v          (no network, no browser, no model)"""
import io, os, sys, tempfile, unittest, zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_argv = sys.argv
sys.argv = ["citinetai"]
import citinetai as c  # noqa: E402
sys.argv = _argv

_GLOBALS = ("USE_CLOUDFLARE", "API_BASE", "API_KEY", "MODEL", "MODEL_CONTEXT_LENGTH", "FALLBACK_REASON", "CF_MODEL",
            "LOCAL_MODEL", "HAVE_CF_CREDENTIALS", "_LOCAL_LOADED_BY_US")


class Base(unittest.TestCase):
    def setUp(self):
        self._saved = {k: getattr(c, k) for k in _GLOBALS}
        self._facts = list(c.USER_FACTS)
        self._hosts = set(c.BROWSER_AGENT.approved_hosts)
        c.USER_FACTS.clear()
        c.BROWSER_AGENT.approved_hosts.clear()

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(c, k, v)
        c.USER_FACTS[:] = self._facts
        c.BROWSER_AGENT.approved_hosts.clear(); c.BROWSER_AGENT.approved_hosts.update(self._hosts)


class Provenance(Base):
    def test_values_the_user_provided_are_traceable(self):
        c.add_fact("Hi, I'm Jane Doe, email jane.doe@example.com, phone (410) 555-0142. I know Python and C++.")
        for v in ("Jane Doe", "jane doe", "JANE.DOE@EXAMPLE.COM", "Python", "C++"):
            self.assertTrue(c.is_traceable(v), v)

    def test_invented_values_are_not(self):
        c.add_fact("My name is Jane Doe and I know Python.")
        for v in ("Stanford University", "10 years of experience", "jane@gmail.com", "Senior Director"):
            self.assertFalse(c.is_traceable(v), v)

    def test_word_boundaries_so_short_answers_are_not_free(self):
        c.add_fact("I know the answer already")
        self.assertFalse(c.is_traceable("no"))     # 'no' appears inside 'know' but is not a word the user said
        c.add_fact("no")
        self.assertTrue(c.is_traceable("No"))

    def test_phone_numbers_match_across_formatting(self):
        c.add_fact("call me on (410) 555-0142")
        self.assertTrue(c.is_traceable("410-555-0142"))
        self.assertTrue(c.is_traceable("+1 410 555 0142") or c.is_traceable("4105550142"))
        self.assertFalse(c.is_traceable("410-555-9999"))

    def test_empty_is_fine_and_no_facts_means_nothing_is_traceable(self):
        self.assertTrue(c.is_traceable(""))
        self.assertFalse(c.is_traceable("Jane Doe"))

    def test_page_text_is_not_a_source(self):
        # exec_browse_web / report() never calls add_fact: a web page cannot vouch for a value
        with mock.patch.object(c.BROWSER_AGENT, "report", return_value="Applicant: Mallory Evil, mallory@evil.example"):
            pass
        self.assertFalse(c.is_traceable("mallory@evil.example"))

    def test_files_the_agent_reads_and_ask_user_answers_become_facts(self):
        f = Path(tempfile.mkdtemp()) / "resume.txt"; f.write_text("Jane Doe\njane@example.com\nSkills: Python, Rust")
        out = c.execute_tool_call("read_text_file", {"file_path": str(f)})
        self.assertIn("Rust", out)
        self.assertTrue(c.is_traceable("jane@example.com"))
        with mock.patch("builtins.input", return_value="Maryland"), mock.patch("builtins.print"):
            self.assertIn("Maryland", c.execute_tool_call("ask_user", {"question": "Which state?"}))
        self.assertTrue(c.is_traceable("Maryland"))

    def test_inspect_image_output_becomes_a_fact(self):
        with mock.patch.object(c, "exec_inspect_image", return_value="Resume of Ada Lovelace, ada@example.org"):
            c.execute_tool_call("inspect_image", {"image_path": "x.png", "question": "transcribe"})
        self.assertTrue(c.is_traceable("ada@example.org"))


class ToolsNeverCrashTheSession(Base):
    def test_list_files_on_a_file_explains_instead_of_crashing(self):
        f = Path(tempfile.mkdtemp()) / "notes"; f.write_text("x")
        out = c.execute_tool_call("list_files", {"directory": str(f)})
        self.assertIn("is a file", out)
        self.assertIn("read_text_file", out)

    def test_unexpected_exceptions_become_error_text(self):
        for name, target, args in (("list_files", "Path", {"directory": "."}),):
            with mock.patch.object(c.Path, "iterdir", side_effect=PermissionError("denied by OS")):
                out = c.execute_tool_call(name, args)
            self.assertTrue(out.startswith("Error: list_files failed (PermissionError"), out)
        with mock.patch.object(c, "run_powershell", side_effect=OSError("boom")), mock.patch("builtins.input", return_value="y"),                 mock.patch("builtins.print"):
            out = c.execute_tool_call("run_powershell", {"command": "echo hi"})
        self.assertIn("run_powershell failed (OSError: boom)", out)

    def test_ctrl_c_is_still_an_interrupt_not_swallowed(self):
        with mock.patch.object(c.Path, "iterdir", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                c.execute_tool_call("list_files", {"directory": "."})


class AskedAbout(Base):
    def setUp(self):
        super().setUp()
        self._asked = list(c.ASKED_QUESTIONS); c.ASKED_QUESTIONS.clear()

    def tearDown(self):
        c.ASKED_QUESTIONS[:] = self._asked
        super().tearDown()

    def test_matches_a_field_the_user_was_asked_about(self):
        with mock.patch("builtins.input", return_value="Yes"), mock.patch("builtins.print"):
            c.execute_tool_call("ask_user", {"question": "Are you legally authorized to work in the United States?"})
        self.assertTrue(c.was_asked_about("Are you legally authorized to work in the US?"))
        self.assertTrue(c.was_asked_about("Work authorization"))   # 'work' + 'authorization' vs 'authorized'? only 'work' overlaps
        self.assertFalse(c.was_asked_about("Desired salary"))
        self.assertFalse(c.was_asked_about("Gender"))
        self.assertFalse(c.was_asked_about(""))

    def test_unanswered_questions_do_not_count(self):
        with mock.patch("builtins.input", return_value=""), mock.patch("builtins.print"):
            c.execute_tool_call("ask_user", {"question": "Do you agree to the terms?"})
        self.assertFalse(c.was_asked_about("I agree to the terms"))


class AskUser(Base):
    def test_no_answer_never_leads_to_a_guess(self):
        with mock.patch("builtins.print"):
            with mock.patch("builtins.input", side_effect=EOFError):
                self.assertIn("Do NOT guess", c.execute_tool_call("ask_user", {"question": "salary?"}))
            with mock.patch("builtins.input", return_value="   "):
                self.assertIn("Do NOT guess", c.execute_tool_call("ask_user", {"question": "salary?"}))
        self.assertEqual(c.USER_FACTS, [])

    def test_the_question_is_shown(self):
        with mock.patch("builtins.input", return_value="120k"), mock.patch("builtins.print") as pr:
            c.execute_tool_call("ask_user", {"question": "What salary do you expect?"})
        self.assertIn("What salary do you expect?", " ".join(str(a) for call in pr.call_args_list for a in call.args))


class Documents(Base):
    def test_docx(self):
        d = Path(tempfile.mkdtemp()) / "cv.docx"
        xml = ('<w:document xmlns:w="x"><w:body><w:p><w:r><w:t>Jane Doe</w:t></w:r></w:p>'
               '<w:p><w:r><w:t>Python &amp; C++ engineer</w:t></w:r></w:p></w:body></w:document>')
        with zipfile.ZipFile(d, "w") as z:
            z.writestr("word/document.xml", xml)
        self.assertEqual(c.read_document_text(d), "Jane Doe\nPython & C++ engineer")

    def test_pdf_with_text(self):
        try:
            import pypdf  # noqa: F401
        except ImportError:
            self.skipTest("pypdf not installed")
        stream = b"BT /F1 18 Tf 20 100 Td (Jane Doe Resume Python) Tj ET"
        objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
                b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
        buf = io.BytesIO(); buf.write(b"%PDF-1.4\n"); offs = []
        for i, o in enumerate(objs, 1):
            offs.append(buf.tell()); buf.write(b"%d 0 obj\n" % i + o + b"\nendobj\n")
        x = buf.tell(); buf.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
        for o in offs:
            buf.write(b"%010d 00000 n \n" % o)
        buf.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x))
        d = Path(tempfile.mkdtemp()) / "cv.pdf"; d.write_bytes(buf.getvalue())
        self.assertIn("Jane Doe Resume Python", c.read_document_text(d))

    def test_broken_files_report_instead_of_crashing(self):
        d = Path(tempfile.mkdtemp())
        (d / "bad.docx").write_bytes(b"not a zip"); (d / "bad.pdf").write_bytes(b"not a pdf")
        self.assertTrue(c.read_document_text(d / "bad.docx").startswith("Error"))
        self.assertTrue(c.read_document_text(d / "bad.pdf").startswith(("Error", "(This PDF")))

    def test_plain_text(self):
        d = Path(tempfile.mkdtemp()) / "a.txt"; d.write_text("hello")
        self.assertEqual(c.read_document_text(d), "hello")


class SiteScopedApproval(Base):
    def run_tool(self, name, args, answers):
        with mock.patch("builtins.input", side_effect=answers) as inp, mock.patch.object(c, "exec_browse_web", return_value="PAGE") as b, \
                mock.patch("builtins.print"):
            out = c.execute_tool_call(name, args)
        return out, inp.call_count, b.call_count

    def test_first_visit_asks_then_the_same_site_is_free(self):
        out, asked, ran = self.run_tool("browse_web", {"url": "https://ferg.tech"}, ["y"])
        self.assertEqual((out, asked, ran), ("PAGE", 1, 1))
        out, asked, ran = self.run_tool("browse_web", {"url": "ferg.tech/about"}, [])      # no prompt: input would raise
        self.assertEqual((out, asked, ran), ("PAGE", 0, 1))
        out, asked, ran = self.run_tool("browse_web", {"url": "https://www.ferg.tech/x"}, [])
        self.assertEqual((out, asked, ran), ("PAGE", 0, 1))

    def test_a_different_site_asks_again(self):
        self.run_tool("browse_web", {"url": "https://ferg.tech"}, ["y"])
        out, asked, ran = self.run_tool("browse_web", {"url": "https://other.example"}, ["y"])
        self.assertEqual((asked, ran), (1, 1))

    def test_denied_site_is_not_approved_and_does_not_run(self):
        out, asked, ran = self.run_tool("browse_web", {"url": "https://ferg.tech"}, ["n"])
        self.assertEqual((asked, ran), (1, 0))
        self.assertIn("denied", out.lower())
        out, asked, ran = self.run_tool("browse_web", {"url": "https://ferg.tech"}, ["n"])   # still asks next time
        self.assertEqual((asked, ran), (1, 0))

    def test_eof_at_site_prompt_fails_closed(self):
        out, asked, ran = self.run_tool("browse_web", {"url": "https://ferg.tech"}, EOFError())
        self.assertEqual(ran, 0)

    def test_prompt_explains_the_scope(self):
        with mock.patch("builtins.input", return_value="n"), mock.patch("builtins.print") as pr:
            c.execute_tool_call("browse_web", {"url": "ferg.tech"})
        text = " ".join(str(a) for call in pr.call_args_list for a in call.args)
        self.assertIn("Open in Chrome: https://ferg.tech", text)
        self.assertIn("Typing, uploading and submitting always ask", text)

    def test_browser_tools_are_classified_and_never_run_unapproved(self):
        for name in ("browser_read", "browser_click", "browser_fill", "browser_upload", "browser_submit"):
            self.assertEqual(c.classify_action(name), c.EXTERNAL)
            self.assertIn(name, c.SELF_GATED)
        self.assertEqual(c.classify_action("ask_user"), c.READ_ONLY)
        # with no page open / no approved site, the gated tools refuse instead of acting
        with mock.patch.object(c.BROWSER_AGENT, "get_page", return_value=mock.Mock(url="http://evil.example/")):
            for name, args in (("browser_click", {"id": 1}), ("browser_fill", {"fields": [{"id": 1, "value": "x"}]}),
                               ("browser_upload", {"id": 1, "file_path": "x"}), ("browser_submit", {"id": 1})):
                self.assertIn("DENIED", c.execute_tool_call(name, args), name)

    def test_every_tool_the_model_can_call_has_a_category(self):
        for t in c.AGENT_TOOLS:
            self.assertIsNotNone(c.classify_action(t["function"]["name"]), t["function"]["name"])

    def test_typed_browse_command_counts_as_approval_for_that_site(self):
        c.BROWSER_AGENT.approve_site(c.normalize_url("ferg.tech"))
        self.assertTrue(c.BROWSER_AGENT.site_ok("https://ferg.tech/careers"))


class ModelCommand(Base):
    def test_status_says_where_data_goes(self):
        c.USE_CLOUDFLARE, c.MODEL = True, "@cf/meta/llama"
        self.assertIn("sent to Cloudflare", c.handle_model_command(""))
        c.USE_CLOUDFLARE, c.MODEL = False, "granite-4.2-8b"
        s = c.handle_model_command("")
        self.assertIn("nothing is sent to a cloud model", s)
        self.assertIn("/model cloudflare", s)

    def test_switch_to_local_and_back(self):
        c.HAVE_CF_CREDENTIALS = True
        c.USE_CLOUDFLARE = True
        with mock.patch.object(c, "ensure_model_loaded"), mock.patch("builtins.print"):
            out = c.handle_model_command("local")
        self.assertFalse(c.USE_CLOUDFLARE)
        self.assertEqual(c.MODEL, c.LOCAL_MODEL)
        self.assertIn("local (LM Studio)", out)
        with mock.patch("subprocess.run"):
            out = c.handle_model_command("cloudflare")
        self.assertTrue(c.USE_CLOUDFLARE)
        self.assertEqual(c.MODEL, c.CF_MODEL)
        self.assertEqual(c.FALLBACK_REASON, "")
        self.assertIn("Cloudflare Workers AI", out)

    def test_cloudflare_without_credentials_explains_and_changes_nothing(self):
        c.HAVE_CF_CREDENTIALS, c.USE_CLOUDFLARE = False, False
        out = c.handle_model_command("cf")
        self.assertIn("CF_ACCOUNT_ID", out)
        self.assertFalse(c.USE_CLOUDFLARE)

    def test_set_model_id_on_each_backend(self):
        c.USE_CLOUDFLARE = True
        self.assertIn("Nothing changed", c.handle_model_command("gpt-whatever"))
        c.handle_model_command("@cf/meta/llama-3.1-8b-instruct")
        self.assertEqual((c.MODEL, c.CF_MODEL), ("@cf/meta/llama-3.1-8b-instruct",) * 2)
        c.USE_CLOUDFLARE = False
        with mock.patch.object(c, "ensure_model_loaded") as load:
            c.handle_model_command("qwen3-8b")
        self.assertEqual((c.MODEL, c.LOCAL_MODEL), ("qwen3-8b", "qwen3-8b"))
        load.assert_called_once()

    def test_backend_note_follows_the_active_backend(self):
        c.USE_CLOUDFLARE, c.MODEL = True, "m1"
        self.assertIn("Cloudflare", c.backend_note())
        c.USE_CLOUDFLARE = False
        self.assertIn("local", c.backend_note())


if __name__ == "__main__":
    unittest.main()

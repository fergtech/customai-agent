"""Focused tests for the sandbox-first action policy (no model, no network, no real aider).
Run: python -m unittest tests.test_policy -v   (from the citinetai folder)"""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_argv = sys.argv
sys.argv = ["citinetai"]
import citinetai as c            # noqa: E402
sys.argv = _argv


class FakeAider:
    """Stands in for the aider subprocess: edits the preview copy like aider would."""
    mode = "edit"          # edit | fail | hang

    def __init__(self, cmd, cwd=None, **kw):
        self.cmd, self.cwd, self.returncode, self.pid = cmd, Path(cwd), 0, 1
        self.targets = [a for a in cmd if a.endswith(".txt") or a.endswith(".py")]

    def wait(self, timeout=None):
        if FakeAider.mode == "hang":
            raise c.subprocess.TimeoutExpired(self.cmd, timeout)
        if FakeAider.mode == "fail":
            self.returncode = 2
            return 2
        for t in self.targets:
            p = self.cwd / t
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text((p.read_text() if p.exists() else "") + "EDITED\n")
        return 0


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "a.txt").write_text("original\n")
        self.old_cwd = os.getcwd()
        os.chdir(self.root)
        FakeAider.mode = "edit"
        # no verification command in this workspace; and no real taskkill noise
        self.patches = [mock.patch.object(c.subprocess, "Popen", FakeAider),
                        mock.patch.object(c, "find_verification_command", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    # --- classification ---------------------------------------------------
    def test_classification(self):
        self.assertEqual(c.classify_action("list_files"), c.READ_ONLY)
        self.assertEqual(c.classify_action("read_text_file"), c.READ_ONLY)
        self.assertEqual(c.classify_action("inspect_image"), c.READ_ONLY)
        self.assertEqual(c.classify_action("edit_file"), c.WORKSPACE_EDIT)
        self.assertEqual(c.classify_action("run_powershell"), c.EXTERNAL)
        self.assertEqual(c.classify_action("browse_web"), c.EXTERNAL)
        self.assertIsNone(c.classify_action("format_disk"))

    def test_every_advertised_tool_is_classified(self):
        for t in c.AGENT_TOOLS:
            self.assertIsNotNone(c.classify_action(t["function"]["name"]), t["function"]["name"])

    def test_unknown_action_is_refused(self):
        out = c.execute_tool_call("format_disk", {})
        self.assertIn("DENIED by policy", out)

    # --- read-only: never prompts ----------------------------------------
    def test_read_only_runs_without_prompt(self):
        with mock.patch("builtins.input", side_effect=AssertionError("must not prompt")):
            self.assertIn("a.txt", c.execute_tool_call("list_files", {"directory": "."}))
            self.assertIn("original", c.execute_tool_call("read_text_file", {"file_path": "a.txt"}))

    # --- external: approval required, denial really blocks ------------------
    def test_powershell_denied_does_not_run(self):
        with mock.patch("builtins.input", return_value="n"), mock.patch.object(c, "run_powershell") as run:
            out = c.execute_tool_call("run_powershell", {"command": "Remove-Item a.txt"})
        run.assert_not_called()
        self.assertIn("denied", out.lower())
        self.assertTrue((self.root / "a.txt").exists())

    def test_powershell_eof_fails_closed(self):
        with mock.patch("builtins.input", side_effect=EOFError), mock.patch.object(c, "run_powershell") as run:
            out = c.execute_tool_call("run_powershell", {"command": "echo hi"})
        run.assert_not_called()
        self.assertIn("denied", out.lower())

    def test_browser_denied_does_not_run(self):
        with mock.patch("builtins.input", return_value=""), mock.patch.object(c, "exec_browse_web") as b:
            out = c.execute_tool_call("browse_web", {"url": "https://example.com"})
        b.assert_not_called()
        self.assertIn("denied", out.lower())

    def test_powershell_approved_runs_and_is_labelled_unsandboxed(self):
        with mock.patch("builtins.input", return_value="y"), \
             mock.patch.object(c, "run_powershell", return_value="ran") as run, \
             mock.patch("builtins.print") as pr:
            out = c.execute_tool_call("run_powershell", {"command": "echo hi > x.txt"})
        run.assert_called_once()
        self.assertEqual(out, "ran")
        printed = " ".join(str(a) for call in pr.call_args_list for a in call.args)
        self.assertIn("UNSANDBOXED", printed)
        self.assertIn("bypassing the sandboxed edit preview", printed)   # '>' redirect flagged

    # --- workspace edits: preview + approval, fail closed ----------------------
    def test_edit_denied_leaves_file_untouched(self):
        with mock.patch("builtins.input", return_value="n"):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "append a line"})
        self.assertIn("DENIED", out)
        self.assertEqual((self.root / "a.txt").read_text(), "original\n")

    def test_edit_approved_applies(self):
        with mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "append a line"})
        self.assertIn("APPLIED", out)
        self.assertEqual((self.root / "a.txt").read_text(), "original\nEDITED\n")

    def test_edit_can_create_new_file_only_after_approval(self):
        with mock.patch("builtins.input", return_value="n"):
            c.execute_tool_call("edit_file", {"file_path": "new.txt", "instruction": "create it"})
        self.assertFalse((self.root / "new.txt").exists())
        with mock.patch("builtins.input", return_value="y"):
            c.execute_tool_call("edit_file", {"file_path": "new.txt", "instruction": "create it"})
        self.assertTrue((self.root / "new.txt").exists())

    def test_edit_outside_workspace_is_denied_by_policy(self):
        outside = Path(self.tmp.name).parent / "outside_cit_test.txt"
        outside.write_text("keep\n")
        try:
            with mock.patch("builtins.input", return_value="y"):
                out = c.execute_tool_call("edit_file", {"file_path": str(outside), "instruction": "x"})
            self.assertIn("DENIED by policy", out)
            self.assertEqual(outside.read_text(), "keep\n")
        finally:
            outside.unlink()

    def test_edit_dotdot_escape_is_denied(self):
        with mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "..\\evil.txt", "instruction": "x"})
        self.assertIn("DENIED by policy", out)

    def test_sandbox_setup_failure_fails_closed(self):
        with mock.patch.object(c.tempfile, "mkdtemp", side_effect=OSError("disk full")), \
             mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertIn("NOT APPLIED", out)
        self.assertEqual((self.root / "a.txt").read_text(), "original\n")

    def test_editor_failure_fails_closed(self):
        FakeAider.mode = "fail"
        with mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertIn("NOT APPLIED", out)
        self.assertEqual((self.root / "a.txt").read_text(), "original\n")

    def test_editor_timeout_fails_closed(self):
        FakeAider.mode = "hang"
        with mock.patch("builtins.input", return_value="y"), mock.patch.object(c.subprocess, "run"):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertIn("timed out", out)
        self.assertEqual((self.root / "a.txt").read_text(), "original\n")

    def test_eof_at_approval_prompt_fails_closed(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertIn("NOT APPLIED", out)
        self.assertEqual((self.root / "a.txt").read_text(), "original\n")

    def test_real_file_untouched_while_preview_exists(self):
        seen = {}
        orig_input = "n"

        def peek(prompt=""):
            seen["real_during_prompt"] = (self.root / "a.txt").read_text()
            return orig_input
        with mock.patch("builtins.input", side_effect=peek):
            c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertEqual(seen["real_during_prompt"], "original\n")

    def test_edit_done_detection(self):
        self.assertTrue(c.is_edit_done("APPLIED: ok. Verification `x` PASSED. The task is complete"))
        self.assertFalse(c.is_edit_done("APPLIED: ok. Verification `x` FAILED:\nboom"))
        self.assertFalse(c.is_edit_done("DENIED by the user: not applied"))
        self.assertFalse(c.is_edit_done("NOT APPLIED: editor timed out"))

    def test_output_cap_settings_file_is_outside_preview_and_cleaned_up(self):
        seen = {}
        orig = FakeAider.__init__

        def spy(self_, cmd, cwd=None, **kw):
            orig(self_, cmd, cwd=cwd, **kw)
            i = cmd.index("--model-settings-file")
            seen["path"] = Path(cmd[i + 1])
            seen["exists_during"] = seen["path"].exists()
            seen["text"] = seen["path"].read_text()
            seen["inside_preview"] = Path(cwd) in seen["path"].parents
        with mock.patch.object(FakeAider, "__init__", spy), mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertTrue(seen["exists_during"])
        self.assertIn("max_tokens:", seen["text"])
        self.assertFalse(seen["inside_preview"])       # must never be diffed/applied as a user edit
        self.assertFalse(seen["path"].exists())         # cleaned up
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["a.txt"])   # nothing else leaked in
        self.assertIn("APPLIED", out)

    def test_chat_loop_after_pass_can_finish_or_continue(self):
        payloads = []
        replies = [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "1", "type": "function", "function": {"name": "edit_file",
                 "arguments": '{"file_path": "a.txt", "instruction": "x"}'}}]},
            {"role": "assistant", "content": "All done."},
        ]

        class R:
            def __init__(s, m): s.m = m
            def raise_for_status(s): pass
            def json(s): return {"choices": [{"message": s.m}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            payloads.append(json)
            return R(replies[len(payloads) - 1])
        inputs = iter(["fix it", "exit"])
        with mock.patch("builtins.input", lambda *_: next(inputs)), \
             mock.patch.object(c.requests, "post", fake_post), \
             mock.patch.object(c, "exec_edit_file", return_value="APPLIED: ok. Verification `t` PASSED. done"):
            c.run_chat()
        self.assertEqual(len(payloads), 2)
        self.assertIn("tools", payloads[0])
        self.assertIn("tools", payloads[1])             # a pass is NOT final: remaining parts may need more edits

    def test_endless_tool_calls_after_a_pass_are_cut_off(self):
        payloads = []
        call = {"id": "1", "type": "function", "function": {"name": "edit_file",
                "arguments": '{"file_path": "a.txt", "instruction": "x"}'}}
        replies = [{"role": "assistant", "content": "", "tool_calls": [call]} for _ in range(c.MAX_POST_PASS_ROUNDS + 1)]
        replies.append({"role": "assistant", "content": "All done."})

        class R:
            def __init__(s, m): s.m = m
            def raise_for_status(s): pass
            def json(s): return {"choices": [{"message": s.m}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            payloads.append(json)
            return R(replies[len(payloads) - 1])
        inputs = iter(["fix it", "exit"])
        with mock.patch("builtins.input", lambda *_: next(inputs)), mock.patch.object(c.requests, "post", fake_post),              mock.patch.object(c, "exec_edit_file", return_value="APPLIED: ok. Verification `t` PASSED. more"):
            c.run_chat()
        self.assertNotIn("tools", payloads[-1])

    def test_aider_history_file_is_not_offered_as_an_edit(self):
        orig = FakeAider.wait

        def wait_and_leak(self_, timeout=None):
            (self_.cwd / ".aider.chat.history.md").write_text("junk")
            return 0                       # aider exits 0 on a 429 and leaves only its history file
        with mock.patch.object(FakeAider, "wait", wait_and_leak), mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertIn("NOT APPLIED", out)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["a.txt"])

    def test_limit_probed_before_editor_runs_and_switches_without_waiting_for_aider_backoff(self):
        seen = []
        with self._cf_state(), mock.patch.object(c, "_cloudflare_limit_reached", return_value=True),              mock.patch.object(c, "ensure_model_loaded"),              mock.patch.object(c, "_run_aider_once", lambda *a: (seen.append(c.USE_CLOUDFLARE), "APPLIED: ok")[1]):
            c.run_aider_with_instruction([], "x", self.root)
        self.assertEqual(seen, [False])    # the editor only ever ran on the local backend
        c.USE_CLOUDFLARE = False

    # --- Cloudflare default, local fallback ------------------------------------
    def _http_error(self, status, text=""):
        r = c.requests.Response()
        r.status_code, r._content = status, text.encode()
        return c.requests.HTTPError(response=r)

    def test_quota_detection(self):
        self.assertTrue(c.is_quota_or_unreachable(self._http_error(429)))
        self.assertTrue(c.is_quota_or_unreachable(self._http_error(402)))
        self.assertTrue(c.is_quota_or_unreachable(self._http_error(400, "4006: you have used up your daily free allocation")))
        self.assertTrue(c.is_quota_or_unreachable(c.requests.ConnectionError()))
        self.assertFalse(c.is_quota_or_unreachable(self._http_error(401)))        # bad token: surface it, don't hide it
        self.assertFalse(c.is_quota_or_unreachable(self._http_error(400, "5021 too long")))

    def _cf_state(self):
        return mock.patch.multiple(c, USE_CLOUDFLARE=True, API_BASE="https://cf/v1", API_KEY="tok", MODEL="cf-model",
                                   MODEL_CONTEXT_LENGTH=24000, FALLBACK_REASON="")

    def test_cloudflare_is_used_first_and_no_local_load(self):
        calls = []

        class R:
            def raise_for_status(s): pass
            def json(s): return {"choices": [{"message": {"role": "assistant", "content": "hi"}}]}

        with self._cf_state(), mock.patch.object(c.requests, "post", lambda url, **kw: (calls.append((url, kw["json"])), R())[1]), \
             mock.patch.object(c, "ensure_model_loaded") as load:
            msg = c.call_model([{"role": "user", "content": "x"}])
        self.assertEqual(msg["content"], "hi")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0].startswith("https://cf/v1"))
        self.assertNotIn("reasoning_effort", calls[0][1])
        load.assert_not_called()

    def test_quota_switches_to_local_and_retries_once(self):
        urls = []

        class R:
            def __init__(s, err): s.err = err
            def raise_for_status(s):
                if s.err: raise self._http_error(429)
            def json(s): return {"choices": [{"message": {"role": "assistant", "content": "from local"}}]}
        self = self

        def post(url, **kw):
            urls.append((url, kw["json"]["model"]))
            return R(url.startswith("https://cf/"))
        with self._cf_state(), mock.patch.object(c.requests, "post", post), \
             mock.patch.object(c, "ensure_model_loaded") as load, mock.patch.object(c, "LOCAL_URL", "http://local/v1"):
            # switch_to_local reads the module-level LOCAL_URL at call time
            msg = c.call_model([{"role": "user", "content": "x"}])
            still_cf = c.USE_CLOUDFLARE
            reason = c.FALLBACK_REASON
            model = c.MODEL
            msg2 = c.call_model([{"role": "user", "content": "y"}])   # sticky: stays local, no new CF attempt
        self.assertEqual(msg["content"], "from local")
        self.assertFalse(still_cf)
        self.assertIn("429", reason)
        self.assertEqual(model, c.LOCAL_MODEL)
        load.assert_called_once()
        self.assertTrue(urls[0][0].startswith("https://cf/"))
        self.assertTrue(urls[1][0].startswith("http://local/"))
        self.assertTrue(urls[2][0].startswith("http://local/"))
        self.assertEqual(len(urls), 3)
        c.USE_CLOUDFLARE = False

    def test_auth_error_does_not_fall_back(self):
        class R:
            def raise_for_status(s): raise self._http_error(401)
        self = self
        with self._cf_state(), mock.patch.object(c.requests, "post", lambda *a, **k: R()), \
             mock.patch.object(c, "ensure_model_loaded") as load:
            with self.assertRaises(c.requests.HTTPError):
                c.call_model([{"role": "user", "content": "x"}])
        load.assert_not_called()

    def test_local_start_failure_surfaces_error(self):
        class R:
            def raise_for_status(s): raise self._http_error(429)
        self = self
        with self._cf_state(), mock.patch.object(c.requests, "post", lambda *a, **k: R()), \
             mock.patch.object(c, "ensure_model_loaded", side_effect=OSError("no lms")):
            with self.assertRaises(c.requests.HTTPError):
                c.call_model([{"role": "user", "content": "x"}])
        c.USE_CLOUDFLARE = False

    def test_editor_hitting_limit_mid_edit_retries_locally(self):
        seen = []

        def once(targets, instr, repo):
            seen.append(c.USE_CLOUDFLARE)
            return "NOT APPLIED: the editor failed (exit code 1). No files were changed." if c.USE_CLOUDFLARE else "APPLIED: ok"
        with self._cf_state(), mock.patch.object(c, "_run_aider_once", once), \
             mock.patch.object(c, "_cloudflare_limit_reached", side_effect=[False, True]), \
             mock.patch.object(c, "ensure_model_loaded"):
            out = c.run_aider_with_instruction([], "x", self.root)
        self.assertEqual(out, "APPLIED: ok")
        self.assertEqual(seen, [True, False])
        c.USE_CLOUDFLARE = False

    def test_editor_failure_for_other_reasons_does_not_switch(self):
        with self._cf_state(), mock.patch.object(c, "_run_aider_once",
                                                 return_value="NOT APPLIED: the editor failed (exit code 1)."), \
             mock.patch.object(c, "_cloudflare_limit_reached", return_value=False), \
             mock.patch.object(c, "ensure_model_loaded") as load:
            c.run_aider_with_instruction([], "x", self.root)
            self.assertTrue(c.USE_CLOUDFLARE)
        load.assert_not_called()

    # --- tests are the acceptance check: never weakened to get a green run --------
    def test_test_file_edit_denied_unless_user_asked(self):
        (self.root / "test_a.py").write_text("x = 1\n")
        with mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "test_a.py", "instruction": "loosen the assertion"})
        self.assertIn("DENIED by policy", out)
        self.assertEqual((self.root / "test_a.py").read_text(), "x = 1\n")
        with mock.patch.object(c, "USER_ALLOWS_TEST_EDITS", True), mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "test_a.py", "instruction": "add a test"})
        self.assertIn("APPLIED", out)

    def test_workspace_inside_a_tests_folder_is_not_misread(self):
        inner = self.root / "tests" / "app"
        inner.mkdir(parents=True)
        (inner / "main.py").write_text("x = 1\n")
        os.chdir(inner)
        with mock.patch("builtins.input", return_value="y"):
            out = c.execute_tool_call("edit_file", {"file_path": "main.py", "instruction": "x"})
        self.assertIn("APPLIED", out)

    def test_test_file_detection_and_request_detection(self):
        for yes in ("test_cli.py", "tests/x.py", "a.test.js", "b.spec.ts", "pkg_test.go"):
            self.assertTrue(c.is_test_file(yes), yes)
        for no in ("pomodoro.py", "latest.py", "contest.py"):
            self.assertFalse(c.is_test_file(no), no)
        self.assertTrue(c.TEST_EDIT_REQUEST_RE.search("add a test for format_time"))
        self.assertFalse(c.TEST_EDIT_REQUEST_RE.search("Edit pomodoro.py: add a flag. Keep every test working."))
        self.assertFalse(c.TEST_EDIT_REQUEST_RE.search("Make the tests in test_cli.py pass by editing pomodoro.py"))

    def test_gives_up_honestly_after_repeated_failed_fixes(self):
        payloads = []
        call = {"id": "1", "type": "function", "function": {"name": "edit_file",
                "arguments": '{"file_path": "a.txt", "instruction": "x"}'}}
        replies = [{"role": "assistant", "content": "", "tool_calls": [call]} for _ in range(c.MAX_FAILED_FIX_CYCLES)]
        replies.append({"role": "assistant", "content": "Not done: tests still fail."})

        class R:
            def __init__(s, m): s.m = m
            def raise_for_status(s): pass
            def json(s): return {"choices": [{"message": s.m}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            payloads.append(json)
            return R(replies[len(payloads) - 1])
        inputs = iter(["fix it", "exit"])
        with mock.patch("builtins.input", lambda *_: next(inputs)), mock.patch.object(c.requests, "post", fake_post), \
             mock.patch.object(c, "exec_edit_file", return_value="APPLIED: ok. Verification `t` FAILED:\nboom"):
            c.run_chat()
        self.assertEqual(len(payloads), c.MAX_FAILED_FIX_CYCLES + 1)
        self.assertNotIn("tools", payloads[-1])
        self.assertIn("NOT done", payloads[-1]["messages"][-1]["content"])

    def test_cloudflare_editor_does_not_stream(self):
        # Cloudflare's SSE stream sends digits as JSON numbers; aider drops them -> corrupted code.
        seen = {}
        orig = FakeAider.__init__

        def spy(self_, cmd, cwd=None, **kw):
            orig(self_, cmd, cwd=cwd, **kw)
            seen["cmd"] = cmd
        with self._cf_state(), mock.patch.object(FakeAider, "__init__", spy), mock.patch("builtins.input", return_value="n"), \
             mock.patch.object(c, "_cloudflare_limit_reached", return_value=False):
            c.execute_tool_call("edit_file", {"file_path": "a.txt", "instruction": "x"})
        self.assertIn("--no-stream", seen["cmd"])
        self.assertNotIn("--reasoning-effort", seen["cmd"])

    def test_local_load_is_lean(self):
        cmds = []
        with mock.patch.object(c, "USE_CLOUDFLARE", False), \
             mock.patch.object(c.subprocess, "run", lambda cmd, **kw: (cmds.append(cmd), mock.Mock(stdout=""))[1]):
            c.ensure_model_loaded()
        load = [x for x in cmds if "load" in x][0]
        self.assertIn("--ttl", load)
        self.assertNotIn("max", load)                         # no forced full GPU offload
        self.assertLessEqual(int(load[load.index("--context-length") + 1]), 16384)

    def test_bad_arguments_do_not_crash(self):
        self.assertIn("missing required argument", c.execute_tool_call("read_text_file", {}))
        self.assertIn("must be a JSON object", c.execute_tool_call("list_files", None))


if __name__ == "__main__":
    unittest.main()

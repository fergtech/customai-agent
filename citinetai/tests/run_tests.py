"""End-to-end tests for the `citinetai` command, run through cmd.exe exactly as a user would,
against a scripted mock model (no LM Studio needed). Usage: python tests/run_tests.py
Policy/sandbox unit tests live in tests/test_policy.py."""
import os, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
env = os.environ.copy()
env["PATH"] = f"{ROOT / 'tests' / 'fakebin'};{ROOT};" + env["PATH"]   # fake lms + citinetai.bat
for k in ("CF_ACCOUNT_ID", "CF_API_TOKEN"):
    env.pop(k, None)                                                    # force local backend
env["PYTHONIOENCODING"] = "utf-8"
env["CITINETAI_URL"] = "http://localhost:1235/v1"   # mock port (LM Studio owns 1234)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

work = Path(tempfile.mkdtemp(prefix="citinetai_t_"))
(work / "sample.txt").write_text("hello from sample\nline2\nline3\n")
(work / "code.py").write_text("def f():\n    return 1\n\nprint(f())\n")

(ROOT / "tests" / "requests.log").unlink(missing_ok=True)
srv = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_server.py"), str(work)])
time.sleep(1)

results = []


def run(name, cmd, stdin="", checks=(), cwd=work):
    p = subprocess.run("cmd /c " + cmd, input=stdin, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, cwd=cwd, timeout=120)
    out = p.stdout + p.stderr
    bad = [c for c in checks if c not in out]
    if "Traceback" in out:
        bad.append("(no Traceback)")
    results.append((name, not bad, bad, out))


NL = "\n"
try:
    run("bare: banner + exit", "citinetai", "exit" + NL, ["CitinetAI", "Backend:", "Safety:", "Goodbye"])
    run("bare: plain chat reply", "citinetai", "hi there" + NL + "exit" + NL, ["MOCK-CHAT: hi there", "Goodbye"])
    run("legacy subcommand: note + still chats", "citinetai explain-file x.py", "exit" + NL,
        ["no subcommands", "Goodbye"])
    run("--debug alone is fine", "citinetai --debug", "exit" + NL, ["Goodbye"])
    run("agent: tools chain + approve", "citinetai", "AGENT_TEST go" + NL + "y" + NL + "exit" + NL,
        ["Calling tool: list_files", "Calling tool: read_text_file", "Calling tool: run_powershell",
         "UNSANDBOXED", "Approve?", "DONE tools=", "sample.txt", "hello from sample", "agent-ran-this"])
    run("agent: PowerShell denied", "citinetai", "AGENT_TEST go" + NL + "n" + NL + "exit" + NL,
        ["Approve?", "User denied the action", "DONE"])
    run("agent: EOF at approval prompt fails closed (no crash)", "citinetai", "AGENT_TEST go" + NL,
        ["UNSANDBOXED", "User denied the action"])
finally:
    srv.kill()

for name, ok, bad, out in results:
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        print("   missing:", bad)
        print("   output:", out[-1500:].replace(NL, NL + "   "))
n_bad = sum(not r[1] for r in results)
print(f"\n{len(results)-n_bad}/{len(results)} passed")
sys.exit(1 if n_bad else 0)

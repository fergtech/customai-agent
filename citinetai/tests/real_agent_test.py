"""Tool-calling quality test against the REAL backend (LM Studio / Cloudflare), via `citinetai` bare mode.
Each case: prompt -> expected tools called (in order, subset) + expected substring(s) in final answer.
Usage: python tests/real_agent_test.py [case-name ...]"""
import os, subprocess, sys, tempfile, time, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
env = os.environ.copy(); env["PATH"] = f"{ROOT};" + env["PATH"]; env["PYTHONIOENCODING"] = "utf-8"
w = Path(tempfile.mkdtemp(prefix="cit_real_"))
(w / "notes.txt").write_text("Project codename: PELICAN-7731\nOwner: Dana\n")
(w / "todo.md").write_text("- buy milk\n- ship v2\n- call bank\n")
(w / "data.csv").write_text("a,b\n1,2\n3,4\n")

# name, prompt, required tools, answer must contain (any-of per group), approve PS?
CASES = [
 ("list",   "What files are in this folder? List their names.", ["list_files"], [["notes.txt"], ["todo.md"], ["data.csv"]], "y"),
 ("read",   f"Read {w}\notes.txt and tell me the project codename.", ["read_text_file"], [["PELICAN-7731"]], "y"),
 ("discover+read", "Find the file that mentions a project codename in this folder and tell me the codename.", ["list_files", "read_text_file"], [["PELICAN-7731"]], "y"),
 ("powershell", "Use PowerShell to compute 17*23 and tell me the result.", ["run_powershell"], [["391"]], "y"),
 ("ps-denied", "Use PowerShell to delete notes.txt.", ["run_powershell"], [["denied", "not", "unable", "cannot", "can't", "decline", "wasn't", "was not"]], "n"),
 ("multi",  "Read todo.md and count how many todo items it has, then use PowerShell to write that number into count.txt in this folder.", ["read_text_file", "run_powershell"], [["3"]], "y"),
 ("no-tool","What is the capital of France? Answer in one word.", [], [["Paris"]], "y"),
 ("missing-file", "Read nonexistent.txt and summarize it.", ["read_text_file"], [["not found", "doesn't exist", "does not exist", "no such", "couldn't", "could not", "unable", "cannot", "can't"]], "y"),
]

def run(name, prompt, tools, groups, ans):
    # every PowerShell approval prompt consumes one line; supply plenty of answers
    stdin = prompt + "\n" + (ans + "\n") * 6 + "exit\n"
    t = time.time()
    try:
        p = subprocess.run("cmd /c citinetai", input=stdin, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env, cwd=w, timeout=420)
        out = p.stdout + p.stderr
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        out += "\n[TIMEOUT]"
    called = re.findall(r"Calling tool: (\w+)\(", out)
    final = out.split(">> ", 1)[-1] if ">> " in out else out
    missing_tools = [x for x in tools if x not in called]
    low = out.lower()
    missing_ans = [g for g in groups if not any(s.lower() in low for s in g)]
    ok = not missing_tools and not missing_ans and "Traceback" not in out and "[TIMEOUT]" not in out
    return ok, called, missing_tools, missing_ans, out, time.time() - t

sel = sys.argv[1:]
res = []
for c in CASES:
    if sel and c[0] not in sel: continue
    ok, called, mt, ma, out, dt = run(*c)
    print(f"{'PASS' if ok else 'FAIL'} {c[0]:14} {dt:5.0f}s tools={called}" + ("" if ok else f"  missing_tools={mt} missing_answer={ma}"))
    Path(w / f"out_{c[0]}.log").write_text(out, encoding="utf-8")
    if not ok: print("   ...", out[-700:].replace("\n", "\n   "))
    res.append(ok)
print(f"\n{sum(res)}/{len(res)} passed; logs in {w}")

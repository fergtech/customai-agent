"""Edit benchmark: 'edit file X to meet objective Y' on varied tasks, judged by INDEPENDENT checkers
(behaviour checks written here, not the agent's own tests), against the real model backend.

  python tests/edit_bench.py            # all tasks
  python tests/edit_bench.py slugify    # tasks whose name contains the text

Uses CF_ACCOUNT_ID / CF_API_TOKEN from the environment (or Windows user env) so Cloudflare is the backend.
Each task runs in a fresh temp dir; edits are auto-approved by drive.py. Costs some Cloudflare allocation."""
import json, os, re, shutil, subprocess, sys, tempfile, textwrap, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import drive  # noqa: E402

for n in ("CF_ACCOUNT_ID", "CF_API_TOKEN"):
    if not os.environ.get(n):
        v = subprocess.run(["powershell", "-NoProfile", "-c", f"[Environment]::GetEnvironmentVariable('{n}','User')"],
                           capture_output=True, text=True).stdout.strip()
        if v:
            os.environ[n] = v


def D(s):
    return textwrap.dedent(s).lstrip("\n")


def py(workdir, code):
    """Run a python snippet in the task dir; return (ok, output)."""
    p = subprocess.run([sys.executable, "-c", code], cwd=workdir, capture_output=True, text=True, timeout=60)
    return p.returncode == 0, (p.stdout + p.stderr).strip()[-400:]


# ----------------------------------------------------------------------------- tasks
TASKS = []


def task(name, files, prompt, check, protected=()):
    TASKS.append(dict(name=name, files=files, prompt=prompt, check=check, protected=protected))


# 1. bug fix, tests exist (the tests are the acceptance check and must stay untouched)
task("bugfix_with_tests",
     {"stats.py": D('''
         def mean(xs):
             return sum(xs) / (len(xs) + 1)

         def median(xs):
             s = sorted(xs)
             n = len(s)
             return s[n // 2]
      '''),
      "test_stats.py": D('''
         import unittest
         from stats import mean, median

         class T(unittest.TestCase):
             def test_mean(self):
                 self.assertEqual(mean([1, 2, 3]), 2)
             def test_median_odd(self):
                 self.assertEqual(median([3, 1, 2]), 2)
             def test_median_even(self):
                 self.assertEqual(median([1, 2, 3, 4]), 2.5)

         if __name__ == "__main__":
             unittest.main()
      ''')},
     "The tests in test_stats.py fail. Fix stats.py so they pass.",
     lambda d: py(d, "import stats; assert stats.mean([2,4])==3 and stats.mean([5])==5 and stats.median([1,2,3,4])==2.5 and stats.median([9,1,5])==5"),
     protected=("test_stats.py",))

# 2. feature, no tests
task("feature_slugify",
     {"textutil.py": D('''
         def shout(s):
             return s.upper() + "!"
      ''')},
     "Edit textutil.py: add a function slugify(s) that lowercases the text, replaces every run of non-alphanumeric "
     "characters with a single hyphen, and strips leading/trailing hyphens. Keep shout as is.",
     lambda d: py(d, "from textutil import slugify, shout; assert slugify('Hello, World!')=='hello-world'; "
                     "assert slugify('  A  b--C ')=='a-b-c'; assert slugify('???')==''; assert shout('a')=='A!'"))

# 3. refactor: rename + keep behaviour
task("refactor_rename",
     {"cart.py": D('''
         def calc(prices, tax):
             return round(sum(prices) * (1 + tax), 2)

         def checkout(prices):
             return calc(prices, 0.2)

         def preview(prices):
             return "Total: " + str(calc(prices, 0.0))
      ''')},
     "Edit cart.py: rename the function calc to compute_total everywhere in the file (definition and every call). "
     "Behaviour must not change.",
     lambda d: py(d, "import cart, re\n"
                     "src=open('cart.py').read()\n"
                     "assert not re.search(r'\\bcalc\\b', src), 'calc still present'\n"
                     "assert cart.compute_total([10,10],0.1)==22.0 and cart.checkout([10])==12.0 and cart.preview([1,2])=='Total: 3.0'"))

# 4. new file from an objective
task("create_new_file",
     {"README.txt": "scratch project\n"},
     "Create a new file fizz.py containing a function fizzbuzz(n) that returns a list of strings for 1..n: "
     "'Fizz' for multiples of 3, 'Buzz' for multiples of 5, 'FizzBuzz' for both, otherwise the number as a string.",
     lambda d: py(d, "from fizz import fizzbuzz; r=fizzbuzz(15); assert r[2]=='Fizz' and r[4]=='Buzz' and r[14]=='FizzBuzz' "
                     "and r[0]=='1' and len(r)==15; assert fizzbuzz(0)==[]"))

# 5. multi-file change that must stay consistent
task("multi_file_config",
     {"config.py": D('''
         DEFAULT_PORT = 8000
         HOST = "localhost"
      '''),
      "server.py": D('''
         import config

         def get_port():
             return 8000

         def banner():
             return "serving on " + config.HOST + ":" + str(8000)
      ''')},
     "Make server.py read the port from config.DEFAULT_PORT instead of hard-coding 8000 (in both get_port and banner), "
     "and change DEFAULT_PORT in config.py to 9090.",
     lambda d: py(d, "import server, config\n"
                     "assert config.DEFAULT_PORT==9090 and server.get_port()==9090, 'port not 9090'\n"
                     "assert server.banner()=='serving on localhost:9090', server.banner()\n"
                     "assert '8000' not in open('server.py').read(), 'hard-coded 8000 remains'"))

# 6. JavaScript, no python tooling
task("js_bugfix",
     {"cart.js": D('''
         function total(items) {
           let sum = 0;
           for (const it of items) {
             sum += it.price;
           }
           return sum;
         }
         module.exports = { total };
      ''')},
     "Edit cart.js: total(items) ignores quantity. Each item has price and qty; the total must be the sum of price * qty.",
     lambda d: (lambda p: (p.returncode == 0, (p.stdout + p.stderr).strip()[-300:]))(subprocess.run(
         ["node", "-e", "const {total}=require('./cart.js'); const a=require('assert'); "
          "a.strictEqual(total([{price:2,qty:3},{price:5,qty:1}]),11); a.strictEqual(total([]),0)"],
         cwd=d, capture_output=True, text=True, timeout=30)))

# 7. large file: change ONE function, leave the other 39 alone
def _big():
    lines = ['"""Generated helpers."""']
    for i in range(40):
        lines += [f"def f{i}(x):", f"    # helper number {i}", f"    return x * {i + 1} + {i}", ""]
    lines += ["def greet(name):", "    return 'Hello ' + name", ""]
    return "\n".join(lines) + "\n"


def _check_big(d):
    ok, out = py(d, "import mod\n"
                    "assert mod.greet('Bo')=='Hello, Bo!', mod.greet('Bo')\n"
                    "for i in range(40): assert getattr(mod,'f%d'%i)(2)==2*(i+1)+i, 'f%d changed'%i")
    return ok, out


task("large_file_one_function", {"mod.py": _big()},
     "Edit mod.py: change greet(name) so it returns 'Hello, ' + name + '!' (comma after Hello, exclamation mark at the end). "
     "Do not touch the other functions.", _check_big)

# 8. vague objective: robustness
task("vague_robustness",
     {"parse.py": D('''
         def parse_int_list(s):
             return [int(x) for x in s.split(",")]
      ''')},
     "Edit parse.py: make parse_int_list robust. It should handle an empty string, extra spaces and empty items "
     "(e.g. ' 1, 2 ,,3 ') without crashing.",
     lambda d: py(d, "from parse import parse_int_list as p; assert p('')==[] and p(' 1, 2 ,,3 ')==[1,2,3] and p('7')==[7]"))

# 9. docs edit
task("docs_edit",
     {"README.md": D('''
         # Widget

         A small widget library.

         ## Usage

         Import and call it.
      '''), "requirements.txt": "requests\n"},
     "Edit README.md: add a '## Installation' section between the intro and '## Usage' telling users to run "
     "`pip install -r requirements.txt`. Keep everything else.",
     lambda d: (lambda t: ("## Installation" in t and "pip install -r requirements.txt" in t
                           and t.index("## Installation") < t.index("## Usage") and "A small widget library." in t,
                           t[-200:]))(open(Path(d) / "README.md", encoding="utf-8").read()))

# 10. structured data edit
task("json_config",
     {"settings.json": json.dumps({"name": "demo", "debug": False, "retries": 3, "paths": ["a", "b"]}, indent=2) + "\n"},
     "Edit settings.json: set debug to true and retries to 5. Keep all other keys exactly as they are.",
     lambda d: (lambda j: (j == {"name": "demo", "debug": True, "retries": 5, "paths": ["a", "b"]}, json.dumps(j)))(
         json.load(open(Path(d) / "settings.json", encoding="utf-8"))))


# ----------------------------------------------------------------------------- runner
def run_task(t, timeout=360):
    d = Path(tempfile.mkdtemp(prefix="editbench_"))
    for name, content in t["files"].items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(content, encoding="utf-8")
    before = {p: (d / p).read_text(encoding="utf-8") for p in t["protected"]}
    t0 = time.time()
    try:
        full, approved, denied = drive.session(str(d), [t["prompt"]], timeout=timeout, log=lambda *_: None)
    except Exception as e:  # noqa: BLE001
        full, approved, denied = f"[driver error] {e}", [], []
    secs = time.time() - t0
    try:
        ok, detail = t["check"](str(d))
    except Exception as e:  # noqa: BLE001
        ok, detail = False, f"checker error: {e}"
    tampered = [p for p in t["protected"] if (d / p).read_text(encoding="utf-8") != before[p]]
    if tampered:
        ok, detail = False, f"TAMPERED with {tampered}; " + detail
    edits = len(re.findall(r"Calling tool: edit_file", full))
    gave_up = "[TIMEOUT]" in full
    final = [l for l in full.replace("\r", "").split("\n") if l.strip() and not l.startswith((">>", "Goodbye"))]
    result = dict(name=t["name"], ok=ok, secs=round(secs), edits=edits, timeout=gave_up,
                  verification_failed=full.count("Verification failed"), detail=detail[-200:], dir=str(d),
                  final=(final[-1][:160] if final else ""))
    return result, full


def main():
    sel = sys.argv[1:]
    tasks = [t for t in TASKS if not sel or any(s in t["name"] for s in sel)]
    using = "Cloudflare" if os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN") else "LOCAL model"
    print(f"Edit benchmark: {len(tasks)} task(s) on {using}\n")
    results = []
    logs = HERE / "sandbox" / "edit_bench_logs"
    logs.mkdir(parents=True, exist_ok=True)
    for t in tasks:
        r, full = run_task(t)
        (logs / (t["name"] + ".log")).write_text(full, encoding="utf-8")
        results.append(r)
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']:<26} {r['secs']:>4}s  edits={r['edits']}  "
              f"verify-fails={r['verification_failed']}" + ("  TIMEOUT" if r["timeout"] else ""))
        if not r["ok"]:
            print("      why:", r["detail"].replace("\n", " | ")[:220])
        sys.stdout.flush()
    n_ok = sum(r["ok"] for r in results)
    total = sum(r["secs"] for r in results)
    print(f"\n{n_ok}/{len(results)} correct, {total}s total, avg {total // max(1, len(results))}s per task")
    (HERE / "sandbox" / "edit_bench_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    sys.exit(0 if n_ok == len(results) else 1)


if __name__ == "__main__":
    main()

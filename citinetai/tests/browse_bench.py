"""Browse benchmark: plain-language requests against a local website (tests/browse_site.py), real model backend.
  python tests/browse_bench.py [name-filter]
Browser approvals are auto-granted for localhost only (see drive.py). Uses Cloudflare if CF_* are set (falls back to
the local model on 429, like the CLI does)."""
import os, re, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import drive, browse_site  # noqa: E402

for n in ("CF_ACCOUNT_ID", "CF_API_TOKEN"):
    if not os.environ.get(n):
        v = subprocess.run(["powershell", "-NoProfile", "-c", f"[Environment]::GetEnvironmentVariable('{n}','User')"],
                           capture_output=True, text=True).stdout.strip()
        if v:
            os.environ[n] = v

# name, prompt ({host} = 127.0.0.1:PORT), must-appear patterns in the final answer area, min distinct pages expected
TASKS = [
    ("summarize_bare_host", "browse {host} and summarize what it's about", [r"robot", r"pallet|warehouse"], {"/"}),
    ("follow_about_link", "open http://{host} and tell me when the company was founded and where its headquarters is",
     [r"2011", r"Baltimore"], {"/", "/about"}),
    ("careers_listing", "go to http://{host} and list the open jobs on its careers page",
     [r"Robotics Engineer", r"Support Specialist"], {"/careers"}),
    ("slash_question", "/browse http://{host} what do they sell?", [r"robot|pallet"], {"/"}),
]


def final_answer(full):
    """Text after the last tool call / approval, i.e. what the user finally read."""
    lines = [l for l in full.replace("\r", "").split("\n")]
    idx = max([i for i, l in enumerate(lines) if "Calling tool" in l or "Approve?" in l or l.startswith("🛠️")] or [0])
    return "\n".join(lines[idx + 1:])


def main():
    sel = sys.argv[1:]
    res = []
    for name, prompt, pats, pages in TASKS:
        if sel and not any(s in name for s in sel):
            continue
        site = browse_site.Site(); port = site.start()
        host = f"127.0.0.1:{port}"
        d = tempfile.mkdtemp(prefix="browsebench_")
        t0 = time.time()
        full, approved, denied = drive.session(d, [prompt.format(host=host)], timeout=420)
        secs = round(time.time() - t0)
        seen = {path for m, path in site.requests if m == "GET"}
        site.stop()
        ans = final_answer(full)
        miss = [p for p in pats if not re.search(p, ans, re.I)]
        pages_miss = [p for p in pages if p not in seen]
        searched = "Search:" in full and "was NOT searched" not in full
        ok = not miss and not pages_miss and not searched and "[TIMEOUT]" not in full and "Traceback" not in full
        res.append(ok)
        backend = "local-fallback" if "Cloudflare unavailable" in full else ("cloudflare" if os.environ.get("CF_API_TOKEN") else "local")
        print(f"{'PASS' if ok else 'FAIL'}  {name:<22} {secs:>4}s  pages={sorted(seen)}  backend={backend}"
              + (f"  answer-missing={miss}" if miss else "") + (f"  pages-missing={pages_miss}" if pages_miss else "")
              + ("  USED-SEARCH-BOX" if searched else "") + (f"  denied={denied}" if denied else ""))
        (HERE / "sandbox").mkdir(exist_ok=True)
        (HERE / "sandbox" / f"browse_bench_{name}.log").write_text(full, encoding="utf-8")
    print(f"\n{sum(res)}/{len(res)} passed")
    sys.exit(0 if all(res) else 1)


if __name__ == "__main__":
    main()

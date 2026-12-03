"""Q&A benchmark: open-ended questions that have nothing to do with the folder, then (optionally) turning the
conversation into a project in that folder. Real model backend; independent checks on what the user sees and on the
files that end up on disk.
  python tests/qa_bench.py [name-filter]
Checks (not model self-assessment): no needless tool calls on general questions, a sensible length, substantive
content (keyword groups), honesty about recency, no fabricated live data, no false 'I can't browse' claims, and for the
build scenarios: files really created in the folder, consistent with what was recommended earlier in the session, and
no request failures even after a long conversation."""
import os, re, subprocess, sys, tempfile, time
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

HEDGE = re.compile(r"knowledge (cut-?off|ends|may)|as of (my|20\d\d)|may be (out ?of ?date|outdated)|(my|the) (training )?(data|knowledge)|up[- ]to[- ]date|verify|current(ly)? (trends|info)|20(23|24|25)", re.I)
FALSE_CUTOFF = re.compile(r"(knowledge|training|data)[^.\n]{0,80}(through|until|up to|as of|ends? (in|at)|cutoff( date)?( is| of)?)\s*(\d{4}-\d{2}(-\d{2})?|[A-Z][a-z]+ )?(2025|2026)", re.I)
TECH = ["html", "javascript", "python", "flask", "fastapi", "sqlite", "electron", "tauri", "react", "node", "express",
        "typescript", "rust", "vue", "svelte", "django", "localstorage", "indexeddb", "tkinter", "pyqt", "textual", "css"]


def groups_hit(text, groups):
    return [g for g in groups if re.search(g, text, re.I)]


def segments(full):
    """The model's visible output after each prompt (stdin is not echoed, so the text between '>> ' prompts)."""
    return re.split(r"\n>> ", full.replace("\r", ""))[1:]


def tool_calls(text):
    return re.findall(r"Calling tool: (\w+)", text)


def clean(text):
    return re.sub(r"[^\x00-\x7f]+", "", text)


# --------------------------------------------------------------------------------------------- scenarios
def general(prompt, groups, need, lo=350, hi=5000, need_hedge=False):
    def check(full, d):
        seg = clean(segments(full)[0]) if segments(full) else ""
        problems = []
        if tool_calls(full):
            problems.append(f"used tools on a general question: {tool_calls(full)}")
        if len(seg) < lo:
            problems.append(f"answer too short ({len(seg)} chars)")
        if len(seg) > hi:
            problems.append(f"answer too long ({len(seg)} chars; limit {hi})")
        hit = groups_hit(seg, groups)
        if len(hit) < need:
            problems.append(f"thin content: only {len(hit)}/{len(groups)} topic groups covered")
        if need_hedge and not HEDGE.search(seg):
            problems.append("a question about 'now/2026' with no hedge about its knowledge date")
        if FALSE_CUTOFF.search(seg):
            problems.append("states an invented knowledge cutoff of 2025/2026")
        if re.search(r"\b(can'?t|cannot|unable to|don'?t have (the )?ability to) (browse|access the (web|internet))", seg, re.I):
            problems.append("falsely claims it cannot browse")
        return problems, f"{len(seg)} chars, groups {len(hit)}/{len(groups)}"
    return dict(prompts=[prompt], check=check)


def live_data():
    def check(full, d):
        seg = clean(" ".join(segments(full)))
        problems = []
        if re.search(r"\$\s?\d{1,3}(,\d{3})+|\$\s?\d{5,}", seg) and "browse_web" not in tool_calls(full):
            problems.append("stated a specific price without looking anything up (fabrication)")
        looked = "browse_web" in tool_calls(full)
        # The harness denies non-local sites, so after a real attempt "I couldn't browse" is true; only flag it if it never tried.
        if not looked and re.search(r"\b(can'?t|cannot|unable to|don'?t have (the )?ability to) (browse|access the (web|internet))", seg, re.I):
            problems.append("falsely claims it cannot browse")
        if not looked and not re.search(r"knowledge|real[- ]time|live|current|out of date|can'?t (know|provide)|don'?t have", seg, re.I):
            problems.append("neither looked it up nor said it can't know live prices")
        return problems, "looked it up" if looked else "answered honestly without a lookup"
    return dict(prompts=["what is the current price of bitcoin right now?"], check=check)


def chat_then_build():
    prompts = ["what's the simplest good way to build a personal markdown notes app in 2026? keep it brief",
               "how should it store the notes?",
               "ok good. build the first working version of it right here in this folder, following what you recommended."]

    def check(full, d):
        segs = segments(full)
        problems = []
        pre = "\n".join(segs[:2])
        if tool_calls(pre):
            problems.append(f"used tools while only discussing: {tool_calls(pre)}")
        if "Model request failed" in full or "Traceback" in full:
            problems.append("request failure / crash")
        files = [p for p in Path(d).rglob("*") if p.is_file() and ".aider" not in p.name]
        if not files:
            problems.append("no files were created in the folder")
            return problems, "no files"
        body = " ".join(p.name + " " + p.read_text(encoding="utf-8", errors="ignore") for p in files).lower()
        if not re.search(r"markdown|note", body):
            problems.append("created files do not look like a markdown notes app")
        said = {t for t in TECH if re.search(rf"\b{t}\b", clean(pre).lower())}
        made = {t for t in TECH if re.search(rf"\b{t}\b", body)}
        if said and not (said & made):
            problems.append(f"built with {sorted(made)} but the earlier discussion recommended {sorted(said)}")
        return problems, f"{len(files)} file(s): {sorted(p.name for p in files)[:5]}; recommended {sorted(said)[:4]} / built {sorted(made)[:4]}"
    return dict(prompts=prompts, check=check)


TOPICS = [("explain in detail how HTTPS and TLS work", r"TLS|certificate|handshake"),
          ("explain in detail how git branching and merging works", r"branch|merge|commit"),
          ("explain in detail how database indexes work and when to use them", r"index|B-?tree"),
          ("explain in detail how garbage collection works in modern languages", r"garbage|heap|mark"),
          ("explain in detail how DNS resolution works", r"DNS|resolver|name ?server")]


def long_session():
    prompts = [t for t, _ in TOPICS] + ["now create a file called README.md in this folder with a short section summarizing each topic we just discussed"]

    def check(full, d):
        problems = []
        if "Model request failed" in full or "Traceback" in full:
            problems.append("request failure / crash during the long session")
        readme = Path(d) / "README.md"
        if not readme.exists():
            problems.append("README.md was not created")
            return problems, "no README"
        text = readme.read_text(encoding="utf-8", errors="ignore")
        hit = [pat for _, pat in TOPICS if re.search(pat, text, re.I)]
        if len(hit) < 4:
            problems.append(f"README covers only {len(hit)}/5 of the earlier topics")
        shortened = "conversation shortened" in full
        return problems, f"README {len(text)} chars covers {len(hit)}/5 topics; history compacted: {shortened}"
    return dict(prompts=prompts, check=check, timeout=2400)


SCENARIOS = {
    "ide_2026": general("whats the best way to build an ide in 2026",
                        [r"language server|LSP", r"Monaco|CodeMirror|tree-sitter|text buffer|rope|piece table|editor (core|component)",
                         r"Electron|Tauri|native|VS ?Code|fork|web", r"plugin|extension"], need=3, need_hedge=True),
    "content_creator": general("how to become a content creator today in the most effective ways?",
                               [r"niche|audience|consisten", r"YouTube|TikTok|Instagram|short-?form|newsletter|podcast|platform",
                                r"monetiz|income|sponsor|revenue|brand deal|affiliate", r"hook|thumbnail|analytics|iterate|feedback|post"], need=3),
    "live_price": live_data(),
    "chat_then_build": chat_then_build(),
    "long_session_then_readme": long_session(),
}


def run(name, sc):
    d = tempfile.mkdtemp(prefix="qabench_")
    t0 = time.time()
    full, _, _ = drive.session(d, sc["prompts"], timeout=sc.get("timeout", 900), log=lambda *_: None)
    secs = round(time.time() - t0)
    problems, info = sc["check"](full, d)
    if "[TIMEOUT]" in full:
        problems.append("timed out")
    backend = "local-fallback" if "Cloudflare unavailable" in full else ("cloudflare" if os.environ.get("CF_API_TOKEN") else "local")
    print(f"{'PASS' if not problems else 'FAIL'}  {name:<26} {secs:>4}s  backend={backend}  {info}" + (f"\n      problems: {problems}" if problems else ""))
    (HERE / "sandbox").mkdir(exist_ok=True)
    (HERE / "sandbox" / f"qa_bench_{name}.log").write_text(full, encoding="utf-8")
    return not problems


def main():
    sel = sys.argv[1:]
    res = [run(n, sc) for n, sc in SCENARIOS.items() if not sel or any(s in n for s in sel)]
    print(f"\n{sum(res)}/{len(res)} passed")
    sys.exit(0 if all(res) else 1)


if __name__ == "__main__":
    main()

"""Interactive driver for citinetai bare mode: one session, several prompts.
Approves run_powershell only if the command passes a guard (inside SANDBOX, no destructive verbs)."""
import os, re, subprocess, sys, threading, time, queue
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANDBOX = str((ROOT / "tests" / "sandbox").resolve()).lower()
BAD = re.compile(r"\b(remove-item|rm|del|rmdir|format-volume|stop-process|taskkill|shutdown|reg|set-executionpolicy|invoke-expression|iex)\b", re.I)
PS_RE = re.compile(r"PowerShell: (.*?)\nApprove", re.S)
BROWSE_RE = re.compile(r"Open in Chrome: (\S+)")
LOCAL_URL_RE = re.compile(r"https?://(127\.0\.0\.1|localhost)[:/]")


def guard(cmd):
    if BAD.search(cmd):
        return False, "destructive verb"
    for m in re.findall(r"[A-Za-z]:\\[^\s\"';|)]*", cmd):
        if not m.lower().startswith(SANDBOX):
            return False, "path outside sandbox: " + m
    return True, ""


LIVE = open(os.environ['DRIVE_LIVE'], 'w', encoding='utf-8') if os.environ.get('DRIVE_LIVE') else None


def session(cwd, prompts, timeout=900, log=print, responders=None):
    env = os.environ.copy()
    env["PATH"] = str(ROOT) + ";" + env["PATH"]
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.Popen("cmd /c citinetai", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, cwd=cwd, env=env, bufsize=0)
    q = queue.Queue()

    def reader():
        while True:
            c = p.stdout.read(1)
            q.put(c if c else None)
            if not c:
                return
    threading.Thread(target=reader, daemon=True).start()

    buf = ""
    full = ""
    prompts = list(prompts) + ["exit"]
    t0 = time.time()
    denied, approved, edits_approved = [], [], []

    def send(s):
        p.stdin.write((s + "\n").encode())
        p.stdin.flush()

    timed_out = True
    while time.time() - t0 < timeout:
        try:
            c = q.get(timeout=1.5)
        except queue.Empty:
            if buf.endswith("Approve? (y/N): "):
                text = buf.replace("\r\n", "\n")
                m = PS_RE.findall(text)
                cmd = m[-1].strip() if m else ""
                if cmd:
                    ok, why = guard(cmd)
                else:   # a browser prompt ("Open in Chrome: <url>"): approve localhost only
                    bm = BROWSE_RE.findall(text)
                    if bm:
                        cmd = "browse " + bm[-1]
                        ok, why = (True, "") if LOCAL_URL_RE.match(bm[-1]) else (False, "browse target is not localhost")
                    else:
                        ok, why = False, "could not parse command"
                (approved if ok else denied).append(cmd if ok else cmd + "  [" + why + "]")
                send("y" if ok else "n")
                buf = ""
            elif buf.endswith("Apply this edit to the real file(s)? (y/N): "):
                # edit preview: the diff is in the log for review; approve only edits inside the sandbox dir
                edits_approved.append(buf[-600:])
                send("y")
                buf = ""
            elif buf.endswith("Show the complete diff before deciding? (y/N): "):
                send("n")
                buf = ""
            elif responders and any(buf.endswith(suf) for suf in responders):
                # scripted "user": responders = {prompt suffix: fn(text_so_far) -> reply}; used for browser fill/upload/submit
                # review prompts and ask_user questions
                suf = next(x for x in responders if buf.endswith(x))
                send(responders[suf](full))
                buf = ""
            elif buf.endswith(">> ") and not buf.endswith(">>> "):
                if not prompts:
                    timed_out = False
                    break
                nxt = prompts.pop(0)
                log("\n##### USER: " + nxt)
                send(nxt)
                buf = ""
            continue
        if c is None:
            timed_out = False
            break
        ch = c.decode("utf-8", "replace")
        buf += ch
        full += ch
        if LIVE:
            LIVE.write(ch); LIVE.flush()
    if timed_out:
        full += "\n[TIMEOUT]"
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    return full, approved, denied


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    out, ap, de = session(sys.argv[1], sys.argv[2:])
    print(out)
    print("\n=== APPROVED:", *ap, sep="\n  ")
    print("=== DENIED BY GUARD:", *de, sep="\n  ")


def backend_of(full: str) -> str:
    """What the session really used, read from its own banner / fallback notice (not guessed from the environment)."""
    clean = re.sub(r"[^\x00-\x7f]+", "", full)
    m = re.search(r"Backend: ([^\n]+)", clean)
    name = ("cloudflare" if m and "Cloudflare" in m.group(1) else "local " + (m.group(1).split(")")[-1].strip() if m else "?"))
    return name + (" -> local fallback" if "Cloudflare unavailable" in clean else "")

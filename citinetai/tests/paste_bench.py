"""Clipboard / screenshot-paste benchmark for citinetai.
  clipboard_paste   : image placed on the real Windows clipboard -> '/paste <question>'
  clipboard_empty   : empty clipboard -> '/paste' must say so, not crash or call the model
  path_paste_quoted : user pastes a quoted absolute path with spaces (how Win+Shift+S files / drag-drop arrive)
NOTE: overwrites the Windows clipboard (and clears it for clipboard_empty).
  python tests/paste_bench.py [name-filter]"""
import os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import drive  # noqa: E402
from image_bench import terminal, dialog  # noqa: E402

for n in ("CF_ACCOUNT_ID", "CF_API_TOKEN"):
    if not os.environ.get(n):
        v = subprocess.run(["powershell", "-NoProfile", "-c", f"[Environment]::GetEnvironmentVariable('{n}','User')"],
                           capture_output=True, text=True).stdout.strip()
        if v:
            os.environ[n] = v


def ps_sta(script):
    return subprocess.run(["powershell", "-NoProfile", "-STA", "-c",
                           "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; " + script],
                          capture_output=True, text=True, timeout=60)


def set_clipboard_image(path):
    r = ps_sta(f"$i=[System.Drawing.Image]::FromFile('{path}'); [System.Windows.Forms.Clipboard]::SetImage($i)")
    assert r.returncode == 0, r.stderr


def clear_clipboard():
    ps_sta("[System.Windows.Forms.Clipboard]::Clear()")


def run(name, setup, prompt, must, must_not=(), want_tool=True):
    d = Path(tempfile.mkdtemp(prefix="pastebench_"))
    img = setup(d)
    t0 = time.time()
    full, _, _ = drive.session(str(d), [prompt.format(img=img)], timeout=300)
    secs = round(time.time() - t0)
    miss = [p for p in must if not re.search(p, full, re.I)]
    bad = [p for p in must_not if re.search(p, full, re.I)]
    tool = "inspect_image" in full
    ok = not miss and not bad and tool == want_tool and "[TIMEOUT]" not in full and "Traceback" not in full
    print(f"{'PASS' if ok else 'FAIL'}  {name:<18} {secs:>4}s  tool_called={tool}"
          + (f"  missing={miss}" if miss else "") + (f"  unexpected={bad}" if bad else ""))
    (HERE / "sandbox").mkdir(exist_ok=True)
    (HERE / "sandbox" / f"paste_bench_{name}.log").write_text(full, encoding="utf-8")
    shutil.rmtree(d, ignore_errors=True)
    return ok


def s_clip(d):
    p = d / "shot.png"; terminal(p); set_clipboard_image(str(p)); return p


def s_empty(d):
    clear_clipboard(); return d


def s_path(d):
    sub = d / "My Screenshots 2026"; sub.mkdir(); p = sub / "Screenshot 2026-12-03 101500.png"; dialog(p)
    work = d / "work"; work.mkdir(); return p   # file lives OUTSIDE the cwd; cwd stays d


CASES = [
    ("clipboard_paste", s_clip, "/paste What error occurred and on which line?", [r"Pasted clipboard image", r"ZeroDivision", r"42"], (), True),
    ("clipboard_empty", s_empty, "/paste what is this?", [r"No image on the clipboard"], [r"inspect_image"], False),
    ("path_paste_quoted", s_path, 'Look at this screenshot "{img}" - which drive is low on space?', [r"\bD\b|D:", r"3\s?%"], (), True),
]


def main():
    sel = sys.argv[1:]; res = []
    for name, setup, prompt, must, bad, tool in CASES:
        if sel and not any(s in name for s in sel):
            continue
        res.append(run(name, setup, prompt, must, bad, tool))
    print(f"\n{sum(res)}/{len(res)} passed")
    sys.exit(0 if all(res) else 1)


if __name__ == "__main__":
    main()

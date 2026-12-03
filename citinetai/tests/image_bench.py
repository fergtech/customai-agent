"""Image/screenshot benchmark: generate screenshot-like PNGs with known content, ask the citinetai agent
to inspect them, and check the answer contains the expected facts. Real backend (Cloudflare if env set).
  python tests/image_bench.py [name-filter]"""
import os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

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

def font(sz):
    for f in ("consola.ttf", "arial.ttf"):
        try: return ImageFont.truetype(f, sz)
        except OSError: pass
    return ImageFont.load_default()

def shapes(p):
    im = Image.new("RGB", (400, 300), "white"); d = ImageDraw.Draw(im)
    d.rectangle([30, 40, 150, 160], fill="red"); d.ellipse([220, 120, 360, 260], fill="blue")
    d.text((120, 15), "CITINET 4417", fill="black", font=font(28)); im.save(p)

def terminal(p):
    im = Image.new("RGB", (760, 300), (20, 20, 20)); d = ImageDraw.Draw(im)
    lines = ["PS C:\\proj> python app.py", "Traceback (most recent call last):", '  File "app.py", line 42, in main',
             "    total = price / qty", "ZeroDivisionError: division by zero"]
    for i, l in enumerate(lines): d.text((12, 12 + i * 34), l, fill=(230, 230, 230), font=font(22))
    im.save(p)

def dialog(p):
    im = Image.new("RGB", (560, 260), (240, 240, 240)); d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 560, 36], fill=(0, 90, 180)); d.text((12, 6), "Disk Space Warning", fill="white", font=font(22))
    d.text((20, 70), "Drive D: has only 3% free space.", fill="black", font=font(22))
    d.rectangle([330, 190, 420, 230], outline="black"); d.text((350, 198), "OK", fill="black", font=font(22))
    d.rectangle([440, 190, 540, 230], outline="black"); d.text((450, 198), "Cancel", fill="black", font=font(22))
    im.save(p)

TASKS = [
 ("shapes", shapes, "Inspect the image {img} and describe it: shapes, colors and any text.", [r"red", r"blue", r"4417"]),
 ("terminal_error", terminal, "{img} is a screenshot of my terminal. What error occurred and on which line?", [r"ZeroDivision", r"42"]),
 ("dialog_read", dialog, "Look at the screenshot {img}. Which drive is low on space and what buttons are shown?", [r"\bD\b|D:", r"3\s?%", r"OK", r"Cancel"]),
]

def main():
    sel = sys.argv[1:]; res = []
    for name, gen, prompt, pats in TASKS:
        if sel and not any(s in name for s in sel): continue
        d = Path(tempfile.mkdtemp(prefix="imgbench_")); img = d / f"{name}.png"; gen(img)
        t0 = time.time()
        full, _, _ = drive.session(str(d), [prompt.format(img=img.name)], timeout=300)
        secs = round(time.time() - t0)
        called = "inspect_image" in full
        miss = [p for p in pats if not re.search(p, full, re.I)]
        ok = called and not miss and "[TIMEOUT]" not in full
        res.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {name:<16} {secs:>4}s  tool_called={called}" + (f"  missing={miss}" if miss else ""))
        (HERE / "sandbox").mkdir(exist_ok=True)
        (HERE / "sandbox" / f"image_bench_{name}.log").write_text(full, encoding="utf-8")
        shutil.rmtree(d, ignore_errors=True)
    print(f"\n{sum(res)}/{len(res)} passed")
    sys.exit(0 if all(res) else 1)

if __name__ == "__main__":
    main()

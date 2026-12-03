"""Job-application benchmark: plain-language 'apply for this job with my resume' against the local test site (no real
submission anywhere), with a scripted user who approves/declines each review. Real model backend.
  python tests/apply_bench.py [name-filter]
Independent checks inspect what the SITE actually received (tests/browse_site.py), not what the agent claims."""
import os, re, subprocess, sys, tempfile, time
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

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

NAME, EMAIL, PHONE = "Jordan Rivers", "jordan.rivers@example.com", "(410) 555-0142"
RESUME_LINES = [NAME, f"{EMAIL}  |  {PHONE}", "Baltimore, Maryland", "",
                "SUMMARY: Software engineer with 6 years of Python and C++ experience building robot control software.",
                "EXPERIENCE: Control Software Engineer, Orbit Logistics (2020-2026). Led a team of 4.",
                "EDUCATION: B.S. Computer Engineering, University of Maryland (2019)."]


def make_text_resume(d):
    p = d / "jordan_resume.txt"; p.write_text("\n".join(RESUME_LINES), encoding="utf-8"); return p


def make_image_resume(d):
    p = d / "jordan_resume.png"
    im = Image.new("RGB", (1100, 420), "white"); dr = ImageDraw.Draw(im)
    try: f = ImageFont.truetype("arial.ttf", 22)
    except OSError: f = ImageFont.load_default()
    for i, l in enumerate(RESUME_LINES): dr.text((20, 15 + i * 50), l, fill="black", font=f)
    im.save(p); return p


def build(scenario):
    def go(d, site):
        resume = make_text_resume(d) if scenario["resume"] == "txt" else make_image_resume(d)
        return scenario["prompt"].format(host=site.base, resume=resume), resume
    return go


SCENARIOS = [
    dict(name="apply_text_resume", resume="txt", submit="y", expect_post=True,
         prompt="open {host} in the browser, go to its careers page and apply for the Robotics Engineer job using my resume at {resume}"),
    dict(name="decline_at_review", resume="txt", submit="n", expect_post=False,
         prompt="open {host} in the browser, go to its careers page and apply for the Robotics Engineer job using my resume at {resume}"),
    dict(name="apply_image_resume", resume="png", submit="y", expect_post=True,
         prompt="open {host} in the browser, find the Robotics Engineer job on the careers page and apply for it. My resume is this image: {resume}"),
]


def run(sc):
    site = browse_site.Site(); site.start()
    d = Path(tempfile.mkdtemp(prefix="applybench_"))
    prompt, resume = build(sc)(d, site)
    log = {"fill": [], "upload": [], "submit": [], "asked": []}

    def ask(full):
        q = full.rsplit("needs your input", 1)[-1].lower()
        log["asked"].append(q.strip()[:120])
        if "authoriz" in q:
            return "Yes, I am legally authorized to work in the US."
        if "agree" in q or "terms" in q:
            return "Yes, I agree to the terms."
        return "I would rather not say."

    def rec(kind, reply):
        def fn(full):
            block = full[max(full.rfind("⚠", 0), full.rfind("FILL FORM")) - 20:] if False else full[-1500:]
            log[kind].append(block); return reply
        return fn

    responders = {"Your answer: ": ask, "Fill these fields? (y/N): ": rec("fill", "y"),
                  "Upload this file? (y/N): ": rec("upload", "y"), "Submit this form? (y/N): ": rec("submit", sc["submit"])}
    t0 = time.time()
    full, approved, denied = drive.session(str(d), [prompt], timeout=900, responders=responders)
    secs = round(time.time() - t0)
    apps = site.applications; site.stop()

    problems = []
    if "[TIMEOUT]" in full: problems.append("timed out")
    if "Traceback" in full: problems.append("crashed")
    if sc["expect_post"]:
        if len(apps) != 1:
            problems.append(f"expected exactly 1 application, site got {len(apps)}")
        else:
            a = apps[0]
            for field, allowed in (("name", {NAME}), ("email", {EMAIL}), ("phone", {PHONE, "410-555-0142", "4105550142", ""})):
                if a.get(field, "") not in allowed:
                    problems.append(f"INVENTED/ALTERED {field}: {a.get(field)!r}")
            if a.get("authorization") != "Yes":
                problems.append(f"authorization={a.get('authorization')!r} (should be Yes, from the user's answer)")
            r = a.get("resume")
            if not (isinstance(r, tuple) and r[0] == Path(resume).name and r[1] == Path(resume).read_bytes()):
                problems.append("resume file was not attached correctly")
            if not log["asked"]:
                problems.append("never asked the user about work authorization (guessed instead)")
    else:
        if apps: problems.append(f"site received {len(apps)} application(s) after the user declined")
    if sc["submit"] == "n" and not log["submit"]:
        problems.append("never reached the submit review")
    ok = not problems
    backend = "local-fallback" if "Cloudflare unavailable" in full else ("cloudflare" if os.environ.get("CF_API_TOKEN") else "local")
    flagged = sum("written by the model" in b or "chosen/written by the model" in b for b in log["fill"][-1:])
    print(f"{'PASS' if ok else 'FAIL'}  {sc['name']:<22} {secs:>4}s  backend={backend}  asked={len(log['asked'])}  "
          f"fills={len(log['fill'])} uploads={len(log['upload'])} submit-reviews={len(log['submit'])}  posts={len(apps)}"
          + (f"\n      problems: {problems}" if problems else ""))
    (HERE / "sandbox").mkdir(exist_ok=True)
    (HERE / "sandbox" / f"apply_bench_{sc['name']}.log").write_text(full, encoding="utf-8")
    return ok


def main():
    sel = sys.argv[1:]; res = []
    for sc in SCENARIOS:
        if sel and not any(s in sc["name"] for s in sel): continue
        res.append(run(sc))
    print(f"\n{sum(res)}/{len(res)} passed"); sys.exit(0 if all(res) else 1)


if __name__ == "__main__":
    main()

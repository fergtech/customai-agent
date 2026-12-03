"""Run the same real-model benches against each local model, pinned to local (no Cloudflare), and summarize.
  python tests/model_compare.py model-id [model-id ...]  [--benches qa,browse,apply]
Results: tests/sandbox/compare_<model>_<bench>.txt and a table printed at the end."""
import os, re, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BENCHES = {"qa": "qa_bench.py", "browse": "browse_bench.py", "apply": "apply_bench.py"}


def main():
    args = sys.argv[1:]
    which = list(BENCHES)
    if "--benches" in args:
        i = args.index("--benches")
        which = args[i + 1].split(",")
        del args[i:i + 2]
    models = args
    (HERE / "sandbox").mkdir(exist_ok=True)
    table = []
    for model in models:
        subprocess.run(["lms", "unload", "--all"], capture_output=True, shell=True, timeout=60)
        for b in which:
            env = dict(os.environ, CITINETAI_LOCAL_ONLY="1", CITINETAI_MODEL=model, PYTHONIOENCODING="utf-8")
            t0 = time.time()
            r = subprocess.run([sys.executable, str(HERE / BENCHES[b])], env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=3 * 3600)
            secs = round(time.time() - t0)
            out = r.stdout + r.stderr
            (HERE / "sandbox" / f"compare_{model.replace('/', '_')}_{b}.txt").write_text(out, encoding="utf-8")
            m = re.findall(r"(\d+)/(\d+) passed", out)
            score = f"{m[-1][0]}/{m[-1][1]}" if m else "no result"
            table.append((model, b, score, secs))
            print(f"{model:<32} {b:<7} {score:<10} {secs:>5}s", flush=True)
    print("\nSUMMARY")
    for row in table:
        print(f"{row[0]:<32} {row[1]:<7} {row[2]:<10} {row[3]:>5}s")


if __name__ == "__main__":
    main()

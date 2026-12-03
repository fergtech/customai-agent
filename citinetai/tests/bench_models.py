"""Quick model benchmark for citinetai: speed + tool-calling on the real tool schema.
Usage: python tests/bench_models.py model-id [model-id ...]"""
import json, subprocess, sys, time
from pathlib import Path
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_argv = sys.argv
sys.argv = ["x"]
import citinetai as c          # AGENT_TOOLS, LOCAL_URL
sys.argv = _argv

SYSTEM = ("You are CitinetAI, a local Windows OS assistant running in C:\\proj. You have tools to list files, "
          "read text files, inspect images with vision, browse the web in Chrome, and run PowerShell commands. "
          "When asked to review a folder, call list_files first, then inspect each relevant file.")
CASES = [
    ("tool:list", "What files are in this folder?", "list_files"),
    ("tool:read", r"Read C:\proj\notes.txt and tell me the codename.", "read_text_file"),
    ("tool:ps", "Use PowerShell to compute 17*23.", "run_powershell"),
    ("no-tool", "What is the capital of France? One word.", None),
]


def load(model):
    subprocess.run(["lms", "unload", "--all"], capture_output=True, encoding="utf-8", errors="replace", shell=True, timeout=60)
    t = time.time()
    r = subprocess.run(["lms", "load", model, "--context-length", "24576", "--gpu", "max", "-y"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", shell=True, timeout=300)
    return time.time() - t, r.returncode


def chat(model, user, tools=True, extra=None):
    payload = {"model": model, "temperature": 0.2, "stream": True,
               "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}
    if tools:
        payload["tools"] = c.AGENT_TOOLS
        payload["tool_choice"] = "auto"
    if extra:
        payload.update(extra)
    t0 = time.time(); ttft = None; n = 0; text = ""; calls = {}
    with requests.post(f"{c.LOCAL_URL}/chat/completions", json=payload, stream=True, timeout=300,
                       headers={"Authorization": "Bearer lm-studio"}) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line or not line.startswith(b"data: ") or line.endswith(b"[DONE]"):
                continue
            d = json.loads(line[6:])["choices"][0].get("delta", {})
            if d.get("content") or d.get("tool_calls") or d.get("reasoning_content"):
                if ttft is None:
                    ttft = time.time() - t0
                n += 1
            text += d.get("content") or ""
            text += d.get("reasoning_content") or ""
            for tc in d.get("tool_calls") or []:
                f = calls.setdefault(tc.get("index", 0), {"name": "", "args": ""})
                f["name"] += (tc.get("function") or {}).get("name") or ""
                f["args"] += (tc.get("function") or {}).get("arguments") or ""
    total = time.time() - t0
    return {"ttft": ttft or total, "total": total, "chunks": n, "text": text, "calls": list(calls.values())}


if __name__ == "__main__":
    for model in sys.argv[1:]:
        lt, rc = load(model)
        print(f"\n=== {model}  (load {lt:.0f}s rc={rc})", flush=True)
        chat(model, "hi", tools=False)  # warm-up
        extra = {"reasoning_effort": "none"} if "granite" in model else None
        ok = 0
        for name, prompt, want in CASES:
            try:
                r = chat(model, prompt, extra=extra)
            except Exception as e:
                print(f"  {name:10} ERROR {e}", flush=True); continue
            got = r["calls"][0]["name"] if r["calls"] else None
            good = (got == want)
            valid = True
            if r["calls"]:
                try: json.loads(r["calls"][0]["args"] or "{}")
                except Exception: valid = False
            ok += good and valid
            leak = "think" in r["text"].lower()
            print(f"  {name:10} {'OK ' if good and valid else 'BAD'} total={r['total']:5.1f}s ttft={r['ttft']:4.1f}s "
                  f"chunks={r['chunks']:4} tool={got} args_valid={valid} reasoning_leak={leak}", flush=True)
        print(f"  tool score {ok}/{len(CASES)}", flush=True)

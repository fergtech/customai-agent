import sys, time, json, subprocess, requests
for model, extra in [("granite-4.2-8b", {"reasoning_effort": "none"}), ("meta-llama-3.1-8b-instruct", {})]:
    subprocess.run(["lms","unload","--all"],capture_output=True,shell=True,encoding="utf-8",errors="replace")
    subprocess.run(["lms","load",model,"--context-length","24576","--gpu","max","-y"],capture_output=True,shell=True,encoding="utf-8",errors="replace")
    p={"model":model,"stream":True,"max_tokens":300,"temperature":0.2,"messages":[{"role":"user","content":"Write a 250-word explanation of how a Pomodoro timer works."}],**extra}
    t0=time.time(); first=None; n=0
    with requests.post("http://localhost:1234/v1/chat/completions",json=p,stream=True,timeout=300) as r:
        for l in r.iter_lines():
            if l.startswith(b"data: ") and not l.endswith(b"[DONE]"):
                d=json.loads(l[6:])["choices"][0]["delta"]
                if d.get("content") or d.get("reasoning_content"):
                    if first is None: first=time.time()
                    n+=1
    print(f"{model}: {n} chunks in {time.time()-first:.1f}s after ttft {first-t0:.1f}s => {n/(time.time()-first):.1f} tok/s", flush=True)

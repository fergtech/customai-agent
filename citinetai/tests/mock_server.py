"""Scripted OpenAI-compatible server on :1235 (override via argv[2]) so citinetai can be tested without LM Studio.
Agentic script: list_files -> read_text_file -> run_powershell -> final answer.
Every request is appended to tests/requests.log (jsonl)."""
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LOG = Path(__file__).parent / "requests.log"
TARGET = sys.argv[1]  # dir the agent should list

def tc(i, name, args):
    return {"id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with LOG.open("a") as f: f.write(json.dumps(body) + "\n")
        msgs = body["messages"]
        msg = {"role": "assistant", "content": "MOCK-REPLY"}
        if body.get("tools"):
            # count tool results since the last user message
            n = 0
            for m in reversed(msgs):
                if m["role"] == "user": break
                if m["role"] == "tool": n += 1
            last_user = next(m for m in reversed(msgs) if m["role"] == "user")["content"]
            if "AGENT_TEST" in last_user:
                steps = [("list_files", {"directory": TARGET}),
                         ("read_text_file", {"file_path": str(Path(TARGET) / "sample.txt")}),
                         ("run_powershell", {"command": "Write-Output agent-ran-this"})]
                if n < len(steps):
                    name, a = steps[n]
                    msg = {"role": "assistant", "content": None, "tool_calls": [tc(n, name, a)]}
                else:
                    tools = [m["content"] for m in msgs if m["role"] == "tool"]
                    msg = {"role": "assistant", "content": "DONE tools=" + " || ".join(t.replace("\n", " ")[:80] for t in tools)}
            else:
                msg = {"role": "assistant", "content": "MOCK-CHAT: " + last_user[:40]}
        out = json.dumps({"choices": [{"message": msg}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
    def do_GET(self):
        out = b'{"data":[]}'; self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

HTTPServer(("127.0.0.1", int(sys.argv[2]) if len(sys.argv) > 2 else 1235), H).serve_forever()

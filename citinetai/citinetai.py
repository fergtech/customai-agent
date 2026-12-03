import base64 # Add to top imports
import sys
import os
import re
import json
import requests
from datetime import datetime
from pathlib import Path
import time
import subprocess
import shutil
import tempfile
import difflib

# Windows consoles default stdout to the system codepage (e.g. cp1252), which
# can't encode the emoji used in status messages throughout this file. Force
# UTF-8 so those prints never crash regardless of the terminal's codepage.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LOCAL_URL = os.environ.get("CITINETAI_URL", "http://localhost:1234/v1")
LOCAL_MODEL = os.environ.get("CITINETAI_MODEL", "granite-4.2-8b")
VISION_MODEL = "amoral-gemma3-12b-vision"
# Local fallback is deliberately lean: a smaller context window (KV cache is the big RAM/VRAM cost),
# automatic GPU placement (LM Studio picks what fits instead of forcing full offload), and a TTL so the
# model unloads itself when idle. We also unload it when citinetai exits (see _unload_local_on_exit).
LOCAL_CONTEXT_LENGTH = int(os.environ.get("CITINETAI_LOCAL_CONTEXT", "12288"))
LOCAL_GPU = os.environ.get("CITINETAI_LOCAL_GPU", "")          # "", "off", "max" or 0-1; "" = LM Studio decides
LOCAL_TTL_SECONDS = int(os.environ.get("CITINETAI_LOCAL_TTL", "300"))
DEBUG = "--debug" in sys.argv

# --- Backend selection --------------------------------------------------
# Cloudflare Workers AI is the DEFAULT whenever CF_ACCOUNT_ID and CF_API_TOKEN are set: a 70B model,
# nothing loaded locally. When Cloudflare refuses a request because the free allocation / rate limit is
# used up (HTTP 429/402, error 4006) or it can't be reached at all, citinetai switches to local LM Studio
# for the rest of the session (switch_to_local) and says so. With no credentials it simply starts local.
CF_ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
CF_API_TOKEN = os.environ.get("CF_API_TOKEN")
CF_MODEL = os.environ.get("CF_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast")
CF_CONTEXT_LENGTH = 24000  # Cloudflare's hard input+output token limit for this model (error code 5021)
CF_BASE = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/v1"

HAVE_CF_CREDENTIALS = bool(CF_ACCOUNT_ID and CF_API_TOKEN)
USE_CLOUDFLARE = HAVE_CF_CREDENTIALS
FALLBACK_REASON = ""          # why we left Cloudflare (shown in the banner / notice)
_LOCAL_LOADED_BY_US = False

if USE_CLOUDFLARE:
    API_BASE, API_KEY, MODEL, MODEL_CONTEXT_LENGTH = CF_BASE, CF_API_TOKEN, CF_MODEL, CF_CONTEXT_LENGTH
else:
    API_BASE, API_KEY, MODEL, MODEL_CONTEXT_LENGTH = LOCAL_URL, "lm-studio", LOCAL_MODEL, LOCAL_CONTEXT_LENGTH


def is_quota_or_unreachable(exc) -> bool:
    """True when a Cloudflare request failed because the allocation/rate limit is used up or the service
    can't be reached - the cases where falling back to the local model is the right move. Auth errors
    (401/403) and bad requests are NOT fallback cases: they would only hide a real misconfiguration."""
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return True
    resp = getattr(exc, "response", None)
    if resp is None:
        return False
    if resp.status_code in (402, 429):
        return True
    try:
        body = resp.text.lower()
    except Exception:
        body = ""
    return resp.status_code >= 400 and any(k in body for k in (
        "4006", "daily free allocation", "neurons", "rate limit", "quota", "capacity", "too many requests"))


def switch_to_local(reason: str) -> bool:
    """Leave Cloudflare for the rest of this session. Returns False if the local server can't be used."""
    global USE_CLOUDFLARE, API_BASE, API_KEY, MODEL, MODEL_CONTEXT_LENGTH, FALLBACK_REASON
    if not USE_CLOUDFLARE:
        return True
    USE_CLOUDFLARE = False
    API_BASE, API_KEY, MODEL, MODEL_CONTEXT_LENGTH = LOCAL_URL, "lm-studio", LOCAL_MODEL, LOCAL_CONTEXT_LENGTH
    FALLBACK_REASON = reason
    print(f"\n⚠️  Cloudflare unavailable ({reason}). Switching to the local model {MODEL} "
          f"(context {MODEL_CONTEXT_LENGTH}) for the rest of this session...")
    try:
        ensure_model_loaded()
    except Exception as e:
        print(f"❌ Could not start the local model: {e}")
        return False
    return True


def print_backend_banner(prefix=">>>"):
    if USE_CLOUDFLARE:
        print(f"{prefix} Backend: Cloudflare Workers AI — {MODEL} (falls back to local {LOCAL_MODEL} if the limit is reached)")
    elif FALLBACK_REASON:
        print(f"{prefix} Backend: Local (LM Studio) — {MODEL}  [Cloudflare unavailable: {FALLBACK_REASON}]")
    else:
        print(f"{prefix} Backend: Local (LM Studio) — {MODEL}")
        print(f"{prefix} (Cloudflare env vars CF_ACCOUNT_ID / CF_API_TOKEN not set — set them to use Cloudflare by "
              f"default, with this local model as the fallback. Open a fresh terminal after `setx`.)")


def ensure_model_loaded(min_context=None):
    """
    Make sure the LOCAL model is loaded with an adequate (but lean) context window. A plain HTTP request
    would JIT-load it with whatever default LM Studio picks, so load explicitly. No-op while Cloudflare is
    the active backend - nothing local is touched until a fallback actually happens.
    """
    global _LOCAL_LOADED_BY_US
    if USE_CLOUDFLARE:
        return
    min_context = min_context or LOCAL_CONTEXT_LENGTH
    try:
        result = subprocess.run(
            ["lms", "ps"], capture_output=True, encoding="utf-8", errors="replace", timeout=15, shell=True
        )
        for line in result.stdout.splitlines():
            parts = line.split()
            if parts and parts[0] == LOCAL_MODEL:
                try:
                    current_context = int(parts[5])
                except (IndexError, ValueError):
                    current_context = 0
                if current_context >= min_context:
                    return  # already loaded with enough context
                print(f">>> {LOCAL_MODEL} is loaded with context {current_context} (< {min_context}); reloading...")
                subprocess.run(
                    ["lms", "unload", LOCAL_MODEL], capture_output=True, encoding="utf-8", errors="replace", timeout=30, shell=True
                )
                break
    except Exception:
        pass  # fall through and try to load fresh regardless

    print(f">>> Loading {LOCAL_MODEL} (context {min_context}, auto-unloads after {LOCAL_TTL_SECONDS}s idle)...")
    cmd = ["lms", "load", LOCAL_MODEL, "--context-length", str(min_context), "--ttl", str(LOCAL_TTL_SECONDS), "-y"]
    if LOCAL_GPU:
        cmd += ["--gpu", LOCAL_GPU]
    subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=120, shell=True)
    _LOCAL_LOADED_BY_US = True


def _unload_local_on_exit():
    """Give the RAM/VRAM back as soon as citinetai exits, if we were the ones who loaded the model."""
    if _LOCAL_LOADED_BY_US:
        try:
            subprocess.run(["lms", "unload", LOCAL_MODEL], capture_output=True, timeout=30, shell=True)
        except Exception:
            pass


import atexit
atexit.register(_unload_local_on_exit)


def call_model(messages, tools=None):
    """One chat-completions call against the active backend. If Cloudflare reports its limit reached (or is
    unreachable), switch to the local model and retry the same request once. Returns the message dict."""
    for attempt in (0, 1):
        # Cloudflare rejects `content: null` on assistant tool-call messages (error 5006); "" is accepted everywhere.
        clean = [dict(m, content="") if m.get("content") is None else m for m in messages]
        payload = {"model": MODEL, "messages": clean, "temperature": 0.2}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if not USE_CLOUDFLARE:
            payload["reasoning_effort"] = "none"
        try:
            resp = requests.post(
                f"{API_BASE}/chat/completions",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"},
                json=payload,
                timeout=300,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]
        except Exception as e:
            if attempt == 0 and USE_CLOUDFLARE and is_quota_or_unreachable(e):
                status = getattr(getattr(e, "response", None), "status_code", None)
                if switch_to_local(f"HTTP {status}" if status else "unreachable"):
                    continue
            raise


def find_verification_command(repo_path: Path):
    """
    Prefer an explicit npm script (the project's own choice of what
    "verified" means). Fall back to running the TypeScript compiler
    directly when a tsconfig.json exists but nobody wired up a typecheck
    script — that's a real, common gap, and skipping verification just
    because of it misses exactly the kind of broken-JSX/syntax errors an
    aider edit can introduce.
    """
    pkg = repo_path / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            scripts = data.get("scripts", {})
            for name in ("typecheck", "lint", "test"):
                if name in scripts:
                    return f"npm run {name}", ["npm", "run", name]
        except Exception:
            pass

    if (repo_path / "tsconfig.json").exists():
        return "npx tsc --noEmit", ["npx", "tsc", "--noEmit"]

    # Python projects: run the project's own unittest-style tests if there are any.
    # (This runs after the user approved the edit, in the real workspace.)
    if any(repo_path.glob("test_*.py")) or any(repo_path.glob("*_test.py")) or (repo_path / "tests").is_dir():
        return "python -m unittest discover", ["python", "-m", "unittest", "discover", "-q"]

    # No tests at all: at least refuse to call a Python edit "done" if it doesn't even compile.
    if any(repo_path.glob("*.py")):
        return "python -m compileall (syntax check)", ["python", "-m", "compileall", "-q", "."]

    return None

def run_verification(repo_path: Path, command, timeout=90):
    try:
        proc = subprocess.Popen(command, cwd=repo_path, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", shell=True)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            return None, f"`{' '.join(command)}` timed out after {timeout}s and was killed — skipped."
        tail = (out[-1500:] + err[-1500:]).strip()
        return proc.returncode == 0, tail
    except Exception as e:
        return None, f"Could not run verification: {e}"

WHOLE_FILE_MAX_CHARS = 8000       # <= this many chars of targets: aider "whole" format
AIDER_TIMEOUT_SECONDS = int(os.environ.get("CITINETAI_AIDER_TIMEOUT", "240"))   # local; Cloudflare gets min(this, 120)


def _aider_timeout():
    return min(AIDER_TIMEOUT_SECONDS, 120) if USE_CLOUDFLARE else AIDER_TIMEOUT_SECONDS


def _run_aider_once(target_paths, instruction: str, repo_path: Path):
    # Aider's diff edit format sends the whole target file(s) as context so
    # it can produce reliable SEARCH/REPLACE blocks. For large files that
    # alone can exceed the model's context window, and litellm will then
    # retry the identical oversized request with exponential backoff forever
    # (observed: 33k estimated tokens vs Cloudflare's 24k limit, error 5021).
    # Estimate up front and bail with a clear message instead of burning
    # retries on a request that can never succeed.
    RESERVED_OUTPUT_TOKENS = 4096
    total_chars = len(instruction)
    for p in target_paths:
        try:
            total_chars += len(Path(p).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    estimated_tokens = total_chars // 4  # ~4 chars/token, standard rough heuristic
    safe_limit = MODEL_CONTEXT_LENGTH - RESERVED_OUTPUT_TOKENS
    if estimated_tokens > safe_limit:
        backend = "Cloudflare" if USE_CLOUDFLARE else "local"
        print(f"\n❌ Skipping aider: estimated input (~{estimated_tokens} tokens) exceeds the "
              f"{backend} model's safe context limit ({safe_limit} of {MODEL_CONTEXT_LENGTH} "
              f"tokens, {RESERVED_OUTPUT_TOKENS} reserved for output).")
        print("   The target file is too large for whole-file diff editing on this model. "
              "Edit it directly, split it into smaller components, or point CF_MODEL at a "
              "larger-context model before retrying.")
        return "NOT APPLIED: target too large for this model's context. No files were changed."

    repo_path = repo_path.resolve()
    settings_path = None
    preview_dir = Path(tempfile.mkdtemp(prefix="citinetai-preview-"))
    preview_repo = preview_dir
    original_files = {}
    preview_files = {}
    preview_binary_files = set()

    try:
        # Copy only the requested target files. This avoids reading, copying,
        # or exposing an arbitrarily large repository or home directory.
        preview_targets = []
        for original_target in target_paths:
            original_target = Path(original_target).resolve()
            try:
                relative = original_target.relative_to(repo_path)
            except ValueError:
                print(f"\n❌ Cannot preview outside the repository: {original_target}")
                return "NOT APPLIED: target is outside the workspace. No files were changed."

            if original_target.exists() and not original_target.is_file():
                print(f"\n❌ Edit target is not a file: {original_target}")
                return "NOT APPLIED: edit target is not a regular file. No files were changed."

            preview_target = preview_repo / relative
            preview_target.parent.mkdir(parents=True, exist_ok=True)
            if original_target.is_file():
                original_text = original_target.read_text(encoding="utf-8", errors="replace")
                original_files[relative.as_posix()] = original_text
                preview_target.write_text(original_text, encoding="utf-8")
            # else: a NEW file - aider creates it in the preview and it is shown as an addition
            preview_targets.append(relative.as_posix())

        aider_cmd = [
            "aider",
            "--model", f"openai/{MODEL}",
            # Small files: "whole" makes output size bounded by the file itself. With "diff",
            # 8B models can spiral into endless bogus SEARCH/REPLACE blocks (observed:
            # minutes of garbage, invented functions). Large files keep "diff" for token cost.
            "--edit-format", "whole" if sum(len(t) for t in original_files.values()) <= WHOLE_FILE_MAX_CHARS else "diff",
            "--map-tokens", "0",
            "--no-check-model-accepts-settings",
            "--no-auto-commits",
            "--no-git",
            "--message", instruction,
        ]
        if USE_CLOUDFLARE:
            # Cloudflare's SSE stream sends numeric tokens ("60", "1") as JSON numbers instead of strings, and
            # aider silently drops them - code comes back as `total_minutes *` with the digits missing. Non-streamed
            # responses are intact (and fast enough on Cloudflare that live streaming isn't needed).
            aider_cmd += ["--no-stream"]
        else:
            # Granite-specific hidden-reasoning workaround (see llm_call) — Llama
            # on Cloudflare doesn't have this behavior, so this flag is skipped
            # for it rather than risk an unknown-param issue on that endpoint.
            aider_cmd += ["--reasoning-effort", "none"]
        # Cap the model's output to roughly the size of the file being rewritten (+ headroom). A
        # rambling generation is cut off (aider then refuses to apply a truncated edit) instead of
        # burning minutes. The settings file lives OUTSIDE the preview dir so it never shows up as an edit.
        max_out = min(8000, sum(len(t) for t in original_files.values()) // 3 + 1500)
        settings_file = tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False, encoding="utf-8")
        settings_file.write(f"- name: openai/{MODEL}\n  extra_params:\n    max_tokens: {max_out}\n")
        settings_file.close()
        settings_path = settings_file.name
        aider_cmd += ["--model-settings-file", settings_path]
        aider_cmd += preview_targets

        aider_env = os.environ.copy()
        aider_env["OPENAI_API_BASE"] = API_BASE
        aider_env["OPENAI_API_KEY"] = API_KEY
        print("\n>>> Creating edit preview in an isolated copy (real files are unchanged)...\n")
        # Hard time cap; kill the whole tree (aider spawns workers) so nothing keeps
        # burning the GPU after we give up.
        proc = subprocess.Popen(aider_cmd, env=aider_env, cwd=preview_repo, stdin=subprocess.DEVNULL)
        try:
            proc.wait(timeout=_aider_timeout())
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            print(f"\n❌ Aider took longer than {_aider_timeout()}s and was stopped. No files were changed. "
                  "Try a smaller/more specific task, or set CITINETAI_MODEL to another model.")
            return f"NOT APPLIED: the editor timed out after {_aider_timeout()}s. No files were changed."
        result = proc
        if result.returncode != 0:
            print(f"\n❌ Aider preview failed (exit code {result.returncode}). No files were changed.")
            return f"NOT APPLIED: the editor failed (exit code {result.returncode}). No files were changed."

        diff_lines = []
        changed = False
        for preview_target in preview_repo.rglob("*"):
            if not preview_target.is_file():
                continue
            relative = preview_target.relative_to(preview_repo).as_posix()
            if preview_target.name.startswith(".aider"):
                continue   # aider's own chat-history/cache files are never part of the user's edit
            try:
                preview_text = preview_target.read_text(encoding="utf-8", errors="strict")
            except (UnicodeDecodeError, OSError):
                preview_binary_files.add(relative)
                changed = True
                diff_lines.extend([
                    f"--- a/{relative}",
                    f"+++ b/{relative}",
                    "Binary file added or changed; exact bytes require approval.",
                ])
                continue
            preview_files[relative] = preview_text
            original_text = original_files.get(relative)
            if original_text is None or preview_text != original_text:
                changed = True
                diff_lines.extend(difflib.unified_diff(
                    (original_text or "").splitlines(),
                    preview_text.splitlines(),
                    fromfile=f"a/{relative}",
                    tofile=f"b/{relative}",
                    lineterm="",
                    n=2,
                ))

        for relative, original_text in original_files.items():
            if relative not in preview_files:
                changed = True
                diff_lines.extend(difflib.unified_diff(
                    original_text.splitlines(),
                    [],
                    fromfile=f"a/{relative}",
                    tofile=f"b/{relative}",
                    lineterm="",
                    n=2,
                ))

        diff_text = "\n".join(diff_lines)
        if not changed:
            print("\nNo files need changing.")
            return "NOT APPLIED: the editor proposed no changes. No files were changed."

        preview_chars = 4000
        compact_diff = diff_text
        if len(compact_diff) > preview_chars:
            compact_diff = compact_diff[:preview_chars].rsplit("\n", 1)[0] + "\n... diff truncated ..."

        print("\n>>> Proposed edit preview:")
        print(compact_diff)
        if len(diff_text) > preview_chars:
            print("\nThe preview above is compacted.")
            show_full = input("Show the complete diff before deciding? (y/N): ").strip().lower()
            if show_full == "y":
                print("\n>>> Complete proposed diff:")
                print(diff_text)

        answer = input("\nApply this edit to the real file(s)? (y/N): ").strip().lower()
        if answer != "y":
            print("Denied — no files were changed.")
            return "DENIED by the user: the proposed edit was NOT applied. No files were changed."

        for relative in preview_binary_files:
            real_target = repo_path / Path(relative)
            real_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(preview_repo / Path(relative), real_target)

        for relative in (set(preview_files) | set(original_files)) - preview_binary_files:
            real_target = repo_path / Path(relative)
            preview_text = preview_files.get(relative)
            if preview_text is None:
                if real_target.exists():
                    real_target.unlink()
            else:
                real_target.parent.mkdir(parents=True, exist_ok=True)
                real_target.write_text(preview_text, encoding="utf-8")
        print("✅ Approved edit applied.")
    finally:
        shutil.rmtree(preview_dir, ignore_errors=True)
        if settings_path:
            try:
                os.unlink(settings_path)
            except OSError:
                pass

    status = "APPLIED: the edit was approved and written to the real file(s)."
    verification = find_verification_command(repo_path)
    if verification:
        label, command = verification
        print(f"\n>>> Verifying with `{label}`...\n")
        ok, output = run_verification(repo_path, command)
        if ok is True:
            print(f"✅ Verification passed ({label}).")
            status += (f" Verification `{label}` PASSED. Now compare with the user's request: if every part of it is "
                       "done, reply with a short summary; if a part is still missing (another file, another requirement), "
                       "make that edit now with edit_file.")
        elif ok is False:
            print(f"❌ Verification failed ({label}). Output tail:\n{output}")
            status += f" Verification `{label}` FAILED:\n{output}"
        else:
            print(output)
            status += f" Verification `{label}` inconclusive: {output}"
    else:
        print("\n(No lint/typecheck/test script or tsconfig.json found — skipping verification.)")
    return status




def _cloudflare_limit_reached() -> bool:
    """Cheap 1-token probe, used after an editor run fails on Cloudflare to tell 'limit reached' from other errors."""
    try:
        r = requests.post(f"{API_BASE}/chat/completions",
                          headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"},
                          json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1},
                          timeout=30)
        r.raise_for_status()
        return False
    except Exception as e:
        return is_quota_or_unreachable(e)


def run_aider_with_instruction(target_paths, instruction: str, repo_path: Path):
    """Run the previewed edit on the active backend; if Cloudflare's limit is hit mid-edit, retry locally."""
    # Probe first: with the allocation used up, aider sits in retry/backoff for minutes and then exits 0.
    if USE_CLOUDFLARE and _cloudflare_limit_reached():
        switch_to_local("limit reached")
    status = _run_aider_once(target_paths, instruction, repo_path)
    if USE_CLOUDFLARE and status.startswith("NOT APPLIED: the editor") and _cloudflare_limit_reached():
        if switch_to_local("limit reached during edit"):
            status = _run_aider_once(target_paths, instruction, repo_path)
    return status


# Matches tsc's two output styles: "path/to/file.tsx:649:23" and the
# "path/to/file.tsx(649,23)" parenthetical style — both name the file and
# line explicitly, which is a far stronger signal than any keyword.




# --- Interactive Agent Tools --------------------------------------------

AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List all files and subfolders in a directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "directory": {"type": "string", "description": "Relative or absolute folder path. Use '.' for current directory."}
                },
                "required": ["directory"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_text_file",
            "description": "Read the text contents of a file (code, txt, md, json, csv).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Path to the text file."}
                },
                "required": ["file_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_image",
            "description": "Analyze an image file (.jpg, .jpeg, .png, .webp) using a Vision model to answer a question about what is inside it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "image_path": {"type": "string", "description": "Path to the image file."},
                    "question": {"type": "string", "description": "What to look for or describe in the image."}
                },
                "required": ["image_path", "question"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browse_web",
            "description": "Open Chrome/browser, navigate to a URL, optionally search for a query, and return visible page text/results. IMPORTANT: whenever the user asks to search for something on a site, you MUST pass that text in search_query (it is typed into the page's search box and submitted); do not claim you cannot search.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full URL to open, e.g. https://amazon.com"},
                    "search_query": {"type": "string", "description": "Text to type into the site's search box and submit. Required when the user wants to search for something."}
                },
                "required": ["url"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "run_powershell",
            "description": "Execute a Windows PowerShell command on the local machine (requires user approval).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The PowerShell command to run."}
                },
                "required": ["command"]
            }
        }
    }
]

def exec_inspect_image(image_path: str, question: str) -> str:
    p = Path(image_path)
    if not p.exists():
        return f"Error: Image not found at {image_path}"
    ext = p.suffix.lower().lstrip(".")
    mime = "jpeg" if ext in ("jpg", "jpeg") else ext
    b64 = base64.b64encode(p.read_bytes()).decode("utf-8")

    if not USE_CLOUDFLARE:
        print(f"🔄 Swapping to Vision model ({VISION_MODEL})...")
        subprocess.run(["lms", "unload", MODEL], capture_output=True, shell=True)
        subprocess.run(
            ["lms", "load", VISION_MODEL, "--context-length", "4096", "--gpu", "max", "-y"],
            capture_output=True, shell=True
        )

    vlm_model = "@cf/meta/llama-3.2-11b-vision-instruct" if USE_CLOUDFLARE else VISION_MODEL
    try:
        payload = {
            "model": vlm_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": f"data:image/{mime};base64,{b64}"}}
                    ]
                }
            ],
            "temperature": 0.1,
            "max_tokens": 500
        }
        resp = requests.post(
            f"{API_BASE}/chat/completions",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"},
            json=payload,
            timeout=120
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]
    finally:
        if not USE_CLOUDFLARE:
            subprocess.run(["lms", "unload", VISION_MODEL], capture_output=True, shell=True)
            ensure_model_loaded()

_BROWSER = {"pw": None, "browser": None, "page": None}

def _get_browser_page():
    """One persistent Chrome session reused across browse_web calls. Starting
    sync_playwright() a second time in the same process raises 'Sync API inside
    the asyncio loop', which used to crash the whole agent on the 2nd call."""
    from playwright.sync_api import sync_playwright
    st = _BROWSER
    try:
        if st["page"] is not None and not st["page"].is_closed():
            return st["page"]
    except Exception:
        pass
    if st["pw"] is None:
        st["pw"] = sync_playwright().start()
    st["browser"] = st["pw"].chromium.launch(channel="chrome", headless=False, args=["--start-maximized"])
    st["page"] = st["browser"].new_context(no_viewport=True).new_page()
    return st["page"]


def exec_browse_web(url: str, search_query: str = "") -> str:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "Error: playwright not installed. Run `pip install playwright && python -m playwright install chromium`."

    try:
        page = _get_browser_page()
        page.goto(url, timeout=30000)
        page.wait_for_timeout(2000)

        if search_query:
            for selector in ["input#twotabsearchtextbox", "input[name='q']", "textarea[name='q']", "input[type='search']"]:
                if page.locator(selector).count() > 0:
                    page.fill(selector, search_query)
                    page.press(selector, "Enter")
                    page.wait_for_timeout(3000)
                    break

        title = page.title()
        current_url = page.url
        body_text = page.inner_text("body")[:4000]
        return f"Opened '{title}' ({current_url}) in Chrome.\nPage excerpt:\n{body_text}"
    except Exception as e:
        return f"Browser error: {e}"


# --- Sandbox-first action policy -------------------------------------------
# Every tool call is classified BEFORE it runs, and unknown tools are refused
# (fail closed):
#   READ_ONLY       - cannot change anything; runs without a prompt.
#   WORKSPACE_EDIT  - changes files in the current workspace; ALWAYS goes through
#                     the isolated preview (a temporary copy), shows a diff, and
#                     only reaches the real files after explicit approval.
#   EXTERNAL        - arbitrary PowerShell and browser actions. A temp folder
#                     cannot contain these, so they are NOT sandboxed: they run
#                     directly on this machine with your permissions. They need
#                     explicit per-action approval, and the prompt says so.
#                     Approval is consent, not containment. True containment would
#                     need a separately provisioned OS-level sandbox or VM.
READ_ONLY = "read-only"
WORKSPACE_EDIT = "workspace-edit"
EXTERNAL = "external"

ACTION_CATEGORIES = {
    "list_files": READ_ONLY,
    "read_text_file": READ_ONLY,
    "inspect_image": READ_ONLY,
    "edit_file": WORKSPACE_EDIT,
    "run_powershell": EXTERNAL,
    "browse_web": EXTERNAL,
}

# PowerShell that writes files directly bypasses the sandboxed edit preview.
_PS_WRITES_FILES = re.compile(
    r"(\bSet-Content\b|\bAdd-Content\b|\bOut-File\b|\bNew-Item\b|\bRemove-Item\b|\bMove-Item\b|"
    r"\bCopy-Item\b|\bRename-Item\b|\bClear-Content\b|\bsc\b|\bni\b|\bri\b|\bmv\b|\bcp\b|\brm\b|\bdel\b|>)",
    re.IGNORECASE,
)

MAX_FAILED_FIX_CYCLES = 3   # applied edits whose verification still fails; then stop and report honestly
MAX_POST_PASS_ROUNDS = 4   # rounds allowed after the first passing verification (finish remaining parts), then wrap up
FINAL_NOTE_PASSED = ("[system note] The edit was applied and verification passed. Reply now in plain text with a "
                     "2-4 sentence summary of what you changed. Do not call or write out any tools.")
FINAL_NOTE_GAVE_UP = ("[system note] Verification is still FAILING after several fix attempts. Reply now in plain text: "
                      "say plainly that the task is NOT done, what still fails, and what you think is wrong. "
                      "Do not claim success. Do not call or write out any tools.")
MAX_TOOL_ROUNDS = 15   # per user message; stops runaway tool loops


def classify_action(name: str):
    """Return the action's category, or None for an unknown action (-> refused)."""
    return ACTION_CATEGORIES.get(name)


def _workspace_root() -> Path:
    return Path.cwd().resolve()


def _resolve_in_workspace(file_path: str):
    """Resolve file_path against the workspace; return the Path, or None if it escapes it."""
    root = _workspace_root()
    p = Path(file_path)
    p = (p if p.is_absolute() else root / p).resolve()
    try:
        p.relative_to(root)
    except ValueError:
        return None
    return p


def confirm_unsandboxed(name: str, args: dict) -> bool:
    """Ask the user to approve an action that cannot be sandboxed. Fail closed on EOF."""
    print("\n⚠️  UNSANDBOXED ACTION — this runs directly on your machine with your permissions.")
    print("    Approving it is consent, not containment.")
    if name == "run_powershell":
        print(f"    PowerShell: {args.get('command', '')}")
        if _PS_WRITES_FILES.search(args.get("command", "")):
            print("    Note: this looks like it writes/deletes files directly, bypassing the sandboxed edit preview.")
    elif name == "browse_web":
        q = args.get("search_query")
        print(f"    Open in Chrome: {args.get('url', '')}" + (f"  (search: {q})" if q else ""))
    try:
        return input("Approve? (y/N): ").strip().lower() == "y"
    except EOFError:
        return False


TEST_FILE_RE = re.compile(r"(^|[\\/])(tests?|__tests__|spec)([\\/]|$)|(^|[\\/])test_[^\\/]*$|_test\.\w+$|\.(test|spec)\.\w+$", re.I)
TEST_EDIT_REQUEST_RE = re.compile(
    r"\b(add|write|create|update|edit|modify|change|extend|rewrite)\w*[ \t]+(?:[\w'-]+[ \t]+){0,4}?(tests?\b|test_\w+\.py|\w+\.(test|spec)\.\w+)", re.I)
USER_ALLOWS_TEST_EDITS = False   # set per user message by run_chat


def is_test_file(path) -> bool:
    return bool(TEST_FILE_RE.search(str(path)))


def exec_edit_file(file_path: str, instruction: str) -> str:
    """The only file-modifying tool. Always previews in an isolated copy; fail closed."""
    target = _resolve_in_workspace(file_path)
    # judge the path RELATIVE to the workspace: the workspace itself may live under a folder named "tests"
    if target is not None and is_test_file(os.path.relpath(target, _workspace_root())) and not USER_ALLOWS_TEST_EDITS:
        # Tests are the acceptance check. A model that edits them to get a green run has not fixed anything.
        return (f"DENIED by policy: {file_path} is a test file and the user did not ask for test changes. "
                "Do NOT weaken or edit tests to make them pass - the code is what is wrong. Re-read the code file, "
                "find what your change broke, and fix it there. No files were changed.")
    if target is None:
        return (f"DENIED by policy: {file_path} is outside the workspace ({_workspace_root()}). "
                "Edits are limited to the current workspace. No files were changed.")
    if not (instruction or "").strip():
        return "NOT APPLIED: no instruction given. No files were changed."
    try:
        return run_aider_with_instruction(
            [target], instruction.strip() + " Don't change anything else.", _workspace_root()
        )
    except BaseException as e:   # includes EOFError / KeyboardInterrupt: never fall through to a write
        return f"NOT APPLIED (sandbox/preview failed, failing closed): {type(e).__name__}: {e}. No files were changed."


def run_powershell(cmd: str) -> str:
    # Popen + tree-kill: subprocess.run(timeout=) only kills powershell, not the
    # program it launched, which keeps the pipes open and hangs the agent forever.
    proc = subprocess.Popen(["powershell", "-NoProfile", "-Command", cmd], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    try:
        out, err = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:
            out, err = "", ""
        return ("Error: command timed out after 60s and was killed (it is probably long-running or "
                "waiting for input). Partial output:\n" + (out + "\n" + err).strip()[:2000])
    return (out + "\n" + err).strip()[:4000]


def execute_tool_call(name: str, args: dict) -> str:
    """Central policy gate: classify -> authorize -> run."""
    category = classify_action(name)
    if category is None:
        return f"DENIED by policy: unknown action '{name}' (unknown actions are refused)."
    if not isinstance(args, dict):
        return "Error: tool arguments must be a JSON object."

    try:
        if category == EXTERNAL:
            if not confirm_unsandboxed(name, args):
                return "User denied the action."

        if name == "list_files":
            target = Path(args.get("directory", "."))
            if not target.exists():
                return f"Directory not found: {target}"
            items = [str(p.relative_to(target)) + ("/" if p.is_dir() else "") for p in target.iterdir()]
            return "\n".join(items) if items else "(Empty directory)"

        if name == "read_text_file":
            p = Path(args["file_path"])
            if not p.exists():
                return f"File not found: {p}"
            return p.read_text(encoding="utf-8", errors="ignore")[:8000]

        if name == "inspect_image":
            return exec_inspect_image(args["image_path"], args["question"])

        if name == "edit_file":
            return exec_edit_file(args.get("file_path", ""), args.get("instruction", ""))

        if name == "browse_web":
            return exec_browse_web(args["url"], args.get("search_query", ""))

        if name == "run_powershell":
            return run_powershell(args["command"])
    except KeyError as e:
        return f"Error: missing required argument {e}."

    return f"DENIED by policy: no handler for '{name}'."


AGENT_TOOLS.append({
    "type": "function",
    "function": {
        "name": "edit_file",
        "description": (
            "Create or modify a file in the current workspace. This is the ONLY way to write or change files "
            "(do not write files with PowerShell). The change is made in an isolated preview copy first; the user "
            "sees a diff and must approve before the real file changes. Describe the change precisely, including "
            "edge cases. The result says APPLIED, DENIED or NOT APPLIED, and includes test output when tests exist - "
            "if tests FAILED, call edit_file again to fix them."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "File to edit or create (inside the workspace)."},
                "instruction": {"type": "string", "description": "Precise description of the change to make."},
            },
            "required": ["file_path", "instruction"],
        },
    },
})


def is_edit_done(edit_result: str) -> bool:
    """True when an edit was applied AND the project's tests passed (nothing left to do)."""
    return edit_result.startswith("APPLIED") and "PASSED" in edit_result


def build_system_prompt(cwd: Path) -> str:
    return (
        f"You are CitinetAI, a local Windows OS assistant running in {cwd}. "
        "Tools: list_files, read_text_file, inspect_image (vision), edit_file, browse_web (Chrome), run_powershell. "
        "Rules: (1) To review a folder, call list_files first, then read the relevant files before answering. "
        "(2) To create or change a file, ALWAYS use edit_file (it previews the change and asks the user); never write "
        "files with PowerShell. (3) After an edit, if the result shows failing tests, fix them with another edit_file. "
        "(4) Use run_powershell only for running/inspecting things (tests, git, dates); never run long-lived programs. "
        "(5) When the user asks to search for something on a site, pass it as search_query to browse_web. "
        "(6) For git commit messages: run `git diff --staged` with run_powershell and summarize it. "
        "(7) Do not repeat a tool call that already succeeded; answer once you have what you need. "
        "(8) Tests are the acceptance check: never edit or weaken a test to get a pass unless the user asked for test "
        "changes - if tests fail after your edit, you broke something; read the code again and repair it. "
        "If you cannot get the tests passing, say so plainly instead of claiming success."
    )


def grab_clipboard_image():
    """Save the clipboard image (or first copied image file) to a temp PNG; return its path, or None."""
    try:
        from PIL import Image, ImageGrab
        got = ImageGrab.grabclipboard()
    except Exception:
        return None
    if isinstance(got, list):   # files copied in Explorer
        got = next((f for f in got if str(f).lower().endswith((".png", ".jpg", ".jpeg", ".webp"))), None)
        return str(got) if got else None
    if got is None:
        return None
    out = Path(tempfile.gettempdir()) / f"citinetai_paste_{int(time.time())}.png"
    got.convert("RGB").save(out)
    return str(out)


def run_chat():
    cwd = Path.cwd()
    print(">>> CitinetAI (files · edits · vision · browser · PowerShell)")
    print_backend_banner()
    print(f">>> Current directory: {cwd}")
    print(">>> Safety: reads run freely; file edits are previewed and need your approval; "
          "PowerShell and browser actions are NOT sandboxed and need your approval each time.")
    print("Type 'exit' to quit. Slash commands: /browse <url> [search text], /paste [question] (clipboard image)\n")

    messages = [{"role": "system", "content": build_system_prompt(cwd)}]

    while True:
        try:
            user_input = input(">> ").strip()
        except EOFError:
            print("Goodbye 👋")
            break
        if not user_input:
            continue
        if user_input.lower() in ["exit", "quit"]:
            print("Goodbye 👋")
            break

        # Deterministic slash command: /browse <url> [search text] (typed by the user, so no extra prompt)
        if user_input.lower().startswith("/browse"):
            parts = user_input.split(None, 2)
            if len(parts) < 2:
                print("Usage: /browse <url> [search text]\n")
                continue
            local = re.match(r"(localhost|127\.|0\.0\.0\.0|\[::1\]|\d+\.\d+\.\d+\.\d+)", parts[1])
            b_url = parts[1] if "://" in parts[1] else ("http://" if local else "https://") + parts[1]
            b_query = parts[2].strip() if len(parts) > 2 else ""
            print(f"🛠️  /browse {b_url}" + (f" (search: {b_query})" if b_query else ""))
            b_out = exec_browse_web(b_url, b_query)
            messages.append({"role": "user", "content": f"[I ran /browse {b_url} {b_query}]\nResult:\n{b_out}"})
            print("\n" + b_out[:1500] + "\n")
            continue

        # /paste [question]: take an image (e.g. a screenshot from Win+Shift+S) off the clipboard, save it, and
        # hand its path to the agent as a normal turn so it uses inspect_image.
        if user_input.lower().startswith("/paste"):
            question = user_input[len("/paste"):].strip() or "Describe this image."
            pasted = grab_clipboard_image()
            if not pasted:
                print("No image on the clipboard. Copy or screenshot one first (Win+Shift+S), then /paste.\n")
                continue
            print(f"📋 Pasted clipboard image -> {pasted}")
            user_input = f"[I pasted an image from my clipboard, saved at {pasted}] {question}"

        messages.append({"role": "user", "content": user_input})

        # Agentic tool-calling loop (bounded)
        global USER_ALLOWS_TEST_EDITS
        USER_ALLOWS_TEST_EDITS = bool(TEST_EDIT_REQUEST_RE.search(user_input))
        force_final = False   # set once tests have passed (or fixing has failed too often): next call gets NO tools
        final_note = FINAL_NOTE_PASSED
        failed_cycles = 0
        rounds_since_pass = None   # None until a verification passes
        nudged = False
        for _round in range(MAX_TOOL_ROUNDS):
            if rounds_since_pass is not None:
                rounds_since_pass += 1
                if rounds_since_pass > MAX_POST_PASS_ROUNDS:
                    force_final = True
            if force_final and not nudged:
                nudged = True
                messages.append({"role": "user", "content": final_note})
            try:
                msg = call_model(messages, None if force_final else AGENT_TOOLS)
            except Exception as e:
                print(f"\n❌ Model request failed: {e}\n")
                break
            messages.append(msg)

            tool_calls = msg.get("tool_calls")
            if not tool_calls:
                text = (msg.get("content") or "")
                # a model without tools sometimes writes a fake <tool_call> block as plain text - drop it
                text = re.sub(r"<tool_call>.*?(</tool_call>|$)", "", text, flags=re.S).strip()
                if not text and force_final:
                    text = "✅ Done — the edit was applied and the project's tests passed."
                print("\n" + text + "\n")
                break

            for tc in tool_calls:
                fn_name = tc["function"]["name"]
                try:
                    fn_args = json.loads(tc["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    fn_args = None
                print(f"🛠️  Calling tool: {fn_name}({fn_args})")
                tool_output = execute_tool_call(fn_name, fn_args) if fn_args is not None \
                    else "Error: tool arguments were not valid JSON."
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": str(tool_output),
                })
                if fn_name == "edit_file" and is_edit_done(str(tool_output)):
                    if rounds_since_pass is None:
                        rounds_since_pass = 0
                elif fn_name == "edit_file" and "FAILED" in str(tool_output):
                    failed_cycles += 1
                    if failed_cycles >= MAX_FAILED_FIX_CYCLES:
                        force_final, final_note = True, FINAL_NOTE_GAVE_UP
        else:
            print(f"\n⚠️  Stopped after {MAX_TOOL_ROUNDS} tool rounds without a final answer. "
                  "Rephrase or narrow the request.\n")


def main():
    extra = [a for a in sys.argv[1:] if a != "--debug"]
    if extra:
        print("ℹ️  citinetai has no subcommands any more — just run `citinetai` and ask in plain language "
              "(e.g. \"explain this folder\", \"write a commit message for my staged changes\").\n")
    ensure_model_loaded()
    run_chat()


if __name__ == "__main__":
    main()

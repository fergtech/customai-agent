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


def exec_edit_file(file_path: str, instruction: str) -> str:
    """The only file-modifying tool. Always previews in an isolated copy; fail closed."""
    target = _resolve_in_workspace(file_path)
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
        "(7) Do not repeat a tool call that already succeeded; answer once you have what you need."
    )


def run_chat():
    cwd = Path.cwd()
    print(">>> CitinetAI (files · edits · vision · browser · PowerShell)")
    print_backend_banner()
    print(f">>> Current directory: {cwd}")
    print(">>> Safety: reads run freely; file edits are previewed and need your approval; "
          "PowerShell and browser actions are NOT sandboxed and need your approval each time.")
    print("Type 'exit' to quit. Slash command: /browse <url> [search text]\n")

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

        messages.append({"role": "user", "content": user_input})

        # Agentic tool-calling loop (bounded)
        for _round in range(MAX_TOOL_ROUNDS):
            payload = {
                "model": MODEL,
                "messages": messages,
                "tools": AGENT_TOOLS,
                "tool_choice": "auto",
                "temperature": 0.2,
            }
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
                msg = resp.json()["choices"][0]["message"]
            except Exception as e:
                print(f"\n❌ Model request failed: {e}\n")
                break
            messages.append(msg)

            tool_calls = msg.get("tool_calls")
            if not tool_calls:
                print("\n" + (msg.get("content") or "").strip() + "\n")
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

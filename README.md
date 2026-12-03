# CitinetAI

A local-first, Windows command-line AI assistant. Run `citinetai` in any folder and ask in plain language: it can read your files, edit them (with a diff you approve), look at images and screenshots, browse the web in Chrome, and run PowerShell, with a permission prompt before anything that changes or leaves your machine.

```
>> explain this folder
>> fix the failing test in stats.py
>> /paste what error is this?
>> /browse localhost:3000 login
```

## Features

| Capability | How it works | Approval |
|---|---|---|
| **List / read files** | `list_files`, `read_text_file` | none (read-only) |
| **Edit files** | `edit_file` makes the change in an isolated preview copy, shows a diff, and only touches the real file after you say yes. If the project has tests, they run against the result and the agent fixes failures. | every edit |
| **Images & screenshots** | `inspect_image` sends a PNG/JPG/WebP to a vision model. `/paste` takes an image straight off your clipboard (e.g. Win+Shift+S). You can also mention a file path, including a quoted path with spaces. | none (read-only) |
| **Browse the web** | `browse_web` / `/browse <url> [search text]` drives a visible Chrome window via Playwright | every action |
| **PowerShell** | `run_powershell` for running tests, git, inspecting things. Writing files through PowerShell is blocked in favour of `edit_file`. | every command |

Safety model: reads run freely; edits are previewed; PowerShell and browser actions run directly on your machine with your permissions and need approval each time. Approval is consent, not containment. It is not a sandbox.

## Repo layout

| Path | What it is |
|---|---|
| `citinetai/` | the CLI (`citinetai.py`, `citinetai.bat`), plus `tests/` and `docs/` |
| `aiderai/` | standalone launchers (`aidercf.bat`, `aiderlm.bat`) that start [aider](https://aider.chat) against Cloudflare or LM Studio. They are optional and CitinetAI doesn't use them; they are handy for using aider directly with the same backends. |

## Requirements

- Windows 10/11, Python 3.10+
- `pip install requests pillow playwright aider-chat`. **[aider](https://aider.chat) must be on your PATH**: `edit_file` runs it to produce each edit in the preview copy. Playwright drives your installed Google Chrome; no browser download needed.
- **One** of these model backends:
  - **Cloudflare Workers AI** (default when configured): runs `@cf/meta/llama-3.3-70b-instruct-fp8-fast`, nothing loaded locally.
  - **LM Studio** with the `lms` CLI on your PATH: runs `granite-4.2-8b` locally, with `amoral-gemma3-12b-vision` swapped in for image inspection.

## Setup

1. Clone the repo and put the `citinetai/` folder on your `PATH`. `citinetai.bat` is the launcher. Edit the path inside it to point at where you cloned the repo:
   ```bat
   @echo off
   python "C:\path\to\customai\citinetai\citinetai.py" %*
   ```
2. (Recommended) Use Cloudflare as the primary backend. Set these once, then open a fresh terminal:
   ```bat
   setx CF_ACCOUNT_ID "your-account-id"
   setx CF_API_TOKEN  "your-workers-ai-token"
   ```
3. (Fallback / offline) In LM Studio, download `granite-4.2-8b` (and `amoral-gemma3-12b-vision` if you want local vision) and start the local server on port 1234.
4. Run `citinetai` from the folder you want to work in.

## Backend behaviour

- **Credentials set:** Cloudflare is used. If it refuses a request because the free allocation or rate limit is used up (HTTP 402/429) or it can't be reached, CitinetAI says so and **switches to the local model for the rest of the session**. Auth errors (401/403) do not trigger a fallback, so a bad token isn't hidden.
- **No credentials:** starts on the local model. The local model is loaded on demand with a lean context window and unloads itself when idle and when CitinetAI exits.

## Commands

| Input | What it does |
|---|---|
| any plain text | agent turn (up to 15 tool rounds) |
| `/paste [question]` | grab the clipboard image (or first copied image file) and ask about it; default question is "Describe this image." |
| `/browse <url> [search text]` | open a page in Chrome and read it; search text is typed into the page's search box |
| `exit` / `quit` | leave; unloads the local model if CitinetAI loaded it |
| `--debug` (flag) | extra diagnostics |

## Configuration

All optional environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `CF_ACCOUNT_ID`, `CF_API_TOKEN` | unset | enable Cloudflare as the primary backend |
| `CF_MODEL` | `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | Cloudflare model |
| `CITINETAI_URL` | `http://localhost:1234/v1` | local OpenAI-compatible server |
| `CITINETAI_MODEL` | `granite-4.2-8b` | local model id (as shown by `lms ps`) |
| `CITINETAI_LOCAL_CONTEXT` | `12288` | local context length |
| `CITINETAI_LOCAL_GPU` | LM Studio decides | `off`, `max`, or `0`-`1` |
| `CITINETAI_LOCAL_TTL` | `300` | seconds idle before the local model unloads |

## Benchmarks & tests

Benchmarks use the real model backend (they spend Cloudflare allocation) and independent checkers rather than the agent's own tests.

```bash
python citinetai/tests/edit_bench.py [filter]    # 10 "edit file X to meet objective Y" tasks
python citinetai/tests/image_bench.py [filter]   # screenshot / image understanding
python citinetai/tests/paste_bench.py [filter]   # /paste from the real clipboard + quoted-path paste
python citinetai/tests/run_tests.py              # scripted scenarios against a mock server (no model needed)
```

Latest run (2026-12-03, Cloudflare Llama 3.3 70B with local fallback available):

| Benchmark | Result |
|---|---|
| Edit mode | 9/10 on first run (avg 73s/task); the one miss (`bugfix_with_tests`) passed on re-run. The re-run's log shows a Cloudflare 429 and fallback to the local model. |
| Image / screenshot | 3/3 |
| Clipboard & path paste | 3/3 |

Timings are noisy: the edit and image benches ran at the same time, and Cloudflare rate limits can push a run onto the local model mid-session. `citinetai/docs/TEST_PLAN.md` has the longer test history.

**Note:** `paste_bench.py` overwrites your Windows clipboard.

## Known limitations

- Windows only (PowerShell, `lms`, Windows clipboard).
- `/paste` is covered by tests that put an image on the clipboard programmatically; it has not been tested against a live Win+Shift+S snip.
- Small local models sometimes make unrequested extra reads or give up on a search; the 70B Cloudflare model is noticeably more reliable.
- `citinetai/docs/TEST_PLAN.md` still describes older subcommands (`fast`, `explain-file`, etc.) that no longer exist. CitinetAI is now a single conversational mode.

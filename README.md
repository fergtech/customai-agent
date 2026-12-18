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
| **Browse the web** | just ask ("browse ferg.tech and summarize what it's about"). `browse_web` opens the page in a visible Chrome window via Playwright and returns its main text, its links and its numbered form fields, so the agent can follow About / Careers / project links on its own. The scheme is optional. | once per site per session |
| **Fill in and submit web forms** | `browser_fill`, `browser_upload`, `browser_click`, `browser_submit`: e.g. "go to its careers page and apply for the Robotics Engineer job with my resume at C:\\...\\resume.pdf". See *Forms and applications* below. | typing, uploading and submitting each ask, every time |
| **General questions** | ask anything unrelated to the folder ("what's the best way to build an IDE in 2026?"): no tools are used, answers are kept short (~250 words), time-sensitive questions open with a caveat that the model's knowledge may be out of date, and live facts (prices, news, latest versions) are looked up with `browse_web` (a DuckDuckGo search page) instead of guessed. If the model wrongly says it can't browse, it is corrected once. Then say "build it here" and it builds in the current folder from the conversation so far. | none for chat; the site approval above for lookups |
| **Asks instead of guessing** | `ask_user` lets the agent stop and ask you for anything it wasn't given. | n/a |
| **PowerShell** | `run_powershell` for running tests, git, inspecting things. Writing files through PowerShell is blocked in favour of `edit_file`. | every command |

Safety model: reads run freely; edits are previewed; PowerShell and browser actions run directly on your machine with your permissions and need approval (a site is approved once per session; typing, uploading and submitting always ask). Approval is consent, not containment. It is not a sandbox.

## Forms and applications

Ask in plain language and the agent works out the steps (open the site, find the page, read the form, fill it, upload your file, submit):

```
>> open acme.example in the browser, go to its careers page and apply for the Robotics Engineer job with my resume at C:\Users\me\resume.pdf
>> apply for it using this resume   (then Alt+V to attach a screenshot/photo of your resume)
```

**You stay in control.** The approval model:

| Step | What you see |
|---|---|
| Open a site | Asked once per site per session. Reading and following links on that site then don't ask again. A different site (including a redirect or a link that moves you) asks again. |
| Fill fields | One review listing every value, each marked `✓ from what you provided` or flagged. Nothing is typed until you say `y`. |
| Upload a file | The exact file path, size and target field. |
| Submit | The **live form read back from the page**: where it sends (URL and method), every field's current value, the attached file, and a warning for required fields that are empty. The agent can never submit on its own, and the review is read from the page, not from what the model says it did. |

**It will not invent facts.** This applies to the whole agent, with the job application as the case that enforces it:

- The agent's rules say never to make up details about you or anyone else, and never to claim an action worked unless the result says so.
- A value can only be typed into a form if it traces to something you provided: your own messages, a file or image you gave it (resume text is read from `.txt`, `.md`, `.pdf` and `.docx`; an image is read with the vision model), or an answer you typed when it asked. Web page text never counts as a source.
- Anything else is refused *before* you are even asked, and the agent is told to use `ask_user`. That covers short free text (phone, salary, employer...) and every choice: dropdowns, radio buttons and tick boxes (work authorization, demographic questions, agreeing to terms). Only a long free-text answer such as a cover letter can be written by the model, and it is flagged `⚠ written by the model` for you to read. Unticking a box and "N/A" are always fine.
- Passwords, card numbers and ID numbers are never typed by the agent: do that yourself in the Chrome window, then tell it to continue.
- Text on web pages is treated as data, not instructions.

**Where your data goes** follows the active model. With the local model nothing is sent to a cloud model; with Cloudflare, what you share with the agent (including resume text it reads) is sent to Cloudflare. Every fill and submit review says which one is in use, and `/model` shows it and switches it. Whatever you approve is of course sent to the website itself.

## How this relates to aider

CitinetAI uses [aider](https://aider.chat) for one thing: producing the new contents of a file when the agent edits code. It is a component, not the foundation.

**What aider does here.** Inside `edit_file`, CitinetAI copies the target files to a temporary folder and runs `aider --message "<instruction>"` there. CitinetAI then diffs the result, shows you the diff, and only writes to your real files after you approve. If your project has tests, they run next, and the agent is told to fix failures.

**What is deliberately switched off.** Aider runs with `--no-git`, `--no-auto-commits` and `--map-tokens 0`. So there are no automatic commits or `/undo`, no repository map, and no architect mode. Those are aider's strengths, and they would fight the preview-and-approve model, which has to work in folders that aren't git repositories.

**What is not aider.** The agent loop (tool calling, approvals, test-and-retry, the model fallback), browsing, filling and submitting web forms, image and clipboard understanding, PowerShell, `ask_user`, and the rules against inventing facts all live in CitinetAI. None of them involve aider.

**If you mainly want an AI pair programmer, use aider directly.** It has a repository map, git integration with undo, architect mode and much more tuning for code editing than CitinetAI does. CitinetAI is a general Windows assistant that can also edit files safely. The `aiderai/` launchers in this repo start aider against the same Cloudflare and LM Studio backends if you want both.

Aider is a heavy dependency that has needed workarounds (it exits 0 on a rate-limit error, Cloudflare's streaming drops digits from its output, and its diff format can spiral on small models), which is why small files use whole-file mode. It could be replaced by a thinner editor later; the edit benchmark (`tests/edit_bench.py`) is the guardrail for any such change.

## Repo layout

| Path | What it is |
|---|---|
| `citinetai/` | the CLI (`citinetai.py`, `citinetai.bat`), plus `tests/` and `docs/` |
| `aiderai/` | standalone launchers (`aidercf.bat`, `aiderlm.bat`) that start [aider](https://aider.chat) against Cloudflare or LM Studio. They are optional and CitinetAI doesn't use them; they are handy for using aider directly with the same backends. |

## Requirements

- Windows 10/11, Python 3.10+
- `pip install requests pillow playwright aider-chat rich prompt_toolkit pypdf`. (`rich` and `prompt_toolkit` are optional: without them the output and input line are plain text. `pypdf` is only needed to read PDF resumes.) **[aider](https://aider.chat) must be on your PATH**: `edit_file` runs it to produce each edit in the preview copy. Playwright drives your installed Google Chrome; no browser download needed.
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
- **You can switch at any time** with `/model`: `/model` shows what is active and where your data goes, `/model local` and `/model cloudflare` switch (handy once Cloudflare's allowance resets), and `/model <model-id>` picks another model on the active backend.

## Terminal UI

On a real terminal, what you type is amber after a `you ❯` prompt, answers sit under a teal `◆ CitinetAI` label as indented markdown with word-aware wrapping, tool calls are dimmed, a spinner shows while the model works, and edit diffs and approval prompts appear in bordered, colored panels. When output is piped or redirected (scripts, tests, CI) it prints the same plain text as always.

The `you ❯` prompt (on a real terminal; `>>` in plain mode) is a full line editor:

| Key | Action |
|---|---|
| Enter | send |
| Alt+Enter or Ctrl+J | new line (pasted multi-line text stays one message) |
| Up / Down, Ctrl+R | history, kept between sessions |
| Tab | complete `/paste` and `/browse` |
| Alt+V (or Ctrl+V) | attach the clipboard image to this message; the bottom bar shows `📎 1 image attached` |
| Alt+X | remove attached images |
| Ctrl+C | cancel the current line |
| Ctrl+D | quit |

Use Alt+V for images: Windows Terminal intercepts Ctrl+V for text paste, so it may never reach the app.

History is saved to `~/.citinetai_history` as plain text. Set `CITINETAI_NO_HISTORY=1` to keep it in memory only, or `CITINETAI_HISTORY` to move the file.

## Commands

| Input | What it does |
|---|---|
| any plain text | agent turn (up to 25 tool rounds) |
| `/paste [question]` | grab the clipboard image (or first copied image file) and ask about it; default question is "Describe this image." Asking in plain words ("can you see the image in my clipboard?") attaches it automatically when the clipboard really holds an image. |
| `/browse <url> [question]` | open a page in Chrome, then answer your question about it (`/browse ferg.tech what do they do?`). With no question it just shows the page. `/browse <url> search: <text>` types `<text>` into the site's search box instead. |
| `/model [local \| cloudflare \| <model-id>]` | show or change the active model (see Backend behaviour) |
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
| `CITINETAI_PLAIN` | unset | set to `1` (or set `NO_COLOR`) to turn off styled output and the line editor |
| `CITINETAI_HISTORY` | `~/.citinetai_history` | prompt history file |
| `CITINETAI_NO_HISTORY` | unset | set to `1` to not save history to disk |

## Benchmarks & tests

Benchmarks use the real model backend (they spend Cloudflare allocation) and independent checkers rather than the agent's own tests.

```bash
python citinetai/tests/edit_bench.py [filter]    # 10 "edit file X to meet objective Y" tasks
python citinetai/tests/image_bench.py [filter]   # screenshot / image understanding
python citinetai/tests/paste_bench.py [filter]   # /paste from the real clipboard + quoted-path paste
python citinetai/tests/browse_bench.py [filter]  # plain-language browsing against a local test site
python citinetai/tests/apply_bench.py [filter]   # "apply for this job with my resume" end to end against a local test site (nothing real is submitted)
python citinetai/tests/qa_bench.py [filter]      # open-ended questions, live-data honesty, chat-then-build, a long session
python -m unittest tests.test_browser_agent tests.test_trust tests.test_policy tests.test_ui_input tests.test_history tests.test_qa_guards   # 145 unit tests (run from citinetai/)
python citinetai/tests/run_tests.py              # scripted scenarios against a mock server (no model needed)
```

Latest run (2026-12-03, Cloudflare Llama 3.3 70B with local fallback available):

| Benchmark | Result |
|---|---|
| Edit mode | 9/10 on first run (avg 73s/task); the one miss (`bugfix_with_tests`) passed on re-run. The re-run's log shows a Cloudflare 429 and fallback to the local model. |
| Image / screenshot | 3/3 |
| Clipboard & path paste | 3/3 |
| Browse (plain language, local test site) | 4/4 |
| Apply (text resume, declined at review, image resume) | 3/3, run on the local granite model |
| Q&A (IDE in 2026, content creator, live price, chat-then-build, long session) | 5/5 on the local granite model (never run with Cloudflare as the model) |

Timings are noisy: the edit and image benches ran at the same time, and Cloudflare rate limits can push a run onto the local model mid-session. `citinetai/docs/TEST_PLAN.md` has the longer test history.

**Note:** `paste_bench.py` overwrites your Windows clipboard.

## Known limitations

- **Windows only** (PowerShell, `lms`, the Windows clipboard).
- **Not tried live:** `/paste` and Alt+V have not been tried against a live Win+Shift+S snip, and the prompt's look and key handling were tested with prompt_toolkit's pipe harness rather than a human at a real terminal.
- **Cloudflare free allocation runs out:** the free daily allowance (10,000 neurons) was exhausted during benchmarking. CitinetAI then falls back to the local model for the rest of the session, which works but is much slower on larger edits (a 5-test Pomodoro edit took 46s on Cloudflare and 339-735s on local granite). Edit benchmark accuracy was comparable on both (local 10/10, Cloudflare 9/10).
- **Forms are only proven on a local test site.** The apply flow has been tested end to end against a purpose-built local site (a real Chrome, a real model, 3/3), never against a real job board, and not with Cloudflare as the model. Real sites bring things it doesn't handle: logins and CAPTCHAs (you do those yourself in the Chrome window), forms inside iframes, multi-step wizards, custom dropdown widgets that aren't real `<select>` elements, and sites that need an account.
- **Browser:** `browse_web` launches its own Chrome window; it can't take over a tab you already have open.
- **Long conversations are summarized.** To stay inside the model's context (12k tokens locally), older turns are condensed into notes, oldest bulky tool output first; you are told when it happens. Details from early on can be lost or blurred. The long-session bench did not actually trigger compaction (the history never reached the limit), so that path is covered by unit tests only.
- **General answers can still be wrong.** The local 8B model gives shallow or partly invented specifics (library names, figures) and may drift from what it recommended when it builds (it recommended Express/FastAPI/SQLite and built plain HTML). Treat recommendations as a starting point; ask it to look things up.
- **Small models need more asking.** The local 8B model completed the flow, but only because the safeguards forced it to ask rather than assume; expect several questions. It sometimes makes unrequested extra reads.
- **Not a sandbox:** PowerShell and browser actions run directly on your machine (see Safety model). Only file edits are previewed in an isolated copy.

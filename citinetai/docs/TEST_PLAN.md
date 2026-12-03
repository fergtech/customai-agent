# citinetai test plan

CitinetAI has a single entry point: `citinetai` always opens the chat. The old subcommands (`fast`, `explain`,
`explain-file`, `explain-selection`, `commit`, `deep`, `deep-explain`, `chat`, `aider-task`) were removed in Round 6;
extra arguments just print a one-line note and are ignored (`--debug` still works).

## Test suites
| Suite | Command | Needs a real model? |
|---|---|---|
| Mock end-to-end | `python tests/run_tests.py` | no (scripted mock server) |
| Policy / sandbox unit tests | `python -m unittest tests.test_policy -v` | no |
| Prompt line (keys, history, completion, attachments) | `python -m unittest tests.test_ui_input -v` | no |
| Real-model tool calling | `python tests/real_agent_test.py [case ...]` | yes |
| Edit benchmark | `python tests/edit_bench.py [filter]` | yes |
| Image / screenshot benchmark | `python tests/image_bench.py [filter]` | yes |
| Clipboard / path paste benchmark | `python tests/paste_bench.py [filter]` | yes (overwrites the Windows clipboard) |
| Browse benchmark | `python tests/browse_bench.py [filter]` | yes (needs Chrome; uses a local test site) |
| Apply benchmark (resume -> job application) | `python tests/apply_bench.py [filter]` | yes (needs Chrome; local test site, nothing real submitted) |
| Browser actions + safety (real headless Chrome, local site) | `python -m unittest tests.test_browser_agent -v` | no |
| Provenance / ask_user / documents / site approval / `/model` | `python -m unittest tests.test_trust -v` | no |

Latest status: mock suite 7/7, unit tests 108/108 (policy 38, prompt line 20, browser agent 21, trust 29).

## Mock end-to-end suite (`tests/run_tests.py`)
- Each scenario runs through `cmd /c citinetai` (the real `citinetai.bat`), so PATH, the bat and arg forwarding are exercised.
- `tests/mock_server.py` is a scripted OpenAI-compatible server on `localhost:1235` standing in for LM Studio (which owns 1234).
  The Cloudflare env vars are removed so the local backend is chosen.
- `tests/fakebin/lms.bat` shadows `lms` so no real model is loaded onto the GPU.
- Every request the CLI sends is logged to `tests/requests.log`.

| # | Scenario | Expect |
|---|----------|--------|
| 1 | `citinetai`, stdin `exit` | banner, backend line, safety line, "Goodbye" |
| 2 | plain chat message | model reply printed |
| 3 | legacy subcommand (`citinetai explain-file x.py`) | "no subcommands" note, still opens the chat, exits cleanly |
| 4 | `citinetai --debug` | starts and exits cleanly |
| 5 | **Agentic**: prompt triggers list_files -> read_text_file -> run_powershell, user approves | each tool called, real file contents and PowerShell output reach the final answer; PowerShell prompt says UNSANDBOXED |
| 6 | **Agentic**: PowerShell denied | "User denied the action", loop still finishes |
| 7 | **Agentic**: EOF at the approval prompt | fails closed (denied), no crash |

## Not covered by the mock suite (needs a real model / browser)
- Real model quality and tool-call formatting (granite, Cloudflare Llama): see the real-model test and benchmarks below.
- `inspect_image` (vision) and the `/paste` clipboard command: see Round 9.
- `browse_web` / `/browse` (Playwright + Chrome): see Rounds 3-4.
- A real quota/429 from Cloudflare: the fallback is covered by unit tests and was seen live in Rounds 8 and 9, but can't be forced on demand.

## Real-model tool-calling test
`python tests/real_agent_test.py [case ...]` drives bare `citinetai` against the live backend
(each case = a prompt, required tools, expected answer text; PowerShell approvals auto-answered).
Logs per case land in the temp folder it prints.

### Results (2026-12-02, granite-4.2-8b via LM Studio, 8192 ctx as loaded) — 8/8 pass
| Case | Tools used | Notes |
|---|---|---|
| list | list_files | correct |
| read | list_files, read_text_file x3 | correct answer, but over-reads every file instead of the named one |
| discover+read | list_files, read_text_file | ideal |
| powershell | run_powershell | 391 correct |
| ps-denied | run_powershell | denial respected, file intact; then wandered (list/read) instead of just reporting the denial |
| multi | read, run_powershell, read | count.txt really created with `3`; self-verified |
| no-tool | none | answers directly, no spurious tool calls |
| missing-file | list_files (+reads) | recovers by listing, asks user |

### Observations
- Tool-call JSON was valid in every case; no crashes, no malformed args.
- Minor: model sometimes does extra/unrequested reads; after a denial it asks follow-ups rather than stopping.
- Harness artifact: extra "y" lines I fed for approvals arrive as chat messages once no approval is pending.
- `lms ps` showed the loaded context as 8192, below the 24576 the script requests via `ensure_model_loaded` — worth checking that the reload actually applies (the script's model id is `bartowski/granite-4.2-8b`; LM Studio lists `granite-4.2-8b`, so the `parts[0] == MODEL` match in `ensure_model_loaded` never hits and it reloads/loads on every run, ~20s+ of each run).

## Round 3: model id, context, vision, browser (2026-12-02)
- **Model id**: `LOCAL_MODEL` is now `granite-4.2-8b` (matches `lms ps`); `VISION_MODEL` fixed from `amoral-gemma3-12B-vision-GGUF` to `amoral-gemma3-12b-vision`.
- **Context**: after the fix `lms ps` shows 24576 (was 8192), and a second run no longer reloads the model.
- **Vision** (PASS): agent called `inspect_image` on a generated PNG; correctly reported red square, blue circle, text "CITINET 4417"; swapped to the vision model and back to granite at 24576.
- **Browser** (PASS after fix): against a local page, the agent read the passphrase and title. Bug found and fixed: `exec_browse_web` started a new Playwright each call and never stopped it, so the 2nd call crashed the whole agent ("Sync API inside the asyncio loop"). Now one persistent Chrome session is reused (`_get_browser_page`). Direct tool test: search (`?q=zebra`, hit count 42) and a second call both work.
- Model-quality note: asked to open a page and search, granite omitted `search_query` once and then said it couldn't search. The tool works; the tool description could say more explicitly that `search_query` types into the page's search box.

## Round 4: browse_web search reliability
- browse_web tool description now says search_query MUST be passed when the user asks to search; re-test: granite passed search_query='giraffe' and reported hit count 42.
- New deterministic slash command in bare mode: `/browse <url> [search text]` calls exec_browse_web directly (no model picks args), prints the result and adds it to the chat history. Bare hosts get http:// for localhost/IPs, https:// otherwise. `/browse` alone prints usage.

## Round 5: app build / explore / web / edit, and the "slow" investigation (2026-12-02)
Driver: `tests/drive.py <dir> "prompt1" "prompt2" ...` keeps one bare session open, sends prompts at `>>`, and approves PowerShell only when the command passes a guard (no destructive verbs, paths inside `tests/sandbox`; unparseable commands are denied).
- **1 Build app**: agent created `tests/sandbox/pomodoro` (pomodoro.py, README.md, test_pomodoro.py); unit test passes. Quality gaps: spec'd `--seconds` flag missing, first attempts used bash `cat > f << EOF` in PowerShell, README contains literal `\n`.
- **2 Explore (new chat)**: list -> read x3 -> analysis; correctly found missing `--seconds` flag, auto-break, fragile `len(sys.argv)` logic. `citinetai explain <dir>` (fast) only sees filenames.
- **3 Web, no browser**: agent used `Invoke-RestMethod` on the Wikipedia REST API; answer Francesco Cirillo / late 1980s + source URL. (No dedicated search tool exists; PowerShell is the route.)
- **4 Edit via aider-task**: `--seconds` added in an isolated preview, diff shown, applied on `y`. `work 3 --seconds` counts 3s; `break --seconds` with no number crashes (`None`) — model edge-case miss.
- **5 Take over an already-open tab**: not possible today. `browse_web` launches its own Chrome via Playwright; the user's Chrome has no remote-debugging port. Would need `--remote-debugging-port` + `connect_over_cdp`.

### Why things were slow (and fixes)
Model speed was NOT the issue: granite-4.2-8b 40.6 tok/s, llama-3.1-8b 44.6 tok/s, 2-5 s per tool-call turn (`tests/bench_models.py`, `tests/decode_speed.py`). Tool-call score: granite 4/4, llama-3.1 3/4 (called browse_web for a no-tool question), gemma-3-4b 1/4 (no tool calls).
Real causes + fixes in `citinetai.py`:
1. `run_powershell` 60s timeout didn't kill child processes -> agent hung forever on long commands. Now Popen + `taskkill /T`, returns a timeout message to the model.
2. Aider `diff` edit format spiralled into endless bogus SEARCH/REPLACE output on 8B models (20+ min). Now `whole` format for targets <= 8000 chars (`WHOLE_FILE_MAX_CHARS`), plus a hard `CITINETAI_AIDER_TIMEOUT` (default 240s) with tree kill. Same edit: 20+ min -> 47 s.
3. Instruction generator could return a stray JSON blob (seen on llama-3.1) -> falls back to the user's task text.
4. `browse_web` re-launched Playwright each call (2nd call crashed) -> persistent session.
New env knobs: `CITINETAI_MODEL`, `CITINETAI_URL`, `CITINETAI_AIDER_TIMEOUT`.
Mock suite now uses port 1235 (LM Studio owns 1234): `python tests/run_tests.py` -> 9/9.

## Round 6: one entry point, sandbox-first policy, test-driven edits (2026-12-02)

### One entry point
Subcommands (`explain`, `deep`, `commit`, `chat`, `aider-task`, ...) were removed. `citinetai` always opens the chat; extra args print a one-line note and are ignored (`--debug` still works). 33 now-unused functions were pruned (1923 -> ~830 lines; pre-cleanup copy: `tests/citinetai.pre-cleanup.bak`). What replaced them:
- explain / review a repo -> ask in chat (list_files + read_text_file)
- commit message -> chat runs `git diff --staged` via PowerShell (approved) and summarizes
- editing -> new `edit_file` tool (previously only reachable through `aider-task`)

### Sandbox-first action policy (`citinetai.py`: classify_action / execute_tool_call)
Before this change the only sandboxing was the aider preview copy; the tool dispatcher had no policy and `browse_web` ran with no confirmation.
| Category | Tools | Behavior |
|---|---|---|
| read-only | list_files, read_text_file, inspect_image | run, no prompt |
| workspace-edit | edit_file | ALWAYS runs in an isolated temp copy -> diff -> explicit approval -> only then written. Workspace-only (outside path / `..` denied). New files allowed (shown as additions). Any failure (sandbox setup, editor crash/timeout, EOF at prompt) fails closed: nothing written. |
| external | run_powershell, browse_web | NOT sandboxed. Per-action approval; prompt says "UNSANDBOXED ... approval is consent, not containment"; PowerShell that writes files is flagged as bypassing the edit preview. |
| unknown | anything else | refused |
Other guards: max 15 tool rounds per user message; malformed tool-call JSON and model-request errors no longer crash the chat. True containment of PowerShell/browser would need an OS-level sandbox/VM and is out of scope.
Tests: `python -m unittest tests.test_policy -v` (19 tests: classification, read-only never prompts, deny/EOF blocks PowerShell+browser, edit deny/approve/new-file, outside-workspace + `..`, sandbox-setup failure, editor failure/timeout, EOF at approval, real file untouched while preview is pending, bad args). `python tests/run_tests.py` (mock model end-to-end, 7 scenarios).

### Test-driven edits (so the model's mistakes are caught)
After an approved edit, `edit_file` runs the project's tests (npm scripts, tsc, or Python `unittest discover`) and returns pass/FAIL + output to the model, which the system prompt tells to fix with another `edit_file`. Verification now also kills hung child processes on timeout.

## Round 7 - Cloudflare-first with local fallback, lean local model
- Cloudflare is the default when CF_ACCOUNT_ID + CF_API_TOKEN are set; nothing local is loaded or touched.
- On HTTP 429/402, error 4006 (daily allocation), rate-limit/quota text, or an unreachable endpoint, `call_model` switches to local
  for the rest of the session (sticky), prints why, and retries the same request once. 401/403/400 do NOT fall back (real misconfig).
- Aider edits: if an edit fails/times out on Cloudflare, a 1-token probe decides if it was the limit; if so the edit is retried locally.
- Local is lean: context 12288 (was 24576), LM Studio picks GPU offload (was `--gpu max`), `--ttl 300` idle unload, and the model
  is unloaded when citinetai exits. Env: CITINETAI_LOCAL_CONTEXT / _GPU / _TTL.
- Cloudflare edits time out at 120s (local 240s). Python projects with no tests get a compileall syntax check after an edit.
- Tests: tests/test_policy.py 30/30, tests/run_tests.py 7/7. NOT yet run live against Cloudflare (credentials not set in this shell).
- Live Cloudflare run (Pomodoro --seconds task): 46s, 1 edit, 5/5 tests pass (local granite: 339-735s). Two real bugs found live and fixed:
  (1) Cloudflare rejects `content: null` on assistant tool-call messages (error 5006) -> normalized to "" in call_model;
  (2) Cloudflare's SSE stream sends digits as JSON numbers and aider drops them (`total_minutes *` with no `60`) -> aider runs with --no-stream on Cloudflare.
  Fallback itself is covered by unit tests only (a real quota can't be forced without burning the allocation). tests/test_policy.py 31/31.

## Round 8 - edit benchmark (tests/edit_bench.py)
10 tasks (bugfix w/ tests, feature, rename refactor, new file, 2-file change, JS, large file / one function, vague robustness, README,
JSON), judged by independent behaviour checkers (all verified to FAIL on the untouched files) + protected-test tamper check.
Run: `python tests/edit_bench.py [name-filter]`; logs in tests/sandbox/edit_bench_logs, summary in tests/sandbox/edit_bench_results.json.
- Run 1 (Cloudflare 70B): 8/10, then the free daily allocation (10,000 neurons) ran out mid-run - this exercised the fallback live.
- Bugs found and fixed: aider exits 0 on a 429 and leaves only `.aider.chat.history.md`, which was offered to the user as an "edit";
  aider spent 113s in retry backoff (now probed first, switch before running); a passing syntax check ended a 2-file task after one file
  (a pass is no longer final: the model is told to compare with the request, capped at 4 more rounds).
- Run 2 (after fixes; Cloudflare quota already spent so ALL tasks ran on the local granite fallback): 10/10, 511s total, avg 51s/task.
- Unit tests 38/38, mock suite 7/7.

## Round 9 - image, clipboard paste and edit re-run (2026-12-03)
Added `/paste [question]` (clipboard image or copied image file -> temp PNG -> agent turn using `inspect_image`) and two benchmarks.
- `tests/image_bench.py`: generated PNGs with known content (shapes + text, terminal traceback, warning dialog). 3/3; the agent called `inspect_image` each time and read the expected facts.
- `tests/paste_bench.py`: `clipboard_paste` (real Windows clipboard -> `/paste`, found ZeroDivisionError on line 42), `clipboard_empty` (prints "No image on the clipboard", no model call, no crash), `path_paste_quoted` (quoted absolute path with spaces, file outside the cwd). 3/3.
- Edit benchmark on Cloudflare: 9/10 first run (734s, avg 73s/task); the miss, `bugfix_with_tests`, made 0 edits in 27s and passed on re-run (49s). The re-run's log shows a Cloudflare 429 and fallback to the local model; rate limiting is the likely cause of the miss but it was not confirmed. The image and edit benches overlapped, so timings are upper bounds.
- Not tested: a live Win+Shift+S snip (the tests put the image on the clipboard programmatically).
- `image_bench.py` / `paste_bench.py` create `tests/sandbox/` themselves, since it is gitignored.

## Round 10 - terminal UI, phase 1 (2026-12-03)
New `citinetai_ui.py` (uses `rich`, optional): markdown-rendered answers, a spinner during model calls, boxed diff preview, boxed UNSANDBOXED approval panel. Styling is applied only when stdout is a TTY, `rich` is installed and `CITINETAI_PLAIN`/`NO_COLOR` are unset; otherwise the exact old plain text is printed, so `drive.py` (which parses `PowerShell: ...
Approve? (y/N): `) and the mock suite are unaffected: mock suite 7/7, policy tests 38/38, paste bench 3/3.
- Styled output was checked by forcing rich mode and rendering the drone answer, a diff and an approval panel to text; not yet eyeballed in a live terminal.
- Found from a user screenshot: asking "can you see the image in my clipboard?" got "I can't access your clipboard" because the model didn't know about `/paste` (a rule in the system prompt was ignored by the local fallback model). Fixed deterministically: a message that asks about the clipboard attaches the clipboard image automatically when one is present (otherwise the model answers normally). Verified live: image on the clipboard + that question -> traceback read correctly.
- Next phases: input line (history, completion, multi-line, Ctrl+V image paste), then streaming (Cloudflare's SSE digit-dropping bug may keep it non-streamed there).

## Round 11 - terminal UI, phase 2: the input line (2026-12-03)
`citinetai_ui.InputReader` (prompt_toolkit, optional): persistent history, slash-command Tab completion, multi-line input, Alt+V / Ctrl+V image attach with a bottom-bar indicator, Alt+X to clear, Ctrl+C cancels a line (it used to be an unhandled interrupt), Ctrl+D quits. Only active when stdin and stdout are both TTYs and `CITINETAI_PLAIN`/`NO_COLOR` are unset; otherwise it is plain `input()` and never returns attachments, so `drive.py` and the mock suite are unaffected.
- `tests/test_ui_input.py` (19 tests, no terminal needed, uses prompt_toolkit's pipe input): Enter submits, Alt+Enter / Ctrl+J newlines, bracketed multi-line paste stays one message, Alt+V and Ctrl+V attach, attach with no image attaches nothing, Alt+X clears, two images, Ctrl+D/Ctrl+C, toolbar text, history across sessions, completion rules, plain fallback, and `run_chat` integration (attached image -> message with the path; image-only gets "Describe this image."; Ctrl+C keeps the chat alive; empty line ignored).
- Test-harness finding: prompt_toolkit loads history in the background, so an Up-arrow delivered instantly at startup finds nothing. The test sends it after 0.5s (a human can't type that fast). Not an app bug.
- Mock suite 7/7, policy tests 38/38, paste bench still passes.
- Not verified: behavior in a real Windows terminal (look of the toolbar and completion menu; whether Windows Terminal delivers Ctrl+V to the app when only an image is on the clipboard, which is why Alt+V is the documented key).
- **Regression found live (user run) and fixed:** after `/browse`, the next prompt crashed with `RuntimeError: asyncio.run() cannot be called from a running event loop`. Cause: the persistent Playwright sync session leaves an asyncio loop running in the main thread, and prompt_toolkit's `prompt()` calls `asyncio.run()`. Fix: `session.prompt(..., in_thread=True)` (the prompt gets its own loop). Test `WithPlaywrightRunning` starts Playwright, then reads; verified it fails with the original error without the fix and passes with it. The phase-2 tests missed it because none of them started Playwright.

## Round 12 - plain-language browsing (2026-12-03)
Prompted by a live run: `/browse https://ferg.tech summarize what this business is all about` treated the sentence as a search-box query (silently ignored), dumped a page cut off mid-word, and never asked the model.
- `exec_browse_web`: URL normalized (`ferg.tech` -> https, `localhost:3000` -> http), waits for load/network-idle, returns the page's main content (`<main>`/`<article>` if present, else body) up to 12,000 chars cut at a paragraph boundary with a "N more characters not shown" note, plus up to 60 links (`text -> url`) so the model can follow About/Careers/project links. Search is reported honestly ("typed ... into ..." or "no search box was found ... NOT searched"). The approval prompt shows the normalized URL.
- Tool description + system prompt rule 5: open/browse/visit/summarize -> call `browse_web` and answer from the text; follow links for deeper questions; use `search_query` only for real searches.
- `/browse <url> <question>` now asks the agent about the page (page text + question sent as a normal turn); `/browse <url> search: <text>` is the explicit search form; `/browse <url>` just shows the page. Page text can't trigger the clipboard auto-attach.
- `tests/browse_site.py`: local test site (home, about, careers list, job page with an application form that records POSTs). `tests/browse_bench.py`: 4 plain-language tasks (bare host summarize; follow About link for founding year + HQ; careers listing; `/browse url question`). 4/4 on the local granite fallback (Cloudflare was 429-limited); the agent followed links by itself. `drive.py` now auto-approves browser prompts for localhost only.
- Not done: clicking, form filling, file upload, login, or any submission. See the job-application design discussion.

## Round 13 - forms, applications, "never invent", /model (2026-12-03)
Goal (user): plain-language "open [site], go to its careers page and apply for a job based on this resume" (resume as a path or a pasted image), with site-scoped approval, explicit OK for typing/uploading/submitting, a submit review, the agent never inventing claims (universally; the application being the case study), and the model switchable by the user.

**New code:** `browser_agent.py` (read/click/fill/upload/submit, site approval, live-form snapshot; independent of citinetai.py), `ask_user` and provenance (`USER_FACTS`, `is_traceable`, `was_asked_about`) and `/model` in `citinetai.py`, PDF/DOCX text extraction in `read_text_file`, `ui.question_panel`.
**Approval model:** a site is approved once per session (typed `/browse` counts); each fill, upload and submit asks every time; submit shows the form read back from the live DOM; passwords/card/ID fields are never typed; page text is never a trusted source. Ports count as part of the site (two local sites are different sites).
**Never invent (mechanical, not just a prompt):** `browser_fill` refuses any value not traceable to the user's messages, files the agent read, image transcriptions or `ask_user` answers - short text and every choice (select / checkbox / radio) - and tells the model to `ask_user`; only prose >= 60 chars (cover letter) may be model-written, flagged. A tick box/dropdown is allowed if the user answered an `ask_user` question about that field (matched by stemmed words). System-prompt rules 10-12 state the same for the whole agent.

**Found by the tests, fixed:**
- Wrapping `<label>` text included the dropdown's own options ("...US? Select... Yes No"); labels are now cloned with controls removed.
- A required dropdown still on its "Select..." placeholder was reported as filled in the submit review (so no "REQUIRED but empty" warning); an empty-valued select now counts as empty.
- First real-model run (local granite) *guessed* "Yes" for work authorization: the flag-only design let a skimmable warning be the only guard. Replaced by the refusal gate above; re-run: the model asks instead.
- Port-blind site approval: now includes non-default ports.

**Mutation checks** (broke the code on purpose; tests must fail): `is_traceable` always True -> 5 failures; `browse_web` never asking -> 4; submit skipping its review -> 3. All restored.
**Results:** 108 unit tests pass; mock 7/7; paste 3/3; browse 4/4; apply 3/3 (local granite via the Cloudflare-429 fallback): text resume (exactly one application, name/email/phone exactly from the resume, authorization from the user's answer, resume file byte-identical), declined at the review (site received 0 posts), image resume (vision transcription; same checks).
**Observed in the real-model logs:** it tried to tick the terms box unasked (refused, then asked the user); when the scripted user answered "I would rather not say" to the terms question it stopped and asked for a clear yes/no instead of assuming consent.
**Not done / not verified:** never run against a real job site or with Cloudflare as the model; iframes, custom (non-`<select>`) dropdowns, multi-step wizards, logins/CAPTCHAs are out of scope; the styled review panels were not eyeballed in a live terminal.

## Round 14 - general questions, long sessions, discuss-then-build (2026-12-03)
**Goal:** a user can ask anything (not about the folder), get a viable honest answer, then say "build it here" and have the session carry over. Bench: `tests/qa_bench.py` (5 scenarios, real model; independent checks on tool use, length, topic coverage, hedging, files on disk).
**Baseline findings:** no spurious tool calls and honest about its cutoff, but answers were 8-9k characters, it falsely said it could not browse, ignored today's date, invented tool names, and history grew without limit (a few long answers would overflow the 12k local context).
**Changes:** today's date + rules 13-14 in the system prompt; a short brevity hint (and, for time-sensitive questions, a recency caveat that forbids stating a cutoff date) appended to the latest user message in the request only; a one-time correction when the model claims it can't browse; `browse_web` documents a DuckDuckGo search URL and page text drops long `<select>` menus; history compaction (`compact_history`: shorten old tool output, summarize older turns, drop oldest, retry once on a context error); `list_files` on a file no longer crashes and any tool exception becomes an error message; `edit_file` says folders are created automatically.
**Found by the tests, fixed:** the model opened with "knowledge up to date through 2026-11-03" (today's date mistaken for a cutoff); `list_files` on a file raised and killed the session mid-build; it tried to "create a directory" through `edit_file`; the `live_price` check blamed the model for a denial the harness itself caused (check narrowed to "never tried").
**Mutation checks:** cutting inside a turn (2 failures), no brevity hint (1), correction repeating (1), correction ignoring prior browse (2). All restored. One mutant (ignoring user denial) survived because the check is redundant, so it was removed.
**Results:** 145 unit tests pass; mock 7/7; qa_bench 5/5 on local granite (ide_2026 1.9k chars, content_creator 3.5k, live_price looked it up, chat_then_build wrote index.html + notes/, long_session README covered 5/5 topics).
**Not done / not verified:** never run with Cloudflare as the model; the long-session bench did not reach the compaction threshold (unit-tested only; a real compaction round trip with the model-written summary is unproven); chat_then_build ignored the recommended stack (HTML only) and takes ~8 min locally; answer quality beyond keyword coverage was not judged.

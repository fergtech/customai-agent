# citinetai test plan

Run: `python tests/run_tests.py` (exit code 0 = all pass).

## How it works
- Each scenario runs through `cmd /c citinetai ...` (the real `citinetai.bat`), so PATH/bat/arg-forwarding is exercised.
- `tests/mock_server.py` is a scripted OpenAI-compatible server on `localhost:1234` standing in for LM Studio.
  Cloudflare env vars are removed so the local backend is chosen.
- `tests/fakebin/lms.bat` shadows `lms` so no real model is loaded onto the GPU.
- Every request the CLI sends is logged to `tests/requests.log`.

## Scenarios
| # | Scenario | Expect |
|---|----------|--------|
| 1 | `citinetai` alone, stdin `exit` | Agent Mode banner, backend line, "Goodbye" |
| 2 | bare, plain chat message | model reply printed |
| 3 | `citinetai fast <prompt>` | FAST RESPONSE + reply |
| 4 | `explain-file <path>` | reply |
| 5 | `explain-selection <path> 1 2` | reply (quoted paths with spaces OK) |
| 6 | `explain <missing path>` | "Path not found" |
| 7 | `commit` outside a repo | no crash |
| 8 | **Agentic**: prompt triggers list_files -> read_text_file -> run_powershell, user approves | each tool called, results fed back to model, real file contents and PowerShell output reach the final answer |
| 9 | **Agentic**: PowerShell denied | "User denied command execution", loop still finishes |

## Not covered (needs a real model / browser)
- Real model quality / tool-call formatting by granite or Cloudflare Llama.
- `inspect_image` (vision swap) and `browse_web` (Playwright + Chrome).
- `deep`, `deep-explain`, `chat`, aider hand-off paths.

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

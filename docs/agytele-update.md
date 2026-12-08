# `agyTele` Compatibility Audit & Agent-Ready Bug-Fix Specification (`2026-12-05`)

**Repository snapshot:** `develop` @ `b2e666a` (`VERSION`: `0.1.1`)  
**Target runtime verified locally:** `agy 1.5.25`, Python `3.11.15` (`pytest 9.1.1`, `pytest-asyncio 1.4.0`)  
**Purpose:** Authoritative engineering specification covering (1) Gemini & `agy` changes from September 1 – December 5, 2026, (2) every confirmed bug and compatibility break across the entire codebase, and (3) parallelizable, implementation-ready fix packages with exact file/line targets, invariants, and required regression tests.

---

## 1. Global Invariants & Constraints for Implementing Agents

Every change implemented from this document **must** preserve these repository invariants:

1. **Cross-platform contract (`src/platform_compat/`):** Windows 10/11 and Linux (`systemd --user`) are both supported. Any OS-specific module (`ctypes`, `wintypes`, `winreg`, `os.killpg`, `os.waitpid`) must stay inside function bodies in `_windows.py` / `_posix.py` so both modules import cleanly on both platforms (`tests/test_platform_compat.py`).
2. **Zero new third-party runtime dependencies:** Keep runtime dependencies in `pyproject.toml` limited to `httpx>=0.27` and `pyyaml>=6.0` (stdlib `sqlite3`, `asyncio`, `ctypes`, `hmac`, etc. only), unless intentionally migrating to an external SDK.
3. **Strict secret & privacy hygiene:** Never log, print, or return Telegram bot tokens, webhook secrets, or raw private message bodies/IDs in stdout, stderr, logs, or `okf_memory`. Validate every persisted (`state.json`) and DB-derived (`conversation_summaries.db`) value before interpolating into `agy` argv or filesystem paths.
4. **No silent test weakening:** Do not delete or weaken assertions in existing tests to make them pass. Update existing test expectations *only* where behavior was intentionally broken or corrected (`BUG-TURN-01`, `BUG-RUN-01`, `BUG-OKF-01` typo in `tests/test_okf.py:131`, and `tests/test_telegram_pure.py:113` test name).
5. **Preserve existing comments/docstrings** unrelated to the lines being changed.
6. **Note on `src/platform_compat/`:** `src/platform_compat.py` never existed as a standalone file; `src/platform_compat/` is a package (`__init__.py`, `_posix.py`, `_windows.py`), though both backend files contain real bugs specified in `BUG-RUN-06`.

---

## 2. Live Verification Baseline (`2026-12-05`)

| Check | Command | Observed Result |
|---|---|---|
| `agy` version | `agy --version` | `1.5.25` |
| Model discovery | `agy models` | Prints `Fetching available models...` + TSV rows: `gemini-4-hydrogen-{high,xhigh,medium,low}` |
| JSON models flag | `agy models --output-format json` | **Exit `1`**: `Error: flags provided but not defined: -output-format` |
| Plugin validation | `agy plugin validate . --strict --json` | **Exit `1`**: `no plugin.json found at the plugin root or in .antigravity-plugin or .gemini-plugin` |
| Usage CLI | `agy usage --json` | **Exit `0`**: JSON with `command.data.groups[].buckets[]` (`gemini-weekly`, `gemini-5h`, `remaining_fraction`, `reset_time`) |
| Duration validation | `agy --print-timeout 100 --mode invalid_mode` | **Exit `2`**: `time: missing unit in duration "100"` |
| Full `pytest` run | `uv run --no-sync pytest -v` | **Hangs indefinitely at `[94%]`** on `tests/test_turn.py::test_concurrent_turns_active_stops` |
| Filtered `pytest` | `uv run --no-sync pytest -q -k "not test_concurrent_turns_active_stops"` | **`319 passed, 1 deselected in 8.89s`** |

---

## 3. Ecosystem Changes Since September 1, 2026

### 3.1 Gemini Models, Thinking, Context & Multimodal Changes

- **Gemini 4 element lineup** replaced `Gemini 3.x` naming across Gemini API, Vertex / Gemini Enterprise Agent Platform, and `agy`:
  - `gemini-3.8-flash` (GA `2026-09-02`): replaces `3.7-flash`; supports `low`/`medium`/`high` (`minimal` errors).
  - `gemini-4-argon` (GA `2026-10-13`): **deprecated `2026-12-01`**, auto-routes to `gemini-4-carbon` on **`2026-12-15`**.
  - `gemini-4-carbon` (GA `2026-11-10`, paid): deep reasoning flagship; `low`/`medium`/`high` (no `xhigh`).
  - `gemini-4-hydrogen` (GA `2026-11-12`, free + paid): everyday agentic default in `agy` & SDK `v0.1.24`; supports `low`/`medium`/`high`/`xhigh`.
  - `gemini-4-neon` (GA `2026-11-18`, paid): Antigravity Pro/Ultra/Enterprise default; supports `low`/`medium`/`high`/`xhigh` (`512K` context window listed in Antigravity docs vs `1M` in Gemini API).
  - Third-party & hybrid models in `agy`: **Claude 5.5** (`claude-sonnet-5-5-<level>`, `claude-opus-5-5-<level>`, levels `low|medium|high|max`) and **`Orchestrator`** (planner + executor in one turn; `gemini-pro-orchestrator` or configurable via `/model` / `settings.json`).
- **Deprecations & auto-routing:**
  - `2026-10-08`: `gemini-3.7-flash` -> `gemini-3.8-flash`; `gemini-3.5-flash` -> `gemini-3.6-flash`.
  - `2026-11-02` / `2026-12-01`: `gemini-2.5-pro` -> `gemini-3.8-flash`; `gemini-2.5-flash` -> `gemini-3.5-flash-lite`.
- **Thinking & effort rules:**
  - Gemini 4 rejects numeric `thinking_budget` and `"minimal"` with **HTTP 400 `INVALID_ARGUMENT`**.
  - `xhigh` (`ThinkingLevel.EXTRA_HIGH`) exists on `gemini-4-hydrogen` and `gemini-4-neon`; `max` exists in `agy --effort` for Claude 5.5.
- **Unified 1M window & caching:** Gemini 4 shares `1,048,576` tokens across `input + thinking + output`. `long-decode.md` notes `total_input_tokens` sums repeated hop prompts; true context occupancy is `initial_input_tokens + total_output_tokens + total_thought_tokens`. Durable implicit caching (`2026-12-04`) gives 95% discount (`min 4,096` tokens, 12h SSD persistence; no explicit `cachedContents`).
- **Expanded Office & OpenDocument multimodal (`2026-11-05` / `2026-11-18`):** `.doc`, `.docx`, `.dotx`, `.odt`, `.ppt`, `.pptx`, `.odp`, `.xls`, `.xlsx`, `.ods` (defaulting document pages to medium-res page images in Gemini 4+), plus GA agentic video understanding.

### 3.2 Antigravity (`agy` `v1.1.23` → `v1.5.25`) CLI, Schema & Plugin Changes

> Note: `https://antigravity.google/docs/changelog.md` stops at CLI `v1.5.16` (Nov 24), while `google-antigravity/antigravity-cli` `CHANGELOG.md` and the local binary reflect **`v1.5.25` (`2026-12-05`)**.

- **Default `agentMode` shifted to `"auto"` (`v1.5.7`, Nov 12):** When unset and sandbox is available, `agy` (including `-p`) runs in `"auto"` instead of `"default"`. Valid `--mode` values in `agy 1.5.25`: `accept-edits`, `auto`, `plan`.
- **`--print-timeout` breaking changes (`v1.2.6`, `v1.5.0`):**
  - Default is `0s` (unlimited); `v1.5.0` removed the 30m background-task wait cap.
  - Expiring mid-turn now **exits with code `3`** (previously `0`), emits `AGY_ERROR` + `[agy] print timeout...` on `stderr`, and sets `result.finished_reason = "print_timeout"`.
  - Go duration parsing rejects unitless positive integers (`--print-timeout 100` -> exit `2`).
- **Unknown `--conversation` ID (`v1.5.20`, Nov 29):** Fails upfront with non-zero exit instead of silently starting a new session (`-r`/`--resume` added in `v1.5.16` as aliases for `--conversation`).
- **`--dangerously-skip-permissions` & `auto` hardening (`v1.5.2`, `v1.5.24`):** Protected paths (`.env`, `.git`, `.vscode`, `~/.gemini`), `Ask` rules, `force_ask` hooks, and admin-enforced org reviews are no longer bypassed; `-p` soft-denies them and sets `result.denied_actions` (`v1.1.27`).
- **`stream-json` contract (`v1.5.25`):**
  - Events: `init`, `step_update` (`conversation_id`, `step_index`, `state`, `step_type`, `tool_name`, `text_delta`, `duration_seconds`, `usage`, `tool_info`, `subagent_info`), and `result` (`conversation_id`, `status`, `response`, `error`, `duration_seconds`, `num_turns`, `usage` `{input_tokens, output_tokens, thinking_tokens, cache_read_tokens, total_tokens}`, `finished_reason`, `denied_actions`).
  - **No `thinking_delta` field** exists in `stream-json`; `control_request`/`control_response` are rejected on stdin with exit `2`.
- **SQLite `conversation_summaries.db` schema (`agy 1.5.25`):** Table `conversation_summaries` has 21 columns including `parent_conversation_id`, `nesting_depth`, `killed`, and `step_count` (plus `conversation_parents`). Unfiltered `SELECT` mixes subagent child runs and killed sessions into top-level project/chat lists.
- **Plugins, paths & hooks:**
  - `antigravity-extension.json` is obsolete/unrecognized. Native plugins use `<root>/plugin.json` or `.antigravity-plugin/plugin.json` (`$schema: https://antigravity.google/schemas/v1/plugin.json`) or **Agent Plugins 1.1.0** (`v1.5.14`–`v1.5.23`), validated via `agy plugin validate --strict --json`.
  - User plugins live in `~/.gemini/config/plugins/` (not `~/.gemini/extensions/`); global skills also scan `~/.agents/skills/` (`v1.5.16`); workspace customizations live in `.agents/`.
  - `PreToolUse` hooks in `hooks.json` fail open on error/crash/timeout since `v1.5.25`.
- **New programmable surfaces:**
  - **`agy acp`** (`v1.5.0`–`v1.5.25`): bidirectional stdio JSON-RPC 2.0 supporting consumer & enterprise OAuth, live thought/tool streaming, `session/request_permission` (with `autoReview` metadata), subagent elicitation forms, `session/cancel`, `session/fork`, and mid-turn steering.
  - **`agy usage --json`** (`v1.5.22`), **`agy conversations {list, clean, compact}`** (`v1.5.19`–`v1.5.20`), **`--settings`** (`v1.5.8`+).
  - **Python SDK (`google-antigravity` `v0.1.24`)** requires `GEMINI_API_KEY` or GCP ADC (does **not** support consumer OAuth).

---

## 4. Comprehensive Bug Registry (Agent-Ready Fix Specs)

### 4.1 Runner & Platform (`src/agy_runner.py`, `src/platform_compat/`)

#### `BUG-RUN-01` (`P0`) — `/mode` (`code` vs `plan`) is a complete no-op while `agy` defaults to `auto`
- **Locations:** `src/agy_runner.py:33-63` (`_build_args`), `src/commands.py:29-32, 124-134, 449-455, 606-618`, `src/config.py:18, 33, 95`, `src/state.py:28, 36, 60-63`, `tests/test_agy_runner.py:106`.
- **Root cause:** `_build_args` accepts `mode` and never uses it, always appending `--dangerously-skip-permissions` (`L61`). Under `agy v1.5.7+`, default `agentMode` is `"auto"`, so `plan` mode still executes edits and shell commands unrestricted. `config.py`/`state.py`/`commands.py` only accept `"code"`/`"plan"` rather than `agy`'s actual `--mode` values (`accept-edits`, `auto`, `plan`).
- **Fix specification:**
  1. Normalize mode values cleanly across `config.py`, `state.py`, and `commands.py`: accept `{"", "code", "auto", "accept-edits", "plan"}` (keep `"code"` accepted as an alias for `"auto"` for backwards compatibility; update `MODE_CHOICES` to expose `("auto", ...)` / `("accept-edits", ...)` / `("plan", ...)` or map `"code"` -> `"auto"` cleanly).
  2. In `_build_args`: resolve `cli_mode = "auto" if mode in ("", "code") else mode`; always emit `["--mode", cli_mode]` (or when `mode == ""`, omit or pass `"auto"` explicitly so behavior is deterministic); **only append `"--dangerously-skip-permissions"` when `cli_mode != "plan"`**.
  3. Update `tests/test_agy_runner.py:106` (which previously asserted `--dangerously-skip-permissions` when `mode="plan"`).
- **Required tests (`tests/test_agy_runner.py`, `tests/test_commands.py`, `tests/test_state.py`, `tests/test_config.py`):** Verify `mode="plan"` emits `--mode plan` without `--dangerously-skip-permissions`, `mode="code"`/`"auto"` emits `--mode auto --dangerously-skip-permissions`, and `mode="accept-edits"` is accepted and passed through.

#### `BUG-RUN-02` (`P0`) — `readline()` 2 MiB `StreamReader` limit kills pipe readers & deadlocks `agy`
- **Locations:** `src/agy_runner.py:106, 120-153` (`run_agy`, `read_stdout`, `read_stderr`).
- **Root cause:** `create_subprocess_exec(..., limit=2 * 1024 * 1024)` raises `ValueError` inside `process.stdout.readline()` / `process.stderr.readline()` whenever any `stream-json` line or stderr line exceeds 2 MiB. Both readers swallow `Exception: pass` and exit early while `agy` continues running; the OS pipe fills and blocks `agy` until timeout (`15m`), losing `result`.
- **Fix specification:**
  1. Replace `readline()` with a chunked reader helper `_iter_lines(stream, *, max_line_bytes=8 * 1024 * 1024)` using `await stream.read(65536)` + `bytearray` split on `\n`.
  2. If a single line exceeds `max_line_bytes` before `\n`, mark oversized, drain/discard bytes up to the next `\n`, log a warning, and keep reading subsequent lines (so `result` is never missed and the pipe never deadlocks).
  3. Bound `stderr` accumulation in `read_stderr` (e.g., max `256 KiB` tail/head+tail) while continuing to drain `process.stderr` to EOF.
- **Required tests (`tests/test_agy_runner.py`):** Stub writes a `3 MiB` `step_update` JSON line followed by a valid `result` event -> assert `exit_code == 0`, no hang, and `result.text` parsed.

#### `BUG-RUN-03` (`P0`) — `on_event` runs before `result` capture, swallows exceptions, loses `error`/`finished_reason`/`text_delta`
- **Locations:** `src/agy_runner.py:25-31, 127-139, 171-177, 189-196, 223-230, 254-268`; `src/daemon.py:156-161`.
- **Root cause:** `await on_event(data)` runs *before* `result` capture (`L130-131`), so any exception in `on_event` drops `final_text`/`final_error`/`final_usage` under `except Exception: pass`. Non-dict `result` or non-str `error` raises `AttributeError`/`TypeError`. `finished_reason` and `denied_actions` are never extracted. On timeout/stop in `stream-json` mode, accumulated `step_update.text_delta` is discarded because only `result.response` sets `final_text`. Finally, `daemon.py:158` expects API errors in `text`, whereas `agy_runner.py` merges `final_error` into `stderr_out` only.
- **Fix specification:**
  1. Add `error: str = ""` and `finished_reason: str = ""` (and optionally `denied_actions: list[str] | tuple[str, ...] = ()`) to `AgyResult` with defaults preserving backwards compatibility.
  2. In `read_stdout`, parse JSON and safely extract `result` fields (`isinstance(result_obj, dict)`, coerce non-str `error` via `json.dumps` if dict/list) and append `step_update.text_delta` (`streamed_chunks`) **before** invoking `try: await on_event(data) except Exception as exc: LOG.debug(...)`.
  3. Fall back to `"".join(streamed_chunks)` if `final_text` is empty on timeout/stop.
  4. Include `error=final_error`, `finished_reason=final_finished_reason` on all `AgyResult` returns, and merge `final_error` into `stderr_out` consistently (including timeout/stop branches).
- **Required tests (`tests/test_agy_runner.py`):** Test `on_event` raising doesn't lose `result`; test `null` `result` & `dict` `error`; test `finished_reason` capture; test timeout preserves `text_delta` chunks.

#### `BUG-RUN-04` (`P0`) — Task leaks, skipped pipe drain, `CancelledError` bypass & `gc.collect()` per attempt
- **Locations:** `src/agy_runner.py:155-240` (`run_agy`).
- **Root cause:** `main_task.cancel()` and `stop_task.cancel()` are never awaited (`L169, 180, 181, 198`) and cancel pipe readers *before* draining final stderr/stdout bytes after `kill_process_tree`. `except Exception:` (`L201, 231`) misses `asyncio.CancelledError` (`BaseException` in Python 3.11+), leaking `main_task`/`stop_task` and unshielded child-kill on daemon shutdown. `gc.collect()` runs synchronously on every attempt (`L240`).
- **Fix specification:**
  1. Track `reader_tasks = [asyncio.create_task(read_stdout()), asyncio.create_task(read_stderr())]`, `wait_task = asyncio.create_task(process.wait())`, and optional `stop_task` explicitly inside one `try ... finally`.
  2. On `stop_event` or `timeout`: call `await compat.kill_process_tree(process)`, then `await asyncio.wait_for(asyncio.gather(*reader_tasks, wait_task, return_exceptions=True), timeout=5.0)` so pipes drain cleanly; cancel & await any still-pending reader tasks only after grace period.
  3. In `except BaseException:` / `finally:`, ensure `kill_process_tree(process)` + `process.wait()` (bounded timeout) and cancel+await all helper tasks (`suppress(asyncio.CancelledError)`) before re-raising `CancelledError`.
  4. Remove `gc.collect()` (`L240`).
- **Required tests (`tests/test_agy_runner.py`):** Cancel `run_agy` task externally mid-run -> verify process killed, `CancelledError` propagates, and zero pending asyncio tasks remain; verify `stop_event` leaves zero pending tasks and drains stderr.

#### `BUG-RUN-05` (`P1`) — Plain-text stdout caps only post-exit, splits UTF-8, and mislabels `512 KiB` as `1MiB`
- **Locations:** `src/agy_runner.py:22, 140-141, 190-193, 224-227, 245-253`.
- **Root cause:** `read_stdout` appends to `stdout_chunks` unboundedly until exit, risking OOM; post-exit slice `[:_STDOUT_CAP_BYTES]` can split multi-byte UTF-8 sequences; `L253` prints `"[output truncated at 1MiB]"` while `_STDOUT_CAP_BYTES = 524_288` (`512 KiB`).
- **Fix specification:** Count bytes inside `read_stdout` when `on_event is None`; once `_STDOUT_CAP_BYTES` is reached, set `stdout_truncated = True` and stop buffering while continuing to drain `process.stdout` to EOF. Fix truncation marker to match `_STDOUT_CAP_BYTES` (`"[output truncated at 512KiB]"` or raise `_STDOUT_CAP_BYTES = 1_048_576`).
- **Required tests (`tests/test_agy_runner.py`):** Child outputs `2 MiB` text -> verify bounded RAM capture, clean UTF-8 decode, accurate truncation banner, and child exit `0`.

#### `BUG-RUN-06` (`P1`) — `platform_compat` tree-kill, `waitpid(-1)` stealing, closed-loop signal, and Windows `.cmd` / encoding bugs
- **Locations:** `src/platform_compat/_windows.py:25-46, 121-122, 137-142`; `src/platform_compat/_posix.py:20-36, 71-75, 99-102`; `src/agy_runner.py:48, 84, 100`.
- **Root cause:**
  1. `_windows.py:kill_process_tree` doesn't check `process.returncode is not None`, ignores non-zero `taskkill` exit codes without falling back to `process.kill()`, and leaks `killer` on `TimeoutError`.
  2. `_windows.py:121-122` calls `loop.call_soon_threadsafe(callback)` without catching `RuntimeError` if `loop` is closed.
  3. `_posix.py:kill_process_tree` fails if leader already exited (`os.getpgid(process.pid)` raises) with no `os.killpg(process.pid, ...)` or `process.kill()` fallback.
  4. `_posix.py:reap_children` (`os.waitpid(-1, os.WNOHANG)`, called from `agy_runner.py:84`) steals child exit statuses from `asyncio`'s child watcher during concurrent turns!
  5. `agy_runner.py:100`, `models.py:72`, `daemon.py:104`: `subprocess.run` on Windows omits `encoding="utf-8", errors="replace"` and `_CREATE_NO_WINDOW`, and `CreateProcessW("agy")` without `shutil.which` fails if `agy` is a `.cmd`/`.bat` shim.
- **Fix specification:**
  1. In `_windows.py:kill_process_tree`: return immediately if `getattr(process, "returncode", None) is not None`; on timeout kill & await `killer`; if `killer.returncode != 0` and `process.returncode is None`, call `process.kill()`.
  2. In `_windows.py:install_stop_handlers`: wrap `loop.call_soon_threadsafe(callback)` in `try ... except RuntimeError: pass`.
  3. In `_posix.py:kill_process_tree`: return early if `process.returncode is not None`; try `os.killpg(os.getpgid(process.pid), signal.SIGKILL)` then `os.killpg(process.pid, signal.SIGKILL)` then `process.kill()`.
  4. Remove `compat.reap_children()` call inside `run_agy` (`agy_runner.py:84`); keep `reap_children()` exported for compatibility.
  5. Resolve `agy_path` via `shutil.which(agy_path) or agy_path` and add `encoding="utf-8", errors="replace"` + Windows `_CREATE_NO_WINDOW` to sync `subprocess.run` calls in `models.py` and `daemon.py`.
- **Required tests (`tests/test_platform_compat.py`):** Test Windows `taskkill` non-zero fallback, `taskkill` timeout cleanup, closed-loop signal handler safety, and POSIX `killpg` fallback.

---

### 4.2 Turn Execution, Retries, Skills Gate & Models (`src/turn.py`, `src/skills_gate.py`, `src/models.py`)

#### `BUG-TURN-01` (`P0`) — `b2e666a` full-suite deadlock (`test_concurrent_turns_active_stops`) & `cs.projects` directive pollution
- **Locations:** `src/turn.py:264, 295`; `tests/test_turn.py:318-356`.
- **Root cause:** `execute_agy` overwrites `prompt = gate_prompt(prompt, ...)` at `L264`. In `test_concurrent_turns_active_stops`, `fake_run_agy` runs `idx = int(prompt)` on `"0"`/`"1"`, which now fails with `ValueError` on `SKILLS_OFF_DIRECTIVE` before `started_events[idx].set()` runs -> permanent deadlock at `L341`. In production, `L295` records `"[Operator directive — direct instruction "` as the `cs.projects` snippet for every non-skill turn.
- **Fix specification:** Preserve `raw_prompt` (or `getattr(msg, "text", "") or prompt`) for the `cs.projects` snippet at `L295`; pass `gated_prompt = gate_prompt(prompt, getattr(msg, "text", "") or "")` only to `_run_agy_with_retry`. Update `tests/test_turn.py:324` (e.g., pass `text="0 skills"`/`"1 skills"` or extract `prompt.splitlines()[-1]`) and wrap task/event awaits with `asyncio.wait_for(..., timeout=5.0)` so future failures cannot hang CI.
- **Required tests (`tests/test_turn.py`):** Unblock `test_concurrent_turns_active_stops` and add `test_execute_agy_projects_snippet_excludes_skills_directive`.

#### `BUG-TURN-02` (`P0`) — `--print-timeout` exit `3`, `/timeout 100` exit `2`, hardcoded `900s` timeout, missing `--conversation` & quota phrases
- **Locations:** `src/turn.py:24, 397-430, 461-464`; `src/daemon.py:36, 127-134, 149-161`; `src/commands.py:34, 434-440, 456-458`; `src/agy_runner.py:51-52, 131-137`.
- **Root cause:**
  1. `commands.py:34` accepts unitless `/timeout 100` (`tests/test_commands.py:408`), which fails in `agy 1.5.25` with **exit `2`** (`time: missing unit in duration "100"`) and retries 10 times.
  2. Mid-turn `--print-timeout` expiration in `agy 1.5.0+` exits **`3`** with `result.finished_reason == "print_timeout"`, which `_is_retryable_failure` retries 10 times; `daemon.py:149` only recognizes `124`.
  3. `_run_agy_with_retry` (`L461`) hardcodes `timeout=AGY_TIMEOUT_S` (`900.0`), silently aborting `/timeout 30m`, `/timeout 1h`, or `/timeout 0` at 15m.
  4. Text `/reset` (`commands.py:456-458`) omits `cs.conversation_id = ""`, and `agy 1.5.20+` fails upfront on unknown `--conversation <id>`, triggering 10 retries.
  5. `_QUOTA_PHRASES` misses `agy 1.5+` quota/balance messages (`"exhausted your quota"`, `"prepaid balance is insufficient"`, `"5-hour usage limit reached"`), HTTP 400 `invalid_argument`, and CLI exit `2`.
- **Fix specification:**
  1. Add `parse_duration_seconds(val: str) -> float | None` and `normalize_duration_flag(val: str) -> str`: `"0"` -> `None` outer timeout / `"0s"` flag; bare positive digits like `"100"` -> `"100s"` (preserving `tests/test_commands.py:408` while fixing `agy` Go duration parsing); `<n>(s|m|h)` parsed cleanly.
  2. Set `outer_timeout = None if dur is None else dur + 30.0` in `_run_agy_with_retry` so `agy` handles graceful timeout exit `3` first while `asyncio` remains a hard backstop. Remove dead `_format_timeout_reply` (`daemon.py:127-134`).
  3. In `_is_retryable_failure(result)`: return `False` for `exit_code in (0, 2, 3, 124, 130)`, `result.finished_reason == "print_timeout"`, `_is_quota_error(result)` (expanded phrases + `"invalid_argument"` + `"conversation"` not-found patterns).
  4. In `commands.py:456-458`, clear `cs.conversation_id = ""` on `/reset`. If `agy` fails with conversation-not-found, clear `cs.conversation_id = ""` and `cs.has_session = False` so the next message recovers (or auto-recover cleanly).
  5. In `daemon.py:149`, treat `code in (3, 124)` as `t("turn_timed_out")`.
- **Required tests (`tests/test_turn.py`, `tests/test_commands.py`, `tests/test_daemon.py`):** Test exit `2` / `3` / `finished_reason="print_timeout"` / new quota strings / conversation-not-found are not retried; test `/timeout 1h`, `/timeout 0`, `/timeout 100` normalization; test `/reset` clears `conversation_id`; test `daemon.py` treats exit `3` as timeout.

#### `BUG-TURN-03` (`P1`) — `/stop` during retry backoff returns `exit_code=1` instead of `130`
- **Locations:** `src/turn.py:470, 498-506` (`_run_agy_with_retry`).
- **Root cause:** When `stop_event` fires during the 5s retry sleep (`L500`) or right after a failed attempt (`L470, 505`), `_run_agy_with_retry` returns the failed attempt's `result` (`exit_code=1`), causing `daemon.py` to record an error and reply `"agy exited with an error (code 1)"` instead of `"Execution stopped."`.
- **Fix specification:** Whenever `stop_event.is_set()` triggers a return and `result.exit_code != 130`, return `AgyResult(text=(result.text + "\n\n" if result.text else "") + t("stopped_by_user"), exit_code=130, stderr=(result.stderr + "\n" if result.stderr else "") + "[stopped by user]", usage=result.usage, error=result.error, finished_reason="interrupted")`.
- **Required tests (`tests/test_turn.py`):** Trigger `stop_chat()` during retry delay after attempt 1 fails with `exit_code=1` -> assert returned `code == 130`.

#### `BUG-TURN-04` (`P1`) — `execute_agy` drops API error reasons and persists `conversation_id` on failed first turns
- **Locations:** `src/turn.py:290-298, 372-386`, `src/daemon.py:154-161`.
- **Root cause:** `execute_agy` discards `result.error` / `result.stderr`, leaving users with generic `"agy exited with an error (code N)"`. Meanwhile `handle_event` overwrites `cs.conversation_id` and `cs.projects` immediately on `init` even if the turn fails or aborts before producing output.
- **Fix specification:** Hold `pending_cid` in `handle_event` and only commit `cs.conversation_id` (after argv-safe regex check) and `cs.projects` when `result.exit_code == 0` (or when `cs.has_session` is already True and `pending_cid` succeeded). When `result.exit_code not in (0, 3, 124, 130)` and `not reply_text`, populate reply with sanitized `result.error` (or sanitized first meaningful stderr error line) so `daemon.py:158` surfaces the actual error.
- **Required tests (`tests/test_turn.py`, `tests/test_daemon.py`):** Failed first turn doesn't persist `cs.conversation_id`; non-zero exit with `result.error` surfaces sanitized error text.

#### `BUG-TURN-05` (`P1`) — `StatusUpdater` unawaited cancels, concurrent `_edit` race, lost updates, and wall-clock skew
- **Locations:** `src/turn.py:192-257` (`StatusUpdater`).
- **Root cause:** `close()` (`L251-256`) cancels tasks without awaiting them, racing `edit_message_text` against `execute_agy`'s `delete_message` (`L364`). `update()`, `_ticker()`, and `_delayed_edit()` can call `_edit()` concurrently without an `asyncio.Lock` (out-of-order HTTP overwrites). While `_delayed_edit` is awaiting `_edit`, `pending_task.done()` stays `False`, dropping updates until `_ticker` fires. Uses `time.time()` instead of `time.monotonic()`. `_delayed_edit(self, text, delay)` ignores `text`.
- **Fix specification:** Switch to `time.monotonic()`, add `self._edit_lock = asyncio.Lock()`, separate timer task from `_edit` (clear `self._pending_task = None` after `sleep(delay)` before acquiring `self._edit_lock` to edit `self.current_text`), and make `close()` `async def close()` that sets `self.closed = True`, cancels pending/ticker tasks, awaits them (`asyncio.gather(..., return_exceptions=True)`), and acquires `self._edit_lock` briefly or skips edits when `self.closed` inside lock before `delete_message`. *(Verify all callers in `turn.py` and `tests/test_status_updater.py` await `close()`.)*
- **Required tests (`tests/test_status_updater.py`):** Verify `close()` awaits pending/ticker tasks with zero edits after `close()`, concurrent updates serialize via lock, and updates arriving mid-edit are not dropped.

#### `BUG-TURN-06` (`P1`) — `handle_event` `null`/Windows path crash; `format_usage_footer` `null`/token-math/quota-cache bugs
- **Locations:** `src/turn.py:44-45, 79-160, 308-327`.
- **Root cause:**
  1. `handle_event`: `su.get("tool_info", {}).get("parameters", {})` crashes on JSON `"tool_info": null` or `"parameters": null`; `CommandLine.strip()` crashes on non-str; `.split("/")[-1]` breaks on Windows `\` paths and trailing slashes, and omits `Path`/`DirectoryPath`.
  2. `format_usage_footer`: `m.get("remaining_percentage", 100)` crashes `min()` / `round(100 - rem_pct)` when value is `null` or `m` is non-dict; cache key `k` isn't normalized; `_format_reset_countdown` crashes on naive ISO timestamps; sums `input_tokens + cache_read_tokens` and divides by `tool_calls + 1` (inaccurate for cached reads, `output_tokens`, `thinking_tokens`, and batched parallel tool calls); reads third-party `~/.gemini/tmp/real_quota_cache.json` synchronously and falls back across stale non-Hydrogen entries when `model_name == ""`.
- **Fix specification:**
  1. Guard `isinstance(tool_info, dict)` and `isinstance(params, dict)` in `handle_event`; extract basename using `os.path.basename(val.replace("\\", "/").rstrip("/"))` across `TargetFile`, `AbsolutePath`, `SearchPath`, `Path`, `DirectoryPath`.
  2. Guard `isinstance(m, dict)` and `isinstance(rem, (int, float)) and not isinstance(rem, bool)` in `format_usage_footer`; normalize cache keys with `_normalize_key(k)`; coerce naive `datetime` to UTC in `_format_reset_countdown`.
  3. Add native async quota fetcher using `agy usage --json` (cached via TTL, e.g., 60s, falling back to `real_quota_cache.json` only if needed) and break out `input`, `cache_read`, `output`, and `thinking` tokens cleanly without misleading `/ (tool_calls + 1)` division.
- **Required tests (`tests/test_turn.py`):** Test `null` `tool_info`/`parameters`, Windows `\` paths, `null` `remaining_percentage`, naive ISO countdown, and `agy usage --json` quota formatting.

#### `BUG-TURN-07` (`P2`) — `skills_gate.py` misses `\n/skill`, narrow list, false prose triggers
- **Locations:** `src/skills_gate.py:19-63`.
- **Root cause:** `_SKILL_ID` matches `\s` (including `\n`/`\r`), then `L53` runs `lstrip(" \t([")`, leaving `\n`/`\r` intact so `"help\n/brainstorming"` fails `token.startswith("/")` and returns `False`. Only 15 `superpowers` skill names are recognized, while `\bskills?\b` false-triggers on ordinary prose.
- **Fix specification:** Capture `(/?)` explicitly in `_SKILL_ID` or use `.lstrip()` at `L53`; optionally honor `--disable-slash-commands` in `agy_runner` when skills are off and widen/parameterize recognized skill prefixes (or keep `SKILLS_OFF_DIRECTIVE` strictly as prompt-level `SessionStart` override with fixed multiline matching).
- **Required tests (`tests/test_skills_gate.py`):** Add `wants_skills("please\n/brainstorming") is True` and `\r\n/brainstorming`.

#### `BUG-MOD-01` (`P1`) — Stale models/fallbacks, Windows `agy models` encoding, cache races & `--model`/`--effort` conflict
- **Locations:** `src/models.py:14-101`, `src/commands.py:26, 28`.
- **Root cause:**
  1. `DEFAULT_MODEL = "gemini-3.7-flash"` and `FALLBACK_MODELS` list deprecated `3.x` / `4.6` models, omitting Gemini 4 (`gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`), `gemini-3.8-flash`, Claude 5.5, and `Orchestrator`.
  2. `EFFORT_CHOICES = ("low", "medium", "high")` omits `xhigh` and `max`.
  3. `agy models` outputs pre-suffixed slugs (`gemini-4-hydrogen-high`, `gemini-4-hydrogen-xhigh`); combining suffixed model ID + `--effort` sends conflicting flags, and `Orchestrator` ignores `--effort`.
  4. `subprocess.run([agy_path, "models"], ...)` lacks `encoding="utf-8", errors="replace"` and Windows `_CREATE_NO_WINDOW` (Braille spinner crashes non-UTF-8 Windows locales); `parse_models_output` accepts bare header words (`"Model"`), drops `* `-prefixed or single-space rows; `_cached_models` isn't locked or keyed by `agy_path`, stamps pre-run `time.time()`, and concurrent async calls spawn duplicate processes.
- **Fix specification:**
  1. Update `DEFAULT_MODEL` to `"gemini-4-hydrogen"` (or `""` to follow `agy` account default) and refresh `FALLBACK_MODELS` to current Gemini 4 / 3.8-flash / Claude 5.5 / `Orchestrator` slugs; expand `EFFORT_CHOICES` to `("low", "medium", "high", "xhigh", "max")`.
  2. Resolve base-model + `--effort` conflict in `_build_args` (e.g., if `model` ends with `-(low|medium|high|xhigh|max)` and `effort` is empty, pass as-is; if `effort` is explicitly set, strip suffix or omit `--effort` cleanly depending on target model; never send `--effort` with `Orchestrator`).
  3. Add `encoding="utf-8", errors="replace"`, `_CREATE_NO_WINDOW`, `shutil.which(agy_path) or agy_path`; harden `parse_models_output` (strip `* ` bullet, ignore header words, support single-space fallback for hyphenated IDs); key cache by `agy_path` with `threading.Lock`, `time.monotonic()` stamped *after* subprocess completes, and an `asyncio.Lock` deduplicating concurrent `get_available_models_async` calls. (Optionally support `agy -p "/model" --output-format json` where structured metadata is needed.)
- **Required tests (`tests/test_models.py`, `tests/test_agy_runner.py`):** Test header-line filtering, `* ` prefix & single-space parsing, per-`agy_path` cache isolation, concurrent async single-invocation, UTF-8 Braille spinner handling, and `xhigh`/`max` effort choices.

---

### 4.3 Daemon, Queue & Concurrency (`src/daemon.py`, `src/queue.py`)

#### `BUG-DMN-01` (`P0`) — `last_update_id` persisted before background turns finish (lost updates on crash)
- **Locations:** `src/daemon.py:367, 398-404, 419-428, 430-433`.
- **Root cause:** `run()` advances `state.last_update_id` immediately upon receiving `updates` (`L367`) and saves `state.json` (`L428`) while background tasks are still executing. On crash, OOM self-restart (`L358`), or `SIGTERM`/`SIGINT` (`L432` cancels `_background_tasks`), Telegram never redelivers the aborted updates.
- **Fix specification:** Track `in_flight_updates: set[int]` for updates dispatched to background tasks and `max_seen_completed_or_ignored: int`. Advance `state.last_update_id` only up to the contiguous watermark `< min(in_flight_updates)` (or `max_seen_completed_or_ignored` when `in_flight_updates` is empty), saving on task completion and shutdown `finally:`.
- **Required tests (`tests/test_daemon.py`):** Cancel active background turn via `stop_event` -> verify `state.last_update_id` did NOT advance past the cancelled update.

#### `BUG-DMN-02` (`P0`) — Queue stranding on exception, owner clobbering `active` & racing sessions, unawaited `Future`, rate-limit flaws
- **Locations:** `src/queue.py:34-43, 51-52, 65-67, 73-125`; `src/daemon.py:37-38, 243-270, 345, 380-385`.
- **Root cause:**
  1. If `_do_turn` raises (`daemon.py:249`), `finally: _QUEUE.complete()` sets `active=False` and the exception exits `_process_text` **before** `while True: _QUEUE.next()` runs, stranding queued messages!
  2. Owner (`user_id == owner_chat_id`, misnamed from `allowed_user_ids[0]`) skips `submit()`, yet calls `_QUEUE.complete()` (clearing `active=False` while a non-owner turn runs!) and enters `while True: _QUEUE.next()`, creating parallel drainers. Rapid owner messages in the same chat also run concurrently on the same `chat_dir`/`conversation_id`.
  3. `asyncio.Future` created in `submit()` (`queue.py:107`) is never awaited; `nxt_fut.set_exception(err)` (`daemon.py:266`) triggers `"Future exception was never retrieved"` and silently drops error notifications for queued callers.
  4. Rate limiter (`queue.py:42-43, 65-67`) never evicts stale users, defaults `owner_chat_id=0`, crashes if `max_per_window <= 0` (`events[0]`), shows `"wait 0s"` when `wait < 0.5`, and `daemon.py:380` lacks `try/except` around rate-limit `send_message`.
- **Fix specification:**
  1. Add per-chat `asyncio.Lock` map (`chat_locks[chat_id]`) around `_do_turn` + state save so same-chat turns (including rapid owner turns) never race on `ChatState`/`agy` sessions.
  2. Keep owner bypassing the non-owner global queue (`submit` returns `None`), and ensure ONLY a global-slot turn calls `_QUEUE.complete()` and drains `next()` — and put `while True` drain inside `try ... finally` so exceptions on turn `N` notify `t("internal_error")` to that turn's chat, save state, and **still** drain turn `N+1`.
  3. Eliminate unused `Future` (or resolve cleanly with explicit error notification) and reset/instantiate `TurnQueue` & `_background_tasks` cleanly inside `run()`.
  4. Remove dead `_pos` (`queue.py:73-77`), default `owner_chat_id: int | None = None`, guard `if events:`, evict stale rate-limit keys periodically, use `math.ceil(wait)`, and wrap `daemon.py:380` `send_message` in `try/except`.
- **Required tests (`tests/test_daemon.py`, `tests/test_queue.py`):** Test `_do_turn` exception still drains queued item; test owner turn doesn't clobber active non-owner queue; test two concurrent owner messages in the same chat serialize; test rate-limit `send_message` failure doesn't crash `run()`.

#### `BUG-DMN-03` (`P0`) — Webhook + `getUpdates` 409 conflict, busy-spin, malformed update crash & shutdown hang
- **Locations:** `src/daemon.py:362-367, 426-427, 503-547`.
- **Root cause:** `daemon.py:362` keeps polling `getUpdates` when `CTI_WEBHOOK_URL` is configured (HTTP 409 conflict + 30s latency); removing `_fetch_updates` without an event wait spins CPU at 100%; `int(upd.get("update_id", 0))` (`L367`) crashes `run()` on non-dict/bad `update_id`; `wh_task` bind failures go unnoticed; `delete_webhook()` runs unconditionally on every shutdown.
- **Fix specification:** Pass `webhook_mode: bool` to `run()`, wait on `[_webhook_wakeup.wait(), stop_event.wait()]` (with 30s timeout for memory checks) instead of `_fetch_updates` in webhook mode, ignore non-dict updates / bad `update_id` safely, verify `set_webhook` / server bind startup cleanly, and guard `delete_webhook()` with `if wh_url:`. (Also support `AGY_WEBHOOK_URL` / `AGY_WEBHOOK_PORT` alongside legacy `CTI_WEBHOOK_*` aliases if needed for backwards compatibility.)
- **Required tests (`tests/test_daemon.py`):** Test webhook mode skips `getUpdates` and wakes immediately on `_webhook_wakeup`; test malformed update doesn't crash `run()`.

#### `BUG-DMN-04` (`P1`) — Group `@bot` prefix match, `_detect_bot_username` `"?"` / filter leak, early `chat_dir` creation, sync event-loop I/O
- **Locations:** `src/daemon.py:104-109, 170-177, 209-241, 282-288, 428, 441-449, 508-515`.
- **Root cause:**
  1. `mention_pattern in msg.text.lower()` (`L228`) matches `@my_bot_2` as `@my_bot`.
  2. `_detect_bot_username(cfg)` creates a disposable `TelegramClient` (leaking a duplicate `TokenRedactingFilter`); if startup `getMe` fails, `bot_username` stays `"?"` forever, breaking mentions and disabling `/cmd@other_bot` rejection.
  3. `_ensure_chat_state` + `save_state` (`L209-210`) run *before* the group mention/reply filter, creating dirs and writing `state.json` on ignored group noise.
  4. `answer_callback_query` (`L283`) is unguarded for unauthorized users (`safe_process_callback` replies `"Internal error"`).
  5. `detect_output_files` (`L177`) runs even when `code != 0`.
  6. Sync `save_state` (`L210, 219, 270, 288, 428`), sync `_detect_agy_version` (`L104`), and sync `attach_memory`/`clean_inbox`/`detect_output_files` (`L170-177`) block the asyncio event loop.
- **Fix specification:** Match mentions with `re.search(rf"(?i)@{re.escape(clean_bot)}(?=\s|$|[^\w])", msg.text)`; reuse `tg` in `_detect_bot_username` and retry lazily when `"?"`; move `_ensure_chat_state` / `save_state` after group filtering (and only save if command handled); wrap `L283` in `try/except`; run `detect_output_files` only when `code == 0`; switch to `await async_save_state(...)` and `asyncio.to_thread(...)` for sync file/subprocess work.
- **Required tests (`tests/test_daemon.py`):** Test `@my_bot_2` ignored, ignored group chatter doesn't create `chat_dir`, unauthorized callback error doesn't trigger internal error message, `detect_output_files` skipped when `code != 0`.

#### `BUG-DMN-05` (`P2`) — 15-minute memory check interval, `_fetch_updates` unawaited cancels, raw update PII logging
- **Locations:** `src/daemon.py:323-337, 353-360, 366`.
- **Root cause:** `tick % 30 == 0` runs every 30 long-polls (~15m idle, not 30s); `_fetch_updates` leaves cancelled `fetch`/`stop_task` unawaited and sleeps 2s even when stopped; `LOG.info("Received update: %s", upd)` logs full message text and user/chat IDs.
- **Fix specification:** Gate `memory_healthy()` on `time.monotonic() - last_mem_check >= 30.0`; await cancelled tasks in `_fetch_updates` and exit immediately if `stop_event.is_set()`; log only `update_id` / type at `INFO` (`DEBUG` or redacted metadata only).

---

### 4.4 State & Config Persistence (`src/state.py`, `src/config.py`)

#### `BUG-STATE-01` (`P0`) — `chat_dir` path bypass, unvalidated argv fields, `"false"` coercion, `load_state` crashes
- **Locations:** `src/state.py:78-149` (`_safe_chat_state`, `load_state`).
- **Root cause:**
  1. Case 1 (`L86-93`) skips `p.is_absolute()` and uses `relative_to`, allowing relative `"123"` (when CWD == `chats_root`) or nested `"chats_root/sub/123"`, and stores unresolved `str(p)`. Case 2 (`L96-97`) accepts filesystem roots (`/`, `C:\Windows`).
  2. `effort`, `print_timeout`, `conversation_id` (`L120-122`) undergo zero format validation; a tampered leading `-` injects CLI flags into `agy`.
  3. `has_session=bool(raw.get("has_session", False))` turns `"false"` into `True`; `projects` has no cap; `load_state` crashes on `UnicodeDecodeError`, non-dict JSON root (`[]`/`null`), non-dict `chats`, or `last_update_id: null`/`"bad"`, and turns `last_update_id: true` into `1`.
- **Fix specification:** Require `p.is_absolute()` upfront; in Case 1 verify `resolved.parent == root_resolved` and `_CHAT_DIR_RE.match(resolved.name)`; in Case 2 reject filesystem roots (`resolved == resolved.parent`) and resolve normalized path; validate `effort` against `{"", "low", "medium", "high", "xhigh", "max"}`, `print_timeout` against timeout regex, `conversation_id` against `_MODEL_RE`; validate `isinstance(..., bool)` for `has_session` and non-bool `int >= 0` for `last_update_id`; catch `(OSError, UnicodeDecodeError, json.JSONDecodeError)` and check `isinstance(raw, dict)` / `isinstance(chats_raw, dict)`.
- **Required tests (`tests/test_state.py`):** Test relative/nested `chat_dir`, root dir rejection, argv `-flag` injection in `effort`/`print_timeout`/`conversation_id`, `"false"` `has_session`, `true` `last_update_id`, non-dict root, bad UTF-8.

#### `BUG-STATE-02` (`P1`) — `async_save_state` iterates live mutable `state.chats` in worker thread & races writes
- **Locations:** `src/state.py:157, 183-185`.
- **Root cause:** `asyncio.to_thread(save_state, path, state)` reads `state.chats` and `cs.projects` off-loop while concurrent coroutines mutate them (`RuntimeError: dictionary changed size`), and parallel `to_thread` saves can overwrite newer state with older snapshots.
- **Fix specification:** Serialize state dict/JSON synchronously on the event loop inside `async_save_state`, acquire a per-path `asyncio.Lock`, and run only atomic file write + `os.replace` in `asyncio.to_thread`.
- **Required tests (`tests/test_state.py`):** Mutate `state.chats` concurrently across multiple `async_save_state` calls -> assert zero errors and latest snapshot wins.

#### `BUG-CFG-01` (`P1`) — `load_config` crashes on non-dict JSON / bad UTF-8 and coerces non-strings via `str(...)`
- **Locations:** `src/config.py:48-122`.
- **Root cause:** Missing `UnicodeDecodeError`/`OSError` -> `ConfigError`; non-dict root or `"telegram": "bad"` raises `AttributeError`; `"telegram": []` / `"agy": []` / `"allowed_chat_ids": false` masked by `or {}`/`or []`; `str(...)` coerces `123`/`true` into strings (`model: 123` passes `_MODEL_RE`). Also `default_workdir` is unused in `daemon.py`.
- **Fix specification:** Catch `(OSError, UnicodeDecodeError, json.JSONDecodeError)` -> `ConfigError`; verify `isinstance(raw, dict)`, `dict` sections when present, `list` for ID arrays (rejecting `bool`), and `isinstance(val, str)` for string config fields.
- **Required tests (`tests/test_config.py`):** Test non-dict root/sections, `[]` sections, `bool` IDs, `int`/`bool` `model`/`chats_root`/`default_workdir`, bad UTF-8.

---

### 4.5 Telegram Surface, Commands & Strings (`src/telegram.py`, `src/commands.py`, `src/strings.py`)

#### `BUG-TG-01` (`P0`) — `markdown_to_telegram_html` & `balance_html_tags` emit invalid Telegram HTML on common Markdown
- **Locations:** `src/telegram.py:142-169, 172-400`.
- **Root cause (reproduced):**
  1. Code fence regex (`L217`) makes `\r?\n?` optional, so single-line ```` ```hello``` ```` consumes `"hello"` as language and wipes out code; 4-backtick fences break.
  2. Link substitution (`L338-339`) runs before bold/italic/underline (`L341-356`), injecting `<i>` inside `<a href="https://example.com/_a_/_b_">`, and same on raw URLs.
  3. Link URL regex (`https?://[^\s\)]+`) truncates Wikipedia URLs with parentheses (`Python_(programming_language)`).
  4. Overlapping inline formatting (`**bold _italic** end_`) produces crossing tags (`<b>...<i>...</b>...</i>`), and `balance_html_tags` pops past `i` and leaves unmatched `</i>` in place -> Telegram HTTP `400 can't parse entities`.
  5. `$$...$$` (`L228`) runs before inline code `` `...` `` (`L303`) and tables (`L243`), corrupting `` `$$` `` and splitting tables on `|` inside inline code.
  6. Inline math `$...$` (`L314`) turns currency (`$5-$10`) into `<code>`.
  7. Literal `@@@TG_CB_0@@@` in text collides with placeholder tokens.
  8. CRLF (`\r\n`) breaks empty blockquote lines and horizontal rules; tab-indented bullets (`\t* item`) lose nesting.
- **Fix specification:** Normalize `\r\n`/`\r` to `\n`; use collision-safe per-call nonce placeholders; extract inline code before `$$` and tables (respecting inline code inside table rows); handle matching backtick fence counts (`>=3`) and single-line ```` ```code``` ```` properly; replace link parser with balanced-paren matching and protect `<a>` tags + raw URLs via placeholders before inline style passes; tighten inline math to reject currency ranges; rewrite `balance_html_tags` with proper nested stack closure/reopen and orphan closing-tag stripping.
- **Required tests (`tests/test_telegram_pure.py`):** Cover every repro case above (` ```hello``` `, 4-backtick fences, `_` in link & raw URL, balanced-paren Wiki URL, overlapping formatting, unmatched `</i>`, `` `$$` ``, `$5-$10`, `| \`a | b\` |`, literal `@@@TG_CB_0@@@`, CRLF blockquotes/HRs, `\t*` bullets).

#### `BUG-TG-02` (`P0`) — Chunking breaks code fences and violates Telegram's UTF-16 length limits
- **Locations:** `src/telegram.py:402-450, 486-533, 678, 707, 745-747, 767, 855-861, 909-915, 963-969`.
- **Root cause (reproduced):** `prepare_message_chunks` splits raw text before HTML conversion (leaving open ```` ```python ```` broken across chunk boundaries); all chunk/caption/edit limits use Python `len()` instead of UTF-16 code units (`"🔥" * 3900` = `7800` UTF-16 units > `4096`); `chunk_message(..., max_len=0)` loops infinitely.
- **Fix specification:** Add `_utf16_len` and `_truncate_utf16` (surrogate-safe); guard `max_len >= 1`; track open code fences across chunk boundaries (closing with ```` ``` ```` and reopening ```` ```lang ```` on next chunk); apply UTF-16 limits across `chunk_message`, `send_message`, `edit_message_text`, and media captions (`1024` UTF-16 units).
- **Required tests (`tests/test_telegram_pure.py`, `tests/test_telegram_http.py`):** Rename `test_chunk_default_max_is_4096` -> `3900`; test `"🔥" * 3900` UTF-16 chunking + caption truncation, fenced code split across chunks, `max_len=0` error/guard.

#### `BUG-TG-03` (`P0`) — Deleted `reply_to_message_id` / invalid `message_thread_id` drops entire reply
- **Locations:** `src/telegram.py:685-727, 865-883, 919-937, 973-991`.
- **Root cause:** If the user deletes their message in a group while `agy` runs, Telegram returns `400 Bad Request: message to be replied not found`. `L699` matches `"bad request"` too broadly, retries plain text **with the same dead `reply_to_message_id`**, fails again, and raises `RuntimeError`, losing the agent's reply. Same for `message thread not found` and `send_document`/`send_photo`/`send_video`.
- **Fix specification:** Narrow HTML fallback triggers to `"can't parse entities"`, `"find end of the entity"`, `"message is too long"` (not generic `"bad request"`). Handle `"message to be replied not found"` / `"replied message not found"` by retrying without `reply_to_message_id`, and `"message thread not found"` by retrying without `message_thread_id`, inside shared `_send_media` and `send_message` paths.
- **Required tests (`tests/test_telegram_http.py`):** Test `sendMessage` and `sendDocument` retry without `reply_to_message_id` on `message to be replied not found`, without `message_thread_id` on `message thread not found`, and don't HTML-fallback on `chat not found`.

#### `BUG-TG-04` (`P1`) — Filter leaks, redaction gaps, `bool` IDs, dropped media types, `get_file`/`answer_callback_query` bugs
- **Locations:** `src/telegram.py:52-125, 453-483, 546-560, 601-645, 779-791, 813-832, 834-994`.
- **Root cause:** `TelegramClient` leaks `TokenRedactingFilter` on `LOG` across instances; `TokenRedactingFilter` misses `Exception` `args` and URL-encoded/`\/bot` tokens; `parse_update`/`parse_callback_query` accept `bool` as `int` and drop `voice`/`audio`/`video`/`video_note`/`sticker`/`animation` (keeping caption while stripping attachment) and ignore `reply_to_message` context; `answer_callback_query` doesn't truncate toast > 200 UTF-16 units and ignores `ok=False`; `get_file` hardcodes `https://api.telegram.org` and buffers unbounded `r2.content`; `set_webhook`/`delete_webhook` don't check `ok`; `r.json()` crashes on non-JSON 502; `Timeout(35.0)` is tight for 30s poll / 50MB uploads; `p.read_bytes()` blocks event loop; `assert` fails under `-O`; `_post`/`_get` and `send_document`/`send_photo`/`send_video` duplicate code.
- **Fix specification:** Reject `bool` in ID parsers; guard `isinstance(text, str)`; handle `voice`/`audio`/`video`/`video_note` in `parse_update` + `reply_to_message` context; remove `self._filter` in `__aexit__` and redact `BaseException` args + URL-encoded tokens; truncate `answer_callback_query` text to 200 UTF-16 units; use `self._base_url` + size-bounded download in `get_file`; check `ok` on `set_webhook`/`delete_webhook`; handle non-JSON HTTP responses cleanly; extract shared `_request_with_429_retry` and `_send_media` helpers using `asyncio.to_thread(p.read_bytes)` and generous read/write timeouts.
- **Required tests (`tests/test_telegram_pure.py`, `tests/test_telegram_http.py`):** Cover bool ID rejection, filter removal on `__aexit__`, `Exception` arg redaction, 200-char toast truncation, custom `base_url` in `get_file`, non-JSON 502 handling, `set_webhook` `ok=False`.

#### `BUG-CMD-01` (`P0`) — `commands.py` vs live `agy 1.5.25` 21-column `conversation_summaries.db` schema & FD leaks
- **Locations:** `src/commands.py:207-300, 554-566`.
- **Root cause:** Live `~/.gemini/antigravity-cli/conversation_summaries.db` has 21 columns (`parent_conversation_id`, `nesting_depth`, `killed`, `step_count`, etc.). `commands.py` runs unfiltered queries on the event loop, letting subagent child runs and `killed=1` sessions crowd out user chats in `limit=5`; `with sqlite3.connect(...) as conn:` never calls `conn.close()` (FD leak); numeric `last_modified_time` raises `TypeError` at `L236, 274-275`, silently aborting row iteration.
- **Fix specification:** Inspect `PRAGMA table_info(conversation_summaries)` (keeping compatibility with 5-column test DBs in `tests/test_commands.py:163`). When present, filter `WHERE COALESCE(parent_conversation_id, '') = '' AND COALESCE(nesting_depth, 0) = 0 AND COALESCE(killed, 0) = 0`. Open via `contextlib.closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0))`, run in `asyncio.to_thread` for async command/callback paths, and coerce `str(mod_time or "")`.
- **Required tests (`tests/test_commands.py`):** Test 21-column DB filtering out subagent (`parent_conversation_id != ""` / `nesting_depth > 0`) and `killed=1` rows while preserving 5-column fixture compatibility.

#### `BUG-CMD-02` (`P1`) — Callback/URI validation, `nav:projects:` crash, `mh:` staleness, `@botname` fallback, HTML mangling & unimplemented commands
- **Locations:** `src/commands.py:14-15, 66-75, 101-110, 161-180, 356, 361-363, 384-620`.
- **Root cause:**
  1. `_normalize_workspace_uri` mishandles `file://localhost/E:/foo`, UNC `file://server/share/path`, and drive-relative `C:foo`.
  2. `newchat:<hash>` (`L524`) and `P:<cid>` (`L564`) assign `cs.chat_dir` without checking `Path(...).is_dir()` (broken turn + dropped on restart); `newchat:` resets session even on unknown hash.
  3. `P:<cid>` (`L551-552`) lacks `_MODEL_RE`-style validation (leading `-` injects CLI flag into `--conversation`) and `>64`-byte callback truncation/hashing (`L356`).
  4. `nav:projects:<offset>` (`L513-514`) crashes `int(parts[2])` on `"nav:projects:"` / non-int and allows negative offsets.
  5. `nav:model` (`L507`) & `mh:` (`L583`) run blocking `get_available_models()` on event loop, omit `agy_path` everywhere (`handle_text_command`, `handle_callback`, `daemon.py:217, 287`), and `mh:` breaks across daemon restarts / cache expiry.
  6. `/mode` lacks `.strip().lower()`; `/reset` leaves stale `cs.conversation_id`; `render_status` `.replace(home, "~", 1)` breaks on Windows case differences and `/home/username` prefix collisions; `/files` passes `""` when `chat_dir` and `default_workdir` are empty.
  7. When `bot_username == "?"`, `clean_bot == ""` causes `/cmd@other_bot` NOT to be rejected (`L409`).
  8. `stop_turn` callback edits `status_msg_id` while `turn.py:364` deletes it (race sends duplicate message); `/stop` touches `ACTIVE_STOPS` directly instead of `stop_chat()`; `/files`, `render_status`, and `project_chats_title` go through `markdown_to_telegram_html`, mangling `__foo_` underscores.
  9. `/files clean` is unimplemented (`L483-488`), `/queue` returns stub text instead of `_QUEUE.status()` (`L489-490`), `clean_inbox` / `FALLBACK_MODELS` imports (`L14-15`) and `cs.projects` (`state.py:42`) are unused/dead.
- **Fix specification:** Fix `_normalize_workspace_uri`; validate `is_dir()` in `newchat:` & `P:`; validate `conversation_id` safely & hash `P:` callback data >64 bytes; parse `nav:projects:<offset>` safely (`>= 0`); convert `handle_callback` to `async def` (or invoke `get_available_models_async(agy_path)` + persistent hash map) and plumb `agy_path`; normalize `/mode` input; clear `cs.conversation_id` on `/reset`; reject `/cmd@other_bot` whenever `target_bot` is present and doesn't match non-empty `clean_bot`; use `Path.is_relative_to(home)` in `render_status`; guard empty `wd` in `/files`; wrap filenames/paths in inline code backticks; wire `/files clean` -> `clean_inbox(wd, max_age_hours=0)` and `/queue` -> `_QUEUE.status()`.
- **Required tests (`tests/test_commands.py`):** Test `nav:projects:bad`, missing `dir` in `newchat:`/`P:`, `P:-flag` rejection, `/start@other_bot` when `bot_username="?"`, `/mode Plan`, `file://localhost/E:/foo`, `/files clean`, `/queue`, and `/files` with `__foo_`.

#### `BUG-STR-01` (`P2`) — `strings.py` untranslated `ru` string, stale help/effort text, `ValueError` in `t()`
- **Locations:** `src/strings.py:35, 40-52, 99, 180-197, 240, 271, 334-337`.
- **Root cause:** `ru` `"toast_mode"` (`L271`) is untranslated `"Mode: {value}"`; effort help omits `xhigh`/`max`; `/help` & `welcome` omit `/stop` and `/queue` (and new `/usage`, `/compact`); `t()` only catches `(KeyError, IndexError)`, not `ValueError` on malformed `{` format strings.
- **Fix specification:** Translate the `ru` `toast_mode` string, update help & effort strings for new levels/commands, and catch `(KeyError, IndexError, ValueError)` at `L336`.
- **Required tests (`tests/test_strings.py`):** Assert `ru` `toast_mode` translated, test malformed `{!bad}` in `t()`, verify all active slash commands appear in `/help`.
- **Note:** the `ru` table has since been removed; the bot is now English-only.

---

### 4.6 Media, OKF, Control, Health & Webhook (`src/media.py`, `src/okf_*.py`, `src/control.py`, `src/health.py`, `src/webhook.py`)

#### `BUG-MED-01` (`P0`) — `detect_output_files` can auto-exfiltrate `config.json` / `.env` / `.git` or fail on 0-byte files
- **Locations:** `src/media.py:195, 276-332`; `src/daemon.py:177-185`.
- **Root cause (reproduced):** `_BACKTICK_RE` matches any backticked token; when `cs.chat_dir` points to a real repository (via `/projects`), mentioning `` `config.json` `` or `` `.env` `` or `` `__init__.py` `` returns those paths from `detect_output_files()`, and `daemon.py:180` automatically sends `output_files[0]` to Telegram — leaking bot tokens/secrets or failing Telegram 400 on 0-byte files! Also `L324` uses `.lower()` instead of `os.path.normcase()`, collapsing distinct files on Linux.
- **Fix specification:** Reject `st_size <= 0` in `detect_output_files`; block sensitive paths/filenames (`config.json`, `.env`, `.env.*`, `*.pem`, `*.key`, `.git/**`, `.bridge-inbox/**`, `okf_memory/**`, `state.json`); restrict backticked auto-attachment safely (or require output-artifact context/extensions rather than prose filenames); use `os.path.normcase` for `seen_canonical`.
- **Required tests (`tests/test_media.py`):** Verify `` `config.json` ``, `` `.env` ``, `.git/config`, and 0-byte `__init__.py` are excluded; verify case sensitivity on POSIX.

#### `BUG-MED-02` (`P0`) — `normalize_file_uri` Windows drive-relative escape, `file://LOCALHOST/`, raw `#`/`?`/`)` corruption, inbox bugs & blocked multimodal formats
- **Locations:** `src/media.py:15-44, 66-189, 194, 226-274`; `src/telegram.py:56-60`.
- **Root cause (reproduced):**
  1. `normalize_file_uri("E:relative.txt", workdir=temp_on_C)` escapes `workdir` because `Path("E:relative.txt").is_absolute()` is `False` while `Path(workdir) / Path("E:relative.txt")` drops `workdir`!
  2. `^file://localhost/` (`L239`) is case-sensitive (`file://LOCALHOST/...` fails); UNC `file://server/share` loses `\\`; `unquote` + `#`/`?` splitting runs on raw paths too (`issue#1.txt` truncated to `issue`); `.strip("'\"<>`()")` strips trailing `)` in `report_(1)`; `_POSIX_PATH_RE` misses `/root/`, `/srv/`, `/mnt/`, `/Volumes/`.
  3. `save_to_inbox` (`L98-99`) uses `int(time.time())`, overwriting same-second uploads with identical names; `list_inbox` (`L121-126`) lacks `f.is_file()` (returns `subdir (0B)` and crashes on broken symlinks); `_handle_photo`/`_handle_document` crash on `"file_size": None` and never check `len(data)` post-download; `_safe_filename("CON .txt")` fails reserved-name check (`split(".")[0]` not stripped) and truncates `[:120]` *after* `rstrip(". ")`.
  4. `ALLOWED_DOC_MIMES` / `safe_exts` (`L22-44`) block Office/OpenDocument (`.docx`, `.doc`, `.pptx`, `.ppt`, `.xlsx`, `.xls`, `.odt`, `.odp`, `.ods`), block uncompressed images sent as files, and `parse_update` drops `voice`/`audio`/`video`/`video_note`.
- **Fix specification:** Reject drive-relative `^[A-Za-z]:(?![\\/])` and root-relative paths; apply `unquote` & `#`/`?` stripping strictly to `file:` URIs (trying exact raw path before optional `#L...` fallback); handle `file://localhost/` case-insensitively and UNC paths; preserve trailing balanced `)`; use `time.time_ns()`/collision suffix in `save_to_inbox`; guard `f.is_file()` & broken symlinks in `list_inbox`; validate `(doc.get("file_size") or 0)` and post-download `len(data) <= limit`; strip stem in `_safe_filename` & strip trailing `. ` after `[:120]`; expand `ALLOWED_DOC_MIMES`/`safe_exts` for Gemini 4 Office/OpenDocument, image documents, and audio/video.
- **Required tests (`tests/test_media.py`):** Cover `E:rel.txt`, `file://LOCALHOST/...`, `issue#1.txt`, `report_(1)`, same-second `save_to_inbox` collisions, `"file_size": None`, oversized post-download `data`, `list_inbox` subdir/symlink, `_safe_filename("CON .txt")`, Office/OpenDocument formats.

#### `BUG-OKF-01` (`P1`) — `okf_exporter` / `okf_validator` crashes & `okf_memory` repo pollution / cross-chat leak
- **Locations:** `src/okf_exporter.py:83, 106, 140, 247, 263-264, 273, 286`; `src/okf_validator.py:34, 49, 55, 61, 81`; `src/okf_memory.py:56-108, 126-130, 159-163`; `tests/test_okf.py:131`.
- **Root cause:**
  1. `okf_exporter.py:273` runs `frontmatter.get("tags", ["default"])[-1]` (`IndexError` on `[]`, `TypeError` on `None`/`int`, last char on `"solo"`).
  2. `okf_exporter.py:247, 286` & `okf_validator.py:61` use `content.split("---", 2)` (breaks on `---` in YAML values or HR in body); `okf_validator.py:81` `not str(frontmatter["type"]).strip()` treats `type: null` (`"None"`), `[]`, `{}` as valid!
  3. `okf_exporter.py` doesn't deduplicate `safe_filename(cname)` dirs, collides flat node stems across communities, omits `allow_unicode=True`, and skips `unquote`.
  4. `okf_memory.attach_memory()` runs every turn (`daemon.py:170`), while `memory_prompt()` is never wired in; writes `okf_memory/` inside user project repos, leaks **all** `chat_id`s into `concepts/bridge_state.md`, writes stale specs (`0.2.0`, `@Gemini_to_im_bot`, `Queue depth: 10`), and appends unboundedly/non-atomically to `log.md`.
- **Fix specification:** Parse frontmatter via `r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)"` (`re.DOTALL`); require `isinstance(frontmatter.get("type"), str) and bool(frontmatter["type"].strip())`; guard `tags` safely; deduplicate community directories; move `okf_memory` out of user repo workdirs (or make opt-in / store under `~/.antigravity/bridge/memory/<chat_id>`), isolate per-chat state, read real `VERSION`/limits, cap `log.md` atomically, and fix typo in `tests/test_okf.py:131`.
- **Required tests (`tests/test_okf.py`):** Test `tags: []`/`null`/`"solo"`, `title: "a --- b"`, `type: null`, community name collision, and `okf_memory` cross-chat isolation.

#### `BUG-CTL-01` (`P0`) — `src/control.py` bot-token leak, crash on bad payload, negative `lines` slice bug, ignored env overrides
- **Locations:** `src/control.py:12, 48-72, 86-97, 112-135`; `src/platform_compat/{_windows.py:169,_posix.py:98}`.
- **Root cause:** `_check_telegram` formats raw `err` from `httpx.get(f".../bot{bot_token}/getMe")` without `sanitize_token()`; `handle([])` crashes (`AttributeError`), `lines="bad"` crashes (`ValueError`), `lines=-5` returns `text[5:]` (all lines except first 5!); `AGY_BRIDGE_LOG_FILE` and `AGY_BIN` are ignored; `subprocess.run` lacks `timeout` and `encoding="utf-8", errors="replace"`; `httpx` logger isn't suppressed for direct `handle()` callers; `_check_agy_auth` only checks folder existence.
- **Fix specification:** Sanitize `err` with `sanitize_token(str(err), bot_token)`; validate `isinstance(payload, dict)` and clamp `lines = max(1, min(int(...), 10000))`; honor `AGY_BRIDGE_LOG_FILE` and `AGY_BIN`; add `timeout=10, encoding="utf-8", errors="replace"` + `_CREATE_NO_WINDOW` to subprocess checks; suppress `httpx`/`httpcore` logging at module/call scope; return valid JSON in `main()` on unexpected exceptions.
- **Required tests (`tests/test_control.py`):** Assert token redacted on `httpx.ConnectError`; test `handle([])`, `handle({"action": "logs", "lines": -5})`, `lines="bad"`.

#### `BUG-HLT-01` (`P2`) — `src/health.py` port/metric drift, env crash, query-string routing, unbounded headers
- **Locations:** `src/health.py:5, 13, 16, 33-37, 65-86, 89-130`; `src/daemon.py:501`.
- **Root cause:** Default port `9099` vs `9100` in installers/docs; `record_latency()` never called; metric names (`bridge_*`) differ from `docs/operations.md` (`antigravity_bridge_*`); invalid `AGY_BRIDGE_HEALTH_PORT` / `AGY_BRIDGE_MEMORY_LIMIT` crashes import; `req.split(" ")[1]` breaks on extra whitespace and ignores `?query`; returns `200 OK` on any path/method; unbounded header drain; daemon crashes if port busy.
- **Fix specification:** Align default port (`9100` or clean config/env fallback with safe integer parsing), wire `record_latency` from `daemon.py` or remove dead metric, normalize request line with `split()` + strip `?query`, cap header drain (`<= 100` lines), return `404`/`405` properly, and remove unused `import gc`.
- **Required tests (`tests/test_health.py`):** Test `/metrics`, `/metrics?x=1`, `/unknown` -> 404, `POST /` -> 405, >100 headers cap.

#### `BUG-WH-01` (`P0`) — `src/webhook.py` DoS, packet-split body loss, smuggling, auth-after-body, non-dict crash
- **Locations:** `src/webhook.py:16, 19-22, 25-114`; `src/daemon.py:367, 528`.
- **Root cause:** `WEBHOOK_PATH` unused (method/path ignored); unbounded header loop + per-chunk `timeout=5` slowloris; `Content-Length` unchecked for negative, duplicate, or huge values (`OOM`), and missing `Content-Length` (`0`) breaks packet-split TCP reads (`json.loads(b"") -> 500`); trailing body bytes not sliced to `content_length`; secret verified *after* buffering body; non-dict JSON (`[]`) queued into unbounded `_webhook_updates` and crashes `daemon.py:367`; malformed JSON returns `500` instead of `400`.
- **Fix specification:** Enforce `POST` + exact `WEBHOOK_PATH` (`405`/`404`); cap header bytes (`16 KiB`) & body bytes (`1 MiB`) under one request deadline; verify `_verify_secret` on headers *before* reading body (`403`); reject duplicate/negative/missing/zero `Content-Length` (`400`/`413`); read exact `content_length` bytes (`400` on EOF truncation), parse `json.loads` (`400` on decode error), require `isinstance(update, dict)` (`400` otherwise), bound `_webhook_updates` queue depth (`deque(maxlen=1000)` / `503`), set `_webhook_wakeup` event, and include `Connection: close`.
- **Required tests (`tests/test_webhook.py`):** Test `GET /webhook` -> 405, `POST /wrong` -> 404, `Content-Length: -1` -> 400, oversized `Content-Length` -> 413, invalid secret before body read, packet-split body, trailing bytes beyond `Content-Length`, `[]` -> 400, bad JSON -> 400.

---

### 4.7 Packaging, Installers, Services, CI & Docs (`BUG-INFRA-*`)

#### `BUG-INFRA-01` (`P0`) — Broken `antigravity-extension.json` & obsolete `~/.gemini/extensions/` install path
- **Locations:** `antigravity-extension.json`, `install.sh:12, 20-23, 83`, `systemd/antigravity-telegram-bridge.service.template:8`, `README.md`, `docs/*`.
- **Fix specification:**
  1. Replace `antigravity-extension.json` with a valid **`plugin.json`** (`"$schema": "https://antigravity.google/schemas/v1/plugin.json"`, kebab-case `name`, `version` synced with `VERSION`, `displayName`, `description`, etc.) plus either a `skills/telegram-bridge/SKILL.md` + `bin/` wrapper or an MCP JSON-RPC stdio server entry in `mcp_config.json` (plus `mcp.json` for Agent Plugins 1.1.0 compatibility), verified with `agy plugin validate . --strict --json`.
  2. Update `install.sh` and docs to install/support `~/.gemini/config/plugins/` (or relative `$SCRIPT_DIR` instead of `exit 2` outside `~/.gemini/extensions/...`).

#### `BUG-INFRA-02` (`P0`) — `install.ps1` UTF-8 BOM breaks `agytele.pth`, omits `-e .`, `icacls`/XML bugs, visible task window
- **Locations:** `install.ps1:34-40, 54-58, 69-78`, `windows/antigravity-telegram-bridge.task.xml:43, 57`.
- **Fix specification:** Replace `uv pip install ... pyyaml httpx` + `Set-Content -Encoding utf8 ... agytele.pth` with `uv pip install --python $VenvPython --link-mode=copy -e $PluginDir`. Resolve current SID/identity via `[System.Security.Principal.WindowsIdentity]::GetCurrent()` and check `$LASTEXITCODE` on `icacls`; XML-escape `__USER__` and use `.Replace(...)` instead of `-replace`; use `pythonw.exe` / `<Hidden>true</Hidden>` in `task.xml`.

#### `BUG-INFRA-03` (`P0`) — `stop.ps1` / `restart.ps1` orphan the real `uv` Python daemon process on Windows
- **Locations:** `stop.ps1:16-23`, `restart.ps1:7-24`, `stop.bat:3`, `restart.bat:3`.
- **Root cause (reproduced live):** `uv venv` creates `.venv\Scripts\python.exe` as a stub launcher (`PID A`) that spawns the real `uv\python\...\python.exe -m src.daemon` (`PID B`, `ParentProcessId: PID A`). `stop.ps1:17` only matches `$PSScriptRoot` in `CommandLine`, killing `PID A` only and leaving `PID B` orphaned!
- **Fix specification:** Walk `Win32_Process` parent->child tree (match `CommandLine` containing `$PSScriptRoot` OR child PIDs whose parent matched, plus `taskkill /F /T /PID`), wait for process exit confirmation, set `$ErrorActionPreference = 'Stop'` in `restart.ps1`, and propagate exit codes in `.bat` wrappers (`exit /b %ERRORLEVEL%`).

#### `BUG-INFRA-04` (`P1`) — `install.sh` / `stop.sh` / `restart.sh` / `systemd` / CI / worktree / doc leftovers
- **Locations:** `install.sh:20, 62`, `stop.sh:12`, `restart.sh:11, 20`, `systemd/antigravity-telegram-bridge.logrotate:1, 15`, `systemd/antigravity-telegram-bridge.service.template:17-28`, `.github/workflows/test.yml:5-7, 18`, `.claude/worktrees/relaxed-curie-3375b9`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `README.md`, `docs/*`.
- **Fix specification:**
  - Fix `install.sh` `realpath` under `set -euo pipefail` before error message; template `logrotate` with `__HOME__`/`__USER__`; add systemd hardening directives (`NoNewPrivileges=true`, `RestrictAddressFamilies=...`, `RestrictSUIDSGID=true`) aligned with `SECURITY.md` or update `SECURITY.md` honestly.
  - Scope `stop.sh` to `$SCRIPT_DIR` / PID file and wait for exit; configure `restart.sh` fallback log file and `AGY_BRIDGE_HEALTH_PORT=9100`.
  - Add `develop` branch trigger and Python `"3.14"` to `.github/workflows/test.yml`.
  - Remove/reconcile stale dirty worktree `.claude/worktrees/relaxed-curie-3375b9` (`1dfb91d`).
  - Scrub `kimi-to-im` / `CTI_*` / `v1.0.12` / literal numeric IDs / conflicting GitHub URLs across `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `README.md`, and `docs/*` (syncing version `0.1.1` / `0.2.0`).

---

## 5. Agent-Ready Implementation Plan (Work Packages)

The fixes split cleanly into **non-overlapping file sets** so multiple agents can execute Phases 0 and 1 without merge conflicts, followed by verification and optional Phase 2 (`agy acp`).

### Phase 0 & Phase 1 Work Packages

| Work Package | Bug IDs Covered | Owned Files (Exclusive Write Scope) | Dependencies |
|---|---|---|---|
| **WP-1: Subprocess & Platform Compat** | `BUG-RUN-01..06` | `src/agy_runner.py`, `src/platform_compat/_windows.py`, `src/platform_compat/_posix.py`, `tests/test_agy_runner.py`, `tests/test_platform_compat.py` | None |
| **WP-2: Models, Skills Gate & Turn Engine** | `BUG-TURN-01..07`, `BUG-MOD-01` | `src/models.py`, `src/skills_gate.py`, `src/turn.py`, `tests/test_models.py`, `tests/test_skills_gate.py`, `tests/test_turn.py`, `tests/test_status_updater.py` | Coordinate shared `AgyResult`/timeout/mode helper signatures with **WP-1** & **WP-6** |
| **WP-3: State & Config Validation** | `BUG-STATE-01..02`, `BUG-CFG-01` | `src/state.py`, `src/config.py`, `tests/test_state.py`, `tests/test_config.py` | Agree allowed `mode`/`effort`/`timeout`/`cid` validators with **WP-1** & **WP-6** |
| **WP-4: Daemon, Queue, Health & Webhook** | `BUG-DMN-01..05`, `BUG-HLT-01`, `BUG-WH-01` | `src/daemon.py`, `src/queue.py`, `src/health.py`, `src/webhook.py`, `tests/test_daemon.py`, `tests/test_queue.py`, `tests/test_health.py`, `tests/test_webhook.py` | Needs final signatures from **WP-1**, **WP-2**, **WP-3**, **WP-6** (`handle_callback` async, `detect_output_files` on `code==0`) |
| **WP-5: Telegram Formatting & HTTP Client** | `BUG-TG-01..04` | `src/telegram.py`, `tests/test_telegram_pure.py`, `tests/test_telegram_http.py` | None |
| **WP-6: Commands, Strings & `agy usage`/DB** | `BUG-CMD-01..02`, `BUG-STR-01`, `/usage`, `/compact` | `src/commands.py`, `src/strings.py`, `tests/test_commands.py`, `tests/test_strings.py` | Agree `EFFORT_CHOICES`, `MODE_CHOICES`, `DEFAULT_MODEL`, `async handle_callback` with **WP-2**, **WP-3**, **WP-4** |
| **WP-7: Media & OKF Layer** | `BUG-MED-01..02`, `BUG-OKF-01` | `src/media.py`, `src/okf_exporter.py`, `src/okf_memory.py`, `src/okf_validator.py`, `tests/test_media.py`, `tests/test_okf.py` | Coordinate `attach_memory` scope & `clean_inbox` / `detect_output_files` contract with **WP-4** & **WP-6** |
| **WP-8: Control, Plugin Manifest, Scripts, CI & Docs** | `BUG-CTL-01`, `BUG-INFRA-01..04` | `src/control.py`, `tests/test_control.py`, `plugin.json` (replacing `antigravity-extension.json`), `install.*`, `restart.*`, `stop.*`, `windows/*`, `systemd/*`, `.github/workflows/test.yml`, `README.md`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `docs/*` | Run after **WP-1..WP-7** stabilize feature surface & port `9100` |

### Shared Interface Contracts (Lock Before Parallel Dispatch)
1. **`AgyResult` (`src/agy_runner.py`):** Keep `text, exit_code, stderr, usage=None`, adding `error: str = ""` and `finished_reason: str = ""` (optional `denied_actions: tuple[str, ...] = ()`).
2. **Modes & Efforts (`src/config.py`, `src/state.py`, `src/commands.py`, `src/agy_runner.py`):**
   - `EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "max")`.
   - `MODE_CHOICES`: accept `"auto"` (`"code"` alias), `"accept-edits"`, `"plan"`; `_build_args` passes `--mode <resolved>` and omits `--dangerously-skip-permissions` when `plan`.
3. **Duration Helper (`src/turn.py` / `src/agy_runner.py`):** Normalize unitless positive integers (`"100"` -> `"100s"`), `"0"` -> `None` outer asyncio timeout / `"0s"` flag, and set outer asyncio timeout to `dur + 30.0`.
4. **`handle_callback` (`src/commands.py`):** Make `async def handle_callback(...)` (or provide async wrapper) accepting `agy_path: str = "agy"` on both `handle_text_command` and `handle_callback`, updated at both `src/daemon.py` call sites and in `tests/test_commands.py`.
5. **Quota & Compact Commands (`agy 1.5.25`):** Wire `/usage` to `agy usage --json` (shared async TTL helper also usable by `format_usage_footer`) and `/compact` to `agy conversations compact --yes <id>`.

### Acceptance Criteria & Verification Gate
After completing `WP-1` through `WP-8`, all of the following must pass cleanly with zero skipped/deselected tests:
1. `uv run --no-sync pytest -v` (full unfiltered suite green on Windows & Linux CI, Python `3.11`–`3.14`).
2. `agy plugin validate . --strict --json` exits `0` with `0` errors.
3. Read-only smoke checks on target OS:
   - `uv run --no-sync python -m src.control` with `{"action": "setup"}` returns valid JSON with no leaked tokens.
   - On Windows: `install.ps1` creates working `.venv` with `-e .` (no BOM `.pth`), and `stop.ps1` terminates the child `uv` Python process tree completely (`0` remaining `src.daemon` processes).

---

### Phase 2 — Strategic Migration (`agy acp`)
Once `WP-1`–`WP-8` stabilize `-p` mode, evaluate replacing per-turn `agy -p` subprocesses with a persistent **`agy acp`** stdio JSON-RPC 2.0 client:
- **Solves permanently:** true `/mode plan` & interactive Telegram inline approval buttons (`session/request_permission` + `autoReview` metadata), subagent elicitation prompts, live `/thinking` thought streaming (missing in `stream-json`), clean `session/cancel` / mid-turn steering without `taskkill`, and `session/fork`.
- **Pre-migration check:** Confirm `initialize` `clientInfo` handling in `agy acp` does not filter required third-party models (Claude 5.5 / GPT-OSS) for your user accounts. *(Do not migrate to `google-antigravity` Python SDK unless OAuth users are out of scope, as the SDK requires `GEMINI_API_KEY` or GCP ADC.)*

#### Phase 2 status (`2026-12-05`): implemented on `feat/acp-backend` (uncommitted, pending review)

- **Done:** `src/acp_client.py` (persistent `agy acp --process-per-session` client, restart on crash, agent→client request handling), `src/acp_runner.py` (turn → `AgyResult`, settings applied only when changed, `session/cancel` for `/stop` and `/timeout`), and `src/acp_permissions.py` (Telegram Allow once / Always allow / Deny buttons, auto-deny after `agy.permission_timeout`). New config keys are `agy.backend` (`"acp"` default, `"print"` fallback) and `agy.permission_timeout`. There is also a new bridge mode, `ask` (ACP `default`). Architecture is in `docs/design.md` § "ACP backend".
- **Verified live (agy 1.5.25):** the `initialize` / `session/new` / `set_model` / `set_mode` / `set_config_option thought_level` shapes; `session/resume` (also in a fresh process), plus `session/load` with history replay; and that `sessionId` equals the agy `conversation_id` (`session/list` IDs ⊂ `conversation_summaries.db`). Also verified: one end-to-end turn through the new runner, worker spawn under `--process-per-session`, and a clean process-tree shutdown.
- **Pre-migration check result:** `session/new` offered only `gemini-4-hydrogen-{low,medium,high,xhigh}` on this account, and `session/set_model claude-opus-5-5` returned `-32602 Unknown model ID`. `agy models` lists the same four models for this account, so this is an account restriction, not ACP filtering.
- **Stub-tested only** (`tests/test_acp.py`, `tests/fake_acp_agent.py`): `session/request_permission` (the user's agy settings auto-approve everything), elicitation and other unknown agent requests, and crash/restart. Cancel through the runner is stub-tested only too: probe C verified `session/cancel` live, but the live runner turn finished before the stop landed.
- **Not done:** live thought streaming (agy sent no `agent_thought_chunk` in testing), `session/fork`, mid-turn steering, and token-level reply streaming to Telegram.

---

## 6. Primary Sources

- **Antigravity:** `https://antigravity.google/llms.txt`, `https://antigravity.google/docs/changelog.md`, `https://github.com/google-antigravity/antigravity-cli/blob/main/CHANGELOG.md`, `https://antigravity.google/docs/cli/{reference,headless,acp,conversations,modes,commands/effort}.md`, `https://antigravity.google/docs/{models,plugins,build-plugins,skills,hooks,customization-discovery,mcp,sdk/overview}.md`, `https://antigravity.google/schemas/v1/{plugin,settings}.json`.
- **Gemini & Gemini CLI:** `https://ai.google.dev/gemini-api/docs/{changelog,deprecations,thinking}.md.txt`, `https://aistudio.google.com/docs/{whats-new-gemini-3.8,whats-new-gemini-4-argon,whats-new-gemini-4-carbon,whats-new-gemini-4-hydrogen,whats-new-gemini-4-neon,long-decode,document-processing,video-understanding,rate-limits,cli}.md`, `https://docs.cloud.google.com/gemini-enterprise-agent-platform/docs/release-notes`, `https://github.com/google-gemini/gemini-cli`.

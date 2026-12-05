# Session Handoff — 2026-12-05: `agytele-update.md` implementation, install & first live bug

A summary of one working session for a fresh agent. The authoritative bug spec is
[`docs/agytele-update.md`](agytele-update.md): bug IDs below (`BUG-RUN-01`, …) refer to it and are
not re-described here. The code itself is the source of truth for details; use `git diff` against
the starting commit.

## TL;DR

- **Starting point:** `develop` @ `b2e666a` (`VERSION` 0.1.1).
- **Implemented:** every bug in `docs/agytele-update.md` §4 (work packages WP-1…WP-8), using 4
  parallel subagents. Phase 2 (`agy acp` migration) was **not** started.
- **Tests:** full suite is green — `uv run --no-sync pytest -q` → **722 passed, 1 skipped**. The skip
  is a POSIX-only case-sensitivity test in `tests/test_media.py`. It also passes under Python 3.13
  in an isolated env.
- **Plugin:** `agy plugin validate . --strict --json` → exit 0. The only finding is a note that
  there's no logo.
- **Deployed:** `install.ps1` was run, and the bridge is **running live** as the Windows scheduled
  task `AntigravityTelegramBridge`.
- **First live bug, fixed:** a retired model saved per chat caused `invalid model selection` and 11
  pointless retries. This is now self-healing (see §5).
- **Nothing is committed.** 67 tracked files are modified, plus new untracked files (§7). The branch
  is `develop`.
- **Waiting on the user:** whether to stop sending `--mode auto` (§6.1).

## 1. Constraints that shaped the work

- **No live agy turns.** The user's AI Plus quota (which covers Antigravity) was at 0% all session,
  so live `agy -p` turns fail. Everything was tested with stub subprocesses or monkeypatching. Calls
  that don't need quota are fine: `agy models`, `agy usage --json`, `agy --version`,
  `agy plugin validate`, and `agy -p` with an invalid model, which fails at validation.
- **Global user instructions:** `~/.claude/CLAUDE.md`, plus the user's memory dir. Key points:
  inline comments ≤ 2 sentences; subagents only when asked; uv-first, but README must also document
  pip-venv and conda; Bash commands under ~7.5k chars; scheduled-task XML needs
  `<Author>`/`<Date>`; commit only when asked.

## 2. Contracts locked before parallel work (written by the lead)

These are the shared seams every work package builds on. Keep their signatures stable.

| Contract | Where |
|---|---|
| Modes, effort levels, durations, conversation-ID validators: `normalize_mode`, `resolve_cli_mode`, `EFFORT_LEVELS`, `split_effort_suffix`, `is_orchestrator_model`, `normalize_duration_flag`, `outer_timeout_seconds`, `is_valid_conversation_id`, etc. | `src/agy_options.py` (new) + `tests/test_agy_options.py` |
| `agy usage --json` reader: TTL-cached per `agy_path`, concurrent calls share one subprocess, child killed on cancel or timeout | `src/agy_usage.py` (new) + `tests/test_agy_usage.py` |
| `AgyResult.error`, `.finished_reason`, `.denied_actions` | `src/agy_runner.py` |
| `async def handle_callback(cq, cs, cfg, agy_path="agy")`; `handle_text_command(..., agy_path=)` | `src/commands.py` |
| `BridgeReply.edit_message: bool = True` (the `stop_turn` callback answers with a toast only) | `src/commands.py` |
| `DaemonInfo.agy_path` | `src/daemon.py` |
| `compat.no_window_kwargs()` (`CREATE_NO_WINDOW` for helper subprocesses) | `src/platform_compat/` |
| `InboundMessage.voice/audio/video/video_note/reply_to_text` | `src/telegram.py` |

## 3. Parallel implementation (4 subagents, medium effort, file sets don't overlap)

| Agent | Work packages / bug IDs | Owned files |
|---|---|---|
| 1 | WP-1 + WP-2: `BUG-RUN-01..06`, `BUG-TURN-01..07`, `BUG-MOD-01` item 2 | `agy_runner.py`, `platform_compat/*`, `turn.py`, `skills_gate.py` |
| 2 | WP-3 + WP-6 + models: `BUG-STATE-01..02`, `BUG-CFG-01`, `BUG-CMD-01..02`, `BUG-STR-01`, `BUG-MOD-01` items 1, 3, 4, `/usage`, `/compact` | `state.py`, `config.py`, `commands.py`, `strings.py`, `models.py` |
| 3 | WP-4 + WP-7: `BUG-DMN-01..05`, `BUG-HLT-01`, `BUG-WH-01`, `BUG-MED-01..02`, `BUG-OKF-01` | `daemon.py`, `queue.py`, `health.py`, `webhook.py`, `media.py`, `okf_*.py` |
| 4 | WP-5 + WP-8: `BUG-TG-01..04`, `BUG-CTL-01`, `BUG-INFRA-01..04` | `telegram.py`, `control.py`, installers, stop/restart scripts, `windows/`, `systemd/`, CI, README/docs, `plugin.json`, `skills/`, `bin/` |

All agents reported every bug in scope as done, with regression tests.

### Integration fixes by the lead, after the agents finished

- **Same-chat ordering:** rapid messages from one chat could run out of order, because
  `_ensure_chat_state_async` awaited before the per-chat lock. Chat state is now resolved inside
  the lock in `_run_turn_locked` (`src/daemon.py`).
- **Windows logging:** under `pythonw.exe` there's no console (`sys.stderr` is `None`), so
  `_configure_logging` only adds a console handler when `sys.stderr` exists.
- **Line endings:** `.gitattributes` pins `bin/agy-telegram-bridge` to LF.
- **Example config:** `config.example.json` uses `"mode": "auto"`.
- **Test isolation:** `tests/conftest.py` has an autouse fixture that points `AGY_BRIDGE_MEMORY_DIR`
  at a temp dir, so tests never write into the real home dir.
- **Usage fetch cancellation:** `src/agy_usage.py` kills the child process on cancel as well as on
  timeout.

### Other housekeeping

- **Stale worktree removed:** `.claude/worktrees/relaxed-curie-3375b9` and its branch
  `claude/relaxed-curie-3375b9` (commit `1dfb91d`, already merged into `develop`) are gone, with the
  user's approval.

## 4. Deployment performed

1. **Pre-check:** the task existed but was disabled; no daemon process was running; port 9100 was
   free.
2. **Ran `install.ps1`.** It rebuilt the editable install in `.venv`, removed the stale BOM
   `agytele.pth`, and junction-linked the repo to
   `%USERPROFILE%\.gemini\config\plugins\telegram-bridge`. It also re-registered the hidden task
   (`pythonw.exe -m src.daemon`; logon trigger plus a 1-minute repeat trigger;
   `MultipleInstancesPolicy=IgnoreNew`), set the user env vars `AGY_BRIDGE_LOG_FILE`,
   `AGY_BRIDGE_HEALTH_PORT=9100` and `PYTHONUNBUFFERED=1`, and restricted `config.json`'s ACL to the
   user's SID.
3. **Started** the task with `bin\agy-telegram-bridge.ps1 start`.
4. **Restarted** it later via `restart.ps1` to load the §5 fix. `stop.ps1` killed the full
   launcher → interpreter tree with no orphan, which confirms the `BUG-INFRA-03` fix live.
5. **Verified:** `http://127.0.0.1:9100/health` returns `ok`; the log shows a clean startup with
   agy 1.5.25 and `mode=auto`.

**Runtime locations:** state is in `%USERPROFILE%\.antigravity\bridge\state.json` and the log in
`%USERPROFILE%\.antigravity\bridge\logs\bridge.log`. OKF memory now lives in
`%USERPROFILE%\.antigravity\bridge\memory\<chat_id>`.

## 5. Live bug diagnosed and fixed: stale per-chat model

- **Symptom:** the user sent "Hello" and got `agy exited with an error (code 1)` plus
  `invalid model selection (--model "gemini-3.7-flash-high" ...)`.
- **Root cause:** an old `/model` choice was saved in `state.json`. `load_state` only checks argv
  safety, not whether the model still exists. agy 1.5.25 rejects retired slugs upfront.
- **Made worse by retries:** the error was treated as retryable, so it ran 11 times over about 70s.
- **`/reset` didn't help:** it never clears `cs.model`.
- **Fix (`src/turn.py`, plus `strings.py` key `model_unavailable_reset` in en/ru):**
  - `_is_invalid_model()` makes the error non-retryable.
  - `_run_agy_with_retry` steps down: the chat model is cleared (and persisted), then the config
    model is skipped for that turn (never rewritten), then agy's account default.
  - The reply starts with a notice.
- **Regression tests (`tests/test_turn.py`):** `test_invalid_model_error_is_not_retryable`,
  `test_stale_persisted_chat_model_self_heals` (real seam: state file → `load_state` →
  `execute_agy`), `test_stale_config_model_falls_back_to_agy_default`,
  `test_invalid_model_with_no_fallback_fails_once`.
- **Live state:** the affected chat heals itself on its next message. No manual edit is needed.

## 6. Open items / next steps

### 6.1 Pending user decision — `--mode auto` warning

Every turn logs `warning: --mode auto is not available for this account; continuing in the default
mode`. The bridge now always passes `--mode <resolved>`, per `BUG-RUN-01` (`_build_args` in
`src/agy_runner.py`). The lead's recommendation: don't pass `--mode` for unset or `auto`/`code`
modes, only for an explicit `plan` or `accept-edits`. Keep omitting
`--dangerously-skip-permissions` for `plan`. Wait for the user's answer before changing this.

### 6.2 Verify once quota resets (no live agy turn has run yet)

- `/mode plan`: agy should not edit files.
- `/effort xhigh`, `/timeout 100` (normalized to `100s`), `/timeout 0`.
- `/usage` and `/compact`.
- A normal chat turn: check the usage footer, which now uses the `agy usage` buckets and shows
  in/cached/out/thinking token counts.
- The affected chat's next message: expect the `model_unavailable_reset` notice.

### 6.3 Not done / optional

- **Commit:** only when the user asks. Group commits by work package (the bug IDs make good commit
  scopes). Expect CRLF→LF normalization warnings; `.gitattributes` handles them on commit.
- **Executable bits:** `git update-index --chmod=+x stop.sh restart.sh bin/agy-telegram-bridge`.
  The scripts currently work through `bash <script>`.
- **Small strings:** a friendlier string for agy's "conversation not found" (agent-suggested en/ru
  text: "⚠️ That conversation no longer exists in agy. Your next message will start a fresh session.").
  Also, surface `AgyResult.denied_actions` to the user.
- **Logo:** add `"logo"` to `plugin.json` (the validate note).
- **Old OKF folders:** `okf_memory/` folders inside user project repos were left behind, not
  migrated or deleted.
- **Dead constant:** `AGY_TIMEOUT_S` in `src/turn.py` is unused.
- **pytest basetemp:** the fixed `--basetemp=.pytest_tmp` in `pyproject.toml` collides when pytest
  runs concurrently. That only mattered during the parallel-agent phase.
- **Phase 2:** the `agy acp` migration (`docs/agytele-update.md` §5).

### 6.4 Known limitations, accepted

- **Lost updates (`BUG-DMN-01`):** saving `last_update_id` protects against restarts. But while
  polling, Telegram still treats an update as confirmed once a later offset is requested, so an
  update aborted mid-turn isn't redelivered.
- **Timing clock (`BUG-TURN-05`):** `StatusUpdater` uses `time.perf_counter()` instead of
  `time.monotonic()`, because `monotonic` only ticks about every 16 ms on Windows.
- **`LICENSE`:** it keeps the upstream kimi-to-im copyright line, as MIT requires.
- **Secrets in git history:** Agent 4 replaced a revoked token fragment and real bot/user IDs in
  `docs/security-scan.md` and `docs/agy-bridge-safety-architecture.md` with placeholders. The
  values still exist in git history.

## 7. Behaviour and operational changes worth knowing

- **Modes:** `auto` (legacy `code` is accepted and stored as `auto`), `accept-edits`, `plan`.
  `plan` never gets `--dangerously-skip-permissions`.
- **Effort and default model:** effort levels are `low|medium|high|xhigh|max`; the default model is
  `gemini-4-hydrogen`.
- **Webhook:** it only accepts `POST /webhook` (the setWebhook URL must end in `/webhook`).
  `AGY_WEBHOOK_URL`/`AGY_WEBHOOK_PORT` work alongside the legacy `CTI_*` names.
- **Health and metrics:** the health server is on `127.0.0.1:9100` (`/health`, `/metrics`), and
  metrics are named `antigravity_bridge_*`.
- **Telegram client:** `set_webhook`/`delete_webhook` raise when Telegram returns `ok=false`.
  Falling back to plain text only happens on parse or length errors.
- **Plugin manifest:** `antigravity-extension.json` is replaced by `plugin.json` +
  `skills/telegram-bridge/SKILL.md` + the `bin/agy-telegram-bridge{,.ps1,.cmd}` wrappers.
- **New files (untracked):** `bin/`, `plugin.json`, `skills/`, `src/agy_options.py`,
  `src/agy_usage.py`, `tests/test_agy_options.py`, `tests/test_agy_usage.py`, this file. Also
  `docs/agytele-update.md` (the spec, which the user wrote before the session).

## 8. Quick operations reference

| Task | Command (repo root) |
|---|---|
| Status / self-test / logs | `bin\agy-telegram-bridge.ps1 status` · `... setup` · `... logs 100` |
| Start / stop / restart | `bin\agy-telegram-bridge.ps1 start` · `.\stop.ps1` · `.\restart.ps1` |
| Health | `curl.exe http://127.0.0.1:9100/health` |
| Foreground run (stop the task first) | `uv run --no-sync agy-to-tg` |
| Tests / plugin check | `uv run --no-sync pytest -q` · `agy plugin validate . --strict --json` |

Full setup and operations docs: `README.md`, `docs/deployment.md`, `docs/operations.md`.

## 9. Suggested skills for the next agent

- **`diagnosing-bugs`** for any new live failure once quota returns. Build the loop against
  copies/fixtures, never the live `state.json`.
- **`superpowers:verification-before-completion`** before claiming the live checks in §6.2 pass.
- **`superpowers:test-driven-development`** (or `tdd`) for the `--mode` change in §6.1, if the user
  approves it.
- **`superpowers:finishing-a-development-branch`** and **`pr`** when the user asks to commit, push
  or open a PR for this work.
- **`code-review`**, to review the large uncommitted diff against `docs/agytele-update.md` before
  committing.
- **`run`**, to drive and observe the live bridge.

# antigravity-telegram-bridge — Design

**Date:** 2026-06-26  
**Status:** Implemented (ACP backend added 2026-12-05)  
**Target CLI:** `agy` v1.5.25 (originally written against v1.0.12; updated 2026-12-05)

## Context and motivation

This bridge connects the [Antigravity CLI](https://antigravity.google) (`agy`) to Telegram so an `agy` session can be reached from a phone. `agy` already runs locally; the bridge adds an inbound surface (a Telegram bot) and a per-chat project map so a Telegram conversation maps cleanly onto an `agy` project/working directory.

Design constraints:

1. **Standalone codebase** — no third-party SDKs beyond `httpx`, single Python runtime.
2. **Checkout location is free.** The installers work from wherever the repository is cloned.
3. **Registered as an `agy` plugin** by linking the checkout into `~/.gemini/config/plugins/telegram-bridge` (agy's user plugin directory; the old `~/.gemini/extensions/` is obsolete), while the actual daemon runs as a sibling `systemd --user` service or Windows Scheduled Task.

## Constraint that shaped the design

`agy` plugins are synchronous, short-lived tool wrappers. A Telegram bridge is fundamentally a long-running daemon (poll for updates, spawn `agy` per inbound message, reply). The design therefore splits into two layers: an `agy`-visible plugin façade and a daemon supervised by `systemd`.

## Architecture

### Layer 1 — `agy` plugin façade

The repository root is the plugin root. `plugin.json` (validated with `agy plugin validate . --strict --json`) ships one skill, `skills/telegram-bridge/SKILL.md`, which tells the agent to run `bin/agy-telegram-bridge <start|stop|status|logs|setup>` (`.ps1` / `.cmd` on Windows). The wrapper feeds a JSON payload to `src/control.py`, which talks to `systemd` (or Task Scheduler) to manage the daemon. The tool itself is short-lived; it is **not** the daemon.

### Layer 2 — The daemon

A separate long-running Python process, run as `python -m src.daemon`, supervised by `systemctl --user antigravity-telegram-bridge.service`. The unit is installed by `install.sh`.

**Inbound message loop:**

1. Telegram `getUpdates` long-poll (timeout=30s) returns updates. In webhook mode, callbacks are received on a local HTTP server and drained into the same loop.
2. Filter: ignore non-message/non-callback updates; reject senders whose `from.id` is not in `telegram.allowed_user_ids` (and chats not in `telegram.allowed_chat_ids` when that list is non-empty).
3. Map `chat_id → chat_dir` via persisted state; create the directory if first time.
4. `sendChatAction: typing` to the chat.
5. Build `agy` argv:
   ```
   agy -p "<prompt>" --continue|--new-project [--model <model>]
       --dangerously-skip-permissions
       --print-timeout 15m
   ```
   and spawn it with `cwd=chat_dir`.

   Note: an earlier revision wrapped `plan` mode in a `bwrap` sandbox
   (`--unshare-net`, read-only binds). It was removed because it caused
   the process to hang under the daemon's asyncio subprocess pipes. `plan`
   mode today only changes the prompt/instructions given to the agent
   (asking it to plan without executing); it provides no OS-level
   isolation. Treat `--dangerously-skip-permissions` as applying in both
   modes.
6. Capture plain-text stdout. On exit, send the reply to Telegram (chunked if >4096 chars).
7. Persist `last_update_id` and `chats` map atomically.

   With the default ACP backend (`agy.backend = "acp"`) steps 5–6 go through the shared
   `agy acp` connection instead; see "ACP backend" below.

**Errors:** non-zero exit from `agy` → reply `⚠️ agy error (exit <code>)` to the chat and log stderr. Network errors talking to Telegram → backoff, never crash the loop.

**Cancellation:** SIGTERM/SIGINT → finish in-flight `agy` run, delete webhook, close health server, then exit.

## ACP backend (`agy acp`, default since 0.2)

`agy acp` speaks the Agent Client Protocol: newline-delimited JSON-RPC 2.0 on stdio. The bridge
keeps one process alive for the daemon's lifetime instead of spawning `agy -p` per turn.

**Process model.** One front process, `agy acp --process-per-session`, is started at daemon
startup (`src/daemon.py::_start_acp_backend`) and killed with its whole tree at shutdown. With
`--process-per-session`, agy serves each session from its own worker process. Chats keep the
project's strict isolation promise (separate cwd, separate agy process, and a crash in one
session can't corrupt another), while the bridge supervises a single pipe. Two alternatives were
rejected. A single shared session process would let one hung or crashing turn take every chat
down. One `agy acp` process per chat would multiply idle agy processes and startup latency
without isolating any better than workers do.

**Session mapping.** ACP `sessionId`s *are* agy conversation IDs. ACP-created sessions appear in
`conversation_summaries.db`, and every ID that `session/list` returns exists there (verified
live against agy 1.5.25). So `ChatState.conversation_id` works for both backends:

| Chat state | ACP call |
|---|---|
| no session (`/reset`, new chat, "New chat" in projects) | `session/new {cwd: chat_dir}` |
| `has_session` + `conversation_id` | `session/resume`; on error `session/load` (history replay is discarded) |
| `has_session`, no ID (legacy state) | `session/list {cwd}` → newest, else `session/new` |
| resume and load both fail | reported as "conversation … not found" → `turn.py` clears the stale ID |

Session settings don't survive a resume (agy reports its defaults). So before every prompt,
`acp_runner.apply_settings` compares the chat's model/mode/effort with the session's cached
state and sends only what differs:

- `session/set_model`: agy's ACP model IDs carry the effort as a suffix (e.g.
  `gemini-4-hydrogen-low`), and an explicit `/effort` picks the matching suffix.
- `session/set_config_option thought_level`: for unsuffixed models.
- `session/set_mode`.

Bridge modes map to ACP modes `auto`→`auto`, `accept-edits`→`accept-edits`, `plan`→`plan`,
`ask`→`default`. An unknown model ID is reported as `invalid model selection`, so the existing
stale-model fallback in `turn.py` applies unchanged.

**Turn flow.** `src/acp_runner.py::run_agy_acp` returns the same `AgyResult` as print mode. It
translates `session/update` notifications into the stream-json event shapes `execute_agy`
already handles (`init`, `step_update` tool/agent_response/thinking, `result`), so both backends
share the status message, tool counter, retry policy and usage footer. ACP usage
(`inputTokens`, `cachedReadTokens`, `thoughtTokens`, …) is mapped onto the footer's snake_case
keys. `/stop` and the chat's `/timeout` send `session/cancel` instead of killing a process. The
turn then ends with exit 130, or exit 3 / `print_timeout` for a timeout. If a turn ignores the
cancel for 5 s, its session is closed so the next turn re-attaches cleanly.

**Permissions.** The bridge does not pass `--dangerously-skip-permissions` to `agy acp`.
`src/acp_permissions.py` turns each `session/request_permission` (agent→client) into inline
buttons (Allow once / Always allow / Deny) on the turn's status message. Editing a message
doesn't notify, so it also sends a separate, notifying copy of the request with the same buttons,
in the same thread and replying to the status message. Both sets of buttons carry the same token,
so either one resolves the request. When the request ends (allowed, denied, timed out or
cancelled), the copy is edited to the outcome and loses its buttons. If the copy can't be sent,
only the status message shows the buttons. Taps arrive as `perm:<token>:<index>` callbacks.
The handler only answers with a toast and never edits the tapped message, so a tap on either
message works the same. The daemon has already enforced `allowed_user_ids`, and the
token must also belong to the chat the tap came from. If nobody answers within
`agy.permission_timeout`, the bridge picks the agent's `reject_once` option; `/stop` answers
`cancelled`. How often agy asks depends on the mode and on the user's agy permission settings:
under an "always proceed" policy it never asks. Any other agent→client request (elicitation
forms, or `fs/*` and `terminal/*`, which the client declares unsupported) gets JSON-RPC
`-32601`, so the agent never waits on the bridge.

**Failure handling.** If the process dies, pending requests fail with a retryable error and the
session cache is dropped. The next turn restarts the process and resumes its conversation.
After more than 3 starts in 60 s, or a failed start at boot, turns fall back to print mode.

## File layout

```
<checkout>/  (linked as ~/.gemini/config/plugins/telegram-bridge)  # code + config
├── plugin.json                                      # agy plugin manifest
├── skills/telegram-bridge/SKILL.md                  # skill: how agents control the bridge
├── bin/agy-telegram-bridge{,.ps1,.cmd}              # wrappers around src.control
├── config.json                                      # user-edited; bot token, allowed users
├── config.example.json                              # template, safe to commit
├── pyproject.toml                                   # deps: httpx, pytest, ...
├── README.md                                        # install + operator guide
├── install.sh                                       # uv venv + uv pip install + systemd unit install
├── systemd/
│   └── antigravity-telegram-bridge.service.template
├── docs/                                            # design, deployment, operations, security
└── src/
    ├── __init__.py
    ├── acp_client.py                                # persistent `agy acp` JSON-RPC client
    ├── acp_permissions.py                           # Telegram approval buttons for ACP permissions
    ├── acp_runner.py                                # one turn over ACP -> AgyResult
    ├── agy_options.py                               # allowed modes/efforts/durations/conversation ids
    ├── agy_runner.py                                # build argv + spawn agy, parse stream-json events
    ├── agy_usage.py                                 # TTL-cached `agy usage --json`
    ├── commands.py                                  # slash commands + inline-keyboard callbacks
    ├── control.py                                   # plugin-tool entry: action=start|stop|status|logs|setup
    ├── daemon.py                                    # main poll/webhook loop + orchestration
    ├── health.py                                    # /health + /metrics HTTP server
    ├── media.py                                     # photo/document download + inbox
    ├── queue.py                                     # FIFO multi-user turn queue
    ├── state.py                                     # ~/.antigravity/bridge/state.json reader/writer
    ├── telegram.py                                  # Telegram HTTP client + pure helpers
    ├── turn.py                                      # per-turn execution with typing heartbeat
    └── webhook.py                                   # webhook receiver + HMAC verification

~/.antigravity/bridge/                              # runtime data (separate from code)
├── chats/<chat_id>/                                # per-chat agy working directory
├── logs/bridge.log                                 # daemon stdout+stderr
└── state.json                                      # {last_update_id, chats: {chat_id: ChatState}}
```

Rationale for the split: the checkout is code + configuration that should stay clean for `git pull` and re-install. `~/.antigravity/bridge/` is mutable runtime state.

## Plugin manifest

```json
{
  "$schema": "https://antigravity.google/schemas/v1/plugin.json",
  "name": "telegram-bridge",
  "version": "0.1.1",
  "displayName": "Telegram Bridge",
  "description": "Bridge Telegram chats to Antigravity CLI (agy) sessions. ..."
}
```

Components are discovered by convention: `skills/telegram-bridge/SKILL.md` is the only one. Keep `version` in sync with `VERSION` and `pyproject.toml`.

`control.py` reads a JSON payload (`{"action": ..., "lines": ...}`) from stdin and dispatches:

- `start` → `systemctl --user start antigravity-telegram-bridge.service`
- `stop` → `systemctl --user stop antigravity-telegram-bridge.service`
- `status` → `systemctl --user status antigravity-telegram-bridge.service`
- `logs` → tails `$AGY_BRIDGE_LOG_FILE` or `~/.antigravity/bridge/logs/bridge.log` (`lines` clamped to 1–10000)
- `setup` → checks config.json validity, validates Telegram bot token via `getMe` (token redacted from all output), checks `$AGY_BIN --version`, `uv`, and the agy auth dir

## Configuration

`<checkout>/config.json` (override with `AGY_BRIDGE_CONFIG`):

```json
{
  "telegram": {
    "bot_token": "<from BotFather>",
    "allowed_user_ids": [123456789],
    "allowed_chat_ids": []
  },
  "agy": {
    "chats_root": "",
    "default_workdir": "",
    "model": "",
    "mode": "auto",
    "backend": "acp",
    "permission_timeout": "5m"
  }
}
```

- `bot_token`: required.
- `allowed_user_ids`: at least one entry required (default-deny).
- `allowed_chat_ids`: optional whitelist; if empty, any chat from an allowed user is accepted.
- `agy.model`: empty string means inherit `agy`'s default.
- `agy.mode`: `auto` (alias `code`, the default), `accept-edits`, `plan`, or `ask`. ACP: `session/set_mode` (`ask` → agy `default`). Print: `agy --mode`; `plan`/`ask` also omit `--dangerously-skip-permissions`. No OS-level sandbox — see note in "Build `agy` argv" above.
- `agy.backend`: `acp` (default) or `print`. See "ACP backend".
- `agy.permission_timeout`: auto-deny delay for approval buttons (default `5m`; `0` = until the turn timeout).

The config file is read once at daemon start.

## agy session mapping

`agy` resumes sessions by cwd/project. Each Telegram chat gets a dedicated directory under `~/.antigravity/bridge/chats/<chat_id>/`.

- First turn: `agy ... --new-project`
- Subsequent turns: `agy ... --continue`
- `/reset`: clears `has_session`; next turn uses `--new-project` again.

This is Option B from the adoption plan (cwd auto-resolution). It keeps the implementation simple and matches `agy`'s native behavior.

## Dependencies

- Python 3.11+.
- **httpx** for Telegram HTTP API, **pyyaml** for OKF memory front matter.
- `uv` for venv creation in `install.sh`.

No Node, no npm packages, no third-party LLM SDKs.

## Install flow

`install.sh` performs:

1. Creates `~/.antigravity/bridge/{logs,runtime,chats}/`.
2. Creates `~/.config/systemd/user/` if missing.
3. Builds the Python venv at `.venv/` (skipped if already exists).
4. Installs the project in editable mode: `uv pip install -e .`.
5. Links the checkout into `~/.gemini/config/plugins/telegram-bridge` (agy plugin registration).
6. Renders `systemd/antigravity-telegram-bridge.service.template` with `$HOME`, the checkout path and venv-python path → `~/.config/systemd/user/antigravity-telegram-bridge.service`.
7. Runs `systemctl --user daemon-reload` and `systemctl --user enable antigravity-telegram-bridge.service`.

The installer does **not** start the service.

## What's in v0.1.x

- Telegram ↔ `agy` text messaging.
- Per-chat project/session isolation.
- Inline-keyboard settings panel.
- Photo and document upload support.
- Multi-user FIFO turn queue.
- Webhook mode with HMAC verification.
- Health and Prometheus metrics endpoints.
- `systemd --user` supervision.
- `agy` plugin (`plugin.json` + `telegram-bridge` skill).
- `/usage` (`agy usage --json`) and `/compact` (`agy conversations compact`).

## What's deliberately NOT in v0.1.x

- Multi-channel support (Discord, Feishu, QQ) — Telegram only.
- Token-level streaming of the reply text to Telegram (the ACP backend streams it internally but replies once per turn). Thought chunks only flip the status to "Thinking"; agy 1.5.25 sent none in testing.
- Cross-machine sync of `state.json` — single-host only.
- Complex project ID mapping — uses cwd auto-resolution.

## Verification path

End-to-end manual checks after install:

1. `bash install.sh` exits 0; venv exists; systemd unit listed.
2. Edit `config.json`, start the service.
3. `systemctl --user status antigravity-telegram-bridge.service` reports active.
4. From the allowed Telegram account send `/start`. Expect a reply.
5. Send a follow-up; confirm session continuity.
6. From a non-allowed account: no reply; log shows `drop unauth user=...`.
7. `curl http://127.0.0.1:9100/health` returns `{"status":"ok",...}`.
8. Stop with `systemctl --user stop ...`; send another message → no reply.

## Index of source files

| Path | Responsibility |
|---|---|
| `src/config.py` | Parse + validate `config.json` |
| `src/state.py` | Atomic JSON state |
| `src/telegram.py` | Pure helpers + async `TelegramClient` |
| `src/agy_runner.py` | Build argv and spawn `agy` (print backend) |
| `src/acp_client.py` | Persistent `agy acp` client (ACP backend) |
| `src/acp_runner.py` | One turn over ACP |
| `src/acp_permissions.py` | Approval buttons for ACP permission requests |
| `src/commands.py` | Slash commands + inline-keyboard callbacks |
| `src/turn.py` | Per-turn execution with typing heartbeat |
| `src/daemon.py` | Main poll/webhook loop |
| `src/control.py` | Plugin-tool dispatcher |
| `src/health.py` | Health + metrics HTTP server |
| `src/media.py` | Photo/document/inbox handling |
| `src/queue.py` | FIFO turn queue |
| `src/webhook.py` | Webhook receiver |

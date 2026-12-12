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

The repository root is the plugin root. `plugin.json` (validated with `agy plugin validate . --strict --json`) ships one skill, `skills/telegram-bridge/SKILL.md`, which tells the agent to run `bin/agy-telegram-bridge <start|stop|status|logs|setup>` (`.ps1` / `.cmd` on Windows). The wrapper feeds a JSON payload to `src/core/control.py`, which talks to `systemd` (or Task Scheduler) to manage the daemon. The tool itself is short-lived; it is **not** the daemon.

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
startup (`src/agents/agy/agent.py::AgyAgent.start`) and killed with its whole tree at shutdown. With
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
| resume and load both fail | reported as "conversation … not found" → `core/turn.py` clears the stale ID |

Session settings don't survive a resume (agy reports its defaults). So before every prompt,
`agents/agy/acp.apply_settings` compares the chat's model/mode/effort with the session's cached
state and sends only what differs:

- `session/set_model`: agy's ACP model IDs carry the effort as a suffix (e.g.
  `gemini-4-hydrogen-low`), and an explicit `/effort` picks the matching suffix.
- `session/set_config_option thought_level`: for unsuffixed models.
- `session/set_mode`.

Bridge modes map to ACP modes `auto`→`auto`, `accept-edits`→`accept-edits`, `plan`→`plan`,
`ask`→`default`. An unknown model ID is reported as `invalid model selection`, so the existing
stale-model fallback in `core/turn.py` applies unchanged.

**Turn flow.** `src/agents/agy/acp.py::run_agy_acp` returns the same `TurnResult` as print mode. It
translates `session/update` notifications into the stream-json event shapes `execute_turn`
already handles (`init`, `step_update` tool/agent_response/thinking, `result`), so both backends
share the status message, tool counter, retry policy and usage footer. ACP usage
(`inputTokens`, `cachedReadTokens`, `thoughtTokens`, …) is mapped onto the footer's snake_case
keys. `/stop` and the chat's `/timeout` send `session/cancel` instead of killing a process. The
turn then ends with exit 130, or exit 3 / `print_timeout` for a timeout. If a turn ignores the
cancel for 5 s, its session is closed so the next turn re-attaches cleanly.

**Permissions.** The bridge does not pass `--dangerously-skip-permissions` to `agy acp`.
`src/acp/permissions.py` turns each `session/request_permission` (agent→client) into inline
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

## Code layout

The code is split so that a second coding agent can sit next to agy without changes to the bridge:

- **`src/core/`** is the bridge itself: Telegram I/O, config and state, the queue, slash
  commands, and the turn loop (status message, retries, usage footer). It knows nothing about any
  particular CLI.
- **`src/acp/`** is the Agent Client Protocol client and its agent-neutral helpers (permission
  buttons, subprocess plumbing, usage mapping). The command it launches is passed in.
- **`src/agents/`**: `base.py` defines the `Agent` protocol and the turn types (`TurnRequest`,
  `TurnHooks`, `TurnResult`, `QuotaWindow`), and `registry.py` holds the installed agents and
  picks the one that serves a chat. `src/agents/agy/` is the only implementation today.
  `AgyAgent` chooses the ACP or print backend, classifies failures for the retry loop, and backs
  the model picker, the Projects browser, `/usage` and `/compact`.

**Boundary rule.** `src/core/**` may import only `src.core.*`, `src.acp.*`, `src.agents.base` and
`src.agents.registry`, never a concrete agent package. Core reaches agy only through
`registry.agent_for(cs, cfg)`, and the daemon gets its agents from `registry.default_agents()`.
`tests/test_layout.py` enforces the rule, so importing `src.agents.agy` from core fails CI.
`src/daemon.py` and `src/control.py` are shims that keep `python -m src.daemon|control` working
for the systemd units and `bin/` launchers.

Phase 2 adds `src/agents/claude/` as a second `Agent` implementation. Core stays as it is, except
for how `agent_for` picks an agent.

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
    ├── daemon.py, control.py                        # entry shims: `python -m src.daemon|control`
    ├── launcher/                                    # Claude Code background-session launcher
    │   ├── cli.py                                   # async wrapper over the `claude` CLI (agents/--bg/stop/logs)
    │   └── menu.py                                  # Sessions screen + `L:` callbacks
    ├── core/                                        # bridge: Telegram, state, turns (agent-neutral)
    │   ├── commands.py                              # slash commands + inline-keyboard callbacks
    │   ├── config.py                                # parse + validate config.json
    │   ├── control.py                               # plugin-tool entry: action=start|stop|status|logs|setup
    │   ├── daemon.py                                # main poll/webhook loop + orchestration
    │   ├── health.py                                # /health + /metrics HTTP server
    │   ├── idle.py                                  # idle notices and auto-stop for chats and background sessions
    │   ├── media.py                                 # photo/document download + inbox
    │   ├── okf_*.py                                 # per-chat OKF memory bundles
    │   ├── options.py                               # allowed modes/efforts/durations/conversation ids
    │   ├── platform_compat/                         # every OS-specific call (POSIX + Windows)
    │   ├── queue.py                                 # FIFO multi-user turn queue
    │   ├── skills_gate.py                           # suppress skill expansion unless asked
    │   ├── state.py                                 # ~/.antigravity/bridge/state.json reader/writer
    │   ├── strings.py                               # en/ru user-facing text
    │   ├── telegram.py                              # Telegram HTTP client + pure helpers
    │   ├── turn.py                                  # one turn: retries, status message, usage footer
    │   └── webhook.py                               # webhook receiver + HMAC verification
    ├── acp/                                         # Agent Client Protocol, agent-neutral
    │   ├── client.py                                # persistent ACP JSON-RPC client (command injected)
    │   ├── permissions.py                           # Telegram approval buttons for ACP permissions
    │   ├── proc.py                                  # subprocess line reader + process-tree kill
    │   └── turn.py                                  # ACP usage mapping + reply assembly
    └── agents/
        ├── base.py                                  # Agent protocol, TurnRequest/TurnResult, QuotaWindow
        ├── registry.py                              # installed agents; which agent serves a chat
        └── agy/                                     # the agy CLI behind Agent
            ├── agent.py                             # AgyAgent: backend choice, sessions, /usage, /compact
            ├── acp.py                               # one turn over `agy acp` -> TurnResult
            ├── errors.py                            # classify a result: final/retryable/stale session/bad model
            ├── models.py                            # model discovery from `agy models`
            ├── options.py                           # agy argv flags (modes, durations)
            ├── print_runner.py                      # build argv + spawn `agy -p`, parse stream-json
            ├── sessions.py                          # conversation_summaries.db: projects + conversations
            └── usage.py                             # TTL-cached `agy usage --json` + quota text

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
- `setup` → checks config.json validity, validates Telegram bot token via `getMe` (token redacted from all output), checks `$AGY_BIN --version`, `uv`, the agy auth dir, and (informational only) whether `claude-agent-acp` is found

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
- `agent`: default agent for new chats, `agy` (default) or `claude`. A chat's own choice is stored in its state.
- `claude.adapter_path`: path to `claude-agent-acp`; `CLAUDE_ACP_BIN` overrides it, else `PATH` is searched.
- `claude.model`: default Claude model; same argv-safe validation as `agy.model`.

## Agents (agy and Claude Code)

Each chat runs one agent, chosen in Settings → Agent; core resolves it with
`src/agents/registry.agent_for(cs, cfg)` and never imports a concrete backend. Chat state keeps
one `AgentSettings` (model, effort, session id, project list) per agent, so switching agents keeps
each one's settings. A switch is refused while a turn runs, so a finishing turn can't write into
the other agent's settings.

Claude Code runs through the ACP adapter `claude-agent-acp` (`npm install -g @agentclientprotocol/claude-agent-acp@0.115.0`), driven by
the same generic ACP turn loop as agy (`src/acp/turn.py`) with a Claude profile. Points that shaped
it:

- The adapter is started with `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`. By default Claude Code runs
  subagents in the background and delivers their result as an out-of-turn message after the reply;
  the bridge has no turn left to show it in. With the variable set they finish inside the turn.
- A Claude session can also be continued from its Remote Control link (phone) or `claude --resume`
  (terminal). The bridge reopens the session before each Telegram turn when it changed elsewhere.
  Two places prompting at once still fork the conversation, so the docs say "use one place at a time".
- Turns started on the phone reach the bridge with no subscriber and are dropped, so they aren't
  mirrored into Telegram.
- A missing adapter or Node only disables Claude: the picker shows it as unavailable with the reason,
  and the doctor reports it without failing.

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

No third-party LLM SDKs. Node and the npm package `@agentclientprotocol/claude-agent-acp@0.115.0` are needed only for Claude Code chats.

## Install flow

`install.sh` performs:

1. Creates `~/.antigravity/bridge/{logs,runtime,chats}/`.
2. Creates `~/.config/systemd/user/` if missing.
3. Builds the Python venv at `.venv/` (skipped if already exists).
4. Installs the project in editable mode: `uv pip install -e .`.
5. Links the checkout into `~/.gemini/config/plugins/telegram-bridge` (agy plugin registration).
6. Renders `systemd/antigravity-telegram-bridge.service.template` with `$HOME`, the checkout path and venv-python path → `~/.config/systemd/user/antigravity-telegram-bridge.service`.
7. Runs `systemctl --user daemon-reload` and `systemctl --user enable antigravity-telegram-bridge.service`.
8. If `node` and `npm` are on `PATH` and a terminal is attached, asks whether to enable Claude Code chats and on yes runs `npm install -g @agentclientprotocol/claude-agent-acp@0.115.0`; otherwise it prints that command as a later step.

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
| `src/core/config.py` | Parse + validate `config.json` |
| `src/core/state.py` | Atomic JSON state |
| `src/core/options.py` | Allowed modes/efforts/durations/conversation IDs |
| `src/core/telegram.py` | Pure helpers + async `TelegramClient` |
| `src/core/commands.py` | Slash commands + inline-keyboard callbacks; routes `/sessions` and `L:` callbacks to `src/launcher/menu.py` through a lazy import |
| `src/launcher/cli.py` | Async `claude` CLI wrapper: list, start, stop, phone link, open on laptop |
| `src/launcher/menu.py` | Sessions screen and its `L:` callbacks, plus the background-session idle notice |
| `src/core/idle.py` | Idle trackers for chats and background sessions, the chat idle notice and the auto-stop messages; the daemon checks them every 60 s and stops sessions idle for `idle.stop_after_minutes` |
| `src/core/turn.py` | Per-turn execution: retries, status message, footer, typing heartbeat |
| `src/core/daemon.py` | Main poll/webhook loop |
| `src/core/control.py` | Plugin-tool dispatcher |
| `src/core/health.py` | Health + metrics HTTP server |
| `src/core/media.py` | Photo/document/inbox handling |
| `src/core/queue.py` | FIFO turn queue |
| `src/core/webhook.py` | Webhook receiver |
| `src/acp/client.py` | Persistent ACP client (ACP backend) |
| `src/acp/permissions.py` | Approval buttons for ACP permission requests |
| `src/agents/base.py` | `Agent` protocol and turn types |
| `src/agents/registry.py` | Installed agents; per-chat agent resolution |
| `src/agents/agy/agent.py` | `AgyAgent`: the agy CLI behind `Agent` |
| `src/agents/agy/print_runner.py` | Build argv and spawn `agy` (print backend) |
| `src/agents/agy/acp.py` | One agy turn over ACP |
| `src/agents/agy/sessions.py` | agy conversation DB: projects and conversations |
| `src/agents/agy/errors.py` | Failure classification for the retry loop |
| `src/agents/agy/usage.py` | `agy usage --json` reader + quota text |

# Antigravity Telegram Bridge — Operations Runbook

Step-by-step guide and operational reference for installing, configuring, running, monitoring, and troubleshooting the Telegram ↔ Antigravity (`agy`) bridge.

---

## Table of Contents

1. [Prerequisites](#prerequisites)
2. [Setup & Configuration](#setup--configuration)
   - [Get a Telegram Bot Token](#get-a-telegram-bot-token)
   - [Find Your Telegram User ID](#find-your-telegram-user-id)
   - [Configuration Reference](#configuration-reference)
   - [Start menu and fresh starts](#start-menu-and-fresh-starts)
   - [Claude Code session launcher](#claude-code-session-launcher)
   - [Idle notices and auto-stop](#idle-notices-and-auto-stop)
   - [Language](#language)
   - [Working Directories & the agy Workspace](#working-directories--the-agy-workspace)
3. [Installation](#installation)
   - [Installation on Windows](#installation-on-windows)
   - [Pre-flight Verification](#pre-flight-verification)
4. [Service Management](#service-management)
   - [Quick Cheat-Sheet](#quick-cheat-sheet)
   - [Systemd Commands](#systemd-commands)
   - [Windows Scheduled Task Commands](#windows-scheduled-task-commands)
   - [Control via agy Plugin](#control-via-agy-plugin)
   - [Headless Boot (Lingering)](#headless-boot-lingering)
5. [Health Checks & Verification](#health-checks--verification)
   - [End-to-End Smoke Test](#end-to-end-smoke-test)
   - [Health & Diagnostic Commands](#health--diagnostic-commands)
6. [Hardening & Security](#hardening--security)
   - [Systemd Hardening](#systemd-hardening)
   - [File Permissions](#file-permissions)
   - [Lock Bot to DM / Single Chat](#lock-bot-to-dm--single-chat)
   - [Token Hygiene & Rotation](#token-hygiene--rotation)
   - [Backups](#backups)
7. [Log Rotation](#log-rotation)
8. [Metrics & Observability](#metrics--observability)
9. [Troubleshooting](#troubleshooting)
   - [Memory Growth & Limits](#memory-growth--limits)
   - [Bot Not Responding Checklist](#bot-not-responding-checklist)
   - [agy CLI Errors](#agy-cli-errors)
   - [Webhook Issues](#webhook-issues)
   - [Common Failure Modes & Solutions](#common-failure-modes--solutions)
   - [Windows-Specific Failure Modes](#windows-specific-failure-modes)
10. [Upgrading](#upgrading)
11. [Uninstall](#uninstall)
12. [Running on a Second Machine](#running-on-a-second-machine)
    - [Setup on the second Windows machine](#setup-on-the-second-windows-machine)
    - [Setup on a second Linux machine](#setup-on-a-second-linux-machine)
    - [Moving a bridge between hosts](#moving-a-bridge-between-hosts)
    - [Migrating sessions](#migrating-sessions-optional)
13. [Pushing to GitHub & Pre-Push Checklist](#pushing-to-github--pre-push-checklist)
14. [Architecture Refresher & File Index](#architecture-refresher--file-index)

---

## Prerequisites

The bridge runs on **Linux** (supervised by `systemd --user`) and **Windows 10/11**
(supervised by a per-user Scheduled Task).

| Requirement | Why | How to verify |
|---|---|---|
| **Linux:** `systemd --user` | Daemon supervisor | `systemctl --user status` returns without error |
| **Windows:** Windows 10/11 + Task Scheduler | Daemon supervisor (per-user task, no admin) | `Get-ScheduledTask -TaskName AntigravityTelegramBridge` |
| Python ≥ 3.11 | Runtime | `python3 --version` (Windows: `python --version`) |
| `uv` ≥ 0.4 | Venv & dependency management, and the plugin tool launcher | `uv --version` (install: `curl -LsSf https://astral.sh/uv/install.sh \| sh`; Windows: `winget install astral-sh.uv`) |
| `agy` CLI on `PATH` | The backend CLI | `agy --version` |
| Authenticated `agy` session | Required for CLI execution | `~/.gemini/antigravity-cli/` exists (Windows: `$HOME\.gemini\antigravity-cli\`) |
| Outbound HTTPS to `api.telegram.org` | Telegram polling / API access | `curl -sSI https://api.telegram.org/` returns 200 |
| *Optional:* Node.js + `claude-agent-acp` | Claude Code chats | `claude-agent-acp --help` (install: `npm install -g @agentclientprotocol/claude-agent-acp@0.115.0`) |
| *Optional:* logged-in `claude` | Claude Code chats | run `claude` once and complete the login |

If `agy` is missing, install it from the official Antigravity distribution and run `agy` once interactively to complete OAuth.

> [!NOTE]
> Windows supervision uses a per-user Scheduled Task rather than a Windows Service: no
> administrator rights are required, and the task runs as the logged-in user, which is where
> `agy` stores its OAuth token. The trade-off is that the bridge stops when you sign out —
> see [Windows Scheduled Task Commands](#windows-scheduled-task-commands).

> [!IMPORTANT]
> Linux support is currently **unverified on the `feat/windows-compatibility` branch**. See
> [platform-support.md](platform-support.md) for what that means and how to close the gap.

---

## Setup & Configuration

### Get a Telegram Bot Token

1. Open Telegram and message [@BotFather](https://t.me/BotFather).
2. Send `/newbot` and follow the prompts to choose a display name and username (must end in `bot`).
3. Copy the API token provided (format: `<digits>:<base64-ish>`). Keep it secret.
4. Recommended hardening in BotFather:
   - `/setprivacy` → choose your bot → `Disable`.
   - `/setjoingroups` → choose your bot → `Disable`.

### Find Your Telegram User ID

The bridge is **default-deny**.

- **Option A:** Message [@userinfobot](https://t.me/userinfobot) to get your numeric ID.
- **Option B:** Start the bridge once, send any message to the bot, and check the log:
  ```sh
  tail -f ~/.antigravity/bridge/logs/bridge.log
  # Look for: "drop unauth user=123456789"
  ```
  Add that ID to `allowed_user_ids` in `config.json` and restart.

### Configuration Reference

Location: `~/agyTele/config.json`

```sh
cd ~/agyTele
cp config.example.json config.json
chmod 600 config.json
$EDITOR config.json
```

Example `config.json`:

```json
{
  "telegram": {
    "bot_token": "1234567890:ABCDEFghijklmnopqrstuvwxyz_-1234567890",
    "allowed_user_ids": [123456789],
    "allowed_chat_ids": [123456789]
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

| Key | Required? | Description |
|---|---|---|
| `language` | Optional | UI language. Only `"en"` (the default) is valid; the bot is English-only. Sets every bot-facing message **and** the language agy is asked to reply in. See [Language](#language). |
| `telegram.bot_token` | **Yes** | Telegram Bot API token from BotFather. |
| `telegram.allowed_user_ids` | **Yes** | Non-empty list of allowed numeric user IDs. |
| `telegram.allowed_chat_ids` | Optional | Whitelist of allowed chat IDs (e.g. your DM user ID to prevent group use). |
| `agy.chats_root` | Optional | Directory root for per-chat sessions (default: `~/.antigravity/bridge/chats`). **This is what controls where `agy` runs.** |
| `agy.default_workdir` | Optional | Used only by the `/files` and `/tree` commands (`src/core/commands.py`), when the chat has no folder of its own. Despite the name it does **not** set `agy`'s working directory — see [Working Directories](#working-directories--the-agy-workspace). |
| `agy.model` | Optional | Override model ID (empty string = agy default). |
| `agy.mode` | Optional | `auto` (alias `code`, default), `accept-edits`, `plan`, or `ask`. ACP: sent as `session/set_mode` (`ask` → agy's `default` mode, which asks via Telegram buttons). Print: passed as `agy --mode`; `plan` and `ask` drop `--dangerously-skip-permissions`. No OS-level isolation. |
| `agy.backend` | Optional | `acp` (default): persistent `agy acp --process-per-session` client. `print`: one `agy -p` per turn. ACP falls back to print automatically if `agy acp` can't start (log: `agy acp failed to start (...); falling back to print mode`). |
| `agy.permission_timeout` | Optional | ACP approval buttons auto-deny after this duration (default `5m`; `0` = wait until the turn's `/timeout`). |
| `agent` | Optional | Default agent for **new** chats: `"agy"` (default) or `"claude"`. Each chat can switch in `/settings` → 🤖 Agent. |
| `claude.adapter_path` | Optional | Path to `claude-agent-acp` when it isn't on `PATH`. The `CLAUDE_ACP_BIN` environment variable overrides it. |
| `claude.model` | Optional | Default Claude model (e.g. `sonnet`); empty = Claude Code's default. Same argv-safe check as `agy.model`. |
| `launcher.enabled` | Optional | `true` (default) shows 🚀 Sessions in `/settings` and enables `/sessions`. See [Claude Code session launcher](#claude-code-session-launcher). |
| `launcher.claude_path` | Optional | Path to the `claude` executable; empty (default) finds it on `PATH`. |
| `launcher.max_sessions` | Optional | Running background sessions allowed before ➕ Start is refused, 1–20 (default 5). |
| `idle.after_minutes` | Optional | Quiet minutes before an idle notice, 0–1440 (default 30; `0` = off). See [Idle notices and auto-stop](#idle-notices-and-auto-stop). |
| `idle.stop_after_minutes` | Optional | Quiet minutes before an idle session is closed or stopped, 0–10080 (default 120; `0` = off). Independent of `after_minutes`. See [Idle notices and auto-stop](#idle-notices-and-auto-stop). |

### Claude Code chats

Optional. Install Node.js and `npm install -g @agentclientprotocol/claude-agent-acp@0.115.0` (the installers offer it when `node`/`npm`
are on `PATH`), then run `claude` once as the bridge's user to log in. Python setup is unchanged
(uv recommended; the pip-in-venv and conda/mamba routes under [Installation](#installation) work too).
After a restart, `bin/agy-telegram-bridge setup` prints `✓ claude-agent-acp: <path>` or
`• claude-agent-acp not found — Claude chats disabled (...)`; the latter is informational and never
fails the check. The startup log line ends with `claude_adapter=<path> available=<bool>`.

- **Per chat:** `/settings` → 🤖 Agent. Each agent keeps its own model, effort and session per chat.
  Switching is refused while a turn runs and starts a fresh session with the next message.
- **Use one place at a time.** A Claude session can be continued from the 📱 Remote Control link on
  a phone or with `claude --resume` in the chat's folder. The bridge reopens the session before each
  Telegram turn, so it sees those turns, but prompting from two places at once forks the conversation.
- **Phone turns aren't mirrored** into Telegram; their effect shows in the next Telegram reply.
- **Footer `Context: 91.1k/1M`** is the adapter's `usage_update` `used`/`size`: the last main-chain
  call's input + output + cache tokens, so subagents aren't counted. `In`/`Out` are summed per turn; cache reads aren't shown.
- **`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`** is set for the adapter so subagents finish inside the
  turn. Without it Claude Code reports background subagent results after the reply, where the bridge
  has no turn to show them in.
- **Session lifetime:** the bridge keeps a Claude session open between turns. It is closed on
  `/reset`, choosing another session or project, switching agent, an adapter crash, shutdown, or
  after `idle.stop_after_minutes` without a turn (idle auto-stop; the next message reopens it).

### Start menu and fresh starts

When the bridge starts on purpose (`restart.ps1`, `restart.sh`, the scheduled task or systemd
unit starting after a stop, the plugin's `start`, or a machine boot), it clears every chat's
agent, project folder and session. Models, modes, efforts and timeouts are kept. Then it sends each
allowed user's private chat a **🟢 Bridge started** message with three buttons:

- **🤖 Choose agent.** Picking agy opens the control panel. Picking Claude asks
  **💬 Telegram bridge chat** (opens the control panel) or **📱 Remote Control session**. The
  Remote Control option starts a Claude Code background session through the launcher below: in
  the chosen project, or from the launcher's folder picker if no project is chosen yet. The chat
  itself stays without an agent. With `"launcher": {"enabled": false}`, Claude goes straight to
  the bridge chat.
- **📁 Choose project.** A combined list of agy's and Claude's project folders. With no
  project chosen, a chat works in its own folder under `chats_root`.
- **▶ Resume.** Pick a project, then a past conversation. The list numbers the newest 10
  conversations from every available agent, newest first, with the agent and how long ago each
  was active; tap its number. An agy conversation resumes straight away: the chat switches to
  agy if needed, moves to the project and resumes it in the control panel. A Claude conversation
  first asks how to continue it (← Back returns to the list):
  - **💬 Telegram bridge chat** resumes it in this chat the same way.
  - **📱 Remote Control session** continues it as a Claude Code background session through the
    launcher below and shows its phone link; the chat itself stays without an agent. A
    background session that is still running is only linked. A stopped one is woken with
    `claude --bg --resume <uuid>`, which brings back its name and link. Any other conversation
    (from a terminal or a bridge chat) is resumed in the project folder with
    `--name <folder> --remote-control <folder>`, keeping its history and id. This counts
    against `max_sessions` like any start. If this chat was itself holding that conversation as
    a bridge chat, it lets go of it first.

  With `"launcher": {"enabled": false}`, Claude conversations go straight to the bridge chat.
  While a reply is running, Resume refuses rather than swap the session under it.

Until a chat has an agent, a plain message, `/settings`, `/status`, `/model`, `/effort`,
`/usage` or `/compact` answers with the start menu. A message is not queued for later, so send it
again after picking. Chats the bot has never seen still start with the config's `agent`.

**Crash restarts keep everything.** The daemon writes `running.json` next to `state.json` at
startup and removes it on a clean stop (Ctrl+C, SIGTERM, `systemctl stop`). `stop.ps1`,
`stop.sh` and the plugin's `stop` also remove it, because `taskkill /F` kills the daemon before
it can clean up. If the file is still there at startup and is newer than the last boot, the
last run crashed or hit the memory limit, so the bridge keeps every chat's agent and project and
sends nothing. The log says which case applied:
`fresh start: cleared agent and project for N chat(s)` or
`restart after an unclean exit: keeping each chat's agent and project`. To force a fresh start
after a crash, run the stop script, or delete `~/.antigravity/bridge/running.json` before starting.

The start message only reaches users who have opened a chat with the bot. Telegram refuses the
others, and the log shows `start menu not sent to chat <id>`.

### Claude Code session launcher

Optional, separate from Claude chats: `/sessions` or `/settings` → 🚀 Sessions lists, starts and
stops Claude Code background sessions (`claude --bg`) on this machine. The bridge never prompts
these sessions or relays their output. Needs Claude Code ≥ 2.1.339, logged in as the bridge's user.

- **The screen** reads `claude agents --json` on every render, so it shows sessions started by hand
  too. Background sessions get 📱 (Remote Control link, read from `claude logs <id>`), 💻 (opens
  `claude attach <id>` in a new Windows Terminal window, or a `cmd` console without `wt.exe`;
  Windows only), ⏹ (`claude stop <id>`) and 🌳 (`/tree` of the session's `cwd`, sent as a new
  message so the menu stays put). Interactive terminal sessions are listed with 👁 and are
  never stopped by the bridge.
- **Layout:** sessions are grouped under 📁 per project folder, the most recently active project
  first (a running session counts as now). Inside a project, running sessions come first, then
  stopped ones newest first, numbered top to bottom; button numbers match the lines. Each line
  shows what the session is about, read from its transcript: Claude's newest auto title, else
  the first prompt (cut to 40 characters). A session the user named itself keeps that name unless
  it has an auto title; with neither, the line falls back to the session name or short id.
- **Stopped sessions:** the screen reads `claude agents --json --all` and lists, marked ⏹,
  the 5 newest stopped background sessions (by transcript time, else first start) in their
  project groups. ▶ n runs `claude --bg --resume <session uuid>` in the session's folder
  with no other flags. That wakes the same session: same id, name, history and Remote Control link.
  The CLI starts a **copy** instead (new id, no Remote Control link) if the session is still
  running or any flag is passed, so ▶ refuses while the entry still has a pid (a stop in
  progress) and only toasts "Started a copy as <id>" if one happens anyway. Resuming counts
  toward `launcher.max_sessions`. A session whose transcript was cleaned up (Claude's
  `cleanupPeriodDays`, about 30 days by default) can't be resumed; the toast shows the CLI's error.
- **Starting** runs `claude --bg` with Remote Control on, in a folder from
  Claude's project list or the chat's current folder, with every `CLAUDE*`, `CLAUDECODE` and
  `AI_AGENT` variable removed from the child's environment. The session is named after the folder, with characters outside letters, digits, space, `.`, `_` and `-` replaced by `_`. `launcher.max_sessions` (default 5)
  caps running background sessions from any origin.
- **Trust prompt:** `claude --bg` refuses a folder Claude Code hasn't trusted ("Workspace not
  trusted"). Trust carries down from a trusted parent folder, but not into a nested git repo. Open
  `claude` in the folder once on the laptop and accept the prompt, then start it again.
- **Phone link:** Remote Control takes a few seconds to connect after a start (about 4 s in
  testing); until then 📱 answers "No phone link yet".
- **Sessions outlive the bridge.** Claude Code's own background service runs them, outside the
  bridge's process tree, so `restart.ps1`, `stop.ps1` and a crash leave them running. The bridge
  keeps no record of them. Clean up from a shell:
  ```sh
  claude agents            # list running sessions (add --json for the raw data)
  claude stop <id>         # stop one; the conversation is kept (▶ Resume, or claude --bg --resume <uuid>)
  claude rm <id>           # stop it and remove it from the list
  ```
- **Off switch:** `"launcher": {"enabled": false}` hides the button and makes `/sessions` reply
  that the launcher is turned off. Nothing else in the bridge changes.
- **Live test:** `AGYTELE_LIVE_CLAUDE_BG=1 AGYTELE_LIVE_CLAUDE_BG_DIR=<trusted folder> uv run pytest
  tests/test_launcher_live.py -v` starts, lists and stops a real session in a temporary
  subfolder. It's skipped otherwise. It leaves the temporary folder's transcript under
  `~/.claude/projects/`.

### Idle notices and auto-stop

Every 60 s the daemon looks for things left unused for `idle.after_minutes` (default 30) and sends
one notice per quiet stretch, and for things unused for `idle.stop_after_minutes` (default 120),
which it turns off. The loop runs if either value is above 0; each feature is skipped at 0, and
each keeps its own clock, so a session already noticed is still stopped on time. The clocks are in memory, so a restart starts them again and never
sends a burst of notices.

- **Project chats:** a chat with an agent whose folder is a project (not its scratch folder under
  `chats_root`), with no turn running or queued, counted from the end of its last turn. A chat with
  no turn since the bridge started is never reported. Buttons: 📱 Continue on phone (when the agent
  has a Remote Control link), 🧹 New session (`R`), 🏠 Leave project (`I:leave`: releases the
  session and moves the chat back to its scratch folder; refused while a turn runs) and ⚙️ Settings.
- **Background sessions:** needs the launcher on. Each check runs `claude agents --json`; a
  background session's clock starts the first time it's seen not working (`idle`/`done` or
  `blocked`) and resets when it's seen working. The notice goes to each allowed user's private
  chat, with the Sessions screen's own buttons (`L:rc`, `L:open`, `L:stop`, `L:list`).
- **Auto-stop, background sessions:** same clock definition as notices. The daemon runs
  `claude stop <id>` and tells each allowed user's private chat which project (folder name of the
  session's cwd, else its name) was stopped, with ▶ Resume (`L:resume`) and 🚀 Sessions buttons.
  A session already gone isn't reported; a failed stop
  is logged and retried on the next check.
- **Auto-stop, chats:** any chat with an agent and a conversation, including its scratch folder,
  quiet for `stop_after_minutes` since its last turn (never one with no turn since the bridge
  started, nor one with a turn running or queued). Only when the agent actually holds the session
  open (`holds_session`: Claude yes, agy never) the daemon calls `release_session` under the chat
  lock, which ends its Remote Control, and tells the chat. The chat keeps its conversation id, so
  the next message resumes from disk.
- **Remote Control activity:** activity from Remote Control (the phone) also counts, using Claude's
  transcript file time (`<CLAUDE_CONFIG_DIR or ~/.claude>/projects/*/<session id>.jsonl`). Before
  either auto-stop acts, a transcript written within `stop_after_minutes` restarts the clock from
  that time instead.
- **Log lines:** `idle notice: chat <id>`, `idle notice: background session <id>`,
  `idle notice not sent to chat <id>: <error>` when Telegram refuses the message,
  `idle auto-stop: closed <agent> session <session> in chat <id> (<project>)`,
  `idle auto-stop: stopped background session <id> (<cwd>)`, and
  `idle auto-stop of background session <id> failed: <error>`.

> [!CAUTION]
> **Never commit `config.json`**. It contains sensitive secrets and is gitignored.

### Language

The bot is English-only: `"en"` is the only accepted value. `"language"` controls two separate things:

1. **Every message the bot sends** — `/start`, `/help`, `/settings`, button labels, queue and
   error messages, and the `/` command menu registered at startup (`BOT_COMMANDS`).
2. **The language agy is asked to reply in.** agy's system prompt ignores the account's
   preferred-language setting, so `src/core/media.py` appends an explicit directive to every
   prompt — `[Please respond in English.]` for `en`. Without it, replies drift.

| Value | Effect |
|---|---|
| `"en"` *(default)* | English UI, agy asked to reply in English |

Any other value is rejected at startup with a `ConfigError`. Omitting the key entirely gives
English.

All user-facing text lives in `src/core/strings.py`. Log messages are plain English too:
operators read them, and this runbook quotes them verbatim.

Language is read once at startup, so **restart the service after changing it.**

### Working Directories & the agy Workspace

`agy` is spawned with its current working directory set to a **per-chat directory**, so each
Telegram chat gets an isolated workspace and sessions never collide:

```
<chats_root>/<chat_id>/
```

`chats_root` resolves in `src/core/daemon.py`:

| `agy.chats_root` | Resulting workspace root |
|---|---|
| empty (default) | `~/.antigravity/bridge/chats` — Windows: `C:\Users\<you>\.antigravity\bridge\chats` |
| set | that path, with `~` expanded |

The directory name is the numeric Telegram chat ID, so a group chat produces a directory like
`-1001234567890`. Each one is created on first message and contains:

| Path | Written by | Contents |
|---|---|---|
| `<chat_dir>/` | `agy` | The project workspace — anything `agy` creates or edits lands here |
| `<chat_dir>/.bridge-inbox/` | `src/core/media.py` | Photos and documents uploaded from Telegram, prefixed with a timestamp; cleaned after 24h |
| `<chat_dir>/okf_memory/` | `src/core/okf_memory.py` | OKF knowledge bundle refreshed after each turn |

On the first turn of a chat the bridge passes `--new-project`; afterwards `--continue` (or
`--conversation <id>` if one was selected via `/settings`). The `cwd` of each turn is logged:

```
INFO antigravity_telegram_bridge: turn chat=123456789 cwd=/home/user/.antigravity/bridge/chats/123456789 exit=0 ...
```

> [!NOTE]
> To have `agy` operate on a real project rather than a scratch directory, point `chats_root`
> at a parent directory of your work, or symlink/junction the project into the chat directory.
> Be deliberate about this: in `auto` / `accept-edits` mode `agy` runs with `--dangerously-skip-permissions`, so it can modify
> anything reachable from its working directory.

---

## Installation

Run the idempotent install script from your checkout (any location works):

```sh
cd ~/agyTele
bash install.sh
```

What `install.sh` performs:
1. Creates runtime directories: `~/.antigravity/bridge/{logs,runtime,chats}/`.
2. Creates `~/.config/systemd/user/` if missing.
3. Creates a Python 3.11 venv at `.venv/` (if not already present).
4. Installs the project in editable mode via `uv pip install -e .`.
5. Links the checkout into `~/.gemini/config/plugins/telegram-bridge` so agy loads the `telegram-bridge` skill.
6. Renders the systemd user service template with paths to `~/.config/systemd/user/antigravity-telegram-bridge.service`.
7. Executes `systemctl --user daemon-reload` and enables `antigravity-telegram-bridge.service`.
8. Renders the `logrotate` config for your user and installs it to `/etc/logrotate.d/antigravity-telegram-bridge` (if writable).

**Without uv:** create `.venv` yourself first — `python3 -m venv .venv && .venv/bin/pip install -e .` —
or use a conda/mamba env (`conda create -n agy-bridge python=3.11 && conda activate agy-bridge && pip install -e .`)
and render the systemd template by hand (`__HOME__`, `__PLUGIN_DIR__`, `__VENV_PYTHON__`).

### Installation on Windows

Run the PowerShell installer instead. No administrator rights are required:

```powershell
cd $HOME\agyTele
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

`install.ps1` performs the same steps as `install.sh`, with these substitutions:

| `install.sh` (Linux) | `install.ps1` (Windows) |
|---|---|
| renders the systemd user unit | registers the `AntigravityTelegramBridge` scheduled task from `windows/antigravity-telegram-bridge.task.xml` |
| `systemctl --user daemon-reload && enable` | `Register-ScheduledTask` (at-logon trigger, hidden `pythonw.exe`, restart-on-failure every 1 min) |
| installs the logrotate config | sets `AGY_BRIDGE_LOG_FILE`; the daemon rotates its own log |
| `chmod 600 config.json` | `icacls config.json /inheritance:r /grant:r *<your SID>:(R,W)` (exit code checked) |
| symlink into `~/.gemini/config/plugins/` | directory junction into `~\.gemini\config\plugins\` |

The installer also sets three user-scoped environment variables the daemon reads at startup:
`AGY_BRIDGE_LOG_FILE`, `AGY_BRIDGE_HEALTH_PORT` (9100), and `PYTHONUNBUFFERED`. Changing them
requires signing out and back in, or re-running `install.ps1`.

### Pre-flight Verification

Validate configuration, credentials, and dependencies:

```sh
echo '{"action":"setup"}' | .venv/bin/python -m src.control | python3 -m json.tool
```

On Windows:

```powershell
'{"action":"setup"}' | .venv\Scripts\python.exe -m src.control
```

The report covers `config.json`, the `agy` CLI and its auth directory, `uv` (required because
the plugin manifest launches the tool via `uv run`), and the Telegram token.

---

## Service Management

### Quick Cheat-Sheet

| Action | Command |
|---|---|
| **Start** | `systemctl --user start antigravity-telegram-bridge.service` |
| **Stop** | `systemctl --user stop antigravity-telegram-bridge.service` |
| **Restart** | `systemctl --user restart antigravity-telegram-bridge.service` |
| **Status** | `systemctl --user status antigravity-telegram-bridge.service` |
| **Live Logs** | `tail -f ~/.antigravity/bridge/logs/bridge.log` |
| **Recent Journal** | `journalctl --user -u antigravity-telegram-bridge.service -n 100 --no-pager` |
| **Self-Test** | `echo '{"action":"setup"}' \| .venv/bin/python -m src.control` |
| **Health Check** | `curl -s http://127.0.0.1:9100/health \| jq .` |
| **Prometheus Metrics** | `curl -s http://127.0.0.1:9100/metrics` |

### Systemd Commands

```bash
# Check status
systemctl --user status antigravity-telegram-bridge

# Restart service (required after editing config.json)
systemctl --user restart antigravity-telegram-bridge

# Stop service
systemctl --user stop antigravity-telegram-bridge
```

### Windows Scheduled Task Commands

| Action | Command |
|---|---|
| **Start** | `Start-ScheduledTask -TaskName AntigravityTelegramBridge` |
| **Stop** | `.\stop.ps1` (or `stop.bat`) — disables the task and kills the whole daemon process tree |
| **Restart** | `.\restart.ps1` (or `restart.bat`) — exits non-zero if the task does not reach `Running` |
| **Status** | `Get-ScheduledTask -TaskName AntigravityTelegramBridge \| Select-Object State` |
| **Last exit code** | `(Get-ScheduledTaskInfo -TaskName AntigravityTelegramBridge).LastTaskResult` |
| **Live Logs** | `Get-Content $HOME\.antigravity\bridge\logs\bridge.log -Wait -Tail 50` |
| **Self-Test** | `'{"action":"setup"}' \| .venv\Scripts\python.exe -m src.control` |
| **Health Check** | `Invoke-RestMethod http://127.0.0.1:9100/health` |
| **Prometheus Metrics** | `Invoke-RestMethod http://127.0.0.1:9100/metrics` |

> [!WARNING]
> `Stop-ScheduledTask`, `schtasks /End` and `stop.ps1` terminate the process outright.
> Prefer `stop.ps1`: uv's `.venv\Scripts\python.exe` is a launcher stub, and `Stop-ScheduledTask`
> alone can leave the real interpreter (and its `agy` children) running. The daemon's
> shutdown path — deregistering the Telegram webhook and closing the health server — does
> **not** run. On Linux, `systemctl --user stop` sends `SIGTERM` and the cleanup does run.
> If you use webhook mode on Windows, deregister manually after stopping.

> [!NOTE]
> The task uses an interactive logon token, so the bridge **stops when you sign out** and
> restarts at your next logon. For unattended, always-on operation, use a Linux host.
> There is also no Windows equivalent of the [systemd hardening](#systemd-hardening)
> directives — the daemon runs with the full privileges of your user account, so
> `allowed_user_ids` is the only real boundary.

### Control via agy Plugin

The installers link the checkout into `~/.gemini/config/plugins/telegram-bridge`, so agy loads
the `telegram-bridge` skill (`plugin.json` + `skills/telegram-bridge/SKILL.md`). In an `agy`
session, ask in plain words — "start the telegram bridge", "show the last 200 bridge log lines",
"run the telegram bridge self-test" — and the agent runs the wrapper for you.

Or call the wrapper / control module directly:

```sh
bash ~/agyTele/bin/agy-telegram-bridge status
bash ~/agyTele/bin/agy-telegram-bridge logs 200
echo '{"action":"status"}' | ~/agyTele/.venv/bin/python -m src.control
```

```powershell
& $HOME\agyTele\bin\agy-telegram-bridge.ps1 setup
```

Check the manifest after edits with `agy plugin validate . --strict --json` (must exit 0).

### Headless Boot (Lingering)

To keep the user systemd instance running without an active SSH session:

```sh
sudo loginctl enable-linger $USER
```

---

## Health Checks & Verification

### End-to-End Smoke Test

1. After the bridge starts, the bot posts **🟢 Bridge started**. Tap **🤖 Choose agent** →
   agy, then send `hello`.
2. Within ~10s, verify the typing indicator appears, followed by an `agy` reply.
3. Check the log for a turn event:
   ```sh
   tail -n 20 ~/.antigravity/bridge/logs/bridge.log
   ```
   You should see:
   ```
   INFO antigravity_telegram_bridge: turn chat=123456789 cwd=... exit=0 ms=... reply_len=...
   ```
4. Send a follow-up (e.g. `what did I just say?`) to confirm session continuity.
5. From an unauthorized account, send a message. Verify that the message is ignored and the log displays:
   ```
   INFO antigravity_telegram_bridge: drop unauth user=999999999
   ```

### Health & Diagnostic Commands

```bash
# 1. Process memory usage
ps -o pid,rss,comm -p $(systemctl --user show -p MainPID --value antigravity-telegram-bridge)

# 2. Telegram Bot API connectivity & token validity
curl -s "https://api.telegram.org/bot<TOKEN>/getMe" | jq .ok

# 3. Backend agy CLI status
agy --version

# 4. Recent turns log
tail -20 ~/.antigravity/bridge/logs/bridge.log

# 5. Local health HTTP endpoint
curl -s http://127.0.0.1:9100/health | jq .

# 6. Prometheus metrics endpoint
curl -s http://127.0.0.1:9100/metrics
```

> [!NOTE]
> The health and metrics server listens on port **9100** by default (to avoid conflicts with ports like 9099). You can override this using `AGY_BRIDGE_HEALTH_PORT=...` in the systemd unit.

---

## Hardening & Security

### Systemd Hardening

The bridge runs under systemd with applied sandboxing and defense-in-depth directives:

| Directive | Value | Purpose |
|---|---|---|
| `PrivateTmp` | `true` | Isolated `/tmp` and `/var/tmp` directory |
| `ProtectKernelTunables` | `true` | Kernel variables (`/proc/sys`, `/sys`) made read-only |
| `ProtectKernelModules` | `true` | Module loading explicitly denied |
| `ProtectControlGroups` | `true` | Control group hierarchies made read-only |
| `LockPersonality` | `true` | Prevents changing execution domain / personality |
| `RestrictNamespaces` | `true` | Restricts access to Linux namespaces |
| `RestrictRealtime` | `true` | Prevents realtime scheduling priority escalation |
| `UMask` | `0077` | New files created are 0600 / 0700 (inaccessible to group/others) |
| `Restart` | `on-failure` / `always` | Automatic recovery from unexpected exits |
| `RestartSec` | `5s` | Backoff delay before restart |
| `MemoryMax` | `512M` *(optional override)* | Hard kill if exceeded |
| `MemoryHigh` | `384M` *(optional override)* | Soft throttle |
| `RuntimeMaxSec` | `86400` *(optional override)* | Daily restart to clear memory growth |

> [!NOTE]
> `RestrictAddressFamilies`, `RestrictSUIDSGID`, `NoNewPrivileges`, and `SystemCallFilter` are intentionally omitted in the service template because `agy` is run with `--dangerously-skip-permissions` to perform sysadmin and networking operations (such as `apt`, `sudo`, `nmap`, and `ping`) that need raw socket access, setuid binaries, and dynamic system calls.

### File Permissions

Verify runtime directories and sensitive files are restricted:

```sh
chmod 700 ~/.antigravity/bridge ~/.antigravity/bridge/logs ~/.antigravity/bridge/runtime ~/.antigravity/bridge/chats
chmod 600 ~/agyTele/config.json ~/.antigravity/bridge/state.json ~/.antigravity/bridge/logs/bridge.log 2>/dev/null
```

### Lock Bot to DM / Single Chat

Set `allowed_chat_ids` in `config.json` to your direct message user ID:

```json
{
  "telegram": {
    "allowed_user_ids": [123456789],
    "allowed_chat_ids": [123456789]
  }
}
```

This prevents the bot from responding even if added to a Telegram group.

### Token Hygiene & Rotation

The Telegram bot token resides in `config.json` (mode `0600`, gitignored) and in daemon memory. To rotate a token:

1. In Telegram, message [@BotFather](https://t.me/BotFather) → `/token` → select your bot → `/revoke`.
2. Copy the new token and update `config.json`.
3. Restart the service:
   ```sh
   systemctl --user restart antigravity-telegram-bridge.service
   ```

### Backups

Exclude `~/.antigravity/bridge/logs/bridge.log` and `config.json` from unencrypted backups, or ensure backups are encrypted at rest.

---

## Log Rotation

The log file at `~/.antigravity/bridge/logs/bridge.log` receives all stdout and stderr. A logrotate configuration is provided at `systemd/antigravity-telegram-bridge.logrotate` and installed to `/etc/logrotate.d/antigravity-telegram-bridge`:

`install.sh` renders the template for your account (`__HOME__`, `__USER__`, `__GROUP__`) into
`~/.antigravity/bridge/antigravity-telegram-bridge.logrotate` and copies it to `/etc/logrotate.d/`
when it can (otherwise it prints the `sudo cp` command). The rendered file looks like:

```
/home/alice/.antigravity/bridge/logs/bridge.log {
    weekly
    rotate 8
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
    su alice alice
    create 600 alice alice
}
```

*`copytruncate` is required because systemd maintains the open file descriptor across turns.*

### Windows

There is no logrotate, and a Scheduled Task cannot reproduce systemd's
`StandardOutput=append:`. Instead the daemon rotates its own log when `AGY_BRIDGE_LOG_FILE`
is set — **8 MiB per file, 8 files retained** (`bridge.log`, `bridge.log.1`, …). `install.ps1`
sets the variable.

On Linux the variable is left unset and the systemd + logrotate path is used unchanged, so
this handler never attaches there.

---

## Metrics & Observability

### Turn Log Entries

Each completed turn writes a structured INFO entry to `bridge.log`:

```
2026-06-26 12:00:00 INFO antigravity_telegram_bridge: turn chat=123456789 cwd=/home/user/.antigravity/bridge/chats/123456789 exit=0 ms=1420 reply_len=85
```

Key fields:
- `chat`: Telegram chat ID
- `cwd`: Project working directory
- `exit`: `agy` process exit code
- `ms`: Execution duration in milliseconds
- `reply_len`: Response length in characters

### Prometheus Endpoint

Available at `http://127.0.0.1:9100/metrics`:

- `antigravity_bridge_turns_total`: Total turns handled by the bridge
- `antigravity_bridge_errors_total`: Total failed turns / error responses

---

## Troubleshooting

### Memory Growth & Limits

- **Normal cold-start:** ~20 MB
- **Expected growth:** Up to ~150 MB over multiple days of active turns
- **Soft throttling (`MemoryHigh`):** Triggered at >384 MB
- **Hard kill & auto-restart (`MemoryMax`):** Triggered at >512 MB

To manually clear memory:

```sh
systemctl --user restart antigravity-telegram-bridge.service
```

### Bot Not Responding Checklist

Follow the 5-step diagnostic chain:

1. **Check bridge status:**
   ```sh
   systemctl --user status antigravity-telegram-bridge.service
   ```
2. **Verify bot token validity:**
   ```sh
   curl -s "https://api.telegram.org/bot<TOKEN>/getMe" | jq .
   ```
3. **Verify outbound network connectivity:**
   ```sh
   curl -sSI "https://api.telegram.org"
   ```
4. **Inspect live logs:**
   ```sh
   tail -n 50 ~/.antigravity/bridge/logs/bridge.log
   ```
5. **Run the pre-flight self-test:**
   ```sh
   echo '{"action":"setup"}' | .venv/bin/python -m src.control
   ```

### agy CLI Errors

1. **Verify executable on PATH:**
   ```sh
   agy --version
   ```
2. **Verify OAuth auth directory:**
   ```sh
   ls -la ~/.gemini/antigravity-cli/
   ```
3. **Re-authenticate:**
   Run `agy` interactively in your terminal and complete the login/OAuth flow.
4. **Restart bridge service:**
   ```sh
   systemctl --user restart antigravity-telegram-bridge.service
   ```

### Webhook Issues

If running in webhook receiver mode:

1. Verify `AGY_WEBHOOK_URL` and `AGY_WEBHOOK_PORT` (or the legacy `CTI_WEBHOOK_URL` / `CTI_WEBHOOK_PORT`) are exported in the environment.
2. Confirm the host port is reachable externally from Telegram IP addresses.
3. Check `bridge.log` for webhook registration results.
4. Verify the secret token matches between Telegram registration and local receiver.

### Common Failure Modes & Solutions

| Symptom / Log Error | Root Cause | Solution |
|---|---|---|
| `telegram getUpdates failed: Unauthorized` | Token is invalid, expired, or revoked. | Retrieve a new token from BotFather, update `config.json`, and restart. |
| `Conflict: terminated by other getUpdates request` | A second bridge instance is polling with the same bot token — commonly a second machine, or an old host that resurrected at logon. | Stop every other instance, or give the second machine its own bot. See [Running on a Second Machine](#running-on-a-second-machine). |
| Replies land on the wrong machine, or intermittently vanish | Same cause as above: two instances splitting the update stream between them. | As above. Confirm only one host is live before investigating anything else. |
| `agy CLI not found on PATH` | `agy` is missing from systemd PATH. | Ensure `agy` is in `~/.local/bin` or update `Environment=PATH=...` in the service file and run `daemon-reload`. |
| `agy error (exit <code>)` | Backend CLI failed (expired OAuth, invalid model, prompt error). | Check full stderr in `bridge.log`; re-run `agy` interactively or fix model string in `config.json`. |
| `agy timed out ...` / print timeout | The turn exceeded the chat's `/timeout` (agy's `--print-timeout` exits 3). | Raise it per chat: `/timeout 30m`, `/timeout 1h30m`, or `/timeout 0` for unlimited. |
| `agy acp failed to start (...); falling back to print mode` | `agy acp` missing (agy < 1.5), not logged in, or crashing at startup. | Run `agy acp --help` and `agy` interactively; the bridge keeps working in print mode until restarted. Set `agy.backend` to `print` to silence it. |
| `agy acp exited; restarting` / `agy acp restarted N times ... giving up` | The shared ACP process crashed. In-flight turns fail with a retryable error and resume their conversation on the restarted process; after 3 starts in 60s, turns use print mode. | Check the logged stderr tail; restart the bridge once the cause is fixed. |
| Turn waits on `🔐 agy asks for permission` | `ask` mode, or an action `auto` mode won't approve on its own (ACP backend). | Tap a button on the status message or on the separate approval message the bot sends (that one notifies you). Unanswered requests are denied after `agy.permission_timeout`. |
| Bridge replies with `(empty reply)` | `agy` exited 0 without printing text. | Test the command manually in `~/.antigravity/bridge/chats/<chat_id>`. |
| Telegram replies split | Output exceeds Telegram's 4096 UTF-16 unit limit. | The bridge splits at paragraphs/lines (measured in UTF-16, so emoji count double) and closes/reopens code fences across chunks. |
| Leaked token in git history | Token was accidentally committed. | Revoke token in BotFather, update `config.json`, and scrub git history with `git filter-repo`. |

### Windows-Specific Failure Modes

| Symptom / Log Error | Root Cause | Solution |
|---|---|---|
| `uv not on PATH — the bridge plugin tool cannot launch` | The `bin/agy-telegram-bridge*` wrappers fall back to `uv run` when `.venv` is missing. | Re-run `install.ps1` (creates `.venv`), or install uv and put it on `PATH`. |
| Task shows `Ready` but the bot is silent | The at-logon trigger has not fired since the last sign-in. | `Start-ScheduledTask -TaskName AntigravityTelegramBridge` |
| Bridge stops when you sign out | The task runs under an interactive token by design. | Stay signed in, or use a Linux host for unattended operation. |
| `LastTaskResult` is non-zero immediately after start | The daemon exited at startup — usually a missing or invalid `config.json`. | Run the self-test: `'{"action":"setup"}' \| .venv\Scripts\python.exe -m src.control` |
| Stray `python.exe` / `agy.exe` after stopping | `Stop-ScheduledTask` only ends the uv launcher stub. | Use `stop.ps1`, which walks the process tree; it exits 1 if anything survives. | `Get-Process agy \| Stop-Process -Force`, then check `bridge.log` for the timeout. |
| `bash: install.sh: /bin/bash^M: bad interpreter` (on Linux, after a Windows checkout) | Line endings were rewritten to CRLF. | `.gitattributes` pins `*.sh` to LF. Re-clone, or run `git add --renormalize .`. |
| Webhook stays registered after stopping | `stop.ps1` / `Stop-ScheduledTask` kill the process before cleanup runs. | Deregister manually (`deleteWebhook`); the next start re-registers or clears it. |

---

## Upgrading

To update from the repository:

```sh
cd ~/agyTele
git pull
bash install.sh   # Idempotent: updates dependencies and re-renders service unit
systemctl --user restart antigravity-telegram-bridge.service
```

On Windows:

```powershell
cd $HOME\agyTele
git pull
powershell -ExecutionPolicy Bypass -File .\install.ps1   # Idempotent: re-registers the task
Stop-ScheduledTask -TaskName AntigravityTelegramBridge -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

---

## Uninstall

### Complete Removal

```sh
# Stop and unregister service
systemctl --user disable --now antigravity-telegram-bridge.service
rm -f ~/.config/systemd/user/antigravity-telegram-bridge.service
systemctl --user daemon-reload

# Remove extension code and runtime state
rm -rf ~/agyTele ~/.antigravity/bridge
```

On Windows:

```powershell
# Stop and unregister the task
Stop-ScheduledTask -TaskName AntigravityTelegramBridge -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName AntigravityTelegramBridge -Confirm:$false

# Remove the user-scoped environment variables the installer set
foreach ($v in 'AGY_BRIDGE_LOG_FILE','AGY_BRIDGE_HEALTH_PORT','PYTHONUNBUFFERED') {
    [Environment]::SetEnvironmentVariable($v, $null, 'User')
}

# Remove extension code and runtime state
Remove-Item -Recurse -Force $HOME\agyTele, $HOME\.antigravity\bridge
```

### Temporary Pause

To keep files but stop running:

```sh
systemctl --user disable --now antigravity-telegram-bridge.service
```

Re-enable when ready:

```sh
systemctl --user enable --now antigravity-telegram-bridge.service
```

---

## Running on a Second Machine

> [!CAUTION]
> **Only one machine may run the bridge with a given bot token.** Telegram permits a single
> `getUpdates` consumer per bot. Two live instances produce
> `Conflict: terminated by other getUpdates request`, and the two bots will fight over every
> message — with turns landing unpredictably on either host.
>
> Before starting the bridge on a second machine, **stop it on the first**, or register a
> separate bot with BotFather and give the second machine its own token.

### What does and does not travel with the repository

| Item | In the repo? | Action on the new machine |
|---|---|---|
| Source, installers, task/unit templates | Yes | `git clone` |
| `config.json` (bot token) | **No** — gitignored | Recreate from `config.example.json` and re-apply permissions |
| `.venv/` | **No** — gitignored | Rebuilt by the installer; never copy it between machines |
| `agy` OAuth credentials (`~/.gemini/antigravity-cli/`) | No | Run `agy` once interactively to complete OAuth |
| Chat sessions (`~/.antigravity/bridge/chats/`) | No | Not synced — every conversation starts fresh. See [Migrating sessions](#migrating-sessions-optional) |
| `state.json` (chat → directory map, update offset) | No | Regenerated on first run |
| Scheduled Task / systemd unit | Template only | Re-registered by the installer with **machine-local absolute paths** |

### Setup on the second Windows machine

Assumes `agy` and `uv` are already installed and `agy` is authenticated.

```powershell
# 1. Clone anywhere - install.ps1 uses $PSScriptRoot and links the checkout
#    into ~\.gemini\config\plugins\telegram-bridge for the agy skill.
git clone https://github.com/Dattebayo2505/agyTele.git $HOME\agyTele
cd $HOME\agyTele

# 2. Install - builds a fresh venv and registers the task with this
#    machine's paths and user account.
powershell -ExecutionPolicy Bypass -File .\install.ps1

# 3. Recreate the config (it is gitignored, so the clone does not include it)
Copy-Item config.example.json config.json
icacls config.json /inheritance:r /grant:r "*$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value):(R,W)"
notepad config.json

# 4. Sign out and back in, so the task picks up the user-scoped environment
#    variables the installer just set (see the warning below).

# 5. Verify, then start
'{"action":"setup"}' | .venv\Scripts\python.exe -m src.control
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

> [!IMPORTANT]
> **Never copy `.venv/`, the registered task, or the rendered systemd unit between machines.**
> They embed absolute paths — the task records the full path to
> `<repo>\.venv\Scripts\python.exe` and its working directory. Re-running the installer is the
> supported way to move or relocate an install; it is idempotent.

> [!WARNING]
> `install.ps1` sets `AGY_BRIDGE_LOG_FILE`, `AGY_BRIDGE_HEALTH_PORT`, and `PYTHONUNBUFFERED`
> in the **User** environment scope. Task Scheduler may use a cached environment block, so
> until you sign out and back in the daemon can start without them — most visibly, no log file
> appears at the documented path. Re-running `install.ps1` alone does not refresh this.

### Setup on a second Linux machine

Identical; `install.sh` also works from any clone location:

```sh
git clone https://github.com/Dattebayo2505/agyTele.git ~/agyTele
cd ~/agyTele
bash install.sh

cp config.example.json config.json
chmod 600 config.json
$EDITOR config.json

systemctl --user enable --now antigravity-telegram-bridge.service
loginctl enable-linger $USER    # so it survives logout
```

### Moving a bridge between hosts

1. **Stop the old host first** — this is the step that prevents the `getUpdates` conflict:
   ```powershell
   .\stop.ps1                                                # Windows (kills the full process tree)
   ```
   ```sh
   systemctl --user stop antigravity-telegram-bridge.service   # Linux
   ```
2. Install on the new host as above, reusing the same `bot_token`.
3. Confirm exactly one instance is live:
   ```sh
   curl -s "https://api.telegram.org/bot<TOKEN>/getWebhookInfo"
   ```
   Then watch `bridge.log` on the new host for a clean `getUpdates` cycle with no `Conflict`
   entries.
4. Only then disable the task/unit on the old host so it does not resurrect at next logon.

### Migrating sessions (optional)

Chat working directories are plain folders, so history can be carried over. Copy
`~/.antigravity/bridge/chats/` to the new host **while both bridges are stopped**:

```powershell
robocopy "\\oldhost\C$\Users\<you>\.antigravity\bridge\chats" "$HOME\.antigravity\bridge\chats" /E
```

Leave `state.json` behind — it is regenerated, and a stale `last_update_id` can cause the new
host to re-process or skip messages. The bridge recreates each chat's entry on first message.

> [!NOTE]
> Session continuity also depends on `agy`'s own project state inside each chat directory. If
> `--continue` fails after a migration, send `/reset` in that chat to start a clean session.

---

## Pushing to GitHub & Pre-Push Checklist

### Publishing

```sh
cd ~/agyTele
git remote add origin https://github.com/<your-account>/agyTele.git
git push -u origin main
```

### Pre-Push Security Checklist

Before pushing, verify that no secrets or tokens are committed:

```sh
# 1. Verify config.json is ignored
git ls-files | grep -E '^config\.json$'

# 2. Check for leaked secrets
git ls-files | xargs grep -l 'bot_token\|api_key\|password' 2>/dev/null
# (Should only match examples and documentation templates)
```

---

## Architecture Refresher & File Index

### Two-Layer Architecture

```
                               ┌─────────────────────────────────────────┐
                               │  <checkout>  (linked as                 │
                               │   ~/.gemini/config/plugins/             │
                               │   telegram-bridge)  plugin.json         │   ← agy plugin manifest
       agy CLI session ───────▶│   telegram-bridge skill → bin/ wrapper  │     (start/stop/status/logs/setup)
                               │     → src/core/control.py dispatcher    │
                               └────────────────────┬────────────────────┘
                                                    │ systemctl --user  (Linux)
                                                    │ schtasks          (Windows)
                                                    ▼
                               ┌─────────────────────────────────────────┐
                               │  supervised daemon                      │
                               │  python -m src.daemon                   │
                               │                                         │
       Telegram Phone ────────▶│  • Polls getUpdates / Webhook receiver  │
                               │  • Authentication & Rate Limiting       │
                               │  • Spawns agy subprocess                │── agy -p --output-format stream-json
                               │  • Formats & sends replies              │       --mode … --conversation <id>
                               │                                         │
                               │  State: ~/.antigravity/bridge/          │
                               │    state.json (chat sessions)           │
                               └─────────────────────────────────────────┘
```

### Source File Index

| Path | Responsibility |
|---|---|
| `src/core/config.py` | Parse and validate `config.json` |
| `src/core/state.py` | Atomic JSON state management (`state.json`) |
| `src/core/telegram.py` | Telegram HTTP client, message chunking, authorization helpers |
| `src/core/commands.py` | Slash command dispatching and inline keyboard callbacks |
| `src/core/turn.py` | Per-turn execution lifecycle with typing indicator heartbeat |
| `src/core/daemon.py` | Main polling/webhook loop and message orchestration |
| `src/core/control.py` | CLI plugin tool entry point (`start`, `stop`, `status`, `logs`, `setup`) |
| `src/core/health.py` | `/health` and `/metrics` HTTP server |
| `src/core/media.py` | Photo and document download and inbox handling |
| `src/core/queue.py` | Sliding-window rate limiting and FIFO turn queue |
| `src/core/webhook.py` | Webhook HTTP receiver with HMAC secret verification |
| `src/core/strings.py` | User-facing message catalogue (English) |
| `src/acp/client.py` | Persistent ACP JSON-RPC client: process supervision/restart, sessions, agent→client requests |
| `src/acp/permissions.py` | Telegram approval buttons for `session/request_permission` |
| `src/agents/registry.py` | Installed agents; which one serves a chat |
| `src/agents/agy/agent.py` | `AgyAgent`: ACP or print backend, sessions, `/usage`, `/compact` |
| `src/agents/agy/print_runner.py` | Builds argv and spawns `agy` CLI subprocess |
| `src/agents/agy/acp.py` | One turn over ACP → `TurnResult` (settings, streaming, cancel/timeout) |
| `src/core/platform_compat/__init__.py` | Platform seam — selects a backend and re-exports the neutral API |
| `src/core/platform_compat/_posix.py` | Linux/macOS: process groups, `/proc` RSS, `systemctl`, `journalctl` |
| `src/core/platform_compat/_windows.py` | Windows: `taskkill`, `GetProcessMemoryInfo`, `schtasks` |

Nothing outside `src/core/platform_compat/` branches on the operating system. Adding a function to
one backend without the other turns `tests/test_platform_compat.py` red, which is what keeps
the two in step while each is maintained separately.

### Deployment Artifacts

| Path | Platform | Responsibility |
|---|---|---|
| `install.sh` | Linux | Renders and enables the systemd user unit |
| `systemd/*.service.template` | Linux | Unit definition with hardening directives |
| `systemd/*.logrotate` | Linux | Log rotation via logrotate |
| `install.ps1` | Windows | Registers the per-user Scheduled Task, locks `config.json` |
| `windows/*.task.xml` | Windows | Task definition (at-logon, restart-on-failure) |
| `.gitattributes` | Both | Pins `*.sh` to LF so a Windows checkout cannot break Linux |

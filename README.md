# antigravity-telegram-bridge (agyTele)

A lightweight Telegram bridge for interacting with the [Antigravity CLI (agy)](https://antigravity.google) directly from your messenger. Tested against `agy` 1.5.25.

Forked and optimized for `agy`. The core feature is strict session isolation. Each chat (or supergroup topic) gets a dedicated working directory and its own agy session, served by an isolated agy worker process. Sessions do not overlap, and context is preserved across messages.

**Stack & Features:** Python 3.11–3.14, systemd `--user` (Linux) or a per-user Scheduled Task (Windows), background FIFO queueing, webhooks.

## Key Features
* **Full agy Proxying:** Forwards prompts, photos, documents, voice/audio/video messages, and reply context.
* **Environment Isolation:** Separate folders per chat. Supports `--new-project` and `--continue`.
* **Claude Code launcher:** Start, stop and open Claude Code background sessions on the laptop from `/sessions`, and get their Remote Control link for the phone.
* **Start menu:** After a deliberate start or restart, the bot posts "Bridge started" with **Choose agent**, **Choose project** and **▶ Resume** buttons. No agent or folder is picked yet. Resume lists a project's recent conversations from every agent and continues the one you pick. Choose agent → Claude offers a Telegram bridge chat or a Remote Control session, and so does resuming a Claude conversation: Remote Control continues that same conversation in a background session and sends its phone link. A crash restart keeps each chat as it was.
* **Inline Control Panel:** Select the agent (agy or Claude Code), AI model, execution mode, reasoning effort, and timeouts directly in the chat via `/settings`.
* **Quota at a glance:** `/usage` shows your `agy usage --json` buckets; `/compact` compacts the current conversation.
* **Group Chat Ready:** Correctly handles bot mentions (e.g., `/command@botname`) and forum topics.
* **Resilience:**
  - Spam protection (sliding window rate limiter).
  - Memory consumption control with automatic restarts (OOM-gate).
  - Zombie process reaping.
* **Deployment:** Ready-to-use systemd unit / Scheduled Task, Prometheus (`/metrics`) and health checks on `127.0.0.1:9100`.

## Setup & Installation
Requires Python ≥3.11, a pre-authenticated `agy` CLI on your `PATH` (or set `AGY_BIN` to its full path), and — for the recommended path — the [`uv`](https://github.com/astral-sh/uv) package manager. Supported on **Linux** (supervised by `systemd --user`) and **Windows 10/11** (supervised by a per-user Scheduled Task, no administrator rights required). See [docs/platform-support.md](docs/platform-support.md) for what has been verified where.

1. **Create a bot** via [@BotFather](https://t.me/BotFather) and save the token. Find your Telegram ID via [@userinfobot](https://t.me/userinfobot).
   > **Important:** If you plan to use the bot in a group chat, you must disable **Group Privacy** in BotFather settings; otherwise, the bot will not receive standard text messages.
2. **Authorize agy** on your server:
   ```bash
   agy
   # Complete the OAuth flow in your browser
   ```
3. **Deploy the bridge** (any directory works; the installer registers it as an agy plugin by linking it into `~/.gemini/config/plugins/telegram-bridge`):
   ```bash
   git clone https://github.com/Dattebayo2505/agyTele.git ~/agyTele
   cd ~/agyTele
   ./install.sh

   cp config.example.json config.json
   chmod 600 config.json
   ```
4. **Configure `config.json`:**
   Insert your bot token and add your ID to `allowed_user_ids`. Running public bots without whitelists is strictly discouraged as it exposes your server to arbitrary code execution.
5. **Start the service:**
   ```bash
   systemctl --user enable --now antigravity-telegram-bridge.service
   # Ensure user lingering is enabled: loginctl enable-linger $USER
   ```

### On Windows

Steps 1, 2 and 4 are identical. Substitute steps 3 and 5:

```powershell
# 3. Deploy the bridge
git clone https://github.com/Dattebayo2505/agyTele.git $HOME\agyTele
cd $HOME\agyTele
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
# Owner-only access (install.ps1 does this for you when config.json already exists):
icacls config.json /inheritance:r /grant:r "*$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value):(R,W)"

# 5. Start the service
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

The bridge runs hidden as the signed-in user and starts automatically at logon. It stops when you sign out — for unattended operation, use a Linux host. Note also that the Windows deployment has no equivalent of the systemd sandboxing directives; see [docs/deployment.md](docs/deployment.md#limitations). Stop or restart it with `stop.ps1` / `restart.ps1` (or the `.bat` wrappers); they terminate the whole daemon process tree, including the real interpreter behind uv's `.venv` launcher.

### Installing without uv

`uv` is the recommended path and what `install.sh` / `install.ps1` use. If you prefer another tool, create the environment yourself — the package installs with plain `pip install -e .`, and the systemd unit / Scheduled Task only need `.venv/bin/python` (`.venv\Scripts\pythonw.exe` on Windows).

**Plain pip and venv:**

```bash
python3 -m venv .venv
.venv/bin/pip install -e .                 # Windows: .venv\Scripts\pip install -e .
# add ".[dev]" instead of "." to get the test tools
```

**conda / mamba:**

```bash
conda create -n agy-bridge python=3.11     # or: mamba create -n agy-bridge python=3.11
conda activate agy-bridge
pip install -e .
```

With conda, point the service at the env's interpreter (`$CONDA_PREFIX/bin/python`) when rendering `systemd/antigravity-telegram-bridge.service.template` by hand.

The agy plugin (`plugin.json`) exposes a `telegram-bridge` skill that runs `bin/agy-telegram-bridge` (`.ps1` / `.cmd` on Windows). The wrapper prefers `.venv`'s Python and only falls back to `uv run`, so uv is not required at runtime if `.venv` exists.

## Claude Code chats (optional)
Each chat can run agy or [Claude Code](https://docs.anthropic.com/en/docs/claude-code). Pick it per chat in `/settings` → **🤖 Agent**. Every agent keeps its own model, effort and session for that chat, so switching back finds agy's session where you left it. A switch starts a fresh session with your next message. It is refused while a turn is running.

The bridge talks to Claude Code through the ACP adapter `claude-agent-acp`. Python setup stays the same: uv is the recommended route, and the pip/venv and conda/mamba routes from [Installing without uv](#installing-without-uv) work too. On top of it:

1. Install [Node.js](https://nodejs.org) (LTS) and the adapter. `install.sh` / `install.ps1` offer to do this when `node` and `npm` are on `PATH`:
   ```bash
   npm install -g @agentclientprotocol/claude-agent-acp@0.115.0
   ```
2. Log in to Claude Code once as the user the bridge runs as: run `claude` and complete the login.
3. Optional `config.json` keys:
   ```json
   "agent": "agy",
   "claude": { "adapter_path": "", "model": "" }
   ```
   `agent` is the default agent for chats the bot hasn't seen before (`"agy"` or `"claude"`, default `"agy"`). After a fresh start, every known chat picks its agent from the start menu instead. `claude.adapter_path` points at an adapter that isn't on `PATH`; the `CLAUDE_ACP_BIN` environment variable overrides it. `claude.model` is the default Claude model (e.g. `sonnet`; empty = Claude Code's default).
4. Restart the bridge. `bin/agy-telegram-bridge setup` reports `✓ claude-agent-acp: <path>`, or that Claude chats are disabled. A missing adapter never fails the self-test and never affects agy chats; the Agent picker then marks Claude 🚫 with the reason.

Good to know:
* **Use one place at a time.** A Claude session can also be continued on your phone (the 📱 **Continue on phone** button opens its Remote Control link) or in a terminal with `claude --resume` in the chat's folder. Before each Telegram turn the bridge reopens the session so it sees what happened elsewhere, but two places prompting at the same moment fork the conversation. Finish in one place before you continue in another.
* Turns sent from the phone are not mirrored into Telegram. Their effect shows up in the next Telegram reply.
* A Claude reply's 📊 footer ends with `Context: 91.1k/1M`: how full the session's context window is, as the adapter reports it. In and Out are summed over every model call in the turn; cache reads aren't shown, since summed that way they run far above the context size. The adapter's count includes the last reply's output, so it can read about 1k above Claude Code's own figure.
* The bridge starts the adapter with `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`. Claude Code otherwise runs subagents in the background and reports their result after the reply has been sent, where Telegram would never see it; with it set, subagents finish inside the turn, as with agy.

## Claude Code session launcher (optional)
`/sessions` (or `/settings` → **🚀 Sessions**) turns Telegram into a launcher for real Claude Code sessions on the laptop. The bridge never sends prompts to them or relays their replies; you talk to them in Claude Code itself, in a laptop terminal or on your phone.

* **➕ Start in project…** picks a folder from Claude's project list (plus the chat's current folder) and runs `claude --bg` there with Remote Control on. The session is named after the folder, with characters outside letters, digits, space, `.`, `_` and `-` replaced by `_`. The session starts idle with Remote Control on; Claude Code's own settings choose model, mode and effort.
* Each background session gets **📱** (its Remote Control link for the phone), **💻** (opens `claude attach` in a new Windows Terminal window on the laptop; Windows only), **⏹** (`claude stop`; the conversation is kept, `claude --resume` picks it up) and **🌳** (the session's folder as a `/tree` HTML file, sent as a new message).
* Sessions you opened by hand in a terminal are listed with 👁 and get no buttons.
* Needs Claude Code 2.1.339 or later, logged in as the bridge's user. `claude --bg` refuses a folder Claude Code hasn't trusted yet: open `claude` in it once and accept the prompt.
* Sessions run in Claude Code's own background service, so they outlive bridge restarts. `claude agents` lists them and `claude stop <id>` stops one from a shell.

Optional `config.json` keys:
```json
"launcher": { "enabled": true, "claude_path": "", "max_sessions": 5 }
```
`enabled: false` hides the button and turns `/sessions` off. `claude_path` is the `claude` executable when it isn't on `PATH`. `max_sessions` (1–20) caps running background sessions.

## Idle notices and auto-stop
After 30 quiet minutes the bot sends one message per quiet stretch:

* **A chat working in a project folder** (not its own default folder), counted from the last reply. Buttons: **📱 Continue on phone** (Claude chats with a Remote Control link), **🧹 New session**, **🏠 Leave project** (closes the session and moves the chat back to its default folder, which also stops further notices) and **⚙️ Settings**. Your next message starts a new stretch.
* **A Claude Code background session** that has been idle or waiting for input, sent to your private chat with the bot. Buttons: **📱 Phone**, **💻 Open** (Windows), **⏹ Stop** and **🚀 Sessions**. It is reported again only after it has worked and gone quiet again.

After 2 quiet hours the bot also turns the session off and tells you which project it was in:

* **A Claude Code background session** that has been idle or waiting for input is stopped (`claude stop`), and your private chat gets "⏹ Stopped idle Claude session in `<project>`…" with a **🚀 Sessions** button. The conversation is kept: `claude --resume` picks it up.
* **A chat whose agent keeps a session open** (Claude, which also keeps its Remote Control link alive) has that session closed, and the chat gets "⏹ Closed idle Claude session in `<project>`…". This includes the chat's default folder. Nothing is forgotten: your next message reopens the same conversation. agy chats hold nothing open, so they are left alone.

Activity from Remote Control (the phone) also counts, using Claude's transcript file time.

The clocks live in memory, so they restart with the bridge. Optional `config.json` keys (`0` turns either feature off; `after_minutes` up to `1440`, `stop_after_minutes` up to `10080`, a week):
```json
"idle": { "after_minutes": 30, "stop_after_minutes": 120 }
```

## Modes, effort and timeouts
* `/mode auto` (alias `code`, the default), `/mode accept-edits`, `/mode plan`, `/mode ask`. `plan` and `ask` never auto-approve. With the ACP backend, `ask` (and anything `auto` won't decide on its own) shows **Allow once / Always allow / Deny** buttons on the turn's status message and also sends them in a separate message that notifies you (tap either one; the separate message then shows the outcome); unanswered requests are denied after `agy.permission_timeout` (default `5m`). In print mode `ask` simply drops `--dangerously-skip-permissions`, so agy soft-denies such actions.
* `/effort low|medium|high|xhigh|max` (support depends on the model; the default model is `gemini-4-hydrogen`).
* `/timeout 100`, `30s`, `15m`, `1h30m`, or `0` for unlimited. Bare numbers are seconds.

## Commands
Type `/` in Telegram to see the command menu (the bot registers it at startup). Full reference: [docs/Command-Cheatsheet.md](docs/Command-Cheatsheet.md).

* `/settings` — Interactive settings menu (agent, model, mode, effort, timeouts).
* `/model`, `/mode`, `/effort`, `/timeout` — Set one option directly.
* `/sessions` — Start, stop or open Claude Code sessions on the laptop.
* `/usage` — Remaining agy quota (`agy usage --json`).
* `/compact` — Compact the current agy conversation (`agy conversations compact`).
* `/stop` — Stop the running turn.
* `/reset` — Force terminate the current session and start fresh.
* `/status` (`/info`) — Session summary, memory usage, and working directory path.
* `/thinking` — Info on thinking-process display.
* `/image on|off` — Toggle image processing.
* `/files` — List files in the session's inbox. `/files clean` purges them.
* `/tree` — Send the work folder's file tree as an offline HTML page: tap folders to open them, hold a row to copy its path, git badges show changed and ignored files.
* `/queue` — Internal message queue statistics.
* `/help` — Full help.

## Environment variables
| Variable | Default | Purpose |
|---|---|---|
| `AGY_BIN` | `agy` | Path to the agy binary. |
| `CLAUDE_ACP_BIN` | unset | Path to `claude-agent-acp`; overrides `claude.adapter_path`, else it is looked up on `PATH`. |
| `AGY_BRIDGE_CONFIG` / `AGY_BRIDGE_STATE` | `<repo>/config.json` / `~/.antigravity/bridge/state.json` | Alternative config / state locations. |
| `AGY_BRIDGE_LOG_FILE` | unset (systemd captures stdout) | Also write logs to this file (set by `install.ps1`). |
| `AGY_BRIDGE_HEALTH_PORT` | `9100` | Health / metrics port on `127.0.0.1`. |
| `AGY_BRIDGE_MEMORY_DIR` | `~/.antigravity/bridge/memory` | Per-chat OKF memory (kept out of your repos). |
| `AGY_WEBHOOK_URL` / `AGY_WEBHOOK_PORT` | unset / `8080` | Enable webhook mode. The legacy names `CTI_WEBHOOK_URL` / `CTI_WEBHOOK_PORT` still work. |

## agy backend (`agy.backend`)

| Value | Behavior |
|---|---|
| `"acp"` (default) | One persistent `agy acp --process-per-session` process (Agent Client Protocol, JSON-RPC over stdio). Each chat's conversation is an ACP session with `cwd` = the chat folder, served by its own agy worker process. Enables approval buttons, clean `/stop` (`session/cancel`), and streamed tool/subagent status. If `agy acp` can't start, the bridge logs an error and uses print mode instead. |
| `"print"` | One `agy -p --output-format stream-json` process per turn (the pre-0.2 behavior). |

Conversation IDs are shared between the two backends, so switching keeps each chat's history. Other `agy` keys: `agy.permission_timeout` (duration, default `"5m"`; `"0"` waits until the turn timeout).

## Architecture

An asynchronous Python daemon maintains a long-polling connection with Telegram (or listens via webhooks).
Incoming messages are pushed to a FIFO queue. The daemon extracts context (chat_id, topic) and sends the prompt to agy: over the shared `agy acp` connection (default) or by spawning `agy -p --output-format stream-json` (print backend). Streamed events drive the status message, and the answer is proxied back to Telegram.

```mermaid
flowchart LR
    TG[Telegram API] <-->|long-poll / webhook| Bridge[Daemon]
    Bridge <-->|state.json| State[("Local State")]
    Bridge <-->|ACP JSON-RPC, stdio| Acp[agy acp front process]
    Acp --> W1[worker: chat A]
    Acp --> W2[worker: chat B]
    Bridge -.->|print fallback| Agy[agy -p]
```

## Troubleshooting
* **`Conflict: terminated by other getUpdates request`** — A duplicate bot instance is running, or a webhook is still registered. Ensure the service is active in only one place.
* **Bot ignores group messages** — Check Group Privacy settings in BotFather (must be Disabled). You may need to re-add the bot to the group or promote it to administrator for changes to apply.
* **Path access errors** — The daemon blocks attempts to escape the `chats_root` directory.
* **Self-test** — `bin/agy-telegram-bridge setup` (or ask agy to "check the telegram bridge") verifies config, agy, uv, agy login and the bot token without printing the token.

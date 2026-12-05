---
name: telegram-bridge
description: Start, stop, check, tail logs of, or self-test the Antigravity Telegram bridge daemon (agyTele). Use when the user asks to start/stop/restart the Telegram bridge, asks whether it is running, wants its recent logs, or wants to verify its configuration (bot token, agy CLI, uv, agy login).
---

# Telegram bridge control

The bridge is a long-running daemon (a `systemd --user` service on Linux, a
per-user Scheduled Task named `AntigravityTelegramBridge` on Windows). This
plugin controls it via one command that prints a single JSON object
`{"ok": <bool>, "output": "<text>"}`.

## Command

Run from the plugin directory (the folder containing `plugin.json`):

- Linux / macOS / Git Bash: `bash bin/agy-telegram-bridge <action> [lines]`
- Windows PowerShell: `bin\agy-telegram-bridge.ps1 <action> [lines]`
- Windows cmd: `bin\agy-telegram-bridge.cmd <action> [lines]`

Equivalent without the wrapper:
`echo '{"action": "status"}' | uv run --no-sync python -m src.control`

## Actions

| Action   | What it does |
|----------|--------------|
| `status` | Reports whether the service/task is running. Safe; use it first. |
| `start`  | Starts (and enables) the service/task. |
| `stop`   | Stops (and disables) the service/task. |
| `logs`   | Tails the bridge log. Optional `lines` (1-10000, default 50). |
| `setup`  | Self-test: config file, `agy --version`, `uv`, agy login dir, Telegram `getMe`. |

## Rules

- Report the `output` text to the user verbatim, and say whether `ok` was true.
- Never print, echo, or ask the user to paste the bot token; `setup` already
  redacts it.
- `stop` ends every in-flight Telegram turn. Confirm with the user first if they
  did not explicitly ask to stop or restart.
- To restart: run `stop`, then `start`.
- If `setup` reports a missing `config.json`, tell the user to copy
  `config.example.json` to `config.json` and fill in `telegram.bot_token` and
  `telegram.allowed_user_ids`; do not create it with guessed values.

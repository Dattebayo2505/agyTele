# Command Cheatsheet

Every slash command the bot understands. Anything that isn't a command goes to the agent as a prompt.

## Finding commands in Telegram

- **Type `/`** in the message box and Telegram shows the command menu with a short description of each command. The bot registers this menu every time it starts, in the configured `"language"`, and it replaces any list set earlier in @BotFather.
- **Send `/help`** for the full list in the chat. `/start` shows a shorter welcome message.
- **In a group,** add the bot's name to the command (`/status@your_bot`). The bot ignores a plain `/status` in a group, and it always ignores commands addressed to another bot. In a private chat, a plain `/status` works.
- **After a fresh start, pick an agent first.** A deliberate start or restart clears every chat's agent and project, and the bot posts a start menu (**Choose agent**, **Choose project**, **▶ Resume** a past conversation). Until you pick an agent, `/settings`, `/status`, `/model`, `/effort`, `/usage`, `/compact`, `/start` and plain messages answer with that menu. See [Start menu and fresh starts](operations.md#start-menu-and-fresh-starts).
- **Settings are per chat.** Each chat or forum topic keeps its own model, mode, effort, timeout and session. These override `config.json`.

## Quick reference

| Command | Arguments | What it does |
|---|---|---|
| `/status` | — | System and current chat summary: session, memory, working folder |
| `/info` | — | Same as `/status` |
| `/settings` | — | Control panel with buttons: agent, model, mode, effort, timeouts, 🚀 Sessions |
| `/model` | *(none)* or `<model-id>` | No argument shows a model picker. With an ID, switches straight to that model |
| `/effort` | `low` · `medium` · `high` · `xhigh` · `max` · `default` | Reasoning effort; which levels work depends on the model. `default` falls back to config |
| `/mode` | *(none)* or `auto` · `accept-edits` · `plan` · `ask` · `default` | No argument shows a picker. `code` is an alias for `auto` |
| `/timeout` | `<duration>` | How long a run may take: `100` (seconds), `30s`, `15m`, `1h30m`, or `0` for no limit |
| `/reset` | — | Ends this chat's agent session and starts a clean one |
| `/stop` | — | Stops the agent task running in this chat |
| `/queue` | — | Message queue statistics |
| `/usage` | — | How much quota the agent has left |
| `/compact` | — | Compacts the current conversation's context |
| `/image` | `on` · `off` | Turns photo processing on or off for this chat |
| `/files` | *(none)* or `clean` | Lists recent files in the chat's inbox. `clean` empties it |
| `/tree` | — | Sends the work folder's file tree as an HTML file to open on the phone. Works before an agent is picked |
| `/thinking` | *(none)* · `on` · `off` | Information about thinking display. The thinking process is always hidden and can't be turned on |
| `/sessions` | — | Start, stop, resume or open Claude Code sessions on the laptop. Needs `launcher.enabled` |
| `/help` | — | Full help |
| `/start` | — | Welcome message, or the start menu if no agent is picked yet |

## Details

### Modes (`/mode`)

| Mode | Behavior |
|---|---|
| `auto` *(default)* | The agent approves its own actions |
| `accept-edits` | File edits are approved automatically; other actions may ask first |
| `plan` | Plans only, never approves actions automatically |
| `ask` | Asks before acting. With the ACP backend, **Allow once / Always allow / Deny** buttons appear. A request with no answer is denied after `agy.permission_timeout` (default `5m`) |

### Timeouts (`/timeout`)

A plain number means seconds. Units can be combined (`1h30m`). `0` removes the limit. Without an argument, the bot replies with how to use the command.

### Sessions (`/sessions`)

`/sessions` opens the same screen as the 🚀 Sessions button in `/settings`. Sessions are grouped by project folder, and each line shows what the session is about (Claude's auto title or its first prompt). From there you can start a Claude Code session in a project folder, stop a running one, open it on the laptop in Windows Terminal, or bring back one of the 5 newest stopped sessions with ▶ Resume. If `"launcher": {"enabled": false}` is set in config, the bot replies that the launcher is turned off. See [Claude Code session launcher](operations.md#claude-code-session-launcher) for setup and limits.

## Adding or changing a command

A new command must be added in four places, and `tests/test_strings.py` fails until all of them agree:

1. Its handler in `handle_text_command` in `src/core/commands.py`.
2. The `"help"` and `"welcome"` texts in `src/core/strings.py`, for every language.
3. The `BOT_COMMANDS` menu in `src/core/strings.py`, for every language. Names must be lowercase `a–z`, `0–9` or `_`, at most 32 characters. Descriptions must be 1–256 characters.
4. `_ACTIVE_COMMANDS` in `tests/test_strings.py`, and this cheatsheet.

The menu updates the next time the bot starts. If Telegram rejects it, the bot logs `setMyCommands failed` and keeps running without a menu.

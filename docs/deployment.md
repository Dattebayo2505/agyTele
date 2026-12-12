# Deployment guide

A streamlined install-only guide for getting the Antigravity Telegram bridge running on a fresh host. The longer reference (with troubleshooting, upgrade, uninstall) is [`operations.md`](operations.md).

---

## Time estimate

About **10 minutes** the first time, including creating the Telegram bot. Subsequent installs on additional hosts are about 3 minutes.

## Prerequisites

| Requirement | Verify |
|---|---|
| Linux with `systemd --user` | `systemctl --user status` returns without error |
| Python ≥ 3.11 | `python3 --version` |
| `uv` ≥ 0.4 | `uv --version` (install: `curl -LsSf https://astral.sh/uv/install.sh \| sh`) |
| `agy` CLI on `PATH` | `agy --version` |
| Authenticated `agy` session | `~/.gemini/antigravity-cli/` exists after running `agy` once |
| Outbound HTTPS to `api.telegram.org` | `curl -sSI https://api.telegram.org/` returns `HTTP/2 200` |
| *Optional, for Claude Code chats:* Node.js, `npm install -g @agentclientprotocol/claude-agent-acp@0.115.0`, and `claude` logged in once | `claude-agent-acp --help` |

The host does not need an inbound port unless you enable webhook mode. Long-poll mode is outbound only.

## Step 1 — Create a Telegram bot

1. Open Telegram and message [@BotFather](https://t.me/BotFather).
2. Send `/newbot`. Follow the prompts to pick a display name and a username ending in `bot`.
3. Copy the token BotFather replies with. Format: `<digits>:<base64-ish>`.
4. Recommended hardening while still in BotFather:
   - `/setprivacy` → choose your bot → `Disable`.
   - `/setjoingroups` → choose your bot → `Disable`.

## Step 2 — Find your Telegram user ID

Message [@userinfobot](https://t.me/userinfobot). It replies with your numeric user ID.

## Step 3 — Clone

```sh
git clone https://github.com/Dattebayo2505/agyTele.git ~/agyTele
cd ~/agyTele
```

Any clone location works. `install.sh` registers the checkout as an agy plugin by linking it into `~/.gemini/config/plugins/telegram-bridge` (agy's user plugin directory; `~/.gemini/extensions/` is obsolete since agy 1.5). You can check the manifest with `agy plugin validate . --strict --json`.

## Step 4 — Configure

```sh
cp config.example.json config.json
chmod 600 config.json
$EDITOR config.json
```

Set the required fields:

```json
{
  "telegram": {
    "bot_token": "PASTE_THE_TOKEN_FROM_BOTFATHER",
    "allowed_user_ids": [PASTE_YOUR_USER_ID_FROM_USERINFOBOT],
    "allowed_chat_ids": [PASTE_YOUR_USER_ID_AGAIN_TO_LOCK_TO_DM]
  },
  "agy": {
    "chats_root": "",
    "default_workdir": "",
    "model": "",
    "mode": "code"
  }
}
```

Pinning `allowed_chat_ids` to your user ID locks the bot to your DM (private chat id equals user id).

Optional keys for Claude Code chats: `"agent": "claude"` makes Claude the default for chats the bot hasn't seen before (default `"agy"`; after a fresh start every known chat picks its agent from the start menu), and `"claude": {"adapter_path": "", "model": ""}` sets a non-`PATH` adapter location and a default Claude model. `CLAUDE_ACP_BIN` in the environment overrides `claude.adapter_path`. Each chat can still switch agents in `/settings` → 🤖 Agent. See the README's "Claude Code chats" section for using a session from Telegram, the phone and a terminal one place at a time.

## Step 5 — Install

```sh
bash install.sh
```

The installer:

1. Creates `~/.antigravity/bridge/{logs,runtime,chats}/`.
2. Builds a Python venv at `.venv/` (skipped if already present).
3. Installs the project in editable mode via `uv pip install -e .`.
4. Links the checkout into `~/.gemini/config/plugins/telegram-bridge` (skipped if something else is already there).
5. Renders the systemd user unit and the logrotate config (for your user and home) from the templates.
6. Reloads the user systemd manager and enables the unit.

Without uv, build `.venv` yourself first (`python3 -m venv .venv && .venv/bin/pip install -e .`, or a conda/mamba env plus `pip install -e .`) and render `systemd/antigravity-telegram-bridge.service.template` by hand, replacing `__HOME__`, `__PLUGIN_DIR__` and `__VENV_PYTHON__`.

It does **not** start the service.

## Step 6 — Pre-flight check

```sh
echo '{"action":"setup"}' | .venv/bin/python -m src.control | python3 -m json.tool
```

Expected output includes `✓` lines for config, `agy` CLI, `uv`, `agy` auth dir, and Telegram token. `bash bin/agy-telegram-bridge setup` does the same. The token is never printed.

## Step 7 — Start

```sh
systemctl --user start antigravity-telegram-bridge.service
systemctl --user is-active antigravity-telegram-bridge.service
```

Expected: `active`.

## Step 8 — End-to-end smoke test

From your phone, open the bot in Telegram. After each deliberate start or restart it posts **🟢 Bridge started** with **Choose agent**, **Choose project** and **▶ Resume** buttons (send `/start` if you had never opened the chat before). Pick agy, then send `hello`. Within ~10 seconds you should see the typing indicator, then an `agy` reply.

Check the log:

```sh
tail -n 5 ~/.antigravity/bridge/logs/bridge.log
```

You should see an INFO line per turn:

```
2026-06-26 ... INFO antigravity_telegram_bridge: turn chat=<id> cwd=... exit=0 ms=... reply_len=...
```

Send a follow-up like `what did I just say?`. The reply should reference the previous message — that's session continuity.

## Step 9 — (Optional) headless boot

```sh
sudo loginctl enable-linger $USER
```

Without lingering, the user systemd manager only runs while you have an active login session.

---

## Windows Deployment

Steps 1–4 (bot token, user ID, clone, configure) are identical. Steps 5–9 differ as follows.

The Windows deployment replaces `systemd --user` with a per-user Scheduled Task. It requires
no administrator rights, and the daemon runs as the signed-in user — the same account that
holds `agy`'s OAuth token in `%USERPROFILE%\.gemini\antigravity-cli`.

### Prerequisites

- Windows 10 or 11
- Python ≥ 3.11 and `uv` on `PATH`
- `agy.exe` on `PATH`, already authenticated (run `agy` once interactively)
- Optional, for Claude Code chats: Node.js, `npm install -g @agentclientprotocol/claude-agent-acp@0.115.0` (`install.ps1` offers it), and `claude` logged in once

### Install

```powershell
git clone https://github.com/Dattebayo2505/agyTele.git $HOME\agyTele
cd $HOME\agyTele
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
# Owner-only ACL by SID (re-running install.ps1 also applies it):
icacls config.json /inheritance:r /grant:r "*$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value):(R,W)"
notepad config.json
```

### Pre-flight check and start

```powershell
'{"action":"setup"}' | .venv\Scripts\python.exe -m src.control
Start-ScheduledTask -TaskName AntigravityTelegramBridge
Get-ScheduledTask -TaskName AntigravityTelegramBridge | Select-Object State
```

### What gets registered

`install.ps1` installs the project with `uv pip install -e .` (removing any stale `agytele.pth`
from older installers), links the checkout into `~/.gemini/config/plugins/telegram-bridge`
(a junction; no admin rights needed), then renders `windows/antigravity-telegram-bridge.task.xml`
and registers it as `AntigravityTelegramBridge`. `<RegistrationInfo>` gets `<Author>`
(`$env:USERDOMAIN\$env:USERNAME`) and `<Date>` (registration time); every substituted value is
XML-escaped. The task runs `.venv\Scripts\pythonw.exe` with `<Hidden>true</Hidden>`, so no
console window appears. The task declares:

| Setting | Value | Linux counterpart |
|---|---|---|
| Trigger | At logon, current user | `WantedBy=default.target` + `loginctl enable-linger` |
| `ExecutionTimeLimit` | `PT0S` (none) | no systemd equivalent needed |
| `RestartOnFailure` | every 1 min, up to 999 times | `Restart=on-failure`, `RestartSec=5s` |
| `MultipleInstancesPolicy` | `IgnoreNew` | `Type=simple`, one instance |
| `RunLevel` | `LeastPrivilege` | user unit, unprivileged |

`RestartOnFailure` is what the memory OOM-gate depends on: when the daemon exceeds 768 MiB it
terminates itself, and the task brings up a clean replacement.

### Environment

The task XML carries no `<EnvironmentVariables>` element, so `install.ps1` sets these in the
`User` scope instead. The daemon reads them at startup:

| Variable | Value | Purpose |
|---|---|---|
| `AGY_BRIDGE_LOG_FILE` | `%USERPROFILE%\.antigravity\bridge\logs\bridge.log` | enables the self-rotating log handler |
| `AGY_BRIDGE_HEALTH_PORT` | `9100` | matches the systemd unit |
| `PYTHONUNBUFFERED` | `1` | matches the systemd unit |

Changing any of these requires signing out and back in, or re-running `install.ps1`.

### Limitations

- **The bridge stops when you sign out.** The task runs under an interactive token by design.
  For unattended, always-on operation, use a Linux host.
- **No sandboxing.** The systemd hardening directives (`PrivateTmp`, `ProtectKernelTunables`,
  `RestrictNamespaces`, …) have no Scheduled Task equivalent. The Windows deployment runs the
  daemon — and therefore `agy --dangerously-skip-permissions` — with the full privileges of
  your user account. Treat `allowed_user_ids` as the only real boundary.
- **Stopping is not graceful.** `Stop-ScheduledTask` and `stop.ps1` terminate the process tree
  outright, so the webhook is not deregistered. Use `stop.ps1` rather than `Stop-ScheduledTask`
  alone: uv's `.venv\Scripts\python.exe` is a launcher stub, and only `stop.ps1` walks the
  process tree to kill the real interpreter (and any `agy` children) behind it. See the warning in [`operations.md`](operations.md#windows-scheduled-task-commands).

Day-to-day start/stop/status/logs commands live in [`operations.md`](operations.md#windows-scheduled-task-commands).

---

## Done

The bridge is operational. Day-to-day ops are in [`operations.md`](operations.md). Architecture rationale is in [`design.md`](design.md). Security notes are in [`SECURITY.md`](../SECURITY.md) and [`security-scan.md`](security-scan.md).

## What to do if something goes wrong

If the service fails to start:

```sh
systemctl --user status antigravity-telegram-bridge.service --no-pager
journalctl --user -u antigravity-telegram-bridge.service -n 50 --no-pager
```

If the bot doesn't reply:

```sh
tail -n 20 ~/.antigravity/bridge/logs/bridge.log
```

Most failures are surfaced by the `setup` self-test in step 6.

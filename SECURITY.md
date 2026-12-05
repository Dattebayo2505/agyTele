# Security policy

## Reporting a vulnerability

If you find a security issue in `antigravity-telegram-bridge` (agyTele), please **do not open a public GitHub issue**.

Instead, open a private security advisory at <https://github.com/Dattebayo2505/agyTele/security/advisories/new>. Include:

- A clear description of the issue.
- Reproduction steps or a proof-of-concept.
- The affected commit SHA.
- The impact (information disclosure, RCE, auth bypass, etc.).

You should expect an initial acknowledgement within five working days.

## Scope

In scope:

- The Python source under `src/`.
- The systemd unit and logrotate templates under `systemd/`, and the Scheduled Task template under `windows/`.
- The agy plugin (`plugin.json`, `skills/telegram-bridge/SKILL.md`, the `bin/agy-telegram-bridge*` wrappers) and the control entry point they call (`python -m src.control`, a shim for `src/core/control.py`).
- The installers and service scripts (`install.sh`, `install.ps1`, `stop.*`, `restart.*`).

Out of scope (report upstream):

- The Antigravity CLI (`agy`) itself.
- Telegram's API, BotFather, or the Telegram client.
- The `httpx` and `pyyaml` libraries.
- The host operating system, systemd, Windows Task Scheduler, or `uv`.

## Threat model

The bridge runs as a single-user daemon: under `systemctl --user` on Linux, or as a per-user Scheduled Task on Windows. It has access to:

- A Telegram bot token (in `config.json`, mode 0600 / owner-only ACL).
- The Antigravity CLI's OAuth credentials for the invoking user (under `~/.gemini/`).
- Whatever filesystem and shell access the invoking user has.

**Anyone listed in `allowed_user_ids` can run arbitrary commands as that user.** In the `auto` (alias `code`) and `accept-edits` modes the bridge starts `agy` with `--dangerously-skip-permissions`; only `plan` mode omits it. Since `agy` 1.5.2/1.5.24, protected paths (`.env`, `.git`, `~/.gemini`, ...) and `Ask` rules are soft-denied even in those modes, but that is a guard rail, not a sandbox.

Assumed trust boundaries:

| Trusted | Untrusted |
|---|---|
| The host OS and the local user account | Inbound Telegram messages (filtered by `allowed_user_ids` / `allowed_chat_ids`) |
| The `agy` CLI binary on `PATH` (or `AGY_BIN`) | Telegram's network path (mitigated by TLS) |
| `config.json` on disk (owner-only) | Webhook requests that fail the secret-token check |

### Out-of-band assumptions

- The user keeps `config.json` private and gitignored. The repository's `.gitignore` excludes it.
- The user does not invite the bot into untrusted Telegram groups. The default config sets `allowed_chat_ids: []` (any chat from an allowed user); operators are encouraged to set an explicit chat-id whitelist.
- Backups of `~/.antigravity/` and `~/.gemini/` are encrypted at rest by the user.

## Hardening actually applied

The systemd unit ships with:

- `PrivateTmp=true`
- `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectControlGroups`
- `LockPersonality`, `RestrictNamespaces`, `RestrictRealtime`
- `SystemCallArchitectures=native`
- `UMask=0077`

It deliberately does **not** set `NoNewPrivileges`, `RestrictSUIDSGID`, `RestrictAddressFamilies`, or a `SystemCallFilter`: the bridge exists to let an allowed user run arbitrary shell work through `agy` (package installs, `sudo`, network scanners), and those directives broke such commands in practice (for example a `SIGSYS` on `fchown`). The template explains this inline. If your use case is narrower, add them in a drop-in (`systemctl --user edit antigravity-telegram-bridge.service`).

The Windows Scheduled Task has no sandboxing equivalent; the daemon runs with the full rights of the signed-in user (but never elevated: `RunLevel=LeastPrivilege`).

The bridge:

- Defaults to deny — empty `allowed_user_ids` causes the loader to refuse to start.
- Validates that Telegram IDs are integers and rejects bools (which Python would otherwise accept as `int`), both in `config.json` and in inbound updates.
- Validates persisted session ids on load, so a tampered `state.json` cannot inject argv flags into the `agy` subprocess.
- Redacts the bot token from log records (including exception arguments, tracebacks and URL-encoded forms), from error messages, and from the `setup` self-test output.
- Suppresses `httpx`/`httpcore` INFO-level logging in both daemon and plugin-tool entry points so the bot token (which appears in URL paths) never reaches the log file.
- Bounds every `agy` turn with the chat's `/timeout` (`--print-timeout` plus a grace period); `/timeout 0` means unlimited.
- Uses a random per-process webhook secret, independent of the bot token, when webhooks are enabled.
- Keeps per-chat memory in a bridge-owned directory (`AGY_BRIDGE_MEMORY_DIR`, default `~/.antigravity/bridge/memory`) instead of inside user repositories.

## Periodic audits

A pre-publication audit was performed against commit `a12aeeb`. The findings and remediation status are documented in [`docs/security-scan.md`](docs/security-scan.md). The 2026-12-05 compatibility audit is in [`docs/agytele-update.md`](docs/agytele-update.md).

## Versioning

Security fixes will be tagged on `main` and noted in the release notes. There is no LTS branch; users are expected to track `main`.

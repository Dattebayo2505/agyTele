# Contributing

Patches and pull requests are welcome.

## Before opening a PR

1. Run the test suite. It should pass on Python 3.11, 3.12, 3.13 and 3.14, on Linux and Windows (CI runs that matrix on pushes and PRs to `main` and `develop`).

   With uv (recommended):

   ```sh
   uv venv .venv --python 3.11
   uv pip install -e ".[dev]"
   uv run --no-sync pytest -v
   ```

   With plain pip in a venv:

   ```sh
   python3 -m venv .venv
   .venv/bin/pip install -e ".[dev]"      # Windows: .venv\Scripts\pip install -e ".[dev]"
   .venv/bin/pytest -v                    # Windows: .venv\Scripts\pytest -v
   ```

   With conda / mamba:

   ```sh
   conda create -n agy-bridge python=3.11    # or: mamba create -n agy-bridge python=3.11
   conda activate agy-bridge
   pip install -e ".[dev]"
   pytest -v
   ```

   The suite runs in seconds and is the gate for CI. If you touch the plugin files, also run `agy plugin validate . --strict --json`; it must exit 0.

2. Keep new code under the existing module split (see "Code layout" in `docs/design.md`). `src/core/` is the agent-neutral bridge, `src/acp/` the protocol client, and `src/agents/` the coding agents. Core must not import `src.agents.agy` directly; it goes through `src.agents.registry`, and `tests/test_layout.py` enforces this. Each file has one job:

   | File | Responsibility |
   |---|---|
   | `core/config.py` | Parse and validate `config.json`. |
   | `core/state.py` | Atomic JSON state. |
   | `core/options.py` | Allowed values for modes, efforts, durations and conversation IDs. |
   | `core/telegram.py` | Telegram update parsing, authorization, Markdown→HTML, UTF-16 chunking, async HTTP client. |
   | `core/turn.py` | One user turn: retries, status updates, usage footer. |
   | `core/skills_gate.py` | Suppress agent-skill expansion unless asked for. |
   | `core/commands.py` / `core/strings.py` | Slash commands, inline keyboards, and en/ru strings. |
   | `core/queue.py` | FIFO turn queue and rate limiting. |
   | `core/media.py` | Telegram file download, inbox, and output-file detection. |
   | `core/okf_*.py` | Per-chat OKF memory bundles. |
   | `core/health.py` / `core/webhook.py` | Health/metrics server and webhook receiver. |
   | `core/daemon.py` | Orchestrate the long-poll / webhook loop. |
   | `core/control.py` | Plugin-tool entry point (start/stop/status/logs/setup). |
   | `core/platform_compat/` | Every OS-specific call (POSIX and Windows backends). |
   | `acp/` | ACP JSON-RPC client, permission buttons, subprocess helpers. |
   | `agents/base.py` / `agents/registry.py` | The `Agent` protocol and the installed-agent registry. |
   | `agents/agy/agent.py` | `AgyAgent`: picks the ACP or print backend and serves pickers, `/usage`, `/compact`. |
   | `agents/agy/print_runner.py` | Spawn `agy -p --output-format stream-json` and parse its events. |
   | `agents/agy/acp.py` | One agy turn over ACP. |
   | `agents/agy/{errors,sessions,usage,models,options}.py` | Failure classification, conversation DB, `agy usage`, `agy models`, argv flags. |


   If a change naturally crosses a module, that's fine — but please keep each module focused rather than growing a catch-all file.

3. Add tests alongside any behaviour change. Test files mirror the source layout: `tests/test_<module>.py`.

4. Conventional-commits style for commit subjects: `feat:`, `fix:`, `chore:`, `docs:`, `ci:`, `refactor:`, `test:`. Subjects under 72 characters.

## What's in scope for v0.x

- Telegram integration (the only IM channel).
- The `agy` subprocess wrapper (`stream-json` print mode).
- Operator-facing affordances (config, state, control tool, installers, systemd unit, Scheduled Task).
- Documentation in `docs/` and the top-level `README.md`.

## What's out of scope (for now)

- Other IM channels (Discord, Slack, Feishu, QQ). They would belong in a sibling project, not in this codebase.
- Interactive per-tool approval buttons and live thought streaming: `agy -p` cannot provide them. They are the motivation for a possible move to `agy acp` (see `docs/agytele-update.md`, Phase 2).

If you have a use case that needs any of the above, please open an issue first to discuss before submitting code.

## Reporting bugs

Open a GitHub issue at <https://github.com/Dattebayo2505/agyTele/issues> with:

- The version of Python, `uv`, and `agy --version`.
- The service status: `systemctl --user status antigravity-telegram-bridge.service` (Linux) or `Get-ScheduledTask AntigravityTelegramBridge` (Windows).
- The last ~50 lines of `~/.antigravity/bridge/logs/bridge.log` (redact your bot token if it appears, though it shouldn't).

If the issue is a security vulnerability, see [`SECURITY.md`](SECURITY.md) — please do not file a public issue.

## Code review expectations

PRs are reviewed by the maintainer. Expect:

- A request for tests if any branch of new code is uncovered.
- A request to split a PR if it bundles unrelated changes.
- A note if a change drifts from the existing module decomposition.

## License

By submitting code you agree to release it under the MIT license (see [`LICENSE`](LICENSE)).

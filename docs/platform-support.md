# Platform Support Status

What is supported, and — more importantly — what has actually been *verified*.

Last updated: 2026-08-20 (branch `feat/windows-compatibility`); status notes refreshed 2026-12-05 for `agy` 1.5.25 / v0.1.1.

## Summary

| Platform | Supported | Verified | How |
|---|---|---|---|
| Windows 10/11 | Yes | **Yes** | Full suite (182 tests) run locally on Windows 11, Python 3.11; installer and Scheduled Task exercised end to end |
| Linux (systemd `--user`) | Yes | **No — see below** | Not run on this branch |
| macOS | No | No | Out of scope |

## ⚠️ Linux is unverified on this branch

The Windows compatibility work was developed and tested on Windows only. The CI matrix in
`.github/workflows/test.yml` covers `ubuntu-latest` and `windows-latest` across Python 3.11–3.14
(on pushes and PRs to `main` and `develop`), but **it had not
been run at the time this branch was written** — the verification gate was explicitly waived
to unblock documentation work.

**Every Linux claim in this branch is reasoning from the code, not evidence from a run.**

### Changes that are literal moves (low risk)

The refactor moved all OS-specific logic behind `src/core/platform_compat/`. The POSIX backend
contains the same calls the code used before the split:

| Concern | Before | After (`_posix.py`) |
|---|---|---|
| Process group | `start_new_session=True` | same, via `spawn_kwargs()` |
| Kill tree | `os.killpg(os.getpgid(pid), SIGKILL)` | same, via `kill_process_tree()` (now `async`) |
| Zombie reaping | `os.waitpid(-1, os.WNOHANG)` | same, via `reap_children()` |
| RSS | `/proc/self/statm` | same, via `read_rss_bytes()` |
| Signals | `loop.add_signal_handler` | same, via `install_stop_handlers()` |
| Service control | `systemctl --user`, `journalctl` | same, via `service_*()` |

These are covered on Windows by `tests/test_control.py`, which exercises the POSIX backend
directly with a mocked `subprocess.run` — so the *command lines* are verified everywhere, even
though their *execution* is not.

### Changes that are genuinely new Linux behavior (real risk)

1. **The plugin tool was invoked via `uv run`.** *(Superseded 2026-12-05: the obsolete
   `antigravity-extension.json` was replaced by `plugin.json` plus a `telegram-bridge` skill whose
   `bin/agy-telegram-bridge*` wrappers prefer `.venv`'s Python and only fall back to `uv run`.)*
   At the time, `uv` moved from an install-time to a runtime `PATH` requirement;
   `src/core/control.py`'s `setup` action still reports a missing `uv`.
2. **`_fetch_updates` now races the long-poll against the stop event.** This changes shutdown
   timing on Linux too — intended as an improvement (`SIGTERM` no longer waits out a 30s
   poll), but it is new control flow on a hot path.
3. **`save_state` retries `os.replace` on `PermissionError`.** On Linux this branch should
   never be taken. Added because the failure reproduced on ~50% of Windows test runs.
4. **`_safe_chat_state` normalizes paths with `os.path.normcase`.** On Linux `normcase` is the
   identity function, so this should be a no-op — but it sits on the security-relevant path
   that keeps `chat_dir` inside `chats_root`.
5. **Filename sanitization in `save_to_inbox`.** Behavior genuinely changes on Linux: names are
   reduced to a single path segment and capped at 120 characters, so uploads land under
   different names than before. This closes a real path-traversal bug (see below).
6. **`.python-version` pins 3.11.** Affects which interpreter `uv run` selects on a developer
   machine that has several.

### Security fix included in this branch

`save_to_inbox` took `file_name` straight from Telegram and prefixed it with `{ts}_`. That
prefix forms a literal directory segment which absorbs exactly one `..`, so `../../evil`
resolves back into the inbox and looks safe. It is not: `../../../evil` escapes into the chat
working directory and a fourth level climbs above it. Verified against the unfixed code — 7 of
8 hostile inputs escaped, including `/etc/passwd` and `C:\Windows\System32\evil.txt`.

**This affected Linux equally.** It is fixed here, but the fix is unverified on Linux like
everything else on this branch.

### How to close the gap

```bash
git push -u origin feat/windows-compatibility
gh run list --branch feat/windows-compatibility --limit 1
```

All six matrix jobs (2 OSes × 3 Python versions) must pass. Until then, treat Linux as
**expected to work but unproven**, and do not merge to `main` on the strength of the Windows
run alone.

## Known platform gaps

Design limitations, not bugs — recorded so they are not rediscovered:

| Gap | Platform | Detail |
|---|---|---|
| No graceful stop | Windows | `Stop-ScheduledTask` / `schtasks /End` / `stop.ps1` terminate the process outright; `delete_webhook()` and the health-server close do not run. Use `stop.ps1`, which also kills the real interpreter behind uv's `.venv` launcher stub. |
| No sandboxing | Windows | The systemd hardening directives have no Scheduled Task equivalent. The daemon — and therefore `agy --dangerously-skip-permissions` — runs with the full privileges of the signed-in user. |
| Stops at sign-out | Windows | The task uses an interactive token by design. Use a Linux host for unattended operation. |
| No "Open on laptop" | Linux, macOS | The Sessions screen's 💻 button needs `platform_compat.spawn_terminal`, which only Windows implements (Windows Terminal, else a `cmd` console). The button is hidden elsewhere. |
| Claude launcher unverified | Linux | List, start, stop and the phone link call the same `claude` CLI commands and are expected to work, but `claude --bg` has only been run on Windows 11 (Claude Code 2.1.339). |
| OOM-gate inert | macOS | `read_rss_bytes()` returns 0 without `/proc`, so `memory_healthy()` is always true. One reason macOS is out of scope rather than claimed. |

## Keeping the two platforms in step

`src/core/platform_compat/` holds two sibling backends, `_posix.py` and `_windows.py`. Nothing
outside that package branches on the operating system:

```sh
grep -rn "sys.platform" src/    # hits only inside src/core/platform_compat/
```

`tests/test_platform_compat.py` asserts both backends expose identical public names with
matching signatures and matching async-ness. **Adding a function to one backend without the
other turns CI red.** That contract, plus the two-OS CI matrix, is what lets Linux and Windows
be maintained separately without either silently regressing the other.

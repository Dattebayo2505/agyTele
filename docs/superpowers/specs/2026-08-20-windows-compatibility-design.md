# Windows Compatibility — Design

**Date:** 2026-08-20
**Status:** Approved, pending implementation plan
**Scope:** Make the bridge run and be supervised on Windows without regressing Linux.

---

## 1. Goal & Constraints

Run the Antigravity Telegram bridge on Windows 10/11 as a first-class target, while Linux
remains fully supported and actively maintained by a separate contributor.

**Constraints that shape every decision below:**

| Constraint | Consequence |
|---|---|
| A separate maintainer works the Linux side concurrently | OS-specific code must be physically separated so Linux edits cannot regress Windows, and vice versa. No shared file contains both platforms' logic. |
| Windows must be first-class | CI runs the full suite on `windows-latest`; the suite stays green on both OSes. |
| No admin rights on Windows | Supervision uses a per-user Scheduled Task, not a Windows Service. |
| Keep the dependency footprint | No new runtime dependencies. Windows primitives use `ctypes` and shipped-with-Windows executables. |

### Measured Baseline

Full suite on Windows before any change: **9 failed, 123 passed**.

| Cause | Count | Location |
|---|---|---|
| `os.WNOHANG` / `os.waitpid(-1, ...)` absent on Windows | 6 | `src/agy_runner.py:28` |
| Tests concatenate raw Windows paths into JSON string literals (`\` is an invalid escape) | 3 | `tests/test_state.py` |

Hard Linux dependencies that do **not** surface as test failures (silent breakage):

- `src/agy_runner.py` — `start_new_session=True`, `os.killpg(os.getpgid(...), SIGKILL)` at three sites
- `src/health.py:19`, `src/okf_memory.py:111` — `/proc/self/statm` + `os.sysconf("SC_PAGE_SIZE")`
- `src/daemon.py:370` — `loop.add_signal_handler` (raises `NotImplementedError` on the Windows proactor loop)
- `src/control.py` — `systemctl --user` / `journalctl`
- `install.sh`, `systemd/*`, `antigravity-extension.json`, `.github/workflows/test.yml`

`agy.exe` is confirmed present on Windows PATH, so this targets a real deployment.

---

## 2. Structure — Split Backends Behind a Contract

```
src/platform_compat/__init__.py   facade: neutral API + backend selection
src/platform_compat/_posix.py     Linux/macOS  <- the Linux maintainer's file
src/platform_compat/_windows.py   Windows      <- never touched by Linux work
```

Each backend owns *everything* OS-specific for its platform: process spawn/kill, RSS
measurement, signal handling, and service control. `__init__.py` selects the backend once at
import and re-exports the neutral API; it contains the contract docstring and no OS logic.

Rejected alternatives:

- **Inline `sys.platform` branches** — scatters ~8 branches across 6 files. A Linux
  contributor editing `agy_runner.py` is editing Windows code by accident. Directly violates
  the concurrent-maintenance constraint.
- **One combined `platform_compat.py`** — both platforms in one file means merge conflicts
  between the two workstreams and no physical isolation.

**Acceptance:** `grep -rn "sys.platform" src/` returns hits only inside `src/platform_compat/`.

### The Contract Test

`tests/test_platform_compat.py` asserts `_posix` and `_windows` export identical public names
with matching signatures (via `inspect.signature`). Adding a function to `_posix.py` turns CI
red until `_windows.py` matches. This, plus the `windows-latest` CI job, is the mechanism that
keeps the two halves honest without either maintainer watching the other.

### Facade API

| Function | POSIX | Windows |
|---|---|---|
| `spawn_kwargs() -> dict` | `{"start_new_session": True}` | `{"creationflags": CREATE_NEW_PROCESS_GROUP}` |
| `async kill_process_tree(proc) -> None` | `os.killpg(os.getpgid(pid), SIGKILL)` | `taskkill /F /T /PID <pid>` |
| `reap_children() -> None` | `waitpid(-1, WNOHANG)` loop | no-op (Windows has no zombies) |
| `read_rss_bytes() -> int` | `/proc/self/statm` x `SC_PAGE_SIZE` | `psapi.GetProcessMemoryInfo` -> `WorkingSetSize` |
| `install_stop_handlers(loop, cb) -> None` | `loop.add_signal_handler(SIGTERM, SIGINT)` | `signal.signal(SIGINT, SIGBREAK)` -> `call_soon_threadsafe(cb)` |
| `service_start/stop/status() -> tuple[bool, str]` | `systemctl --user ...` | `schtasks /Run /End /Query` |
| `service_logs(lines) -> tuple[bool, str]` | log file, else `journalctl` | log file only |

---

## 3. Process Spawn & Kill — `src/agy_runner.py`

Three `killpg` sites (timeout, user-stop, `asyncio.TimeoutError`) collapse to
`await compat.kill_process_tree(process)`. `_reap_zombies()` becomes `compat.reap_children()`.
The spawn call takes `**compat.spawn_kwargs()` in place of `start_new_session=True`.

`kill_process_tree` is **async**. All three call sites are already inside async functions, and
`taskkill` costs ~50ms that must not stall the event loop. The POSIX implementation is declared
async but awaits nothing.

`taskkill` is invoked with `CREATE_NO_WINDOW` so no console flashes on a headless Scheduled Task.

`/T` kills the whole tree — `agy` spawns its own children, and orphaning them on every
timeout is the exact failure the original `killpg` was written to avoid.

**This section alone fixes the 6 failing tests.**

---

## 4. RSS / OOM-Gate — `src/health.py`, `src/okf_memory.py`

Both call `compat.read_rss_bytes()`. `okf_memory.py:111-113` currently carries a duplicate
copy of the `/proc/self/statm` read; it collapses onto the same facade call.

Windows uses `ctypes` against `psapi`/`kernel32`: `GetProcessMemoryInfo` on
`GetCurrentProcess()`, reading `WorkingSetSize` from `PROCESS_MEMORY_COUNTERS`. No new
dependency; `psutil` was considered and rejected to preserve the httpx+pyyaml-only footprint.

**Why this matters:** today on Windows the `/proc` read returns 0, so `memory_healthy()` is
unconditionally `True` and the self-restart gate is silently dead. The 768 MiB OOM-gate that
the Linux deployment relies on does not exist on Windows until this lands.

---

## 5. Signals — `src/daemon.py`

`loop.add_signal_handler` raises `NotImplementedError` on the Windows proactor loop, so the
daemon cannot currently start. Replaced with `compat.install_stop_handlers(loop, stop.set)`.

Windows registers `signal.signal` for `SIGINT` and `SIGBREAK`, dispatching through
`loop.call_soon_threadsafe(cb)` because handlers run on the main thread outside the loop.

**Follow-on (in scope):** the main loop only checks `stop_event` between long-polls, so Ctrl+C
can appear to hang for up to 35s. `_fetch_updates` will be raced against the stop event so
shutdown is prompt. This improves Linux shutdown latency too.

---

## 6. Service Control — `src/control.py`

`systemctl --user` / `journalctl` move into `_posix.py`. `_windows.py` implements
`schtasks /Run`, `/End`, and `/Query /FO LIST /V`. `control.py` becomes a thin JSON entry
point delegating to `compat.service_*`, with its existing log-file branch (which already works
on both OSes) retained.

`_action_setup` gains a `uv --version` check (see §8).

**Known limitation, documented not hidden:** `schtasks /End` terminates the process outright,
so the `finally` block's `delete_webhook()` and health-server close do not run. Linux's
`SIGTERM` path is unaffected. Recorded in `docs/operations.md`, not silently absorbed.

---

## 7. Install & Supervision

### `install.ps1` (new)

Mirrors `install.sh`, adapted:

1. Create `~\.antigravity\bridge\{logs,runtime,chats}`.
2. Verify `uv` present; create venv; `uv pip install -e .`.
3. Warn if `agy.exe` not on PATH or `~\.gemini\antigravity-cli` missing.
4. Register the Scheduled Task from `windows/antigravity-telegram-bridge.task.xml`, rendered
   with the resolved paths and registered via `Register-ScheduledTask -Xml`: at-logon trigger,
   restart-on-failure, current user, **no admin**. The XML template mirrors the role
   `systemd/antigravity-telegram-bridge.service.template` plays on Linux.
5. Lock `config.json` with `icacls` (the `chmod 600` equivalent).
6. Print next steps.

Idempotent, matching `install.sh`'s contract.

### `install.sh` (one-line guard)

Refuse to run on non-Linux with a pointer to `install.ps1`. Only change to this file.

### Runtime Directories

Stay at `~/.antigravity/bridge` on both OSes. `Path.home()` resolves correctly on Windows, and
a `%LOCALAPPDATA%` split would force a migration for no gain.

### Logging & Rotation

There is no logrotate on Windows, and a Scheduled Task cannot reproduce systemd's
`StandardOutput=append:`. The daemon attaches a `logging.handlers.RotatingFileHandler`
**only when `AGY_BRIDGE_LOG_FILE` is set**. Opt-in via env var means systemd's existing
redirect path is untouched — the Linux deployment never sets the variable and never changes
behavior. `install.ps1` sets it in the Scheduled Task definition.

---

## 8. `antigravity-extension.json`

Current `command` is `[".venv/bin/python", "-m", "src.control"]`, which is
`.venv/Scripts/python.exe` on Windows.

**Measured on Windows 11 / Python 3.11:**

```
subprocess.run(['.venv\bin\python.exe', ...])  -> rc=0   sys.prefix = ...\.venv
subprocess.run(['.venv\bin\python',     ...])  -> rc=0   (CreateProcess appends .exe)
subprocess.run(['.venv/bin/python.exe', ...])  -> WinError 2
```

A `.venv\bin` -> `.venv\Scripts` directory junction resolves correctly (including venv
`sys.prefix`), but **relative paths with forward slashes do not survive `CreateProcess`**. So
any `.venv/bin/...` scheme requires per-OS separators — per-OS manifests by another name.

**Decision: one manifest.**

```json
"command": ["uv", "run", "--no-sync", "--project", ".", "python", "-m", "src.control"]
```

- No venv path in the manifest at all, so `bin`-vs-`Scripts` and the separator problem vanish.
- `uv` is already a hard install-time requirement on both platforms (`install.sh` exits 3 without it).
- `--no-sync` prevents environment mutation; `--project .` removes the cwd assumption.

**Rejected: a second `antigravity-extension.windows.json`.** agy discovers the manifest by
fixed filename, so a Windows twin must be *copied over* the tracked file at install time —
producing a permanently dirty working tree on Windows and a merge conflict on every `git pull`
upgrade, and placing a Windows artifact in the Linux maintainer's path.

**Risk & mitigation:** `uv` must be on PATH wherever agy invokes the tool. `_action_setup`
gains a `uv --version` check so the existing pre-flight self-test reports it clearly instead of
failing opaquely. This is the only change that alters existing Linux behavior and is flagged
for the Linux maintainer's review.

---

## 9. Cross-Platform Hardening

These fix latent bugs on **both** platforms; they are in scope because each sits in a function
already being modified.

| Issue | Sites | Fix |
|---|---|---|
| `read_text()`/`write_text()` without encoding are locale-dependent. `control.py:41` reads `bridge.log`, which contains non-ASCII text — mojibake on Windows **today**. | `config.py:45,56`, `control.py:41`, `state.py:114,142` | Explicit `encoding="utf-8"` |
| `_safe_chat_state` compares paths case- and separator-sensitively; drive-letter or case differences silently drop valid chats | `state.py:82` | `os.path.normcase` before `relative_to` |
| `os.replace` can raise `PermissionError` under AV/indexer locks, on a hot path | `state.py:143` | Bounded retry, then raise |
| **Path traversal:** `file_name` comes straight from Telegram and is only prefixed with `{ts}_`. Affects Linux too. Windows additionally needs illegal-char and reserved-name (`CON`, `NUL`, `COM1`…) handling. | `media.py` `save_to_inbox` | Sanitize filename: strip separators and `..`, reject reserved names, strip trailing dots/spaces |

**Correction (found during implementation).** An earlier draft of this spec said `../../evil`
escapes the inbox. It does not: the `{ts}_` prefix forms a literal directory segment that
absorbs exactly one `..`, so `../../evil` resolves back to the inbox itself. The bug is real
but needs one more level — `../../../evil` escapes into the chat working directory, and
`../../../../evil` climbs above it. Verified against the unfixed code: 7 of 8 hostile inputs
escaped, including `/etc/passwd` and `C:\Windows\System32\evil.txt`.

This matters beyond pedantry: the first test written for this used `../../evil` and **passed
against vulnerable code**, which would have shipped the bug with a green test standing over
it.

The traversal fix was found while reading `save_to_inbox` for the Windows reserved-name work.
It is flagged explicitly rather than absorbed silently; it can be split into its own change if
preferred.

### Line Endings — `.gitattributes` (new)

The moment Windows contributors exist, git's `core.autocrlf` will rewrite checked-out files.
A shell script committed with CRLF fails on Linux with
`bad interpreter: /bin/bash^M` — a direct violation of the no-Linux-regression constraint,
and one that would surface as a confusing CI failure rather than an obvious mistake.

`.gitattributes` pins line endings by file type:

| Pattern | Setting | Why |
|---|---|---|
| `* text=auto` | normalize in the repo | Sane default for text files |
| `*.sh`, `install.sh` | `text eol=lf` | Must stay LF or Linux cannot execute them |
| `*.service.template`, `*.logrotate` | `text eol=lf` | Consumed by Linux tooling |
| `*.ps1`, `*.bat`, `*.cmd` | `text eol=crlf` | Safest for Windows shells |
| `*.py`, `*.json`, `*.md`, `*.yml` | `text eol=lf` | Consistent across platforms |

Without this file, the split-backend isolation of §2 still holds for *code*, but the build and
install scripts remain a shared surface where a Windows checkout can silently break Linux.

---

## 10. Tests & CI

- **`tests/test_state.py`** — build JSON with `json.dumps` instead of string concatenation.
  Correct on both OSes; fixes the 3 path-escaping failures.
- **`tests/test_agy_runner.py`** — replace the `#!/bin/sh` fake-`agy` fixture with a `.py`
  stub plus a thin `.cmd` (Windows) / `sh` (POSIX) wrapper, so `run_agy`'s `agy_path: str`
  signature is untouched.
- **`tests/test_platform_compat.py`** (new) — the §2 contract test, plus behavior tests for the
  current platform.
- `skipif` is used only where behavior is genuinely OS-bound, never to paper over a portability bug.
- **CI:** matrix becomes `os: [ubuntu-latest, windows-latest]` x `python: [3.11, 3.12, 3.13]`.
  The `.venv/bin/pytest -v` step becomes `uv run pytest -v` (cross-platform).

**Definition of done:** the full suite is green on both OSes — all 132 existing tests (the 123
currently passing on Windows plus the 9 currently failing) and the new
`test_platform_compat.py` cases, with zero Windows-motivated `skipif` on tests that pass on Linux.

---

## 11. Documentation

`docs/operations.md` is the committed, restructured runbook. Windows content threads into its
**existing** sections rather than being appended:

- **Prerequisites** — Windows rows beside the Linux ones
- **Installation** — `install.ps1` beside `install.sh`
- **Service Management** — a `schtasks` cheat-sheet beside the systemd one, plus the §6
  `schtasks /End` graceful-shutdown caveat
- **Log Rotation** — the `RotatingFileHandler` path
- **Troubleshooting** — Windows rows in the failure-mode table
- **Systemd Hardening** — stays Linux-only, with an explicit note that the Scheduled Task has
  no equivalent sandboxing (an honest capability gap, not an omission)

`README.md` gets Linux and Windows setup sections. Per the user's standing instruction, both
platforms also document non-uv install paths — a plain `pip`-in-a-venv route and a
`conda`/`mamba` route — alongside uv as the recommended path. The docs are currently uv-only.

`docs/deployment.md` gets the Scheduled Task walkthrough.

---

## 12. Out of Scope

- macOS. The facade makes it addable (`_posix.py` covers it except `/proc`), but it is not
  targeted, tested, or claimed.
- Replacing the Scheduled Task with a true Windows Service (rejected: needs admin, bundles a
  third-party supervisor, complicates agy's user-profile OAuth token).
- Sandboxing parity for Windows. The systemd hardening directives have no Scheduled Task
  equivalent; this is documented as a known gap, not solved.
- Graceful shutdown on `schtasks /End` (§6).

---

## 13. File Manifest

**New**

```
src/platform_compat/__init__.py
src/platform_compat/_posix.py
src/platform_compat/_windows.py
install.ps1
windows/antigravity-telegram-bridge.task.xml
tests/test_platform_compat.py
.gitattributes
```

**Modified**

```
src/agy_runner.py          spawn/kill/reap via facade
src/health.py              read_rss_bytes via facade
src/okf_memory.py          read_rss_bytes via facade (removes duplicate /proc read)
src/daemon.py              install_stop_handlers; stop-event race; RotatingFileHandler
src/control.py             service_* via facade; uv --version check
src/config.py              explicit utf-8
src/state.py               explicit utf-8; normcase; os.replace retry
src/media.py               filename sanitization
antigravity-extension.json uv run command
install.sh                 non-Linux guard
.github/workflows/test.yml OS matrix
tests/test_state.py        json.dumps
tests/test_agy_runner.py   cross-platform fake-agy fixture
README.md                  Windows setup; non-uv install paths
docs/operations.md         Windows threaded into existing sections
docs/deployment.md         Scheduled Task walkthrough
```

`pyproject.toml` needs **no** change: hatchling's editable install places the repo root on
`sys.path` (verified — `src._probe_pkg` imported cleanly with `packages = ["src"]` unmodified),
so `src.platform_compat` resolves as an ordinary subpackage.

**Untouched:** `src/telegram.py`, `src/turn.py`, `src/commands.py`, `src/queue.py`,
`src/webhook.py`, `src/models.py`, `src/okf_exporter.py`, `src/okf_validator.py`,
`systemd/*` (Linux deployment artifacts stay exactly as they are).

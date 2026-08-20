# Windows Compatibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Antigravity Telegram bridge run and be supervised on Windows 10/11 as a first-class target, without regressing Linux.

**Architecture:** All OS-specific logic moves into `src/platform_compat/`, a package with two sibling backends (`_posix.py`, `_windows.py`) selected at import by a thin facade. A signature-contract test forces both backends to stay in lockstep, so a Linux maintainer editing `_posix.py` gets a red build the moment the two drift. Everything outside that package becomes platform-free.

**Tech Stack:** Python 3.11+, asyncio, `ctypes` (Windows RSS), `taskkill`/`schtasks` (shipped with Windows), pytest, uv, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-08-20-windows-compatibility-design.md`

## Global Constraints

- **Never regress Linux.** No task may change Linux runtime behavior except Task 11 (`antigravity-extension.json`), which is called out explicitly in the spec as the single intentional exception.
- **No new runtime dependencies.** Windows primitives use `ctypes` and executables shipped with Windows. `psutil` was considered and rejected.
- **Both backend modules must import cleanly on both platforms.** The contract test imports `_posix` on Windows and `_windows` on Linux. Therefore: no `os.sysconf`, no `ctypes.wintypes`, no `signal.SIGBREAK` at module top level — resolve all of those *inside* functions or via `getattr(signal, "SIGBREAK", None)`.
- **Python floor:** `>=3.11`. CI matrix: `3.11`, `3.12`, `3.13`.
- **Runtime dirs stay at `~/.antigravity/bridge`** on both OSes. No `%LOCALAPPDATA%` split.
- **Service/task name:** systemd unit `antigravity-telegram-bridge.service`; Windows Scheduled Task `AntigravityTelegramBridge`.
- **Memory limit:** 768 MiB (`805_306_368` bytes), unchanged.
- **Baseline to beat:** Windows starts at `9 failed, 123 passed`. Done means green on both OSes.

### Executor environment note

You can only run tests on **one** OS locally (Windows, for this branch). Linux verification comes from CI (Task 12). Do not claim cross-platform success from a local run alone — say which OS you verified on.

On Windows, pytest's temp-dir cleanup can raise `PermissionError` on the `pytest-current` symlink at session end, which flips the exit code even when every test passed. Run the suite with a repo-local temp root:

```powershell
$env:PYTEST_DEBUG_TEMPROOT = "$PWD\.pytest_tmp"
.venv\Scripts\python.exe -m pytest -q
```

`.pytest_tmp` and `.pytest_cache` are already in `.gitignore`.

---

### Task 1: Line-ending policy

Must land first: every file created by later tasks inherits these rules. Without it, a Windows checkout rewrites `install.sh` to CRLF and Linux fails with `bad interpreter: /bin/bash^M`.

**Files:**
- Create: `.gitattributes`

**Interfaces:**
- Consumes: nothing
- Produces: nothing at the code level. Guarantees `*.sh`, `*.service.template`, `*.logrotate` stay LF in every working copy.

- [ ] **Step 1: Create `.gitattributes`**

```gitattributes
# Normalize text files in the repository.
* text=auto

# Linux consumes these directly — CRLF makes them unrunnable
# (`bad interpreter: /bin/bash^M`).
*.sh                text eol=lf
install.sh          text eol=lf
*.service.template  text eol=lf
*.logrotate         text eol=lf

# Windows shells are happiest with CRLF.
*.ps1  text eol=crlf
*.bat  text eol=crlf
*.cmd  text eol=crlf

# Keep source and config identical across platforms.
*.py    text eol=lf
*.json  text eol=lf
*.md    text eol=lf
*.yml   text eol=lf
*.yaml  text eol=lf
*.toml  text eol=lf
*.xml   text eol=lf

# Binary — never touch.
*.png binary
*.jpg binary
*.gif binary
```

- [ ] **Step 2: Verify the existing shell script is LF and stays LF**

```powershell
git check-attr eol -- install.sh
```
Expected: `install.sh: eol: lf`

- [ ] **Step 3: Confirm no working-tree churn**

```powershell
git add --renormalize .
git status --short
```
Expected: no modified files (the repo is already LF-normalized). If any file *is* listed, inspect it before committing — a rewrite here is a real change, not a formality.

- [ ] **Step 4: Commit**

```bash
git add .gitattributes
git commit -m "chore: pin line endings so Windows checkouts cannot break Linux scripts"
```

---

### Task 2: `platform_compat` package — process primitives + contract test

**Files:**
- Create: `src/platform_compat/__init__.py`
- Create: `src/platform_compat/_posix.py`
- Create: `src/platform_compat/_windows.py`
- Test: `tests/test_platform_compat.py`

**Interfaces:**
- Consumes: nothing
- Produces:
  - `spawn_kwargs() -> dict[str, object]`
  - `async kill_process_tree(process: object) -> None` — `process` is an `asyncio.subprocess.Process`; only `.pid` and `.kill()` are used
  - `reap_children() -> None`

No `pyproject.toml` change is needed — the editable install puts the repo root on `sys.path`, so `src.platform_compat` resolves as an ordinary subpackage.

- [ ] **Step 1: Write the failing contract test**

Create `tests/test_platform_compat.py`:

```python
"""Contract tests for src.platform_compat.

The two backends must stay in lockstep. A function added to _posix.py
turns this file red until _windows.py matches, which is what stops
concurrent Linux work from silently regressing Windows.

Both backends must import on BOTH platforms, so neither may touch
platform-only APIs at module scope.
"""
from __future__ import annotations

import importlib
import inspect

import pytest

PUBLIC_API = [
    "spawn_kwargs",
    "kill_process_tree",
    "reap_children",
]


def _backend(name: str):
    return importlib.import_module(f"src.platform_compat.{name}")


def test_both_backends_import_on_this_platform() -> None:
    """Neither backend may use platform-only APIs at module scope."""
    assert _backend("_posix") is not None
    assert _backend("_windows") is not None


@pytest.mark.parametrize("fname", PUBLIC_API)
def test_backends_expose_identical_signatures(fname: str) -> None:
    posix_fn = getattr(_backend("_posix"), fname)
    win_fn = getattr(_backend("_windows"), fname)
    assert inspect.signature(posix_fn) == inspect.signature(win_fn), (
        f"{fname} signature drifted between backends"
    )
    assert inspect.iscoroutinefunction(posix_fn) == inspect.iscoroutinefunction(win_fn), (
        f"{fname} async-ness drifted between backends"
    )


@pytest.mark.parametrize("fname", PUBLIC_API)
def test_facade_reexports_public_api(fname: str) -> None:
    import src.platform_compat as compat

    assert hasattr(compat, fname), f"facade does not re-export {fname}"


def test_spawn_kwargs_is_a_dict() -> None:
    import src.platform_compat as compat

    assert isinstance(compat.spawn_kwargs(), dict)


def test_reap_children_is_safe_to_call() -> None:
    import src.platform_compat as compat

    compat.reap_children()  # must never raise
```

- [ ] **Step 2: Run it to verify it fails**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_platform_compat.py -v
```
Expected: FAIL — `ModuleNotFoundError: No module named 'src.platform_compat'`

- [ ] **Step 3: Write the POSIX backend**

Create `src/platform_compat/_posix.py`:

```python
"""POSIX (Linux/macOS) platform primitives.

Every function here must also be importable on Windows — the contract
test loads this module on both platforms. Keep platform-only calls
inside function bodies, never at module scope.
"""
from __future__ import annotations

import os
import signal


def spawn_kwargs() -> dict[str, object]:
    """Extra kwargs for create_subprocess_exec so agy gets its own group."""
    return {"start_new_session": True}


async def kill_process_tree(process: object) -> None:
    """Kill the child and every process it spawned."""
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError, AttributeError):
        pass


def reap_children() -> None:
    """Reap defunct children left by prior subprocess invocations."""
    try:
        while True:
            pid, _status = os.waitpid(-1, os.WNOHANG)
            if pid == 0:
                break
    except (ChildProcessError, OSError, AttributeError):
        pass
```

- [ ] **Step 4: Write the Windows backend**

Create `src/platform_compat/_windows.py`:

```python
"""Windows platform primitives.

Every function here must also be importable on Linux — the contract
test loads this module on both platforms. Keep platform-only calls
inside function bodies, never at module scope.
"""
from __future__ import annotations

import asyncio

# subprocess.CREATE_NEW_PROCESS_GROUP / CREATE_NO_WINDOW are Windows-only
# attributes, so the literals are inlined rather than imported at module
# scope (this module must import on Linux too).
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000


def spawn_kwargs() -> dict[str, object]:
    """Extra kwargs for create_subprocess_exec so agy gets its own group."""
    return {"creationflags": _CREATE_NEW_PROCESS_GROUP}


async def kill_process_tree(process: object) -> None:
    """Kill the child and every process it spawned.

    Windows has no process groups in the POSIX sense, so this shells out
    to taskkill /T, which walks the tree. agy spawns its own children and
    orphaning them on every timeout is exactly what the POSIX killpg call
    was written to avoid.
    """
    try:
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/F", "/T", "/PID", str(process.pid),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
        await asyncio.wait_for(killer.wait(), timeout=10)
    except Exception:
        # taskkill unavailable or timed out — at least kill the direct child.
        try:
            process.kill()
        except Exception:
            pass


def reap_children() -> None:
    """No-op: Windows has no zombie processes to reap."""
    return None
```

- [ ] **Step 5: Write the facade**

Create `src/platform_compat/__init__.py`:

```python
"""Platform abstraction seam.

All OS-specific behavior lives in exactly one of two sibling backends:

    _posix.py    Linux/macOS
    _windows.py  Windows

Neither backend imports the other, and nothing outside this package
branches on the platform. `grep -rn "sys.platform" src/` should return
hits only inside this package.

Both backends must import cleanly on both platforms — the contract test
in tests/test_platform_compat.py loads both regardless of host OS, and
that is what keeps them from drifting apart while each is maintained
separately.
"""
from __future__ import annotations

import sys

if sys.platform == "win32":
    from . import _windows as _backend
else:
    from . import _posix as _backend

spawn_kwargs = _backend.spawn_kwargs
kill_process_tree = _backend.kill_process_tree
reap_children = _backend.reap_children

__all__ = [
    "spawn_kwargs",
    "kill_process_tree",
    "reap_children",
]
```

- [ ] **Step 6: Run the contract test to verify it passes**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_platform_compat.py -v
```
Expected: PASS, all cases.

- [ ] **Step 7: Verify the seam actually holds**

```powershell
Select-String -Path src\*.py -Pattern "sys\.platform"
```
Expected: no matches (the only hits live inside `src/platform_compat/`, which this glob does not cover).

- [ ] **Step 8: Commit**

```bash
git add src/platform_compat tests/test_platform_compat.py
git commit -m "feat: add platform_compat seam with process primitives and contract test"
```

---

### Task 3: Wire `agy_runner` to the facade

This is the task that turns 6 red tests green.

**Files:**
- Modify: `src/agy_runner.py` (lines 23-32, 108-119, 163-167, 177-181, 195-199)
- Modify: `tests/test_agy_runner.py` (fixtures at lines 12-25, 43-46, 60-73, 99-112, 128-132)

**Interfaces:**
- Consumes: `spawn_kwargs()`, `kill_process_tree(process)`, `reap_children()` from Task 2
- Produces: no new public API. `run_agy`'s signature is unchanged — `agy_path` stays a `str`.

- [ ] **Step 1: Replace the POSIX-only test fixtures with cross-platform stubs**

In `tests/test_agy_runner.py`, replace the `fake_agy` fixture and every inline `#!/bin/sh` script with a shared helper. Put this near the top, after the imports:

```python
"""Tests for src.agy_runner — subprocess spawn and argv construction."""
from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from src.agy_runner import AgyResult, run_agy


def make_stub(tmp_path: Path, name: str, body: str) -> Path:
    """Create an executable `agy` stand-in that runs `body` as Python.

    run_agy takes a single argv[0] string, so the Python script is wrapped
    in a launcher the OS can execute directly: a .cmd on Windows, a chmod
    +x shell script elsewhere.
    """
    script = tmp_path / f"{name}_impl.py"
    script.write_text(body, encoding="utf-8")

    if sys.platform == "win32":
        launcher = tmp_path / f"{name}.cmd"
        launcher.write_text(
            f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n',
            encoding="utf-8",
        )
    else:
        launcher = tmp_path / name
        launcher.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
    return launcher


@pytest.fixture
def fake_agy(tmp_path: Path) -> Path:
    """An agy stand-in that echoes a plain-text reply."""
    return make_stub(tmp_path, "agy", "print('fake reply')\n")
```

The old stubs ran `cat > /dev/null` to drain stdin. `run_agy` never writes to the child's stdin, so the drain is unnecessary — and reading stdin under pytest risks a hang. The replacements deliberately do not read stdin.

- [ ] **Step 2: Replace the three inline scripts in the test bodies**

`test_run_agy_surfaces_nonzero_exit` — replace the `script.write_text(...)`/`script.chmod(...)` pair with:

```python
    script = make_stub(
        tmp_path,
        "agy-fail",
        "import sys\nprint('boom', file=sys.stderr)\nsys.exit(1)\n",
    )
```

`test_run_agy_builds_argv` and `test_run_agy_uses_new_project_for_fresh_session` — both record argv. Replace each `script.write_text(...)`/`script.chmod(...)` pair with:

```python
    script = make_stub(
        tmp_path,
        "agy-record",
        "import sys\n"
        f"open(r'{captured}', 'w', encoding='utf-8')"
        ".write('\\n'.join(sys.argv[1:]))\n"
        "print('ok')\n",
    )
```

`test_run_agy_returns_timeout_result` — replace its two lines with:

```python
    script = make_stub(tmp_path, "agy-hang", "import time\ntime.sleep(5)\n")
```

- [ ] **Step 3: Run the tests to verify they still fail — for the right reason**

```powershell
$env:PYTEST_DEBUG_TEMPROOT = "$PWD\.pytest_tmp"
.venv\Scripts\python.exe -m pytest tests/test_agy_runner.py -v
```
Expected on Windows: still FAIL, now with `AttributeError: module 'os' has no attribute 'WNOHANG'` for the 6 subprocess-spawning tests. The failure has moved from the fixture to the source — that is the signal to proceed.

- [ ] **Step 4: Wire `agy_runner.py` to the facade**

Replace the imports and `_reap_zombies` (lines 10-32) — drop `import signal`, which becomes unused:

```python
from __future__ import annotations

import asyncio
import gc
import os
import subprocess
from dataclasses import dataclass

from src import platform_compat as compat

# Safety cap on stdout capture — prevents unbounded memory growth from
# runaway agy output. 1MB is generous (typical replies are 1–5KB).
_STDOUT_CAP_BYTES = 524_288  # 512 KiB
```

Delete the `_reap_zombies` function entirely and change its call site in `run_agy` from `_reap_zombies()` to:

```python
    compat.reap_children()
```

Replace `start_new_session=True,` in the `create_subprocess_exec` call with:

```python
            **compat.spawn_kwargs(),
```

Replace all three kill sites. Each currently reads:

```python
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                except OSError:
                    pass
```

with (matching each site's indentation):

```python
                await compat.kill_process_tree(process)
```

`kill_process_tree` swallows its own errors, so the `try`/`except OSError` wrapper goes away with it.

- [ ] **Step 5: Run the tests to verify they pass**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_agy_runner.py -v
```
Expected: PASS, all 8 tests.

- [ ] **Step 6: Run the full suite and confirm the baseline improved**

```powershell
.venv\Scripts\python.exe -m pytest -q
```
Expected: `3 failed, 130 passed` — the 6 `WNOHANG` failures are gone; the 3 `test_state.py` path-escaping failures remain (Task 7).

- [ ] **Step 7: Commit**

```bash
git add src/agy_runner.py tests/test_agy_runner.py
git commit -m "fix: spawn and kill agy through the platform seam"
```

---

### Task 4: RSS measurement and the OOM-gate

On Windows today the `/proc` read returns 0, so `memory_healthy()` is unconditionally `True` and the 768 MiB self-restart gate does not exist. This makes it real.

**Files:**
- Modify: `src/platform_compat/_posix.py`
- Modify: `src/platform_compat/_windows.py`
- Modify: `src/platform_compat/__init__.py`
- Modify: `src/health.py:19` (`_RSS_PATH`), `src/health.py:39-49` (`_read_rss_bytes`)
- Modify: `src/okf_memory.py:109-115`
- Modify: `tests/test_platform_compat.py`
- Test: `tests/test_health.py`

**Interfaces:**
- Consumes: the Task 2 facade
- Produces: `read_rss_bytes() -> int` — resident memory in bytes, `0` when unavailable. Never raises.

- [ ] **Step 1: Extend the contract test and add a behavior test**

In `tests/test_platform_compat.py`, add `"read_rss_bytes"` to `PUBLIC_API`:

```python
PUBLIC_API = [
    "spawn_kwargs",
    "kill_process_tree",
    "reap_children",
    "read_rss_bytes",
]
```

and append:

```python
def test_read_rss_bytes_returns_plausible_value() -> None:
    """A live Python process holds at least 1 MiB resident."""
    import src.platform_compat as compat

    rss = compat.read_rss_bytes()
    assert isinstance(rss, int)
    assert rss > 1_048_576, f"implausible RSS: {rss}"
```

Add to `tests/test_health.py`:

```python
def test_memory_healthy_is_a_real_check() -> None:
    """Guards the Windows regression where RSS read 0 and the gate was dead."""
    from src import health

    assert health._read_rss_bytes() > 1_048_576
    assert health.memory_healthy() is True
```

- [ ] **Step 2: Run to verify they fail**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_platform_compat.py tests/test_health.py -v
```
Expected: FAIL — `AttributeError: module ... has no attribute 'read_rss_bytes'`, and on Windows `assert 0 > 1048576`.

- [ ] **Step 3: Add `read_rss_bytes` to the POSIX backend**

Append to `src/platform_compat/_posix.py`:

```python
_RSS_PATH = "/proc/self/statm"


def read_rss_bytes() -> int:
    """Resident memory in bytes, or 0 if unavailable.

    Reads /proc/self/statm (page count * page size). Returns 0 on macOS,
    which has no /proc — the OOM-gate degrades to a no-op there, which is
    why macOS is out of scope rather than claimed.
    """
    try:
        with open(_RSS_PATH, encoding="utf-8") as f:
            parts = f.read().split()
        if len(parts) >= 2:
            return int(parts[1]) * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        pass
    return 0
```

- [ ] **Step 4: Add `read_rss_bytes` to the Windows backend**

Append to `src/platform_compat/_windows.py`:

```python
def read_rss_bytes() -> int:
    """Resident memory in bytes, or 0 if unavailable.

    Uses GetProcessMemoryInfo's WorkingSetSize — the closest analogue to
    the RSS that /proc/self/statm reports. ctypes rather than psutil so
    the runtime dependency footprint stays at httpx + pyyaml.

    ctypes.wintypes only imports on Windows, so it is imported here
    rather than at module scope.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)

        # argtypes/restype are mandatory, not decoration: GetCurrentProcess
        # returns the pseudo-handle -1, and without an explicit HANDLE
        # restype ctypes marshals it as a 32-bit int on 64-bit Windows.
        # The call then fails and WorkingSetSize stays 0.
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        if psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            return int(counters.WorkingSetSize)
    except Exception:
        pass
    return 0
```

> The `except Exception: pass` here means a broken call returns 0 silently — which is the
> original bug, not a fix. `test_read_rss_bytes_returns_plausible_value` asserts a value above
> 1 MiB rather than merely "does not crash", which is what catches it.

- [ ] **Step 5: Export it from the facade**

In `src/platform_compat/__init__.py`, add after the `reap_children` line:

```python
read_rss_bytes = _backend.read_rss_bytes
```

and add `"read_rss_bytes"` to `__all__`.

- [ ] **Step 6: Rewrite `health.py` to use the facade**

Delete the `_RSS_PATH = "/proc/self/statm"` line (line 19). Replace the whole `_read_rss_bytes` function (lines 39-49) with:

```python
def _read_rss_bytes() -> int:
    """Resident memory in bytes (0 when the platform cannot report it)."""
    return compat.read_rss_bytes()
```

Add the import near the top of `src/health.py`:

```python
from src import platform_compat as compat
```

- [ ] **Step 7: Remove the duplicate `/proc` read in `okf_memory.py`**

Replace lines 109-115 (the `# 3. Health snapshot concept` try/except block) with:

```python
    # 3. Health snapshot concept
    rss_mb = compat.read_rss_bytes() // 1_048_576
```

Add to the imports at the top of `src/okf_memory.py`:

```python
from src import platform_compat as compat
```

- [ ] **Step 8: Run to verify they pass**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_platform_compat.py tests/test_health.py -v
```
Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add src/platform_compat src/health.py src/okf_memory.py tests/test_platform_compat.py tests/test_health.py
git commit -m "fix: read RSS through the platform seam so the OOM-gate works on Windows"
```

---

### Task 5: Signal handling and prompt shutdown

`loop.add_signal_handler` raises `NotImplementedError` on the Windows proactor loop, so the daemon cannot currently start at all.

**Files:**
- Modify: `src/platform_compat/_posix.py`, `src/platform_compat/_windows.py`, `src/platform_compat/__init__.py`
- Modify: `src/daemon.py:369-371` (handler install), `src/daemon.py:246-262` (the `run` loop)
- Modify: `tests/test_platform_compat.py`
- Test: `tests/test_daemon.py`

**Interfaces:**
- Consumes: the Task 2 facade
- Produces: `install_stop_handlers(loop: object, callback: object) -> None` — registers OS stop signals to invoke `callback` with no arguments. Never raises.

- [ ] **Step 1: Extend the contract test**

Add `"install_stop_handlers"` to `PUBLIC_API` in `tests/test_platform_compat.py`, and append:

```python
def test_install_stop_handlers_is_callable_on_a_running_loop() -> None:
    import asyncio

    import src.platform_compat as compat

    async def _go() -> None:
        loop = asyncio.get_running_loop()
        compat.install_stop_handlers(loop, lambda: None)

    asyncio.run(_go())  # must not raise NotImplementedError
```

- [ ] **Step 2: Run to verify it fails**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_platform_compat.py -v
```
Expected: FAIL — `AttributeError: ... has no attribute 'install_stop_handlers'`

- [ ] **Step 3: Add the POSIX implementation**

Append to `src/platform_compat/_posix.py`:

```python
def install_stop_handlers(loop: object, callback: object) -> None:
    """Invoke `callback` on SIGTERM/SIGINT."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, callback)
        except (NotImplementedError, RuntimeError, ValueError, OSError):
            pass
```

- [ ] **Step 4: Add the Windows implementation**

Append to `src/platform_compat/_windows.py`:

```python
def install_stop_handlers(loop: object, callback: object) -> None:
    """Invoke `callback` on Ctrl+C / Ctrl+Break / terminate.

    loop.add_signal_handler is unimplemented on the Windows proactor
    loop, so signal.signal is used instead. Its handler runs on the main
    thread outside the loop, hence call_soon_threadsafe.

    SIGBREAK does not exist on Linux, so it is resolved with getattr —
    this module must import there too.
    """
    import signal

    def _handler(_signum: object, _frame: object) -> None:
        loop.call_soon_threadsafe(callback)

    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError, RuntimeError):
            pass
```

- [ ] **Step 5: Export it from the facade**

In `src/platform_compat/__init__.py`, add `install_stop_handlers = _backend.install_stop_handlers` and add the name to `__all__`.

- [ ] **Step 6: Wire `daemon.py`**

Replace lines 369-371 in `src/daemon.py`:

```python
    async def _go() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
```

with:

```python
    async def _go() -> None:
        loop = asyncio.get_running_loop()
        compat.install_stop_handlers(loop, stop.set)
```

Add `from src import platform_compat as compat` to the imports, and drop `import signal` — it becomes unused.

- [ ] **Step 7: Write the failing test for prompt shutdown**

The `run` loop only re-checks `stop_event` between long-polls, so Ctrl+C can appear to hang for up to 35s. Add to `tests/test_daemon.py`:

```python
async def test_run_returns_promptly_when_stop_event_is_set() -> None:
    """Ctrl+C must not wait out a 30s long-poll before the daemon exits."""
    import asyncio
    import time
    from pathlib import Path

    from src.config import AgyConfig, Config, TelegramConfig
    from src.daemon import DaemonInfo, run

    class HangingTelegram:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get_updates(self, offset, timeout=30):
            await asyncio.sleep(30)
            return []

        async def send_message(self, *a, **k):
            return None

    cfg = Config(
        telegram=TelegramConfig(bot_token="t", allowed_user_ids=[1]),
        agy=AgyConfig(default_workdir="", model="", mode="code"),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.call_later(0.1, stop.set)

    started = time.monotonic()
    await asyncio.wait_for(
        run(
            cfg=cfg,
            state_path=Path("state.json"),
            chats_root=Path("chats"),
            tg=HangingTelegram(),
            agy_path="agy",
            info=DaemonInfo(bot_username="@t", started_at=0.0, agy_version="x"),
            stop_event=stop,
        ),
        timeout=5,
    )
    assert time.monotonic() - started < 5
```

- [ ] **Step 8: Run to verify it fails**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_daemon.py::test_run_returns_promptly_when_stop_event_is_set -v
```
Expected: FAIL with `asyncio.TimeoutError` — the loop sits inside `_fetch_updates`.

- [ ] **Step 9: Race the fetch against the stop event**

In `src/daemon.py`, change `_fetch_updates` to accept the stop event and return early when it fires:

```python
async def _fetch_updates(
    tg: _TelegramLike, offset: int, stop_event: asyncio.Event | None = None
) -> list[dict[str, Any]]:
    fetch = asyncio.ensure_future(
        tg.get_updates(offset=offset, timeout=LONG_POLL_TIMEOUT)
    )
    waiters: list[asyncio.Future] = [fetch]
    stop_task: asyncio.Task | None = None
    if stop_event is not None:
        stop_task = asyncio.ensure_future(stop_event.wait())
        waiters.append(stop_task)
    try:
        done, _pending = await asyncio.wait(
            waiters,
            return_when=asyncio.FIRST_COMPLETED,
            timeout=LONG_POLL_TIMEOUT + 5,
        )
        if fetch not in done:
            # Stop requested (or timed out) — abandon the poll.
            fetch.cancel()
            return []
        return fetch.result()
    except Exception as err:
        # str(err) is empty for some httpx exceptions (e.g. bare
        # ReadTimeout), so include the exception type for diagnosability.
        LOG.warning("getUpdates failed: %s: %s", type(err).__name__, err)
        await asyncio.sleep(2)
        return []
    finally:
        if stop_task is not None:
            stop_task.cancel()
```

Update the call site inside `run` from `await _fetch_updates(tg, state.last_update_id + 1)` to:

```python
            updates = await _fetch_updates(tg, state.last_update_id + 1, stop_event)
```

- [ ] **Step 10: Run to verify it passes**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_daemon.py -v
```
Expected: PASS, including the existing daemon tests.

- [ ] **Step 11: Commit**

```bash
git add src/platform_compat src/daemon.py tests/test_platform_compat.py tests/test_daemon.py
git commit -m "fix: install stop handlers through the seam and shut down promptly"
```

---

### Task 6: Service control

**Files:**
- Modify: `src/platform_compat/_posix.py`, `src/platform_compat/_windows.py`, `src/platform_compat/__init__.py`
- Modify: `src/control.py:1-46` (imports, `_systemctl`, the four actions), `src/control.py:62-71` (`_check_agy`)
- Modify: `tests/test_platform_compat.py`
- Test: `tests/test_control.py`

**Interfaces:**
- Consumes: the Task 2 facade
- Produces:
  - `service_start() -> tuple[bool, str]`
  - `service_stop() -> tuple[bool, str]`
  - `service_status() -> tuple[bool, str]`
  - `service_logs(lines: int, log_file: Path) -> tuple[bool, str]`

`service_logs` takes the log path as a parameter so both backends share one definition of it without importing the facade (which would be circular).

- [ ] **Step 1: Extend the contract test**

Add the four names to `PUBLIC_API` in `tests/test_platform_compat.py`:

```python
PUBLIC_API = [
    "spawn_kwargs",
    "kill_process_tree",
    "reap_children",
    "read_rss_bytes",
    "install_stop_handlers",
    "service_start",
    "service_stop",
    "service_status",
    "service_logs",
]
```

and append a test that `service_logs` prefers the file:

```python
def test_service_logs_reads_the_log_file_when_present(tmp_path) -> None:
    import src.platform_compat as compat

    log = tmp_path / "bridge.log"
    log.write_text("line1\nline2\nline3\n", encoding="utf-8")
    ok, out = compat.service_logs(2, log)
    assert ok is True
    assert out.splitlines() == ["line2", "line3"]


def test_service_logs_handles_cyrillic(tmp_path) -> None:
    """bridge.log is full of Cyrillic; a locale-default read mangles it."""
    import src.platform_compat as compat

    log = tmp_path / "bridge.log"
    log.write_text("Остановлено пользователем\n", encoding="utf-8")
    ok, out = compat.service_logs(1, log)
    assert ok is True
    assert "Остановлено" in out
```

- [ ] **Step 2: Run to verify it fails**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_platform_compat.py -v
```
Expected: FAIL — `AttributeError: ... has no attribute 'service_start'`

- [ ] **Step 3: Add the POSIX service functions**

Append to `src/platform_compat/_posix.py` (and add `import subprocess` plus `from pathlib import Path` to its imports):

```python
SERVICE = "antigravity-telegram-bridge.service"


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["systemctl", "--user", *args],
        capture_output=True, text=True, check=False,
    )


def service_start() -> tuple[bool, str]:
    res = _systemctl("start", SERVICE)
    ok = res.returncode == 0
    return ok, (res.stdout + res.stderr).strip() or ("started" if ok else "failed")


def service_stop() -> tuple[bool, str]:
    res = _systemctl("stop", SERVICE)
    return res.returncode == 0, (res.stdout + res.stderr).strip() or "stopped"


def service_status() -> tuple[bool, str]:
    res = _systemctl("status", SERVICE, "--no-pager")
    # 3 == "unit is not active", which is a valid answer, not an error.
    return res.returncode in (0, 3), (res.stdout + res.stderr).strip()


def service_logs(lines: int, log_file: Path) -> tuple[bool, str]:
    if log_file.exists():
        text = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        return True, "\n".join(text[-lines:])
    res = subprocess.run(
        ["journalctl", "--user", "-u", SERVICE, "-n", str(lines), "--no-pager"],
        capture_output=True, text=True, check=False,
    )
    return res.returncode == 0, res.stdout.strip() or res.stderr.strip()
```

- [ ] **Step 4: Add the Windows service functions**

Append to `src/platform_compat/_windows.py` (and add `import subprocess` plus `from pathlib import Path` to its imports):

```python
TASK_NAME = "AntigravityTelegramBridge"


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["schtasks", *args],
        capture_output=True, text=True, check=False,
        creationflags=_CREATE_NO_WINDOW,
    )


def service_start() -> tuple[bool, str]:
    res = _schtasks("/Run", "/TN", TASK_NAME)
    ok = res.returncode == 0
    return ok, (res.stdout + res.stderr).strip() or ("started" if ok else "failed")


def service_stop() -> tuple[bool, str]:
    # NOTE: /End terminates the process outright, so the daemon's cleanup
    # (delete_webhook, health server close) does not run. Documented in
    # docs/operations.md rather than silently absorbed.
    res = _schtasks("/End", "/TN", TASK_NAME)
    return res.returncode == 0, (res.stdout + res.stderr).strip() or "stopped"


def service_status() -> tuple[bool, str]:
    res = _schtasks("/Query", "/TN", TASK_NAME, "/FO", "LIST", "/V")
    return res.returncode == 0, (res.stdout + res.stderr).strip()


def service_logs(lines: int, log_file: Path) -> tuple[bool, str]:
    # No journalctl equivalent — the log file is the only source.
    if log_file.exists():
        text = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        return True, "\n".join(text[-lines:])
    return False, f"no log file at {log_file}"
```

- [ ] **Step 5: Export them from the facade**

In `src/platform_compat/__init__.py`, add the four assignments and the four `__all__` entries:

```python
service_start = _backend.service_start
service_stop = _backend.service_stop
service_status = _backend.service_status
service_logs = _backend.service_logs
```

- [ ] **Step 6: Write the failing test for the `uv` pre-flight check**

Add to `tests/test_control.py`:

```python
def test_setup_report_includes_uv_check(monkeypatch) -> None:
    """The extension manifest invokes the tool via `uv run`, so a missing
    uv is a real failure mode the self-test must name."""
    from src import control

    report: list[str] = []
    control._check_uv(report)
    assert any("uv" in line for line in report)
```

- [ ] **Step 7: Run to verify it fails**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_control.py -v
```
Expected: FAIL — `AttributeError: module 'src.control' has no attribute '_check_uv'`

- [ ] **Step 8: Rewrite `control.py` to delegate**

Replace lines 1-46 of `src/control.py` with:

```python
"""Plugin-tool entry point: start | stop | status | logs | setup."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from src import platform_compat as compat

LOG_FILE = Path.home() / ".antigravity" / "bridge" / "logs" / "bridge.log"


def _action_start() -> dict[str, Any]:
    ok, output = compat.service_start()
    return {"ok": ok, "output": output}


def _action_stop() -> dict[str, Any]:
    ok, output = compat.service_stop()
    return {"ok": ok, "output": output}


def _action_status() -> dict[str, Any]:
    ok, output = compat.service_status()
    return {"ok": ok, "output": output}


def _action_logs(lines: int = 50) -> dict[str, Any]:
    ok, output = compat.service_logs(lines, LOG_FILE)
    return {"ok": ok, "output": output}
```

The `SERVICE` constant and `_systemctl` helper are gone — they now live in `_posix.py`.

- [ ] **Step 9: Add the `uv` check**

Insert into `src/control.py` next to `_check_agy`:

```python
def _check_uv(report: list[str]) -> None:
    # antigravity-extension.json invokes this tool via `uv run`, so uv
    # must be on PATH in whatever environment agy launches it from.
    try:
        res = subprocess.run(
            ["uv", "--version"], capture_output=True, text=True, check=False
        )
        if res.returncode == 0:
            report.append(f"✓ uv: {res.stdout.strip()}")
        else:
            report.append(f"✗ uv --version failed: {res.stderr.strip()}")
    except FileNotFoundError:
        report.append("✗ uv not on PATH — the bridge plugin tool cannot launch")
```

and call it from `_action_setup`, right after `_check_agy(report)`:

```python
    _check_uv(report)
```

- [ ] **Step 10: Run to verify everything passes**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_control.py tests/test_platform_compat.py -v
```
Expected: PASS.

- [ ] **Step 11: Commit**

```bash
git add src/platform_compat src/control.py tests/test_platform_compat.py tests/test_control.py
git commit -m "feat: drive service control through the platform seam"
```

---

### Task 7: Encoding and path hardening

Fixes latent bugs on both platforms, including one that mangles Cyrillic log output on Windows today.

**Files:**
- Modify: `src/config.py:45`, `src/config.py:56`
- Modify: `src/state.py:78-84` (`_safe_chat_state` path check), `src/state.py:112-116` (`load_state`), `src/state.py:138-143` (`save_state`)
- Test: `tests/test_state.py:62-100`, `tests/test_config.py`

**Interfaces:**
- Consumes: nothing from earlier tasks
- Produces: no API change. `load_state`/`save_state`/`load_config` signatures unchanged.

- [ ] **Step 1: Fix the 3 failing state tests**

The three failures are test-side: `str(tmp_path / "chats" / "789")` yields `E:\...\chats\789`, and concatenating that into a JSON string literal produces invalid `\` escapes, so `json.loads` throws and `load_state` returns an empty `State()`.

In `tests/test_state.py`, rewrite the three tests to build JSON with `json.dumps`. Add `import json` at the top, then:

```python
def test_load_state_drops_malformed_chat_dirs(tmp_path: Path) -> None:
    """A tampered state.json with chat_dir outside chats_root should be dropped."""
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 5,
            "chats": {
                "123": {"chat_dir": str(Path("/tmp/evil")), "has_session": False},
                "456": {"chat_dir": "not-absolute", "has_session": False},
                "789": {"chat_dir": str(tmp_path / "chats" / "789"), "has_session": True},
            },
        }),
        encoding="utf-8",
    )
    state = load_state(p, tmp_path / "chats")
    assert state.last_update_id == 5
    assert state.chats.keys() == {789}


def test_load_state_drops_invalid_model_or_mode(tmp_path: Path) -> None:
    chat_dir = tmp_path / "chats" / "123"
    chat_dir.mkdir(parents=True)
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 1,
            "chats": {
                "123": {"chat_dir": str(chat_dir), "model": "--evil", "mode": "bad"},
            },
        }),
        encoding="utf-8",
    )
    state = load_state(p, tmp_path / "chats")
    assert state.chats[123].model == ""
    assert state.chats[123].mode == ""


def test_load_state_keeps_photo_enabled(tmp_path: Path) -> None:
    chat_dir = tmp_path / "chats" / "123"
    chat_dir.mkdir(parents=True)
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 1,
            "chats": {
                "123": {"chat_dir": str(chat_dir), "photo_enabled": False},
            },
        }),
        encoding="utf-8",
    )
    state = load_state(p, tmp_path / "chats")
    assert state.chats[123].photo_enabled is False
```

- [ ] **Step 2: Add tests for the new hardening**

Append to `tests/test_state.py`:

```python
def test_load_state_accepts_case_and_separator_variants(tmp_path: Path) -> None:
    """A chats_root spelled with different case must not drop valid chats.

    On Windows the same directory can be written C:\\Users\\... or
    c:\\users\\..., and a naive relative_to comparison rejects the second.
    """
    chats_root = tmp_path / "chats"
    (chats_root / "123").mkdir(parents=True)
    variant = str(chats_root / "123").upper() if os.name == "nt" else str(chats_root / "123")
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 1,
            "chats": {"123": {"chat_dir": variant, "has_session": True}},
        }),
        encoding="utf-8",
    )
    state = load_state(p, chats_root)
    assert state.chats.keys() == {123}


def test_save_state_retries_when_replace_is_blocked(tmp_path: Path, monkeypatch) -> None:
    """Windows AV/indexer can hold state.json briefly; one lock must not
    lose the write."""
    p = tmp_path / "state.json"
    save_state(p, State(last_update_id=1, chats={}))

    calls = {"n": 0}
    real_replace = os.replace

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    save_state(p, State(last_update_id=7, chats={}))
    assert calls["n"] >= 2
    assert load_state(p, tmp_path / "chats").last_update_id == 7
```

Add `import os` to the test file's imports if it is not already there.

Then append to `tests/test_config.py` — this is where the encoding risk is real, because
`config.json` is hand-edited by the user and may hold non-ASCII:

```python
def test_load_config_reads_non_ascii_as_utf8(tmp_path, sample_config_dict) -> None:
    """A locale-default read (cp1252 on Windows) mangles or rejects this."""
    import json

    from src.config import load_config

    sample_config_dict["agy"]["default_workdir"] = "C:/Проекты/мост"
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps(sample_config_dict, ensure_ascii=False), encoding="utf-8"
    )
    cfg = load_config(p)
    assert cfg.agy.default_workdir == "C:/Проекты/мост"
```

- [ ] **Step 3: Run to verify the new tests fail**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_state.py -v
```
Expected: the three rewritten tests now PASS (they were test-side bugs); the three new hardening tests FAIL.

- [ ] **Step 4: Harden the path comparison in `state.py`**

Replace the path check in `_safe_chat_state` (lines 79-84):

```python
    p = Path(chat_dir)
    try:
        p.resolve().relative_to(chats_root.resolve())
    except (ValueError, OSError):
        return None
```

with:

```python
    p = Path(chat_dir)
    try:
        # normcase folds case and separators so the same directory spelled
        # two ways (C:\Users vs c:\users on Windows) still compares equal.
        resolved = os.path.normcase(str(p.resolve()))
        root = os.path.normcase(str(chats_root.resolve()))
        Path(resolved).relative_to(Path(root))
    except (ValueError, OSError):
        return None
```

- [ ] **Step 5: Add explicit encoding and the replace retry**

In `src/state.py`, change `load_state`'s read (line 114):

```python
        raw = json.loads(path.read_text(encoding="utf-8"))
```

and replace `save_state`'s body (lines 138-143) with:

```python
def save_state(path: Path, state: State) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = {
        "last_update_id": state.last_update_id,
        "chats": {str(k): asdict(v) for k, v in state.chats.items()},
    }
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    # os.replace is atomic, but on Windows an AV scanner or the search
    # indexer can hold the destination open for a few milliseconds. This
    # runs on every turn, so a transient lock must not lose the write.
    last_err: Exception | None = None
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as err:
            last_err = err
            time.sleep(0.05 * (attempt + 1))
    raise last_err
```

Add `import time` to the imports at the top of `src/state.py`.

- [ ] **Step 6: Add explicit encoding in `config.py`**

Line 45:

```python
        raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
```

Line 56:

```python
            bot_token = token_file.read_text(encoding="utf-8").strip()
```

- [ ] **Step 7: Run to verify they pass**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_state.py tests/test_config.py -v
```
Expected: PASS.

- [ ] **Step 8: Run the full suite — this is the green-on-Windows milestone**

```powershell
$env:PYTEST_DEBUG_TEMPROOT = "$PWD\.pytest_tmp"
.venv\Scripts\python.exe -m pytest -q
```
Expected: `0 failed`. Report the actual pass count.

- [ ] **Step 9: Commit**

```bash
git add src/state.py src/config.py tests/test_state.py
git commit -m "fix: utf-8 IO, case-insensitive path checks, and retry on locked state writes"
```

---

### Task 8: Inbox filename sanitization

Two problems in one function. Windows needs illegal-char and reserved-name handling; **and `file_name` arrives straight from Telegram with only a `{ts}_` prefix, so `../../evil` escapes the inbox on Linux too.**

**Files:**
- Modify: `src/media.py:51-57` (`save_to_inbox`)
- Test: `tests/test_media.py`

**Interfaces:**
- Consumes: nothing from earlier tasks
- Produces: `_safe_filename(name: str) -> str` (module-private). `save_to_inbox(workdir: str, filename: str, data: bytes) -> Path` keeps its signature.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_media.py`:

```python
def test_save_to_inbox_blocks_path_traversal(tmp_path) -> None:
    """file_name comes straight from Telegram — it must not escape the inbox."""
    from src.media import INBOX_DIR_NAME, save_to_inbox

    dest = save_to_inbox(str(tmp_path), "../../evil.txt", b"x")
    inbox = (tmp_path / INBOX_DIR_NAME).resolve()
    assert dest.resolve().parent == inbox
    assert not (tmp_path.parent / "evil.txt").exists()


def test_save_to_inbox_strips_directory_separators(tmp_path) -> None:
    from src.media import INBOX_DIR_NAME, save_to_inbox

    dest = save_to_inbox(str(tmp_path), "a/b\\c.txt", b"x")
    assert dest.resolve().parent == (tmp_path / INBOX_DIR_NAME).resolve()
    assert "/" not in dest.name and "\\" not in dest.name


def test_save_to_inbox_rewrites_windows_reserved_names(tmp_path) -> None:
    """CON, NUL, COM1... are device names on Windows and cannot be files."""
    from src.media import save_to_inbox

    dest = save_to_inbox(str(tmp_path), "NUL.txt", b"x")
    assert dest.exists()
    assert dest.read_bytes() == b"x"


def test_save_to_inbox_strips_illegal_windows_characters(tmp_path) -> None:
    from src.media import save_to_inbox

    dest = save_to_inbox(str(tmp_path), 'we:ir"d<na>me|?.txt', b"x")
    assert dest.exists()
    for ch in ':"<>|?*':
        assert ch not in dest.name


def test_save_to_inbox_handles_empty_and_dot_names(tmp_path) -> None:
    from src.media import save_to_inbox

    for name in ("", ".", "..", "   ", "..."):
        dest = save_to_inbox(str(tmp_path), name, b"x")
        assert dest.exists()
        assert dest.name not in (".", "..")
```

- [ ] **Step 2: Run to verify they fail**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_media.py -v
```
Expected: FAIL — the traversal test writes outside the inbox; the reserved-name and illegal-char tests raise `OSError` on Windows.

- [ ] **Step 3: Implement the sanitizer**

In `src/media.py`, add above `save_to_inbox`:

```python
# Characters Windows forbids in filenames, plus both separators.
_ILLEGAL_CHARS = '<>:"/\\|?*'

# Device names Windows reserves — a file called NUL.txt cannot be created.
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _safe_filename(name: str) -> str:
    """Reduce a Telegram-supplied filename to a safe single path segment.

    Telegram controls this string, so it must not be able to traverse out
    of the inbox ("../../evil"), name a Windows device (NUL.txt), or carry
    characters the filesystem rejects.
    """
    # Keep only the final segment — kills ../.. and absolute paths.
    name = name.replace("\\", "/").split("/")[-1]

    name = "".join("_" if ch in _ILLEGAL_CHARS else ch for ch in name)
    # Control characters are illegal on Windows and confusing everywhere.
    name = "".join(ch for ch in name if ch.isprintable())
    # Windows silently strips trailing dots and spaces; do it explicitly so
    # the name on disk is the name we chose.
    name = name.rstrip(". ")

    if not name or set(name) <= {"."}:
        return "upload"
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        name = f"_{name}"
    return name[:120]
```

Then change `save_to_inbox` to use it:

```python
def save_to_inbox(workdir: str, filename: str, data: bytes) -> Path:
    inbox = Path(workdir) / INBOX_DIR_NAME
    inbox.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    dest = inbox / f"{ts}_{_safe_filename(filename)}"
    dest.write_bytes(data)
    return dest
```

- [ ] **Step 4: Run to verify they pass**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_media.py -v
```
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/media.py tests/test_media.py
git commit -m "fix: sanitize Telegram filenames before writing to the inbox

file_name arrives attacker-controlled and was only prefixed with a
timestamp, so ../../evil escaped the inbox on every platform. Also
handles Windows reserved device names and illegal characters."
```

---

### Task 9: Rotating log file

systemd redirects the daemon's stdout via `StandardOutput=append:`; a Scheduled Task cannot. The handler is opt-in via env var so the Linux deployment, which never sets it, is bit-for-bit unchanged.

**Files:**
- Modify: `src/daemon.py:353-359` (`main`'s `logging.basicConfig` block)
- Test: `tests/test_daemon.py`

**Interfaces:**
- Consumes: nothing from earlier tasks
- Produces: `_configure_logging() -> None` in `src/daemon.py`. Honours `AGY_BRIDGE_LOG_FILE`; when unset, behavior is identical to today.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_daemon.py`:

```python
def test_logging_adds_rotating_handler_when_env_set(tmp_path, monkeypatch) -> None:
    """Windows has no logrotate and a Scheduled Task cannot redirect
    stdout, so the daemon rotates its own log when asked to."""
    import logging
    from logging.handlers import RotatingFileHandler

    from src.daemon import _configure_logging

    log_path = tmp_path / "bridge.log"
    monkeypatch.setenv("AGY_BRIDGE_LOG_FILE", str(log_path))
    root = logging.getLogger()
    original = list(root.handlers)
    try:
        _configure_logging()
        assert any(isinstance(h, RotatingFileHandler) for h in root.handlers)
        logging.getLogger("antigravity_telegram_bridge").info("hello")
        for h in root.handlers:
            h.flush()
        assert log_path.exists()
    finally:
        for h in list(root.handlers):
            if h not in original:
                h.close()
                root.removeHandler(h)


def test_logging_leaves_stdout_alone_when_env_unset(monkeypatch) -> None:
    """The systemd path must be untouched."""
    import logging
    from logging.handlers import RotatingFileHandler

    from src.daemon import _configure_logging

    monkeypatch.delenv("AGY_BRIDGE_LOG_FILE", raising=False)
    root = logging.getLogger()
    original = list(root.handlers)
    try:
        _configure_logging()
        assert not any(isinstance(h, RotatingFileHandler) for h in root.handlers)
    finally:
        for h in list(root.handlers):
            if h not in original:
                h.close()
                root.removeHandler(h)
```

- [ ] **Step 2: Run to verify it fails**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_daemon.py -k logging -v
```
Expected: FAIL — `ImportError: cannot import name '_configure_logging'`

- [ ] **Step 3: Extract and extend logging setup**

In `src/daemon.py`, replace the `logging.basicConfig(...)` block at the top of `main()` with a call to a new function, and define it above `main`:

```python
def _configure_logging() -> None:
    """Set up logging.

    On Linux, systemd captures stdout via StandardOutput=append: and
    rotates it with logrotate, so stdout alone is enough. A Windows
    Scheduled Task can do neither, so setting AGY_BRIDGE_LOG_FILE adds a
    self-rotating file handler. Unset — the systemd path — behavior is
    unchanged.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    log_file = os.environ.get("AGY_BRIDGE_LOG_FILE")
    if not log_file:
        return

    from logging.handlers import RotatingFileHandler

    path = Path(log_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path, maxBytes=8 * 1024 * 1024, backupCount=8, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.getLogger().addHandler(handler)
```

`main()` now begins:

```python
def main() -> None:
    _configure_logging()

    cfg_path = Path(os.environ.get("AGY_BRIDGE_CONFIG") or DEFAULT_CONFIG_PATH)
```

- [ ] **Step 4: Run to verify it passes**

```powershell
.venv\Scripts\python.exe -m pytest tests/test_daemon.py -v
```
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/daemon.py tests/test_daemon.py
git commit -m "feat: opt-in rotating log file for platforms without logrotate"
```

---

### Task 10: Windows installer and Scheduled Task

**Files:**
- Create: `install.ps1`
- Create: `windows/antigravity-telegram-bridge.task.xml`
- Modify: `install.sh:1-16` (add the platform guard)

**Interfaces:**
- Consumes: `AGY_BRIDGE_LOG_FILE` (Task 9); task name `AntigravityTelegramBridge` (Task 6)
- Produces: a registered Scheduled Task named `AntigravityTelegramBridge` that `compat.service_*` drives.

- [ ] **Step 1: Create the Scheduled Task template**

Create `windows/antigravity-telegram-bridge.task.xml`. `__USER__`, `__WORKDIR__`, and `__VENV_PYTHON__` are substituted by `install.ps1`, mirroring how `install.sh` renders the systemd unit.

```xml
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Antigravity Telegram Bridge</Description>
    <URI>\AntigravityTelegramBridge</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>__USER__</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>__USER__</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <DisallowStartOnRemoteAppSession>false</DisallowStartOnRemoteAppSession>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT5M</Interval>
      <Count>99</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>__VENV_PYTHON__</Command>
      <Arguments>-m src.daemon</Arguments>
      <WorkingDirectory>__WORKDIR__</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
```

`<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>` means no time limit — the bridge is a long-running daemon. `RestartOnFailure` is the `Restart=on-failure` / `RestartSec=5s` analogue, which the OOM-gate relies on to bring up a clean replacement.

- [ ] **Step 2: Create `install.ps1`**

```powershell
#Requires -Version 5.1
<#
    Install the Antigravity Telegram bridge as a per-user Scheduled Task.
    Idempotent: safe to re-run. Deliberately requires no administrator
    rights — the task runs as the current user, which is also what keeps
    agy's OAuth token in the profile it was created in.

    The Linux counterpart is install.sh.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$PluginDir  = $PSScriptRoot
$RuntimeDir = Join-Path $HOME '.antigravity\bridge'
$LogDir     = Join-Path $RuntimeDir 'logs'
$ChatsDir   = Join-Path $RuntimeDir 'chats'
$TaskName   = 'AntigravityTelegramBridge'
$TaskXml    = Join-Path $PluginDir 'windows\antigravity-telegram-bridge.task.xml'
$VenvPython = Join-Path $PluginDir '.venv\Scripts\python.exe'

Write-Host '==> Creating runtime directories'
foreach ($d in @($LogDir, (Join-Path $RuntimeDir 'runtime'), $ChatsDir)) {
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}

Write-Host '==> Building Python venv'
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error 'uv is required (https://github.com/astral-sh/uv)'
    exit 3
}
if (-not (Test-Path $VenvPython)) {
    uv venv (Join-Path $PluginDir '.venv') --python 3.11
}
uv pip install --python $VenvPython -e $PluginDir

Write-Host '==> Verifying agy CLI is available'
if (-not (Get-Command agy -ErrorAction SilentlyContinue)) {
    Write-Warning 'agy CLI not found on PATH - install it before starting the bridge'
}

Write-Host '==> Verifying agy authentication'
$AuthDir = Join-Path $HOME '.gemini\antigravity-cli'
if (-not (Test-Path $AuthDir)) {
    Write-Warning "$AuthDir missing - run ``agy`` interactively once to log in"
}

Write-Host "==> Registering scheduled task -> $TaskName"
$xml = (Get-Content $TaskXml -Raw) `
    -replace '__USER__', "$env:USERDOMAIN\$env:USERNAME" `
    -replace '__WORKDIR__', [System.Security.SecurityElement]::Escape($PluginDir) `
    -replace '__VENV_PYTHON__', [System.Security.SecurityElement]::Escape($VenvPython)

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}
Register-ScheduledTask -TaskName $TaskName -Xml $xml | Out-Null

Write-Host '==> Setting environment for the task'
# The task XML has no <EnvironmentVariables> element, so the log path and
# health port are set machine-side for this user instead. The daemon reads
# both from the environment at startup.
[Environment]::SetEnvironmentVariable(
    'AGY_BRIDGE_LOG_FILE', (Join-Path $LogDir 'bridge.log'), 'User')
[Environment]::SetEnvironmentVariable('AGY_BRIDGE_HEALTH_PORT', '9100', 'User')
[Environment]::SetEnvironmentVariable('PYTHONUNBUFFERED', '1', 'User')

$ConfigPath = Join-Path $PluginDir 'config.json'
if (Test-Path $ConfigPath) {
    Write-Host '==> Restricting config.json to the current user'
    # The chmod 600 equivalent: drop inheritance, grant only this user.
    icacls $ConfigPath /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null
    Write-Host '==> Existing config.json detected. Start with:'
    Write-Host "    Start-ScheduledTask -TaskName $TaskName"
} else {
    Write-Host ''
    Write-Host '==> Next steps:'
    Write-Host "  1. Copy and edit the config:"
    Write-Host "       Copy-Item '$PluginDir\config.example.json' '$ConfigPath'"
    Write-Host "       icacls '$ConfigPath' /inheritance:r /grant:r `"${env:USERNAME}:(R,W)`""
    Write-Host "       notepad '$ConfigPath'"
    Write-Host ''
    Write-Host '  2. Start the bridge:'
    Write-Host "       Start-ScheduledTask -TaskName $TaskName"
    Write-Host ''
}
```

- [ ] **Step 3: Add the platform guard to `install.sh`**

Insert immediately after `set -euo pipefail` (line 4):

```bash
if [[ "$(uname -s)" != "Linux" ]]; then
    echo "install.sh targets Linux (systemd --user)." >&2
    echo "On Windows, run install.ps1 from PowerShell instead." >&2
    exit 2
fi
```

- [ ] **Step 4: Verify the installer runs**

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
Get-ScheduledTask -TaskName AntigravityTelegramBridge | Select-Object TaskName, State
```
Expected: task registered, `State` is `Ready`. No admin prompt should appear.

- [ ] **Step 5: Verify the control plane drives it**

```powershell
'{"action":"status"}' | .venv\Scripts\python.exe -m src.control
```
Expected: JSON with `"ok": true` and `schtasks` output naming the task.

- [ ] **Step 6: Commit**

```bash
git add install.ps1 windows/antigravity-telegram-bridge.task.xml install.sh
git commit -m "feat: Windows installer and Scheduled Task supervision"
```

---

### Task 11: Extension manifest

**The one change in this plan that alters existing Linux behavior.** `uv` moves from an install-time to a runtime PATH requirement. Task 6's `_check_uv` is the mitigation.

**Files:**
- Modify: `antigravity-extension.json:9`

**Interfaces:**
- Consumes: `_check_uv` from Task 6
- Produces: nothing

- [ ] **Step 1: Change the command**

In `antigravity-extension.json`, replace:

```json
      "command": [".venv/bin/python", "-m", "src.control"],
```

with:

```json
      "command": ["uv", "run", "--no-sync", "--project", ".", "python", "-m", "src.control"],
```

Rationale, for whoever reviews this: `.venv/bin/python` is `.venv/Scripts/python.exe` on Windows, and relative paths with forward slashes do not survive `CreateProcess` — so any venv-path form needs per-OS separators, i.e. per-OS manifests. agy discovers the manifest by fixed filename, so a Windows twin would have to overwrite the tracked file at install time. `uv run` sidesteps the venv path entirely.

- [ ] **Step 2: Verify it works end to end**

```powershell
'{"action":"setup"}' | uv run --no-sync --project . python -m src.control
```
Expected: JSON whose `output` includes `✓ uv:`, plus the agy and telegram checks.

- [ ] **Step 3: Commit**

```bash
git add antigravity-extension.json
git commit -m "fix: invoke the bridge plugin tool via uv so one manifest serves both platforms"
```

---

### Task 12: CI matrix

**Files:**
- Modify: `.github/workflows/test.yml`

**Interfaces:**
- Consumes: everything above
- Produces: Linux verification the executor cannot run locally.

- [ ] **Step 1: Rewrite the workflow**

```yaml
name: tests

on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

jobs:
  pytest:
    runs-on: ${{ matrix.os }}
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, windows-latest]
        python-version: ["3.11", "3.12", "3.13"]
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python ${{ matrix.python-version }}
        uses: actions/setup-python@v5
        with:
          python-version: ${{ matrix.python-version }}

      - name: Install uv
        run: pip install uv

      - name: Create venv and install deps
        run: |
          uv venv .venv --python ${{ matrix.python-version }}
          uv pip install -e ".[dev]"

      - name: Run tests
        # A repo-local temp root avoids a Windows PermissionError during
        # pytest's tmpdir cleanup, which flips the exit code even when
        # every test passed.
        env:
          PYTEST_DEBUG_TEMPROOT: ${{ github.workspace }}/.pytest_tmp
        run: uv run --no-sync pytest -v
```

`fail-fast: false` so a Windows failure does not hide a Linux one, and vice versa — the whole point of the matrix.

- [ ] **Step 2: Verify the runner command works locally**

```powershell
New-Item -ItemType Directory -Force .pytest_tmp | Out-Null
$env:PYTEST_DEBUG_TEMPROOT = "$PWD\.pytest_tmp"
uv run --no-sync pytest -q
```
Expected: `0 failed`, exit code 0.

- [ ] **Step 3: Commit and push so CI reports on Linux**

```bash
git add .github/workflows/test.yml
git commit -m "ci: run the suite on Windows and Linux across 3.11-3.13"
git push -u origin feat/windows-compatibility
```

- [ ] **Step 4: Linux verification — WAIVED**

> **The user explicitly waived this gate on 2026-08-20.** The workflow file is still written
> and committed so CI runs when the branch is pushed, but Task 13 does **not** wait for it.
>
> Consequence: nothing on this branch verifies Linux. Every Linux claim is reasoning from the
> code, not evidence from a run. `docs/platform-support.md` (Task 13, Step 12) records this so
> the gap is visible to the Linux maintainer rather than buried in a plan file.

When the branch is eventually pushed, this is the command that closes the gap:

```bash
gh run list --branch feat/windows-compatibility --limit 1
```
Expected: all 6 matrix jobs pass.

---

### Task 13: Documentation

**Files:**
- Modify: `README.md:26-52` (English setup), `README.md:~120-150` (Russian setup)
- Modify: `docs/operations.md` (Prerequisites, Installation, Service Management, Log Rotation, Troubleshooting)
- Modify: `docs/deployment.md`

**Interfaces:**
- Consumes: everything above
- Produces: nothing

- [ ] **Step 1: Add Windows prerequisites to `docs/operations.md`**

The Prerequisites table currently begins `| Linux with systemd --user | Daemon supervisor | ...`. Replace that single row with two, and add a note under the table:

```markdown
| Requirement | Why | How to verify |
|---|---|---|
| **Linux:** `systemd --user` | Daemon supervisor | `systemctl --user status` returns without error |
| **Windows:** Windows 10/11 + Task Scheduler | Daemon supervisor (per-user task, no admin) | `Get-ScheduledTask -TaskName AntigravityTelegramBridge` |
```

> [!NOTE]
> Windows supervision uses a per-user Scheduled Task rather than a Windows Service: no administrator rights are required, and the task runs as the logged-in user, which is where `agy` stores its OAuth token.

- [ ] **Step 2: Add the Windows install path to `docs/operations.md`**

Under **Installation**, after the `bash install.sh` block:

````markdown
On Windows, run the PowerShell installer instead:

```powershell
cd $HOME\.gemini\extensions\antigravity-telegram-bridge
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

`install.ps1` performs the same steps as `install.sh`, with these substitutions:

| `install.sh` (Linux) | `install.ps1` (Windows) |
|---|---|
| renders the systemd user unit | registers the `AntigravityTelegramBridge` scheduled task from `windows/antigravity-telegram-bridge.task.xml` |
| `systemctl --user daemon-reload && enable` | `Register-ScheduledTask` (at-logon trigger, restart-on-failure) |
| installs the logrotate config | sets `AGY_BRIDGE_LOG_FILE`; the daemon rotates its own log |
| `chmod 600 config.json` | `icacls config.json /inheritance:r /grant:r` |
````

- [ ] **Step 3: Add the Windows service cheat-sheet to `docs/operations.md`**

After the existing **Systemd Commands** section, add:

````markdown
### Windows Scheduled Task Commands

| Action | Command |
|---|---|
| **Start** | `Start-ScheduledTask -TaskName AntigravityTelegramBridge` |
| **Stop** | `Stop-ScheduledTask -TaskName AntigravityTelegramBridge` |
| **Status** | `Get-ScheduledTask -TaskName AntigravityTelegramBridge \| Select-Object State` |
| **Live Logs** | `Get-Content $HOME\.antigravity\bridge\logs\bridge.log -Wait -Tail 50` |
| **Self-Test** | `'{"action":"setup"}' \| .venv\Scripts\python.exe -m src.control` |
| **Health Check** | `Invoke-RestMethod http://127.0.0.1:9100/health` |
| **Prometheus Metrics** | `Invoke-RestMethod http://127.0.0.1:9100/metrics` |

> [!WARNING]
> `Stop-ScheduledTask` (and `schtasks /End`) terminate the process outright. The daemon's
> shutdown path — deregistering the Telegram webhook and closing the health server — does
> **not** run. On Linux, `systemctl --user stop` sends `SIGTERM` and the cleanup does run.
> If you use webhook mode on Windows, deregister manually after stopping.
````

- [ ] **Step 4: Add Windows log rotation to `docs/operations.md`**

At the end of the **Log Rotation** section:

````markdown
### Windows

There is no logrotate, and a Scheduled Task cannot reproduce systemd's
`StandardOutput=append:`. Instead the daemon rotates its own log when
`AGY_BRIDGE_LOG_FILE` is set — 8 MiB per file, 8 files retained. `install.ps1` sets the
variable; on Linux it is left unset and the systemd + logrotate path is used unchanged.
````

- [ ] **Step 5: Add Windows rows to the Troubleshooting table in `docs/operations.md`**

Append to **Common Failure Modes & Solutions**:

```markdown
| `uv not on PATH — the bridge plugin tool cannot launch` | The extension manifest invokes the tool via `uv run`. | Install uv and confirm it is on PATH in the shell agy launches from. |
| Task shows `Ready` but the bot is silent (Windows) | The at-logon trigger has not fired since the last sign-in. | `Start-ScheduledTask -TaskName AntigravityTelegramBridge` |
| Bridge stops when you sign out (Windows) | The task runs as the interactive user by design. | Stay signed in, or use a Linux host for unattended operation. |
| `agy timed out` leaves stray `agy.exe` processes | `taskkill /T` could not reach part of the tree. | `Get-Process agy \| Stop-Process -Force`, then check `bridge.log` for the timeout. |
```

- [ ] **Step 6: Add the Windows setup section to `README.md`**

Replace the English **Setup & Installation** opening line — "Requires Linux, Python ≥3.11, the `uv` package manager, and a pre-authenticated `agy` CLI in your `$PATH`." — with:

```markdown
Requires Python ≥3.11, the `uv` package manager, and a pre-authenticated `agy` CLI on your
`PATH`. Supported on **Linux** (supervised by `systemd --user`) and **Windows 10/11**
(supervised by a per-user Scheduled Task, no administrator rights required).
```

Then, after the existing step 5 (`systemctl --user enable --now ...`), add:

````markdown
#### On Windows

Steps 1, 2 and 4 are identical. Substitute steps 3 and 5:

```powershell
# 3. Deploy the bridge
git clone https://github.com/DiM3NT0R/agy-to-tg.git $HOME\.gemini\extensions\antigravity-telegram-bridge
cd $HOME\.gemini\extensions\antigravity-telegram-bridge
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
icacls config.json /inheritance:r /grant:r "${env:USERNAME}:(R,W)"

# 5. Start the service
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

The bridge runs as the signed-in user and starts automatically at logon. It stops when you
sign out — for unattended operation, use a Linux host.
````

- [ ] **Step 7: Document the non-uv install paths in `README.md`**

After the platform sections, add:

````markdown
#### Installing without uv

`uv` is the recommended path and what `install.sh` / `install.ps1` use. If you prefer another
tool, create the environment yourself and then run the installer, which will reuse an existing
`.venv`.

**Plain pip and venv:**

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"          # Windows: .venv\Scripts\pip install -e ".[dev]"
```

**conda / mamba:**

```bash
conda create -n agy-bridge python=3.11
conda activate agy-bridge
pip install -e ".[dev]"
```

Note that the agy plugin manifest (`antigravity-extension.json`) invokes the bridge tool via
`uv run`, so `uv` still needs to be on `PATH` for the in-agy `bridge` tool to work, even if you
built the environment another way. The daemon itself does not require uv at runtime.
````

- [ ] **Step 8: Mirror the Windows setup into the Russian README section**

Add the equivalent block after the Russian step 5, keeping the existing tone:

````markdown
#### В Windows

Шаги 1, 2 и 4 идентичны. Замените шаги 3 и 5:

```powershell
# 3. Разверните мост
git clone https://github.com/DiM3NT0R/agy-to-tg.git $HOME\.gemini\extensions\antigravity-telegram-bridge
cd $HOME\.gemini\extensions\antigravity-telegram-bridge
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
icacls config.json /inheritance:r /grant:r "${env:USERNAME}:(R,W)"

# 5. Запустите службу
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

Мост работает от имени вошедшего пользователя и запускается автоматически при входе в систему.
При выходе из системы он останавливается — для автономной работы используйте Linux-хост.
````

- [ ] **Step 9: Add the Scheduled Task walkthrough to `docs/deployment.md`**

Append this section:

````markdown
## Windows Deployment

The Windows deployment replaces `systemd --user` with a per-user Scheduled Task. It requires
no administrator rights, and the daemon runs as the signed-in user — the same account that
holds `agy`'s OAuth token in `%USERPROFILE%\.gemini\antigravity-cli`.

### Prerequisites

- Windows 10 or 11
- Python ≥ 3.11 and `uv` on `PATH`
- `agy.exe` on `PATH`, already authenticated (run `agy` once interactively)

### Install

```powershell
cd $HOME\.gemini\extensions\antigravity-telegram-bridge
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

### What gets registered

`install.ps1` renders `windows/antigravity-telegram-bridge.task.xml` and registers it as
`AntigravityTelegramBridge`. The task declares:

| Setting | Value | Linux counterpart |
|---|---|---|
| Trigger | At logon, current user | `WantedBy=default.target` + `loginctl enable-linger` |
| `ExecutionTimeLimit` | `PT0S` (none) | no systemd equivalent needed |
| `RestartOnFailure` | every 5 min, up to 99 times | `Restart=on-failure`, `RestartSec=5s` |
| `MultipleInstancesPolicy` | `IgnoreNew` | systemd unit is `Type=simple`, one instance |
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
- **Stopping is not graceful.** See the warning in `docs/operations.md` under *Windows
  Scheduled Task Commands*.

Day-to-day start/stop/status/logs commands live in `docs/operations.md`.
````

- [ ] **Step 10: Verify the docs match reality**

Run each command block you wrote for Windows and confirm it behaves as documented. Specifically:

```powershell
Get-ScheduledTask -TaskName AntigravityTelegramBridge | Select-Object State
Invoke-RestMethod http://127.0.0.1:9100/health
```

Fix any drift between the docs and the actual output.

- [ ] **Step 11: Commit**

```bash
git add README.md docs/operations.md docs/deployment.md
git commit -m "docs: Windows setup, Scheduled Task operations, and non-uv install paths"
```

- [ ] **Step 12: Record the platform verification status**

Create `docs/platform-support.md`. This exists because Task 12's Linux gate was waived — the
gap must be visible to whoever maintains Linux, not buried in a plan file.

````markdown
# Platform Support Status

What is supported, and — more importantly — what has actually been *verified*.

Last updated: 2026-08-20 (branch `feat/windows-compatibility`)

## Summary

| Platform | Supported | Verified | How |
|---|---|---|---|
| Windows 10/11 | Yes | **Yes** | Full test suite run locally on Windows 11, Python 3.11 |
| Linux (systemd `--user`) | Yes | **No — see below** | Not run on this branch |
| macOS | No | No | Out of scope |

## ⚠️ Linux is unverified on this branch

The Windows compatibility work (`feat/windows-compatibility`) was developed and tested on
Windows only. The CI matrix in `.github/workflows/test.yml` covers `ubuntu-latest` across
Python 3.11–3.13, but **it had not been run at the time this branch was written** — the
verification gate was explicitly waived to unblock documentation work.

**Every Linux claim in this branch is reasoning from the code, not evidence from a run.**

### What that means in practice

The refactor moved all OS-specific logic behind `src/platform_compat/`. The Linux behavior is
intended to be byte-for-byte identical, and the POSIX backend contains the same calls the code
used before the split:

| Concern | Before | After (`_posix.py`) | Risk |
|---|---|---|---|
| Process group | `start_new_session=True` | same, via `spawn_kwargs()` | Low — literal move |
| Kill tree | `os.killpg(os.getpgid(pid), SIGKILL)` | same, via `kill_process_tree()` | Low — literal move, now `async` |
| Zombie reaping | `os.waitpid(-1, os.WNOHANG)` | same, via `reap_children()` | Low — literal move |
| RSS | `/proc/self/statm` | same, via `read_rss_bytes()` | Low — literal move |
| Signals | `loop.add_signal_handler` | same, via `install_stop_handlers()` | Low — literal move |
| Service control | `systemctl --user`, `journalctl` | same, via `service_*()` | Low — literal move |

Changes that are **not** literal moves, and therefore carry real risk on Linux:

1. **`antigravity-extension.json` now invokes the plugin tool via `uv run`.** Previously it
   ran `.venv/bin/python` directly. `uv` moves from an install-time to a runtime `PATH`
   requirement. If `uv` is not on `PATH` in the environment agy launches the tool from, the
   `bridge` tool stops working. `src/control.py`'s `setup` action reports this, but the
   failure mode is new.
2. **`_fetch_updates` now races the long-poll against the stop event.** This changes shutdown
   timing on Linux too — intended as an improvement (`SIGTERM` no longer waits out a 30s
   poll), but it is new control flow on a hot path.
3. **`save_state` retries `os.replace` on `PermissionError`.** On Linux this branch should
   never be taken. If it somehow is, the write now retries for ~750ms before raising.
4. **`_safe_chat_state` normalizes paths with `os.path.normcase`.** On Linux `normcase` is
   the identity function, so this should be a no-op — but it is on the security-relevant
   path that keeps `chat_dir` inside `chats_root`.
5. **Filename sanitization in `save_to_inbox`.** Behavior genuinely changes on Linux: names
   are now stripped to a single path segment and capped at 120 characters. This fixes a real
   path-traversal bug, but files land under different names than before.

### How to close the gap

```bash
git push -u origin feat/windows-compatibility
gh run list --branch feat/windows-compatibility --limit 1
```

All six matrix jobs (2 OSes × 3 Python versions) must pass. Until then, treat Linux as
**expected to work but unproven**, and do not merge to `main` on the strength of the Windows
run alone.

## Known platform gaps

These are design limitations, not bugs — recorded so they are not rediscovered:

| Gap | Platform | Detail |
|---|---|---|
| No graceful stop | Windows | `Stop-ScheduledTask` / `schtasks /End` terminate the process outright; `delete_webhook()` and the health-server close do not run. |
| No sandboxing | Windows | The systemd hardening directives have no Scheduled Task equivalent. The daemon runs with the full privileges of the signed-in user. |
| Stops at sign-out | Windows | The task uses an interactive token by design. Use a Linux host for unattended operation. |
| OOM-gate inert | macOS | `read_rss_bytes()` returns 0 without `/proc`, so `memory_healthy()` is always true. One reason macOS is out of scope rather than claimed. |
````

- [ ] **Step 13: Commit**

```bash
git add docs/platform-support.md
git commit -m "docs: record that Linux is unverified on this branch"
```

---

## Final Verification

- [ ] **Full suite on Windows**

```powershell
$env:PYTEST_DEBUG_TEMPROOT = "$PWD\.pytest_tmp"
uv run --no-sync pytest -q
```
Expected: `0 failed`. Record the number that passed.

- [ ] **The seam holds**

```powershell
Select-String -Path src\*.py -Pattern "sys\.platform", "/proc/", "killpg", "systemctl", "WNOHANG"
```
Expected: no matches. Every one of these now lives inside `src/platform_compat/`.

- [ ] **Linux is green in CI — WAIVED by the user on 2026-08-20**

Not run on this branch. `docs/platform-support.md` records the gap and enumerates which
changes are literal moves (low risk) versus genuinely new Linux behavior (real risk). Do not
merge to `main` on the strength of the Windows run alone.

- [ ] **Report honestly.** State which OS you verified locally, which came from CI, and anything you could not verify. If the `schtasks /End` cleanup gap or the sign-out limitation surprised you in practice, say so rather than leaving the docs as the only record.

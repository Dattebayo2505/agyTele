"""Windows platform primitives.

Every function here must also be importable on Linux — the contract
test loads this module on both platforms. Keep platform-only calls
inside function bodies, never at module scope.
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path

# subprocess.CREATE_NEW_PROCESS_GROUP / CREATE_NO_WINDOW are Windows-only
# attributes, so the literals are inlined rather than imported at module
# scope (this module must import on Linux too).
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_CONSOLE = 0x00000010
_TASKKILL_TIMEOUT_S = 10.0


def spawn_kwargs() -> dict[str, object]:
    """Extra kwargs for create_subprocess_exec so agy gets its own group."""
    return {"creationflags": _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW}


def no_window_kwargs() -> dict[str, object]:
    """Extra kwargs for short-lived helper subprocesses (no console flash)."""
    return {"creationflags": _CREATE_NO_WINDOW}


async def kill_process_tree(process: object) -> None:
    """Kill the child and every process it spawned.

    Windows has no process groups in the POSIX sense, so this shells out
    to taskkill /T, which walks the tree. agy spawns its own children and
    orphaning them on every timeout is exactly what the POSIX killpg call
    was written to avoid.
    """
    if getattr(process, "returncode", None) is not None:
        return
    killer = None
    try:
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/F", "/T", "/PID", str(process.pid),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
        await asyncio.wait_for(killer.wait(), timeout=_TASKKILL_TIMEOUT_S)
        ok = killer.returncode == 0
    except BaseException as exc:
        # taskkill unavailable, timed out or cancelled: never leak the killer itself.
        if killer is not None and killer.returncode is None:
            _kill_quietly(killer)
        _kill_quietly(process)
        if not isinstance(exc, Exception):  # cancellation / interpreter exit
            raise
        if killer is not None:
            try:
                await asyncio.wait_for(killer.wait(), timeout=2.0)
            except Exception:
                pass
        return
    if not ok and getattr(process, "returncode", None) is None:
        # Non-zero taskkill (e.g. access denied) — at least kill the direct child.
        _kill_quietly(process)


def _kill_quietly(process: object) -> None:
    try:
        process.kill()
    except Exception:
        pass


def reap_children() -> None:
    """No-op: Windows has no zombie processes to reap."""
    return None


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


def boot_time() -> float | None:
    """When the machine booted, as a Unix timestamp, or None if unknown."""
    try:
        import ctypes

        tick = ctypes.windll.kernel32.GetTickCount64
        tick.restype = ctypes.c_ulonglong
        return time.time() - tick() / 1000.0
    except Exception:
        return None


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
        try:
            loop.call_soon_threadsafe(callback)
        except RuntimeError:
            pass  # loop already closed during shutdown; nothing left to stop

    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError, RuntimeError):
            pass


TASK_NAME = "AntigravityTelegramBridge"


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["schtasks", *args],
        capture_output=True, text=True, errors="replace", check=False,
        creationflags=_CREATE_NO_WINDOW,
    )


def service_start() -> tuple[bool, str]:
    _schtasks("/Change", "/TN", TASK_NAME, "/ENABLE")
    res = _schtasks("/Run", "/TN", TASK_NAME)
    ok = res.returncode == 0
    return ok, (res.stdout + res.stderr).strip() or ("started" if ok else "failed")


def service_stop() -> tuple[bool, str]:
    # Disable the task first so the watchdog repetition trigger does not restart it,
    # then terminate the running instance with /End.
    _schtasks("/Change", "/TN", TASK_NAME, "/DISABLE")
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


def terminal_supported() -> bool:
    return True


def spawn_terminal(cwd: str, title: str, argv: list[str], env: dict[str, str]) -> None:
    """Open `argv` in a new terminal window without waiting for it."""
    wt = shutil.which("wt.exe")
    if wt:
        # wt treats ';' as its own command separator, so literal ones are escaped.
        def esc(text: str) -> str:
            return text.replace(";", "\\;")
        subprocess.Popen([wt, "-w", "new", "-d", esc(cwd), "--title", esc(title), *argv], env=env)
        return
    subprocess.Popen(
        ["cmd", "/k", *argv], cwd=cwd, env=env,
        creationflags=_CREATE_NEW_CONSOLE | _CREATE_NEW_PROCESS_GROUP,
    )

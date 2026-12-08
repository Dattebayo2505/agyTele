"""POSIX (Linux/macOS) platform primitives.

Every function here must also be importable on Windows — the contract
test loads this module on both platforms. Keep platform-only calls
inside function bodies, never at module scope.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path


def spawn_kwargs() -> dict[str, object]:
    """Extra kwargs for create_subprocess_exec so agy gets its own group."""
    return {"start_new_session": True}


def no_window_kwargs() -> dict[str, object]:
    """Extra kwargs for short-lived helper subprocesses (no-op on POSIX)."""
    return {}


async def kill_process_tree(process: object) -> None:
    """Kill the child and every process it spawned.

    The child is spawned with start_new_session, so its pgid equals its pid;
    killpg(pid) still reaches the group after the leader itself is gone.
    """
    if getattr(process, "returncode", None) is not None:
        return
    pid = getattr(process, "pid", None)
    if pid is not None:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
            return
        except (OSError, AttributeError):
            pass
        try:
            os.killpg(pid, signal.SIGKILL)
            return
        except (OSError, AttributeError):
            pass
    try:
        process.kill()
    except (OSError, AttributeError):
        pass


def reap_children() -> None:
    """Reap defunct children left by prior subprocess invocations.

    Never call this while asyncio subprocesses may be running: waitpid(-1)
    steals their exit statuses from the event loop's child watcher.
    """
    try:
        while True:
            pid, _status = os.waitpid(-1, os.WNOHANG)
            if pid == 0:
                break
    except (ChildProcessError, OSError, AttributeError):
        pass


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


def boot_time() -> float | None:
    """When the machine booted, as a Unix timestamp, or None if unknown (no /proc on macOS)."""
    try:
        with open("/proc/uptime", encoding="utf-8") as f:
            return time.time() - float(f.read().split()[0])
    except Exception:
        return None


def install_stop_handlers(loop: object, callback: object) -> None:
    """Invoke `callback` on SIGTERM/SIGINT."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, callback)
        except (NotImplementedError, RuntimeError, ValueError, OSError):
            pass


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


def terminal_supported() -> bool:
    return False


def spawn_terminal(cwd: str, title: str, argv: list[str], env: dict[str, str]) -> None:
    raise NotImplementedError("opening a terminal window is only supported on Windows")

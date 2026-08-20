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


def install_stop_handlers(loop: object, callback: object) -> None:
    """Invoke `callback` on SIGTERM/SIGINT."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, callback)
        except (NotImplementedError, RuntimeError, ValueError, OSError):
            pass

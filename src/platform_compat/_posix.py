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

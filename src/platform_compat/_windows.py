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

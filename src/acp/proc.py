"""Subprocess helpers shared by agent runners and the ACP client."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import suppress

from src.core import platform_compat as compat

LOG = logging.getLogger("antigravity_telegram_bridge")

# A single stream-json line larger than this is dropped (not fatal).
_MAX_LINE_BYTES = 8 * 1024 * 1024
_READ_CHUNK_BYTES = 65_536


async def iter_lines(
    stream: asyncio.StreamReader, *, max_line_bytes: int = _MAX_LINE_BYTES
) -> AsyncIterator[bytes]:
    """Yield newline-terminated lines without StreamReader's line-length limit.

    A line longer than `max_line_bytes` is discarded up to its newline and
    reading continues, so one huge event can never stall the pipe or hide
    the final `result` event.
    """
    buf = bytearray()
    discarding = False
    while True:
        chunk = await stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        start = 0
        while start < len(chunk):
            nl = chunk.find(b"\n", start)
            end = len(chunk) if nl < 0 else nl + 1
            if not discarding:
                buf += chunk[start:end]
                if len(buf) > max_line_bytes:
                    LOG.warning("agy output line exceeded %d bytes; dropped", max_line_bytes)
                    buf.clear()
                    discarding = True
            if nl < 0:
                break
            if discarding:
                discarding = False
            else:
                line = bytes(buf)
                buf.clear()
                yield line
            start = end
    if buf and not discarding:
        yield bytes(buf)


async def kill_tree(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        await compat.kill_process_tree(process)
    except Exception as exc:  # noqa: BLE001 - best effort, fall back below
        LOG.debug("kill_process_tree failed: %s", exc)
    if process.returncode is None:
        with suppress(ProcessLookupError, OSError):
            process.kill()

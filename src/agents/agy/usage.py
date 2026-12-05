"""Async, TTL-cached reader for `agy usage --json` (agy >= 1.5.22).

Shared by the `/usage` command and the per-turn usage footer so both read
quota from agy itself instead of third-party cache files.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from src.core import platform_compat as compat

LOG = logging.getLogger("antigravity_telegram_bridge")

DEFAULT_TTL_S = 60.0
_FETCH_TIMEOUT_S = 15.0


@dataclass(frozen=True)
class UsageBucket:
    group: str  # e.g. "Gemini Models"
    group_description: str  # e.g. "Models within this group: Gemini 4 Hydrogen"
    id: str  # e.g. "gemini-weekly", "gemini-5h"
    name: str  # e.g. "Weekly Limit Remaining"
    window: str  # e.g. "weekly", "5h"
    remaining_fraction: float | None  # 0.0–1.0, None when agy omits it
    reset_time: str  # ISO-8601 (UTC "Z") or ""


def _str(val: object) -> str:
    return val if isinstance(val, str) else ""


def parse_usage_json(raw: str | bytes | dict[str, Any]) -> list[UsageBucket]:
    """Parse agy's usage JSON into buckets; malformed input yields ``[]``."""
    data: object = raw
    if isinstance(raw, (str, bytes)):
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return []
    if not isinstance(data, dict):
        return []
    command = data.get("command")
    payload = command.get("data") if isinstance(command, dict) else None
    groups = payload.get("groups") if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        return []

    buckets: list[UsageBucket] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        raw_buckets = group.get("buckets")
        if not isinstance(raw_buckets, list):
            continue
        for b in raw_buckets:
            if not isinstance(b, dict):
                continue
            frac = b.get("remaining_fraction")
            if isinstance(frac, bool) or not isinstance(frac, (int, float)):
                frac_val = None
            else:
                frac_val = max(0.0, min(1.0, float(frac)))
            buckets.append(UsageBucket(
                group=_str(group.get("name")),
                group_description=_str(group.get("description")),
                id=_str(b.get("id")),
                name=_str(b.get("name")),
                window=_str(b.get("window")),
                remaining_fraction=frac_val,
                reset_time=_str(b.get("reset_time")),
            ))
    return buckets


# Keyed by agy_path: (monotonic stamp taken after the fetch, buckets or None).
_cache: dict[str, tuple[float, list[UsageBucket] | None]] = {}
_locks: dict[str, asyncio.Lock] = {}


def clear_cache() -> None:
    """Drop cached results (used by tests)."""
    _cache.clear()
    _locks.clear()


async def _run_usage(agy_path: str, timeout: float) -> list[UsageBucket] | None:
    exe = shutil.which(agy_path) or agy_path
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "usage", "--json",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            **compat.no_window_kwargs(),
        )
    except (OSError, ValueError) as err:
        LOG.debug("agy usage spawn failed: %s", err)
        return None
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except BaseException as err:
        # Covers timeout and caller cancellation alike: never leave agy running.
        with suppress(ProcessLookupError):
            proc.kill()
        with suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        if isinstance(err, asyncio.TimeoutError):
            LOG.debug("agy usage timed out after %.0fs", timeout)
            return None
        raise
    if proc.returncode != 0:
        LOG.debug("agy usage exited %s", proc.returncode)
        return None
    return parse_usage_json(stdout.decode("utf-8", errors="replace"))


async def fetch_usage(
    agy_path: str = "agy",
    *,
    ttl: float = DEFAULT_TTL_S,
    force_refresh: bool = False,
    timeout: float = _FETCH_TIMEOUT_S,
) -> list[UsageBucket] | None:
    """Return quota buckets from `agy usage --json`, or None when unavailable.

    Results (including failures) are cached per ``agy_path`` for ``ttl``
    seconds, and concurrent callers share one subprocess.
    """
    def _cached() -> tuple[float, list[UsageBucket] | None] | None:
        hit = _cache.get(agy_path)
        if hit is not None and not force_refresh and (time.monotonic() - hit[0]) < ttl:
            return hit
        return None

    hit = _cached()
    if hit is not None:
        return hit[1]
    lock = _locks.setdefault(agy_path, asyncio.Lock())
    async with lock:
        # Another caller may have refreshed while we waited for the lock.
        hit = _cached()
        if hit is not None:
            return hit[1]
        result = await _run_usage(agy_path, timeout)
        _cache[agy_path] = (time.monotonic(), result)
        return result

"""Async, TTL-cached reader for `agy usage --json` (agy >= 1.5.22).

Shared by the `/usage` command and the per-turn usage footer so both read
quota from agy itself instead of third-party cache files.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.agents.base import QuotaWindow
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
_last_good: dict[str, tuple[float, list[UsageBucket]]] = {}
_locks: dict[str, asyncio.Lock] = {}


def clear_cache() -> None:
    """Drop cached results (used by tests)."""
    _cache.clear()
    _last_good.clear()
    _locks.clear()


def last_known(agy_path: str, max_age: float) -> list[UsageBucket] | None:
    """The most recent successful fetch for ``agy_path`` if under ``max_age`` seconds old."""
    hit = _last_good.get(agy_path)
    if hit is None or (time.monotonic() - hit[0]) >= max_age:
        return None
    return hit[1]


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
        now = time.monotonic()
        _cache[agy_path] = (now, result)
        if result is not None:
            _last_good[agy_path] = (now, result)
        return result


# ── Quota text for /usage and the per-turn footer ──────────────────────────────

_MODEL_FAMILIES = ("claude", "gpt", "gemini")
_FAMILY_LABELS = {"claude": "Claude", "gpt": "GPT", "gemini": "Gemini"}
_WINDOW_LABELS = {"weekly": "weekly", "5h": "5-hour"}


def _normalize_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def format_reset_countdown(reset_time_str: str, fallback_refreshes_in: str = "") -> str:
    """Compute remaining time until quota reset (e.g. '4h33m', '50m', '1d2h')."""
    if reset_time_str and isinstance(reset_time_str, str):
        try:
            dt = datetime.fromisoformat(reset_time_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                # agy reports UTC; a naive timestamp can't be subtracted from an aware one.
                dt = dt.replace(tzinfo=timezone.utc)
            diff_s = int((dt - datetime.now(timezone.utc)).total_seconds())
            if diff_s <= 0:
                return ""
            minutes = (diff_s + 59) // 60
            if minutes < 60:
                return f"{minutes}m"
            hours = minutes // 60
            mins = minutes % 60
            if hours >= 24:
                days = hours // 24
                rem_hours = hours % 24
                return f"{days}d{rem_hours}h" if rem_hours else f"{days}d"
            return f"{hours}h{mins}m" if mins else f"{hours}h"
        except Exception:
            pass
    if fallback_refreshes_in and isinstance(fallback_refreshes_in, str):
        return fallback_refreshes_in.replace(" ", "")
    return ""


def model_family(model_name: str) -> str:
    """Quota family for a model; unset/unknown models follow agy's Gemini default."""
    norm = _normalize_key(model_name)
    return next((f for f in _MODEL_FAMILIES if f in norm), "gemini")


def quota_label(family: str, window: str = "") -> str:
    """Names the limit the footer percentage belongs to, e.g. "Gemini weekly quota"."""
    words = [_FAMILY_LABELS.get(family, family.capitalize()), _WINDOW_LABELS.get(window, window), "quota"]
    return " ".join(w for w in words if w)


def quota_text(used_pct: int, countdown: str, label: str = "quota") -> str:
    if countdown:
        return f"{label}: {used_pct}% used (resets in {countdown})"
    return f"{label}: {used_pct}% used"


def _reset_passed(reset_time_str: object) -> bool:
    """True when a cache entry's reset time is already behind us, so its percentage is outdated."""
    if not reset_time_str or not isinstance(reset_time_str, str):
        return False
    try:
        dt = datetime.fromisoformat(reset_time_str.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt <= datetime.now(timezone.utc)


def quota_from_buckets(buckets: list[UsageBucket], model_name: str) -> str:
    """Most constraining `agy usage` bucket for the model's family, as footer text."""
    family = model_family(model_name)
    matching = [
        b for b in buckets
        if b.remaining_fraction is not None
        and family in _normalize_key(f"{b.group} {b.group_description} {b.id}")
    ]
    if not matching:
        return ""
    bucket = min(matching, key=lambda b: b.remaining_fraction)
    used_pct = max(0, min(100, round((1.0 - bucket.remaining_fraction) * 100)))
    return quota_text(
        used_pct, format_reset_countdown(bucket.reset_time), quota_label(family, bucket.window)
    )


def remaining_pct(entry: object) -> float | None:
    if not isinstance(entry, dict):
        return None
    rem = entry.get("remaining_percentage")
    if isinstance(rem, bool) or not isinstance(rem, (int, float)):
        return None
    return float(rem)


def quota_from_cache_file(cache_path: Path, model_name: str) -> str:
    """Fallback: third-party `real_quota_cache.json`, matched within the model's family only."""
    if not cache_path.exists():
        return ""
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    raw_models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(raw_models, dict):
        return ""
    models = {
        _normalize_key(str(k)): v for k, v in raw_models.items() if remaining_pct(v) is not None
    }
    if not models:
        return ""
    norm_model = _normalize_key(model_name)
    quota_info = None
    if norm_model:
        # 1. Exact match
        quota_info = models.get(norm_model)
        # 2. Substring match
        if not quota_info:
            for k, v in models.items():
                if k and (norm_model in k or k in norm_model):
                    quota_info = v
                    break
    # 3. Family match (no cross-family fallback: another model's quota is misleading)
    if not quota_info:
        family = model_family(model_name)
        family_matches = [v for k, v in models.items() if family in k]
        if family_matches:
            quota_info = min(family_matches, key=remaining_pct)
    if not quota_info or _reset_passed(quota_info.get("reset_time")):
        return ""
    used_pct = max(0, min(100, round(100 - remaining_pct(quota_info))))
    countdown = format_reset_countdown(
        quota_info.get("reset_time", ""), quota_info.get("refreshes_in", "")
    )
    return quota_text(used_pct, countdown, quota_label(model_family(model_name)))


def to_windows(buckets: list[UsageBucket]) -> list[QuotaWindow]:
    """Agent-neutral /usage lines from agy's buckets."""
    return [
        QuotaWindow(
            group=b.group,
            name=b.name or b.id or "?",
            remaining_fraction=b.remaining_fraction,
            reset_time=b.reset_time,
        )
        for b in buckets
    ]

"""Dynamic model discovery from agy CLI."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import threading
import time

from src.core import platform_compat as compat
from src.core.state import is_valid_model

LOG = logging.getLogger("antigravity_telegram_bridge")

# agy's everyday agentic default since agy 1.5.x / Gemini 4 GA (2026-11-12).
DEFAULT_MODEL = "gemini-4-hydrogen"

# Shown only when `agy models` cannot be run. agy lists pre-suffixed
# `<base>-<effort>` slugs, so the fallbacks follow the same shape.
FALLBACK_MODELS: list[tuple[str, str]] = [
    ("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)"),
    ("gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen (XHigh)"),
    ("gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)"),
    ("gemini-4-hydrogen-low", "Gemini 4 Hydrogen (Low)"),
    ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
    ("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
    ("gemini-4-carbon-high", "Gemini 4 Carbon (High)"),
    ("gemini-4-carbon-medium", "Gemini 4 Carbon (Medium)"),
    ("gemini-3.8-flash-high", "Gemini 3.8 Flash (High)"),
    ("gemini-3.8-flash-medium", "Gemini 3.8 Flash (Medium)"),
    ("gemini-3.8-flash-low", "Gemini 3.8 Flash (Low)"),
    ("claude-sonnet-5-5-high", "Claude Sonnet 5.5 (High)"),
    ("claude-opus-5-5-high", "Claude Opus 5.5 (High)"),
    ("claude-opus-5-5-max", "Claude Opus 5.5 (Max)"),
    ("gemini-pro-orchestrator", "Orchestrator"),
]

_CACHE_TTL_S = 300.0  # 5 minutes
_SUBPROCESS_TIMEOUT_S = 10.0

# Keyed by agy_path: (monotonic stamp taken after the subprocess finished, models).
_cache: dict[str, tuple[float, list[tuple[str, str]]]] = {}
_cache_lock = threading.Lock()
# asyncio.Lock binds to the loop that first contends it, so locks are per (loop, agy_path).
_async_locks: dict[tuple[int, str], asyncio.Lock] = {}

_ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
_FETCHING_MARKER = "fetching available models..."
_HEADER_WORDS = frozenset({
    "model", "models", "id", "model_id", "model-id", "name", "slug",
    "display", "display_name", "description", "available",
})


def clear_cache() -> None:
    """Drop cached model lists (used by tests)."""
    with _cache_lock:
        _cache.clear()
    _async_locks.clear()


def _accept_id(model_id: str) -> bool:
    return is_valid_model(model_id) and model_id.lower() not in _HEADER_WORDS


def parse_models_output(output: str) -> list[tuple[str, str]]:
    """Parse output from `agy models` into (model_id, display_name) pairs."""
    models: list[tuple[str, str]] = []
    clean = _ANSI_ESCAPE_RE.sub("", output.replace("\r", "\n"))
    for line in clean.splitlines():
        line = line.strip()
        if not line:
            continue
        idx = line.lower().rfind(_FETCHING_MARKER)
        if idx != -1:
            line = line[idx + len(_FETCHING_MARKER):].strip()
        # Some agy builds render the list as a bullet list ("* gemini-...").
        if line.startswith("* "):
            line = line[2:].strip()
        if not line or line.endswith(":"):
            continue
        parts = re.split(r"\s{2,}|\t+", line, maxsplit=1)
        if len(parts) == 2:
            model_id, display_name = parts[0].strip(), parts[1].strip()
            if _accept_id(model_id):
                models.append((model_id, display_name or model_id))
            continue
        model_id = parts[0].strip()
        if _accept_id(model_id):
            models.append((model_id, model_id))
            continue
        # Single-space fallback: only trust it for hyphenated slugs so prose
        # lines like "invalid model with spaces" are not mistaken for IDs.
        head, _, rest = line.partition(" ")
        if "-" in head and _accept_id(head) and rest.strip():
            models.append((head, rest.strip()))
    return models


def _cached(agy_path: str, force_refresh: bool) -> list[tuple[str, str]] | None:
    if force_refresh:
        return None
    with _cache_lock:
        hit = _cache.get(agy_path)
    if hit is not None and (time.monotonic() - hit[0]) < _CACHE_TTL_S:
        return list(hit[1])
    return None


def get_available_models(agy_path: str = "agy", force_refresh: bool = False) -> list[tuple[str, str]]:
    """Fetch available models from `agy models` with TTL cache and fallback."""
    hit = _cached(agy_path, force_refresh)
    if hit is not None:
        return hit

    exe = shutil.which(agy_path) or agy_path
    try:
        # The spinner emits Braille glyphs, which crash non-UTF-8 Windows locales.
        res = subprocess.run(
            [exe, "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=_SUBPROCESS_TIMEOUT_S,
            check=False,
            **compat.no_window_kwargs(),
        )
        if res.returncode == 0 and res.stdout:
            parsed = parse_models_output(res.stdout)
            if parsed:
                with _cache_lock:
                    _cache[agy_path] = (time.monotonic(), parsed)
                return list(parsed)
        LOG.warning("agy models returned code %s or no parsable models", res.returncode)
    except Exception as e:
        LOG.warning("Failed to run agy models: %s", type(e).__name__)

    with _cache_lock:
        stale = _cache.get(agy_path)
    if stale:
        return list(stale[1])
    return list(FALLBACK_MODELS)


async def get_available_models_async(agy_path: str = "agy", force_refresh: bool = False) -> list[tuple[str, str]]:
    """Async wrapper: runs the subprocess in a thread; concurrent callers share one run."""
    hit = _cached(agy_path, force_refresh)
    if hit is not None:
        return hit
    started = time.monotonic()
    key = (id(asyncio.get_running_loop()), agy_path)
    lock = _async_locks.setdefault(key, asyncio.Lock())
    async with lock:
        # Another caller may have refreshed the cache while we waited; a forced
        # refresh only accepts a result produced after this call began.
        with _cache_lock:
            entry = _cache.get(agy_path)
        if entry is not None and (entry[0] >= started or not force_refresh):
            hit = _cached(agy_path, False)
            if hit is not None:
                return hit
        return await asyncio.to_thread(get_available_models, agy_path, force_refresh)

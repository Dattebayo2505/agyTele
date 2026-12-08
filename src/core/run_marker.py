"""Tells a deliberate start or restart apart from a crash recovery.

The daemon writes `running.json` next to state.json when it starts and removes
it on a clean stop. The stop scripts and the plugin `stop` action also remove
it, because they may hard-kill the process (`taskkill /F`) before it can clean
up. So at startup:

- no marker → the last run was stopped on purpose (or never ran): fresh start;
- a marker older than the machine's boot → the last run ended with a reboot:
  fresh start;
- otherwise the last run died without stopping (crash, memory self-restart,
  restart-on-failure): keep the chats as they were.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from src.core.state import DEFAULT_STATE_PATH

LOG = logging.getLogger(__name__)

MARKER_NAME = "running.json"


def marker_path(state_path: Path) -> Path:
    return state_path.with_name(MARKER_NAME)


def default_marker_path() -> Path:
    """The marker for the state file the daemon uses (`AGY_BRIDGE_STATE` or the default)."""
    return marker_path(Path(os.environ.get("AGY_BRIDGE_STATE") or DEFAULT_STATE_PATH))


def _started_at(path: Path) -> float | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    value = raw.get("started_at") if isinstance(raw, dict) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def is_fresh_start(path: Path, boot_time: float | None) -> bool:
    """True unless `path` shows a run that died without a clean stop since the last boot."""
    if not path.exists():
        return True
    started = _started_at(path)
    if started is None:
        # Unreadable marker: a run was going, but when is unknown, so treat it as a crash.
        return False
    return boot_time is not None and started < boot_time


def write_marker(path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": os.getpid(), "started_at": time.time()}), encoding="utf-8")
    except OSError as err:
        LOG.warning("could not write run marker %s: %s", path, err)


def clear_marker(path: Path) -> None:
    """Remove the marker; a lock held by an AV scanner gets a few retries."""
    for attempt in range(5):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
        except OSError as err:
            LOG.warning("could not remove run marker %s: %s", path, err)
            return
    LOG.warning("could not remove run marker %s: still locked", path)

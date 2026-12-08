"""Thin wrapper over the `claude` CLI's background-session commands.

Parsing is pure and lives at module level so it can be tested against captured
output; process handling is added by the async wrapper below.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

LOG = logging.getLogger(__name__)

_BACKGROUNDED_RE = re.compile(r"backgrounded\s*·\s*([0-9a-f]{8})")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
_REMOTE_URL_RE = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9_-]+")


class LauncherError(Exception):
    """Failure whose str() is a short reason safe to show the user."""


class NotTrustedError(LauncherError):
    """The target folder has not been trusted in an interactive claude run."""


@dataclass(frozen=True)
class LaunchedSession:
    pid: int | None
    short_id: str  # "" for interactive sessions
    session_id: str
    name: str
    cwd: str
    kind: str  # "background" | "interactive"
    status: str  # "busy" | "idle" | ""
    state: str  # "working" | "done" | "blocked" | ""
    started_at: datetime | None


def clean_env(environ: Mapping[str, str]) -> dict[str, str]:
    """Drop variables that make a child claude think it runs inside another agent."""
    return {
        k: v for k, v in environ.items()
        if k != "AI_AGENT" and not k.startswith("CLAUDE")
    }


def _str(val: object) -> str:
    return val if isinstance(val, str) else ""


def _parse_entry(item: dict) -> LaunchedSession | None:
    kind, session_id = _str(item.get("kind")), _str(item.get("sessionId"))
    if not kind or not session_id:
        return None
    pid = item.get("pid")
    started = item.get("startedAt")
    started_at = None
    if isinstance(started, (int, float)) and not isinstance(started, bool):
        try:
            started_at = datetime.fromtimestamp(started / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            started_at = None
    return LaunchedSession(
        pid=pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
        short_id=_str(item.get("id")),
        session_id=session_id,
        name=_str(item.get("name")),
        cwd=_str(item.get("cwd")),
        kind=kind,
        status=_str(item.get("status")),
        state=_str(item.get("state")),
        started_at=started_at,
    )


def parse_agents_json(text: str) -> list[LaunchedSession]:
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, list):
        raise LauncherError("unexpected output from claude agents")
    sessions: list[LaunchedSession] = []
    skipped = False
    for item in data:
        parsed = _parse_entry(item) if isinstance(item, dict) else None
        if parsed is None:
            skipped = True
        else:
            sessions.append(parsed)
    if skipped:
        LOG.warning("claude agents: skipped unusable entries: %.200s", text)
    return sessions


def parse_backgrounded(stdout: str) -> str | None:
    m = _BACKGROUNDED_RE.search(stdout)
    return m.group(1) if m else None


def extract_remote_url(text: str) -> str | None:
    """Last Remote Control URL in raw `claude logs` output, which redraws frames."""
    found = _REMOTE_URL_RE.findall(_ANSI_RE.sub("", text))
    return found[-1] if found else None


def build_start_argv(claude: str, name: str) -> list[str]:
    # A bare --remote-control would swallow the next token, so the name is explicit.
    return [claude, "--bg", "--name", name, "--remote-control", name]

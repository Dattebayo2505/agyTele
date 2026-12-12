"""When a Claude Code session last did anything, read from its transcript file.

Claude Code appends to ``<config dir>/projects/<encoded cwd>/<session id>.jsonl``
on every turn, whether the turn came from a terminal, the bridge or Remote
Control on the phone, so the file's mtime is the one activity signal they share.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

# Only plain id tokens reach the glob, so an id can't add wildcards or path parts.
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9-]{1,128}")


def _config_dir() -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env) if env else Path.home() / ".claude"


def last_activity(session_id: str) -> float | None:
    """Wall-clock mtime of the session's newest transcript, or None when unknown. Blocking."""
    if not _SESSION_ID_RE.fullmatch(session_id):
        return None
    newest: float | None = None
    try:
        # Globbing every project folder avoids re-deriving Claude's cwd encoding.
        for path in (_config_dir() / "projects").glob(f"*/{session_id}.jsonl"):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if newest is None or mtime > newest:
                newest = mtime
    except OSError:
        return None
    return newest

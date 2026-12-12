"""When a Claude Code session last did anything, and what it is about, read from its transcript file.

Claude Code appends to ``<config dir>/projects/<encoded cwd>/<session id>.jsonl``
on every turn, whether the turn came from a terminal, the bridge or Remote
Control on the phone, so the file's mtime is the one activity signal they share.
"""
from __future__ import annotations

import json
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


_TITLE_CACHE: dict[tuple[str, int, int], tuple[str | None, str | None]] = {}
_TITLE_CACHE_MAX = 256
# A Windows drive path or a POSIX absolute path as the prompt's first token.
_LEADING_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|/)\S*")


def _tidy(text: str) -> str | None:
    text = " ".join(text.split())
    m = _LEADING_PATH_RE.match(text)
    if m:
        base = re.split(r"[\\/]", m.group(0).rstrip("\\/"))[-1]
        text = (base + text[m.end():]).strip()
    return text or None


def _first_prompt(obj: dict) -> str | None:
    if obj.get("type") != "user" or obj.get("isMeta"):
        return None
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    # Lists are tool results or skill text; a leading `<` marks command and caveat wrappers.
    if not isinstance(content, str) or content.lstrip().startswith("<"):
        return None
    return _tidy(content)


def _read_title(path: Path) -> tuple[str | None, str | None]:
    """The newest ai-title and the first real prompt in one transcript file."""
    ai_title: str | None = None
    prompt: str | None = None
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                wants_ai = '"ai-title"' in line
                wants_prompt = prompt is None and '"user"' in line
                if not (wants_ai or wants_prompt):
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if wants_ai and obj.get("type") == "ai-title" and isinstance(obj.get("aiTitle"), str):
                    ai_title = _tidy(obj["aiTitle"]) or ai_title
                if wants_prompt:
                    prompt = _first_prompt(obj)
    except OSError:
        pass
    return ai_title, prompt


def session_title(session_id: str, *, prompt_fallback: bool = True) -> str | None:
    """What the session is about: its newest ai-title, else its first real prompt. Blocking.

    Launcher sessions repeat the folder name in their custom-title lines, so those are ignored.
    Pass ``prompt_fallback=False`` to get the ai-title only.
    """
    if not _SESSION_ID_RE.fullmatch(session_id):
        return None
    newest: tuple[Path, os.stat_result] | None = None
    try:
        for path in (_config_dir() / "projects").glob(f"*/{session_id}.jsonl"):
            try:
                st = path.stat()
            except OSError:
                continue
            if newest is None or st.st_mtime_ns > newest[1].st_mtime_ns:
                newest = (path, st)
    except OSError:
        return None
    if newest is None:
        return None
    path, st = newest
    key = (str(path), st.st_mtime_ns, st.st_size)
    parts = _TITLE_CACHE.get(key)
    if parts is None:
        parts = _read_title(path)
        if len(_TITLE_CACHE) >= _TITLE_CACHE_MAX:
            _TITLE_CACHE.clear()
        _TITLE_CACHE[key] = parts
    ai_title, prompt = parts
    return ai_title or (prompt if prompt_fallback else None)

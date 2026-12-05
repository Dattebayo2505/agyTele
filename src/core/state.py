"""Atomic JSON-backed bridge state at ~/.antigravity/bridge/state.json.

Per-chat state tracks the chat working directory, whether a session exists,
model/mode overrides, and turn count. agy resumes sessions by cwd/project,
so we do not store opaque session UUIDs.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from src.core.options import (
    is_valid_conversation_id,
    is_valid_duration,
    is_valid_effort,
    normalize_mode,
)

# Defense against state.json tampering: chat_dir paths must look like a tail
# segment we generated ourselves (digits/letters/underscores/dashes, no slashes,
# no '..'). Real chat_ids are integers, so the dir name is the stringified id.
_CHAT_DIR_RE = re.compile(r"^-?[0-9]+$")

# Per-chat overrides have to be argv-safe. The regex rejects any character
# that's not strictly needed for valid model identifiers (e.g. "gemini-3.5-flash").
# Crucially it forbids a leading `-` so a tampered state file can't inject flags.
_MODEL_RE = re.compile(r"^[a-zA-Z0-9._][a-zA-Z0-9._\-]*$")

# Bounds a tampered/oversized state file; the projects list is display-only.
_MAX_PROJECTS = 50


@dataclass
class ChatState:
    chat_dir: str  # absolute path; verified-on-load to be under chats_root
    has_session: bool = False  # True after first successful agy turn
    model: str = ""  # "" → use cfg.agy.model
    mode: str = ""  # "" → use cfg.agy.mode; values: "auto" | "accept-edits" | "plan"
    photo_enabled: bool = True  # toggle for photo processing
    turn_count: int = 0  # successful turns served on this chat
    effort: str = "" # "low", "medium", "high", "xhigh", "max"
    print_timeout: str = "" # e.g. "30m"
    conversation_id: str = "" # UUID of the currently selected conversation
    projects: list[dict[str, str]] = field(default_factory=list) # [{'id': '...', 'snippet': '...'}]

@dataclass
class State:
    last_update_id: int = 0
    chats: dict[int, ChatState] = field(default_factory=dict)


def is_valid_model(name: str) -> bool:
    return bool(name) and bool(_MODEL_RE.match(name))


def _safe_model(raw: object) -> str:
    if not isinstance(raw, str) or not raw:
        return ""
    return raw if _MODEL_RE.match(raw) else ""


def _safe_mode(raw: object) -> str:
    # Legacy "code" is stored as its canonical "auto"; invalid values reset to default.
    return normalize_mode(raw) or ""


def _safe_turn_count(raw: object) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return 0


def _safe_bool(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    return True


def _safe_effort(raw: object) -> str:
    return raw if isinstance(raw, str) and is_valid_effort(raw) else ""


def _safe_print_timeout(raw: object) -> str:
    # Stored as typed ("100"); the runner normalizes it to an agy duration flag.
    if isinstance(raw, str) and raw and is_valid_duration(raw):
        return raw
    return ""


def _safe_conversation_id(raw: object) -> str:
    return raw if is_valid_conversation_id(raw) else ""


def _safe_chat_dir(chats_root: Path, raw: object) -> str | None:
    """Resolved chat_dir if it is a generated per-chat dir or an existing project dir."""
    if not isinstance(raw, str) or not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        return None
    try:
        resolved = p.resolve()
        root = chats_root.resolve()
        # Case 1: default per-chat directory, a direct child of chats_root.
        if (
            os.path.normcase(str(resolved.parent)) == os.path.normcase(str(root))
            and _CHAT_DIR_RE.match(resolved.name)
        ):
            return str(resolved)
        # Case 2: custom project directory; filesystem roots are never a workspace.
        if resolved != resolved.parent and resolved.is_dir():
            return str(resolved)
    except (ValueError, OSError, RuntimeError):
        return None
    return None


def _safe_projects(raw: object) -> list[dict[str, str]]:
    projects: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return projects
    for rp in raw:
        if len(projects) >= _MAX_PROJECTS:
            break
        if not isinstance(rp, dict):
            continue
        pid = rp.get("id", "")
        snippet = rp.get("snippet", "")
        if is_valid_conversation_id(pid) and isinstance(snippet, str):
            projects.append({"id": pid, "snippet": snippet[:200]})
    return projects


def _safe_chat_state(chats_root: Path, raw: dict) -> ChatState | None:
    chat_dir = _safe_chat_dir(chats_root, raw.get("chat_dir"))
    if chat_dir is None:
        return None
    has_session = raw.get("has_session", False)
    return ChatState(
        chat_dir=chat_dir,
        # Only a real JSON bool counts; "false" must not become True.
        has_session=has_session if isinstance(has_session, bool) else False,
        model=_safe_model(raw.get("model", "")),
        mode=_safe_mode(raw.get("mode", "")),
        photo_enabled=_safe_bool(raw.get("photo_enabled", True)),
        turn_count=_safe_turn_count(raw.get("turn_count", 0)),
        effort=_safe_effort(raw.get("effort", "")),
        print_timeout=_safe_print_timeout(raw.get("print_timeout", "")),
        conversation_id=_safe_conversation_id(raw.get("conversation_id", "")),
        projects=_safe_projects(raw.get("projects", [])),
    )


def _safe_last_update_id(raw: object) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return 0


def load_state(path: Path, chats_root: Path) -> State:
    if not path.exists():
        return State()
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return State()
    if not isinstance(raw, dict):
        return State()
    chats_raw = raw.get("chats")
    if not isinstance(chats_raw, dict):
        chats_raw = {}
    chats: dict[int, ChatState] = {}
    for k, v in chats_raw.items():
        try:
            chat_id = int(k)
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict):
            continue
        cs = _safe_chat_state(chats_root, v)
        if cs is not None:
            chats[chat_id] = cs
    return State(
        last_update_id=_safe_last_update_id(raw.get("last_update_id", 0)),
        chats=chats,
    )


def _serialize_state(state: State) -> str:
    payload = {
        "last_update_id": state.last_update_id,
        "chats": {str(k): asdict(v) for k, v in list(state.chats.items())},
    }
    return json.dumps(payload, indent=2)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{secrets.token_hex(4)}")
    tmp.write_text(text, encoding="utf-8")
    # os.replace is atomic, but on Windows an AV scanner or the search
    # indexer can hold the destination open for a few milliseconds, which
    # surfaces as PermissionError/WinError 5. This runs on every turn, so
    # a transient lock must not lose the write.
    last_err: Exception | None = None
    try:
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as err:
                last_err = err
                time.sleep(0.02 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def save_state(path: Path, state: State) -> None:
    _write_atomic(path, _serialize_state(state))


# Per (event loop, state path): asyncio.Lock binds to the loop that first contends it.
_save_locks: dict[tuple[int, str], asyncio.Lock] = {}


async def async_save_state(path: Path, state: State) -> None:
    """Snapshot state on the event loop, then write it in a worker thread.

    Serializing here means the worker never iterates dicts that coroutines are
    mutating, and the FIFO per-path lock keeps an older snapshot from
    overwriting a newer one.
    """
    text = _serialize_state(state)
    key = (id(asyncio.get_running_loop()), os.path.normcase(str(path)))
    lock = _save_locks.setdefault(key, asyncio.Lock())
    async with lock:
        await asyncio.to_thread(_write_atomic, path, text)

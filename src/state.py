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

# Defense against state.json tampering: chat_dir paths must look like a tail
# segment we generated ourselves (digits/letters/underscores/dashes, no slashes,
# no '..'). Real chat_ids are integers, so the dir name is the stringified id.
_CHAT_DIR_RE = re.compile(r"^-?[0-9]+$")

# Per-chat overrides have to be argv-safe. The regex rejects any character
# that's not strictly needed for valid model identifiers (e.g. "gemini-3.5-flash").
# Crucially it forbids a leading `-` so a tampered state file can't inject flags.
_MODEL_RE = re.compile(r"^[a-zA-Z0-9._][a-zA-Z0-9._\-]*$")

_ALLOWED_MODES = frozenset({"", "code", "plan"})


@dataclass
class ChatState:
    chat_dir: str  # absolute path; verified-on-load to be under chats_root
    has_session: bool = False  # True after first successful agy turn
    model: str = ""  # "" → use cfg.agy.model
    mode: str = ""  # "" → use cfg.agy.mode; values: "code" | "plan"
    photo_enabled: bool = True  # toggle for photo processing
    turn_count: int = 0  # successful turns served on this chat
    effort: str = "" # "low", "medium", "high"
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
    if isinstance(raw, str) and raw in _ALLOWED_MODES:
        return raw
    return ""


def _safe_turn_count(raw: object) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return 0


def _safe_bool(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    return True


def _safe_chat_state(chats_root: Path, raw: dict) -> ChatState | None:
    chat_dir = raw.get("chat_dir")
    if not isinstance(chat_dir, str) or not chat_dir:
        return None
    p = Path(chat_dir)
    is_valid_dir = False
    try:
        # Case 1: Default per-chat directory under chats_root
        resolved = os.path.normcase(str(p.resolve()))
        root = os.path.normcase(str(chats_root.resolve()))
        try:
            Path(resolved).relative_to(Path(root))
            if _CHAT_DIR_RE.match(p.name):
                is_valid_dir = True
        except ValueError:
            pass

        # Case 2: Custom project directory (must be absolute and an existing directory)
        if not is_valid_dir and p.is_absolute() and p.is_dir():
            is_valid_dir = True
    except (ValueError, OSError):
        return None

    if not is_valid_dir:
        return None
    raw_projects = raw.get("projects", [])
    projects = []
    if isinstance(raw_projects, list):
        for rp in raw_projects:
            if isinstance(rp, dict):
                pid = rp.get("id", "")
                snippet = rp.get("snippet", "")
                if isinstance(pid, str) and isinstance(snippet, str) and pid:
                    projects.append({"id": pid, "snippet": snippet})

    return ChatState(
        chat_dir=str(p),
        has_session=bool(raw.get("has_session", False)),
        model=_safe_model(raw.get("model", "")),
        mode=_safe_mode(raw.get("mode", "")),
        photo_enabled=_safe_bool(raw.get("photo_enabled", True)),
        turn_count=_safe_turn_count(raw.get("turn_count", 0)),
        effort=raw.get("effort", "") if isinstance(raw.get("effort"), str) else "",
        print_timeout=raw.get("print_timeout", "") if isinstance(raw.get("print_timeout"), str) else "",
        conversation_id=raw.get("conversation_id", "") if isinstance(raw.get("conversation_id"), str) else "",
        projects=projects,
    )


def load_state(path: Path, chats_root: Path) -> State:
    if not path.exists():
        return State()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return State()
    chats_raw = raw.get("chats") or {}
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
        last_update_id=int(raw.get("last_update_id", 0)),
        chats=chats,
    )


def save_state(path: Path, state: State) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{secrets.token_hex(4)}")
    payload = {
        "last_update_id": state.last_update_id,
        "chats": {str(k): asdict(v) for k, v in state.chats.items()},
    }
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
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


async def async_save_state(path: Path, state: State) -> None:
    """Save state in a worker thread to avoid blocking the asyncio event loop."""
    await asyncio.to_thread(save_state, path, state)


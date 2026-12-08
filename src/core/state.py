"""Atomic JSON-backed bridge state at ~/.antigravity/bridge/state.json.

Per-chat state tracks the chat working directory, the chat's agent, mode and
turn count, plus one `AgentSettings` (model, effort, session) per agent so
switching agents keeps each agent's settings.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from src.core.options import (
    AGENT_NAMES,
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

# A chat whose agent is not chosen yet: a fresh start leaves every chat like this.
NO_AGENT = ""

DEFAULT_STATE_PATH = Path.home() / ".antigravity" / "bridge" / "state.json"
DEFAULT_CHATS_ROOT = Path.home() / ".antigravity" / "bridge" / "chats"


@dataclass
class AgentSettings:
    """One agent's per-chat settings; a chat keeps one of these per agent it has used."""

    model: str = ""  # "" → the agent's configured model
    effort: str = ""  # "low", "medium", "high", "xhigh", "max"
    conversation_id: str = ""  # the currently selected session
    has_session: bool = False  # True after the first successful turn
    projects: list[dict[str, str]] = field(default_factory=list)  # [{'id': '...', 'snippet': '...'}]


def _agent_field(name: str) -> property:
    """A read/write property that forwards to the active agent's AgentSettings."""

    def fget(self: ChatState) -> Any:
        return getattr(self.active_settings(), name)

    def fset(self: ChatState, value: Any) -> None:
        setattr(self.active_settings(), name, value)

    return property(fget, fset)


@dataclass(init=False)
class ChatState:
    chat_dir: str  # absolute path; verified-on-load to be under chats_root
    agent: str  # one of AGENT_NAMES, or NO_AGENT until the chat picks one from the start menu
    mode: str  # "" → use cfg.agy.mode; values: "auto" | "accept-edits" | "plan" | "ask"
    photo_enabled: bool  # toggle for photo processing
    turn_count: int  # successful turns served on this chat
    print_timeout: str  # e.g. "30m"
    agents: dict[str, AgentSettings]

    def __init__(
        self,
        chat_dir: str,
        *,
        agent: str = "agy",
        mode: str = "",
        photo_enabled: bool = True,
        turn_count: int = 0,
        print_timeout: str = "",
        agents: dict[str, AgentSettings] | None = None,
        model: str = "",
        effort: str = "",
        conversation_id: str = "",
        has_session: bool = False,
        projects: list[dict[str, str]] | None = None,
    ) -> None:
        self.chat_dir = chat_dir
        self.agent = agent
        self.mode = mode
        self.photo_enabled = photo_enabled
        self.turn_count = turn_count
        self.print_timeout = print_timeout
        self.agents = dict(agents) if agents else {}
        # Legacy keywords seed the active agent so older call sites keep working.
        if model or effort or conversation_id or has_session or projects:
            s = self.active_settings()
            s.model = model or s.model
            s.effort = effort or s.effort
            s.conversation_id = conversation_id or s.conversation_id
            s.has_session = has_session or s.has_session
            s.projects = list(projects) if projects else s.projects

    def active_settings(self) -> AgentSettings:
        if self.agent == NO_AGENT:
            # Nothing to keep until an agent is picked, so don't store a settings entry.
            return AgentSettings()
        return self.agents.setdefault(self.agent, AgentSettings())

    model = _agent_field("model")
    effort = _agent_field("effort")
    conversation_id = _agent_field("conversation_id")
    has_session = _agent_field("has_session")
    projects = _agent_field("projects")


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


def _safe_agent_settings(raw: object) -> AgentSettings:
    if not isinstance(raw, dict):
        return AgentSettings()
    has_session = raw.get("has_session", False)
    return AgentSettings(
        model=_safe_model(raw.get("model", "")),
        effort=_safe_effort(raw.get("effort", "")),
        conversation_id=_safe_conversation_id(raw.get("conversation_id", "")),
        # Only a real JSON bool counts; "false" must not become True.
        has_session=has_session if isinstance(has_session, bool) else False,
        projects=_safe_projects(raw.get("projects", [])),
    )


def _safe_chat_state(chats_root: Path, raw: dict) -> ChatState | None:
    chat_dir = _safe_chat_dir(chats_root, raw.get("chat_dir"))
    if chat_dir is None:
        return None
    agents_raw = raw.get("agents")
    if isinstance(agents_raw, dict):
        agents = {n: _safe_agent_settings(v) for n, v in agents_raw.items() if n in AGENT_NAMES}
    else:
        # Pre-Phase-2 state: flat per-chat fields were agy's.
        agents = {"agy": _safe_agent_settings(raw)}
    agent = raw.get("agent", "agy")
    return ChatState(
        chat_dir=chat_dir,
        agent=agent if agent in AGENT_NAMES or agent == NO_AGENT else "agy",
        mode=_safe_mode(raw.get("mode", "")),
        photo_enabled=_safe_bool(raw.get("photo_enabled", True)),
        turn_count=_safe_turn_count(raw.get("turn_count", 0)),
        print_timeout=_safe_print_timeout(raw.get("print_timeout", "")),
        agents=agents,
    )


def resolve_chats_root(cfg: Any) -> Path:
    """Where per-chat scratch folders live: `agy.chats_root` from config, else the default."""
    configured = getattr(getattr(cfg, "agy", None), "chats_root", "")
    return Path(configured).expanduser() if configured else DEFAULT_CHATS_ROOT


def scratch_dir(chats_root: Path, chat_id: int) -> str:
    """The chat's own folder, used while no project is chosen."""
    return str(chats_root / str(chat_id))


def has_project(cs: ChatState, chats_root: Path) -> bool:
    """True when the chat works in a chosen project rather than its scratch folder."""
    try:
        return os.path.normcase(str(Path(cs.chat_dir).resolve().parent)) != os.path.normcase(
            str(chats_root.resolve()))
    except (OSError, ValueError, RuntimeError):
        return False


def reset_for_fresh_start(state: State, chats_root: Path, chat_ids: Iterable[int] = ()) -> None:
    """Clear every chat's agent, project and sessions; models, modes and efforts stay.

    `chat_ids` are chats the start menu is sent to; any not yet known are added
    unchosen so the menu doesn't show the config's default agent as picked.
    """
    for chat_id in chat_ids:
        state.chats.setdefault(chat_id, ChatState(chat_dir=scratch_dir(chats_root, chat_id), agent=NO_AGENT))
    for chat_id, cs in state.chats.items():
        cs.agent = NO_AGENT
        cs.chat_dir = scratch_dir(chats_root, chat_id)
        for settings in cs.agents.values():
            settings.conversation_id = ""
            settings.has_session = False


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

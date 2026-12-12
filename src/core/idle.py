"""Idle notices and auto-stop for project chats and Claude background sessions.

After `idle.after_minutes` the owner is told; after `idle.stop_after_minutes`
the session is closed (a chat's agent session) or stopped (a background
session) and the owner is told which project it was. The daemon keeps one
tracker per feature, so a notice never delays a stop.

Each tracker reports once per quiet stretch. A chat's stretch ends with its next
turn; a background session's stretch ends when Claude Code reports it working.
Everything is in memory: after a bridge restart the clocks start again, so a
restart never sends a burst of notices.
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Protocol

import src.agents.registry as registry
from src.core.commands import BridgeReply, _code_safe, phone_button
from src.core.strings import t
from src.core.telegram import InlineKeyboard

if TYPE_CHECKING:
    from src.core.config import Config
    from src.core.state import ChatState

# How often the daemon looks for idle chats and sessions.
CHECK_INTERVAL_S = 60.0

_SHORT_ID_RE = re.compile(r"^[0-9a-f]{8}$")


class _SessionLike(Protocol):
    short_id: str
    session_id: str
    name: str
    cwd: str
    kind: str
    status: str
    state: str


class ChatIdleTracker:
    """Last turn activity per chat, and which chats were already told they're idle."""

    def __init__(self) -> None:
        self._last: dict[int, float] = {}
        self._notified: set[int] = set()

    def touch(self, chat_id: int, now: float) -> None:
        self._last[chat_id] = now
        self._notified.discard(chat_id)

    def due(self, eligible: Iterable[int], after_s: float, now: float) -> list[int]:
        """Eligible chats quiet for `after_s` and not yet told; they're marked told."""
        out: list[int] = []
        for chat_id in eligible:
            last = self._last.get(chat_id)
            # A chat with no turn since the bridge started has nothing to be idle from.
            if last is None or chat_id in self._notified or now - last < after_s:
                continue
            self._notified.add(chat_id)
            out.append(chat_id)
        return out


def is_working(s: _SessionLike) -> bool:
    return s.state == "working" or s.status == "busy"


class SessionIdleTracker:
    """When each background session was first seen not working, and which were already reported."""

    def __init__(self) -> None:
        self._since: dict[str, float] = {}
        self._notified: set[str] = set()

    def due(self, sessions: Iterable[_SessionLike], after_s: float, now: float) -> list[_SessionLike]:
        out: list[_SessionLike] = []
        seen: set[str] = set()
        for s in sessions:
            if s.kind != "background" or not s.short_id:
                continue
            seen.add(s.short_id)
            if is_working(s):
                self._since.pop(s.short_id, None)
                self._notified.discard(s.short_id)
                continue
            since = self._since.setdefault(s.short_id, now)
            if s.short_id not in self._notified and now - since >= after_s:
                self._notified.add(s.short_id)
                out.append(s)
        for gone in set(self._since) - seen:
            self._since.pop(gone, None)
            self._notified.discard(gone)
        return out

    def restart(self, short_id: str, since: float) -> None:
        """Count `short_id`'s quiet stretch from `since`, e.g. activity seen outside the poll."""
        self._since[short_id] = since
        self._notified.discard(short_id)

    def rearm(self, short_id: str) -> None:
        """Report `short_id` again on the next check, e.g. after acting on it failed."""
        self._notified.discard(short_id)


def format_minutes(minutes: int) -> str:
    # Under two hours "90 min" reads better than "1 h 30 min".
    if minutes < 60 or (minutes < 120 and minutes % 60):
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def _basename(path: str) -> str:
    return os.path.basename(os.path.normpath(path)) if path else ""


def chat_notice(cs: "ChatState", cfg: "Config") -> BridgeReply:
    """The idle message for a project chat, with buttons to tidy it up."""
    agent = registry.agent_for(cs, cfg)
    folder = _basename(cs.chat_dir) or cs.chat_dir
    text = t("idle_chat", project=_code_safe(folder), agent=agent.label,
             duration=format_minutes(cfg.idle.after_minutes))
    keyboard: InlineKeyboard = []
    url = agent.remote_url(cs.conversation_id) if cs.conversation_id else ""
    if url:
        keyboard += phone_button(url)
    keyboard.append([
        {"text": t("btn_idle_new_session"), "callback_data": "R"},
        {"text": t("btn_idle_leave"), "callback_data": "I:leave"},
    ])
    keyboard.append([{"text": t("btn_idle_settings"), "callback_data": "nav:settings"}])
    return BridgeReply(text, keyboard=keyboard)


def closed_chat_notice(cs: "ChatState", cfg: "Config") -> BridgeReply:
    """The message for a chat whose idle agent session was closed; the conversation itself stays."""
    agent = registry.agent_for(cs, cfg)
    folder = _basename(cs.chat_dir) or cs.chat_dir
    return BridgeReply(t("idle_closed_chat", project=_code_safe(folder), agent=agent.label,
                         duration=format_minutes(cfg.idle.stop_after_minutes)))


def stopped_session_notice(s: _SessionLike, minutes: int) -> BridgeReply:
    """The message for a background session stopped after `minutes` idle."""
    project = _basename(s.cwd) or s.name or s.short_id
    text = t("idle_stopped_session", project=_code_safe(project)[:40], duration=format_minutes(minutes))
    row = [{"text": t("btn_sessions"), "callback_data": "L:list"}]
    if _SHORT_ID_RE.match(s.short_id):
        row.insert(0, {"text": t("btn_idle_resume"), "callback_data": f"L:resume:{s.short_id}"})
    return BridgeReply(text, keyboard=[row])

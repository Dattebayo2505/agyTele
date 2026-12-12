"""Agent-neutral types: what core hands an agent for one turn and what it gets back.

`Agent` is the contract every coding-agent backend (agy today) implements so
core can drive turns, pickers, /usage and /compact without knowing which CLI
sits behind them.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict, runtime_checkable

if TYPE_CHECKING:
    from src.core.config import Config


@dataclass(frozen=True)
class TurnResult:
    text: str
    exit_code: int
    stderr: str
    usage: dict[str, int] | None = None
    error: str = ""  # result.error from stream-json, coerced to str
    finished_reason: str = ""  # e.g. "print_timeout", "interrupted"
    denied_actions: tuple[str, ...] = ()  # soft-denied protected actions


@dataclass(frozen=True)
class TurnRequest:
    prompt: str
    chat_dir: str
    has_session: bool
    session_id: str  # "" when none
    model: str  # resolved: chat override, else config default, else ""
    mode: str
    effort: str
    timeout: str  # chat /timeout value ("" → default)
    cfg: Config


@dataclass
class TurnHooks:
    stop_event: asyncio.Event
    on_event: Callable[[dict], Awaitable[None]] | None = None
    on_permission: Callable[[dict], Awaitable[dict]] | None = None


FailureKind = Literal["final", "retryable", "session_not_found", "invalid_model"]


@dataclass(frozen=True)
class QuotaWindow:
    """One /usage line."""

    group: str
    name: str
    remaining_fraction: float | None
    reset_time: str  # ISO-8601 or ""


class ProjectInfo(TypedDict):
    dir_path: str
    folder_name: str
    dir_hash: str
    last_modified_time: str


class SessionInfo(TypedDict):
    conversation_id: str
    title: str
    preview: str
    snippet: str
    last_modified_time: str
    workspace_uris: object


@runtime_checkable
class Agent(Protocol):
    name: str
    label: str
    fallback_models: list[tuple[str, str]]
    default_model: str
    usage_unavailable_key: str  # strings key /usage shows when usage_report() is None

    async def start(self, cfg: Config) -> None: ...
    async def close(self) -> None: ...
    def version(self) -> str: ...  # blocking; call via to_thread
    def available(self) -> tuple[bool, str]: ...  # (usable, reason shown when not)
    def configured_model(self, cfg: Config) -> str: ...  # config default model, "" for none
    async def run_turn(self, req: TurnRequest, hooks: TurnHooks) -> TurnResult: ...
    def classify(self, result: TurnResult) -> FailureKind: ...
    async def list_models(self) -> list[tuple[str, str]]: ...
    async def list_projects(self) -> list[ProjectInfo]: ...
    async def list_sessions(self, cwd: str, limit: int = 5) -> list[SessionInfo]: ...
    async def session_workspace(self, session_id: str) -> tuple[bool, list[str]]: ...
    async def find_session_by_hash(self, h: str) -> str | None: ...
    def remote_url(self, session_id: str) -> str: ...  # Remote Control link, "" for none
    # Whether the agent keeps `session_id` open between turns, so releasing it frees something.
    def holds_session(self, session_id: str) -> bool: ...
    # Wall-clock time of the session's last turn from anywhere (phone included); None when unknown.
    async def last_activity(self, session_id: str) -> float | None: ...
    # Close the agent's live copy of a dropped session; never raises, never touches chat state.
    async def release_session(self, session_id: str) -> None: ...
    async def compact(self, session_id: str, cwd: str | None) -> tuple[str, int | None]: ...
    async def usage_report(self) -> list[QuotaWindow] | None: ...
    async def footer_quota(self, model: str) -> str: ...  # "" when none

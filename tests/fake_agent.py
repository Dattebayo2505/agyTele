"""A minimal `Agent` stand-in for core tests that need a second agent (e.g. "claude")."""
from __future__ import annotations

from typing import TYPE_CHECKING

from src.agents.base import TurnResult

if TYPE_CHECKING:
    from src.agents.base import FailureKind, ProjectInfo, QuotaWindow, SessionInfo, TurnHooks, TurnRequest
    from src.core.config import Config


class FakeAgent:
    """Canned replies, empty lists; `available()` returns the (ok, reason) it was built with."""

    fallback_models: list[tuple[str, str]] = []
    default_model: str = ""
    usage_unavailable_key = "usage_unavailable"

    def __init__(self, name: str = "claude", label: str = "Claude", ok: bool = True, reason: str = "",
                 model: str = "") -> None:
        self.name = name
        self.label = label
        self._ok = ok
        self._reason = reason
        self._model = model
        self.requests: list[TurnRequest] = []
        self.released: list[str] = []
        self.remote = ""
        self.held: set[str] = set()
        self.activity: dict[str, float] = {}
        self.result = TurnResult(text="ok", exit_code=0, stderr="")

    async def start(self, cfg: Config) -> None:
        return None

    async def close(self) -> None:
        return None

    def version(self) -> str:
        return "fake"

    def available(self) -> tuple[bool, str]:
        return self._ok, self._reason

    def configured_model(self, cfg: Config) -> str:
        return self._model

    async def run_turn(self, req: TurnRequest, hooks: TurnHooks) -> TurnResult:
        self.requests.append(req)
        return self.result

    def classify(self, result: TurnResult) -> FailureKind:
        return "final"

    async def list_models(self) -> list[tuple[str, str]]:
        return []

    async def list_projects(self) -> list[ProjectInfo]:
        return []

    async def list_sessions(self, cwd: str, limit: int = 5) -> list[SessionInfo]:
        return []

    async def session_workspace(self, session_id: str) -> tuple[bool, list[str]]:
        # Any id is "found" with no workspace, so pickers can select sessions in tests.
        return True, []

    async def find_session_by_hash(self, h: str) -> str | None:
        return None

    def remote_url(self, session_id: str) -> str:
        return self.remote

    def holds_session(self, session_id: str) -> bool:
        return session_id in self.held

    async def last_activity(self, session_id: str) -> float | None:
        return self.activity.get(session_id)

    async def release_session(self, session_id: str) -> None:
        self.released.append(session_id)
        self.held.discard(session_id)

    async def compact(self, session_id: str, cwd: str | None) -> tuple[str, int | None]:
        return "failed", None

    async def usage_report(self) -> list[QuotaWindow] | None:
        return None

    async def footer_quota(self, model: str) -> str:
        return ""

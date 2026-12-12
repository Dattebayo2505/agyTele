"""`ClaudeAgent`: Claude Code over `claude-agent-acp` behind the `Agent` interface.

The adapter starts lazily on first use, so a missing Node install only makes
Claude unavailable instead of failing the daemon. Sessions stay open between
turns; `release_session` (called by the daemon's idle auto-stop, an adapter
restart or `close`) drops them.
Before each prompt the freshness check compares the session's ``updatedAt``
with what the bridge last saw, and reopens it from disk when a terminal or the
phone moved it on, so their turns aren't overwritten by a stale branch.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.acp.client import AcpClient, AcpError, AcpStartError, SessionRecord
from src.acp.turn import run_acp_turn
from src.agents.base import QuotaWindow, TurnResult
from src.agents.claude import errors, sessions, transcripts
from src.agents.claude.acp import ClaudeAcpProfile, strip_remote_control
from src.agents.claude.options import ADAPTER_ENV, DEFAULT_ADAPTER, DEFAULT_MODEL, FALLBACK_MODELS
from src.core.options import DEFAULT_PRINT_TIMEOUT, parse_duration_seconds
from src.core.quota import format_reset_countdown, quota_text
from src.core.strings import t

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.agents.base import FailureKind, ProjectInfo, SessionInfo, TurnHooks, TurnRequest
    from src.core.config import Config

LOG = logging.getLogger("antigravity_telegram_bridge")

ADAPTER_ENV_VAR = "CLAUDE_ACP_BIN"
_COMPACT_TIMEOUT_S = 120.0
# Older readings would show a quota the user may have long since recovered from.
_FOOTER_MAX_AGE_S = 1800.0
# Rate-limit window -> (/usage line name, footer label).
_WINDOW_NAMES = {
    "five_hour": ("5-hour limit", "Claude 5-hour quota"),
    "seven_day": ("Weekly limit", "Claude weekly quota"),
}
_NOT_FOUND = "claude-agent-acp not found (install it or set claude.adapter_path / CLAUDE_ACP_BIN)"
_REMOTE_WAIT_S = 3.0  # the notice came ~0.8 s after the session opened, when probed


def _claude_cfg(cfg: Config | None, key: str) -> str:
    # getattr: Config gains its `claude` section in Task 2; older configs simply lack it.
    val = getattr(getattr(cfg, "claude", None), key, "")
    return val if isinstance(val, str) else ""


def _model_options(result: object) -> list[tuple[str, str]]:
    """(value, name) pairs of a session/new result's model config option."""
    opts = result.get("configOptions") if isinstance(result, dict) else None
    for opt in opts if isinstance(opts, list) else []:
        if isinstance(opt, dict) and (opt.get("id") == "model" or opt.get("category") == "model"):
            pairs = [(o.get("value"), o.get("name") or o.get("value"))
                     for o in opt.get("options") or [] if isinstance(o, dict)]
            return [(v, n) for v, n in pairs if isinstance(v, str) and v and isinstance(n, str)]
    return []


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _age(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    return f"{minutes}m" if minutes < 60 else f"{minutes // 60}h{minutes % 60}m"


def _window_names(window: str) -> tuple[str, str]:
    words = window.replace("_", " ")
    return _WINDOW_NAMES.get(window, (f"{words.capitalize()} limit", f"Claude {words} quota"))


class ClaudeAgent:
    """Claude Code through one shared, lazily started `claude-agent-acp` process."""

    name = "claude"
    label = "Claude"
    fallback_models: list[tuple[str, str]] = FALLBACK_MODELS
    default_model: str = DEFAULT_MODEL
    usage_unavailable_key = "usage_claude_not_seen"  # Claude has no usage command; quota rides on turns

    def __init__(
        self,
        adapter_path: str = DEFAULT_ADAPTER,
        *,
        chats_root: Path | None = None,
        adapter_args: Sequence[str] = (),
    ) -> None:
        self.adapter_path = adapter_path
        self.chats_root = chats_root
        self.adapter_args = tuple(adapter_args)  # extra argv; tests point this at a fake adapter
        self._cfg: Config | None = None
        self._client: AcpClient | None = None
        self._lock = asyncio.Lock()
        self._start_error = ""
        self._models: list[tuple[str, str]] = []
        self._seen: dict[str, str] = {}  # session id -> updatedAt after our last turn
        self._remote: dict[str, str] = {}  # session id -> Remote Control URL
        # (when seen, window -> (utilization, resetsAt)) from the latest turn that reported it.
        self._rate: tuple[float, dict[str, tuple[float, int]]] | None = None
        self._bg: set[asyncio.Task[None]] = set()
        # Remote Control starts only on an idle session, so a fresh open waits for its notice.
        self.remote_wait_s = _REMOTE_WAIT_S
        self._rc_expected: bool | None = None  # None until one open shows whether it's on
        self._rc_events: dict[str, tuple[int, asyncio.Event]] = {}  # sid -> (client generation, notice seen)

    # ── Lifecycle ──────────────────────────────────────────────────────

    @property
    def resolved_path(self) -> str:
        return (os.environ.get(ADAPTER_ENV_VAR) or _claude_cfg(self._cfg, "adapter_path")
                or self.adapter_path or DEFAULT_ADAPTER)

    async def start(self, cfg: Config) -> None:
        self._cfg = cfg  # the adapter itself starts on first use

    def available(self) -> tuple[bool, str]:
        if shutil.which(self.resolved_path) is None:
            return False, _NOT_FOUND
        if self._start_error:
            return False, self._start_error
        return True, ""

    async def _ensure(self) -> AcpClient:
        async with self._lock:
            if self._client is not None:
                return self._client  # AcpClient restarts a crashed adapter on its own
            cwd = str(self.chats_root) if self.chats_root else None
            client = AcpClient(self.resolved_path, args=self.adapter_args, label="claude", cwd=cwd,
                               env={**os.environ, **ADAPTER_ENV})
            try:
                await client.start()
            except AcpStartError as exc:
                self._start_error = str(exc)
                await client.close()
                raise
            self._start_error = ""
            client.on_unsolicited = self._on_unsolicited
            self._client = client
            await self._cache_models(client, cwd or os.getcwd())
            return client

    async def _cache_models(self, client: AcpClient, cwd: str) -> None:
        # session/new is the only place the account's model list shows up; the session is thrown away.
        try:
            res = await client.request("session/new", {"cwd": cwd, "mcpServers": []})
        except AcpError as exc:
            LOG.warning("claude model list unavailable: %s", exc.message)
            return
        self._models = _model_options(res)
        sid = res.get("sessionId") if isinstance(res, dict) else None
        if isinstance(sid, str) and sid:
            await client.close_session(sid)

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.close()
            except Exception as err:  # noqa: BLE001 - shutdown must continue
                LOG.warning("claude adapter shutdown failed: %s", err)

    def configured_model(self, cfg: Config) -> str:
        return _claude_cfg(cfg, "model")

    def version(self) -> str:
        if self._client is None:
            return "not started"
        ver = self._client.agent_info.get("version")
        return ver if isinstance(ver, str) and ver else "unknown"

    # ── Turns ──────────────────────────────────────────────────────────

    async def _updated_at(self, client: AcpClient, session_id: str, cwd: str) -> str | None:
        try:
            listed = await sessions.list_all(client, cwd)
        except AcpError as exc:
            LOG.debug("claude session/list failed: %s", exc.message)
            return None
        for item in listed:
            if item["sessionId"] == session_id:
                val = item.get("updatedAt")
                return val if isinstance(val, str) else None
        return None

    def _on_unsolicited(self, session_id: str, update: dict[str, Any]) -> None:
        """Updates no turn is waiting on: the Remote Control notice, or a phone turn finishing.

        The adapter sends the notice right after session/new or session/resume, before any prompt.
        A phone turn ran in our own adapter, so the open session already holds it; recording the
        new `updatedAt` keeps the freshness check from closing it, which would end Remote Control.
        """
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content")
            text = content.get("text") if isinstance(content, dict) else None
            if isinstance(text, str) and "Remote Control" in text:
                _, url = strip_remote_control(text)
                if url:
                    self._remote[session_id] = url
                self._rc_expected = True  # "connected" or "Could not start": either way it's on
                self._rc_event(session_id).set()
            return
        if kind != "usage_update" or session_id not in self._seen:
            return
        task = asyncio.get_running_loop().create_task(self._mark_current(session_id))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _mark_current(self, session_id: str) -> None:
        client = self._client
        rec = client.sessions.get(session_id) if client is not None else None
        if client is None or rec is None:
            return
        seen = await self._updated_at(client, session_id, rec.cwd)
        if seen is not None and session_id in self._seen:
            self._seen[session_id] = seen
            LOG.info("claude session %s advanced through Remote Control; keeping it open", session_id)

    def _rc_event(self, session_id: str) -> asyncio.Event:
        gen = self._client.generation if self._client is not None else 0
        held = self._rc_events.get(session_id)
        if held is None or held[0] != gen:  # an adapter restart reopens every session afresh
            held = (gen, asyncio.Event())
            self._rc_events[session_id] = held
        return held[1]

    async def _await_remote_notice(self, session_id: str) -> None:
        """Hold the first prompt of a fresh open until Remote Control has started.

        The adapter skips Remote Control on a session that is already working. With no notice
        on the first open, Remote Control is off; later opens don't wait.
        """
        if self._rc_expected is False or self.remote_wait_s <= 0:
            return
        try:
            await asyncio.wait_for(self._rc_event(session_id).wait(), self.remote_wait_s)
        except asyncio.TimeoutError:
            if self._rc_expected is None:
                self._rc_expected = False
                LOG.info("claude: no Remote Control notice; not waiting for it again until restart")

    async def _reopen_if_changed(self, client: AcpClient, session_id: str, cwd: str) -> None:
        """Close an attached session that moved on elsewhere, so the turn resumes it from disk."""
        seen = self._seen.get(session_id)
        if seen is None:
            return
        now = await self._updated_at(client, session_id, cwd)
        if now is not None and now != seen:
            LOG.info("claude session %s changed outside the bridge; reopening it", session_id)
            self._rc_events.pop(session_id, None)
            await client.close_session(session_id)

    async def _attach(self, client: AcpClient, session_id: str, cwd: str) -> SessionRecord:
        """The session attached and up to date with turns made outside the bridge."""
        if client.attached(session_id):
            await self._reopen_if_changed(client, session_id, cwd)
        fresh = not client.attached(session_id)
        rec = await client.open_session(session_id, cwd)
        if fresh:
            await self._await_remote_notice(rec.session_id)
        return rec

    async def run_turn(self, req: TurnRequest, hooks: TurnHooks) -> TurnResult:
        try:
            client = await self._ensure()
        except AcpStartError as exc:
            msg = f"claude unavailable: {exc}"
            return TurnResult(text="", exit_code=1, stderr=msg, error=msg)
        if req.session_id and client.attached(req.session_id):
            # Must run before prompting: a prompt on the stale copy would branch off the outside turn.
            await self._reopen_if_changed(client, req.session_id, req.chat_dir)
        try:
            timeout = parse_duration_seconds(req.timeout or DEFAULT_PRINT_TIMEOUT)
        except ValueError:
            timeout = parse_duration_seconds(DEFAULT_PRINT_TIMEOUT)

        sid = req.session_id

        async def on_event(event: dict[str, Any]) -> None:
            nonlocal sid
            if event.get("event") == "init" and isinstance(event.get("conversation_id"), str):
                sid = event["conversation_id"]
            if hooks.on_event is not None:
                await hooks.on_event(event)

        profile = ClaudeAcpProfile(on_opened=self._await_remote_notice)
        try:
            result = await run_acp_turn(
                client, profile, req.prompt, chat_dir=req.chat_dir, has_session=req.has_session,
                model=req.model, mode=req.mode, effort=req.effort, session_id=req.session_id,
                timeout=timeout, on_event=on_event, stop_event=hooks.stop_event,
                on_permission=hooks.on_permission,
            )
        except AcpStartError as exc:
            self._start_error = str(exc)
            msg = f"claude unavailable: {exc}"
            return TurnResult(text="", exit_code=1, stderr=msg, error=msg)
        if sid:
            seen = await self._updated_at(client, sid, req.chat_dir)
            if seen is not None:
                self._seen[sid] = seen
            if profile.remote_url:
                self._remote[sid] = profile.remote_url
        if profile.rate_limits:
            self._rate = (time.time(), dict(profile.rate_limits))
        if profile.context is not None and result.usage is not None:
            used, size = profile.context
            usage = {**result.usage, "context_tokens": used}
            if size:
                usage["context_window"] = size
            result = replace(result, usage=usage)
        return result

    def classify(self, result: TurnResult) -> FailureKind:
        return errors.classify(result)

    async def list_models(self) -> list[tuple[str, str]]:
        return list(self._models or self.fallback_models)

    def remote_url(self, session_id: str) -> str:
        return self._remote.get(session_id, "")

    def holds_session(self, session_id: str) -> bool:
        client = self._client
        return client is not None and client.alive and client.attached(session_id) is not None

    async def last_activity(self, session_id: str) -> float | None:
        return await asyncio.to_thread(transcripts.last_activity, session_id)

    async def release_session(self, session_id: str) -> None:
        """Close the session if the adapter holds it and forget what we knew about it."""
        client = self._client
        if client is not None and client.alive and client.attached(session_id):
            try:
                await client.close_session(session_id)
            except AcpError as exc:
                LOG.warning("claude session/close for %s failed: %s", session_id, exc.message)
        self._seen.pop(session_id, None)
        self._remote.pop(session_id, None)
        self._rc_events.pop(session_id, None)

    # ── Pickers ────────────────────────────────────────────────────────

    async def _client_or_none(self) -> AcpClient | None:
        try:
            return await self._ensure()
        except AcpStartError as exc:
            LOG.warning("claude unavailable for session listing: %s", exc)
            return None

    async def list_projects(self) -> list[ProjectInfo]:
        client = await self._client_or_none()
        if client is None:
            return []
        try:
            return await sessions.recent_projects(client)
        except AcpError as exc:
            LOG.warning("claude session/list failed: %s", exc.message)
            return []

    async def list_sessions(self, cwd: str, limit: int = 5) -> list[SessionInfo]:
        client = await self._client_or_none()
        if client is None:
            return []
        try:
            return await sessions.project_sessions(client, cwd, limit)
        except AcpError as exc:
            LOG.warning("claude session/list failed: %s", exc.message)
            return []

    async def session_workspace(self, session_id: str) -> tuple[bool, list[str]]:
        client = await self._client_or_none()
        if client is None:
            return False, []
        try:
            return await sessions.session_workspace(client, session_id)
        except AcpError as exc:
            LOG.warning("claude session/list failed: %s", exc.message)
            return False, []

    async def find_session_by_hash(self, h: str) -> str | None:
        client = await self._client_or_none()
        if client is None:
            return None
        try:
            return await sessions.find_session_by_hash(client, h)
        except AcpError as exc:
            LOG.warning("claude session/list failed: %s", exc.message)
            return None

    # ── Usage and /compact ────────────────────────────────────────────

    async def compact(self, session_id: str, cwd: str | None) -> tuple[str, int | None]:
        """Send Claude's own ``/compact`` to the session as a prompt."""
        cwd = cwd or (str(self.chats_root) if self.chats_root else os.getcwd())
        try:
            client = await self._ensure()
            rec = await self._attach(client, session_id, cwd)
            try:
                res = await asyncio.wait_for(
                    client.prompt(rec.session_id, [{"type": "text", "text": "/compact"}]),
                    timeout=_COMPACT_TIMEOUT_S)
            except asyncio.TimeoutError:
                await client.cancel(rec.session_id)
                return "timeout", None
        except AcpStartError:
            return "spawn_failed", None
        except AcpError as exc:
            LOG.warning("claude /compact failed: %s", exc.message)
            return "failed", 1
        # Compacting moves updatedAt; without this the next turn would reopen the session.
        seen = await self._updated_at(client, session_id, cwd)
        if seen is not None:
            self._seen[session_id] = seen
        stop = res.get("stopReason") if isinstance(res, dict) else None
        return ("ok", 0) if stop == "end_turn" else ("failed", 1)

    async def usage_report(self) -> list[QuotaWindow] | None:
        """The rate-limit windows from the latest turn; None before any turn reported them."""
        if self._rate is None:
            return None
        when, windows = self._rate
        group = t("usage_claude_group", agent=self.label, age=_age(time.time() - when))
        return [QuotaWindow(group, _window_names(w)[0], 1 - util, _iso(reset))
                for w, (util, reset) in windows.items()]

    async def footer_quota(self, model: str) -> str:
        """The most-used window of a recent snapshot, e.g. "Claude 5-hour quota: 95% used (…)"."""
        if self._rate is None or time.time() - self._rate[0] > _FOOTER_MAX_AGE_S:
            return ""
        window, (util, reset) = max(self._rate[1].items(), key=lambda kv: kv[1][0])
        return quota_text(round(util * 100), format_reset_countdown(_iso(reset)), _window_names(window)[1])

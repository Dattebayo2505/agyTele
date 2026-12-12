"""`AgyAgent`: the agy CLI (ACP or print backend) behind the `Agent` interface."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from src.acp import client as acp_client
from src.acp.client import AcpClient, AcpStartError
from src.agents.agy import errors, sessions, usage
from src.agents.agy.acp import run_agy_acp
from src.agents.agy.models import DEFAULT_MODEL, FALLBACK_MODELS, get_available_models_async
from src.agents.agy.options import normalize_duration_flag, outer_timeout_seconds
from src.agents.agy.print_runner import run_agy
from src.core import platform_compat as compat
from src.core.options import DEFAULT_PRINT_TIMEOUT, parse_duration_seconds

if TYPE_CHECKING:
    from src.agents.base import (
        FailureKind,
        ProjectInfo,
        QuotaWindow,
        SessionInfo,
        TurnHooks,
        TurnRequest,
        TurnResult,
    )
    from src.agents.agy.usage import UsageBucket
    from src.core.config import Config

LOG = logging.getLogger("antigravity_telegram_bridge")

_COMPACT_TIMEOUT_S = 120.0
# A slow `agy usage` must never delay the reply; the fetch keeps running to warm the cache.
_USAGE_FETCH_TIMEOUT_S = 2.0
# `agy usage` often outlasts the budget above; a recent live reading beats the stale cache file.
_LAST_KNOWN_MAX_AGE_S = 1800.0
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _backend(cfg: Config) -> str:
    return getattr(cfg.agy, "backend", "print")


async def _fetch_usage_buckets(agy_path: str) -> list[UsageBucket] | None:
    """`agy usage --json` buckets, or None if unavailable within a short budget."""
    task = asyncio.ensure_future(usage.fetch_usage(agy_path))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=_USAGE_FETCH_TIMEOUT_S)
    except asyncio.TimeoutError:
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)
        task.add_done_callback(lambda tk: tk.cancelled() or tk.exception())
        return None
    except Exception as exc:  # noqa: BLE001 - quota is decoration, never fail a turn
        LOG.debug("agy usage fetch failed: %s", exc)
        return None


async def _run_compact(agy_path: str, conversation_id: str, cwd: str | None) -> tuple[str, int | None]:
    """Run `agy conversations compact --yes <id>`; returns (outcome, exit code)."""
    exe = shutil.which(agy_path) or agy_path
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "conversations", "compact", "--yes", conversation_id,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            **compat.no_window_kwargs(),
        )
    except (OSError, ValueError):
        return "spawn_failed", None
    try:
        _out, err = await asyncio.wait_for(proc.communicate(), timeout=_COMPACT_TIMEOUT_S)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        return "timeout", None
    if proc.returncode != 0:
        # Only the size is logged: agy's stderr can echo conversation content.
        stderr_text = (err or b"").decode("utf-8", errors="replace")
        LOG.warning("agy conversations compact exited %s (%d bytes stderr)", proc.returncode, len(stderr_text))
        return "failed", proc.returncode
    return "ok", 0


class AgyAgent:
    """agy over a shared `agy acp` process when configured, else one print run per turn."""

    name = "agy"
    label = "agy"
    fallback_models: list[tuple[str, str]] = FALLBACK_MODELS
    default_model: str = DEFAULT_MODEL
    usage_unavailable_key = "usage_unavailable"

    def __init__(self, agy_path: str = "agy", *, chats_root: Path | None = None) -> None:
        self.agy_path = agy_path
        self.chats_root = chats_root
        self._acp: AcpClient | None = None

    async def start(self, cfg: Config) -> None:
        """Start the shared `agy acp` process when configured; a failed start leaves print mode."""
        if cfg.agy.backend != "acp":
            return
        client = AcpClient(self.agy_path, cwd=str(self.chats_root) if self.chats_root else None)
        try:
            await client.start()
        except AcpStartError as err:
            LOG.error("agy acp failed to start (%s); falling back to print mode", err)
            await client.close()
            return
        acp_client.set_active_client(client)
        self._acp = client

    async def close(self) -> None:
        acp_client.set_active_client(None)
        client, self._acp = self._acp, None
        if client is not None:
            try:
                await client.close()
            except Exception as err:  # noqa: BLE001 - shutdown must continue
                LOG.warning("agy acp shutdown failed: %s", err)

    def version(self) -> str:
        """Blocking `agy --version`; call through asyncio.to_thread."""
        try:
            out = subprocess.run(
                # which() resolves .cmd/.bat shims that CreateProcess can't launch by bare name.
                [shutil.which(self.agy_path) or self.agy_path, "--version"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                check=False, timeout=10, **compat.no_window_kwargs(),
            )
            if out.returncode == 0:
                return out.stdout.strip()
        except Exception as err:
            LOG.warning("agy --version failed: %s", err)
        return "unknown"

    def available(self) -> tuple[bool, str]:
        return True, ""

    def configured_model(self, cfg: Config) -> str:
        return cfg.agy.model

    async def run_turn(self, req: TurnRequest, hooks: TurnHooks) -> TurnResult:
        """One attempt: ACP when configured and running, else (or if ACP can't start) print mode."""
        cfg = req.cfg
        try:
            print_timeout = normalize_duration_flag(req.timeout or DEFAULT_PRINT_TIMEOUT)
        except ValueError:
            print_timeout = DEFAULT_PRINT_TIMEOUT
        result = None
        client = acp_client.get_active_client() if _backend(cfg) == "acp" else None
        if client is not None:
            try:
                result = await run_agy_acp(
                    client,
                    req.prompt,
                    chat_dir=req.chat_dir,
                    has_session=req.has_session,
                    model=req.model,
                    mode=req.mode,
                    effort=req.effort,
                    conversation_id=req.session_id,
                    # The chat's /timeout is the turn limit itself; ACP cancels cleanly on expiry.
                    timeout=parse_duration_seconds(print_timeout),
                    on_event=hooks.on_event,
                    stop_event=hooks.stop_event,
                    on_permission=hooks.on_permission,
                )
            except AcpStartError as exc:
                LOG.error("agy acp unavailable (%s); using print mode for this turn", exc)
        if result is None:
            result = await run_agy(
                prompt=req.prompt,
                chat_dir=req.chat_dir,
                has_session=req.has_session,
                model=req.model,
                mode=req.mode,
                agy_path=self.agy_path,
                # agy exits 3 on its own timeout first; the asyncio timeout is only a hard backstop.
                timeout=outer_timeout_seconds(print_timeout),
                effort=req.effort,
                print_timeout=print_timeout,
                conversation_id=req.session_id,
                on_event=hooks.on_event,
                stop_event=hooks.stop_event,
            )
        return result

    def classify(self, result: TurnResult) -> FailureKind:
        return errors.classify(result)

    async def list_models(self) -> list[tuple[str, str]]:
        return await get_available_models_async(self.agy_path)

    # agy's session list is a local SQLite DB: read it off the event loop.
    async def list_projects(self) -> list[ProjectInfo]:
        return await asyncio.to_thread(sessions.recent_projects)

    async def list_sessions(self, cwd: str, limit: int = 5) -> list[SessionInfo]:
        return await asyncio.to_thread(sessions.project_conversations, cwd, limit=limit)

    async def session_workspace(self, session_id: str) -> tuple[bool, list[str]]:
        return await asyncio.to_thread(sessions.conversation_workspace, session_id)

    async def find_session_by_hash(self, h: str) -> str | None:
        return await asyncio.to_thread(sessions.find_conversation_by_hash, h)

    def remote_url(self, session_id: str) -> str:
        return ""

    def holds_session(self, session_id: str) -> bool:
        return False

    async def last_activity(self, session_id: str) -> float | None:
        return None

    async def release_session(self, session_id: str) -> None:
        return None  # each agy turn reattaches by id; nothing to close

    async def compact(self, session_id: str, cwd: str | None) -> tuple[str, int | None]:
        return await _run_compact(self.agy_path, session_id, cwd)

    async def usage_report(self) -> list[QuotaWindow] | None:
        buckets = await usage.fetch_usage(self.agy_path)
        return None if buckets is None else usage.to_windows(buckets)

    async def footer_quota(self, model: str) -> str:
        """Quota text for the footer: `agy usage` buckets, else the legacy cache file."""
        buckets = await _fetch_usage_buckets(self.agy_path)
        if buckets is None:
            buckets = usage.last_known(self.agy_path, _LAST_KNOWN_MAX_AGE_S)
        try:
            if buckets is not None:
                return usage.quota_from_buckets(buckets, model)
            cache_path = Path.home() / ".gemini" / "tmp" / "real_quota_cache.json"
            return usage.quota_from_cache_file(cache_path, model)
        except Exception as e:
            LOG.debug("Failed reading quota for footer: %s", e)
            return ""

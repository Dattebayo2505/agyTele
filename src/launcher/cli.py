"""Thin wrapper over the `claude` CLI's background-session commands.

Parsing is pure and lives at module level so it can be tested against captured
output; process handling is added by the async wrapper below.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

from src.agents.claude import transcripts
from src.core import platform_compat
from src.core.options import is_valid_conversation_id

LOG = logging.getLogger(__name__)

_BACKGROUNDED_RE = re.compile(r"backgrounded\s*·\s*([0-9a-f]{8})")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
_REMOTE_URL_RE = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9_-]+")


class LauncherError(Exception):
    """Failure whose str() is a short reason safe to show the user."""


class NotTrustedError(LauncherError):
    """The target folder has not been trusted in an interactive claude run."""


@dataclass(frozen=True)
class LaunchedSession:
    pid: int | None
    short_id: str  # "" for interactive sessions
    session_id: str
    name: str
    cwd: str
    kind: str  # "background" | "interactive"
    status: str  # "busy" | "idle" | ""
    state: str  # "working" | "done" | "blocked" | ""
    started_at: datetime | None


def clean_env(environ: Mapping[str, str]) -> dict[str, str]:
    """Drop variables that make a child claude think it runs inside another agent."""
    return {
        k: v for k, v in environ.items()
        if k != "AI_AGENT" and not k.startswith("CLAUDE")
    }


def _str(val: object) -> str:
    return val if isinstance(val, str) else ""


def _parse_entry(item: dict) -> LaunchedSession | None:
    kind, session_id = _str(item.get("kind")), _str(item.get("sessionId"))
    if not kind or not session_id:
        return None
    pid = item.get("pid")
    started = item.get("startedAt")
    started_at = None
    if isinstance(started, (int, float)) and not isinstance(started, bool):
        try:
            started_at = datetime.fromtimestamp(started / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            started_at = None
    return LaunchedSession(
        pid=pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
        short_id=_str(item.get("id")),
        session_id=session_id,
        name=_str(item.get("name")),
        cwd=_str(item.get("cwd")),
        kind=kind,
        status=_str(item.get("status")),
        state=_str(item.get("state")),
        started_at=started_at,
    )


def parse_agents_json(text: str) -> list[LaunchedSession]:
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, list):
        raise LauncherError("unexpected output from claude agents")
    sessions: list[LaunchedSession] = []
    skipped = False
    for item in data:
        parsed = _parse_entry(item) if isinstance(item, dict) else None
        if parsed is None:
            skipped = True
        else:
            sessions.append(parsed)
    if skipped:
        LOG.warning("claude agents: skipped unusable entries: %.200s", text)
    return sessions


def parse_backgrounded(stdout: str) -> str | None:
    m = _BACKGROUNDED_RE.search(stdout)
    return m.group(1) if m else None


def extract_remote_url(text: str) -> str | None:
    """Last Remote Control URL in raw `claude logs` output, which redraws frames."""
    found = _REMOTE_URL_RE.findall(_ANSI_RE.sub("", text))
    return found[-1] if found else None


def session_label(folder: str) -> str:
    """Folder name made safe as an argv value: cmd.exe shims and option parsers choke on `&`, `^`, a leading `-`."""
    label = re.sub(r"[^\w .-]", "_", folder).strip(" ").lstrip("-").strip(" ")[:40].strip(" ")
    return label or "session"


def build_start_argv(claude: str, name: str) -> list[str]:
    # A bare --remote-control would swallow the next token, so the name is explicit.
    return [claude, "--bg", "--name", name, "--remote-control", name]


def build_resume_argv(claude: str, session_id: str, name: str | None = None) -> list[str]:
    """Wake a stopped background session by its full sessionId.

    With `name`, also give it that name and a Remote Control link: for a conversation that was
    never a background session (a terminal or bridge chat), which has no saved options to wake.
    """
    if not is_valid_conversation_id(session_id):
        raise LauncherError("invalid session id")
    # Any extra flag, even the saved ones, makes the CLI copy a background session instead.
    argv = [claude, "--bg", "--resume", session_id]
    return argv + ["--name", name, "--remote-control", name] if name else argv


@dataclass(frozen=True)
class CliResult:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[..., Awaitable[CliResult]]

_AGENTS_TIMEOUT = 15
_START_TIMEOUT = 30
_STOP_TIMEOUT = 15
_LOGS_TIMEOUT = 15
_MAX_REASON = 120
_SERVICE_BANNER = "Starting background service"


async def run_cli(argv: list[str], *, cwd: str | None = None, timeout: float) -> CliResult:
    # Windows reports a missing cwd as a generic OSError, so check it up front.
    if cwd and not os.path.isdir(cwd):
        raise LauncherError("folder not found")
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=clean_env(os.environ),
            **platform_compat.no_window_kwargs(),
        )
    except FileNotFoundError:
        if cwd and not os.path.isdir(cwd):
            raise LauncherError("folder not found") from None
        raise LauncherError("claude not found") from None
    except OSError as exc:
        raise LauncherError(str(exc)[:_MAX_REASON] or "claude failed to start") from None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        await platform_compat.kill_process_tree(proc)
        try:
            await asyncio.wait_for(proc.communicate(), 5)  # reap and close pipes
        except Exception:
            pass
        raise LauncherError("claude timed out") from None
    except BaseException:
        await platform_compat.kill_process_tree(proc)
        raise
    return CliResult(
        proc.returncode if proc.returncode is not None else -1,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


def resolve_claude(claude_path: str) -> str | None:
    if claude_path:
        if os.path.isfile(claude_path):
            return claude_path
        LOG.warning("launcher.claude_path %r is not a file; falling back to PATH", claude_path)
    return shutil.which("claude")


def _first_line(text: str, skip_banner: bool = False) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line and not (skip_banner and line.startswith(_SERVICE_BANNER)):
            return line[:_MAX_REASON]
    return ""


def _backgrounded_id(res: CliResult, default_reason: str) -> str:
    if "workspace not trusted" in (res.stdout + res.stderr).lower():
        raise NotTrustedError("workspace not trusted")
    short_id = parse_backgrounded(res.stdout) if res.returncode == 0 else None
    if short_id is None:
        raise LauncherError(
            _first_line(res.stderr, skip_banner=True)
            or _first_line(res.stdout)
            or default_reason
        )
    return short_id


class ClaudeCli:
    def __init__(self, claude: str, runner: Runner = run_cli) -> None:
        self.claude = claude
        self.runner = runner

    async def list_sessions(self, include_stopped: bool = False) -> list[LaunchedSession]:
        """Running sessions; with `include_stopped`, also stopped ones (no pid)."""
        argv = [self.claude, "agents", "--json"] + (["--all"] if include_stopped else [])
        res = await self.runner(argv, timeout=_AGENTS_TIMEOUT)
        if res.returncode != 0:
            raise LauncherError(_first_line(res.stderr) or "claude agents failed")
        return parse_agents_json(res.stdout)

    async def start(self, cwd: str, name: str) -> str:
        res = await self.runner(build_start_argv(self.claude, name), cwd=cwd, timeout=_START_TIMEOUT)
        return _backgrounded_id(res, "claude --bg failed")

    async def resume(self, session_id: str, cwd: str, name: str | None = None) -> str:
        """Short id of the woken session; one that differs from `session_id[:8]` means a copy was started.

        Pass `name` only for a conversation that was never a background session (see build_resume_argv).
        """
        argv = build_resume_argv(self.claude, session_id, name)
        res = await self.runner(argv, cwd=cwd, timeout=_START_TIMEOUT)
        return _backgrounded_id(res, "claude --bg --resume failed")

    async def stop(self, short_id: str) -> bool:
        res = await self.runner([self.claude, "stop", short_id], timeout=_STOP_TIMEOUT)
        if res.returncode == 0:
            return True
        if res.returncode == 1 and "No session matching" in res.stdout + res.stderr:
            return False
        raise LauncherError(_first_line(res.stderr) or "claude stop failed")

    async def last_activity(self, session_id: str) -> float | None:
        """Wall-clock time of the session's last turn (phone included), from its transcript."""
        return await asyncio.to_thread(transcripts.last_activity, session_id)

    async def session_title(self, session_id: str, *, prompt_fallback: bool = True) -> str | None:
        """What the session is about (ai-title, else first prompt), from its transcript."""
        return await asyncio.to_thread(transcripts.session_title, session_id, prompt_fallback=prompt_fallback)

    async def remote_url(self, short_id: str) -> str | None:
        res = await self.runner([self.claude, "logs", short_id], timeout=_LOGS_TIMEOUT)
        if res.returncode != 0:
            return None
        return extract_remote_url(res.stdout)

    def open_on_laptop(self, session: LaunchedSession) -> None:
        try:
            platform_compat.spawn_terminal(
                session.cwd, session.name,
                [self.claude, "attach", session.short_id],
                clean_env(os.environ),
            )
        except NotImplementedError as exc:
            raise LauncherError("opening a terminal isn't supported here") from exc
        except OSError as exc:
            raise LauncherError(str(exc)[:_MAX_REASON] or "could not open a terminal") from exc

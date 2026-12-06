"""Persistent `agy acp` client: Agent Client Protocol over stdio JSON-RPC 2.0.

One long-lived ``agy acp --process-per-session`` front process serves every
chat. Each ACP session (one per chat conversation, ``cwd`` = the chat's
directory) runs in its own agy worker process, so chats stay isolated from
each other while the bridge keeps a single pipe to supervise. ACP session IDs
are agy conversation IDs (same namespace as ``--conversation`` and
``conversation_summaries.db``), so a chat moves between the print and ACP
backends without losing its conversation.

Wire format: newline-delimited JSON-RPC 2.0 on the child's stdin/stdout.

* Requests we send are correlated by ``id``; an error reply raises
  :class:`AcpRpcError`.
* ``session/update`` notifications are routed to the :class:`SessionListener`
  subscribed for that ``sessionId`` (an ordered queue), and also folded into
  the cached :class:`SessionRecord` (current model/mode/thought level).
* Agent→client requests: ``session/request_permission`` goes to the
  listener's permission callback; anything else gets a ``-32601`` error so
  the agent never waits on us.

If the process dies, every pending request fails with
:class:`AcpConnectionLost` (callers treat it as retryable), all sessions are
forgotten, and the next call restarts the process. Restarts are rate
limited; past the limit :class:`AcpStartError` is raised so the caller can
fall back to print mode.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import importlib.metadata
import json
import logging
import os
import shutil
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src.core import platform_compat as compat
from src.acp.proc import iter_lines, kill_tree

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

LOG = logging.getLogger("antigravity_telegram_bridge")

PROTOCOL_VERSION = 1


def _bridge_version() -> str:
    try:
        return importlib.metadata.version("antigravity-telegram-bridge")
    except importlib.metadata.PackageNotFoundError:
        return "0"


CLIENT_INFO = {"name": "agytele", "title": "Antigravity Telegram Bridge", "version": _bridge_version()}
DEFAULT_ARGS: tuple[str, ...] = ("acp", "--process-per-session")

# JSON-RPC error codes.
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
SESSION_NOT_FOUND = -32002

_REQUEST_TIMEOUT_S = 60.0
_INIT_TIMEOUT_S = 30.0
_CLOSE_GRACE_S = 5.0
_STDERR_TAIL_BYTES = 65_536
_USE_DEFAULT: Any = object()
# More than this many (re)starts inside the window means agy acp is broken; stop trying.
_MAX_STARTS = 3
_START_WINDOW_S = 60.0


class AcpError(Exception):
    """Base class for ACP client errors."""

    def __init__(self, message: str, *, code: int | None = None, data: object = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.data = data


class AcpRpcError(AcpError):
    """The agent answered a request with a JSON-RPC error."""


class AcpConnectionLost(AcpError):
    """The agy acp process exited or its pipe broke; safe to retry."""


class AcpStartError(AcpError):
    """agy acp could not be started or initialized."""


class AcpSessionNotFound(AcpError):
    """Neither session/resume nor session/load could open the conversation."""


@dataclass
class SessionListener:
    """Per-session subscription: ordered updates plus the permission callback."""

    updates: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    on_permission: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None


@dataclass
class SessionRecord:
    """What we know about one attached session in the current process generation."""

    session_id: str
    cwd: str
    generation: int
    available_models: list[str] = field(default_factory=list)
    default_model: str = ""  # model the agent picked when the session was opened
    current_model: str = ""
    available_modes: list[str] = field(default_factory=list)
    current_mode: str = ""
    thought_level: str = ""
    thought_levels: list[str] = field(default_factory=list)
    model_option_id: str = ""  # set when the model is a config option (Claude) rather than session/set_model
    thought_level_option_id: str = ""


def _str(val: object) -> str:
    return val if isinstance(val, str) else ""


def _option_values(opt: dict[str, Any]) -> list[str]:
    values = [_str(o.get("value")) for o in opt.get("options") or [] if isinstance(o, dict)]
    return [v for v in values if v]


def _apply_config_options(rec: SessionRecord, options: object) -> None:
    # Matched by id or category: agy names them "thought_level", Claude uses "model"/"effort".
    if not isinstance(options, list):
        return
    for opt in options:
        if not isinstance(opt, dict):
            continue
        oid, category = _str(opt.get("id")), _str(opt.get("category"))
        if oid == "model" or category == "model":
            rec.model_option_id = oid
            rec.available_models = _option_values(opt)
            rec.current_model = _str(opt.get("currentValue")) or rec.current_model
            rec.default_model = rec.default_model or rec.current_model
        elif oid == "thought_level" or category == "thought_level":
            rec.thought_level_option_id = oid
            rec.thought_level = _str(opt.get("currentValue"))
            rec.thought_levels = _option_values(opt)
        elif oid == "mode":
            rec.current_mode = _str(opt.get("currentValue")) or rec.current_mode


def session_record_from(result: object, *, session_id: str, cwd: str, generation: int) -> SessionRecord:
    """Build a record from a session/new|resume|load result."""
    res = result if isinstance(result, dict) else {}
    rec = SessionRecord(session_id=_str(res.get("sessionId")) or session_id, cwd=cwd,
                        generation=generation)
    models = res.get("models")
    if isinstance(models, dict):
        avail = models.get("availableModels") or []
        rec.available_models = [
            _str(m.get("modelId")) for m in avail if isinstance(m, dict) and _str(m.get("modelId"))
        ]
        rec.current_model = rec.default_model = _str(models.get("currentModelId"))
    modes = res.get("modes")
    if isinstance(modes, dict):
        avail = modes.get("availableModes") or []
        rec.available_modes = [
            _str(m.get("id")) for m in avail if isinstance(m, dict) and _str(m.get("id"))
        ]
        rec.current_mode = _str(modes.get("currentModeId"))
    _apply_config_options(rec, res.get("configOptions"))
    return rec


class AcpConnection:
    """One `agy acp` child process speaking newline-delimited JSON-RPC."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        on_notification: Callable[[dict[str, Any]], None] | None = None,
        on_request: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        label: str = "agy acp",
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.argv = list(argv)
        self.label = label
        self.cwd = cwd
        self.env = env
        self._on_notification = on_notification
        self._on_request = on_request
        self._proc: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._reader: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail = bytearray()
        self.closed = asyncio.Event()

    @property
    def alive(self) -> bool:
        return self._proc is not None and not self.closed.is_set()

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def stderr_tail(self) -> str:
        return self._stderr_tail.decode("utf-8", errors="replace")

    async def start(self) -> None:
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self.argv,
                cwd=self.cwd,
                env=dict(self.env) if self.env is not None else os.environ.copy(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # Own process group/job (and no console window) so close() can kill the whole tree.
                **compat.spawn_kwargs(),
            )
        except (OSError, ValueError) as exc:
            raise AcpStartError(f"cannot start {self.argv[0]}: {exc}") from exc
        self._reader = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            async with aclosing(iter_lines(self._proc.stdout)) as lines:
                async for line in lines:
                    self._dispatch(line)
        except Exception as exc:  # noqa: BLE001 - any reader failure means the pipe is gone
            LOG.warning("%s reader failed: %s", self.label, exc)
        finally:
            self._mark_closed()

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        with contextlib.suppress(Exception):
            while True:
                chunk = await self._proc.stderr.read(65_536)
                if not chunk:
                    break
                self._stderr_tail.extend(chunk)
                if len(self._stderr_tail) > _STDERR_TAIL_BYTES:
                    del self._stderr_tail[: len(self._stderr_tail) - _STDERR_TAIL_BYTES]

    def _mark_closed(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        code = self._proc.returncode if self._proc is not None else None
        err = AcpConnectionLost(f"{self.label} exited (code {code})")
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()

    def _dispatch(self, line: bytes) -> None:
        text = line.decode("utf-8", errors="replace").strip()
        if not text:
            return
        try:
            msg = json.loads(text)
        except ValueError:
            LOG.debug("%s: non-JSON stdout line ignored", self.label)
            return
        if not isinstance(msg, dict):
            return
        if "method" in msg:
            if "id" in msg:
                if self._on_request is None:
                    self._spawn(self.respond_error(msg["id"], METHOD_NOT_FOUND, "not supported"))
                else:
                    self._spawn(self._on_request(msg))
            elif self._on_notification is not None:
                try:
                    self._on_notification(msg)
                except Exception as exc:  # noqa: BLE001 - one bad update must not kill the reader
                    LOG.debug("acp notification handler failed: %s", exc)
            return
        fut = self._pending.pop(msg.get("id"), None) if isinstance(msg.get("id"), int) else None
        if fut is None or fut.done():
            return
        if "error" in msg:
            err = msg.get("error") if isinstance(msg.get("error"), dict) else {}
            code = err.get("code") if isinstance(err.get("code"), int) else None
            message = _str(err.get("message")) or "unknown ACP error"
            fut.set_exception(AcpRpcError(message, code=code, data=err.get("data")))
        else:
            fut.set_result(msg.get("result"))

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda tk: tk.cancelled() or tk.exception())

    async def _write(self, obj: dict[str, Any]) -> None:
        if not self.alive or self._proc is None or self._proc.stdin is None:
            raise AcpConnectionLost(f"{self.label} is not running")
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            try:
                self._proc.stdin.write(data)
                await self._proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError, OSError) as exc:
                self._mark_closed()
                raise AcpConnectionLost(f"{self.label} pipe closed: {exc}") from exc

    async def request(self, method: str, params: dict[str, Any], *, timeout: float | None = _REQUEST_TIMEOUT_S) -> Any:
        """Send a request and await its result; `timeout=None` waits as long as the process lives."""
        self._next_id += 1
        rid = self._next_id
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            if timeout is None:
                return await fut
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as exc:
            raise AcpError(f"{method} timed out after {timeout}s") from exc
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._write({"jsonrpc": "2.0", "method": method, "params": params})

    async def respond(self, rid: object, result: Any) -> None:
        with contextlib.suppress(AcpConnectionLost):
            await self._write({"jsonrpc": "2.0", "id": rid, "result": result})

    async def respond_error(self, rid: object, code: int, message: str) -> None:
        with contextlib.suppress(AcpConnectionLost):
            await self._write({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    async def close(self, grace: float = _CLOSE_GRACE_S) -> None:
        """Close stdin, give agy `grace` seconds to exit, then kill its process tree."""
        proc = self._proc
        if proc is None:
            return
        if proc.stdin is not None:
            with contextlib.suppress(Exception):
                proc.stdin.close()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=grace)
            except (asyncio.TimeoutError, Exception):
                pass
        # Workers spawned by --process-per-session must not outlive the bridge.
        await kill_tree(proc)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=grace)
        self._mark_closed()
        tasks = [tk for tk in (self._reader, self._stderr_task, *self._tasks) if tk is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class AcpClient:
    """Supervises the shared `agy acp` process and the sessions opened on it."""

    def __init__(
        self,
        command: str = "agy",
        *,
        args: Sequence[str] = DEFAULT_ARGS,
        label: str = "agy acp",
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        request_timeout: float = _REQUEST_TIMEOUT_S,
        max_starts: int = _MAX_STARTS,
        start_window_s: float = _START_WINDOW_S,
    ) -> None:
        self.command = command
        self.label = label
        self.args = tuple(args)
        self.cwd = cwd
        self.env = env  # the child's whole environment; None inherits ours
        self.request_timeout = request_timeout
        self._conn: AcpConnection | None = None
        self._start_lock = asyncio.Lock()
        self._starts: collections.deque[float] = collections.deque()
        self._max_starts = max_starts
        self._start_window_s = start_window_s
        self.generation = 0
        self.agent_info: dict[str, Any] = {}
        self.agent_capabilities: dict[str, Any] = {}
        self.sessions: dict[str, SessionRecord] = {}
        self._listeners: dict[str, SessionListener] = {}
        # Called with (session id, update) for an open session's update that no turn is waiting on,
        # such as a turn the agent served over its own remote channel.
        self.on_unsolicited: Callable[[str, dict[str, Any]], None] | None = None
        self._closing = False

    # ── Process lifecycle ──────────────────────────────────────────────

    @property
    def alive(self) -> bool:
        return self._conn is not None and self._conn.alive

    async def start(self) -> None:
        """Start agy acp and run the initialize handshake (idempotent)."""
        await self._ensure()

    async def _ensure(self) -> AcpConnection:
        if self._conn is not None and self._conn.alive:
            return self._conn
        async with self._start_lock:
            if self._conn is not None and self._conn.alive:
                return self._conn
            if self._closing:
                raise AcpStartError("ACP client is shutting down")
            if self._conn is not None:
                LOG.warning("%s exited; restarting. stderr tail: %s", self.label,
                            self._conn.stderr_tail[-500:] or "(empty)")
                await self._conn.close(grace=0.5)
                self._conn = None
            now = time.monotonic()
            while self._starts and now - self._starts[0] > self._start_window_s:
                self._starts.popleft()
            if len(self._starts) >= self._max_starts:
                raise AcpStartError(
                    f"{self.label} restarted {len(self._starts)} times in {self._start_window_s:.0f}s; giving up"
                )
            self._starts.append(now)
            exe = shutil.which(self.command) or self.command
            conn = AcpConnection(
                [exe, *self.args], cwd=self.cwd,
                on_notification=self._on_notification, on_request=self._on_request, label=self.label,
                env=self.env,
            )
            await conn.start()
            try:
                init = await conn.request("initialize", {
                    "protocolVersion": PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                    "clientInfo": CLIENT_INFO,
                }, timeout=_INIT_TIMEOUT_S)
            except AcpError as exc:
                tail = conn.stderr_tail[-500:]
                await conn.close(grace=0.5)
                raise AcpStartError(f"{self.label} initialize failed: {exc.message} {tail}".strip()) from exc
            init = init if isinstance(init, dict) else {}
            self.agent_info = init.get("agentInfo") if isinstance(init.get("agentInfo"), dict) else {}
            caps = init.get("agentCapabilities")
            self.agent_capabilities = caps if isinstance(caps, dict) else {}
            self.generation += 1
            self.sessions.clear()  # sessions never survive a process restart
            self._conn = conn
            LOG.info("%s started pid=%s agent=%s %s", self.label, conn.pid,
                     self.agent_info.get("name", "?"), self.agent_info.get("version", "?"))
            return conn

    async def close(self) -> None:
        """Shut the process down; in-flight prompts fail with AcpConnectionLost."""
        self._closing = True
        conn, self._conn = self._conn, None
        self.sessions.clear()
        if conn is not None:
            await conn.close()

    # ── Incoming traffic ───────────────────────────────────────────────

    def _on_notification(self, msg: dict[str, Any]) -> None:
        if msg.get("method") != "session/update":
            return
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        sid = _str(params.get("sessionId"))
        update = params.get("update")
        if not sid or not isinstance(update, dict):
            return
        rec = self.sessions.get(sid)
        if rec is not None:
            kind = update.get("sessionUpdate")
            if kind == "config_option_update":
                _apply_config_options(rec, update.get("configOptions"))
            elif kind == "current_mode_update":
                rec.current_mode = _str(update.get("currentModeId")) or rec.current_mode
        listener = self._listeners.get(sid)
        if listener is not None:
            listener.updates.put_nowait(update)
        elif rec is not None and self.on_unsolicited is not None:
            self.on_unsolicited(sid, update)

    async def _on_request(self, msg: dict[str, Any]) -> None:
        conn = self._conn
        rid = msg.get("id")
        method = _str(msg.get("method"))
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if conn is None:
            return
        if method != "session/request_permission":
            LOG.warning("%s sent unsupported request %r; replying method-not-found", self.label, method)
            await conn.respond_error(rid, METHOD_NOT_FOUND, f"client does not support {method}")
            return
        listener = self._listeners.get(_str(params.get("sessionId")))
        outcome: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}
        if listener is not None and listener.on_permission is not None:
            try:
                outcome = await listener.on_permission(params)
            except asyncio.CancelledError:
                outcome = {"outcome": {"outcome": "cancelled"}}
            except Exception as exc:  # noqa: BLE001 - a UI failure must still answer the agent
                LOG.warning("permission handler failed: %s", exc)
        else:
            LOG.info("permission request with no active turn; cancelling")
        await conn.respond(rid, outcome)

    # ── Sessions ───────────────────────────────────────────────────────

    def subscribe(self, session_id: str, listener: SessionListener) -> None:
        if session_id in self._listeners:
            raise AcpError(f"session {session_id} already has an active prompt")
        self._listeners[session_id] = listener

    def unsubscribe(self, session_id: str, listener: SessionListener) -> None:
        if self._listeners.get(session_id) is listener:
            del self._listeners[session_id]

    def attached(self, session_id: str) -> SessionRecord | None:
        rec = self.sessions.get(session_id)
        return rec if rec is not None and rec.generation == self.generation and self.alive else None

    async def request(self, method: str, params: dict[str, Any], *, timeout: float | None = _USE_DEFAULT) -> Any:
        """Request on the live process, (re)starting it first if needed."""
        conn = await self._ensure()
        if timeout is _USE_DEFAULT:
            timeout = self.request_timeout
        return await conn.request(method, params, timeout=timeout)

    async def new_session(self, cwd: str) -> SessionRecord:
        res = await self.request("session/new", {"cwd": cwd, "mcpServers": []})
        rec = session_record_from(res, session_id="", cwd=cwd, generation=self.generation)
        if not rec.session_id:
            raise AcpError("session/new returned no sessionId")
        self.sessions[rec.session_id] = rec
        return rec

    async def open_session(self, session_id: str, cwd: str) -> SessionRecord:
        """Attach an existing conversation: session/resume, falling back to session/load."""
        rec = self.attached(session_id)
        if rec is not None:
            return rec
        params = {"sessionId": session_id, "cwd": cwd, "mcpServers": []}
        errors: list[str] = []
        for method in ("session/resume", "session/load"):
            try:
                # Register before the reply so replayed history updates update the record.
                self.sessions[session_id] = SessionRecord(session_id, cwd, self.generation)
                res = await self.request(method, params)
            except AcpRpcError as exc:
                self.sessions.pop(session_id, None)
                errors.append(f"{method}: {exc.message}")
                continue
            except BaseException:
                self.sessions.pop(session_id, None)
                raise
            rec = session_record_from(res, session_id=session_id, cwd=cwd, generation=self.generation)
            self.sessions[session_id] = rec
            return rec
        raise AcpSessionNotFound("; ".join(errors) or f"session {session_id} not found")

    async def latest_session(self, cwd: str) -> str:
        """Most recently updated session for `cwd` (session/list), or "" if none."""
        res = await self.request("session/list", {"cwd": cwd})
        sessions = res.get("sessions") if isinstance(res, dict) else None
        if not isinstance(sessions, list):
            return ""
        valid = [s for s in sessions if isinstance(s, dict) and _str(s.get("sessionId"))]
        valid.sort(key=lambda s: _str(s.get("updatedAt")), reverse=True)
        return _str(valid[0].get("sessionId")) if valid else ""

    def forget_session(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)

    async def close_session(self, session_id: str) -> None:
        """Best effort session/close; the session is forgotten either way."""
        self.sessions.pop(session_id, None)
        if not self.alive:
            return
        with contextlib.suppress(AcpError):
            await self.request("session/close", {"sessionId": session_id}, timeout=5.0)

    async def set_model(self, rec: SessionRecord, model_id: str) -> None:
        if not rec.model_option_id:
            await self.request("session/set_model", {"sessionId": rec.session_id, "modelId": model_id})
            rec.current_model = model_id
            return
        res = await self.request("session/set_config_option", {
            "sessionId": rec.session_id, "configId": rec.model_option_id, "value": model_id,
        })
        rec.current_model = model_id
        if isinstance(res, dict):
            _apply_config_options(rec, res.get("configOptions"))

    async def set_mode(self, rec: SessionRecord, mode_id: str) -> None:
        await self.request("session/set_mode", {"sessionId": rec.session_id, "modeId": mode_id})
        rec.current_mode = mode_id

    async def set_thought_level(self, rec: SessionRecord, level: str) -> None:
        res = await self.request("session/set_config_option", {
            "sessionId": rec.session_id, "configId": rec.thought_level_option_id or "thought_level",
            "value": level,
        })
        rec.thought_level = level
        if isinstance(res, dict):
            _apply_config_options(rec, res.get("configOptions"))

    async def prompt(self, session_id: str, blocks: list[dict[str, Any]]) -> dict[str, Any]:
        """session/prompt; waits for the whole turn (no request timeout)."""
        res = await self.request("session/prompt", {"sessionId": session_id, "prompt": blocks},
                                 timeout=None)
        return res if isinstance(res, dict) else {}

    async def cancel(self, session_id: str) -> None:
        if self._conn is None or not self._conn.alive:
            return
        with contextlib.suppress(AcpError):
            await self._conn.notify("session/cancel", {"sessionId": session_id})


# ── Process-wide active client ─────────────────────────────────────────

_ACTIVE: AcpClient | None = None


def get_active_client() -> AcpClient | None:
    """The daemon's ACP client, or None when the print backend is in use."""
    return _ACTIVE


def set_active_client(client: AcpClient | None) -> None:
    global _ACTIVE
    _ACTIVE = client

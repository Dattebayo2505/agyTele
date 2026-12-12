"""Long-running daemon: poll Telegram, route through agy, reply."""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol

from src.core import platform_compat as compat
from src.agents.base import TurnResult
import src.agents.registry as registry
from src.core.commands import SHOWN_REMOTE_URL, BridgeReply, handle_callback, handle_text_command, phone_button
from src.core.config import Config, load_config
from src.core.health import memory_healthy, record_error, record_latency, record_turn, start_server
from src.core.media import build_media_prompt, clean_inbox, detect_output_files
from src.core.okf_memory import attach_memory
from src.core.queue import TurnQueue
from src.core import idle, run_marker
from src.core.state import (
    DEFAULT_STATE_PATH,
    NO_AGENT,
    ChatState,
    State,
    async_save_state,
    has_project,
    load_state,
    reset_for_fresh_start,
    resolve_chats_root,
)
from src.core.strings import bot_commands, set_language, t
from src.core.telegram import CallbackQuery, InboundMessage, TelegramClient, is_authorized, is_authorized_chat
from src.core.turn import execute_turn
from src.core.webhook import drain_webhook_updates, start_webhook_server, webhook_wakeup

LOG = logging.getLogger("antigravity_telegram_bridge")
DEFAULT_CONFIG_PATH = Path(__file__).parents[2] / "config.json"
DEFAULT_AGY_BIN = "agy"
LONG_POLL_TIMEOUT = 30
MEMORY_CHECK_INTERVAL_S = 30.0
BOT_USERNAME_RETRY_S = 60.0
DEFAULT_WEBHOOK_PORT = 8080
# agy exits 3 when its own --print-timeout fires; 124 is the outer asyncio backstop.
_TIMEOUT_EXIT_CODES = (3, 124)
# Module-level so commands.py can read `src.core.daemon._QUEUE.status()` lazily;
# run() swaps in a fresh instance per daemon run.
_QUEUE = TurnQueue()
_IDLE_CHATS = idle.ChatIdleTracker()
_IDLE_SESSIONS = idle.SessionIdleTracker()
_STOP_CHATS = idle.ChatIdleTracker()
_STOP_SESSIONS = idle.SessionIdleTracker()
_background_tasks: set[asyncio.Task[Any]] = set()


class _TelegramLike(Protocol):
    async def __aenter__(self) -> "_TelegramLike": ...
    async def __aexit__(self, *exc: object) -> None: ...
    async def get_me(self) -> dict[str, Any]: ...
    async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]: ...
    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        keyboard: Any | None = None,
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int | None: ...
    async def send_file(
        self,
        chat_id: int,
        file_path: Any,
        *,
        caption: str = "",
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int | None: ...
    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        keyboard: Any | None = None,
        parse_mode: str | None = "HTML",
    ) -> None: ...
    async def answer_callback_query(self, callback_query_id: str, *, text: str = "") -> None: ...
    async def send_chat_action(
        self, chat_id: int, action: str = "typing", *, message_thread_id: int | None = None
    ) -> None: ...
    async def delete_message(self, chat_id: int, message_id: int) -> None: ...


RunAgyFunc = Callable[..., Awaitable[TurnResult]]


@dataclass(frozen=True)
class DaemonInfo:
    bot_username: str
    started_at: float
    agy_version: str


def _resolve_agy_path() -> str:
    return os.environ.get("AGY_BIN") or DEFAULT_AGY_BIN


def _resolve_chats_root(cfg: Config) -> Path:
    return resolve_chats_root(cfg)


def _peek_chat_state(state: State, chat_id: int, chats_root: Path, cfg: Config) -> tuple[ChatState, bool]:
    """Existing ChatState, or an unregistered new one (True) that touches no disk."""
    cs = state.chats.get(chat_id)
    if cs is not None:
        return cs, False
    return ChatState(chat_dir=str(chats_root / str(chat_id)), agent=cfg.agent), True


async def _register_chat_state(state: State, chat_id: int, cs: ChatState) -> ChatState:
    cs = state.chats.setdefault(chat_id, cs)
    await asyncio.to_thread(Path(cs.chat_dir).mkdir, parents=True, exist_ok=True)
    return cs


async def _ensure_chat_state_async(state: State, chat_id: int, chats_root: Path, cfg: Config) -> ChatState:
    cs, _new = _peek_chat_state(state, chat_id, chats_root, cfg)
    return await _register_chat_state(state, chat_id, cs)


async def _save_state_quietly(state_path: Path, state: State) -> None:
    try:
        await async_save_state(state_path, state)
    except Exception as err:
        LOG.error("state save failed: %s", type(err).__name__)


# ── Per-chat serialization ──────────────────────────────────────────


class _LockSlot:
    __slots__ = ("lock", "users")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.users = 0


_CHAT_LOCKS: dict[int, _LockSlot] = {}


@contextlib.asynccontextmanager
async def _chat_lock(chat_id: int) -> AsyncIterator[None]:
    """Serialize turns per chat; idle locks are dropped so the map stays small."""
    slot = _CHAT_LOCKS.get(chat_id)
    if slot is None:
        slot = _CHAT_LOCKS[chat_id] = _LockSlot()
    slot.users += 1
    try:
        async with slot.lock:
            yield
    finally:
        slot.users -= 1
        if slot.users == 0 and _CHAT_LOCKS.get(chat_id) is slot:
            del _CHAT_LOCKS[chat_id]


# ── Turn execution ───────────────────────────────────────────────────


def _clean_bot_name(bot_username: str) -> str:
    return bot_username.lstrip("@").lower() if bot_username and bot_username != "?" else ""


def _mention_re(clean_bot: str) -> re.Pattern[str]:
    # The lookahead stops "@my_bot" from matching inside "@my_bot_2".
    return re.compile(rf"(?i)@{re.escape(clean_bot)}(?=\s|$|[^\w])")


def _has_media(msg: InboundMessage) -> bool:
    return any(
        getattr(msg, attr, None)
        for attr in ("photo", "document", "voice", "audio", "video", "video_note")
    )


async def _do_turn(
    msg: InboundMessage, tg: _TelegramLike, cs: ChatState,
    cfg: Config, state: State | None = None,
) -> None:
    prompt = await build_media_prompt(msg, tg, cs, cfg)
    if prompt is None:
        return
    try:
        await tg.send_chat_action(msg.chat_id, "typing", message_thread_id=msg.message_thread_id)
    except Exception:
        pass
    started = time.monotonic()
    text, code, remote_url = await execute_turn(tg, msg.chat_id, prompt, msg, cs, cfg)
    record_latency((time.monotonic() - started) * 1000.0)
    if code in _TIMEOUT_EXIT_CODES:
        record_error()
        # Keep any partial answer; the timeout notice says why it stopped.
        reply = f"{text}\n\n{t('turn_timed_out')}" if text else t("turn_timed_out")
    elif code == 130:
        reply = text or t("turn_stopped")
    elif code != 0:
        record_error()
        # On failure execute_turn returns the sanitized agy/API error (or a
        # partial response) as text; prefer it over the generic code message.
        reply = text or t("agy_failed", code=code, agent=registry.agent_for(cs, cfg).label)
    else:
        record_turn()
        if not cs.has_session:
            cs.has_session = True
        cs.turn_count += 1
        reply = text or t("empty_reply")
    # Post-turn maintenance: update OKF memory layer, clean inbox
    try:
        await asyncio.to_thread(
            attach_memory, cs.chat_dir, state, chat_id=msg.chat_id,
            agent_label=registry.agent_for(cs, cfg).label,
        )
    except Exception as err:
        LOG.debug("attach_memory failed: %s", type(err).__name__)
    try:
        await asyncio.to_thread(clean_inbox, cs.chat_dir)
    except Exception as err:
        LOG.debug("clean_inbox failed: %s", type(err).__name__)

    # Detect referenced output files and deliver at most 1 valid file.
    # Failed turns may echo arbitrary paths from errors, so only successes qualify.
    if code == 0:
        try:
            output_files = await asyncio.to_thread(detect_output_files, reply, cs.chat_dir)
            if output_files:
                await tg.send_file(
                    msg.chat_id,
                    output_files[0],
                    message_thread_id=msg.message_thread_id,
                    reply_to_message_id=msg.message_id if msg.chat_id < 0 else None,
                )
        except Exception as err:
            LOG.warning("Failed to send output file: %s", type(err).__name__)

    # The link stays the same across resumes, so offer it only when it is new to this chat.
    keyboard = None
    if code == 0 and remote_url and SHOWN_REMOTE_URL.get(msg.chat_id) != remote_url:
        keyboard = phone_button(remote_url)
    try:
        await tg.send_message(
            msg.chat_id,
            reply,
            keyboard=keyboard,
            message_thread_id=msg.message_thread_id,
            reply_to_message_id=msg.message_id if msg.chat_id < 0 else None
        )
        if keyboard:
            SHOWN_REMOTE_URL[msg.chat_id] = remote_url
    except Exception as err:
        LOG.error("sendMessage failed: %s", type(err).__name__)


def _touch_idle(chat_id: int) -> None:
    now = time.monotonic()
    _IDLE_CHATS.touch(chat_id, now)
    _STOP_CHATS.touch(chat_id, now)


async def _run_turn_locked(
    msg: InboundMessage, tg: _TelegramLike, cfg: Config,
    state: State, state_path: Path, chats_root: Path,
) -> None:
    # The lock must be the first suspension point: asyncio.Lock queues waiters
    # FIFO, so taking it before any await keeps same-chat turns in arrival order.
    async with _chat_lock(msg.chat_id):
        _touch_idle(msg.chat_id)
        cs = await _ensure_chat_state_async(state, msg.chat_id, chats_root, cfg)
        try:
            await _do_turn(msg, tg, cs, cfg, state=state)
        finally:
            # The quiet stretch starts when the reply lands, not when the message arrived.
            _touch_idle(msg.chat_id)
            await _save_state_quietly(state_path, state)


async def _notify_internal_error(tg: _TelegramLike, msg: InboundMessage) -> None:
    try:
        await tg.send_message(msg.chat_id, t("internal_error"), message_thread_id=msg.message_thread_id)
    except Exception:
        pass


async def _drain_queue(
    queue: TurnQueue, tg: _TelegramLike, state: State, state_path: Path,
    chats_root: Path, cfg: Config,
) -> None:
    """Run queued non-owner turns one by one; one failure never strands the rest."""
    while True:
        item = queue.next()
        if item is None:
            return
        nxt_msg, nxt_fut = item
        try:
            await _run_turn_locked(nxt_msg, tg, cfg, state, state_path, chats_root)
        except Exception:
            LOG.error("queued turn failed", exc_info=True)
            await _notify_internal_error(tg, nxt_msg)
        finally:
            queue.complete()
            if not nxt_fut.done():
                nxt_fut.set_result(None)


async def _send_document_reply(
    tg: _TelegramLike, msg: InboundMessage | CallbackQuery, doc: Path, caption: str,
) -> None:
    """Send a reply's temp document, then delete it and its folder whether or not the send worked."""
    try:
        await tg.send_file(msg.chat_id, doc, caption=caption, message_thread_id=msg.message_thread_id)
    except Exception as err:
        LOG.error("send document failed: %s", type(err).__name__)
        with contextlib.suppress(Exception):
            await tg.send_message(msg.chat_id, t("document_send_failed"), message_thread_id=msg.message_thread_id)
    finally:
        with contextlib.suppress(OSError):
            doc.unlink(missing_ok=True)
        # rmdir only removes an empty folder, so a document outside its own temp folder is safe.
        with contextlib.suppress(OSError):
            doc.parent.rmdir()


async def _process_text(
    msg: InboundMessage, tg: _TelegramLike, state: State,
    state_path: Path, chats_root: Path, cfg: Config,
    info: DaemonInfo,
) -> None:
    if not is_authorized(msg, cfg.telegram):
        LOG.info("drop unauthorized message update=%s", msg.update_id)
        return

    stripped = msg.text.strip()
    is_group = msg.chat_id < 0
    clean_bot = _clean_bot_name(info.bot_username)

    if stripped.startswith("/"):
        # Don't create a chat dir or write state for commands aimed elsewhere.
        cs, is_new = _peek_chat_state(state, msg.chat_id, chats_root, cfg)
        reply = await handle_text_command(msg, cs, cfg, bot_username=info.bot_username)
        if reply is not None:
            if is_new:
                await _register_chat_state(state, msg.chat_id, cs)
            await _save_state_quietly(state_path, state)
            if reply.document is not None:
                await _send_document_reply(tg, msg, reply.document, reply.text)
                return
            try:
                await tg.send_message(msg.chat_id, reply.text, keyboard=reply.keyboard, message_thread_id=msg.message_thread_id)
            except Exception as err:
                LOG.error("sendMessage failed: %s", type(err).__name__)
        return

    if is_group:
        mention = _mention_re(clean_bot) if clean_bot else None
        is_mentioned = bool(mention and mention.search(msg.text))
        is_reply_to_me = bool(
            clean_bot and msg.reply_to_bot_username and msg.reply_to_bot_username.lstrip("@").lower() == clean_bot
        )

        if not (is_mentioned or is_reply_to_me):
            return

        if is_mentioned and mention is not None:
            cleaned_text = mention.sub("", msg.text)
            cleaned_text = re.sub(r" +", " ", cleaned_text).strip()
            msg = dataclasses.replace(msg, text=cleaned_text)
            if not msg.text and not _has_media(msg):
                return

    cs, _new = _peek_chat_state(state, msg.chat_id, chats_root, cfg)
    if cs.agent == NO_AGENT:
        from src.core.start_menu import render_start_menu  # lazy: imports commands

        reply = render_start_menu(cs, cfg, header="pick_first")
        try:
            await tg.send_message(msg.chat_id, reply.text, keyboard=reply.keyboard,
                                  message_thread_id=msg.message_thread_id)
        except Exception as err:
            LOG.warning("start menu send failed: %s", type(err).__name__)
        return

    queue = _QUEUE
    holds_slot = not queue.bypasses_queue(msg.user_id)
    status = await queue.submit(msg)
    if status is not None:
        try:
            await tg.send_message(msg.chat_id, status, message_thread_id=msg.message_thread_id)
        except Exception as err:
            LOG.warning("queue status send failed: %s", type(err).__name__)
        # Stay in flight until the queued turn has run, so its update isn't
        # committed early; shield so shutdown cancellation doesn't cancel the handle.
        waiter = queue.waiter_for(msg)
        if waiter is not None:
            await asyncio.shield(waiter)
        return

    try:
        await _run_turn_locked(msg, tg, cfg, state, state_path, chats_root)
    finally:
        # Only the holder of the global slot releases it and drains, so an
        # owner turn can never clear a running non-owner turn's slot.
        if holds_slot:
            queue.complete()
            await _drain_queue(queue, tg, state, state_path, chats_root, cfg)


async def _process_callback(
    cq: CallbackQuery, tg: _TelegramLike, state: State,
    state_path: Path, chats_root: Path, cfg: Config, info: DaemonInfo,
) -> None:
    if not is_authorized(
        InboundMessage(update_id=cq.update_id, chat_id=cq.chat_id,
                       user_id=cq.user_id, message_id=cq.message_id, text=""),
        cfg.telegram,
    ):
        LOG.info("drop unauthorized callback update=%s", cq.update_id)
        try:
            await tg.answer_callback_query(cq.callback_query_id, text="Not authorized")
        except Exception as err:
            LOG.debug("answerCallbackQuery failed: %s", type(err).__name__)
        return

    cs, is_new = _peek_chat_state(state, cq.chat_id, chats_root, cfg)
    reply = await handle_callback(cq, cs, cfg)
    if is_new:
        await _register_chat_state(state, cq.chat_id, cs)
    await _save_state_quietly(state_path, state)

    try:
        await tg.answer_callback_query(cq.callback_query_id, text=reply.toast)
    except Exception:
        pass
    if reply.document is not None:
        await _send_document_reply(tg, cq, reply.document, reply.text)
        return
    if not getattr(reply, "edit_message", True):
        # e.g. stop_turn: turn.py deletes the status message itself, so editing would race it.
        return
    try:
        await tg.edit_message_text(
            cq.chat_id, cq.message_id, reply.text, keyboard=reply.keyboard
        )
    except Exception as err:
        LOG.warning("editMessageText failed (sending fresh): %s", type(err).__name__)
        try:
            await tg.send_message(cq.chat_id, reply.text, keyboard=reply.keyboard, message_thread_id=cq.message_thread_id)
        except Exception as err2:
            LOG.error("fallback sendMessage failed: %s", type(err2).__name__)


async def _safe_process_text(
    msg: InboundMessage, tg: _TelegramLike, state: State, state_path: Path,
    chats_root: Path, cfg: Config, info: DaemonInfo,
) -> None:
    try:
        await _process_text(msg, tg, state, state_path, chats_root, cfg, info)
    except Exception:
        LOG.error("Error in _process_text", exc_info=True)
        await _notify_internal_error(tg, msg)


async def _safe_process_callback(
    cq: CallbackQuery, tg: _TelegramLike, state: State, state_path: Path,
    chats_root: Path, cfg: Config, info: DaemonInfo,
) -> None:
    try:
        await _process_callback(cq, tg, state, state_path, chats_root, cfg, info)
    except Exception:
        LOG.error("Error in _process_callback", exc_info=True)
        try:
            await tg.answer_callback_query(cq.callback_query_id, text=t("internal_error_toast"))
        except Exception:
            pass


# ── Idle notices and auto-stop ────────────────────────────────────────


def _chat_busy(chat_id: int) -> bool:
    import src.core.turn  # lazy: turn imports heavy runner modules

    return chat_id in _CHAT_LOCKS or src.core.turn.is_turn_active(chat_id)


def _idle_chats(state: State, chats_root: Path, now: float, after_s: float) -> list[tuple[int, ChatState]]:
    """Project chats with an agent that have been quiet long enough and weren't told yet."""
    eligible = {
        chat_id: cs for chat_id, cs in list(state.chats.items())
        if cs.agent != NO_AGENT and has_project(cs, chats_root) and not _chat_busy(chat_id)
    }
    return [(chat_id, eligible[chat_id]) for chat_id in _IDLE_CHATS.due(eligible, after_s, now)]


async def _send_notice(tg: _TelegramLike, chat_id: int, reply: BridgeReply) -> None:
    try:
        await tg.send_message(chat_id, reply.text, keyboard=reply.keyboard)
    except Exception as err:
        LOG.warning("idle notice not sent to chat %d: %s", chat_id, type(err).__name__)


def _recent_since(mtime: float | None, stop_s: float, now: float) -> float | None:
    """The monotonic time of activity at wall time `mtime`, if it's newer than `stop_s`."""
    if mtime is None:
        return None
    age = max(0.0, time.time() - mtime)
    return now - age if age < stop_s else None


async def _close_idle_chats(tg: _TelegramLike, state: State, cfg: Config, now: float) -> None:
    """Close agent sessions in chats quiet for `idle.stop_after_minutes`; the conversation is kept."""
    # Unlike notices this includes the default folder: the point is freeing the session.
    eligible = {
        chat_id: cs for chat_id, cs in list(state.chats.items())
        if cs.agent != NO_AGENT and cs.conversation_id and not _chat_busy(chat_id)
    }
    stop_s = cfg.idle.stop_after_minutes * 60.0
    for chat_id in _STOP_CHATS.due(eligible, stop_s, now):
        cs = eligible[chat_id]
        agent = registry.agent_for(cs, cfg)
        session_id = cs.conversation_id
        if not agent.holds_session(session_id) or _chat_busy(chat_id):
            continue
        # Remote Control turns never reach the bridge, so the transcript is the only sign of them.
        since = _recent_since(await agent.last_activity(session_id), stop_s, now)
        if since is not None:
            _STOP_CHATS.touch(chat_id, since)
            continue
        # Holding the chat lock makes a message sent meanwhile wait, then resume from disk.
        async with _chat_lock(chat_id):
            await agent.release_session(session_id)
            SHOWN_REMOTE_URL.pop(chat_id, None)
        LOG.info("idle auto-stop: closed %s session %s in chat %d (%s)",
                 agent.name, session_id, chat_id, os.path.basename(os.path.normpath(cs.chat_dir)))
        await _send_notice(tg, chat_id, idle.closed_chat_notice(cs, cfg))


async def _stop_idle_sessions(tg: _TelegramLike, cli: Any, sessions: list[Any], owners: list[int],
                              cfg: Config) -> None:
    """Stop background sessions not working for `idle.stop_after_minutes` and tell the owner."""
    from src.launcher.cli import LauncherError

    minutes = cfg.idle.stop_after_minutes
    now = time.monotonic()
    for s in _STOP_SESSIONS.due(sessions, minutes * 60.0, now):
        # A short phone turn can start and finish between two polls of `claude agents`.
        since = _recent_since(await cli.last_activity(s.session_id), minutes * 60.0, now)
        if since is not None:
            _STOP_SESSIONS.restart(s.short_id, since)
            continue
        try:
            stopped = await cli.stop(s.short_id)
        except LauncherError as err:
            LOG.warning("idle auto-stop of background session %s failed: %s", s.short_id, err)
            _STOP_SESSIONS.rearm(s.short_id)
            continue
        if not stopped:
            continue  # already gone; nothing worth telling
        LOG.info("idle auto-stop: stopped background session %s (%s)", s.short_id, s.cwd or s.name)
        reply = idle.stopped_session_notice(s, minutes)
        for chat_id in owners:
            await _send_notice(tg, chat_id, reply)


async def _check_idle(tg: _TelegramLike, state: State, chats_root: Path, cfg: Config) -> None:
    after_s = cfg.idle.after_minutes * 60.0
    now = time.monotonic()
    if cfg.idle.after_minutes > 0:
        for chat_id, cs in _idle_chats(state, chats_root, now, after_s):
            LOG.info("idle notice: chat %d", chat_id)
            await _send_notice(tg, chat_id, idle.chat_notice(cs, cfg))
    if cfg.idle.stop_after_minutes > 0:
        await _close_idle_chats(tg, state, cfg, now)

    owners = _start_menu_chats(cfg)
    if not cfg.launcher.enabled or not owners:
        return
    from src.launcher import menu as launcher_menu  # lazy: menu imports commands
    from src.launcher.cli import LauncherError

    cli = launcher_menu.make_cli(cfg)
    if cli is None:
        return
    try:
        sessions = await cli.list_sessions()
    except LauncherError as err:
        LOG.debug("idle check: claude agents failed: %s", err)
        return
    if cfg.idle.after_minutes > 0:
        duration = idle.format_minutes(cfg.idle.after_minutes)
        for s in _IDLE_SESSIONS.due(sessions, after_s, time.monotonic()):
            LOG.info("idle notice: background session %s", s.short_id)
            reply = launcher_menu.idle_notice(s, duration)
            for chat_id in owners:
                await _send_notice(tg, chat_id, reply)
    if cfg.idle.stop_after_minutes > 0:
        await _stop_idle_sessions(tg, cli, sessions, owners, cfg)


async def _idle_loop(
    tg: _TelegramLike, state: State, chats_root: Path, cfg: Config,
    stop_event: asyncio.Event, interval: float = idle.CHECK_INTERVAL_S,
) -> None:
    while not stop_event.is_set():
        await _sleep_unless_stopped(stop_event, interval)
        if stop_event.is_set():
            return
        try:
            await _check_idle(tg, state, chats_root, cfg)
        except Exception:
            LOG.warning("idle check failed", exc_info=True)


# ── Update intake ────────────────────────────────────────────────────


async def _cancel_and_wait(*tasks: asyncio.Future[Any] | None) -> None:
    """Cancel tasks and wait for them, so none is left pending or unretrieved."""
    live = [tk for tk in tasks if tk is not None]
    for tk in live:
        if not tk.done():
            tk.cancel()
    if live:
        await asyncio.gather(*live, return_exceptions=True)


async def _sleep_unless_stopped(stop_event: asyncio.Event | None, seconds: float) -> None:
    if stop_event is None:
        await asyncio.sleep(seconds)
        return
    try:
        await asyncio.wait_for(stop_event.wait(), seconds)
    except asyncio.TimeoutError:
        pass


async def _fetch_updates(
    tg: _TelegramLike, offset: int, stop_event: asyncio.Event | None = None
) -> list[dict[str, Any]]:
    if stop_event is not None and stop_event.is_set():
        return []
    fetch = asyncio.ensure_future(
        tg.get_updates(offset=offset, timeout=LONG_POLL_TIMEOUT)
    )
    stop_task: asyncio.Future[Any] | None = None
    waiters: set[asyncio.Future[Any]] = {fetch}
    if stop_event is not None:
        stop_task = asyncio.ensure_future(stop_event.wait())
        waiters.add(stop_task)
    try:
        done, _pending = await asyncio.wait(
            waiters,
            return_when=asyncio.FIRST_COMPLETED,
            timeout=LONG_POLL_TIMEOUT + 5,
        )
        if fetch not in done:
            # Stop requested (or timed out) — abandon the poll so shutdown
            # does not have to wait out a 30s long-poll.
            return []
        try:
            result = fetch.result()
        except Exception as err:
            # str(err) is empty for some httpx exceptions (e.g. bare
            # ReadTimeout), so include the exception type for diagnosability.
            LOG.warning("getUpdates failed: %s: %s", type(err).__name__, err)
            await _sleep_unless_stopped(stop_event, 2.0)
            return []
        return result if isinstance(result, list) else []
    finally:
        await _cancel_and_wait(fetch, stop_task)


async def _wait_for_webhook(
    stop_event: asyncio.Event, timeout: float = MEMORY_CHECK_INTERVAL_S,
) -> list[dict[str, Any]]:
    """Webhook mode: sleep until an update arrives or stop is requested."""
    wake = webhook_wakeup()
    if not wake.is_set() and not stop_event.is_set():
        wake_task = asyncio.ensure_future(wake.wait())
        stop_task = asyncio.ensure_future(stop_event.wait())
        try:
            await asyncio.wait(
                {wake_task, stop_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            await _cancel_and_wait(wake_task, stop_task)
    wake.clear()
    return drain_webhook_updates()


def _update_id(upd: Any) -> int | None:
    if not isinstance(upd, dict):
        return None
    uid = upd.get("update_id")
    if isinstance(uid, bool) or not isinstance(uid, int) or uid < 0:
        return None
    return uid


def _update_kind(upd: dict[str, Any]) -> str:
    for key in upd:
        if key != "update_id" and isinstance(key, str):
            return key[:32]
    return "unknown"


class _UpdateWatermark:
    """Tracks which update_ids are safe to persist as `last_update_id`.

    Updates handed to background tasks stay "in flight" until they finish;
    the committed watermark never passes the oldest in-flight update, so a
    crash or shutdown mid-turn doesn't record it as handled.
    """

    def __init__(self, start: int) -> None:
        self._floor = start
        self.max_seen = start
        self.in_flight: set[int] = set()

    def poll_offset(self) -> int:
        return self.max_seen + 1

    def ignore(self, uid: int) -> None:
        self.max_seen = max(self.max_seen, uid)

    def begin(self, uid: int) -> None:
        self.ignore(uid)
        self.in_flight.add(uid)

    def done(self, uid: int) -> None:
        self.in_flight.discard(uid)

    def committed(self) -> int:
        if self.in_flight:
            value = min(self.in_flight) - 1
        else:
            value = self.max_seen
        self._floor = max(self._floor, value)
        return self._floor


async def _detect_bot_username(tg: Any) -> str:
    try:
        me = await tg.get_me()
        uname = me.get("username") if isinstance(me, dict) else None
        return f"@{uname}" if isinstance(uname, str) and uname else "?"
    except Exception as err:
        LOG.warning("getMe failed: %s", type(err).__name__)
    return "?"


async def _register_bot_commands(tg: Any) -> None:
    # Best-effort: a missing "/" menu is cosmetic and must never block startup.
    try:
        await tg.set_my_commands(bot_commands())
    except Exception as err:
        LOG.warning("setMyCommands failed: %s", type(err).__name__)


async def run(
    *, cfg: Config, state_path: Path, chats_root: Path,
    tg: _TelegramLike, info: DaemonInfo,
    stop_event: asyncio.Event, webhook_mode: bool = False,
) -> None:
    global _QUEUE, _IDLE_CHATS, _IDLE_SESSIONS, _STOP_CHATS, _STOP_SESSIONS
    # Rate limiter uses its built-in defaults (5s cooldown, 10 msgs/60s
    # sliding window per non-owner user). See src/queue.py for tuning.
    _QUEUE = TurnQueue(
        owner_chat_id=cfg.telegram.allowed_user_ids[0] if cfg.telegram.allowed_user_ids else None
    )
    queue = _QUEUE
    _background_tasks.clear()
    _CHAT_LOCKS.clear()
    _IDLE_CHATS = idle.ChatIdleTracker()
    _IDLE_SESSIONS = idle.SessionIdleTracker()
    _STOP_CHATS = idle.ChatIdleTracker()
    _STOP_SESSIONS = idle.SessionIdleTracker()
    await asyncio.to_thread(chats_root.mkdir, parents=True, exist_ok=True)
    state = await asyncio.to_thread(load_state, state_path, chats_root)
    marks = _UpdateWatermark(state.last_update_id)
    saved_offset = state.last_update_id
    last_mem_check = time.monotonic()
    last_bot_probe = time.monotonic()

    async def persist_offset() -> None:
        nonlocal saved_offset
        state.last_update_id = marks.committed()
        if state.last_update_id != saved_offset:
            saved_offset = state.last_update_id
            await _save_state_quietly(state_path, state)

    async def tracked(uid: int, fn: Callable[..., Awaitable[None]], *args: Any) -> None:
        try:
            await fn(*args)
        except asyncio.CancelledError:
            # Aborted mid-turn: leave it in flight so it is never committed.
            raise
        except Exception:
            LOG.error("background task failed", exc_info=True)
        marks.done(uid)
        await persist_offset()

    def dispatch(uid: int, fn: Callable[..., Awaitable[None]], *args: Any) -> None:
        marks.begin(uid)
        task = asyncio.create_task(tracked(uid, fn, *args))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)

    idle_task = (asyncio.create_task(_idle_loop(tg, state, chats_root, cfg, stop_event))
                 if cfg.idle.active else None)
    try:
        while not stop_event.is_set():
            # Health gate: check memory on a wall-clock interval. Self-terminate
            # if over limit so systemd Restart=on-failure brings up a clean
            # replacement.
            now = time.monotonic()
            if now - last_mem_check >= MEMORY_CHECK_INTERVAL_S:
                last_mem_check = now
                if not memory_healthy():
                    LOG.critical("memory limit exceeded — triggering self-restart")
                    stop_event.set()
                    break
            if info.bot_username == "?" and now - last_bot_probe >= BOT_USERNAME_RETRY_S:
                # Startup getMe failed; without a username, mentions and
                # /cmd@other_bot filtering can't work, so keep retrying.
                last_bot_probe = now
                uname = await _detect_bot_username(tg)
                if uname != "?":
                    info = dataclasses.replace(info, bot_username=uname)

            if webhook_mode:
                updates = await _wait_for_webhook(stop_event)
            else:
                updates = await _fetch_updates(tg, marks.poll_offset(), stop_event)

            for upd in updates:
                uid = _update_id(upd)
                if uid is None:
                    LOG.warning("ignoring malformed update")
                    continue
                if uid in marks.in_flight:
                    continue
                LOG.info("Received update %d type=%s", uid, _update_kind(upd))
                LOG.debug("update %d keys=%s", uid, sorted(k for k in upd if isinstance(k, str)))

                try:
                    msg = parse_update_for_daemon(upd)
                    cq = None if msg is not None else parse_callback_for_daemon(upd)
                except Exception as err:
                    LOG.warning("unparseable update %d: %s", uid, type(err).__name__)
                    marks.ignore(uid)
                    continue

                if msg is not None:
                    # Authorization is checked before rate limiting so that
                    # unauthorized senders can't pollute the rate limiter's
                    # per-user state (unbounded dict growth) or learn
                    # anything about the bot from its replies.
                    if not is_authorized(msg, cfg.telegram):
                        LOG.info("drop unauthorized update=%d", uid)
                        marks.ignore(uid)
                        continue
                    allowed, wait = queue.check_rate_limit(msg.user_id)
                    if not allowed:
                        marks.ignore(uid)
                        try:
                            await tg.send_message(
                                msg.chat_id,
                                t("rate_limited", wait=queue.format_wait(wait)),
                                message_thread_id=msg.message_thread_id,
                            )
                        except Exception as err:
                            LOG.warning("rate-limit notice failed: %s", type(err).__name__)
                        continue
                    dispatch(uid, _safe_process_text, msg, tg, state, state_path,
                             chats_root, cfg, info)
                    continue

                if cq is not None:
                    dispatch(uid, _safe_process_callback, cq, tg, state, state_path,
                             chats_root, cfg, info)
                    continue

                marks.ignore(uid)

            await persist_offset()
            if not updates:
                await asyncio.sleep(0)
    finally:
        await _cancel_and_wait(idle_task)
        if _background_tasks:
            await _cancel_and_wait(*list(_background_tasks))
        state.last_update_id = marks.committed()
        await _save_state_quietly(state_path, state)


# Aliases to avoid name collisions in the loop above
from src.core.telegram import parse_callback_query as parse_callback_for_daemon
from src.core.telegram import parse_update as parse_update_for_daemon


def _configure_logging() -> None:
    """Set up logging.

    On Linux, systemd captures stdout via StandardOutput=append: and
    rotates it with logrotate, so stdout alone is enough. A Windows
    Scheduled Task can do neither, so setting AGY_BRIDGE_LOG_FILE adds a
    self-rotating file handler. Unset — the systemd path — behavior is
    unchanged.
    """
    # pythonw.exe (the Windows task) has no console, so sys.stderr is None there.
    console: logging.Handler = logging.StreamHandler() if sys.stderr is not None else logging.NullHandler()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[console],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    log_file = os.environ.get("AGY_BRIDGE_LOG_FILE")
    if not log_file:
        return

    from logging.handlers import RotatingFileHandler

    path = Path(log_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path, maxBytes=8 * 1024 * 1024, backupCount=8, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.getLogger().addHandler(handler)


def _webhook_settings() -> tuple[str, int]:
    """Webhook URL/port from AGY_WEBHOOK_* (or legacy CTI_WEBHOOK_*) env vars."""
    url = (os.environ.get("AGY_WEBHOOK_URL") or os.environ.get("CTI_WEBHOOK_URL") or "").strip()
    raw_port = (os.environ.get("AGY_WEBHOOK_PORT") or os.environ.get("CTI_WEBHOOK_PORT") or "").strip()
    port = DEFAULT_WEBHOOK_PORT
    if raw_port:
        try:
            port = int(raw_port)
        except ValueError:
            LOG.warning("ignoring invalid webhook port")
        if not 1 <= port <= 65535:
            LOG.warning("ignoring out-of-range webhook port")
            port = DEFAULT_WEBHOOK_PORT
    return url, port


def _start_menu_chats(cfg: Config) -> list[int]:
    """Private chats with each allowed user, where the start menu goes after a fresh start."""
    return [uid for uid in cfg.telegram.allowed_user_ids if is_authorized_chat(uid, cfg.telegram)]


async def _prepare_fresh_start(state_path: Path, chats_root: Path, cfg: Config) -> State:
    """Clear every chat's agent, project and session, and save that before polling starts."""
    state = await asyncio.to_thread(load_state, state_path, chats_root)
    reset_for_fresh_start(state, chats_root, _start_menu_chats(cfg))
    await _save_state_quietly(state_path, state)
    LOG.info("fresh start: cleared agent and project for %d chat(s)", len(state.chats))
    return state


async def _announce_fresh_start(tg: _TelegramLike, state: State, cfg: Config) -> None:
    from src.core.start_menu import render_start_menu  # lazy: imports commands

    for chat_id in _start_menu_chats(cfg):
        cs = state.chats.get(chat_id)
        if cs is None:
            continue
        reply = render_start_menu(cs, cfg, header="started")
        try:
            await tg.send_message(chat_id, reply.text, keyboard=reply.keyboard)
        except Exception as err:
            # Telegram refuses chats the user never opened with the bot; that is not an error here.
            LOG.warning("start menu not sent to chat %d: %s", chat_id, type(err).__name__)


async def _start_agents(cfg: Config) -> None:
    """Start every installed agent; one failing start must not keep the others down."""
    for a in registry.all_agents():
        try:
            await a.start(cfg)
        except Exception as err:  # noqa: BLE001 - the bridge still serves the other agents
            LOG.error("%s agent failed to start: %s", a.name, err)


async def _close_agents() -> None:
    """Close every installed agent, each on its own so one failure can't leak the rest."""
    for a in registry.all_agents():
        try:
            await a.close()
        except Exception as err:  # noqa: BLE001 - shutdown must continue
            LOG.warning("%s agent shutdown failed: %s", a.name, err)


def _claude_log_suffix() -> str:
    """` claude_adapter=<path> available=<bool>` when a Claude agent is installed, else ""."""
    try:
        claude = registry.get("claude")
    except KeyError:
        return ""
    path = getattr(claude, "resolved_path", "") or "(none)"
    try:
        ok = bool(claude.available()[0])
    except Exception:  # noqa: BLE001 - a log line must not stop startup
        ok = False
    return f" claude_adapter={path} available={ok}"


def main() -> None:
    _configure_logging()

    cfg_path = Path(os.environ.get("AGY_BRIDGE_CONFIG") or DEFAULT_CONFIG_PATH)
    state_path = Path(os.environ.get("AGY_BRIDGE_STATE") or DEFAULT_STATE_PATH)
    cfg = load_config(cfg_path)
    # Select the message catalogue before anything user-facing is emitted.
    set_language(cfg.language)
    chats_root = _resolve_chats_root(cfg)
    registry.install(registry.default_agents(_resolve_agy_path(), chats_root=chats_root, cfg=cfg))
    agent = registry.get("agy")
    stop = asyncio.Event()
    marker = run_marker.marker_path(state_path)
    stop_requested = False

    def _request_stop() -> None:
        nonlocal stop_requested
        stop_requested = True
        stop.set()

    async def _go() -> None:
        loop = asyncio.get_running_loop()
        compat.install_stop_handlers(loop, _request_stop)

        health_srv: asyncio.AbstractServer | None = None
        try:
            health_srv = await start_server()
        except OSError as err:
            # A busy port must not take the bridge down; health is diagnostics only.
            LOG.warning("health server disabled: %s", err)

        wh_task: asyncio.Task | None = None
        wh_url, wh_port = _webhook_settings()
        webhook_mode = False

        tg = TelegramClient(cfg.telegram.bot_token)
        try:
            async with tg:
                bot_username = await _detect_bot_username(tg)
                await _register_bot_commands(tg)
                agy_version = await asyncio.to_thread(agent.version)
                info = DaemonInfo(
                    bot_username=bot_username,
                    started_at=time.time(),
                    agy_version=agy_version,
                )
                LOG.info(
                    "bridge starting bot=%s agy=%s chats_root=%s mode=%s model=%s backend=%s%s",
                    info.bot_username, info.agy_version, chats_root,
                    cfg.agy.mode, agent.configured_model(cfg) or "(default)", cfg.agy.backend,
                    _claude_log_suffix(),
                )

                if wh_url:
                    # Random per-process secret, independent of the bot token.
                    # Re-registered with Telegram via setWebhook on every
                    # start, so no persistence is needed.
                    wh_secret = secrets.token_hex(32)
                    ready: asyncio.Future[None] = loop.create_future()
                    wh_task = asyncio.create_task(
                        start_webhook_server(wh_port, tg, wh_secret, ready=ready)
                    )
                    try:
                        await asyncio.wait_for(asyncio.shield(ready), 10)
                        wh_res = await tg.set_webhook(wh_url, wh_secret)
                        if isinstance(wh_res, dict) and wh_res.get("ok"):
                            webhook_mode = True
                            LOG.info("webhook setup: %s", wh_res.get("description"))
                        else:
                            LOG.error("setWebhook rejected; falling back to polling")
                    except Exception as err:
                        LOG.error("webhook startup failed (%s); falling back to polling", type(err).__name__)
                    if not webhook_mode:
                        await _cancel_and_wait(wh_task)
                        wh_task = None
                        # Clear any stale registration so getUpdates doesn't hit 409.
                        try:
                            await tg.delete_webhook()
                        except Exception:
                            pass

                await asyncio.to_thread(chats_root.mkdir, parents=True, exist_ok=True)
                fresh = await asyncio.to_thread(run_marker.is_fresh_start, marker, compat.boot_time())
                await asyncio.to_thread(run_marker.write_marker, marker)
                fresh_state = await _prepare_fresh_start(state_path, chats_root, cfg) if fresh else None
                if not fresh:
                    LOG.info("restart after an unclean exit: keeping each chat's agent and project")
                await _start_agents(cfg)
                if fresh_state is not None:
                    await _announce_fresh_start(tg, fresh_state, cfg)
                try:
                    await run(
                        cfg=cfg, state_path=state_path, chats_root=chats_root,
                        tg=tg, info=info, stop_event=stop,
                        webhook_mode=webhook_mode,
                    )
                finally:
                    # run() has already cancelled in-flight turns, so no prompt is left mid-flight.
                    await _close_agents()
                    if wh_task is not None:
                        await _cancel_and_wait(wh_task)
                    if wh_url and webhook_mode:
                        try:
                            await tg.delete_webhook()
                        except Exception:
                            pass
        finally:
            if health_srv is not None:
                health_srv.close()
                await health_srv.wait_closed()

    try:
        asyncio.run(_go())
    finally:
        # Only a requested stop is clean; a memory self-restart or a crash keeps the marker.
        if stop_requested:
            run_marker.clear_marker(marker)


if __name__ == "__main__":
    main()

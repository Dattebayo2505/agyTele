"""Telegram Sessions screen: lists, starts, stops and opens Claude Code background sessions."""
from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from src.agents import registry
from src.core import platform_compat
from src.core.commands import (
    BridgeReply,
    _DIR_HASH_RE,
    _age,
    _code_safe,
    _is_existing_dir,
    phone_button,
    tree_reply,
)
from src.core.options import dir_hash, is_valid_conversation_id
from src.core.strings import t
from src.core.telegram import InlineKeyboard
from src.launcher.cli import (
    ClaudeCli,
    LauncherError,
    LaunchedSession,
    NotTrustedError,
    resolve_claude,
    session_label,
)

if TYPE_CHECKING:
    from src.agents.base import ProjectInfo
    from src.core.config import Config
    from src.core.state import ChatState

LOG = logging.getLogger(__name__)

_SHORT_ID_RE = re.compile(r"^[0-9a-f]{8}$")
_MAX_LINES = 10
_MAX_STOPPED = 5
_TITLE_LIMIT = 40
_RESUME_PER_ROW = 5
_PAGE = 10
_MAX_OFFSET = 10_000
_TOAST_LIMIT = 200  # Telegram's answerCallbackQuery text cap.
_start_lock = asyncio.Lock()  # serialises cap check + start so double taps can't overshoot.
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)
_URL_WAITS = (2.0, 3.0)  # Remote Control takes a few seconds to connect after a start.


def make_cli(cfg: "Config") -> ClaudeCli | None:
    claude = resolve_claude(cfg.launcher.claude_path)
    return ClaudeCli(claude) if claude else None


def _is_working(s: LaunchedSession) -> bool:
    return s.state == "working" or s.status == "busy"


def _state_label(s: LaunchedSession) -> tuple[str, str]:
    if _is_working(s):
        return "🟡", t("launcher_state_working")
    if s.state == "blocked":
        return "⏸", t("launcher_state_waiting")
    return "🟢", t("launcher_state_idle")


async def _newest_stopped(cli: ClaudeCli, stopped: list[LaunchedSession]) -> list[tuple[LaunchedSession, datetime | None]]:
    """The newest stopped sessions with their last activity; `startedAt` stands in when the transcript is gone."""
    stamps = await asyncio.gather(*(cli.last_activity(s.session_id) for s in stopped))
    seen = [
        (s, datetime.fromtimestamp(ts, timezone.utc) if ts is not None else s.started_at)
        for s, ts in zip(stopped, stamps)
    ]
    seen.sort(key=lambda pair: pair[1] or _EPOCH, reverse=True)
    return seen[:_MAX_STOPPED]


def _back_row() -> list[dict]:
    return [{"text": t("btn_back_to_sessions"), "callback_data": "L:list"}]


def _toast(text: str) -> str:
    return text if len(text) <= _TOAST_LIMIT else text[: _TOAST_LIMIT - 1] + "…"


def _failed_toast(exc: Exception) -> str:
    return _toast(t("toast_launch_failed", reason=str(exc)))


def _unavailable(reason: str, toast: str = "") -> BridgeReply:
    toast = _toast(toast)
    keyboard: InlineKeyboard = [[
        {"text": t("btn_refresh"), "callback_data": "L:list"},
        {"text": t("btn_back_to_settings"), "callback_data": "nav:settings"},
    ]]
    return BridgeReply(t("launcher_unavailable", reason=reason), keyboard=keyboard, toast=toast)


def _folder(cwd: str) -> str:
    return os.path.basename(os.path.normpath(cwd)) if cwd else ""


def _project_key(cwd: str) -> str:
    return os.path.normcase(os.path.normpath(cwd)) if cwd else ""


def _clip(text: str, limit: int = _TITLE_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _has_own_name(s: LaunchedSession) -> bool:
    """True when the user named the session; launcher sessions are named after their folder."""
    folder = _folder(s.cwd)
    return bool(s.name) and s.name not in (folder, session_label(folder))


async def _title(cli: ClaudeCli, s: LaunchedSession) -> str | None:
    """The session's title, or None; a failed lookup must never break the screen."""
    try:
        return await cli.session_title(s.session_id, prompt_fallback=not _has_own_name(s))
    except Exception:
        LOG.debug("launcher: title lookup failed for %s", s.session_id, exc_info=True)
        return None


async def _titles(cli: ClaudeCli, sessions: list[LaunchedSession]) -> list[str | None]:
    return list(await asyncio.gather(*(_title(cli, s) for s in sessions)))


def _display_name(s: LaunchedSession, title: str | None) -> str:
    return _code_safe(_clip(title or s.name or s.short_id or s.session_id[:8]))


async def render_sessions(cfg: "Config", *, cli: ClaudeCli | None = None, toast: str = "") -> BridgeReply:
    toast = _toast(toast)
    cli = cli or make_cli(cfg)
    if cli is None:
        return _unavailable("claude not found", toast)
    try:
        everything = await cli.list_sessions(include_stopped=True)
    except LauncherError as exc:
        return _unavailable(str(exc), toast)
    sessions = [s for s in everything if s.pid is not None]
    stopped = await _newest_stopped(cli, [s for s in everything if s.kind == "background" and s.pid is None])

    ordered = sorted(sessions, key=lambda s: s.started_at or _EPOCH, reverse=True)
    background = [s for s in ordered if s.kind == "background"]
    shown = ordered[:_MAX_LINES]
    titles = await _titles(cli, shown + [s for s, _ in stopped])
    can_open = platform_compat.terminal_supported()

    # Each entry: (session, title, last activity or None while running). Running ones go in first,
    # so they lead their group and break recency ties in today's order.
    groups: dict[str, list[tuple[LaunchedSession, str | None, datetime | None]]] = {}
    recency: dict[str, float] = {}
    entries = [(s, None) for s in shown] + list(stopped)
    for (s, last), title in zip(entries, titles):
        key = _project_key(s.cwd)
        groups.setdefault(key, []).append((s, title, last))
        stamp = float("inf") if s.pid is not None else (last or _EPOCH).timestamp()
        recency[key] = max(recency.get(key, float("-inf")), stamp)
    project_order = sorted(groups, key=lambda k: recency[k], reverse=True)

    lines: list[str] = []
    rows: InlineKeyboard = []
    resume_buttons: list[dict] = []
    n = 0
    for key in project_order:
        first = groups[key][0][0]
        lines += ["", f"📁 `{_code_safe(_folder(first.cwd) or first.cwd)}`"]
        for s, title, last in groups[key]:
            n += 1
            name = _display_name(s, title)
            if s.pid is None:
                line = f"{n}. ⏹ `{name}`"
                age = _age(last)
                lines.append(f"{line} · {t('launcher_ago', age=age)}" if age else line)
                resume_buttons.append({"text": t("btn_launch_resume", n=n), "callback_data": f"L:resume:{s.short_id}"})
                continue
            icon, label = _state_label(s)
            if s.kind != "background":
                lines.append(f"{n}. 👁 `{name}` {t('launcher_terminal')} · {label}")
                continue
            line = f"{n}. {icon} `{name}` · {label}"
            age = _age(s.started_at)
            lines.append(f"{line} · {age}" if age else line)
            row = [{"text": t("btn_launch_phone", n=n), "callback_data": f"L:rc:{s.short_id}"}]
            if can_open:
                row.append({"text": t("btn_launch_open", n=n), "callback_data": f"L:open:{s.short_id}"})
            row.append({"text": t("btn_launch_stop", n=n), "callback_data": f"L:stop:{s.short_id}"})
            row.append({"text": t("btn_launch_tree", n=n), "callback_data": f"L:tree:{s.short_id}"})
            rows.append(row)
    if len(ordered) > _MAX_LINES:
        lines.append(t("launcher_more", count=len(ordered) - _MAX_LINES))
    rows.extend(resume_buttons[i : i + _RESUME_PER_ROW] for i in range(0, len(resume_buttons), _RESUME_PER_ROW))

    rows.append([{"text": t("btn_launch_start"), "callback_data": "L:new"}])
    rows.append([
        {"text": t("btn_refresh"), "callback_data": "L:list"},
        {"text": t("btn_back_to_settings"), "callback_data": "nav:settings"},
    ])
    title = t("launcher_title", count=len(background)) if shown else t("launcher_none")
    return BridgeReply("\n".join([title, *lines]), keyboard=rows, toast=toast)


def idle_notice(s: LaunchedSession, duration: str) -> BridgeReply:
    """The idle message for a background session; its buttons are the Sessions screen's own."""
    key = "idle_session_waiting" if s.state == "blocked" else "idle_session"
    row = [{"text": t("btn_idle_phone"), "callback_data": f"L:rc:{s.short_id}"}]
    if platform_compat.terminal_supported():
        row.append({"text": t("btn_idle_open"), "callback_data": f"L:open:{s.short_id}"})
    row.append({"text": t("btn_idle_stop"), "callback_data": f"L:stop:{s.short_id}"})
    keyboard: InlineKeyboard = [row, [{"text": t("btn_sessions"), "callback_data": "L:list"}]]
    return BridgeReply(t(key, name=_code_safe(s.name or s.short_id)[:40], duration=duration), keyboard=keyboard)


async def launch_projects(cs: "ChatState") -> list["ProjectInfo"]:
    try:
        projects: list = list(await registry.get("claude").list_projects())
    except KeyError:
        projects = []
    except Exception:
        LOG.warning("launcher: claude list_projects failed", exc_info=True)
        projects = []
    chat_dir = cs.chat_dir
    if _is_existing_dir(chat_dir):
        h = dir_hash(chat_dir)
        if not any(p["dir_hash"] == h for p in projects):
            projects.append({
                "dir_path": chat_dir,
                "folder_name": os.path.basename(os.path.normpath(chat_dir)) or chat_dir,
                "dir_hash": h,
                "last_modified_time": "",
            })
    return projects


async def _render_picker(cs: "ChatState", offset: int) -> BridgeReply:
    projects = await launch_projects(cs)
    offset = max(0, offset)
    page = projects[offset : offset + _PAGE]
    rows: InlineKeyboard = [
        [{"text": f"📁 {p['folder_name']}"[:40], "callback_data": f"L:start:{p['dir_hash']}"}]
        for p in page
    ]
    nav = _back_row()
    if offset > 0:
        nav.append({"text": t("btn_prev"), "callback_data": f"L:new:{max(0, offset - _PAGE)}"})
    if len(projects) > offset + _PAGE:
        nav.append({"text": t("btn_more"), "callback_data": f"L:new:{offset + _PAGE}"})
    rows.append(nav)
    title = t("launcher_pick_title") if projects else t("launcher_no_projects")
    return BridgeReply(title, keyboard=rows)


async def handle_launcher_callback(
    data: str, cs: "ChatState", cfg: "Config", *, cli: ClaudeCli | None = None,
) -> BridgeReply:
    cli = cli or make_cli(cfg)
    if cli is None:
        return _unavailable("claude not found")
    parts = data.split(":", 2)
    action = parts[1] if len(parts) > 1 else ""
    arg = parts[2] if len(parts) > 2 else ""

    if action == "list" and not arg:
        return await render_sessions(cfg, cli=cli)
    if action == "new":
        if arg and not (arg.isascii() and arg.isdigit()):
            return await render_sessions(cfg, cli=cli, toast=t("toast_unknown_choice"))
        return await _render_picker(cs, min(int(arg), _MAX_OFFSET) if arg else 0)
    if action == "start" and _DIR_HASH_RE.match(arg):
        return await _start(arg, cs, cfg, cli)
    if action == "resume" and _SHORT_ID_RE.match(arg):
        return await _resume(arg, cfg, cli)
    if action in ("stop", "open", "rc", "tree") and _SHORT_ID_RE.match(arg):
        return await _act_on_session(action, arg, cfg, cli)
    return await render_sessions(cfg, cli=cli, toast=t("toast_unknown_choice"))


async def _start(target_hash: str, cs: "ChatState", cfg: "Config", cli: ClaudeCli) -> BridgeReply:
    project = next((p for p in await launch_projects(cs) if p["dir_hash"] == target_hash), None)
    if project is None:
        return await render_sessions(cfg, cli=cli, toast=t("toast_unknown_choice"))
    if not _is_existing_dir(project["dir_path"]):
        return await render_sessions(cfg, cli=cli, toast=t("toast_project_missing"))
    folder = project["folder_name"]
    async with _start_lock:
        try:
            running = [s for s in await cli.list_sessions() if s.kind == "background"]
        except LauncherError as exc:
            return _unavailable(str(exc))
        if len(running) >= cfg.launcher.max_sessions:
            return await render_sessions(cfg, cli=cli, toast=t("toast_launch_cap", max=cfg.launcher.max_sessions))
        try:
            await cli.start(project["dir_path"], session_label(folder))
        except NotTrustedError:
            return BridgeReply(
                t("launcher_not_trusted", folder=_code_safe(folder)), keyboard=[_back_row()], toast=_toast(""),
            )
        except LauncherError as exc:
            failed = _failed_toast(exc)
            reply = await render_sessions(cfg, cli=cli, toast=failed)
            # The toast is lost if the callback expired during a slow start, so repeat it in the text.
            return BridgeReply(f"{failed}\n{reply.text}", keyboard=reply.keyboard, toast=failed)
    return await render_sessions(cfg, cli=cli, toast=t("toast_launch_started", name=folder))


async def _wake(
    session_id: str, cwd: str, background: list[LaunchedSession], cfg: "Config", cli: ClaudeCli,
    *, name: str | None = None,
) -> str | BridgeReply:
    """Resume `session_id` in `cwd` under the cap; the new short id, or the reply to show instead.

    The caller holds `_start_lock` and passes the background sessions it just listed. `name` is
    only for a conversation that was never a background session (see `ClaudeCli.resume`).
    """
    if sum(s.pid is not None for s in background) >= cfg.launcher.max_sessions:
        return await render_sessions(cfg, cli=cli, toast=t("toast_launch_cap", max=cfg.launcher.max_sessions))
    if not _is_existing_dir(cwd):
        return await render_sessions(cfg, cli=cli, toast=t("toast_project_missing"))
    try:
        return await cli.resume(session_id, cwd, name)
    except NotTrustedError:
        folder = os.path.basename(os.path.normpath(cwd)) or cwd
        return BridgeReply(
            t("launcher_not_trusted", folder=_code_safe(folder)), keyboard=[_back_row()], toast=_toast(""),
        )
    except LauncherError as exc:
        failed = _failed_toast(exc)
        reply = await render_sessions(cfg, cli=cli, toast=failed)
        return BridgeReply(f"{failed}\n{reply.text}", keyboard=reply.keyboard, toast=failed)


async def _resume(short_id: str, cfg: "Config", cli: ClaudeCli) -> BridgeReply:
    async with _start_lock:
        try:
            sessions = await cli.list_sessions(include_stopped=True)
        except LauncherError as exc:
            return _unavailable(str(exc))
        background = [s for s in sessions if s.kind == "background"]
        entry = next((s for s in background if s.short_id == short_id), None)
        if entry is None:
            return await render_sessions(cfg, cli=cli, toast=t("toast_launch_not_found"))
        # A pid means it is still stopping or already back; resuming it now would start a copy.
        if entry.pid is not None:
            return await render_sessions(cfg, cli=cli, toast=t("toast_launch_already_running"))
        new_id = await _wake(entry.session_id, entry.cwd, background, cfg, cli)
    if isinstance(new_id, BridgeReply):
        return new_id
    if new_id == short_id:
        title = await _title(cli, entry)
        toast = t("toast_launch_resumed", name=_clip(title or entry.name or short_id))
    else:
        toast = t("toast_launch_resume_copy", id=new_id)
    return await render_sessions(cfg, cli=cli, toast=toast)


async def _phone_screen(short_id: str, name: str, cfg: "Config", cli: ClaudeCli, *, toast: str = "",
                        waits: tuple[float, ...] = ()) -> BridgeReply:
    """The 📱 link screen for a running background session; `waits` are pauses between retries."""
    for delay in (None, *waits):
        if delay is not None:
            await asyncio.sleep(delay)
        try:
            url = await cli.remote_url(short_id)
        except LauncherError as exc:
            return await render_sessions(cfg, cli=cli, toast=_failed_toast(exc))
        if url:
            return BridgeReply(
                t("launcher_phone_title", name=_code_safe(name)),
                keyboard=phone_button(url) + [_back_row()], toast=_toast(toast),
            )
    # The Sessions screen carries the 📱 button to try again once Remote Control connects.
    return await render_sessions(cfg, cli=cli, toast=t("toast_launch_no_url"))


async def resume_on_phone(session_id: str, cwd: str, cfg: "Config", *, cli: ClaudeCli | None = None) -> BridgeReply:
    """Continue a Claude conversation as a background session with Remote Control; show its link.

    A running background session is only linked. A stopped one is woken bare, which brings back
    its saved name and link. Any other conversation is resumed in `cwd` with a name and Remote Control.
    """
    cli = cli or make_cli(cfg)
    if cli is None:
        return _unavailable("claude not found")
    if not is_valid_conversation_id(session_id):
        return await render_sessions(cfg, cli=cli, toast=t("toast_unknown_choice"))
    async with _start_lock:
        try:
            sessions = await cli.list_sessions(include_stopped=True)
        except LauncherError as exc:
            return _unavailable(str(exc))
        background = [s for s in sessions if s.kind == "background"]
        entry = next((s for s in background if s.session_id == session_id), None)
        if entry is not None and entry.pid is not None:
            new_id, name = entry.short_id, entry.name
        elif entry is not None:
            new_id, name = await _wake(session_id, entry.cwd, background, cfg, cli), entry.name
        else:
            name = session_label(_folder(cwd) or cwd)
            new_id = await _wake(session_id, cwd, background, cfg, cli, name=name)
    if isinstance(new_id, BridgeReply):
        return new_id
    started = entry is None or entry.pid is None
    # A different short id means the CLI started a copy, e.g. while a terminal holds the original.
    toast = t("toast_launch_resume_copy", id=new_id) if new_id != session_id[:8] else ""
    return await _phone_screen(new_id, name or new_id, cfg, cli, toast=toast, waits=_URL_WAITS if started else ())


async def _act_on_session(action: str, short_id: str, cfg: "Config", cli: ClaudeCli) -> BridgeReply:
    try:
        sessions = await cli.list_sessions()
    except LauncherError as exc:
        return _unavailable(str(exc))
    session = next((s for s in sessions if s.kind == "background" and s.short_id == short_id), None)
    if session is None:
        return await render_sessions(cfg, cli=cli, toast=t("toast_launch_gone"))

    if action == "open" and not platform_compat.terminal_supported():
        return await render_sessions(cfg, cli=cli, toast=t("toast_unknown_choice"))
    if action == "tree":
        reply = await tree_reply(session.cwd) if session.cwd else BridgeReply(t("files_no_workdir"))
        if reply.document is None:
            return await render_sessions(cfg, cli=cli, toast=_toast(reply.text))
        # Sent as a new message so the Sessions menu stays put above it.
        return BridgeReply(reply.text, document=reply.document, edit_message=False)
    if action == "rc":
        return await _phone_screen(short_id, session.name, cfg, cli)
    try:
        if action == "open":
            cli.open_on_laptop(session)
            toast = t("toast_launch_opened")
        else:
            stopped = await cli.stop(short_id)
            toast = (t("toast_launch_stopped", name=session.name) if stopped
                     else t("toast_launch_already_stopped"))
    except LauncherError as exc:
        toast = _failed_toast(exc)
    return await render_sessions(cfg, cli=cli, toast=toast)

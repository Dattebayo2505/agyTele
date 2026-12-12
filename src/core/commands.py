"""Bridge command handlers — text slash commands and inline-keyboard callbacks."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from src.acp import permissions as acp_permissions
import src.agents.registry as registry
from src.core.options import (
    AGENT_NAMES,
    DEFAULT_PRINT_TIMEOUT,
    EFFORT_LEVELS,
    is_valid_conversation_id,
    is_valid_duration,
    dir_hash as _dir_hash,
    normalize_mode,
)
from src.core import project_tree
from src.core.media import clean_inbox, list_inbox
from src.core.state import NO_AGENT, has_project, is_valid_model, resolve_chats_root, scratch_dir
from src.core.strings import t
from src.core.telegram import InlineKeyboard

if TYPE_CHECKING:
    from src.agents.base import Agent, QuotaWindow
    from src.core.config import Config
    from src.core.daemon import _TelegramLike
    from src.core.state import ChatState
    from src.core.telegram import CallbackQuery, InboundMessage

__all__ = ["EFFORT_CHOICES", "MODE_CHOICES", "BridgeReply",
           "handle_text_command", "handle_callback", "render_status"]

EFFORT_CHOICES: tuple[str, ...] = EFFORT_LEVELS
MODE_CHOICES: tuple[tuple[str, str], ...] = (
    ("auto", "Auto"),
    ("accept-edits", "Accept edits"),
    ("plan", "Plan (read-only)"),
    ("ask", "Ask (approve via buttons)"),
)
_DEFAULT_TOKEN = "_DEFAULT"
_MAX_TIMEOUT_LEN = 16
_CALLBACK_MAX_BYTES = 64
_DIR_HASH_RE = re.compile(r"^[0-9a-f]{8}$")
_MAX_PROJECT_OFFSET = 10_000
# Commands that act on the chat's agent; before one is picked they show the start menu.
_NEEDS_AGENT = frozenset({"/status", "/info", "/settings", "/model", "/effort", "/compact", "/usage"})

LOG = logging.getLogger("antigravity_telegram_bridge")

# Hash → full ID for callback data that would exceed Telegram's 64-byte limit.
# In-memory only; the mh:/Ph: handlers re-derive from agy/the DB after a restart.
_MODEL_HASHES: dict[str, str] = {}
_CONV_HASHES: dict[str, str] = {}

# User-facing text lives in src/strings.py — see the `language` config key.


@dataclass(frozen=True)
class BridgeReply:
    """Daemon's structured reply: text, optional inline keyboard, optional toast."""

    text: str
    keyboard: InlineKeyboard | None = None
    toast: str = ""
    # False → daemon answers the callback toast only and leaves the message alone.
    edit_message: bool = True
    # A temp file the daemon sends with `text` as its caption, then deletes along with its now-empty folder.
    document: Path | None = None


def _effective_model(cs: "ChatState", cfg: "Config") -> tuple[str, str]:
    if cs.model:
        return cs.model, "chat"
    agent = registry.agent_for(cs, cfg)
    configured = agent.configured_model(cfg)
    if configured:
        return configured, "config"
    return agent.default_model, "default"


def _effective_mode(cs: "ChatState", cfg: "Config") -> tuple[str, str]:
    if cs.mode:
        return normalize_mode(cs.mode) or "auto", "chat"
    return normalize_mode(cfg.agy.mode) or "auto", "config"


def _code_safe(text: str) -> str:
    """Text placed inside Markdown inline code; a stray backtick would end the span."""
    return text.replace("`", "'")


def _age(started: datetime | None) -> str:
    """Short time since `started`, e.g. "5m", "3h", "2d"; "" when unknown."""
    if started is None:
        return ""
    minutes = int((datetime.now(timezone.utc) - started).total_seconds() // 60)
    if minutes < 1:
        return "<1m"
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    return f"{hours}h" if hours < 48 else f"{hours // 24}d"


def _display_path(path: str) -> str:
    if not path:
        return ""
    try:
        p = Path(path)
        home = Path(os.path.expanduser("~"))
        # Path comparison is case-insensitive on Windows and component-wise, so
        # /home/user2 is not treated as being under /home/user.
        if home.is_absolute() and p.is_relative_to(home):
            rel = p.relative_to(home)
            return "~" if str(rel) == "." else str(Path("~") / rel)
    except (ValueError, OSError):
        pass
    return path


def render_status(cs: "ChatState", cfg: "Config") -> str:
    model, model_src = _effective_model(cs, cfg)
    mode, mode_src = _effective_mode(cs, cfg)
    session = t("status_session_active") if cs.has_session else t("status_session_fresh")
    return t(
        "status",
        agent=registry.agent_for(cs, cfg).label,
        model=model,
        model_src=model_src,
        mode=mode,
        mode_src=mode_src,
        effort=cs.effort or "default",
        timeout=cs.print_timeout or DEFAULT_PRINT_TIMEOUT,
        session=session,
        turns=cs.turn_count,
        workdir=_code_safe(_display_path(cs.chat_dir)),
    )


def _settings_keyboard(agent_label: str, launcher: bool = False) -> InlineKeyboard:
    sessions_row = [[{"text": t("btn_sessions"), "callback_data": "L:list"}]] if launcher else []
    return [
        [{"text": t("btn_change_agent", agent=agent_label), "callback_data": "nav:agent"}],
        [
            {"text": t("btn_change_model"), "callback_data": "nav:model"},
            {"text": t("btn_change_mode"), "callback_data": "nav:mode"},
        ],
        [
            {"text": t("btn_change_effort"), "callback_data": "nav:effort"},
            {"text": t("btn_projects"), "callback_data": "nav:projects"},
        ],
        *sessions_row,
        [{"text": t("btn_reset_session"), "callback_data": "R"}],
        [{"text": t("btn_refresh"), "callback_data": "nav:settings"}],
    ]


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _model_hash(model_id: str) -> str:
    return _short_hash(model_id)


def _model_callback_data(model_id: str) -> str:
    cb = f"m:{model_id}"
    if len(cb.encode("utf-8")) <= _CALLBACK_MAX_BYTES:
        return cb
    h = _model_hash(model_id)
    _MODEL_HASHES[h] = model_id
    return f"mh:{h}"


def _conversation_callback_data(cid: str) -> str:
    cb = f"P:{cid}"
    if len(cb.encode("utf-8")) <= _CALLBACK_MAX_BYTES:
        return cb
    h = _short_hash(cid)
    _CONV_HASHES[h] = cid
    return f"Ph:{h}"


def _model_keyboard(current_per_chat: str, models: list[tuple[str, str]]) -> InlineKeyboard:
    rows: InlineKeyboard = []
    for model_id, display_name in models:
        marker = "● " if model_id == current_per_chat else "○ "
        label = f"{marker}{display_name}" if display_name and display_name != model_id else f"{marker}{model_id}"
        rows.append([{"text": label, "callback_data": _model_callback_data(model_id)}])
    default_marker = "● " if not current_per_chat else "○ "
    rows.append([
        {"text": default_marker + t("btn_default_from_config"), "callback_data": f"m:{_DEFAULT_TOKEN}"}
    ])
    rows.append([{"text": t("btn_back_to_settings"), "callback_data": "nav:settings"}])
    return rows


def _mode_keyboard(current_per_chat: str) -> InlineKeyboard:
    current = normalize_mode(current_per_chat) or ""
    cells: list[dict[str, object]] = []
    for value, label in MODE_CHOICES:
        marker = "● " if value == current else "○ "
        cells.append({"text": marker + label, "callback_data": f"M:{value}"})
    default_marker = "● " if not current else "○ "
    return [
        *(cells[i:i + 2] for i in range(0, len(cells), 2)),
        [{"text": default_marker + t("btn_default_from_config"), "callback_data": f"M:{_DEFAULT_TOKEN}"}],
        [{"text": t("btn_back_to_settings"), "callback_data": "nav:settings"}],
    ]


# chat id -> the Remote Control link last shown with a reply; the daemon offers each link once.
SHOWN_REMOTE_URL: dict[int, str] = {}


def phone_button(url: str) -> InlineKeyboard:
    return [[{"text": t("btn_continue_on_phone"), "url": url}]]


def _render_settings(cs: "ChatState", cfg: "Config", toast: str = "") -> BridgeReply:
    if cs.agent == NO_AGENT:
        # The control panel needs an agent; until one is picked the start menu stands in.
        from src.core import start_menu  # lazy: start_menu imports this module

        return start_menu.render_start_menu(cs, cfg, toast=toast)
    agent = registry.agent_for(cs, cfg)
    keyboard = _settings_keyboard(agent.label, cfg.launcher.enabled)
    url = agent.remote_url(cs.conversation_id) if cs.conversation_id else ""
    if url:
        keyboard += phone_button(url)
    return BridgeReply(text=render_status(cs, cfg), keyboard=keyboard, toast=toast)


def _render_agent_picker(cs: "ChatState", cfg: "Config") -> BridgeReply:
    current = registry.agent_for(cs, cfg)
    installed = {a.name: a for a in registry.all_agents()}
    rows: InlineKeyboard = []
    for name in AGENT_NAMES:
        a = installed.get(name)
        if a is None:
            continue
        if a is current:
            text = f"✅ {a.label}"
        elif not a.available()[0]:
            text = f"🚫 {a.label}"
        else:
            text = a.label
        rows.append([{"text": text, "callback_data": f"A:{name}"}])
    rows.append([{"text": t("btn_back_to_settings"), "callback_data": "nav:settings"}])
    return BridgeReply(text=t("agent_picker", current=current.label), keyboard=rows)


def _turn_active(chat_id: int) -> bool:
    import src.core.turn  # lazy: turn imports heavy runner modules

    return src.core.turn.is_turn_active(chat_id)


async def _release(agent: "Agent", session_id: str, chat_id: int) -> None:
    """Let `agent` close its copy of `session_id`, unless a turn might still be prompting it."""
    # Commands run outside the chat lock: closing under a running prompt would fail that turn.
    if session_id and not _turn_active(chat_id):
        await agent.release_session(session_id)


async def _drop_session(cs: "ChatState", cfg: "Config", chat_id: int) -> None:
    """Forget the chat's session (the next message starts a new one) and release it."""
    old_id = cs.conversation_id
    SHOWN_REMOTE_URL.pop(chat_id, None)
    cs.has_session = False
    # agy >= 1.5.20 fails upfront on an unknown --conversation, so drop the id too.
    cs.conversation_id = ""
    await _release(registry.agent_for(cs, cfg), old_id, chat_id)


async def _switch_agent(cs: "ChatState", cfg: "Config", name: str, chat_id: int) -> BridgeReply:

    if name not in AGENT_NAMES or name not in {a.name for a in registry.all_agents()}:
        return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
    # A finishing turn writes model/session back to cs; switching now would land them on the other agent.
    if _turn_active(chat_id):
        return _render_settings(cs, cfg, toast=t("toast_agent_busy"))
    if name == cs.agent:
        return _render_settings(cs, cfg)
    target = registry.get(name)
    ok, reason = target.available()
    if not ok:
        return _render_settings(cs, cfg, toast=t("toast_agent_unavailable", agent=target.label, reason=reason))
    # The old agent keeps its stored id, so switching back resumes that session from disk.
    await _release(registry.agent_for(cs, cfg), cs.conversation_id, chat_id)
    SHOWN_REMOTE_URL.pop(chat_id, None)
    cs.agent = name
    # These now address the new agent's settings, so the next message opens a fresh session.
    cs.has_session = False
    cs.conversation_id = ""
    return _render_settings(cs, cfg, toast=t("toast_agent_switched", agent=target.label))



def _effort_keyboard(current_per_chat: str) -> InlineKeyboard:
    rows: InlineKeyboard = []
    for e in EFFORT_CHOICES:
        marker = "● " if e == current_per_chat else "○ "
        rows.append([{"text": marker + e, "callback_data": f"e:{e}"}])
    default_marker = "● " if not current_per_chat else "○ "
    rows.append([
        {"text": default_marker + t("btn_default_from_config"), "callback_data": f"e:{_DEFAULT_TOKEN}"}
    ])
    rows.append([{"text": t("btn_back_to_settings"), "callback_data": "nav:settings"}])
    return rows

def _render_effort_picker(cs: "ChatState", cfg: "Config") -> BridgeReply:
    return BridgeReply(
        text=t("effort_picker", current=cs.effort or "default"),
        keyboard=_effort_keyboard(cs.effort),
    )


def _is_existing_dir(path: str) -> bool:
    try:
        return bool(path) and Path(path).is_dir()
    except (OSError, ValueError):
        return False


async def _render_projects_picker(cs: "ChatState", offset: int = 0, *, agent: "Agent") -> BridgeReply:
    rows: InlineKeyboard = []
    all_projects = await agent.list_projects()
    offset = max(0, offset)

    projects = all_projects[offset : offset + 10]
    has_more = len(all_projects) > offset + 10

    if not all_projects:
        rows.append([{"text": t("projects_none"), "callback_data": "nav:settings"}])
    else:
        for p in projects:
            is_active = bool(cs.chat_dir and _dir_hash(cs.chat_dir) == p["dir_hash"])
            marker = "● " if is_active else "○ "
            folder_text = f"📁 {p['folder_name']}"
            text = marker + folder_text
            if len(text) > 40:
                text = text[:37] + "..."
            rows.append([{"text": text, "callback_data": f"proj:{p['dir_hash']}"}])

    nav_row = [{"text": t("btn_back_to_settings"), "callback_data": "nav:settings"}]
    if offset > 0:
        prev_offset = max(0, offset - 10)
        nav_row.insert(1, {"text": t("btn_prev"), "callback_data": f"nav:projects:{prev_offset}"})
    if has_more:
        nav_row.append({"text": t("btn_more"), "callback_data": f"nav:projects:{offset + 10}"})

    rows.append(nav_row)
    return BridgeReply(text=t("projects_title", agent=agent.label), keyboard=rows)


async def _render_project_chats_picker(cs: "ChatState", dir_hash: str, *, agent: "Agent") -> BridgeReply:
    rows: InlineKeyboard = []
    all_projects = await agent.list_projects()
    target_proj = next((p for p in all_projects if p["dir_hash"] == dir_hash), None)
    if target_proj:
        target_dir = target_proj["dir_path"]
        folder_name = target_proj["folder_name"]
    elif cs.chat_dir and _dir_hash(cs.chat_dir) == dir_hash:
        target_dir = cs.chat_dir
        folder_name = os.path.basename(os.path.normpath(cs.chat_dir)) or cs.chat_dir
    else:
        target_dir = ""
        folder_name = dir_hash

    # Topmost button: ➕ New chat
    rows.append([{"text": t("btn_new_chat"), "callback_data": f"newchat:{dir_hash}"}])

    chats = await agent.list_sessions(target_dir, limit=5) if target_dir else []
    for c in chats:
        marker = "● " if c["conversation_id"] == cs.conversation_id else "○ "
        text = marker + c["snippet"]
        if len(text) > 40:
            text = text[:37] + "..."
        rows.append([{"text": text, "callback_data": _conversation_callback_data(c["conversation_id"])}])

    # Footer: ← Back to projects
    rows.append([{"text": t("btn_back_to_projects"), "callback_data": "nav:projects"}])

    title_text = t("project_chats_title", project=_code_safe(folder_name))
    if not chats:
        title_text = f"{title_text}\n\n_{t('project_chats_none')}_"

    return BridgeReply(text=title_text, keyboard=rows)


def _render_model_picker(cs: "ChatState", cfg: "Config", models: list[tuple[str, str]]) -> BridgeReply:
    cur, src = _effective_model(cs, cfg)
    return BridgeReply(
        text=t("model_picker", current=cur, src=src),
        keyboard=_model_keyboard(cs.model, models=models),
    )


def _render_mode_picker(cs: "ChatState", cfg: "Config") -> BridgeReply:
    cur, src = _effective_mode(cs, cfg)
    return BridgeReply(
        text=t("mode_picker", current=cur, src=src),
        keyboard=_mode_keyboard(cs.mode),
    )


def _format_countdown(reset_time: str, now: datetime | None = None) -> str:
    """"2d 3h", "4h 12m" or "7m" until an ISO-8601 reset time; "" when unparseable."""
    if not reset_time:
        return ""
    try:
        reset = datetime.fromisoformat(reset_time.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    secs = max(0, int((reset - now).total_seconds()))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _render_usage(
    windows: list["QuotaWindow"] | None, now: datetime | None = None, *, agent_label: str = "agy",
    unavailable_key: str = "usage_unavailable",
) -> str:
    if windows is None:
        return t(unavailable_key, agent=agent_label)
    if not windows:
        return t("usage_empty", agent=agent_label)
    lines = [t("usage_title", agent=agent_label)]
    last_group: str | None = None
    for b in windows:
        if b.group != last_group:
            last_group = b.group
            if b.group:
                lines.append("")
                lines.append(b.group)
        percent = "?" if b.remaining_fraction is None else f"{round(b.remaining_fraction * 100)}%"
        countdown = _format_countdown(b.reset_time, now)
        reset = t("usage_reset_in", countdown=countdown) if countdown else ""
        lines.append(t("usage_bucket", name=b.name, percent=percent, reset=reset))
    return "\n".join(lines)


async def _handle_compact(cs: "ChatState", agent: "Agent") -> BridgeReply:
    if not is_valid_conversation_id(cs.conversation_id):
        return BridgeReply(t("compact_no_conversation"))
    cwd = cs.chat_dir if _is_existing_dir(cs.chat_dir) else None
    outcome, code = await agent.compact(cs.conversation_id, cwd)
    if outcome == "ok":
        return BridgeReply(t("compact_done"))
    if outcome == "timeout":
        return BridgeReply(t("compact_timed_out"))
    if outcome == "spawn_failed":
        return BridgeReply(t("compact_unavailable"))
    return BridgeReply(t("compact_failed", code=code))


async def _handle_files(cs: "ChatState", cfg: "Config", args: str) -> BridgeReply:
    wd = cs.chat_dir or getattr(cfg.agy, "default_workdir", "") or ""
    if not wd:
        return BridgeReply(t("files_no_workdir"))
    if args.strip().lower() == "clean":
        try:
            removed = await asyncio.to_thread(clean_inbox, wd, 0)
        except OSError:
            removed = 0
        return BridgeReply(t("files_cleaned", count=removed))
    try:
        files = await asyncio.to_thread(list_inbox, wd)
    except OSError:
        files = []
    if not files:
        return BridgeReply(t("files_empty"))
    # Inline code keeps names like "__init__.py" from being read as Markdown emphasis.
    return BridgeReply(t("files_recent") + "\n" + "\n".join(f"• `{_code_safe(f)}`" for f in files))


async def _handle_tree(cs: "ChatState", cfg: "Config") -> BridgeReply:
    wd = cs.chat_dir or getattr(cfg.agy, "default_workdir", "") or ""
    if not wd:
        return BridgeReply(t("files_no_workdir"))
    return await tree_reply(wd)


async def tree_reply(wd: str) -> BridgeReply:
    """Build the HTML file tree of `wd` as a document reply, or a plain-text reason it couldn't."""
    root = Path(wd)
    if not root.is_dir():
        return BridgeReply(t("tree_missing", path=_code_safe(_display_path(wd))))
    try:
        out = await asyncio.to_thread(project_tree.build_tree_html, root)
    except (OSError, ValueError, RecursionError) as err:
        LOG.warning("/tree failed: %s", type(err).__name__)
        return BridgeReply(t("tree_failed"))
    caption = t("tree_caption", folder=_code_safe(root.name), folders=out.folders, files=out.files,
                size=project_tree.human_size(out.bytes),
                branch=f" · `{_code_safe(out.branch)}`" if out.branch else "")
    return BridgeReply(caption, document=out.path)


def _queue_status() -> BridgeReply:
    import src.core.daemon as _daemon  # lazy: daemon imports this module

    q = getattr(_daemon, "_QUEUE", None)
    if q is None:
        return BridgeReply(t("queue_status_unavailable"))
    lines = [str(line).replace("```", "'''") for line in q.status()]
    return BridgeReply("```\n" + "\n".join(lines) + "\n```")


def _stop(chat_id: int) -> bool:
    import src.core.turn  # lazy: turn imports heavy runner modules

    return src.core.turn.stop_chat(chat_id)


async def handle_text_command(
    msg: "InboundMessage",
    cs: "ChatState",
    cfg: "Config",
    bot_username: str = "",
) -> BridgeReply | None:
    """Return a reply for a slash command, else None (forward to agy)."""
    stripped = msg.text.strip()
    if not stripped or not stripped.startswith("/"):
        return None
    parts = stripped.split(maxsplit=1)
    cmd_token = parts[0].lower()
    args = parts[1].strip() if len(parts) > 1 else ""

    clean_bot = bot_username.lstrip("@").lower() if bot_username and bot_username != "?" else ""
    is_group = msg.chat_id < 0
    target_bot = None

    if "@" in cmd_token:
        cmd, _, target_bot = cmd_token.partition("@")
        target_bot = target_bot.lstrip("@").lower()
    else:
        cmd = cmd_token

    # 1. Addressed to a bot: ignore unless it is provably us (unknown username → ignore).
    if target_bot and (not clean_bot or target_bot != clean_bot):
        return None

    # 2. In group chats, require explicit @bot_username to prevent multi-bot collision
    if is_group and not target_bot:
        return None

    agent = registry.agent_for(cs, cfg)

    if cs.agent == NO_AGENT and cmd in _NEEDS_AGENT:
        from src.core import start_menu  # lazy: start_menu imports this module

        return start_menu.render_start_menu(cs, cfg, header="pick_first")
    if cmd == "/start":
        if cs.agent == NO_AGENT:
            from src.core import start_menu  # lazy: start_menu imports this module

            return start_menu.render_start_menu(cs, cfg)
        return BridgeReply(t("welcome", agent=agent.label))
    if cmd == "/help":
        return BridgeReply(t("help", agent=agent.label))
    if cmd in ("/status", "/info"):
        return BridgeReply(render_status(cs, cfg))
    if cmd == "/settings":
        return _render_settings(cs, cfg)
    if cmd == "/effort":
        if args:
            val = args.lower()
            if val in EFFORT_CHOICES:
                cs.effort = val
                return BridgeReply(t("effort_set", value=val))
            elif val == "default":
                cs.effort = ""
                return BridgeReply(t("effort_set", value="default"))
        return BridgeReply(t("effort_usage"))
    if cmd == "/timeout":
        if args:
            val = args.lower()
            # Stored as typed; the runner turns bare seconds ("100") into "100s".
            if len(val) <= _MAX_TIMEOUT_LEN and is_valid_duration(val):
                cs.print_timeout = val
                return BridgeReply(t("timeout_set", value=val))
        return BridgeReply(t("timeout_usage"))
    if cmd == "/model":
        if args:
            if is_valid_model(args):
                cs.model = args
                return BridgeReply(t("model_changed", value=args))
            return BridgeReply(t("model_unsupported", value=args))
        models = await agent.list_models()
        return _render_model_picker(cs, cfg, models=models)
    if cmd == "/mode":
        if args:
            if args.lower() == "default":
                cs.mode = ""
                return BridgeReply(t("mode_changed", value="default"))
            mode = normalize_mode(args)
            if mode:
                cs.mode = mode
                return BridgeReply(t("mode_changed", value=mode))
            return BridgeReply(t("mode_unsupported", value=args))
        return _render_mode_picker(cs, cfg)
    if cmd == "/reset":
        await _drop_session(cs, cfg, msg.chat_id)
        return BridgeReply(t("reset_done"))
    if cmd == "/stop":
        if _stop(msg.chat_id):
            return BridgeReply(t("stop_requested"))
        return BridgeReply(t("stop_none"))
    if cmd == "/sessions":
        if not cfg.launcher.enabled:
            return BridgeReply(t("launcher_disabled"))
        from src.launcher import menu as launcher_menu  # lazy: menu imports this module

        return await launcher_menu.render_sessions(cfg)
    if cmd == "/thinking":
        mode = args.lower()
        if mode in ("on", "true", "1"):
            return BridgeReply(t("thinking_unavailable"))
        if mode in ("off", "false", "0"):
            return BridgeReply(t("thinking_already_hidden"))
        return BridgeReply(t("thinking_unsupported"))
    if cmd == "/compact":
        return await _handle_compact(cs, agent)
    if cmd == "/usage":
        return BridgeReply(_render_usage(await agent.usage_report(), agent_label=agent.label,
                                         unavailable_key=agent.usage_unavailable_key))
    if cmd == "/image":
        mode = args.lower()
        if mode in ("on", "true", "1"):
            cs.photo_enabled = True  # type: ignore[attr-defined]
            return BridgeReply(t("image_on"))
        if mode in ("off", "false", "0"):
            cs.photo_enabled = False  # type: ignore[attr-defined]
            return BridgeReply(t("image_off"))
        return BridgeReply(t("image_toggle_unavailable"))
    if cmd == "/files":
        return await _handle_files(cs, cfg, args)
    if cmd == "/tree":
        return await _handle_tree(cs, cfg)
    if cmd == "/queue":
        return _queue_status()
    return None


def _parse_offset(raw: str) -> int:
    if not raw.isdigit():
        return 0
    return min(int(raw), _MAX_PROJECT_OFFSET)


async def _resolve_model_hash(target_hash: str, cs: "ChatState", cfg: "Config", agent: "Agent") -> str | None:
    known = _MODEL_HASHES.get(target_hash)
    if known:
        return known
    # After a restart the map is empty: re-derive from agy's list and known defaults.
    candidates = [m[0] for m in await agent.list_models()]
    candidates += [m[0] for m in agent.fallback_models] + [cs.model, agent.configured_model(cfg)]
    return next((m for m in candidates if m and _model_hash(m) == target_hash), None)


async def _select_conversation(
    cs: "ChatState", cfg: "Config", cid: str, agent: "Agent", chat_id: int, *, workdir: str = ""
) -> BridgeReply:
    """Resume `cid` in the chat; `workdir` is a folder the caller already picked, else the session's own."""
    if not is_valid_conversation_id(cid):
        return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
    found, paths = await agent.session_workspace(cid)
    if not found:
        return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
    # An agy conversation can span several folders, so a picked one wins over the first.
    folder = workdir or (paths[0] if paths else "")
    if folder:
        if not _is_existing_dir(folder):
            return _render_settings(cs, cfg, toast=t("toast_project_missing"))
        cs.chat_dir = folder
    if cs.conversation_id != cid:
        await _release(agent, cs.conversation_id, chat_id)
        SHOWN_REMOTE_URL.pop(chat_id, None)
    cs.conversation_id = cid
    cs.has_session = True
    return _render_settings(cs, cfg, toast=t("toast_dialog_selected"))


async def _leave_project(cs: "ChatState", cfg: "Config", chat_id: int) -> BridgeReply:
    """Close the chat's session and move it back to its own scratch folder."""
    chats_root = resolve_chats_root(cfg)
    if not has_project(cs, chats_root):
        return _render_settings(cs, cfg, toast=t("toast_idle_no_project"))
    # A finishing turn would write its session back onto the chat after the move.
    if _turn_active(chat_id):
        return _render_settings(cs, cfg, toast=t("toast_idle_busy"))
    folder = os.path.basename(os.path.normpath(cs.chat_dir)) or cs.chat_dir
    await _drop_session(cs, cfg, chat_id)
    cs.chat_dir = scratch_dir(chats_root, chat_id)
    return _render_settings(cs, cfg, toast=t("toast_idle_left", project=folder))


async def handle_callback(
    cq: "CallbackQuery",
    cs: "ChatState",
    cfg: "Config",
) -> BridgeReply:
    """Handle inline-keyboard button taps. Always returns a reply to render."""
    data = cq.data
    agent = registry.agent_for(cs, cfg)

    if data.startswith("L:"):
        if not cfg.launcher.enabled:
            return BridgeReply(t("launcher_disabled"), toast=t("launcher_disabled"))
        from src.launcher import menu as launcher_menu  # lazy: menu imports this module

        return await launcher_menu.handle_launcher_callback(data, cs, cfg)
    if data.startswith("S:"):
        from src.core import start_menu  # lazy: start_menu imports this module

        return await start_menu.handle_start_callback(data, cs, cfg, cq.chat_id)

    if data == "nav:status":
        return BridgeReply(render_status(cs, cfg))
    if data == "nav:settings":
        return _render_settings(cs, cfg)
    if data == "nav:agent":
        return _render_agent_picker(cs, cfg)
    if data.startswith("A:"):
        return await _switch_agent(cs, cfg, data[2:], cq.chat_id)
    if data == "nav:model":
        models = await agent.list_models()
        return _render_model_picker(cs, cfg, models=models)
    if data == "nav:mode":
        return _render_mode_picker(cs, cfg)
    if data == "nav:effort":
        return _render_effort_picker(cs, cfg)
    if data == "nav:projects" or data.startswith("nav:projects:"):
        offset = _parse_offset(data[len("nav:projects:"):]) if data.startswith("nav:projects:") else 0
        return await _render_projects_picker(cs, offset, agent=agent)
    if data.startswith("proj:"):
        dir_hash = data[5:]
        if not _DIR_HASH_RE.match(dir_hash):
            return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
        return await _render_project_chats_picker(cs, dir_hash, agent=agent)
    if data.startswith("newchat:"):
        dir_hash = data[8:]
        all_projects = await agent.list_projects()
        target_proj = next((p for p in all_projects if p["dir_hash"] == dir_hash), None)
        if target_proj:
            if not _is_existing_dir(target_proj["dir_path"]):
                return _render_settings(cs, cfg, toast=t("toast_project_missing"))
            cs.chat_dir = target_proj["dir_path"]
            folder_name = target_proj["folder_name"]
        elif cs.chat_dir and _dir_hash(cs.chat_dir) == dir_hash:
            folder_name = os.path.basename(os.path.normpath(cs.chat_dir)) or cs.chat_dir
        else:
            # Unknown project: leave the current session untouched.
            return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
        await _drop_session(cs, cfg, cq.chat_id)
        return _render_settings(cs, cfg, toast=t("toast_new_chat_started", project=folder_name))
    if data.startswith(acp_permissions.CALLBACK_PREFIX):
        # The status message re-renders itself once the decision lands; only toast here.
        toast = acp_permissions.resolve_callback(data, cq.chat_id)
        return BridgeReply(toast, toast=toast, edit_message=False)
    if data.startswith("stop_turn"):
        # turn.py deletes the status message itself, so only answer with a toast.
        if _stop(cq.chat_id):
            return BridgeReply(t("stopping"), toast=t("toast_stop_sent"), edit_message=False)
        return BridgeReply(t("no_active_task"), toast=t("toast_nothing_running"), edit_message=False)
    if data == "R":
        await _drop_session(cs, cfg, cq.chat_id)
        return _render_settings(cs, cfg, toast=t("toast_session_reset"))
    if data == "I:leave":
        return await _leave_project(cs, cfg, cq.chat_id)

    if data.startswith("Ph:"):
        target_hash = data[3:]
        cid = _CONV_HASHES.get(target_hash) or await agent.find_session_by_hash(target_hash)
        return await _select_conversation(cs, cfg, cid or "", agent, cq.chat_id)
    if data.startswith("P:"):
        return await _select_conversation(cs, cfg, data[2:], agent, cq.chat_id)

    if data.startswith("m:") or data.startswith("mh:"):
        if data.startswith("m:"):
            choice = data[2:]
            if choice == _DEFAULT_TOKEN:
                cs.model = ""
                toast = t("toast_defaults")
            elif is_valid_model(choice):
                cs.model = choice
                toast = t("toast_model", value=choice)
            else:
                toast = t("toast_unknown_choice")
        else:
            matched_model = await _resolve_model_hash(data[3:], cs, cfg, agent)
            if matched_model and is_valid_model(matched_model):
                cs.model = matched_model
                toast = t("toast_model", value=matched_model)
            else:
                toast = t("toast_unknown_choice")
        return _render_settings(cs, cfg, toast=toast)


    if data.startswith("e:"):
        choice = data[2:]
        if choice == _DEFAULT_TOKEN:
            cs.effort = ""
            toast = t("toast_defaults")
        elif choice in EFFORT_CHOICES:
            cs.effort = choice
            toast = t("toast_effort", value=choice)
        else:
            toast = t("toast_unknown_choice")
        return _render_settings(cs, cfg, toast=toast)

    if data.startswith("M:"):
        choice = data[2:]
        valid_modes = {v for v, _ in MODE_CHOICES}
        if choice == _DEFAULT_TOKEN:
            cs.mode = ""
            toast = t("toast_defaults")
        elif choice in valid_modes:
            cs.mode = choice
            toast = t("toast_mode", value=choice)
        else:
            toast = t("toast_unknown_choice")
        return _render_settings(cs, cfg, toast=toast)

    return _render_settings(cs, cfg)

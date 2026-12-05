"""Bridge command handlers — text slash commands and inline-keyboard callbacks."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from src.acp import permissions as acp_permissions
from src import agy_usage
from src.core import platform_compat as compat
from src.agy_options import (
    DEFAULT_PRINT_TIMEOUT,
    EFFORT_LEVELS,
    is_valid_conversation_id,
    is_valid_duration,
    normalize_mode,
)
from src.core.media import clean_inbox, list_inbox
from src.models import DEFAULT_MODEL, FALLBACK_MODELS, get_available_models, get_available_models_async
from src.core.state import is_valid_model
from src.core.strings import t
from src.core.telegram import InlineKeyboard

if TYPE_CHECKING:
    from src.core.config import Config
    from src.core.daemon import _TelegramLike
    from src.core.state import ChatState
    from src.core.telegram import CallbackQuery, InboundMessage

__all__ = ["DEFAULT_MODEL", "EFFORT_CHOICES", "MODE_CHOICES", "BridgeReply",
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
_COMPACT_TIMEOUT_S = 120.0
_CALLBACK_MAX_BYTES = 64
_DIR_HASH_RE = re.compile(r"^[0-9a-f]{8}$")
_MAX_PROJECT_OFFSET = 10_000
_DB_PATH = "~/.gemini/antigravity-cli/conversation_summaries.db"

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


def _effective_model(cs: "ChatState", cfg: "Config") -> tuple[str, str]:
    if cs.model:
        return cs.model, "chat"
    if cfg.agy.model:
        return cfg.agy.model, "config"
    return DEFAULT_MODEL, "default"


def _effective_mode(cs: "ChatState", cfg: "Config") -> tuple[str, str]:
    if cs.mode:
        return normalize_mode(cs.mode) or "auto", "chat"
    return normalize_mode(cfg.agy.mode) or "auto", "config"


def _code_safe(text: str) -> str:
    """Text placed inside Markdown inline code; a stray backtick would end the span."""
    return text.replace("`", "'")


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


def _settings_keyboard() -> InlineKeyboard:
    return [
        [
            {"text": t("btn_change_model"), "callback_data": "nav:model"},
            {"text": t("btn_change_mode"), "callback_data": "nav:mode"},
        ],
        [
            {"text": t("btn_change_effort"), "callback_data": "nav:effort"},
            {"text": t("btn_projects"), "callback_data": "nav:projects"},
        ],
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


def _model_keyboard(current_per_chat: str, models: list[tuple[str, str]] | None = None) -> InlineKeyboard:
    if models is None:
        models = get_available_models()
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


def _render_settings(cs: "ChatState", cfg: "Config", toast: str = "") -> BridgeReply:
    return BridgeReply(text=render_status(cs, cfg), keyboard=_settings_keyboard(), toast=toast)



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


_DRIVE_PREFIX_RE = re.compile(r"^/[A-Za-z]:")
_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:(?![\\/])")
_DRIVE_HOST_RE = re.compile(r"^[A-Za-z]:$")


def _normalize_workspace_uri(uri: str) -> str:
    """Local filesystem path for a workspace URI or path; "" when unusable."""
    if not uri or not isinstance(uri, str):
        return ""
    if uri[:5].lower() == "file:":
        parsed = urllib.parse.urlsplit(uri)
        host = parsed.netloc
        path = urllib.parse.unquote(parsed.path)
        if _DRIVE_HOST_RE.match(host):
            # Malformed "file://E:/foo" puts the drive in the authority.
            path = host + path
        elif host and host.lower() != "localhost":
            # UNC share: file://server/share/path → //server/share/path.
            return os.path.normpath(f"//{host}{path}")
    else:
        path = urllib.parse.unquote(uri)
    if _DRIVE_PREFIX_RE.match(path):
        path = path[1:]
    # "C:foo" is relative to the drive's current directory: never a stable workspace.
    if _DRIVE_RELATIVE_RE.match(path):
        return ""
    if not path:
        return ""
    return os.path.normpath(path)


def _dir_hash(path: str) -> str:
    clean_path = _normalize_workspace_uri(path).replace("\\", "/").lower()
    return hashlib.md5(clean_path.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]


def _is_existing_dir(path: str) -> bool:
    try:
        return bool(path) and Path(path).is_dir()
    except (OSError, ValueError):
        return False


def _extract_workspace_paths(workspace_uris_raw: object) -> list[str]:
    if not workspace_uris_raw or not isinstance(workspace_uris_raw, str):
        return []
    paths: list[str] = []
    try:
        parsed = json.loads(workspace_uris_raw)
        if isinstance(parsed, list):
            for item in parsed:
                norm = _normalize_workspace_uri(str(item))
                if norm:
                    paths.append(norm)
        elif isinstance(parsed, str):
            norm = _normalize_workspace_uri(parsed)
            if norm:
                paths.append(norm)
    except Exception:
        for part in workspace_uris_raw.split(","):
            part = part.strip()
            norm = _normalize_workspace_uri(part)
            if norm:
                paths.append(norm)
    return paths


def _default_db_path() -> str:
    return os.path.expanduser(_DB_PATH)


def _open_db_readonly(db_path: str) -> contextlib.closing[sqlite3.Connection]:
    """Read-only connection that is always closed (sqlite3's context manager only commits)."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    return contextlib.closing(sqlite3.connect(uri, uri=True, timeout=2.0))


def _top_level_where(conn: sqlite3.Connection) -> str:
    """WHERE clause hiding subagent child runs and killed sessions (agy >= 1.5 schema).

    Older/minimal schemas lack these columns, so each filter is applied only
    when its column exists.
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(conversation_summaries)")}
    clauses = []
    if "parent_conversation_id" in cols:
        clauses.append("COALESCE(parent_conversation_id, '') = ''")
    if "nesting_depth" in cols:
        clauses.append("COALESCE(nesting_depth, 0) = 0")
    if "killed" in cols:
        clauses.append("COALESCE(killed, 0) = 0")
    return (" WHERE " + " AND ".join(clauses)) if clauses else ""


def _query_summaries(db_path: str) -> list[tuple[object, object, object, object, str]]:
    with _open_db_readonly(db_path) as conn:
        where = _top_level_where(conn)
        cursor = conn.execute(
            "SELECT conversation_id, preview, title, workspace_uris, last_modified_time "
            f"FROM conversation_summaries{where} ORDER BY last_modified_time DESC"
        )
        # agy stores datetimes as text, but a numeric/NULL value must not abort iteration.
        return [(cid, preview, title, wsuris, str(mod or "")) for cid, preview, title, wsuris, mod in cursor]


def _get_recent_projects_from_db(db_path: str | None = None) -> list[dict]:
    if db_path is None:
        db_path = _default_db_path()
    if not os.path.exists(db_path):
        return []

    projects_by_key: dict[str, dict] = {}
    try:
        for _cid, _preview, _title, wsuris, mod_time in _query_summaries(db_path):
            for p in _extract_workspace_paths(wsuris):
                key = p.replace("\\", "/").lower()
                folder_name = os.path.basename(os.path.normpath(p)) or p
                if key not in projects_by_key:
                    projects_by_key[key] = {
                        "dir_path": p,
                        "folder_name": folder_name,
                        "dir_hash": _dir_hash(p),
                        "last_modified_time": mod_time,
                    }
                elif mod_time > projects_by_key[key]["last_modified_time"]:
                    projects_by_key[key]["last_modified_time"] = mod_time
    except (sqlite3.Error, OSError, ValueError):
        pass

    return sorted(
        projects_by_key.values(),
        key=lambda x: x["last_modified_time"],
        reverse=True,
    )


def _get_project_conversations_from_db(
    target_dir: str,
    db_path: str | None = None,
    limit: int = 5,
) -> list[dict]:
    if db_path is None:
        db_path = _default_db_path()
    if not os.path.exists(db_path):
        return []

    target_hash = _dir_hash(target_dir)
    conversations: list[dict] = []
    try:
        for cid, preview, title, wsuris, mod_time in _query_summaries(db_path):
            # IDs are interpolated into agy argv later, so never offer unsafe ones.
            if not is_valid_conversation_id(cid):
                continue
            paths = _extract_workspace_paths(wsuris)
            if not any(_dir_hash(p) == target_hash for p in paths):
                continue
            title = title if isinstance(title, str) else ""
            preview = preview if isinstance(preview, str) else ""

            date_str = ""
            if len(mod_time) >= 16:
                date_str = f"{mod_time[8:10]}.{mod_time[5:7]} {mod_time[11:16]}"

            if title and preview and title != preview:
                name_core = f"{title}: {preview}"
            elif title:
                name_core = title
            elif preview:
                name_core = preview
            else:
                name_core = cid

            snippet = f"[{date_str}] {name_core}" if date_str else name_core
            conversations.append({
                "conversation_id": cid,
                "title": title,
                "preview": preview,
                "snippet": snippet,
                "last_modified_time": mod_time,
                "workspace_uris": wsuris,
            })
            if len(conversations) >= limit:
                break
    except (sqlite3.Error, OSError, ValueError):
        pass

    return conversations


def _get_conversation_workspace(cid: str, db_path: str | None = None) -> tuple[bool, list[str]]:
    """(found, workspace paths) for a conversation ID in agy's summaries DB."""
    if db_path is None:
        db_path = _default_db_path()
    if not os.path.exists(db_path):
        return False, []
    try:
        with _open_db_readonly(db_path) as conn:
            row = conn.execute(
                "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ?", (cid,)
            ).fetchone()
    except (sqlite3.Error, OSError, ValueError):
        return False, []
    if row is None:
        return False, []
    return True, _extract_workspace_paths(row[0])


def _find_conversation_by_hash(target_hash: str, db_path: str | None = None) -> str | None:
    if db_path is None:
        db_path = _default_db_path()
    if not os.path.exists(db_path):
        return None
    try:
        with _open_db_readonly(db_path) as conn:
            for (cid,) in conn.execute("SELECT conversation_id FROM conversation_summaries"):
                if is_valid_conversation_id(cid) and _short_hash(cid) == target_hash:
                    return cid
    except (sqlite3.Error, OSError, ValueError):
        pass
    return None


def _render_projects_picker(cs: "ChatState", offset: int = 0) -> BridgeReply:
    rows: InlineKeyboard = []
    all_projects = _get_recent_projects_from_db()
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
    return BridgeReply(text=t("projects_title"), keyboard=rows)


def _render_project_chats_picker(cs: "ChatState", dir_hash: str) -> BridgeReply:
    rows: InlineKeyboard = []
    all_projects = _get_recent_projects_from_db()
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

    chats = _get_project_conversations_from_db(target_dir, limit=5) if target_dir else []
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


def _render_model_picker(cs: "ChatState", cfg: "Config", models: list[tuple[str, str]] | None = None) -> BridgeReply:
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


def _render_usage(buckets: list["agy_usage.UsageBucket"] | None, now: datetime | None = None) -> str:
    if buckets is None:
        return t("usage_unavailable")
    if not buckets:
        return t("usage_empty")
    lines = [t("usage_title")]
    last_group: str | None = None
    for b in buckets:
        if b.group != last_group:
            last_group = b.group
            if b.group:
                lines.append("")
                lines.append(b.group)
        percent = "?" if b.remaining_fraction is None else f"{round(b.remaining_fraction * 100)}%"
        countdown = _format_countdown(b.reset_time, now)
        reset = t("usage_reset_in", countdown=countdown) if countdown else ""
        lines.append(t("usage_bucket", name=b.name or b.id or "?", percent=percent, reset=reset))
    return "\n".join(lines)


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


async def _handle_compact(cs: "ChatState", agy_path: str) -> BridgeReply:
    if not is_valid_conversation_id(cs.conversation_id):
        return BridgeReply(t("compact_no_conversation"))
    cwd = cs.chat_dir if _is_existing_dir(cs.chat_dir) else None
    outcome, code = await _run_compact(agy_path, cs.conversation_id, cwd)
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
    agy_path: str = "agy",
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

    if cmd == "/start":
        return BridgeReply(t("welcome"))
    if cmd == "/help":
        return BridgeReply(t("help"))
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
        models = await get_available_models_async(agy_path)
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
        cs.has_session = False
        # agy >= 1.5.20 fails upfront on an unknown --conversation, so drop it too.
        cs.conversation_id = ""
        return BridgeReply(t("reset_done"))
    if cmd == "/stop":
        if _stop(msg.chat_id):
            return BridgeReply(t("stop_requested"))
        return BridgeReply(t("stop_none"))
    if cmd == "/thinking":
        mode = args.lower()
        if mode in ("on", "true", "1"):
            return BridgeReply(t("thinking_unavailable"))
        if mode in ("off", "false", "0"):
            return BridgeReply(t("thinking_already_hidden"))
        return BridgeReply(t("thinking_unsupported"))
    if cmd == "/compact":
        return await _handle_compact(cs, agy_path)
    if cmd == "/usage":
        buckets = await agy_usage.fetch_usage(agy_path)
        return BridgeReply(_render_usage(buckets))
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
    if cmd == "/queue":
        return _queue_status()
    return None


def _parse_offset(raw: str) -> int:
    if not raw.isdigit():
        return 0
    return min(int(raw), _MAX_PROJECT_OFFSET)


async def _resolve_model_hash(target_hash: str, cs: "ChatState", cfg: "Config", agy_path: str) -> str | None:
    known = _MODEL_HASHES.get(target_hash)
    if known:
        return known
    # After a restart the map is empty: re-derive from agy's list and known defaults.
    candidates = [m[0] for m in await get_available_models_async(agy_path)]
    candidates += [m[0] for m in FALLBACK_MODELS] + [cs.model, cfg.agy.model]
    return next((m for m in candidates if m and _model_hash(m) == target_hash), None)


async def _select_conversation(cs: "ChatState", cfg: "Config", cid: str) -> BridgeReply:
    if not is_valid_conversation_id(cid):
        return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
    found, paths = await asyncio.to_thread(_get_conversation_workspace, cid)
    if not found:
        return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
    if paths:
        if not _is_existing_dir(paths[0]):
            return _render_settings(cs, cfg, toast=t("toast_project_missing"))
        cs.chat_dir = paths[0]
    cs.conversation_id = cid
    cs.has_session = True
    return _render_settings(cs, cfg, toast=t("toast_dialog_selected"))


async def handle_callback(
    cq: "CallbackQuery",
    cs: "ChatState",
    cfg: "Config",
    agy_path: str = "agy",
) -> BridgeReply:
    """Handle inline-keyboard button taps. Always returns a reply to render."""
    data = cq.data

    if data == "nav:status":
        return BridgeReply(render_status(cs, cfg))
    if data == "nav:settings":
        return _render_settings(cs, cfg)
    if data == "nav:model":
        models = await get_available_models_async(agy_path)
        return _render_model_picker(cs, cfg, models=models)
    if data == "nav:mode":
        return _render_mode_picker(cs, cfg)
    if data == "nav:effort":
        return _render_effort_picker(cs, cfg)
    if data == "nav:projects" or data.startswith("nav:projects:"):
        offset = _parse_offset(data[len("nav:projects:"):]) if data.startswith("nav:projects:") else 0
        return await asyncio.to_thread(_render_projects_picker, cs, offset)
    if data.startswith("proj:"):
        dir_hash = data[5:]
        if not _DIR_HASH_RE.match(dir_hash):
            return _render_settings(cs, cfg, toast=t("toast_unknown_choice"))
        return await asyncio.to_thread(_render_project_chats_picker, cs, dir_hash)
    if data.startswith("newchat:"):
        dir_hash = data[8:]
        all_projects = await asyncio.to_thread(_get_recent_projects_from_db)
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
        cs.conversation_id = ""
        cs.has_session = False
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
        cs.has_session = False
        cs.conversation_id = ""
        return _render_settings(cs, cfg, toast=t("toast_session_reset"))

    if data.startswith("Ph:"):
        target_hash = data[3:]
        cid = _CONV_HASHES.get(target_hash) or await asyncio.to_thread(_find_conversation_by_hash, target_hash)
        return await _select_conversation(cs, cfg, cid or "")
    if data.startswith("P:"):
        return await _select_conversation(cs, cfg, data[2:])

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
            matched_model = await _resolve_model_hash(data[3:], cs, cfg, agy_path)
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

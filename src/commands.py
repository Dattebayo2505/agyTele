"""Bridge command handlers — text slash commands and inline-keyboard callbacks."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sqlite3
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.media import clean_inbox, list_inbox
from src.models import FALLBACK_MODELS, get_available_models, get_available_models_async
from src.state import is_valid_model
from src.strings import t
from src.telegram import InlineKeyboard

if TYPE_CHECKING:
    from src.config import Config
    from src.daemon import _TelegramLike
    from src.state import ChatState
    from src.telegram import CallbackQuery, InboundMessage

DEFAULT_MODEL = "gemini-3.7-flash"

EFFORT_CHOICES: tuple[str, ...] = ("low", "medium", "high")
MODE_CHOICES: tuple[tuple[str, str], ...] = (
    ("code", "Code (auto)"),
    ("plan", "Plan (no auto-execute)"),
)
_DEFAULT_TOKEN = "_DEFAULT"
_TIMEOUT_RE = re.compile(r"^[0-9]+(s|m|h)?$", re.IGNORECASE)

# User-facing text lives in src/strings.py — see the `language` config key.


@dataclass(frozen=True)
class BridgeReply:
    """Daemon's structured reply: text, optional inline keyboard, optional toast."""

    text: str
    keyboard: InlineKeyboard | None = None
    toast: str = ""


def _effective_model(cs: "ChatState", cfg: "Config") -> tuple[str, str]:
    if cs.model:
        return cs.model, "chat"
    if cfg.agy.model:
        return cfg.agy.model, "config"
    return DEFAULT_MODEL, "default"


def _effective_mode(cs: "ChatState", cfg: "Config") -> tuple[str, str]:
    if cs.mode:
        return cs.mode, "chat"
    return cfg.agy.mode, "config"


def render_status(cs: "ChatState", cfg: "Config") -> str:
    model, model_src = _effective_model(cs, cfg)
    mode, mode_src = _effective_mode(cs, cfg)
    session = t("status_session_active") if cs.has_session else t("status_session_fresh")
    home = os.path.expanduser("~")
    workdir = cs.chat_dir.replace(home, "~", 1)
    return t(
        "status",
        model=model,
        model_src=model_src,
        mode=mode,
        mode_src=mode_src,
        effort=cs.effort or "default",
        timeout=cs.print_timeout or "15m",
        session=session,
        turns=cs.turn_count,
        workdir=workdir,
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


def _model_hash(model_id: str) -> str:
    return hashlib.sha256(model_id.encode("utf-8")).hexdigest()[:16]


def _model_callback_data(model_id: str) -> str:
    cb = f"m:{model_id}"
    if len(cb.encode("utf-8")) <= 64:
        return cb
    return f"mh:{_model_hash(model_id)}"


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
    cells: list[dict[str, object]] = []
    for value, label in MODE_CHOICES:
        marker = "● " if value == current_per_chat else "○ "
        cells.append({"text": marker + label, "callback_data": f"M:{value}"})
    default_marker = "● " if not current_per_chat else "○ "
    return [
        cells,
        [{"text": default_marker + t("btn_default_from_config"), "callback_data": f"M:{_DEFAULT_TOKEN}"}],
        [{"text": t("btn_back_to_settings"), "callback_data": "nav:settings"}],
    ]


def _render_settings(cs: "ChatState", cfg: "Config") -> BridgeReply:
    return BridgeReply(text=render_status(cs, cfg), keyboard=_settings_keyboard())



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


def _normalize_workspace_uri(uri: str) -> str:
    if not uri:
        return ""
    unquoted = urllib.parse.unquote(uri)
    if unquoted.startswith("file:///"):
        path_part = unquoted[len("file:///"):]
        if len(path_part) >= 2 and path_part[1] == ":":
            return os.path.normpath(path_part)
        return os.path.normpath("/" + path_part)
    elif unquoted.startswith("file://"):
        path_part = unquoted[len("file://"):]
        if len(path_part) >= 2 and path_part[1] == ":":
            return os.path.normpath(path_part)
        return os.path.normpath(path_part)
    return os.path.normpath(unquoted)


def _dir_hash(path: str) -> str:
    clean_path = _normalize_workspace_uri(path).replace("\\", "/").lower()
    return hashlib.md5(clean_path.encode("utf-8")).hexdigest()[:8]


def _extract_workspace_paths(workspace_uris_raw: str | None) -> list[str]:
    if not workspace_uris_raw:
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


def _get_recent_projects_from_db(db_path: str | None = None) -> list[dict]:
    if db_path is None:
        db_path = os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")
    if not os.path.exists(db_path):
        return []

    projects_by_key: dict[str, dict] = {}
    try:
        with sqlite3.connect(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT conversation_id, preview, title, workspace_uris, last_modified_time FROM conversation_summaries "
                "ORDER BY last_modified_time DESC"
            )
            for row in cursor.fetchall():
                cid, preview, title, wsuris, mod_time = row
                paths = _extract_workspace_paths(wsuris)
                for p in paths:
                    key = p.replace("\\", "/").lower()
                    folder_name = os.path.basename(os.path.normpath(p)) or p
                    if key not in projects_by_key:
                        projects_by_key[key] = {
                            "dir_path": p,
                            "folder_name": folder_name,
                            "dir_hash": _dir_hash(p),
                            "last_modified_time": mod_time or "",
                        }
                    else:
                        existing_mod = projects_by_key[key]["last_modified_time"]
                        if (mod_time or "") > existing_mod:
                            projects_by_key[key]["last_modified_time"] = mod_time or ""
    except Exception:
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
        db_path = os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")
    if not os.path.exists(db_path):
        return []

    target_hash = _dir_hash(target_dir)
    conversations: list[dict] = []
    try:
        with sqlite3.connect(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT conversation_id, preview, title, workspace_uris, last_modified_time FROM conversation_summaries "
                "ORDER BY last_modified_time DESC"
            )
            for row in cursor.fetchall():
                cid, preview, title, wsuris, mod_time = row
                paths = _extract_workspace_paths(wsuris)
                if not any(_dir_hash(p) == target_hash for p in paths):
                    continue

                date_str = ""
                if mod_time and len(mod_time) >= 16:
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
                    "title": title or "",
                    "preview": preview or "",
                    "snippet": snippet,
                    "last_modified_time": mod_time or "",
                    "workspace_uris": wsuris,
                })
                if len(conversations) >= limit:
                    break
    except Exception:
        pass

    return conversations


def _render_projects_picker(cs: "ChatState", offset: int = 0) -> BridgeReply:
    rows: InlineKeyboard = []
    all_projects = _get_recent_projects_from_db()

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
        rows.append([{"text": text, "callback_data": f"P:{c['conversation_id']}"}])

    # Footer: ← Back to projects
    rows.append([{"text": t("btn_back_to_projects"), "callback_data": "nav:projects"}])

    title_text = t("project_chats_title", project=folder_name)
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
    args = parts[1] if len(parts) > 1 else ""

    clean_bot = bot_username.lstrip("@").lower() if bot_username and bot_username != "?" else ""
    is_group = msg.chat_id < 0
    target_bot = None

    if "@" in cmd_token:
        cmd, _, target_bot = cmd_token.partition("@")
        target_bot = target_bot.lstrip("@").lower()
    else:
        cmd = cmd_token

    # 1. If targeted to another bot (@other_bot), ignore
    if target_bot and clean_bot and target_bot != clean_bot:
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
            val = args.strip().lower()
            if val in EFFORT_CHOICES:
                cs.effort = val
                return BridgeReply(t("effort_set", value=val))
            elif val == "default":
                cs.effort = ""
                return BridgeReply(t("effort_set", value="default"))
        return BridgeReply(t("effort_usage"))
    if cmd == "/timeout":
        if args:
            val = args.strip().lower()
            if _TIMEOUT_RE.match(val):
                cs.print_timeout = val
                return BridgeReply(t("timeout_set", value=val))
        return BridgeReply(t("timeout_usage"))
    if cmd == "/model":
        if args:
            if is_valid_model(args):
                cs.model = args
                return BridgeReply(t("model_changed", value=args))
            return BridgeReply(t("model_unsupported", value=args))
        models = await get_available_models_async()
        return _render_model_picker(cs, cfg, models=models)
    if cmd == "/mode":
        if args:
            if args in {"code", "plan"}:
                cs.mode = args
                return BridgeReply(t("mode_changed", value=args))
            return BridgeReply(t("mode_unsupported", value=args))
        return _render_mode_picker(cs, cfg)
    if cmd == "/reset":
        cs.has_session = False
        return BridgeReply(t("reset_done"))
    if cmd == "/stop":
        import src.turn
        if msg.chat_id in src.turn.ACTIVE_STOPS:
            src.turn.ACTIVE_STOPS[msg.chat_id].set()
            return BridgeReply(t("stop_requested"))
        return BridgeReply(t("stop_none"))
    if cmd == "/thinking":
        mode = args.strip().lower()
        if mode in ("on", "true", "1"):
            return BridgeReply(t("thinking_unavailable"))
        if mode in ("off", "false", "0"):
            return BridgeReply(t("thinking_already_hidden"))
        return BridgeReply(t("thinking_unsupported"))
    if cmd == "/compact":
        return BridgeReply(t("compact_unavailable"))
    if cmd == "/image":
        mode = args.strip().lower()
        if mode in ("on", "true", "1"):
            cs.photo_enabled = True  # type: ignore[attr-defined]
            return BridgeReply(t("image_on"))
        if mode in ("off", "false", "0"):
            cs.photo_enabled = False  # type: ignore[attr-defined]
            return BridgeReply(t("image_off"))
        return BridgeReply(t("image_toggle_unavailable"))
    if cmd == "/files":
        wd = cs.chat_dir or (cfg.agy.default_workdir if hasattr(cfg.agy, "default_workdir") else "")
        files = list_inbox(wd)
        if not files:
            return BridgeReply(t("files_empty"))
        return BridgeReply(t("files_recent") + "\n" + "\n".join(f"• {f}" for f in files))
    if cmd == "/queue":
        return BridgeReply(t("queue_in_logs"))
    return None


def handle_callback(
    cq: "CallbackQuery",
    cs: "ChatState",
    cfg: "Config",
) -> BridgeReply:
    """Handle inline-keyboard button taps. Always returns a reply to render."""
    data = cq.data

    if data == "nav:status":
        return BridgeReply(render_status(cs, cfg))
    if data == "nav:settings":
        return _render_settings(cs, cfg)
    if data == "nav:model":
        return _render_model_picker(cs, cfg)
    if data == "nav:mode":
        return _render_mode_picker(cs, cfg)
    if data == "nav:effort":
        return _render_effort_picker(cs, cfg)
    if data == "nav:projects" or data.startswith("nav:projects:"):
        parts = data.split(":")
        offset = int(parts[2]) if len(parts) > 2 else 0
        return _render_projects_picker(cs, offset)
    if data.startswith("proj:"):
        dir_hash = data[5:]
        return _render_project_chats_picker(cs, dir_hash)
    if data.startswith("newchat:"):
        dir_hash = data[8:]
        all_projects = _get_recent_projects_from_db()
        target_proj = next((p for p in all_projects if p["dir_hash"] == dir_hash), None)
        if target_proj:
            cs.chat_dir = target_proj["dir_path"]
            folder_name = target_proj["folder_name"]
        elif cs.chat_dir and _dir_hash(cs.chat_dir) == dir_hash:
            folder_name = os.path.basename(os.path.normpath(cs.chat_dir)) or cs.chat_dir
        else:
            folder_name = dir_hash
        cs.conversation_id = ""
        cs.has_session = False
        rep = _render_settings(cs, cfg)
        return BridgeReply(
            text=rep.text,
            keyboard=rep.keyboard,
            toast=t("toast_new_chat_started", project=folder_name),
        )
    if data.startswith("stop_turn"):
        import src.turn
        if cq.chat_id in src.turn.ACTIVE_STOPS:
            src.turn.ACTIVE_STOPS[cq.chat_id].set()
            return BridgeReply(t("stopping"), toast=t("toast_stop_sent"))
        return BridgeReply(t("no_active_task"), toast=t("toast_nothing_running"))
    if data == "R":
        cs.has_session = False
        cs.conversation_id = ""
        rep = _render_settings(cs, cfg)
        return BridgeReply(text=rep.text, keyboard=rep.keyboard, toast=t("toast_session_reset"))

    if data.startswith("P:"):
        choice = data[2:]
        cs.conversation_id = choice
        cs.has_session = True
        db_path = os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")
        if os.path.exists(db_path):
            try:
                with sqlite3.connect(db_path) as conn:
                    cursor = conn.cursor()
                    cursor.execute("SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ?", (choice,))
                    row = cursor.fetchone()
                    if row and row[0]:
                        paths = _extract_workspace_paths(row[0])
                        if paths:
                            cs.chat_dir = paths[0]
            except Exception:
                pass
        rep = _render_settings(cs, cfg)
        return BridgeReply(text=rep.text, keyboard=rep.keyboard, toast=t("toast_dialog_selected"))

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
            target_hash = data[3:]
            matched_model = next((m[0] for m in get_available_models() if _model_hash(m[0]) == target_hash), None)
            if matched_model and is_valid_model(matched_model):
                cs.model = matched_model
                toast = t("toast_model", value=matched_model)
            else:
                toast = t("toast_unknown_choice")
        rep = _render_settings(cs, cfg)
        return BridgeReply(text=rep.text, keyboard=rep.keyboard, toast=toast)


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
        rep = _render_settings(cs, cfg)
        return BridgeReply(text=rep.text, keyboard=rep.keyboard, toast=toast)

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
        rep = _render_settings(cs, cfg)
        return BridgeReply(text=rep.text, keyboard=rep.keyboard, toast=toast)

    return _render_settings(cs, cfg)

"""The start menu: what a chat sees until it has picked an agent.

A fresh start clears every chat's agent and project, and the bot posts this
menu. Picking agy, or Claude as a Telegram bridge chat, opens the control panel.
Picking Claude as a Remote Control session hands over to the Sessions launcher,
and the chat keeps no agent.

Callback data (prefix `S:`):

| Data | Action |
|---|---|
| `S:menu` | Re-render the start menu. |
| `S:agent` | Agent picker. |
| `S:a:<name>` | Pick agy (opens the control panel) or Claude (asks bridge vs RC; with the launcher off, opens the panel). |
| `S:claude:chat` | Claude as a Telegram bridge chat; opens the control panel. |
| `S:claude:rc` | Claude Code session with Remote Control, via the launcher. |
| `S:proj` / `S:proj:<offset>` | Project picker over every agent's projects. |
| `S:p:<dir_hash>` | Choose that project folder for the chat. |
| `S:resume` / `S:resume:<offset>` | Project picker for resuming a past conversation. |
| `S:rp:<dir_hash>` | Every available agent's newest conversations in that project, numbered. |
| `S:rs:<dir_hash>:<agent>:<cid>` | Pick that conversation. agy (or Claude with the launcher off) resumes it as `S:rsc` does; Claude asks bridge vs RC. |
| `S:rsc:<dir_hash>:claude:<cid>` | Resume as a bridge chat: switch agent if needed, set the folder, open the panel. |
| `S:rsr:<dir_hash>:claude:<cid>` | Continue it as a background session with Remote Control and show its phone link; the chat keeps no agent. |
| `S:rsh:…` / `S:rsch:…` / `S:rsrh:…` | Same three, for an id too long for 64 bytes; the last field is a hash resolved from the agent's list. |
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import src.agents.registry as registry
from src.core.commands import (
    _CALLBACK_MAX_BYTES,
    _CONV_HASHES,
    BridgeReply,
    _DIR_HASH_RE,
    _MAX_PROJECT_OFFSET,
    _age,
    _code_safe,
    _drop_session,
    _is_existing_dir,
    _render_settings,
    _select_conversation,
    _short_hash,
    _switch_agent,
    _turn_active,
)
from src.core.options import AGENT_NAMES, dir_hash, is_valid_conversation_id
from src.core.state import NO_AGENT, has_project, resolve_chats_root
from src.core.strings import t
from src.core.telegram import InlineKeyboard

if TYPE_CHECKING:
    from src.agents.base import Agent, ProjectInfo, SessionInfo
    from src.core.config import Config
    from src.core.state import ChatState

LOG = logging.getLogger(__name__)

_PAGE = 10
_MAX_SESSIONS = 10
_SESSIONS_PER_ROW = 5
_TITLE_LIMIT = 50
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)
_HEADERS = {"started": "start_menu_started", "pick_first": "start_menu_pick_first", "": "start_menu_title"}


def _folder_name(path: str) -> str:
    return os.path.basename(os.path.normpath(path)) or path


def render_start_menu(cs: "ChatState", cfg: "Config", *, toast: str = "", header: str = "") -> BridgeReply:
    """The menu with the chat's current picks; `header` is "started", "pick_first" or ""."""
    if has_project(cs, resolve_chats_root(cfg)):
        project = f"`{_code_safe(_folder_name(cs.chat_dir))}`"
    else:
        project = t("start_menu_not_chosen")
    text = t(_HEADERS.get(header, "start_menu_title")) + "\n\n" + t(
        "start_menu_picks", agent=t("start_menu_not_chosen"), project=project)
    keyboard: InlineKeyboard = [
        [
            {"text": t("btn_start_choose_agent"), "callback_data": "S:agent"},
            {"text": t("btn_start_choose_project"), "callback_data": "S:proj"},
        ],
        [{"text": t("btn_start_resume"), "callback_data": "S:resume"}],
    ]
    return BridgeReply(text, keyboard=keyboard, toast=toast)


def _render_agent_picker() -> BridgeReply:
    installed = {a.name: a for a in registry.all_agents()}
    rows: InlineKeyboard = []
    for name in AGENT_NAMES:
        agent = installed.get(name)
        if agent is None:
            continue
        label = agent.label if agent.available()[0] else f"🚫 {agent.label}"
        rows.append([{"text": label, "callback_data": f"S:a:{name}"}])
    rows.append([{"text": t("btn_back"), "callback_data": "S:menu"}])
    return BridgeReply(t("start_agent_picker"), keyboard=rows)


def _render_claude_picker() -> BridgeReply:
    rows: InlineKeyboard = [
        [{"text": t("btn_start_claude_chat"), "callback_data": "S:claude:chat"}],
        [{"text": t("btn_start_claude_rc"), "callback_data": "S:claude:rc"}],
        [{"text": t("btn_back"), "callback_data": "S:agent"}],
    ]
    return BridgeReply(t("start_claude_picker"), keyboard=rows)


async def all_projects() -> list["ProjectInfo"]:
    """Every available agent's projects, newest agent list first, without duplicate folders."""
    seen: set[str] = set()
    projects: list[ProjectInfo] = []
    for agent in registry.all_agents():
        if not agent.available()[0]:
            continue
        try:
            found = await agent.list_projects()
        except Exception:  # noqa: BLE001 - one agent's list failing must not hide the others
            LOG.warning("start menu: %s list_projects failed", agent.name, exc_info=True)
            continue
        for p in found:
            if p["dir_hash"] not in seen:
                seen.add(p["dir_hash"])
                projects.append(p)
    return projects


def _parse_offset(data: str, prefix: str) -> int:
    """The page offset after `prefix:` in `data`, clamped; 0 when absent or malformed."""
    raw = data[len(prefix) + 1:] if data.startswith(prefix + ":") else "0"
    return min(int(raw), _MAX_PROJECT_OFFSET) if raw.isascii() and raw.isdigit() else 0


async def _render_folder_picker(cs: "ChatState", offset: int, *, title: str, pick: str, page: str) -> BridgeReply:
    """A paged list of every agent's projects; a tap sends `<pick>:<dir_hash>`, paging `<page>:<offset>`."""
    projects = await all_projects()
    current = dir_hash(cs.chat_dir) if cs.chat_dir else ""
    rows: InlineKeyboard = []
    for p in projects[offset : offset + _PAGE]:
        marker = "● " if p["dir_hash"] == current else "○ "
        rows.append([{"text": f"{marker}📁 {p['folder_name']}"[:40], "callback_data": f"{pick}:{p['dir_hash']}"}])
    nav = [{"text": t("btn_back"), "callback_data": "S:menu"}]
    if offset > 0:
        nav.append({"text": t("btn_prev"), "callback_data": f"{page}:{max(0, offset - _PAGE)}"})
    if len(projects) > offset + _PAGE:
        nav.append({"text": t("btn_more"), "callback_data": f"{page}:{offset + _PAGE}"})
    rows.append(nav)
    return BridgeReply(t(title) if projects else t("start_no_projects"), keyboard=rows)


async def _render_project_picker(cs: "ChatState", offset: int) -> BridgeReply:
    return await _render_folder_picker(cs, offset, title="start_project_picker", pick="S:p", page="S:proj")


async def _render_resume_picker(cs: "ChatState", offset: int) -> BridgeReply:
    return await _render_folder_picker(cs, offset, title="start_resume_project_picker", pick="S:rp", page="S:resume")


def _after_pick(cs: "ChatState", cfg: "Config", toast: str) -> BridgeReply:
    if cs.agent == NO_AGENT:
        return render_start_menu(cs, cfg, toast=toast)
    return _render_settings(cs, cfg, toast=toast)


async def _find_project(target: str) -> tuple["ProjectInfo | None", str]:
    """(project, "") for an existing folder with that hash, else (None, toast)."""
    project = next((p for p in await all_projects() if p["dir_hash"] == target), None)
    if project is None:
        return None, t("toast_unknown_choice")
    if not _is_existing_dir(project["dir_path"]):
        return None, t("toast_project_missing")
    return project, ""


async def _choose_project(target: str, cs: "ChatState", cfg: "Config", chat_id: int) -> BridgeReply:
    project, toast = await _find_project(target)
    if project is None:
        return _after_pick(cs, cfg, toast)
    if dir_hash(cs.chat_dir) != target:
        # The chat's session belongs to the old folder.
        await _drop_session(cs, cfg, chat_id)
        cs.chat_dir = project["dir_path"]
    return _after_pick(cs, cfg, t("toast_start_project", project=project["folder_name"]))


def _parse_time(raw: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(raw or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    # A stamp without a zone is taken as UTC, which is what agy and Claude write.
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _clip(text: str, limit: int = _TITLE_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def _recent_sessions(dir_path: str) -> list[tuple["Agent", "SessionInfo", datetime | None]]:
    """Every available agent's newest sessions in `dir_path`, merged newest first."""
    found: list[tuple[Agent, SessionInfo, datetime | None]] = []
    for agent in registry.all_agents():
        if not agent.available()[0]:
            continue
        try:
            sessions = await agent.list_sessions(dir_path, limit=_MAX_SESSIONS)
        except Exception:  # noqa: BLE001 - one agent's list failing must not hide the others
            LOG.warning("start menu: %s list_sessions failed", agent.name, exc_info=True)
            continue
        found += [(agent, s, _parse_time(s.get("last_modified_time"))) for s in sessions]
    found.sort(key=lambda e: e[2] or _EPOCH, reverse=True)
    return found[:_MAX_SESSIONS]


def _resume_callback_data(target: str, agent: str, cid: str, kind: str = "rs") -> str:
    """`S:<kind>:…` for a pick (rs), bridge chat (rsc) or Remote Control (rsr); the hash form when too long."""
    cb = f"S:{kind}:{target}:{agent}:{cid}"
    if len(cb.encode("utf-8")) <= _CALLBACK_MAX_BYTES:
        return cb
    h = _short_hash(cid)
    _CONV_HASHES[h] = cid
    return f"S:{kind}h:{target}:{agent}:{h}"


async def _render_sessions(target: str, cs: "ChatState", cfg: "Config") -> BridgeReply:
    project, toast = await _find_project(target)
    if project is None:
        return _after_pick(cs, cfg, toast)
    sessions = await _recent_sessions(project["dir_path"])
    lines = [t("start_resume_sessions_title", project=_code_safe(project["folder_name"])), ""]
    buttons: list[dict] = []
    for n, (agent, s, when) in enumerate(sessions, 1):
        name = s.get("title") or s.get("preview") or s.get("snippet") or s["conversation_id"]
        line = f"{n}. {agent.label} · `{_code_safe(_clip(name))}`"
        age = _age(when)
        lines.append(f"{line} · {t('launcher_ago', age=age)}" if age else line)
        buttons.append({"text": str(n),
                        "callback_data": _resume_callback_data(target, agent.name, s["conversation_id"])})
    if not sessions:
        lines.append(t("start_resume_none"))
    rows: InlineKeyboard = [buttons[i : i + _SESSIONS_PER_ROW] for i in range(0, len(buttons), _SESSIONS_PER_ROW)]
    rows.append([
        {"text": t("btn_back"), "callback_data": "S:resume"},
        {"text": t("btn_start_menu"), "callback_data": "S:menu"},
    ])
    return BridgeReply("\n".join(lines), keyboard=rows)


async def _resolve_conversation_hash(agent: "Agent", dir_path: str, h: str) -> str | None:
    known = _CONV_HASHES.get(h)
    if known:
        return known
    # After a restart the map is empty: re-derive from the agent's list for that folder.
    try:
        listed = await agent.list_sessions(dir_path, limit=_MAX_SESSIONS)
    except Exception:  # noqa: BLE001 - fall through to the agent's own lookup
        LOG.warning("start menu: %s list_sessions failed", agent.name, exc_info=True)
        listed = []
    match = next((s["conversation_id"] for s in listed if _short_hash(s["conversation_id"]) == h), None)
    return match or await agent.find_session_by_hash(h)


_PICK_KINDS = {"rs": "rs", "rsh": "rs", "rsc": "rsc", "rsch": "rsc", "rsr": "rsr", "rsrh": "rsr"}


async def _parse_pick(
    data: str, cs: "ChatState", cfg: "Config", chat_id: int,
) -> tuple[str, "Agent", "ProjectInfo", str] | BridgeReply:
    """(action, agent, project, cid) from an `S:rs…` callback, or the reply that refuses it."""
    parts = data.split(":", 4)  # S, kind, dir_hash, agent, cid|hash
    if len(parts) != 5:
        return _after_pick(cs, cfg, t("toast_unknown_choice"))
    _, kind, target, name, ref = parts
    action = _PICK_KINDS.get(kind)
    installed = {a.name for a in registry.all_agents()}
    if action is None or not _DIR_HASH_RE.match(target) or name not in AGENT_NAMES or name not in installed:
        return _after_pick(cs, cfg, t("toast_unknown_choice"))
    # Only Claude has the bridge-vs-RC choice; agy has no Remote Control.
    if action != "rs" and name != "claude":
        return _after_pick(cs, cfg, t("toast_unknown_choice"))
    hashed = kind.endswith("h")
    if not hashed and not is_valid_conversation_id(ref):
        return _after_pick(cs, cfg, t("toast_unknown_choice"))
    # A finishing turn writes its session back onto the chat, which would undo the resume.
    if _turn_active(chat_id):
        return _after_pick(cs, cfg, t("toast_idle_busy"))
    project, toast = await _find_project(target)
    if project is None:
        return _after_pick(cs, cfg, toast)
    agent = registry.get(name)
    cid = await _resolve_conversation_hash(agent, project["dir_path"], ref) if hashed else ref
    if not cid:
        return _after_pick(cs, cfg, t("toast_unknown_choice"))
    return action, agent, project, cid


async def _session_name(agent: "Agent", dir_path: str, cid: str) -> str:
    try:
        listed = await agent.list_sessions(dir_path, limit=_MAX_SESSIONS)
    except Exception:  # noqa: BLE001 - the id stands in for the title
        LOG.warning("start menu: %s list_sessions failed", agent.name, exc_info=True)
        listed = []
    s = next((s for s in listed if s["conversation_id"] == cid), None)
    return (s.get("title") or s.get("preview") or s.get("snippet") or cid) if s else cid


async def _render_resume_how(project: "ProjectInfo", agent: "Agent", cid: str) -> BridgeReply:
    target = project["dir_hash"]
    title = await _session_name(agent, project["dir_path"], cid)
    rows: InlineKeyboard = [
        [{"text": t("btn_start_claude_chat"), "callback_data": _resume_callback_data(target, agent.name, cid, "rsc")}],
        [{"text": t("btn_start_claude_rc"), "callback_data": _resume_callback_data(target, agent.name, cid, "rsr")}],
        [{"text": t("btn_back"), "callback_data": f"S:rp:{target}"}],
    ]
    return BridgeReply(t("start_resume_how", title=_code_safe(_clip(title))), keyboard=rows)


async def _resume_on_phone(project: "ProjectInfo", cid: str, cs: "ChatState", cfg: "Config",
                           chat_id: int) -> BridgeReply:
    if not cfg.launcher.enabled:
        return BridgeReply(t("launcher_disabled"), toast=t("launcher_disabled"))
    from src.launcher import menu as launcher_menu  # lazy: menu imports commands

    if cs.agent == "claude" and cs.conversation_id == cid:
        # The bridge and the background session would both write turns into one transcript.
        await _drop_session(cs, cfg, chat_id)
    return await launcher_menu.resume_on_phone(cid, project["dir_path"], cfg)


async def _resume(data: str, cs: "ChatState", cfg: "Config", chat_id: int) -> BridgeReply:
    """A picked session: ask Claude's bridge-vs-RC question, or resume it as a chat or with Remote Control."""
    picked = await _parse_pick(data, cs, cfg, chat_id)
    if isinstance(picked, BridgeReply):
        return picked
    action, agent, project, cid = picked
    if action == "rsr":
        return await _resume_on_phone(project, cid, cs, cfg, chat_id)
    if action == "rs" and agent.name == "claude" and cfg.launcher.enabled:
        return await _render_resume_how(project, agent, cid)
    if cs.agent != agent.name:
        # Claude here is the bridge chat. The switch clears the new agent's id, so it must come first.
        reply = await _switch_agent(cs, cfg, agent.name, chat_id)
        if cs.agent != agent.name:
            return reply
    return await _select_conversation(cs, cfg, cid, agent, chat_id, workdir=project["dir_path"])


async def _claude_rc(cs: "ChatState", cfg: "Config") -> BridgeReply:
    if not cfg.launcher.enabled:
        return BridgeReply(t("launcher_disabled"), toast=t("launcher_disabled"))
    from src.launcher import menu as launcher_menu  # lazy: menu imports commands

    if has_project(cs, resolve_chats_root(cfg)) and _is_existing_dir(cs.chat_dir):
        # launch_projects() always offers the chat's own folder, so its hash resolves.
        return await launcher_menu.handle_launcher_callback(f"L:start:{dir_hash(cs.chat_dir)}", cs, cfg)
    return await launcher_menu.handle_launcher_callback("L:new", cs, cfg)


async def handle_start_callback(data: str, cs: "ChatState", cfg: "Config", chat_id: int) -> BridgeReply:
    if data == "S:menu":
        return _after_pick(cs, cfg, "")
    if data == "S:agent":
        return _render_agent_picker()
    if data == "S:a:claude" and cfg.launcher.enabled:
        return _render_claude_picker()
    if data.startswith("S:a:"):
        return await _switch_agent(cs, cfg, data[len("S:a:"):], chat_id)
    if data == "S:claude:chat":
        return await _switch_agent(cs, cfg, "claude", chat_id)
    if data == "S:claude:rc":
        return await _claude_rc(cs, cfg)
    if data == "S:proj" or data.startswith("S:proj:"):
        return await _render_project_picker(cs, _parse_offset(data, "S:proj"))
    if data.startswith("S:p:") and _DIR_HASH_RE.match(data[len("S:p:"):]):
        return await _choose_project(data[len("S:p:"):], cs, cfg, chat_id)
    if data == "S:resume" or data.startswith("S:resume:"):
        return await _render_resume_picker(cs, _parse_offset(data, "S:resume"))
    if data.startswith("S:rp:") and _DIR_HASH_RE.match(data[len("S:rp:"):]):
        return await _render_sessions(data[len("S:rp:"):], cs, cfg)
    if data.startswith(tuple(f"S:{kind}:" for kind in _PICK_KINDS)):
        return await _resume(data, cs, cfg, chat_id)
    return _after_pick(cs, cfg, t("toast_unknown_choice"))

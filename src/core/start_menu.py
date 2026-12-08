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
"""
from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

import src.agents.registry as registry
from src.core.commands import (
    BridgeReply,
    _DIR_HASH_RE,
    _MAX_PROJECT_OFFSET,
    _code_safe,
    _drop_session,
    _is_existing_dir,
    _render_settings,
    _switch_agent,
)
from src.core.options import AGENT_NAMES, dir_hash
from src.core.state import NO_AGENT, has_project, resolve_chats_root
from src.core.strings import t
from src.core.telegram import InlineKeyboard

if TYPE_CHECKING:
    from src.agents.base import ProjectInfo
    from src.core.config import Config
    from src.core.state import ChatState

LOG = logging.getLogger(__name__)

_PAGE = 10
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
    keyboard: InlineKeyboard = [[
        {"text": t("btn_start_choose_agent"), "callback_data": "S:agent"},
        {"text": t("btn_start_choose_project"), "callback_data": "S:proj"},
    ]]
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


async def _render_project_picker(cs: "ChatState", offset: int) -> BridgeReply:
    projects = await all_projects()
    page = projects[offset : offset + _PAGE]
    current = dir_hash(cs.chat_dir) if cs.chat_dir else ""
    rows: InlineKeyboard = []
    for p in page:
        marker = "● " if p["dir_hash"] == current else "○ "
        rows.append([{"text": f"{marker}📁 {p['folder_name']}"[:40], "callback_data": f"S:p:{p['dir_hash']}"}])
    nav = [{"text": t("btn_back"), "callback_data": "S:menu"}]
    if offset > 0:
        nav.append({"text": t("btn_prev"), "callback_data": f"S:proj:{max(0, offset - _PAGE)}"})
    if len(projects) > offset + _PAGE:
        nav.append({"text": t("btn_more"), "callback_data": f"S:proj:{offset + _PAGE}"})
    rows.append(nav)
    return BridgeReply(t("start_project_picker") if projects else t("start_no_projects"), keyboard=rows)


def _after_pick(cs: "ChatState", cfg: "Config", toast: str) -> BridgeReply:
    if cs.agent == NO_AGENT:
        return render_start_menu(cs, cfg, toast=toast)
    return _render_settings(cs, cfg, toast=toast)


async def _choose_project(target: str, cs: "ChatState", cfg: "Config", chat_id: int) -> BridgeReply:
    project = next((p for p in await all_projects() if p["dir_hash"] == target), None)
    if project is None:
        return _after_pick(cs, cfg, t("toast_unknown_choice"))
    if not _is_existing_dir(project["dir_path"]):
        return _after_pick(cs, cfg, t("toast_project_missing"))
    if dir_hash(cs.chat_dir) != target:
        # The chat's session belongs to the old folder.
        await _drop_session(cs, cfg, chat_id)
        cs.chat_dir = project["dir_path"]
    return _after_pick(cs, cfg, t("toast_start_project", project=project["folder_name"]))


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
        raw = data[len("S:proj:"):] if data.startswith("S:proj:") else "0"
        offset = min(int(raw), _MAX_PROJECT_OFFSET) if raw.isascii() and raw.isdigit() else 0
        return await _render_project_picker(cs, offset)
    if data.startswith("S:p:") and _DIR_HASH_RE.match(data[len("S:p:"):]):
        return await _choose_project(data[len("S:p:"):], cs, cfg, chat_id)
    return _after_pick(cs, cfg, t("toast_unknown_choice"))

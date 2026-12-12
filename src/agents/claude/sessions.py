"""Claude's projects and sessions for the pickers, read from the adapter's ``session/list``."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import tempfile
from datetime import datetime
from typing import TYPE_CHECKING, Any

from src.agents.base import ProjectInfo, SessionInfo
from src.agents.claude import transcripts
from src.core.options import dir_hash, is_valid_conversation_id

if TYPE_CHECKING:
    from src.acp.client import AcpClient

LOG = logging.getLogger("antigravity_telegram_bridge")

# A runaway cursor must not hang a picker.
_MAX_PAGES = 20


def _short_hash(value: str) -> str:
    # Must match core.commands._short_hash: Ph: callback data carries this hash.
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _str(val: object) -> str:
    return val if isinstance(val, str) else ""


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path)).replace("\\", "/").rstrip("/")


def _temp_root() -> str:
    return tempfile.gettempdir()


def _is_temp(cwd: str) -> bool:
    tmp = _path_key(_temp_root())
    key = _path_key(cwd)
    return key == tmp or key.startswith(tmp + "/")


async def list_all(client: AcpClient, cwd: str | None = None) -> list[dict[str, Any]]:
    """Every listed session with a valid id and a cwd, newest ``updatedAt`` first."""
    params: dict[str, Any] = {} if cwd is None else {"cwd": cwd}
    out: list[dict[str, Any]] = []
    for _ in range(_MAX_PAGES):
        res = await client.request("session/list", params)
        res = res if isinstance(res, dict) else {}
        items = res.get("sessions")
        for item in items if isinstance(items, list) else []:
            # Ids end up in callback data and session/resume, so only argv-safe ones are offered.
            if (isinstance(item, dict) and is_valid_conversation_id(item.get("sessionId"))
                    and _str(item.get("cwd"))):
                out.append(item)
        cursor = _str(res.get("nextCursor"))
        if not cursor:
            break
        params = {**params, "cursor": cursor}
    out.sort(key=lambda s: _str(s.get("updatedAt")), reverse=True)
    return out


def _snippet(updated_at: str, title: str) -> str:
    """``"[dd.mm HH:MM] title"`` in local time, as agy's picker shows it."""
    try:
        when = datetime.fromisoformat(updated_at.replace("Z", "+00:00")).astimezone()
        return f"[{when:%d.%m %H:%M}] {title}"
    except ValueError:
        return title


async def recent_projects(client: AcpClient) -> list[ProjectInfo]:
    """One entry per session cwd, newest first; scratch dirs under the OS temp dir are skipped."""
    projects: dict[str, ProjectInfo] = {}
    for item in await list_all(client):
        cwd = _str(item["cwd"])
        key = _path_key(cwd)
        if key in projects or _is_temp(cwd):
            continue  # list_all is newest first, so the first hit carries the latest time
        projects[key] = {
            "dir_path": cwd,
            "folder_name": os.path.basename(os.path.normpath(cwd)) or cwd,
            "dir_hash": dir_hash(cwd),
            "last_modified_time": _str(item.get("updatedAt")),
        }
    return list(projects.values())


async def _useful_title(title: str, cwd: str, sid: str) -> str:
    """The listed title, unless it is empty or just the folder name (launcher sessions); then the transcript's."""
    if title and title != (os.path.basename(os.path.normpath(cwd)) or cwd):
        return title
    try:
        better = await asyncio.to_thread(transcripts.session_title, sid)
    except Exception:  # noqa: BLE001 - a transcript problem must not hide the session
        LOG.debug("claude: transcript title failed for %s", sid, exc_info=True)
        better = None
    return better or title


async def project_sessions(client: AcpClient, cwd: str, limit: int = 5) -> list[SessionInfo]:
    """The newest `limit` sessions whose cwd matches `cwd` (compared by `dir_hash`)."""
    target = dir_hash(cwd)
    out: list[SessionInfo] = []
    for item in await list_all(client):
        if dir_hash(_str(item["cwd"])) != target:
            continue
        sid = _str(item["sessionId"])
        title = await _useful_title(_str(item.get("title")), cwd, sid)
        updated = _str(item.get("updatedAt"))
        out.append({
            "conversation_id": sid,
            "title": title,
            "preview": "",
            "snippet": _snippet(updated, title or sid),
            "last_modified_time": updated,
            "workspace_uris": [_str(item["cwd"])],
        })
        if len(out) >= limit:
            break
    return out


async def session_workspace(client: AcpClient, session_id: str) -> tuple[bool, list[str]]:
    """(found, [cwd]) for a session id."""
    for item in await list_all(client):
        if item["sessionId"] == session_id:
            return True, [_str(item["cwd"])]
    return False, []


async def find_session_by_hash(client: AcpClient, h: str) -> str | None:
    for item in await list_all(client):
        if _short_hash(item["sessionId"]) == h:
            return _str(item["sessionId"])
    return None

"""Read agy's conversation summaries DB: recent projects and their conversations."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from src.agents.base import ProjectInfo, SessionInfo
from src.core.options import _normalize_workspace_uri, dir_hash as _dir_hash, is_valid_conversation_id

_DB_PATH = "~/.gemini/antigravity-cli/conversation_summaries.db"


def _short_hash(value: str) -> str:
    # Must match core.commands._short_hash: Ph: callback data carries this hash.
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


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


def default_db_path() -> str:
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


def recent_projects(db_path: str | None = None) -> list[ProjectInfo]:
    if db_path is None:
        db_path = default_db_path()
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


def project_conversations(
    target_dir: str,
    db_path: str | None = None,
    limit: int = 5,
) -> list[SessionInfo]:
    if db_path is None:
        db_path = default_db_path()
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


def conversation_workspace(cid: str, db_path: str | None = None) -> tuple[bool, list[str]]:
    """(found, workspace paths) for a conversation ID in agy's summaries DB."""
    if db_path is None:
        db_path = default_db_path()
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


def find_conversation_by_hash(h: str, db_path: str | None = None) -> str | None:
    if db_path is None:
        db_path = default_db_path()
    if not os.path.exists(db_path):
        return None
    try:
        with _open_db_readonly(db_path) as conn:
            for (cid,) in conn.execute("SELECT conversation_id FROM conversation_summaries"):
                if is_valid_conversation_id(cid) and _short_hash(cid) == h:
                    return cid
    except (sqlite3.Error, OSError, ValueError):
        pass
    return None

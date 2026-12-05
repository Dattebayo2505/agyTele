"""Tests for src.agents.agy.sessions — agy's conversation summaries DB."""
from __future__ import annotations

import json
import sqlite3

from src.agents.agy.sessions import project_conversations, recent_projects
from tests.test_commands import _init_test_db


def testrecent_projects(tmp_path) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    projects = recent_projects(str(db_file))
    assert len(projects) == 3
    # Top project should be agyTele (14:00), then LinkedTrack (12:00), then OtherRepo (yesterday)
    assert "agyTele" in projects[0]["folder_name"]
    assert "LinkedTrack" in projects[1]["folder_name"]
    assert "OtherRepo" in projects[2]["folder_name"]
    for p in projects:
        assert "dir_path" in p
        assert "folder_name" in p
        assert "dir_hash" in p
        assert "last_modified_time" in p


def testproject_conversations(tmp_path) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    chats = project_conversations("E:/Projects/LinkedTrack", str(db_file), limit=5)
    assert len(chats) == 2
    # Should be sorted newest first: cid-2, then cid-1
    assert chats[0]["conversation_id"] == "cid-2"
    assert chats[1]["conversation_id"] == "cid-1"
    assert "Title 2" in chats[0]["snippet"]


def _init_live_schema_db(db_path: str, ws: str) -> None:
    """The agy 1.5.25 21-column table, with subagent and killed rows mixed in."""
    cols = (
        "conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, step_count INTEGER, "
        "last_modified_time datetime, workspace_uris TEXT, status TEXT, source TEXT, project_id TEXT, "
        "agent_name TEXT, parent_conversation_id TEXT, nesting_depth INTEGER, battle_id TEXT, "
        "winning_conversation_id TEXT, not_fully_idle numeric, killed numeric, "
        "last_user_input_time datetime, last_user_input_step_index INTEGER, app_data_dir TEXT, "
        "raw_summary BLOB, group_id TEXT"
    )
    uris = json.dumps([ws])
    rows = [
        # (cid, title, preview, mod, parent, depth, killed)
        ("top-1", "Top 1", "p1", "2026-12-05 10:00:00+00:00", "", 0, 0),
        ("child-1", "Child", "c", "2026-12-05 12:00:00+00:00", "top-1", 1, 0),
        ("child-2", "Child2", "c", "2026-12-05 12:30:00+00:00", None, 2, 0),
        ("killed-1", "Killed", "k", "2026-12-05 13:00:00+00:00", "", 0, 1),
        ("top-2", "Top 2", "p2", "2026-12-05 11:00:00+00:00", None, None, None),
    ]
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"CREATE TABLE conversation_summaries ({cols})")
        for cid, title, preview, mod, parent, depth, killed in rows:
            conn.execute(
                "INSERT INTO conversation_summaries (conversation_id, title, preview, last_modified_time, "
                "workspace_uris, parent_conversation_id, nesting_depth, killed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, title, preview, mod, uris, parent, depth, killed),
            )
    conn.close()


def test_live_schema_filters_subagents_and_killed(tmp_path) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    ws_dir = tmp_path / "proj"
    ws_dir.mkdir()
    _init_live_schema_db(str(db_file), ws_dir.as_uri())
    chats = project_conversations(str(ws_dir), str(db_file), limit=5)
    assert [c["conversation_id"] for c in chats] == ["top-2", "top-1"]
    projects = recent_projects(str(db_file))
    assert len(projects) == 1
    # Newest *top-level* row wins, not the newer killed/child rows.
    assert projects[0]["last_modified_time"].startswith("2026-12-05 11:00")


def test_numeric_last_modified_time_does_not_abort(tmp_path) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, preview TEXT, title TEXT, "
                     "workspace_uris TEXT, last_modified_time)")
        conn.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)", [
            ("n-1", "a", "A", json.dumps(["file:///E:/Proj"]), 1733390000),
            ("n-2", "b", "B", json.dumps(["file:///E:/Proj"]), "2026-12-05T10:00:00Z"),
            ("n-3", "c", "C", json.dumps(["file:///E:/Proj"]), None),
        ])
    conn.close()
    assert len(project_conversations("E:/Proj", str(db_file))) == 3
    assert len(recent_projects(str(db_file))) == 1


def test_unsafe_conversation_ids_not_offered(tmp_path) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    with sqlite3.connect(db_file) as conn:
        conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                     ("--settings=evil", "x", "x", json.dumps(["file:///e%3A/Projects/LinkedTrack"]), "2026-08-21T10:00:00Z"))
    conn.close()
    ids = [c["conversation_id"] for c in project_conversations("E:/Projects/LinkedTrack", str(db_file))]
    assert "--settings=evil" not in ids and ids == ["cid-2", "cid-1"]

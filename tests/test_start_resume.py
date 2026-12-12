"""Tests for the start menu's Resume flow: project → session list → pick."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.core import commands
from src.core.commands import handle_callback
from src.core.options import dir_hash
from src.core.state import NO_AGENT, AgentSettings, ChatState
from src.core.strings import t
from tests.test_start_menu import _MENU, _buttons, _cfg, _cq, _fresh, _install, _proj, chats_root  # noqa: F401


def _iso(hours_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def _sess(cid: str, title: str, when: str) -> dict:
    return {"conversation_id": cid, "title": title, "preview": "", "snippet": f"[x] {title}",
            "last_modified_time": when, "workspace_uris": []}


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    p = tmp_path / "myproj"
    p.mkdir()
    return p


def _rp(path: Path) -> str:
    return f"S:rp:{dir_hash(str(path))}"


def _rs(path: Path, agent: str, cid: str) -> str:
    return f"S:rs:{dir_hash(str(path))}:{agent}:{cid}"


# ── Resume project picker ──

async def test_resume_picker_lists_projects_with_rp_buttons(chats_root: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    _install(agy_projects=[_proj(a)], claude_projects=[_proj(b)])
    reply = await handle_callback(_cq("S:resume"), _fresh(chats_root), _cfg(chats_root))
    assert reply.text == t("start_resume_project_picker")
    assert _buttons(reply) == [_rp(a), _rp(b), "S:menu"]


async def test_resume_picker_pages(chats_root: Path, tmp_path: Path) -> None:
    paths = [tmp_path / f"p{i:02}" for i in range(12)]
    _install(agy_projects=[_proj(p) for p in paths])
    first = await handle_callback(_cq("S:resume"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(first) == [_rp(p) for p in paths[:10]] + ["S:menu", "S:resume:10"]
    second = await handle_callback(_cq("S:resume:10"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(second) == [_rp(p) for p in paths[10:]] + ["S:menu", "S:resume:0"]


async def test_resume_picker_without_projects(chats_root: Path) -> None:
    _install()
    reply = await handle_callback(_cq("S:resume"), _fresh(chats_root), _cfg(chats_root))
    assert reply.text == t("start_no_projects")
    assert _buttons(reply) == ["S:menu"]


# ── Session list ──

async def test_session_list_merges_agents_newest_first(chats_root: Path, proj: Path) -> None:
    agy = [_sess(f"agy-{i}", f"agy chat {i}", _iso(2 * i + 1)) for i in range(6)]  # 1h, 3h, ... 11h
    claude = [_sess(f"cl-{i}", f"claude chat {i}", _iso(2 * i)) for i in range(6)]  # 0h, 2h, ... 10h
    _install(agy_projects=[_proj(proj)], agy_sessions=agy, claude_sessions=claude)
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    lines = reply.text.split("\n")
    assert lines[0] == t("start_resume_sessions_title", project="myproj")
    assert lines[1] == ""
    assert len(lines) == 12  # header, blank, 10 sessions
    assert lines[2].startswith("1. Claude · `claude chat 0` · ")
    assert lines[3] == "2. Antigravity · `agy chat 0` · " + t("launcher_ago", age="1h")
    assert lines[4] == "3. Claude · `claude chat 1` · " + t("launcher_ago", age="2h")
    assert lines[11].startswith("10. Antigravity · `agy chat 4` · ")
    labels = [[b["text"] for b in row] for row in reply.keyboard]
    assert labels[:2] == [["1", "2", "3", "4", "5"], ["6", "7", "8", "9", "10"]]
    assert reply.keyboard[0][0]["callback_data"] == _rs(proj, "claude", "cl-0")
    assert reply.keyboard[0][1]["callback_data"] == _rs(proj, "agy", "agy-0")
    assert [b["callback_data"] for b in reply.keyboard[2]] == ["S:resume", "S:menu"]
    assert len(reply.keyboard) == 3


async def test_session_list_asks_each_agent_for_ten(chats_root: Path, proj: Path) -> None:
    from src.agents import registry

    _install(agy_projects=[_proj(proj)])
    await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    assert registry.get("agy").limits == [10]
    assert registry.get("claude").limits == [10]


async def test_session_list_clips_long_titles_and_skips_bad_times(chats_root: Path, proj: Path) -> None:
    _install(agy_projects=[_proj(proj)], agy_sessions=[_sess("a1", "x" * 80 + "`", "not a time")])
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    line = reply.text.split("\n")[2]
    assert line.startswith("1. Antigravity · `" + "x" * 49)
    assert line.endswith("…`")
    assert " ago" not in line


async def test_session_list_falls_back_to_snippet(chats_root: Path, proj: Path) -> None:
    s = _sess("a1", "", _iso(1)) | {"snippet": "[12.12 10:00] hello"}
    _install(agy_projects=[_proj(proj)], agy_sessions=[s])
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    assert "`[12.12 10:00] hello`" in reply.text


async def test_session_list_empty_project(chats_root: Path, proj: Path) -> None:
    _install(agy_projects=[_proj(proj)])
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    assert t("start_resume_none") in reply.text
    assert _buttons(reply) == ["S:resume", "S:menu"]


async def test_one_agent_failing_keeps_the_others(chats_root: Path, proj: Path) -> None:
    _install(agy_projects=[_proj(proj)], agy_sessions=[_sess("a1", "kept", _iso(1))], claude_fail=True)
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    assert "1. Antigravity · `kept`" in reply.text


async def test_unavailable_agent_is_not_asked(chats_root: Path, proj: Path) -> None:
    _install(agy_projects=[_proj(proj)], claude_ok=False, claude_sessions=[_sess("c1", "hidden", _iso(1))])
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    assert "hidden" not in reply.text


async def test_session_list_unknown_project(chats_root: Path) -> None:
    _install()
    reply = await handle_callback(_cq("S:rp:deadbeef"), _fresh(chats_root), _cfg(chats_root))
    assert reply.toast == t("toast_unknown_choice")
    assert _buttons(reply) == _MENU


async def test_session_list_missing_folder(chats_root: Path, tmp_path: Path) -> None:
    gone = tmp_path / "gone"
    _install(agy_projects=[_proj(gone)])
    reply = await handle_callback(_cq(_rp(gone)), _fresh(chats_root), _cfg(chats_root))
    assert reply.toast == t("toast_project_missing")


# ── Picking a session ──

async def test_pick_switches_agent_and_resumes(chats_root: Path, proj: Path) -> None:
    _install(agy_projects=[_proj(proj)], claude_sessions=[_sess("cl-1", "c", _iso(1))])
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq(_rs(proj, "claude", "cl-1")), cs, _cfg(chats_root))
    assert cs.agent == "claude"
    assert cs.chat_dir == str(proj)
    assert cs.conversation_id == "cl-1" and cs.has_session
    assert "nav:model" in _buttons(reply)
    assert reply.toast == t("toast_dialog_selected")


async def test_pick_from_other_agent_switches(chats_root: Path, proj: Path) -> None:
    _install(agy_projects=[_proj(proj)])
    cs = ChatState(chat_dir=str(chats_root / "42"), agent="agy",
                   agents={"agy": AgentSettings(conversation_id="old-agy", has_session=True)})
    await handle_callback(_cq(_rs(proj, "claude", "cl-1")), cs, _cfg(chats_root))
    assert cs.agent == "claude"
    assert cs.conversation_id == "cl-1" and cs.has_session
    assert cs.agents["agy"].conversation_id == "old-agy"  # switching back resumes it


async def test_pick_with_same_agent_keeps_agent(chats_root: Path, proj: Path) -> None:
    from src.agents import registry

    _install(agy_projects=[_proj(proj)])
    cs = ChatState(chat_dir=str(chats_root / "42"), agent="agy",
                   agents={"agy": AgentSettings(conversation_id="old", has_session=True)})
    reply = await handle_callback(_cq(_rs(proj, "agy", "new-1")), cs, _cfg(chats_root))
    assert cs.agent == "agy"
    assert cs.chat_dir == str(proj)
    assert cs.conversation_id == "new-1" and cs.has_session
    assert registry.get("agy").released == ["old"]
    assert reply.toast == t("toast_dialog_selected")


@pytest.mark.parametrize("agent,cid", [("bogus", "abc"), ("agy", "-bad"), ("agy", "a b")])
async def test_pick_with_bad_agent_or_cid_is_refused(chats_root: Path, proj: Path, agent: str, cid: str) -> None:
    _install(agy_projects=[_proj(proj)])
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq(_rs(proj, agent, cid)), cs, _cfg(chats_root))
    assert reply.toast == t("toast_unknown_choice")
    assert cs.agent == NO_AGENT and cs.chat_dir == str(chats_root / "42")


async def test_pick_in_unknown_project_is_refused(chats_root: Path, tmp_path: Path) -> None:
    _install()
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq(_rs(tmp_path / "nope", "agy", "a1")), cs, _cfg(chats_root))
    assert reply.toast == t("toast_unknown_choice")
    assert cs.agent == NO_AGENT


async def test_pick_while_busy_is_refused(chats_root: Path, proj: Path, monkeypatch) -> None:
    monkeypatch.setattr("src.core.turn.is_turn_active", lambda chat_id: True)
    _install(agy_projects=[_proj(proj)])
    cs = ChatState(chat_dir=str(chats_root / "42"), agent="agy",
                   agents={"agy": AgentSettings(conversation_id="old", has_session=True)})
    reply = await handle_callback(_cq(_rs(proj, "claude", "cl-1")), cs, _cfg(chats_root))
    assert reply.toast == t("toast_idle_busy")
    assert cs.agent == "agy" and cs.conversation_id == "old"
    assert cs.chat_dir == str(chats_root / "42")


async def test_long_cid_uses_hash_callback_even_after_restart(chats_root: Path, proj: Path) -> None:
    long_cid = "c" * 60
    _install(agy_projects=[_proj(proj)], claude_sessions=[_sess(long_cid, "long", _iso(1))])
    listing = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    data = listing.keyboard[0][0]["callback_data"]
    assert data.startswith("S:rsh:") and len(data.encode()) <= 64

    cs = _fresh(chats_root)
    await handle_callback(_cq(data), cs, _cfg(chats_root))
    assert cs.agent == "claude" and cs.conversation_id == long_cid

    commands._CONV_HASHES.clear()
    cs = _fresh(chats_root)
    await handle_callback(_cq(data), cs, _cfg(chats_root))
    assert cs.agent == "claude" and cs.conversation_id == long_cid


async def test_unresolvable_hash_is_refused(chats_root: Path, proj: Path) -> None:
    _install(agy_projects=[_proj(proj)])
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq(f"S:rsh:{dir_hash(str(proj))}:claude:{'0' * 16}"), cs, _cfg(chats_root))
    assert reply.toast == t("toast_unknown_choice")
    assert cs.agent == NO_AGENT


async def test_session_named_after_folder_uses_transcript_title(chats_root: Path, proj: Path, monkeypatch) -> None:
    titles = {"c1": "Add a tree command"}
    monkeypatch.setattr("src.agents.claude.transcripts.session_title", lambda cid: titles.get(cid))
    _install(claude_projects=[_proj(proj)],
             claude_sessions=[_sess("c1", "myproj", _iso(1)), _sess("c2", "Own title", _iso(2))])
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    assert "`Add a tree command`" in reply.text
    assert "`Own title`" in reply.text
    assert "`myproj`" not in reply.text.split("\n", 1)[1]


async def test_failing_transcript_title_keeps_listed_title(chats_root: Path, proj: Path, monkeypatch) -> None:
    def boom(cid: str) -> str:
        raise OSError("locked")
    monkeypatch.setattr("src.agents.claude.transcripts.session_title", boom)
    _install(claude_projects=[_proj(proj)], claude_sessions=[_sess("c1", "myproj", _iso(1))])
    reply = await handle_callback(_cq(_rp(proj)), _fresh(chats_root), _cfg(chats_root))
    assert "`myproj`" in reply.text.split("\n", 1)[1]

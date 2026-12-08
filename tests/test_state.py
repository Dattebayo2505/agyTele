"""Tests for src.core.state — atomic JSON state file."""
from __future__ import annotations

import json
import os
from pathlib import Path

from src.core.state import AgentSettings, ChatState, State, load_state, save_state


def test_load_missing_file_returns_zero_state(tmp_path: Path) -> None:
    s = load_state(tmp_path / "state.json", tmp_path / "chats")
    assert s.last_update_id == 0
    assert s.chats == {}


def test_save_then_load_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "123")
    cs = ChatState(chat_dir=chat_dir, has_session=True, model="gemini-2.5-pro", mode="plan", turn_count=5)
    original = State(last_update_id=42, chats={123: cs})
    save_state(p, original)

    loaded = load_state(p, tmp_path / "chats")
    assert loaded.last_update_id == 42
    assert loaded.chats[123].chat_dir == chat_dir
    assert loaded.chats[123].has_session is True
    assert loaded.chats[123].model == "gemini-2.5-pro"
    assert loaded.chats[123].mode == "plan"
    assert loaded.chats[123].turn_count == 5


def test_save_creates_parent_dir(tmp_path: Path) -> None:
    p = tmp_path / "nested" / "dirs" / "state.json"
    save_state(p, State(last_update_id=1, chats={}))
    assert p.exists()


def test_save_is_atomic_no_tmp_left_behind(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    save_state(p, State(last_update_id=1, chats={}))
    siblings = list(p.parent.iterdir())
    assert siblings == [p], f"unexpected files: {siblings}"


def test_corrupt_state_file_returns_zero_state(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    p.write_text("{ not json")
    s = load_state(p, tmp_path / "chats")
    assert s.last_update_id == 0
    assert s.chats == {}


def test_chat_keys_round_trip_as_int(tmp_path: Path) -> None:
    """JSON object keys are strings; loader must coerce back to int."""
    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "123")
    save_state(p, State(last_update_id=5, chats={123: ChatState(chat_dir=chat_dir)}))
    loaded = load_state(p, tmp_path / "chats")
    assert all(isinstance(k, int) for k in loaded.chats)


def test_load_state_drops_malformed_chat_dirs(tmp_path: Path) -> None:
    """A tampered state.json with chat_dir outside chats_root should be dropped."""
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 5,
            "chats": {
                "123": {"chat_dir": str(Path("/tmp/evil")), "has_session": False},
                "456": {"chat_dir": "not-absolute", "has_session": False},
                "789": {"chat_dir": str(tmp_path / "chats" / "789"), "has_session": True},
            },
        }),
        encoding="utf-8",
    )
    state = load_state(p, tmp_path / "chats")
    assert state.last_update_id == 5
    assert state.chats.keys() == {789}


def test_load_state_drops_invalid_model_or_mode(tmp_path: Path) -> None:
    chat_dir = tmp_path / "chats" / "123"
    chat_dir.mkdir(parents=True)
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 1,
            "chats": {
                "123": {"chat_dir": str(chat_dir), "model": "--evil", "mode": "bad"},
            },
        }),
        encoding="utf-8",
    )
    state = load_state(p, tmp_path / "chats")
    assert state.chats[123].model == ""
    assert state.chats[123].mode == ""


def test_load_state_keeps_photo_enabled(tmp_path: Path) -> None:
    chat_dir = tmp_path / "chats" / "123"
    chat_dir.mkdir(parents=True)
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 1,
            "chats": {
                "123": {"chat_dir": str(chat_dir), "photo_enabled": False},
            },
        }),
        encoding="utf-8",
    )
    state = load_state(p, tmp_path / "chats")
    assert state.chats[123].photo_enabled is False


def test_load_state_accepts_case_and_separator_variants(tmp_path: Path) -> None:
    """A chats_root spelled with different case must not drop valid chats.

    On Windows the same directory can be written C:\\Users\\... or
    c:\\users\\..., and a naive relative_to comparison rejects the second.
    """
    chats_root = tmp_path / "chats"
    (chats_root / "123").mkdir(parents=True)
    variant = (
        str(chats_root / "123").upper()
        if os.name == "nt"
        else str(chats_root / "123")
    )
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 1,
            "chats": {"123": {"chat_dir": variant, "has_session": True}},
        }),
        encoding="utf-8",
    )
    state = load_state(p, chats_root)
    assert state.chats.keys() == {123}


def test_save_state_retries_when_replace_is_blocked(tmp_path: Path, monkeypatch) -> None:
    """Windows AV/indexer can hold state.json briefly; one lock must not
    lose the write. Reproduced ~50% of runs in test_daemon.py before the
    retry existed, so this is a production bug, not a test artifact."""
    p = tmp_path / "state.json"
    save_state(p, State(last_update_id=1, chats={}))

    calls = {"n": 0}
    real_replace = os.replace

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    save_state(p, State(last_update_id=7, chats={}))
    assert calls["n"] >= 2
    assert load_state(p, tmp_path / "chats").last_update_id == 7


def test_load_state_accepts_existing_project_dir(tmp_path: Path) -> None:
    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({
            "last_update_id": 5,
            "chats": {
                "123": {"chat_dir": str(project_dir), "has_session": True},
            },
        }),
        encoding="utf-8",
    )
    state = load_state(p, tmp_path / "chats")
    assert state.chats.keys() == {123}
    assert state.chats[123].chat_dir == str(project_dir)


def test_save_state_concurrent_saves(tmp_path: Path) -> None:
    import concurrent.futures

    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "123")

    def worker(i: int) -> None:
        st = State(last_update_id=i, chats={123: ChatState(chat_dir=chat_dir, turn_count=i)})
        save_state(p, st)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(worker, i) for i in range(20)]
        for f in futures:
            f.result()

    loaded = load_state(p, tmp_path / "chats")
    assert loaded.last_update_id in range(20)
    assert loaded.chats[123].turn_count == loaded.last_update_id
    # Ensure no leftover temporary files
    siblings = list(p.parent.iterdir())
    assert siblings == [p]


async def test_async_save_state_roundtrip(tmp_path: Path) -> None:
    from src.core.state import async_save_state

    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "456")
    st = State(last_update_id=99, chats={456: ChatState(chat_dir=chat_dir, model="claude-3-5")})
    await async_save_state(p, st)

    loaded = load_state(p, tmp_path / "chats")
    assert loaded.last_update_id == 99
    assert loaded.chats[456].model == "claude-3-5"




def _write_state(p: Path, payload: object) -> None:
    p.write_text(json.dumps(payload), encoding="utf-8")


def test_load_state_rejects_relative_and_nested_chat_dirs(tmp_path: Path, monkeypatch) -> None:
    chats_root = tmp_path / "chats"
    (chats_root / "sub" / "123").mkdir(parents=True)
    monkeypatch.chdir(chats_root)
    p = tmp_path / "state.json"
    _write_state(p, {"chats": {
        "1": {"chat_dir": "123"},  # relative, would resolve under chats_root via CWD
        "2": {"chat_dir": str(chats_root / "sub" / "x")},  # nested, non-existent
        "3": {"chat_dir": str(chats_root / ".." / "chats" / "456")},
    }})
    state = load_state(p, chats_root)
    assert set(state.chats) == {3}
    assert state.chats[3].chat_dir == str((chats_root / "456").resolve())


def test_load_state_rejects_filesystem_root(tmp_path: Path) -> None:
    root = Path(tmp_path.anchor)
    p = tmp_path / "state.json"
    _write_state(p, {"chats": {"1": {"chat_dir": str(root)}}})
    assert load_state(p, tmp_path / "chats").chats == {}


def test_load_state_rejects_argv_flag_injection(tmp_path: Path) -> None:
    chat_dir = tmp_path / "chats" / "123"
    p = tmp_path / "state.json"
    _write_state(p, {"chats": {"123": {
        "chat_dir": str(chat_dir),
        "effort": "--dangerously-skip-permissions",
        "print_timeout": "-1",
        "conversation_id": "--settings=evil",
        "mode": "--yolo",
    }}})
    cs = load_state(p, tmp_path / "chats").chats[123]
    assert (cs.effort, cs.print_timeout, cs.conversation_id, cs.mode) == ("", "", "", "")


def test_load_state_keeps_valid_argv_fields(tmp_path: Path) -> None:
    chat_dir = tmp_path / "chats" / "123"
    p = tmp_path / "state.json"
    _write_state(p, {"chats": {"123": {
        "chat_dir": str(chat_dir), "effort": "xhigh", "print_timeout": "100",
        "conversation_id": "0b7e2c3a-1111-4c2d-9e8f-123456789abc", "mode": "accept-edits",
    }}})
    cs = load_state(p, tmp_path / "chats").chats[123]
    assert cs.effort == "xhigh"
    assert cs.print_timeout == "100"
    assert cs.conversation_id == "0b7e2c3a-1111-4c2d-9e8f-123456789abc"
    assert cs.mode == "accept-edits"


def test_load_state_maps_legacy_code_mode_to_auto(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    _write_state(p, {"chats": {"123": {"chat_dir": str(tmp_path / "chats" / "123"), "mode": "code"}}})
    assert load_state(p, tmp_path / "chats").chats[123].mode == "auto"


def test_load_state_string_false_has_session_is_false(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    _write_state(p, {"chats": {"123": {"chat_dir": str(tmp_path / "chats" / "123"), "has_session": "false"}}})
    assert load_state(p, tmp_path / "chats").chats[123].has_session is False


def test_load_state_bad_last_update_id(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    for bad in (True, None, "bad", -5, 1.5):
        _write_state(p, {"last_update_id": bad, "chats": {}})
        assert load_state(p, tmp_path / "chats").last_update_id == 0


def test_load_state_non_dict_root_and_chats(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    for payload in ([], None, "x", 3):
        _write_state(p, payload)
        assert load_state(p, tmp_path / "chats").chats == {}
    _write_state(p, {"last_update_id": 3, "chats": []})
    s = load_state(p, tmp_path / "chats")
    assert s.last_update_id == 3 and s.chats == {}


def test_load_state_bad_utf8(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    p.write_bytes(b'{"last_update_id": 1, "x": "\xff\xfe"}')
    s = load_state(p, tmp_path / "chats")
    assert s.last_update_id == 0 and s.chats == {}


def test_load_state_caps_projects(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    projects = [{"id": f"cid-{i}", "snippet": "s"} for i in range(500)] + [{"id": "-bad", "snippet": "x"}]
    _write_state(p, {"chats": {"123": {"chat_dir": str(tmp_path / "chats" / "123"), "projects": projects}}})
    cs = load_state(p, tmp_path / "chats").chats[123]
    assert 0 < len(cs.projects) <= 50
    assert all(not pr["id"].startswith("-") for pr in cs.projects)


async def test_async_save_state_concurrent_mutation_latest_wins(tmp_path: Path) -> None:
    import asyncio
    from src.core.state import async_save_state

    p = tmp_path / "state.json"
    root = tmp_path / "chats"
    st = State(last_update_id=0, chats={})

    async def mutate_and_save(i: int) -> None:
        st.chats[i] = ChatState(chat_dir=str(root / str(i)), turn_count=i)
        st.last_update_id = i
        await async_save_state(p, st)
        # Mutating right after scheduling must not break an in-flight write.
        st.chats.pop(i - 1, None) if i % 3 == 0 else None

    await asyncio.gather(*(mutate_and_save(i) for i in range(1, 41)))
    st.last_update_id = 999
    await async_save_state(p, st)
    loaded = load_state(p, root)
    assert loaded.last_update_id == 999
    assert set(loaded.chats) == set(st.chats)
    assert list(p.parent.iterdir()) == [p]


def test_legacy_flat_state_loads_into_agy_settings(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "123")
    p.write_text(json.dumps({"last_update_id": 1, "chats": {"123": {
        "chat_dir": chat_dir, "model": "gemini-x", "effort": "high",
        "conversation_id": "c1", "has_session": True,
    }}}))
    cs = load_state(p, tmp_path / "chats").chats[123]
    assert cs.agent == "agy"
    assert cs.agents["agy"].model == "gemini-x"
    assert cs.model == "gemini-x" and cs.effort == "high" and cs.conversation_id == "c1"
    assert cs.has_session is True


def test_per_agent_settings_round_trip(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "123")
    cs = ChatState(chat_dir=chat_dir, agent="claude", agents={
        "agy": AgentSettings(model="g"),
        "claude": AgentSettings(model="opus", conversation_id="u1"),
    })
    save_state(p, State(last_update_id=3, chats={123: cs}))
    loaded = load_state(p, tmp_path / "chats").chats[123]
    assert loaded == cs
    saved = json.loads(p.read_text())["chats"]["123"]
    assert "model" not in saved and saved["agent"] == "claude"


def test_properties_follow_active_agent() -> None:
    cs = ChatState("d")
    cs.model = "a"
    cs.agent = "claude"
    assert cs.model == ""
    cs.model = "b"
    cs.agent = "agy"
    assert cs.model == "a"


def test_unknown_agent_in_state_loads_as_agy(tmp_path: Path) -> None:
    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "123")
    p.write_text(json.dumps({"chats": {"123": {
        "chat_dir": chat_dir, "agent": "gpt", "agents": {"agy": {"model": "m1"}, "gpt": {"model": "x"}},
    }}}))
    cs = load_state(p, tmp_path / "chats").chats[123]
    assert cs.agent == "agy" and cs.model == "m1"
    assert set(cs.agents) == {"agy"}


def test_unchosen_agent_round_trips(tmp_path: Path) -> None:
    from src.core.state import NO_AGENT

    p = tmp_path / "state.json"
    chat_dir = str(tmp_path / "chats" / "123")
    save_state(p, State(chats={123: ChatState(chat_dir=chat_dir, agent=NO_AGENT)}))
    assert load_state(p, tmp_path / "chats").chats[123].agent == NO_AGENT


def test_unchosen_agent_stores_no_settings() -> None:
    from src.core.state import NO_AGENT

    cs = ChatState("d", agent=NO_AGENT)
    cs.model = "x"
    assert cs.model == "" and cs.agents == {}


def test_fresh_start_reset_clears_agent_project_and_sessions(tmp_path: Path) -> None:
    from src.core.state import NO_AGENT, has_project, reset_for_fresh_start

    root = tmp_path / "chats"
    proj = tmp_path / "proj"
    proj.mkdir()
    cs = ChatState(chat_dir=str(proj), agent="claude", mode="plan", agents={
        "agy": AgentSettings(model="g", conversation_id="a1", has_session=True),
        "claude": AgentSettings(effort="high", conversation_id="c1", has_session=True),
    })
    state = State(chats={-100: cs})
    assert has_project(cs, root)
    reset_for_fresh_start(state, root, [42])
    assert set(state.chats) == {-100, 42}
    for chat_id, chat in state.chats.items():
        assert chat.agent == NO_AGENT
        assert chat.chat_dir == str(root / str(chat_id))
        assert not has_project(chat, root)
    assert cs.mode == "plan"
    assert cs.agents["agy"].model == "g" and cs.agents["claude"].effort == "high"
    assert all(s.conversation_id == "" and not s.has_session for s in cs.agents.values())


def test_resolve_chats_root_uses_config(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from src.core.state import DEFAULT_CHATS_ROOT, resolve_chats_root

    assert resolve_chats_root(SimpleNamespace(agy=SimpleNamespace(chats_root=""))) == DEFAULT_CHATS_ROOT
    cfg = SimpleNamespace(agy=SimpleNamespace(chats_root=str(tmp_path)))
    assert resolve_chats_root(cfg) == tmp_path

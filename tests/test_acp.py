"""ACP backend: client, turn runner, permissions and backend switch.

Most tests drive the real AcpClient against tests/fake_acp_agent.py, a small
subprocess speaking the same newline-delimited JSON-RPC as `agy acp`.
"""
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from src.acp import client as acp_client, permissions as acp_permissions
from src.acp.client import AcpClient, AcpError, AcpStartError, SessionRecord, session_record_from
from src.acp.turn import REPLY_SEPARATOR, join_replies, map_usage, run_acp_turn
from src.agents.agy.acp import (
    UnknownModelError,
    is_subagent_call,
    plan_model,
    run_agy_acp,
    translate_update,
)
from src.agents.base import TurnResult
from src.core.commands import handle_callback
from src.core.config import AgyConfig, Config, ConfigError, TelegramConfig, load_config
from src.core.state import ChatState
from src.core.telegram import CallbackQuery
from src.agents.agy.agent import AgyAgent
from src.agents.agy.errors import (
    _is_conversation_not_found,
    _is_invalid_model,
    _is_retryable_failure,
)
from src.core.turn import (
    StatusUpdater,
    _run_with_retry,
    execute_turn,
)

FAKE_AGENT = str(Path(__file__).with_name("fake_acp_agent.py"))
FIXTURES = Path(__file__).parent / "fixtures"
CLAUDE = json.loads((FIXTURES / "claude_acp_frames.json").read_text(encoding="utf-8"))["frames"]


@pytest.fixture(autouse=True)
def _no_real_agy_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_usage(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr("src.agents.agy.usage.fetch_usage", fake_fetch_usage)


@pytest.fixture
def method_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "methods.log"
    monkeypatch.setenv("FAKE_ACP_LOG", str(path))
    return path


@pytest.fixture
async def client(tmp_path: Path, method_log: Path):
    c = AcpClient(sys.executable, args=(FAKE_AGENT,), cwd=str(tmp_path), request_timeout=10.0)
    await c.start()
    yield c
    await c.close()
    acp_client.set_active_client(None)


def _methods(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").split() if path.exists() else []


async def _run(client: AcpClient, prompt: str, chat_dir: str, **kw: Any) -> tuple[TurnResult, list[dict]]:
    events: list[dict] = []

    async def on_event(ev: dict) -> None:
        events.append(ev)

    kw.setdefault("has_session", False)
    kw.setdefault("model", "")
    kw.setdefault("mode", "auto")
    result = await run_agy_acp(client, prompt, chat_dir=chat_dir, on_event=on_event, **kw)
    return result, events


# ── Handshake and streaming ────────────────────────────────────────────


async def test_handshake_reports_agent(client: AcpClient) -> None:
    assert client.alive
    assert client.agent_info["name"] == "Fake ACP"
    assert client.generation == 1


async def test_prompt_streams_text_and_maps_usage(client: AcpClient, tmp_path: Path) -> None:
    result, events = await _run(client, "hello", str(tmp_path))
    assert result.exit_code == 0
    assert result.text == "Hello world"
    assert result.usage == {
        "input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 50,
        "cache_write_tokens": 0, "thinking_tokens": 5, "total_tokens": 175,
    }
    assert events[0]["event"] == "init" and events[0]["conversation_id"]
    deltas = [e["step_update"]["text_delta"] for e in events if e["event"] == "step_update"]
    assert deltas == ["Hello ", "world"]
    assert events[-1]["event"] == "result"
    assert events[-1]["result"]["conversation_id"] == events[0]["conversation_id"]


async def test_tool_events_become_active_then_done(client: AcpClient, tmp_path: Path) -> None:
    result, events = await _run(client, "tool", str(tmp_path))
    steps = [e["step_update"] for e in events if e["event"] == "step_update"]
    tool_steps = [(s["state"], s["tool_name"]) for s in steps if s["step_type"] == "tool"]
    assert tool_steps == [("ACTIVE", "run_command"), ("DONE", "run_command")]
    assert steps[0]["tool_info"]["parameters"]["CommandLine"] == "echo hi"
    assert steps[0]["subagent"] is False
    assert result.text == "tool done"


async def test_subagent_tool_call_is_flagged(client: AcpClient, tmp_path: Path) -> None:
    _, events = await _run(client, "subagent", str(tmp_path))
    steps = [e["step_update"] for e in events if e["event"] == "step_update"]
    spawn = [(s["step_type"], s["state"]) for s in steps if s.get("tool_name") == "invoke_subagent"]
    assert spawn == [("subagent", "ACTIVE"), ("subagent", "DONE")]
    # The fake spawn has no Role/TypeName: the shape stays stable with empty values.
    assert steps[0]["subagent_info"] == {"subagents": [{"role": "", "type_name": ""}]}


# ── Subagents, replayed from real agy acp 1.5.25 frames ────────────────

FRAMES = json.loads(
    (Path(__file__).parent / "fixtures" / "acp_subagent_frames.json").read_text(encoding="utf-8"))


def _translate_all(frames: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out = [translate_update(f, seen) for f in frames]
    return [e["step_update"] for e in out if e is not None]


def test_subagent_pattern_matches_only_real_subagent_tools() -> None:
    def call(name: str, call_id: str = "call_1") -> dict:
        return {"sessionUpdate": "tool_call", "toolCallId": call_id, "name": name}

    assert is_subagent_call(call("invoke_subagent"))
    assert is_subagent_call(call("browser_subagent"))
    for name in ("browser_navigate", "browser_click", "list_agents", "agent_status",
                 "teamwork", "boost_mode", "run_command", "subagent_helper"):
        assert not is_subagent_call(call(name)), name
    child = "57e9bfc0-eb4a-4cc2-835f-9be96a15c6c0:call_12606997415386586530"
    assert is_subagent_call(call("ask_question", child))
    assert not is_subagent_call(call("ask_question", "call_12606997415386586530"))
    assert not is_subagent_call(call("ask_question", "not-a-uuid:call_1"))


def test_browser_subagent_keeps_tool_shape() -> None:
    steps = _translate_all([
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "name": "browser_subagent", "status": "pending"},
        {"sessionUpdate": "tool_call", "toolCallId": "c2", "name": "browser_navigate", "status": "pending"},
    ])
    assert [(s["step_type"], s["subagent"]) for s in steps] == [("tool", True), ("tool", False)]


def test_invoke_subagent_spawn_emits_print_mode_subagent_steps() -> None:
    steps = _translate_all(FRAMES["spawn_two"])
    assert not [s for s in steps if s["step_type"] == "tool"]
    spawns = [s for s in steps if s["step_type"] == "subagent"]
    assert [(s["state"], s["subagent_info"]["subagents"][0]["role"]) for s in spawns] == [
        ("ACTIVE", "File Creator A"), ("DONE", "File Creator A"),
        ("ACTIVE", "File Creator B"), ("DONE", "File Creator B"),
    ]
    assert spawns[0] == {
        "step_type": "subagent", "state": "ACTIVE", "tool_name": "invoke_subagent",
        "subagent_info": {"subagents": [{"role": "File Creator A", "type_name": "self"}]},
    }


def test_invoke_subagent_reads_args_when_raw_input_missing() -> None:
    frame = {"sessionUpdate": "tool_call", "toolCallId": "c", "name": "invoke_subagent",
             "status": "in_progress", "args": {"Role": "Researcher", "TypeName": "research"}}
    (step,) = _translate_all([frame])
    assert step["subagent_info"] == {"subagents": [{"role": "Researcher", "type_name": "research"}]}


def test_forwarded_child_question_is_subagent_activity_not_a_tool() -> None:
    steps = _translate_all(FRAMES["child_question"])
    assert not [s for s in steps if s["step_type"] == "tool"]
    (child,) = [s for s in steps if s["step_type"] == "subagent_child"]
    assert child == {
        "step_type": "subagent_child", "state": "ACTIVE", "tool_name": "ask_question",
        "subagent_id": "57e9bfc0-eb4a-4cc2-835f-9be96a15c6c0", "awaiting_user": True,
    }


def test_leftover_child_question_on_next_turn_is_never_counted() -> None:
    # The answer turn opens with the child's in_progress/completed updates, unseen by this turn.
    steps = _translate_all(FRAMES["answer_turn"])
    assert not [s for s in steps if s["step_type"] == "tool"]
    child = [s for s in steps if s["step_type"] == "subagent_child"]
    assert [(s["state"], s["awaiting_user"]) for s in child] == [("ACTIVE", False)]
    assert not [s for s in steps if s.get("state") == "DONE"]


async def test_replayed_child_question_turn_end_to_end(client: AcpClient, tmp_path: Path) -> None:
    result, events = await _run(client, "replay child_question", str(tmp_path))
    steps = [e["step_update"] for e in events if e["event"] == "step_update"]
    assert [s["step_type"] for s in steps if s["step_type"] not in ("agent_response", "thinking")] == [
        "subagent", "subagent", "subagent_child"]
    # The parent's "spawned..." note and the child's question are separate replies.
    assert result.text == (
        "I have spawned the subagent (`57e9bfc0-eb4a-4cc2-835f-9be96a15c6c0`) to ask the user"
        " the question, create `q.txt`, and report back. Waiting for its response."
        + REPLY_SEPARATOR + "Which word should go in q.txt?\n- [1] gamma\n- [2] delta"
    )
    assert events[-1]["result"]["response"] == result.text


async def test_interim_replies_are_kept_in_order(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "replay spawn_two", str(tmp_path))
    assert result.text.startswith(
        "I have spawned both subagents in parallel and am waiting for them to finish."
        "\n\nSubagent B has finished; waiting for Subagent A.\n\nBoth subagents have finished.")
    assert result.text.endswith("Created `b.txt` containing `beta`.")


def test_join_replies_separates_segments_without_stacking_newlines() -> None:
    assert join_replies([]) == ""
    assert join_replies(["Hello world"]) == "Hello world"
    assert join_replies(["", "tool done"]) == "tool done"
    assert join_replies(["before.\n", "\nafter\n", "  "]) == "before." + REPLY_SEPARATOR + "after"


# ── Stop, timeout, cancellation ────────────────────────────────────────


async def test_stop_sends_cancel_and_keeps_process(client: AcpClient, tmp_path: Path, method_log: Path) -> None:
    stop = asyncio.Event()
    events: list[dict] = []

    async def on_event(ev: dict) -> None:
        events.append(ev)
        if ev.get("event") == "step_update":
            stop.set()

    result = await run_agy_acp(client, "slow", chat_dir=str(tmp_path), has_session=False,
                               model="", mode="auto", on_event=on_event, stop_event=stop)
    assert result.exit_code == 130
    assert result.finished_reason == "interrupted"
    assert result.text.startswith("partial")
    assert "session/cancel" in _methods(method_log)
    assert client.alive
    again, _ = await _run(client, "hello", str(tmp_path))
    assert again.exit_code == 0


async def test_timeout_cancels_and_reports_print_timeout(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "slow", str(tmp_path), timeout=0.5)
    assert result.exit_code == 3
    assert result.finished_reason == "print_timeout"
    assert result.text == "partial"
    assert not _is_retryable_failure(result)


# ── Permission requests ────────────────────────────────────────────────


async def test_permission_approve_round_trip(client: AcpClient, tmp_path: Path) -> None:
    seen: list[dict] = []

    async def approve(params: dict) -> dict:
        seen.append(params)
        return {"outcome": {"outcome": "selected", "optionId": "opt-allow"}}

    result, _ = await _run(client, "permission", str(tmp_path), on_permission=approve)
    assert seen and seen[0]["toolCall"]["title"] == "Write file.txt"
    assert '"optionId": "opt-allow"' in result.text


async def test_permission_deny_round_trip(client: AcpClient, tmp_path: Path) -> None:
    async def deny(params: dict) -> dict:
        return {"outcome": {"outcome": "selected", "optionId": "opt-reject"}}

    result, _ = await _run(client, "permission", str(tmp_path), on_permission=deny)
    assert '"optionId": "opt-reject"' in result.text


async def test_permission_without_handler_is_cancelled(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "permission", str(tmp_path))
    assert '"outcome": "cancelled"' in result.text


async def test_stop_while_permission_pending_answers_cancelled(client: AcpClient, tmp_path: Path) -> None:
    stop = asyncio.Event()

    async def wait_forever(params: dict) -> dict:
        stop.set()
        await asyncio.Event().wait()
        return {}

    result = await run_agy_acp(client, "permission", chat_dir=str(tmp_path), has_session=False,
                               model="", mode="ask", stop_event=stop, on_permission=wait_forever)
    assert result.exit_code == 130
    assert client.alive


async def test_unknown_agent_request_gets_method_not_found(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "elicit", str(tmp_path))
    assert result.exit_code == 0
    assert result.text == "elicit-error: -32601"


# ── Crash, restart, start failures ─────────────────────────────────────


async def test_crash_fails_turn_retryably_then_restarts(client: AcpClient, tmp_path: Path) -> None:
    first, _ = await _run(client, "crash", str(tmp_path))
    assert first.exit_code == 1
    assert "connection lost" in first.error
    assert _is_retryable_failure(first)
    second, events = await _run(client, "hello", str(tmp_path))
    assert second.exit_code == 0
    assert client.generation == 2


async def test_session_resumes_after_restart(client: AcpClient, tmp_path: Path, method_log: Path) -> None:
    _, events = await _run(client, "hello", str(tmp_path))
    sid = events[0]["conversation_id"]
    await _run(client, "crash", str(tmp_path), has_session=True, conversation_id=sid)
    result, events = await _run(client, "hello", str(tmp_path), has_session=True, conversation_id=sid)
    assert result.exit_code == 0
    assert events[0]["conversation_id"] == sid
    assert "session/resume" in _methods(method_log)


async def test_restart_limit_raises_start_error(tmp_path: Path, method_log: Path) -> None:
    c = AcpClient(sys.executable, args=(FAKE_AGENT,), cwd=str(tmp_path), max_starts=1)
    try:
        await c.start()
        await _run(c, "crash", str(tmp_path))
        with pytest.raises(AcpStartError):
            await _run(c, "hello", str(tmp_path))
    finally:
        await c.close()


async def test_missing_binary_raises_start_error(tmp_path: Path) -> None:
    c = AcpClient(str(tmp_path / "no-such-agy"), cwd=str(tmp_path))
    with pytest.raises(AcpStartError):
        await c.start()
    await c.close()


async def test_init_failure_raises_start_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_ACP_FAIL_INIT", "1")
    c = AcpClient(sys.executable, args=(FAKE_AGENT,), cwd=str(tmp_path))
    with pytest.raises(AcpStartError):
        await c.start()
    await c.close()


async def test_prompt_rpc_error_is_reported(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "error", str(tmp_path))
    assert result.exit_code == 1
    assert "backend exploded" in result.error


# ── Sessions and settings ──────────────────────────────────────────────


async def test_unknown_conversation_is_reported_as_not_found(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "hello", str(tmp_path), has_session=True, conversation_id="missing-123")
    assert result.exit_code == 1
    assert _is_conversation_not_found(result)


async def test_load_fallback_hides_replayed_history(client: AcpClient, tmp_path: Path, method_log: Path) -> None:
    result, _ = await _run(client, "hello", str(tmp_path), has_session=True, conversation_id="loadonly-abc")
    assert result.text == "Hello world"
    assert {"session/resume", "session/load"} <= set(_methods(method_log))


async def test_has_session_without_id_continues_latest(client: AcpClient, tmp_path: Path) -> None:
    _, events = await _run(client, "hello", str(tmp_path))
    sid = events[0]["conversation_id"]
    client.sessions.clear()  # as after a bridge restart
    _, events = await _run(client, "hello", str(tmp_path), has_session=True, conversation_id="")
    assert events[0]["conversation_id"] == sid


async def test_settings_applied_only_when_changed(client: AcpClient, tmp_path: Path, method_log: Path) -> None:
    _, events = await _run(client, "hello", str(tmp_path), model="fake-model-low", mode="plan")
    sid = events[0]["conversation_id"]
    result, _ = await _run(client, "settings", str(tmp_path), has_session=True, conversation_id=sid,
                           model="fake-model-low", mode="plan")
    assert result.text == "model=fake-model-low mode=plan thought=low"
    methods = _methods(method_log)
    assert methods.count("session/set_model") == 1
    assert methods.count("session/set_mode") == 1


async def test_effort_selects_suffixed_model(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "settings", str(tmp_path), model="fake-model-high", effort="xhigh")
    assert result.text.startswith("model=fake-model-xhigh ")


async def test_effort_without_model_uses_default_family(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "settings", str(tmp_path), effort="low")
    assert result.text.startswith("model=fake-model-low ")


async def test_ask_mode_maps_to_acp_default(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "settings", str(tmp_path), mode="auto")
    assert "mode=auto" in result.text
    result, _ = await _run(client, "settings", str(tmp_path), mode="ask")
    assert "mode=default" in result.text


async def test_unknown_model_is_invalid_model_error(client: AcpClient, tmp_path: Path) -> None:
    result, _ = await _run(client, "hello", str(tmp_path), model="nope-9")
    assert result.exit_code == 1
    assert _is_invalid_model(result)


def _rec(**kw: Any) -> SessionRecord:
    base = dict(session_id="s", cwd="/", generation=1,
                available_models=["g-high", "g-low", "g-xhigh", "plain"],
                default_model="g-high", current_model="g-high", thought_levels=["low", "high"])
    base.update(kw)
    return SessionRecord(**base)


def test_plan_model_rules() -> None:
    assert plan_model("", "", _rec()) == ("g-high", "")
    assert plan_model("", "low", _rec()) == ("g-low", "")
    assert plan_model("g-high", "xhigh", _rec()) == ("g-xhigh", "")
    assert plan_model("g", "", _rec()) == ("g-high", "")
    assert plan_model("plain", "low", _rec()) == ("plain", "low")
    assert plan_model("anything", "low", _rec(available_models=[])) == ("anything", "low")
    with pytest.raises(UnknownModelError):
        plan_model("missing", "", _rec())


def test_print_mode_ask_drops_permission_bypass() -> None:
    from src.agents.agy.print_runner import _build_args
    args = _build_args(agy_path="agy", prompt="p", has_session=False, model="", mode="ask",
                       print_timeout="15m")
    assert args[args.index("--mode") + 1] == "auto"
    assert "--dangerously-skip-permissions" not in args
    auto = _build_args(agy_path="agy", prompt="p", has_session=False, model="", mode="auto",
                       print_timeout="15m")
    assert "--dangerously-skip-permissions" in auto


def test_map_usage_ignores_junk() -> None:
    assert map_usage(None) is None
    assert map_usage({"inputTokens": True, "outputTokens": "x"}) is None
    assert map_usage({"inputTokens": 3.0}) == {"input_tokens": 3}


def test_translate_ignores_progress_for_known_calls() -> None:
    seen: set[str] = set()
    start = {"sessionUpdate": "tool_call", "toolCallId": "c", "name": "x", "status": "pending"}
    assert translate_update(start, seen)["step_update"]["state"] == "ACTIVE"
    progress = {"sessionUpdate": "tool_call_update", "toolCallId": "c", "status": "in_progress"}
    assert translate_update(progress, seen) is None
    assert translate_update({"sessionUpdate": "usage_update", "used": 1}, seen) is None
    thought = {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "hm"}}
    assert translate_update(thought, seen)["step_update"]["step_type"] == "thinking"


# ── Telegram approval buttons ──────────────────────────────────────────


class _TG:
    def __init__(self, fail_send: bool = False) -> None:
        self.edits: list[tuple[str, Any]] = []
        self.sent: list[tuple[str, Any]] = []
        self.sent_kw: list[dict[str, Any]] = []
        self.edit_ids: list[int] = []
        self.fail_send = fail_send
        self._next_id = 7

    async def send_message(self, chat_id: int, text: str, **kw: Any) -> int:
        if self.fail_send:
            raise RuntimeError("sendMessage failed")
        self.sent.append((text, kw.get("keyboard")))
        self.sent_kw.append(kw)
        mid, self._next_id = self._next_id, self._next_id + 1
        return mid

    async def edit_message_text(self, chat_id: int, message_id: int, text: str, **kw: Any) -> None:
        self.edits.append((text, kw.get("keyboard")))
        self.edit_ids.append(message_id)

    async def send_chat_action(self, *a: Any, **kw: Any) -> None:
        pass

    async def delete_message(self, *a: Any, **kw: Any) -> None:
        pass


_PARAMS = {
    "sessionId": "s",
    "toolCall": {"title": "Run command", "rawInput": {"CommandLine": "rm -rf build"}},
    "options": [
        {"optionId": "a1", "name": "Allow", "kind": "allow_once"},
        {"optionId": "a2", "name": "Always", "kind": "allow_always"},
        {"optionId": "r1", "name": "Reject", "kind": "reject_once"},
        {"optionId": "r2", "name": "Never", "kind": "reject_always"},
    ],
}


def _cq(data: str, chat_id: int = 42, message_id: int = 5) -> CallbackQuery:
    return CallbackQuery(update_id=1, callback_query_id="q", chat_id=chat_id, user_id=42,
                         message_id=message_id, data=data)


def _cfg(**agy: Any) -> Config:
    return Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig(**agy))


async def _button_data(tg: _TG) -> list[str]:
    for _ in range(100):
        for _, kb in tg.edits + tg.sent:
            if kb and kb[0][0]["callback_data"].startswith("perm:"):
                return [b["callback_data"] for b in kb[0]]
        await asyncio.sleep(0.01)
    raise AssertionError("no permission keyboard shown")


async def test_buttons_on_status_message_and_tap_allows() -> None:
    tg = _TG()
    updater = StatusUpdater(tg, 42, 5, min_interval=0.0)
    try:
        task = asyncio.create_task(acp_permissions.ask(_PARAMS, tg=tg, chat_id=42, updater=updater, timeout_s=5))
        buttons = await _button_data(tg)
        assert len(buttons) == 3  # allow once, always, one deny
        text, kb = tg.edits[-1]
        assert "rm -rf build" in text
        assert kb[-1][0]["callback_data"] == "stop_turn:42"
        reply = await handle_callback(_cq(buttons[0]), ChatState(chat_dir="/tmp"), _cfg())
        assert reply.edit_message is False
        assert await task == {"outcome": {"outcome": "selected", "optionId": "a1"}}
        assert acp_permissions.pending_count() == 0
    finally:
        await updater.close()


async def test_deny_button_selects_reject_once() -> None:
    tg = _TG()
    task = asyncio.create_task(acp_permissions.ask(_PARAMS, tg=tg, chat_id=42, updater=None, timeout_s=5))
    buttons = await _button_data(tg)
    acp_permissions.resolve_callback(buttons[-1], 42)
    assert await task == {"outcome": {"outcome": "selected", "optionId": "r1"}}


async def test_tap_from_other_chat_is_ignored() -> None:
    tg = _TG()
    task = asyncio.create_task(acp_permissions.ask(_PARAMS, tg=tg, chat_id=42, updater=None, timeout_s=0.3))
    buttons = await _button_data(tg)
    from src.core.strings import t
    assert acp_permissions.resolve_callback(buttons[0], 99) == t("toast_permission_expired")
    # Unanswered, so it times out and auto-denies.
    assert await task == {"outcome": {"outcome": "selected", "optionId": "r1"}}


async def test_timeout_auto_denies() -> None:
    tg = _TG()
    out = await acp_permissions.ask(_PARAMS, tg=tg, chat_id=42, updater=None, timeout_s=0.05)
    assert out == {"outcome": {"outcome": "selected", "optionId": "r1"}}
    assert acp_permissions.pending_count() == 0


async def test_stale_tap_gets_expired_toast() -> None:
    reply = await handle_callback(_cq("perm:deadbeef:0"), ChatState(chat_dir="/tmp"), _cfg())
    from src.core.strings import t
    assert reply.toast == t("toast_permission_expired")


# ── Approval notification (overlay path) ───────────────────────────────

_ACTION = acp_permissions.describe_action(_PARAMS)


def _start_overlay_ask(tg: _TG, timeout_s: float = 5.0) -> tuple[StatusUpdater, asyncio.Task]:
    updater = StatusUpdater(tg, 42, 5, min_interval=0.0)
    task = asyncio.create_task(acp_permissions.ask(
        _PARAMS, tg=tg, chat_id=42, updater=updater, timeout_s=timeout_s, message_thread_id=99))
    return updater, task


async def _wait_sent(tg: _TG, count: int = 1) -> None:
    for _ in range(100):
        if len(tg.sent) >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"expected {count} sent message(s), got {len(tg.sent)}")


def _edits_of(tg: _TG, message_id: int) -> list[tuple[str, Any]]:
    return [e for e, mid in zip(tg.edits, tg.edit_ids) if mid == message_id]


def _perm_buttons(kb: Any) -> list[str]:
    return [b["callback_data"] for b in kb[0]]


async def test_overlay_path_also_sends_notification_with_keyboard() -> None:
    tg = _TG()
    updater, task = _start_overlay_ask(tg)
    try:
        await _wait_sent(tg)
        text, kb = tg.sent[0]
        assert "rm -rf build" in text
        status_kb = next(k for _, k in _edits_of(tg, 5) if k and k[0][0]["callback_data"].startswith("perm:"))
        assert kb == status_kb[:-1]  # same perm buttons, no Stop
        assert tg.sent_kw[0]["message_thread_id"] == 99
        assert tg.sent_kw[0]["reply_to_message_id"] == 5
        acp_permissions.resolve_callback(_perm_buttons(kb)[0], 42)
        assert await task == {"outcome": {"outcome": "selected", "optionId": "a1"}}
    finally:
        await updater.close()


@pytest.mark.parametrize(("idx", "option_id", "key"), [
    (0, "a1", "permission_allowed"),
    (-1, "r1", "permission_denied"),
])
async def test_notification_edited_to_decision(idx: int, option_id: str, key: str) -> None:
    from src.core.strings import t
    tg = _TG()
    updater, task = _start_overlay_ask(tg)
    try:
        await _wait_sent(tg)
        acp_permissions.resolve_callback(_perm_buttons(tg.sent[0][1])[idx], 42)
        assert await task == {"outcome": {"outcome": "selected", "optionId": option_id}}
        assert _edits_of(tg, 7)[-1] == (t(key, action=_ACTION), None)
    finally:
        await updater.close()


async def test_notification_edited_on_timeout() -> None:
    from src.core.strings import t
    tg = _TG()
    updater, task = _start_overlay_ask(tg, timeout_s=0.05)
    try:
        assert await task == {"outcome": {"outcome": "selected", "optionId": "r1"}}
        assert _edits_of(tg, 7)[-1] == (t("permission_timed_out", action=_ACTION), None)
    finally:
        await updater.close()


async def test_notification_edited_on_cancel() -> None:
    from src.core.strings import t
    tg = _TG()
    updater, task = _start_overlay_ask(tg)
    try:
        await _wait_sent(tg)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _edits_of(tg, 7)[-1] == (t("permission_cancelled", action=_ACTION), None)
        assert acp_permissions.pending_count() == 0
    finally:
        await updater.close()


async def test_notification_send_failure_keeps_overlay_flow() -> None:
    tg = _TG(fail_send=True)
    updater, task = _start_overlay_ask(tg)
    try:
        buttons = await _button_data(tg)  # still shown on the status message
        acp_permissions.resolve_callback(buttons[0], 42)
        assert await task == {"outcome": {"outcome": "selected", "optionId": "a1"}}
        assert set(tg.edit_ids) == {5}
    finally:
        await updater.close()


async def test_no_updater_path_sends_single_message() -> None:
    tg = _TG()
    task = asyncio.create_task(acp_permissions.ask(
        _PARAMS, tg=tg, chat_id=42, updater=None, timeout_s=5, message_thread_id=99))
    await _wait_sent(tg)
    acp_permissions.resolve_callback(_perm_buttons(tg.sent[0][1])[0], 42)
    assert await task == {"outcome": {"outcome": "selected", "optionId": "a1"}}
    assert len(tg.sent) == 1
    assert "reply_to_message_id" not in tg.sent_kw[0]


async def test_tap_on_notification_resolves_request() -> None:
    from src.core.strings import t
    tg = _TG()
    updater, task = _start_overlay_ask(tg)
    try:
        await _wait_sent(tg)
        data = _perm_buttons(tg.sent[0][1])[0]
        reply = await handle_callback(_cq(data, message_id=7), ChatState(chat_dir="/tmp"), _cfg())
        assert reply.edit_message is False
        assert reply.toast == t("toast_permission_allowed")
        assert await task == {"outcome": {"outcome": "selected", "optionId": "a1"}}
        assert _edits_of(tg, 7)[-1] == (t("permission_allowed", action=_ACTION), None)
    finally:
        await updater.close()


async def test_concurrent_requests_get_own_notifications() -> None:
    from src.core.strings import t
    tg = _TG()
    updater = StatusUpdater(tg, 42, 5, min_interval=0.0)
    try:
        tasks = [asyncio.create_task(acp_permissions.ask(
            _PARAMS, tg=tg, chat_id=42, updater=updater, timeout_s=5)) for _ in range(2)]
        await _wait_sent(tg, 2)
        first, second = (_perm_buttons(kb) for _, kb in tg.sent)
        assert first[0].split(":")[1] != second[0].split(":")[1]  # distinct tokens
        acp_permissions.resolve_callback(second[-1], 42)
        acp_permissions.resolve_callback(first[0], 42)
        results = await asyncio.gather(*tasks)
        assert sorted(r["outcome"]["optionId"] for r in results) == ["a1", "r1"]
        assert _edits_of(tg, 7)[-1] == (t("permission_allowed", action=_ACTION), None)
        assert _edits_of(tg, 8)[-1] == (t("permission_denied", action=_ACTION), None)
        assert acp_permissions.pending_count() == 0
    finally:
        await updater.close()

# ── Backend switch and integration with turn.py ────────────────────────


def _write_cfg(tmp_path: Path, sample: dict, **agy: Any) -> Path:
    sample["agy"].update(agy)
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample), encoding="utf-8")
    return p


def test_backend_defaults_to_acp(tmp_path: Path, sample_config_dict: dict) -> None:
    cfg = load_config(_write_cfg(tmp_path, sample_config_dict))
    assert cfg.agy.backend == "acp"
    assert cfg.agy.permission_timeout == "5m"


def test_backend_print_and_invalid(tmp_path: Path, sample_config_dict: dict) -> None:
    assert load_config(_write_cfg(tmp_path, sample_config_dict, backend="PRINT")).agy.backend == "print"
    with pytest.raises(ConfigError):
        load_config(_write_cfg(tmp_path, sample_config_dict, backend="grpc"))
    with pytest.raises(ConfigError):
        load_config(_write_cfg(tmp_path, sample_config_dict, backend="acp", permission_timeout="soon"))


def test_example_config_selects_acp() -> None:
    example = json.loads(Path(__file__).parents[1].joinpath("config.example.json").read_text(encoding="utf-8"))
    assert example["agy"]["backend"] == "acp"


@dataclass(frozen=True)
class _Msg:
    chat_id: int = 42
    text: str = "hello"
    message_thread_id: int | None = None


async def test_execute_agy_over_acp_end_to_end(client: AcpClient, tmp_path: Path) -> None:
    acp_client.set_active_client(client)
    cs = ChatState(chat_dir=str(tmp_path))
    text, code, _ = await execute_turn(_TG(), 42, "hello", _Msg(), cs, _cfg(backend="acp"))
    assert code == 0
    assert text.startswith("Hello world")
    assert "In: 100" in text  # usage footer from mapped ACP usage
    assert cs.conversation_id  # ACP session id recorded as the conversation id


async def test_print_backend_ignores_active_client(client: AcpClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    acp_client.set_active_client(client)
    calls: list[str] = []

    async def fake_run_agy(prompt: str, **kw: Any) -> TurnResult:
        calls.append(prompt)
        return TurnResult(text="print reply", exit_code=0, stderr="")

    monkeypatch.setattr("src.agents.agy.agent.run_agy", fake_run_agy)
    cs = ChatState(chat_dir=str(tmp_path))
    result = await _run_with_retry("hi", cs=cs, cfg=_cfg(backend="print"), agent=AgyAgent("agy"),
                                       stop_event=asyncio.Event(), on_event=None, updater=None)
    assert result.text == "print reply" and calls == ["hi"]


async def test_acp_start_failure_falls_back_to_print(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*a: Any, **kw: Any) -> TurnResult:
        raise AcpStartError("nope")

    async def fake_run_agy(prompt: str, **kw: Any) -> TurnResult:
        return TurnResult(text="print reply", exit_code=0, stderr="")

    acp_client.set_active_client(AcpClient("agy"))
    monkeypatch.setattr("src.agents.agy.agent.run_agy_acp", broken)
    monkeypatch.setattr("src.agents.agy.agent.run_agy", fake_run_agy)
    try:
        result = await _run_with_retry("hi", cs=ChatState(chat_dir=str(tmp_path)), cfg=_cfg(),
                                           agent=AgyAgent("agy"), stop_event=asyncio.Event(),
                                           on_event=None, updater=None)
    finally:
        acp_client.set_active_client(None)
    assert result.text == "print reply"


async def test_stale_model_heals_over_acp(client: AcpClient, tmp_path: Path) -> None:
    acp_client.set_active_client(client)
    cs = ChatState(chat_dir=str(tmp_path), model="retired-model")
    result = await _run_with_retry("settings", cs=cs, cfg=_cfg(), agent=AgyAgent("agy"),
                                       stop_event=asyncio.Event(), on_event=None, updater=None)
    assert result.exit_code == 0
    assert result.text.startswith("model=fake-model-high")
    assert cs.model == ""


async def test_daemon_start_helper_falls_back(tmp_path: Path) -> None:
    printing = AgyAgent("agy", chats_root=tmp_path)
    await printing.start(_cfg(backend="print"))
    assert printing._acp is None
    broken = AgyAgent(str(tmp_path / "missing-agy"), chats_root=tmp_path)
    await broken.start(_cfg(backend="acp"))
    assert broken._acp is None
    assert acp_client.get_active_client() is None
    await broken.close()


async def test_client_uses_injected_command_and_label(tmp_path: Path) -> None:
    client = AcpClient(sys.executable, args=[FAKE_AGENT], label="fake agent", cwd=str(tmp_path))
    await client.start()
    assert client.command == sys.executable
    await client.close()
    # An agent that exits before the handshake: the start failure names the label.
    bad = AcpClient(sys.executable, args=["-c", "pass"], label="fake agent", cwd=str(tmp_path), max_starts=1)
    with pytest.raises(AcpStartError, match="fake agent"):
        await bad.start()
    await bad.close()


# ── Generic turn driver and category-aware config options ──────────────


@pytest.fixture
def fake_client() -> object:
    return object()  # the profile's open() raises before the client is used


def test_session_record_reads_claude_config_options() -> None:
    res = CLAUDE[1]["msg"]["result"]
    rec = session_record_from(res, session_id="", cwd="C:/work", generation=1)
    assert rec.model_option_id == "model" and rec.thought_level_option_id == "effort"
    assert {"default", "opus", "sonnet", "haiku"} <= set(rec.available_models)
    assert rec.current_model == "opus"
    assert "max" in rec.thought_levels and rec.thought_level == "high"
    assert rec.current_mode == "bypassPermissions"


async def test_set_model_uses_config_option_when_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    client, sent = AcpClient("x"), []

    async def fake_request(method: str, params: dict, **k: Any) -> dict:
        sent.append((method, params))
        return {}

    monkeypatch.setattr(client, "request", fake_request)
    rec = SessionRecord("s1", "C:/work", 1, model_option_id="model")
    await client.set_model(rec, "haiku")
    assert sent == [("session/set_config_option", {"sessionId": "s1", "configId": "model", "value": "haiku"})]


async def test_run_acp_turn_errors_use_profile_label(fake_client: object) -> None:
    class P:
        label = "fake"

        async def open(self, client: Any, **k: Any) -> SessionRecord:
            raise AcpError("boom")

        async def apply(self, *a: Any, **k: Any) -> None: ...

        def translate(self, u: dict, seen: set[str]) -> None:
            return None

    r = await run_acp_turn(fake_client, P(), "hi", chat_dir="C:/w", has_session=False, model="", mode="auto")
    assert r.exit_code == 1 and r.stderr == "fake error: boom"

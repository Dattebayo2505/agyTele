"""Claude ACP profile: update translation, Remote Control, rate limits, settings and errors.

Translation is replayed from real claude-agent-acp 0.115.0 frames
(tests/fixtures/claude_acp_frames.json).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.acp.client import AcpRpcError, SessionRecord
from src.acp.turn import UnknownModelError
from src.agents.base import TurnResult
from src.agents.claude.acp import ClaudeAcpProfile
from src.agents.claude.errors import classify
from src.agents.claude.options import resolve_claude_mode

FRAMES = json.loads((Path(__file__).parent / "fixtures" / "claude_acp_frames.json").read_text(encoding="utf-8"))["frames"]
UPDATES_BY_INDEX = {i: f["msg"]["params"]["update"] for i, f in enumerate(FRAMES)
                    if f["msg"].get("method") == "session/update"}
UPDATES = [UPDATES_BY_INDEX[i] for i in range(5, 25)]  # one subagent turn: RC chunk .. final usage_update


class FakeClient:
    """Records setter calls; `fail_mode` makes set_mode raise like a rejecting agent."""

    def __init__(self, *, fail_mode: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_mode = fail_mode

    async def set_model(self, rec: SessionRecord, model_id: str) -> None:
        self.calls.append(("model", model_id))
        rec.current_model = model_id

    async def set_thought_level(self, rec: SessionRecord, level: str) -> None:
        self.calls.append(("effort", level))
        rec.thought_level = level

    async def set_mode(self, rec: SessionRecord, mode_id: str) -> None:
        self.calls.append(("mode", mode_id))
        if self.fail_mode:
            raise AcpRpcError("mode rejected", code=-32602)
        rec.current_mode = mode_id


def test_fixture_turn_translates_to_agy_event_shapes() -> None:
    p, seen = ClaudeAcpProfile(), set()
    events = [e for e in (p.translate(u, seen) for u in UPDATES) if e]
    steps = [(e["step_update"]["step_type"], e["step_update"]["state"]) for e in events]
    assert steps[:4] == [("subagent", "ACTIVE"), ("subagent", "ACTIVE"), ("subagent", "ACTIVE"), ("subagent_child", "ACTIVE")]
    assert ("subagent", "DONE") in steps and ("subagent_child", "DONE") not in steps
    assert events[1]["step_update"]["subagent_info"]["subagents"][0]["role"] == "Run echo sub via Bash"
    assert events[2]["step_update"]["subagent_info"]["subagents"][0]["type_name"] == "general-purpose"
    text = "".join(e["step_update"].get("text_delta", "") for e in events)
    assert text == "The subagent ran `echo sub` and reported the output `sub`."


def test_remote_control_chunk_stripped_and_url_recorded() -> None:
    p = ClaudeAcpProfile()
    assert p.translate(UPDATES_BY_INDEX[5], set()) is None
    assert p.remote_url == "https://claude.ai/code/session_01TESTFIXTURE0000000000000"


def test_plain_chunk_untouched_without_remote_control() -> None:
    p = ClaudeAcpProfile()
    e = p.translate({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "> quote\nhi"}}, set())
    assert e["step_update"]["text_delta"] == "> quote\nhi" and p.remote_url is None


def test_rate_limits_recorded_from_usage_update() -> None:
    p = ClaudeAcpProfile()
    p.translate(UPDATES_BY_INDEX[7], set())
    assert p.rate_limits == {"five_hour": (0.95, 1796493000), "seven_day": (0.72, 1796706000)}


def test_context_is_latest_usage_update() -> None:
    p, seen = ClaudeAcpProfile(), set()
    for u in UPDATES:
        p.translate(u, seen)
    assert p.context == (44261, 1_000_000)


def test_context_ignores_usage_update_without_used() -> None:
    p = ClaudeAcpProfile()
    p.translate({"sessionUpdate": "usage_update", "used": 500, "size": 200000}, set())
    p.translate({"sessionUpdate": "usage_update", "_meta": {}}, set())
    assert p.context == (500, 200000)
    assert ClaudeAcpProfile().context is None


@pytest.mark.parametrize("mode,expected", [("auto", "bypassPermissions"), ("accept-edits", "acceptEdits"),
                                           ("plan", "plan"), ("ask", "default"), ("", "bypassPermissions")])
def test_mode_mapping(mode: str, expected: str) -> None:
    assert resolve_claude_mode(mode) == expected


async def test_apply_rejects_unknown_model() -> None:
    client = FakeClient()
    rec = SessionRecord("s1", "C:/w", 1, available_models=["opus"], current_model="opus",
                        current_mode="bypassPermissions")
    with pytest.raises(UnknownModelError):
        await ClaudeAcpProfile().apply(client, rec, model="gpt-9", mode="auto", effort="")
    assert client.calls == []


async def test_apply_refuses_permissive_fallback_for_ask() -> None:
    client: Any = FakeClient(fail_mode=True)
    rec = SessionRecord("s1", "C:/w", 1, current_mode="bypassPermissions")
    with pytest.raises(AcpRpcError):
        await ClaudeAcpProfile().apply(client, rec, model="", mode="ask", effort="")
    assert client.calls == [("mode", "default")]


@pytest.mark.parametrize("result,kind", [
    (TurnResult("", 1, "Claude session u1 not found (x)"), "session_not_found"),
    (TurnResult("", 1, "invalid model selection (--model x): not offered by claude"), "invalid_model"),
    (TurnResult("", 1, "claude error: Not logged in · Please run /login"), "final"),
    (TurnResult("", 1, "claude connection lost: exited"), "retryable"),
    (TurnResult("", 130, "[stopped by user]"), "final"),
])
def test_classify(result: TurnResult, kind: str) -> None:
    assert classify(result) == kind

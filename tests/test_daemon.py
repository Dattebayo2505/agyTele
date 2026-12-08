"""Tests for src.core.daemon — orchestration with all I/O mocked."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from src.agents.base import TurnResult
from src.core.config import AgyConfig, Config, TelegramConfig
from src.core.daemon import DaemonInfo, run
from src.core.state import load_state


pytestmark = pytest.mark.asyncio


@dataclass
class _FakeTelegram:
    updates_to_serve: list[list[dict[str, Any]]]
    sent_messages: list[tuple[int, str]]
    chat_actions: list[tuple[int, str]]
    sent_files: list[tuple[int, Any]] = field(default_factory=list)
    send_file_error: Exception | None = None
    file_captions: list[str] = field(default_factory=list)

    async def __aenter__(self) -> "_FakeTelegram":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
        if self.updates_to_serve:
            return self.updates_to_serve.pop(0)
        await asyncio.sleep(0)
        return []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int | None:
        self.sent_messages.append((chat_id, text))
        return None

    async def send_file(self, chat_id: int, file_path: Any, **kwargs: Any) -> int | None:
        if self.send_file_error:
            raise self.send_file_error
        self.sent_files.append((chat_id, file_path))
        self.file_captions.append(kwargs.get("caption", ""))
        return None

    async def edit_message_text(self, chat_id: int, message_id: int, text: str, *, keyboard: Any | None = None) -> None:
        self.sent_messages.append((chat_id, text))

    async def answer_callback_query(self, callback_query_id: str, *, text: str = "") -> None:
        return None

    async def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        self.chat_actions.append((chat_id, action))

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        pass


def _msg(text: str, *, update_id: int, user_id: int = 42, chat_id: int = 10, reply_to: dict | None = None) -> dict:
    d = {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 0,
            "chat": {"id": chat_id, "type": "supergroup" if chat_id < 0 else "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "T"},
            "text": text,
        },
    }
    if reply_to:
        d["message"]["reply_to_message"] = reply_to
    return d


def _cfg() -> Config:
    return Config(
        telegram=TelegramConfig(
            bot_token="TOKEN",
            allowed_user_ids=[42],
            allowed_chat_ids=[],
        ),
        agy=AgyConfig(default_workdir="/tmp", model="", mode="code"),
    )


async def _fake_execute_agy(
    tg: Any, chat_id: int, prompt: str, msg: Any, cs: Any, cfg: Any,
) -> tuple[str, int, str]:
    return f"echo:{prompt}", 0, ""


async def test_run_replies_to_authorized_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_path = tmp_path / "state.json"
    chats_root = tmp_path / "chats"
    tg = _FakeTelegram(
        updates_to_serve=[[_msg("hello", update_id=100)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, stop.set)

    monkeypatch.setattr("src.core.daemon.execute_turn", _fake_execute_agy)

    await run(
        cfg=_cfg(),
        state_path=state_path,
        chats_root=chats_root,
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    assert len(tg.sent_messages) == 1
    chat_id, text = tg.sent_messages[-1]
    assert chat_id == 10
    assert text.startswith("echo:hello")

    persisted = load_state(state_path, chats_root)
    assert persisted.last_update_id == 100
    assert 10 in persisted.chats


async def test_run_drops_unauthorized_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tg = _FakeTelegram(
        updates_to_serve=[[_msg("hi", update_id=200, user_id=999)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, stop.set)

    monkeypatch.setattr("src.core.daemon.execute_turn", _fake_execute_agy)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )
    assert tg.sent_messages == []
    assert tg.chat_actions == []


async def test_run_replies_with_error_when_agy_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_agy(*args: Any, **kwargs: Any) -> tuple[str, int, str]:
        return "", 2, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", failing_agy)

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("hi", update_id=300)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, stop.set)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )
    assert len(tg.sent_messages) == 1
    _, text = tg.sent_messages[-1]
    assert "error" in text.lower()


async def test_run_uses_continue_after_first_successful_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    async def recording_agy(tg: Any, chat_id: int, prompt: str, msg: Any, cs: Any, cfg: Any) -> tuple[str, int, str]:
        calls.append(cs.has_session)
        return "ok", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", recording_agy)

    tg = _FakeTelegram(
        updates_to_serve=[
            [_msg("first", update_id=400)],
            [_msg("second", update_id=401)],
        ],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.4, stop.set)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )
    assert len(calls) == 2
    assert calls[0] is False
    assert calls[1] is True


async def test_run_logs_one_line_per_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import logging

    from src.agents.base import TurnResult

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("ping", update_id=500)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, stop.set)

    async def fake_run_agy(**kwargs: Any) -> TurnResult:
        return TurnResult(text=f"echo:{kwargs['prompt']}", exit_code=0, stderr="")

    monkeypatch.setattr("src.agents.agy.agent.run_agy", fake_run_agy)

    captured: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    import src.core.daemon as daemon_mod
    import src.core.turn as turn_mod

    handler = _Capture()
    handler.setLevel(logging.INFO)
    daemon_mod.LOG.addHandler(handler)
    turn_mod.LOG.addHandler(handler)
    old_level_daemon = daemon_mod.LOG.level
    old_level_turn = turn_mod.LOG.level
    daemon_mod.LOG.setLevel(logging.INFO)
    turn_mod.LOG.setLevel(logging.INFO)

    try:
        await run(
            cfg=_cfg(),
            state_path=tmp_path / "state.json",
            chats_root=tmp_path / "chats",
            tg=tg,
            info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
            stop_event=stop,
        )
    finally:
        daemon_mod.LOG.setLevel(old_level_daemon)
        daemon_mod.LOG.removeHandler(handler)
        turn_mod.LOG.setLevel(old_level_turn)
        turn_mod.LOG.removeHandler(handler)

    turn_lines = [r for r in captured if r.message.startswith("turn ")]
    assert len(turn_lines) >= 1
    msg = turn_lines[0].message
    assert "chat=10" in msg
    assert "exit=0" in msg
    assert "ms=" in msg
    assert "reply_len=" in msg

async def test_run_returns_promptly_when_stop_event_is_set(tmp_path: Path) -> None:
    """Ctrl+C must not wait out a 30s long-poll before the daemon exits."""
    import asyncio
    import time

    from src.core.config import AgyConfig, Config, TelegramConfig
    from src.core.daemon import DaemonInfo, run

    class HangingTelegram:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get_updates(self, offset, timeout=30):
            await asyncio.sleep(30)
            return []

        async def send_message(self, *a, **k):
            return None

    cfg = Config(
        telegram=TelegramConfig(bot_token="t", allowed_user_ids=[1]),
        agy=AgyConfig(default_workdir="", model="", mode="code"),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.call_later(0.1, stop.set)

    started = time.monotonic()
    await asyncio.wait_for(
        run(
            cfg=cfg,
            state_path=tmp_path / "state.json",
            chats_root=tmp_path / "chats",
            tg=HangingTelegram(),
            info=DaemonInfo(bot_username="@t", started_at=0.0, agy_version="x"),
            stop_event=stop,
        ),
        timeout=5,
    )
    assert time.monotonic() - started < 5


async def test_run_group_message_scoping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.core.daemon.execute_turn", _fake_execute_agy)

    tg = _FakeTelegram(
        updates_to_serve=[
            # 1. Unmentioned message in group (should be dropped)
            [_msg("random chatter", update_id=501, chat_id=-1001)],
            # 2. Bare command in group (should be dropped)
            [_msg("/start", update_id=502, chat_id=-1001)],
            # 3. Command for another bot in group (should be dropped)
            [_msg("/start@other_bot", update_id=503, chat_id=-1001)],
            # 4. Command for this bot in group (should be answered)
            [_msg("/start@my_bot", update_id=504, chat_id=-1001)],
            # 5. Mentioned conversational prompt in group (should invoke agy with mention stripped)
            [_msg("hello @my_bot please assist", update_id=505, chat_id=-1001)],
        ],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.5, stop.set)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@my_bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    # We expect 2 messages:
    # 1 from /start@my_bot (bridge welcome message)
    # 1 from prompt "hello @my_bot please assist" -> echo:hello please assist
    assert len(tg.sent_messages) == 2
    assert "Hi" in tg.sent_messages[0][1]
    assert "hello please assist" in tg.sent_messages[1][1]


async def test_do_turn_sends_output_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chat_dir = tmp_path / "chats" / "10"
    chat_dir.mkdir(parents=True, exist_ok=True)
    chart_path = chat_dir / "chart.png"
    chart_path.write_bytes(b"png data")

    async def output_file_agy(*args: Any, **kwargs: Any) -> tuple[str, int, str]:
        return f"Here is the chart: ![Chart](file:///{chart_path.as_posix()})", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", output_file_agy)

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("generate chart", update_id=601)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, stop.set)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    assert len(tg.sent_files) == 1
    assert tg.sent_files[0][0] == 10
    assert tg.sent_files[0][1].resolve() == chart_path.resolve()
    assert len(tg.sent_messages) == 1
    assert "chart" in tg.sent_messages[0][1].lower()


async def test_do_turn_sends_at_most_one_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chat_dir = tmp_path / "chats" / "10"
    chat_dir.mkdir(parents=True, exist_ok=True)
    f1 = chat_dir / "first.png"
    f1.write_bytes(b"1")
    f2 = chat_dir / "second.png"
    f2.write_bytes(b"2")

    async def multi_file_agy(*args: Any, **kwargs: Any) -> tuple[str, int, str]:
        return f"Generated [First](file:///{f1.as_posix()}) and [Second](file:///{f2.as_posix()})", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", multi_file_agy)

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("generate both", update_id=602)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    # 0.2s was flaky on a loaded Windows machine: the turn sometimes hadn't sent the file yet.
    asyncio.get_running_loop().call_later(1.0, stop.set)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    assert len(tg.sent_files) == 1
    assert tg.sent_files[0][1].resolve() == f1.resolve()


async def test_do_turn_file_sending_error_does_not_crash_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chat_dir = tmp_path / "chats" / "10"
    chat_dir.mkdir(parents=True, exist_ok=True)
    chart_path = chat_dir / "chart.png"
    chart_path.write_bytes(b"png data")


    async def output_file_agy(*args: Any, **kwargs: Any) -> tuple[str, int, str]:
        return f"Here is the chart: ![Chart](file:///{chart_path.as_posix()})", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", output_file_agy)

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("generate chart", update_id=603)]],
        sent_messages=[],
        chat_actions=[],
        send_file_error=RuntimeError("Network error during file upload"),
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, stop.set)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    # File sending failed, but text message should still be delivered
    assert len(tg.sent_messages) == 1
    assert "chart" in tg.sent_messages[0][1].lower()


def _doc_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from src.core.commands import BridgeReply

    doc = tmp_path / "doc-folder" / "proj-tree.html"
    doc.parent.mkdir()
    doc.write_text("<html></html>")

    async def fake_command(*args: Any, **kwargs: Any) -> BridgeReply:
        return BridgeReply("🌳 caption", document=doc)

    monkeypatch.setattr("src.core.daemon.handle_text_command", fake_command)
    return doc


async def _send_command(tmp_path: Path, tg: _FakeTelegram) -> None:
    from src.core.daemon import InboundMessage, _process_text
    from src.core.state import State

    msg = InboundMessage(update_id=1, chat_id=10, user_id=42, message_id=1, text="/tree")
    info = DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0")
    await _process_text(msg, tg, State(), tmp_path / "state.json", tmp_path / "chats", _cfg(), info)


async def test_command_document_is_sent_with_caption_then_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _doc_reply(tmp_path, monkeypatch)
    tg = _FakeTelegram(updates_to_serve=[], sent_messages=[], chat_actions=[])

    await _send_command(tmp_path, tg)

    assert tg.sent_files == [(10, doc)]
    assert tg.file_captions == ["🌳 caption"]
    assert tg.sent_messages == []
    assert not doc.parent.exists()


async def test_command_document_failure_still_deletes_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _doc_reply(tmp_path, monkeypatch)
    tg = _FakeTelegram(updates_to_serve=[], sent_messages=[], chat_actions=[], send_file_error=RuntimeError("boom"))

    await _send_command(tmp_path, tg)

    assert len(tg.sent_messages) == 1 and "file" in tg.sent_messages[0][1].lower()
    assert not doc.parent.exists()


async def test_turn_exception_does_not_deadlock_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.daemon import _QUEUE, _process_text, InboundMessage
    from src.core.state import State

    _QUEUE.active = False
    _QUEUE.pending.clear()
    _QUEUE.owner_chat_id = 999999  # Ensure user 42 is treated as normal user subject to queue

    calls = []

    async def fail_turn(*args: Any, **kwargs: Any) -> None:
        calls.append("called")
        raise RuntimeError("simulated crash inside _do_turn")

    monkeypatch.setattr("src.core.daemon._do_turn", fail_turn)

    tg = _FakeTelegram(updates_to_serve=[], sent_messages=[], chat_actions=[])
    state = State()
    state_path = tmp_path / "state.json"
    chats_root = tmp_path / "chats"
    cfg = _cfg()
    info = DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0")

    msg1 = InboundMessage(update_id=1, chat_id=10, user_id=42, message_id=1, text="msg1")
    
    # Process msg1 which will fail in _do_turn
    with pytest.raises(RuntimeError, match="simulated crash"):
        await _process_text(msg1, tg, state, state_path, chats_root, cfg, info)

    # Queue must not be left active / locked
    assert _QUEUE.active is False
    assert len(_QUEUE.pending) == 0

    # Next message must be able to submit and execute normally
    async def succeed_turn(*args: Any, **kwargs: Any) -> None:
        calls.append("succeeded")

    monkeypatch.setattr("src.core.daemon._do_turn", succeed_turn)
    msg2 = InboundMessage(update_id=2, chat_id=10, user_id=42, message_id=2, text="msg2")
    await _process_text(msg2, tg, state, state_path, chats_root, cfg, info)

    assert _QUEUE.active is False
    assert "succeeded" in calls


async def test_background_task_tracked_and_cancelled_on_shutdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.daemon import _background_tasks

    async def long_turn(*args: Any, **kwargs: Any) -> tuple[str, int, str]:
        await asyncio.sleep(5)
        return "done", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", long_turn)

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("long task", update_id=701)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    # Trigger stop shortly after task starts
    asyncio.get_running_loop().call_later(0.05, stop.set)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    # All background tasks should have been cancelled and cleaned up
    assert len(_background_tasks) == 0




# ── Regression tests for BUG-DMN-*, BUG-TURN-02/04 daemon side ───────


@pytest.fixture(autouse=True)
def _isolated_memory_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """_do_turn writes okf_memory bundles; keep them out of the real home dir."""
    monkeypatch.setenv("AGY_BRIDGE_MEMORY_DIR", str(tmp_path / "memory_root"))


def _cfg_users(*users: int) -> Config:
    return Config(
        telegram=TelegramConfig(bot_token="TOKEN", allowed_user_ids=list(users), allowed_chat_ids=[]),
        agy=AgyConfig(default_workdir="/tmp", model="", mode="code"),
    )


async def _run_for(tg: Any, tmp_path: Path, seconds: float, *, cfg: Config | None = None,
                   bot: str = "@bot", **kwargs: Any) -> asyncio.Event:
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(seconds, stop.set)
    await asyncio.wait_for(run(
        cfg=cfg or _cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username=bot, started_at=0.0, agy_version="1.0"),
        stop_event=stop,
        **kwargs,
    ), timeout=10)
    return stop


def _tg(*batches: list[dict[str, Any]]) -> _FakeTelegram:
    return _FakeTelegram(updates_to_serve=list(batches), sent_messages=[], chat_actions=[])


@pytest.mark.parametrize("code", [3, 124])
async def test_timeout_exit_codes_reply_turn_timed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int,
) -> None:
    from src.core.strings import t

    async def timed_out(*args: Any, **kwargs: Any) -> tuple[str, int, str]:
        return "", code, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", timed_out)
    tg = _tg([_msg("slow", update_id=800)])
    await _run_for(tg, tmp_path, 0.2)
    assert tg.sent_messages == [(10, t("turn_timed_out"))]


async def test_failure_surfaces_error_text_and_skips_output_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat_dir = tmp_path / "chats" / "10"
    chat_dir.mkdir(parents=True)
    (chat_dir / "chart.png").write_bytes(b"png")
    detect_calls: list[Any] = []

    def spy_detect(*args: Any, **kwargs: Any) -> list[Any]:
        detect_calls.append(args)
        return []

    async def failing(*args: Any, **kwargs: Any) -> tuple[str, int, str]:
        return "API error: quota exhausted (see chart.png)", 1, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", failing)
    monkeypatch.setattr("src.core.daemon.detect_output_files", spy_detect)
    tg = _tg([_msg("hi", update_id=801)])
    await _run_for(tg, tmp_path, 0.2)
    assert len(tg.sent_messages) == 1
    assert "quota exhausted" in tg.sent_messages[0][1]
    assert detect_calls == []
    assert tg.sent_files == []


async def test_cancelled_turn_does_not_advance_last_update_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()

    async def turn(tg: Any, chat_id: int, prompt: str, *args: Any) -> tuple[str, int, str]:
        if prompt.startswith("first"):
            return "ok", 0, ""
        started.set()
        await asyncio.sleep(30)
        return "done", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", turn)
    tg = _tg([_msg("first", update_id=900)], [_msg("long", update_id=901)])
    await _run_for(tg, tmp_path, 0.3)
    assert started.is_set()
    persisted = load_state(tmp_path / "state.json", tmp_path / "chats")
    # 900 finished, 901 was aborted by shutdown and must be redelivered.
    assert persisted.last_update_id == 900


async def test_malformed_updates_do_not_crash_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.core.daemon.execute_turn", _fake_execute_agy)
    junk: list[Any] = ["junk", None, 5, {"update_id": "x"}, {"update_id": True},
                       {"no_id": 1}, {"update_id": -3}, {"update_id": 950, "message": "not-a-dict"}]
    tg = _tg(junk + [_msg("hello", update_id=951)])  # type: ignore[list-item]
    await _run_for(tg, tmp_path, 0.3)
    assert [text for _, text in tg.sent_messages] and tg.sent_messages[-1][1].startswith("echo:hello")
    assert load_state(tmp_path / "state.json", tmp_path / "chats").last_update_id == 951


async def test_webhook_mode_skips_get_updates_and_wakes_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.core import webhook

    replied = asyncio.Event()

    class _NoPollTelegram(_FakeTelegram):
        async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
            raise AssertionError("getUpdates must not be called in webhook mode")

        async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int | None:
            replied.set()
            return await super().send_message(chat_id, text, **kwargs)

    monkeypatch.setattr("src.core.daemon.execute_turn", _fake_execute_agy)
    webhook._webhook_updates.clear()
    tg = _NoPollTelegram(updates_to_serve=[], sent_messages=[], chat_actions=[])
    stop = asyncio.Event()

    async def deliver() -> None:
        await asyncio.sleep(0.05)
        webhook._webhook_updates.append(_msg("via webhook", update_id=1200))
        webhook.webhook_wakeup().set()
        await asyncio.wait_for(replied.wait(), 5)
        await asyncio.sleep(0.1)  # let the turn task finish before shutdown
        stop.set()

    started = asyncio.get_running_loop().time()
    deliverer = asyncio.create_task(deliver())
    await asyncio.wait_for(run(
        cfg=_cfg(), state_path=tmp_path / "state.json", chats_root=tmp_path / "chats",
        tg=tg,
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop, webhook_mode=True,
    ), timeout=10)
    await deliverer
    assert asyncio.get_running_loop().time() - started < 5
    assert len(tg.sent_messages) == 1
    assert tg.sent_messages[0][1].startswith("echo:via webhook")
    assert load_state(tmp_path / "state.json", tmp_path / "chats").last_update_id == 1200


async def test_group_mention_requires_exact_bot_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def recording(tg: Any, chat_id: int, prompt: str, *args: Any) -> tuple[str, int, str]:
        calls.append(prompt)
        return "ok", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", recording)
    tg = _tg(
        [_msg("hello @my_bot_2 do it", update_id=1001, chat_id=-1001)],
        [_msg("hi @My_Bot, please", update_id=1002, chat_id=-1001)],
    )
    await _run_for(tg, tmp_path, 0.3, bot="@my_bot")
    assert len(calls) == 1
    assert "@my_bot" not in calls[0].lower()
    assert calls[0].startswith("hi , please")


async def test_ignored_group_chatter_creates_no_chat_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.core.daemon.execute_turn", _fake_execute_agy)
    tg = _tg(
        [_msg("random chatter", update_id=1101, chat_id=-1001)],
        [_msg("/start", update_id=1102, chat_id=-1001)],
        [_msg("/start@other_bot", update_id=1103, chat_id=-1001)],
    )
    await _run_for(tg, tmp_path, 0.3, bot="@my_bot")
    assert tg.sent_messages == []
    assert not (tmp_path / "chats" / "-1001").exists()
    persisted = load_state(tmp_path / "state.json", tmp_path / "chats")
    assert -1001 not in persisted.chats
    assert persisted.last_update_id == 1103


async def test_unauthorized_callback_answer_failure_is_not_internal_error(tmp_path: Path) -> None:
    from src.core.daemon import _safe_process_callback
    from src.core.state import State
    from src.core.strings import t
    from src.core.telegram import CallbackQuery

    answers: list[str] = []

    class _FailingAnswer(_FakeTelegram):
        async def answer_callback_query(self, callback_query_id: str, *, text: str = "") -> None:
            answers.append(text)
            raise RuntimeError("telegram 400")

    tg = _FailingAnswer(updates_to_serve=[], sent_messages=[], chat_actions=[])
    cq = CallbackQuery(update_id=1, callback_query_id="cq1", chat_id=10, user_id=999,
                       message_id=5, data="nav:status")
    await asyncio.wait_for(_safe_process_callback(
        cq, tg, State(), tmp_path / "state.json", tmp_path / "chats", _cfg(),
        DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
    ), 5)
    assert t("internal_error_toast") not in answers
    assert len(answers) == 1
    assert not (tmp_path / "chats").exists()


async def test_callback_with_edit_message_false_only_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.core.commands import BridgeReply
    from src.core.daemon import _process_callback
    from src.core.state import State
    from src.core.telegram import CallbackQuery

    async def stop_reply(*args: Any, **kwargs: Any) -> BridgeReply:
        return BridgeReply("Stopping", toast="Stopping…", edit_message=False)

    monkeypatch.setattr("src.core.daemon.handle_callback", stop_reply)
    answers: list[str] = []

    class _Recorder(_FakeTelegram):
        async def answer_callback_query(self, callback_query_id: str, *, text: str = "") -> None:
            answers.append(text)

    tg = _Recorder(updates_to_serve=[], sent_messages=[], chat_actions=[])
    cq = CallbackQuery(update_id=1, callback_query_id="cq", chat_id=10, user_id=42,
                       message_id=5, data="stop_turn:10")
    await asyncio.wait_for(_process_callback(
        cq, tg, State(), tmp_path / "state.json", tmp_path / "chats", _cfg(),
        DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
    ), 5)
    assert answers == ["Stopping…"]
    assert tg.sent_messages == []


async def test_callback_document_is_sent_and_menu_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.commands import BridgeReply
    from src.core.daemon import _process_callback
    from src.core.state import State
    from src.core.telegram import CallbackQuery

    doc = tmp_path / "tmpdir" / "t.html"
    doc.parent.mkdir()
    doc.write_text("x")

    async def tree_reply(*args: Any, **kwargs: Any) -> BridgeReply:
        return BridgeReply("🌳 caption", document=doc, edit_message=False)

    monkeypatch.setattr("src.core.daemon.handle_callback", tree_reply)
    tg = _FakeTelegram(updates_to_serve=[], sent_messages=[], chat_actions=[])
    cq = CallbackQuery(update_id=1, callback_query_id="cq", chat_id=10, user_id=42,
                       message_id=5, data="L:tree:62f34698")
    await _process_callback(cq, tg, State(), tmp_path / "state.json", tmp_path / "chats", _cfg(),
                            DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"))
    assert tg.sent_files == [(10, doc)] and tg.file_captions == ["🌳 caption"]
    assert tg.sent_messages == []
    assert not doc.parent.exists()


def _fresh_queue(monkeypatch: pytest.MonkeyPatch, owner: int | None = None) -> Any:
    from src.core.queue import TurnQueue

    q = TurnQueue(owner_chat_id=owner)
    monkeypatch.setattr("src.core.daemon._QUEUE", q)
    return q


def _inbound(user_id: int, chat_id: int, text: str, update_id: int = 1) -> Any:
    from src.core.daemon import InboundMessage

    return InboundMessage(update_id=update_id, chat_id=chat_id, user_id=user_id,
                          message_id=update_id, text=text)


async def test_turn_exception_still_drains_queued_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.daemon import _safe_process_text
    from src.core.state import State
    from src.core.strings import t

    q = _fresh_queue(monkeypatch)
    release = asyncio.Event()
    ran: list[str] = []

    async def fake_turn(msg: Any, *args: Any, **kwargs: Any) -> None:
        ran.append(msg.text)
        if msg.text == "boom":
            await release.wait()
            raise RuntimeError("turn N failed")

    monkeypatch.setattr("src.core.daemon._do_turn", fake_turn)
    tg = _tg()
    state = State()
    args = (tg, state, tmp_path / "state.json", tmp_path / "chats", _cfg_users(1, 2),
            DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"))
    first = asyncio.create_task(_safe_process_text(_inbound(1, 10, "boom"), *args))
    await asyncio.sleep(0.02)
    second = asyncio.create_task(_safe_process_text(_inbound(2, 20, "next"), *args))
    await asyncio.sleep(0.02)
    assert len(q.pending) == 1
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), 5)

    assert ran == ["boom", "next"]
    assert (10, t("internal_error")) in tg.sent_messages
    assert q.active is False and q.pending == []


async def test_owner_turn_does_not_clobber_active_slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.daemon import _process_text
    from src.core.state import State

    q = _fresh_queue(monkeypatch, owner=42)
    release = asyncio.Event()

    async def fake_turn(msg: Any, *args: Any, **kwargs: Any) -> None:
        if msg.user_id == 7:
            await release.wait()

    monkeypatch.setattr("src.core.daemon._do_turn", fake_turn)
    state = State()
    args = (_tg(), state, tmp_path / "state.json", tmp_path / "chats", _cfg_users(42, 7),
            DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"))
    guest = asyncio.create_task(_process_text(_inbound(7, 70, "guest"), *args))
    await asyncio.sleep(0.02)
    assert q.active is True
    await asyncio.wait_for(_process_text(_inbound(42, 10, "owner"), *args), 5)
    assert q.active is True  # owner finishing must not release the guest's slot
    release.set()
    await asyncio.wait_for(guest, 5)
    assert q.active is False


async def test_concurrent_owner_messages_same_chat_serialize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.daemon import _process_text
    from src.core.state import State

    _fresh_queue(monkeypatch, owner=42)
    active = 0
    peak = 0
    order: list[str] = []

    async def fake_turn(msg: Any, *args: Any, **kwargs: Any) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        order.append(f"start:{msg.text}")
        await asyncio.sleep(0.05)
        order.append(f"end:{msg.text}")
        active -= 1

    monkeypatch.setattr("src.core.daemon._do_turn", fake_turn)
    state = State()
    args = (_tg(), state, tmp_path / "state.json", tmp_path / "chats", _cfg_users(42),
            DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"))
    await asyncio.wait_for(asyncio.gather(
        _process_text(_inbound(42, 10, "a"), *args),
        _process_text(_inbound(42, 10, "b"), *args),
    ), 5)
    assert peak == 1
    assert order == ["start:a", "end:a", "start:b", "end:b"]

    from src.core.daemon import _CHAT_LOCKS
    assert _CHAT_LOCKS == {}


async def test_rate_limit_notice_failure_does_not_crash_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def recording(tg: Any, chat_id: int, prompt: str, *args: Any) -> tuple[str, int, str]:
        calls.append(prompt)
        return "ok", 0, ""

    class _SendFails(_FakeTelegram):
        async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int | None:
            raise RuntimeError("telegram down")

    monkeypatch.setattr("src.core.daemon.execute_turn", recording)
    tg = _SendFails(
        updates_to_serve=[[_msg("one", update_id=1300, user_id=7), _msg("two", update_id=1301, user_id=7)]],
        sent_messages=[], chat_actions=[],
    )
    await _run_for(tg, tmp_path, 0.3, cfg=_cfg_users(42, 7))
    assert len(calls) == 1
    assert load_state(tmp_path / "state.json", tmp_path / "chats").last_update_id == 1301


async def test_info_log_has_no_message_body(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import logging

    import src.core.daemon as daemon_mod

    monkeypatch.setattr("src.core.daemon.execute_turn", _fake_execute_agy)
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture(level=logging.INFO)
    old_level = daemon_mod.LOG.level
    daemon_mod.LOG.addHandler(handler)
    daemon_mod.LOG.setLevel(logging.INFO)
    try:
        tg = _tg([_msg("supersecret plans", update_id=1400, user_id=31337)])
        await _run_for(tg, tmp_path, 0.2, cfg=_cfg_users(42))
    finally:
        daemon_mod.LOG.removeHandler(handler)
        daemon_mod.LOG.setLevel(old_level)
    messages = [r.getMessage() for r in records if r.levelno >= logging.INFO]
    assert any("1400" in m for m in messages)
    assert not any("supersecret" in m or "31337" in m for m in messages)


async def test_memory_check_runs_on_interval_not_per_poll(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checks: list[int] = []

    def fake_healthy() -> bool:
        checks.append(1)
        return True

    monkeypatch.setattr("src.core.daemon.memory_healthy", fake_healthy)
    await _run_for(_tg(), tmp_path, 0.2)
    assert checks == []

    monkeypatch.setattr("src.core.daemon.MEMORY_CHECK_INTERVAL_S", 0.0)
    monkeypatch.setattr("src.core.daemon.memory_healthy", lambda: False)
    stop = await _run_for(_tg(), tmp_path, 5.0)
    assert stop.is_set()


async def test_fetch_updates_failure_backoff_honours_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.daemon import _fetch_updates

    class _Failing:
        async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
            raise RuntimeError("network")

    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.05, stop.set)
    began = asyncio.get_running_loop().time()
    assert await asyncio.wait_for(_fetch_updates(_Failing(), 1, stop), 5) == []  # type: ignore[arg-type]
    assert asyncio.get_running_loop().time() - began < 1.0
    # Already stopped: return without polling at all.
    assert await asyncio.wait_for(_fetch_updates(_Failing(), 1, stop), 1) == []  # type: ignore[arg-type]


async def test_bot_username_retried_when_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def recording(tg: Any, chat_id: int, prompt: str, *args: Any) -> tuple[str, int, str]:
        calls.append(prompt)
        return "ok", 0, ""

    class _WithMe(_FakeTelegram):
        async def get_me(self) -> dict[str, Any]:
            return {"username": "my_bot"}

    monkeypatch.setattr("src.core.daemon.execute_turn", recording)
    monkeypatch.setattr("src.core.daemon.BOT_USERNAME_RETRY_S", 0.0)
    tg = _WithMe(updates_to_serve=[[], [_msg("@my_bot ping", update_id=1500, chat_id=-1001)]],
                 sent_messages=[], chat_actions=[])
    await _run_for(tg, tmp_path, 0.3, bot="?")
    assert len(calls) == 1


async def test_new_chat_uses_config_default_agent(tmp_path: Path) -> None:
    from dataclasses import replace

    from src.core.daemon import _peek_chat_state
    from src.core.state import State

    cfg = replace(_cfg(), agent="claude")
    cs, is_new = _peek_chat_state(State(), 10, tmp_path, cfg)
    assert is_new and cs.agent == "claude"


async def test_daemon_closes_all_agents_even_if_one_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.agents import registry
    from src.core.daemon import _close_agents
    from tests.fake_agent import FakeAgent

    closed: list[str] = []

    class _Boom(FakeAgent):
        async def close(self) -> None:
            raise RuntimeError("agy close failed")

    class _Tracked(FakeAgent):
        async def close(self) -> None:
            closed.append(self.name)

    registry.reset()
    registry.install({"agy": _Boom("agy", "agy"), "claude": _Tracked("claude", "Claude")})
    await _close_agents()
    assert closed == ["claude"]


async def test_claude_log_suffix_only_when_claude_installed() -> None:
    from src.agents import registry
    from src.core.daemon import _claude_log_suffix
    from tests.fake_agent import FakeAgent

    assert _claude_log_suffix() == ""
    fake = FakeAgent("claude", "Claude", ok=False)
    fake.resolved_path = "C:/npm/claude-agent-acp.cmd"  # type: ignore[attr-defined]
    registry.install({"claude": fake})
    assert _claude_log_suffix() == " claude_adapter=C:/npm/claude-agent-acp.cmd available=False"


async def test_register_bot_commands_sends_menu() -> None:
    from src.core.daemon import _register_bot_commands
    from src.core.strings import bot_commands

    sent: list[Any] = []

    class _Tg:
        async def set_my_commands(self, commands: Any) -> None:
            sent.append(commands)

    await _register_bot_commands(_Tg())
    assert sent == [bot_commands()]


async def test_register_bot_commands_failure_is_not_fatal() -> None:
    from src.core.daemon import _register_bot_commands

    class _Tg:
        async def set_my_commands(self, commands: Any) -> None:
            raise RuntimeError("network")

    await _register_bot_commands(_Tg())  # must not raise


async def test_chat_without_agent_gets_start_menu_not_a_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.state import NO_AGENT, ChatState, State, save_state
    from src.core.strings import t

    calls: list[str] = []

    async def recording(tg: Any, chat_id: int, prompt: str, *args: Any) -> tuple[str, int, str]:
        calls.append(prompt)
        return "ok", 0, ""

    monkeypatch.setattr("src.core.daemon.execute_turn", recording)
    chats = tmp_path / "chats"
    (chats / "10").mkdir(parents=True)
    save_state(tmp_path / "state.json",
               State(chats={10: ChatState(chat_dir=str(chats / "10"), agent=NO_AGENT)}))
    tg = _tg([_msg("hello", update_id=1600)])
    await _run_for(tg, tmp_path, 0.3)
    assert calls == []
    assert len(tg.sent_messages) == 1 and t("start_menu_pick_first") in tg.sent_messages[0][1]


async def test_fresh_start_resets_chats_and_announces(tmp_path: Path) -> None:
    from src.core.daemon import _announce_fresh_start, _prepare_fresh_start
    from src.core.state import NO_AGENT, ChatState, State, save_state
    from src.core.strings import t

    chats = tmp_path / "chats"
    proj = tmp_path / "proj"
    proj.mkdir()
    save_state(tmp_path / "state.json", State(chats={-5: ChatState(chat_dir=str(proj), agent="claude")}))
    state = await _prepare_fresh_start(tmp_path / "state.json", chats, _cfg())
    on_disk = load_state(tmp_path / "state.json", chats)
    assert {c: s.agent for c, s in on_disk.chats.items()} == {-5: NO_AGENT, 42: NO_AGENT}
    assert on_disk.chats[-5].chat_dir == str(chats / "-5")

    tg = _tg()
    await _announce_fresh_start(tg, state, _cfg())
    assert [c for c, _ in tg.sent_messages] == [42]
    assert t("start_menu_started") in tg.sent_messages[0][1]


async def test_announce_survives_telegram_refusal(tmp_path: Path) -> None:
    from src.core.daemon import _announce_fresh_start, _prepare_fresh_start

    class _Refusing(_FakeTelegram):
        async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int | None:
            raise RuntimeError("chat not found")

    state = await _prepare_fresh_start(tmp_path / "state.json", tmp_path / "chats", _cfg())
    await _announce_fresh_start(_Refusing(updates_to_serve=[], sent_messages=[], chat_actions=[]), state, _cfg())


async def test_start_menu_skips_users_outside_allowed_chats() -> None:
    from src.core.daemon import _start_menu_chats

    cfg = Config(telegram=TelegramConfig(bot_token="T", allowed_user_ids=[42, 43], allowed_chat_ids=[43, -9]),
                 agy=AgyConfig(default_workdir="/tmp"))
    assert _start_menu_chats(cfg) == [43]

"""Tests for src.daemon — orchestration with all I/O mocked."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from src.agy_runner import AgyResult
from src.config import AgyConfig, Config, TelegramConfig
from src.daemon import DaemonInfo, run
from src.state import load_state


pytestmark = pytest.mark.asyncio


@dataclass
class _FakeTelegram:
    updates_to_serve: list[list[dict[str, Any]]]
    sent_messages: list[tuple[int, str]]
    chat_actions: list[tuple[int, str]]
    sent_files: list[tuple[int, Any]] = field(default_factory=list)
    send_file_error: Exception | None = None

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
    tg: Any, chat_id: int, prompt: str, msg: Any, cs: Any, cfg: Any, agy_path: str,
) -> tuple[str, int]:
    return f"echo:{prompt}", 0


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

    monkeypatch.setattr("src.daemon.execute_agy", _fake_execute_agy)

    await run(
        cfg=_cfg(),
        state_path=state_path,
        chats_root=chats_root,
        tg=tg,
        agy_path="/usr/bin/true",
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

    monkeypatch.setattr("src.daemon.execute_agy", _fake_execute_agy)

    await run(
        cfg=_cfg(),
        state_path=tmp_path / "state.json",
        chats_root=tmp_path / "chats",
        tg=tg,
        agy_path="/usr/bin/true",
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )
    assert tg.sent_messages == []
    assert tg.chat_actions == []


async def test_run_replies_with_error_when_agy_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_agy(*args: Any, **kwargs: Any) -> tuple[str, int]:
        return "", 2

    monkeypatch.setattr("src.daemon.execute_agy", failing_agy)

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
        agy_path="/usr/bin/true",
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )
    assert len(tg.sent_messages) == 1
    _, text = tg.sent_messages[-1]
    assert "error" in text.lower()


async def test_run_uses_continue_after_first_successful_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    async def recording_agy(tg: Any, chat_id: int, prompt: str, msg: Any, cs: Any, cfg: Any, agy_path: str) -> tuple[str, int]:
        calls.append(cs.has_session)
        return "ok", 0

    monkeypatch.setattr("src.daemon.execute_agy", recording_agy)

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
        agy_path="/usr/bin/true",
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

    from src.agy_runner import AgyResult

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("ping", update_id=500)]],
        sent_messages=[],
        chat_actions=[],
    )
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, stop.set)

    async def fake_run_agy(**kwargs: Any) -> AgyResult:
        return AgyResult(text=f"echo:{kwargs['prompt']}", exit_code=0, stderr="")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    captured: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    import src.daemon as daemon_mod
    import src.turn as turn_mod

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
            agy_path="/usr/bin/true",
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

    from src.config import AgyConfig, Config, TelegramConfig
    from src.daemon import DaemonInfo, run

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
            agy_path="agy",
            info=DaemonInfo(bot_username="@t", started_at=0.0, agy_version="x"),
            stop_event=stop,
        ),
        timeout=5,
    )
    assert time.monotonic() - started < 5


async def test_run_group_message_scoping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.daemon.execute_agy", _fake_execute_agy)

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
        agy_path="/usr/bin/true",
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

    async def output_file_agy(*args: Any, **kwargs: Any) -> tuple[str, int]:
        return f"Here is the chart: ![Chart](file:///{chart_path.as_posix()})", 0

    monkeypatch.setattr("src.daemon.execute_agy", output_file_agy)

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
        agy_path="/usr/bin/true",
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

    async def multi_file_agy(*args: Any, **kwargs: Any) -> tuple[str, int]:
        return f"Generated [First](file:///{f1.as_posix()}) and [Second](file:///{f2.as_posix()})", 0

    monkeypatch.setattr("src.daemon.execute_agy", multi_file_agy)

    tg = _FakeTelegram(
        updates_to_serve=[[_msg("generate both", update_id=602)]],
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
        agy_path="/usr/bin/true",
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


    async def output_file_agy(*args: Any, **kwargs: Any) -> tuple[str, int]:
        return f"Here is the chart: ![Chart](file:///{chart_path.as_posix()})", 0

    monkeypatch.setattr("src.daemon.execute_agy", output_file_agy)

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
        agy_path="/usr/bin/true",
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    # File sending failed, but text message should still be delivered
    assert len(tg.sent_messages) == 1
    assert "chart" in tg.sent_messages[0][1].lower()


async def test_turn_exception_does_not_deadlock_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.daemon import _QUEUE, _process_text, InboundMessage
    from src.state import State

    _QUEUE.active = False
    _QUEUE.pending.clear()
    _QUEUE.owner_chat_id = 999999  # Ensure user 42 is treated as normal user subject to queue

    calls = []

    async def fail_turn(*args: Any, **kwargs: Any) -> None:
        calls.append("called")
        raise RuntimeError("simulated crash inside _do_turn")

    monkeypatch.setattr("src.daemon._do_turn", fail_turn)

    tg = _FakeTelegram(updates_to_serve=[], sent_messages=[], chat_actions=[])
    state = State()
    state_path = tmp_path / "state.json"
    chats_root = tmp_path / "chats"
    cfg = _cfg()
    info = DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0")

    msg1 = InboundMessage(update_id=1, chat_id=10, user_id=42, message_id=1, text="msg1")
    
    # Process msg1 which will fail in _do_turn
    with pytest.raises(RuntimeError, match="simulated crash"):
        await _process_text(msg1, tg, state, state_path, chats_root, cfg, "/bin/true", info)

    # Queue must not be left active / locked
    assert _QUEUE.active is False
    assert len(_QUEUE.pending) == 0

    # Next message must be able to submit and execute normally
    async def succeed_turn(*args: Any, **kwargs: Any) -> None:
        calls.append("succeeded")

    monkeypatch.setattr("src.daemon._do_turn", succeed_turn)
    msg2 = InboundMessage(update_id=2, chat_id=10, user_id=42, message_id=2, text="msg2")
    await _process_text(msg2, tg, state, state_path, chats_root, cfg, "/bin/true", info)

    assert _QUEUE.active is False
    assert "succeeded" in calls


async def test_background_task_tracked_and_cancelled_on_shutdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.daemon import _background_tasks

    async def long_turn(*args: Any, **kwargs: Any) -> tuple[str, int]:
        await asyncio.sleep(5)
        return "done", 0

    monkeypatch.setattr("src.daemon.execute_agy", long_turn)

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
        agy_path="/usr/bin/true",
        info=DaemonInfo(bot_username="@bot", started_at=0.0, agy_version="1.0"),
        stop_event=stop,
    )

    # All background tasks should have been cancelled and cleaned up
    assert len(_background_tasks) == 0



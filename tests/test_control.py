"""Tests for src.control — plugin tool entry point."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.control import handle


def _run_handle(action: str, **extra: object) -> dict:
    payload = {"action": action, **extra}
    return handle(payload)


# Service control is platform-specific, so these exercise each backend
# directly rather than through handle(). That keeps the systemd commands
# under test on Windows and the schtasks commands under test on Linux —
# neither backend is only verified on its own host.


def _fake_run(calls: list[list[str]], stdout: str = "", rc: int = 0):
    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr="")

    return run


def test_posix_start_invokes_systemctl_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls, "active\n"))
    ok, _out = _posix.service_start()
    assert ok is True
    assert calls == [["systemctl", "--user", "start", "antigravity-telegram-bridge.service"]]


def test_posix_stop_invokes_systemctl_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    ok, _out = _posix.service_stop()
    assert ok is True
    assert calls == [["systemctl", "--user", "stop", "antigravity-telegram-bridge.service"]]


def test_posix_status_returns_systemctl_output(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run", _fake_run(calls, "Active: active (running)\n")
    )
    _ok, out = _posix.service_status()
    assert "Active: active (running)" in out


def test_posix_status_treats_inactive_exit_3_as_a_valid_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """systemctl exits 3 for 'unit not active' — an answer, not an error."""
    from src.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls, "inactive\n", rc=3))
    ok, _out = _posix.service_status()
    assert ok is True


def test_windows_start_invokes_schtasks_run(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.platform_compat import _windows

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    ok, _out = _windows.service_start()
    assert ok is True
    assert calls == [["schtasks", "/Run", "/TN", "AntigravityTelegramBridge"]]


def test_windows_stop_invokes_schtasks_end(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.platform_compat import _windows

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    ok, _out = _windows.service_stop()
    assert ok is True
    assert calls == [["schtasks", "/End", "/TN", "AntigravityTelegramBridge"]]


def test_handle_start_delegates_to_the_active_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """handle() must not carry platform logic of its own."""
    from src import control

    monkeypatch.setattr(control.compat, "service_start", lambda: (True, "started"))
    assert _run_handle("start") == {"ok": True, "output": "started"}


def test_logs_tails_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_file = tmp_path / "bridge.log"
    log_file.write_text("\n".join(f"line {i}" for i in range(100)) + "\n")
    monkeypatch.setattr("src.control.LOG_FILE", log_file)
    result = _run_handle("logs", lines=5)
    assert result["ok"] is True
    out_lines = result["output"].splitlines()
    assert len(out_lines) == 5
    assert out_lines[-1] == "line 99"


def test_posix_logs_fallback_to_journalctl_when_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.platform_compat import _posix

    captured: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(captured, "from journal\n"))
    ok, out = _posix.service_logs(10, tmp_path / "missing.log")
    assert ok is True
    assert "from journal" in out
    assert any("journalctl" in c[0] for c in captured)


def test_windows_logs_report_missing_file_without_a_journal_fallback(
    tmp_path: Path,
) -> None:
    """Windows has no journalctl — the log file is the only source."""
    from src.platform_compat import _windows

    ok, out = _windows.service_logs(10, tmp_path / "missing.log")
    assert ok is False
    assert "no log file" in out


def test_unknown_action_returns_error() -> None:
    result = _run_handle("nuke")
    assert result["ok"] is False
    assert "unknown action" in result["output"].lower()


def test_setup_reports_missing_agy_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When `agy` is not on PATH, setup reports it gracefully (no crash)."""
    import src.control as control_mod

    plugin_dir = Path(control_mod.__file__).resolve().parent.parent
    real_cfg = plugin_dir / "config.json"
    cleanup_needed = not real_cfg.exists()
    if cleanup_needed:
        real_cfg.write_text(
            '{"telegram": {"bot_token": "12345:abc", "allowed_user_ids": [42]}, '
            '"agy": {"mode": "code"}}'
        )
    try:
        original = subprocess.run

        def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess:
            if isinstance(cmd, list) and cmd and cmd[0] == "agy":
                raise FileNotFoundError("[Errno 2] No such file: 'agy'")
            return original(cmd, **kw)

        monkeypatch.setattr(subprocess, "run", fake_run)

        import httpx

        class _FakeResp:
            def json(self) -> dict:
                return {"ok": True, "result": {"username": "test_bot"}}

        monkeypatch.setattr(httpx, "get", lambda *a, **kw: _FakeResp())

        result = control_mod.handle({"action": "setup"})
        assert "agy CLI not on PATH" in result["output"]
        assert result["ok"] is False
    finally:
        if cleanup_needed and real_cfg.exists():
            real_cfg.unlink()

def test_setup_report_includes_uv_check() -> None:
    """The extension manifest invokes the tool via `uv run`, so a missing
    uv is a real failure mode the self-test must name."""
    from src import control

    report: list[str] = []
    control._check_uv(report)
    assert any("uv" in line for line in report)

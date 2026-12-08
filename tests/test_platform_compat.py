"""Contract tests for src.core.platform_compat.

The two backends must stay in lockstep. A function added to _posix.py
turns this file red until _windows.py matches, which is what stops
concurrent Linux work from silently regressing Windows.

Both backends must import on BOTH platforms, so neither may touch
platform-only APIs at module scope.
"""
from __future__ import annotations

import asyncio
import importlib
import inspect

import pytest

PUBLIC_API = [
    "spawn_kwargs",
    "no_window_kwargs",
    "kill_process_tree",
    "reap_children",
    "read_rss_bytes",
    "boot_time",
    "install_stop_handlers",
    "service_start",
    "service_stop",
    "service_status",
    "service_logs",
    "terminal_supported",
    "spawn_terminal",
]


def _backend(name: str):
    return importlib.import_module(f"src.core.platform_compat.{name}")


def test_both_backends_import_on_this_platform() -> None:
    """Neither backend may use platform-only APIs at module scope."""
    assert _backend("_posix") is not None
    assert _backend("_windows") is not None


@pytest.mark.parametrize("fname", PUBLIC_API)
def test_backends_expose_identical_signatures(fname: str) -> None:
    posix_fn = getattr(_backend("_posix"), fname)
    win_fn = getattr(_backend("_windows"), fname)
    assert inspect.signature(posix_fn) == inspect.signature(win_fn), (
        f"{fname} signature drifted between backends"
    )
    assert inspect.iscoroutinefunction(posix_fn) == inspect.iscoroutinefunction(win_fn), (
        f"{fname} async-ness drifted between backends"
    )


@pytest.mark.parametrize("fname", PUBLIC_API)
def test_facade_reexports_public_api(fname: str) -> None:
    import src.core.platform_compat as compat

    assert hasattr(compat, fname), f"facade does not re-export {fname}"


def test_spawn_kwargs_is_a_dict() -> None:
    import src.core.platform_compat as compat

    assert isinstance(compat.spawn_kwargs(), dict)


def test_reap_children_is_safe_to_call() -> None:
    import src.core.platform_compat as compat

    compat.reap_children()  # must never raise


def test_read_rss_bytes_returns_plausible_value() -> None:
    """A live Python process holds at least 1 MiB resident."""
    import src.core.platform_compat as compat

    rss = compat.read_rss_bytes()
    assert isinstance(rss, int)
    assert rss > 1_048_576, f"implausible RSS: {rss}"

def test_install_stop_handlers_is_callable_on_a_running_loop() -> None:
    import asyncio

    import src.core.platform_compat as compat

    async def _go() -> None:
        loop = asyncio.get_running_loop()
        compat.install_stop_handlers(loop, lambda: None)

    asyncio.run(_go())  # must not raise NotImplementedError

def test_service_logs_reads_the_log_file_when_present(tmp_path) -> None:
    import src.core.platform_compat as compat

    log = tmp_path / "bridge.log"
    log.write_text("line1\nline2\nline3\n", encoding="utf-8")
    ok, out = compat.service_logs(2, log)
    assert ok is True
    assert out.splitlines() == ["line2", "line3"]


def test_service_logs_handles_non_ascii(tmp_path) -> None:
    """bridge.log carries emoji and accented text; a locale-default read mangles it."""
    import src.core.platform_compat as compat

    log = tmp_path / "bridge.log"
    log.write_text("🛑 Arrêté par l'utilisateur\n", encoding="utf-8")
    ok, out = compat.service_logs(1, log)
    assert ok is True
    assert "🛑 Arrêté" in out


def test_windows_spawn_kwargs_includes_no_window() -> None:
    from src.core.platform_compat import _windows

    kwargs = _windows.spawn_kwargs()
    assert "creationflags" in kwargs
    flags = kwargs["creationflags"]
    assert flags & _windows._CREATE_NO_WINDOW
    assert flags & _windows._CREATE_NEW_PROCESS_GROUP


def test_windows_schtasks_passes_replace_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from src.core.platform_compat import _windows

    captured_kwargs: dict = {}

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        captured_kwargs.update(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    _windows._schtasks("/Query")
    assert captured_kwargs.get("errors") == "replace"
    assert captured_kwargs.get("creationflags") == _windows._CREATE_NO_WINDOW


# --- BUG-RUN-06: tree-kill fallbacks & signal safety -------------------------

class _FakeProc:
    def __init__(self, pid: int = 4242, returncode: int | None = None) -> None:
        self.pid = pid
        self.returncode = returncode
        self.kill_calls = 0

    def kill(self) -> None:
        self.kill_calls += 1


class _FakeKiller(_FakeProc):
    def __init__(self, rc: int | None, hang: bool = False) -> None:
        super().__init__(pid=1, returncode=None)
        self._rc = rc
        self._hang = hang

    async def wait(self) -> int:
        if self._hang and self.kill_calls == 0:
            await asyncio.sleep(3600)
        self.returncode = self._rc if self.kill_calls == 0 else 1
        return self.returncode


def _patch_taskkill(monkeypatch: pytest.MonkeyPatch, killer: _FakeKiller) -> list[tuple]:
    from src.core.platform_compat import _windows

    calls: list[tuple] = []

    async def fake_exec(*args: object, **kwargs: object) -> _FakeKiller:
        calls.append(args)
        return killer

    monkeypatch.setattr(_windows.asyncio, "create_subprocess_exec", fake_exec)
    return calls


def test_windows_kill_tree_skips_already_exited_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _windows

    calls = _patch_taskkill(monkeypatch, _FakeKiller(rc=0))
    proc = _FakeProc(returncode=0)
    asyncio.run(_windows.kill_process_tree(proc))
    assert calls == []
    assert proc.kill_calls == 0


def test_windows_kill_tree_success_does_not_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _windows

    calls = _patch_taskkill(monkeypatch, _FakeKiller(rc=0))
    proc = _FakeProc()
    asyncio.run(_windows.kill_process_tree(proc))
    assert calls and calls[0][:5] == ("taskkill", "/F", "/T", "/PID", "4242")
    assert proc.kill_calls == 0


def test_windows_kill_tree_nonzero_taskkill_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _windows

    _patch_taskkill(monkeypatch, _FakeKiller(rc=1))
    proc = _FakeProc()
    asyncio.run(_windows.kill_process_tree(proc))
    assert proc.kill_calls == 1


def test_windows_kill_tree_timeout_kills_killer_and_child(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _windows

    killer = _FakeKiller(rc=0, hang=True)
    _patch_taskkill(monkeypatch, killer)
    monkeypatch.setattr(_windows, "_TASKKILL_TIMEOUT_S", 0.05)
    proc = _FakeProc()
    asyncio.run(asyncio.wait_for(_windows.kill_process_tree(proc), timeout=5))
    assert killer.kill_calls == 1
    assert killer.returncode is not None  # killer was reaped, not leaked
    assert proc.kill_calls == 1


def test_windows_kill_tree_missing_taskkill_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _windows

    async def fake_exec(*args: object, **kwargs: object) -> object:
        raise FileNotFoundError("taskkill")

    monkeypatch.setattr(_windows.asyncio, "create_subprocess_exec", fake_exec)
    proc = _FakeProc()
    asyncio.run(_windows.kill_process_tree(proc))
    assert proc.kill_calls == 1


def test_windows_stop_handler_survives_closed_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    import signal

    from src.core.platform_compat import _windows

    handlers: dict[object, object] = {}
    monkeypatch.setattr(signal, "signal", lambda sig, h: handlers.__setitem__(sig, h))
    loop = asyncio.new_event_loop()
    loop.close()
    _windows.install_stop_handlers(loop, lambda: None)
    assert handlers
    for handler in handlers.values():
        handler(2, None)  # must not raise RuntimeError("Event loop is closed")


def _patch_posix(monkeypatch: pytest.MonkeyPatch, getpgid, killpg) -> None:
    from src.core.platform_compat import _posix

    monkeypatch.setattr(_posix.os, "getpgid", getpgid, raising=False)
    monkeypatch.setattr(_posix.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(_posix.signal, "SIGKILL", 9, raising=False)


def test_posix_kill_tree_falls_back_to_killpg_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _posix

    killed: list[tuple[int, int]] = []

    def getpgid(pid: int) -> int:
        raise ProcessLookupError(pid)

    _patch_posix(monkeypatch, getpgid, lambda pgid, sig: killed.append((pgid, sig)))
    proc = _FakeProc(pid=777)
    asyncio.run(_posix.kill_process_tree(proc))
    assert killed == [(777, 9)]
    assert proc.kill_calls == 0


def test_posix_kill_tree_falls_back_to_process_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _posix

    def fail(*_: object) -> int:
        raise ProcessLookupError()

    _patch_posix(monkeypatch, fail, fail)
    proc = _FakeProc(pid=778)
    asyncio.run(_posix.kill_process_tree(proc))
    assert proc.kill_calls == 1


def test_posix_kill_tree_skips_exited_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _posix

    killed: list[object] = []
    _patch_posix(monkeypatch, lambda pid: pid, lambda *a: killed.append(a))
    proc = _FakeProc(returncode=0)
    asyncio.run(_posix.kill_process_tree(proc))
    assert killed == []
    assert proc.kill_calls == 0


def test_windows_spawn_terminal_uses_wt_and_escapes_semicolon(monkeypatch) -> None:
    win = _backend("_windows")
    calls = []
    monkeypatch.setattr(win.shutil, "which", lambda name: "C:/wt.exe" if name == "wt.exe" else None)
    monkeypatch.setattr(win.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    win.spawn_terminal("E:/a;b", "t;1", ["claude", "attach", "62f34698"], {"PATH": "p"})
    assert calls[0][0] == ["C:/wt.exe", "-w", "new", "-d", "E:/a\\;b", "--title", "t\\;1",
                           "claude", "attach", "62f34698"]
    assert calls[0][1]["env"] == {"PATH": "p"}


def test_windows_spawn_terminal_falls_back_to_new_console(monkeypatch) -> None:
    win = _backend("_windows")
    calls = []
    monkeypatch.setattr(win.shutil, "which", lambda name: None)
    monkeypatch.setattr(win.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    win.spawn_terminal("E:/a", "t", ["claude", "attach", "62f34698"], {})
    assert calls[0][0] == ["cmd", "/k", "claude", "attach", "62f34698"]
    assert calls[0][1]["cwd"] == "E:/a" and calls[0][1]["creationflags"] & 0x10


def test_terminal_supported_flags() -> None:
    assert _backend("_windows").terminal_supported() is True
    assert _backend("_posix").terminal_supported() is False


def test_posix_terminal_unsupported() -> None:
    posix = _backend("_posix")
    assert posix.terminal_supported() is False
    with pytest.raises(NotImplementedError):
        posix.spawn_terminal("/tmp", "t", ["claude"], {})

"""Tests for src.core.run_marker — fresh start versus crash recovery."""
from __future__ import annotations

import json
import time
from pathlib import Path

from src.core import run_marker


def test_no_marker_is_a_fresh_start(tmp_path: Path) -> None:
    assert run_marker.is_fresh_start(tmp_path / "running.json", boot_time=time.time() - 100)


def test_marker_since_boot_is_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "running.json"
    run_marker.write_marker(path)
    assert not run_marker.is_fresh_start(path, boot_time=time.time() - 100)


def test_marker_from_before_boot_is_a_fresh_start(tmp_path: Path) -> None:
    path = tmp_path / "running.json"
    path.write_text(json.dumps({"pid": 1, "started_at": time.time() - 1000}))
    assert run_marker.is_fresh_start(path, boot_time=time.time() - 100)


def test_unknown_boot_time_keeps_crash_recovery(tmp_path: Path) -> None:
    path = tmp_path / "running.json"
    path.write_text(json.dumps({"pid": 1, "started_at": 1.0}))
    assert not run_marker.is_fresh_start(path, boot_time=None)


def test_unreadable_marker_counts_as_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "running.json"
    path.write_text("{not json")
    assert not run_marker.is_fresh_start(path, boot_time=time.time() - 100)


def test_clear_marker_removes_it_and_tolerates_absence(tmp_path: Path) -> None:
    path = tmp_path / "running.json"
    run_marker.write_marker(path)
    run_marker.clear_marker(path)
    assert not path.exists()
    run_marker.clear_marker(path)


def test_marker_sits_next_to_the_state_file(tmp_path: Path, monkeypatch) -> None:
    assert run_marker.marker_path(tmp_path / "state.json") == tmp_path / "running.json"
    monkeypatch.setenv("AGY_BRIDGE_STATE", str(tmp_path / "s" / "state.json"))
    assert run_marker.default_marker_path() == tmp_path / "s" / "running.json"


def test_plugin_stop_clears_the_marker(tmp_path: Path, monkeypatch) -> None:
    from src.core import control

    monkeypatch.setenv("AGY_BRIDGE_STATE", str(tmp_path / "state.json"))
    run_marker.write_marker(tmp_path / "running.json")
    monkeypatch.setattr(control.compat, "service_stop", lambda: (True, "stopped"))
    assert control._action_stop()["ok"]
    assert not (tmp_path / "running.json").exists()


def test_failed_plugin_stop_keeps_the_marker(tmp_path: Path, monkeypatch) -> None:
    from src.core import control

    monkeypatch.setenv("AGY_BRIDGE_STATE", str(tmp_path / "state.json"))
    run_marker.write_marker(tmp_path / "running.json")
    monkeypatch.setattr(control.compat, "service_stop", lambda: (False, "no task"))
    control._action_stop()
    assert (tmp_path / "running.json").exists()

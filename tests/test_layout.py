"""Package layout: the legacy `python -m src.daemon|control` entry points still work."""
import os
import subprocess
import sys


def test_daemon_shim_runs_core_main(tmp_path):
    env = {**os.environ, "AGY_BRIDGE_CONFIG": str(tmp_path / "missing.json")}
    r = subprocess.run([sys.executable, "-m", "src.daemon"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode != 0
    assert "config not found" in r.stderr
    assert "ModuleNotFoundError" not in r.stderr


def test_control_shim_exposes_core_main():
    import src.control
    import src.core.control
    assert src.control.main is src.core.control.main


def test_daemon_shim_exposes_core_main():
    import src.daemon
    import src.core.daemon
    assert src.daemon.main is src.core.daemon.main

"""Package layout: the legacy `python -m src.daemon|control` entry points still work."""
import ast
import os
import subprocess
import sys
from pathlib import Path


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


def test_core_never_imports_concrete_agents():
    allowed = ("src.core", "src.acp", "src.agents.base", "src.agents.registry")
    for path in Path("src/core").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for m in mods:
                if m.startswith("src.agents"):
                    assert m.startswith(allowed), f"{path} imports {m}"


def test_no_stale_top_level_modules():
    stale = {"agy_runner", "acp_runner", "acp_client", "acp_permissions", "agy_options", "agy_usage", "models", "turn", "commands"}
    assert not [p.stem for p in Path("src").glob("*.py") if p.stem in stale]

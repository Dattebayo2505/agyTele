"""Tests for reading a session's title from its Claude Code transcript."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from src.agents.claude import transcripts

SID = "0b6a7c2e-1d4f-4e8a-9c3b-5f2a1e7d9c40"


@pytest.fixture(autouse=True)
def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    transcripts._TITLE_CACHE.clear()


def _write(home: Path, records: list, project: str = "E--p", session_id: str = SID,
           mtime: float | None = None) -> Path:
    f = home / "projects" / project / f"{session_id}.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if mtime is not None:
        os.utime(f, (mtime, mtime))
    return f


def _user(content, **extra) -> dict:
    return {"type": "user", "message": {"role": "user", "content": content}, "sessionId": SID, **extra}


def _ai(title: str) -> dict:
    return {"type": "ai-title", "aiTitle": title, "sessionId": SID}


def test_newest_ai_title_wins_over_prompt(tmp_path: Path) -> None:
    _write(tmp_path, [
        {"type": "custom-title", "customTitle": "agyTele"},
        _user("Fix the login bug"),
        _ai("Old title"),
        {"type": "last-prompt", "lastPrompt": "something else"},
        _ai("STDISCM MCQ artifact"),
    ])
    assert transcripts.session_title(SID) == "STDISCM MCQ artifact"


def test_first_real_prompt_skips_tool_results_meta_and_wrappers(tmp_path: Path) -> None:
    _write(tmp_path, [
        {"type": "agent-name", "agentName": "agyTele"},
        "not json {",
        _user([{"type": "tool_result", "content": "x"}]),
        _user("Caveat: the messages below were generated", isMeta=True),
        _user("<command-name>/clear</command-name>"),
        _user("<local-command-stdout></local-command-stdout>"),
        _user("  Add a new feature,\n  accompanied with a telegram command  "),
        _user("Second prompt"),
    ])
    assert transcripts.session_title(SID) == "Add a new feature, accompanied with a telegram command"


def test_prompt_fallback_can_be_turned_off(tmp_path: Path) -> None:
    _write(tmp_path, [_user("Fix the login bug")])
    assert transcripts.session_title(SID, prompt_fallback=False) is None
    assert transcripts.session_title(SID) == "Fix the login bug"


@pytest.mark.parametrize("prompt, expected", [
    ("C:\\Users\\me\\AppData\\Local\\Temp\\agyTele-tree-handoff.md\n\nDon't use grilling anymore.",
     "agyTele-tree-handoff.md Don't use grilling anymore."),
    ("/home/me/notes/plan.md do this", "plan.md do this"),
    ("e:/Projects/x/spec.md", "spec.md"),
    ("Look at C:\\x\\y.md please", "Look at C:\\x\\y.md please"),
])
def test_leading_path_cut_to_basename(tmp_path: Path, prompt: str, expected: str) -> None:
    _write(tmp_path, [_user(prompt)])
    assert transcripts.session_title(SID) == expected


def test_no_transcript_or_no_title_gives_none(tmp_path: Path) -> None:
    assert transcripts.session_title(SID) is None
    _write(tmp_path, [{"type": "custom-title", "customTitle": "agyTele"}, _user([{"type": "text"}])])
    assert transcripts.session_title(SID) is None


@pytest.mark.parametrize("bad", ["", "*", "../x", "a/b", "[ab]"])
def test_unsafe_ids_rejected(tmp_path: Path, bad: str) -> None:
    _write(tmp_path, [_ai("t")])
    assert transcripts.session_title(bad) is None


def test_newest_matching_file_used(tmp_path: Path) -> None:
    _write(tmp_path, [_ai("older")], project="A", mtime=1_000_000.0)
    _write(tmp_path, [_ai("newer")], project="B", mtime=2_000_000.0)
    assert transcripts.session_title(SID) == "newer"


def test_bad_encoding_tolerated(tmp_path: Path) -> None:
    f = _write(tmp_path, [_ai("ok")])
    f.write_bytes(b"\xff\xfe garbage\n" + f.read_bytes())
    assert transcripts.session_title(SID) == "ok"


def test_cache_hit_and_invalidation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = _write(tmp_path, [_ai("first")], mtime=1_000_000.0)
    reads = []
    real = transcripts._read_title
    monkeypatch.setattr(transcripts, "_read_title", lambda p: reads.append(p) or real(p))
    assert transcripts.session_title(SID) == "first"
    assert transcripts.session_title(SID) == "first"
    assert len(reads) == 1
    _write(tmp_path, [_ai("first"), _ai("second")], mtime=1_000_001.0)
    assert transcripts.session_title(SID) == "second"
    assert len(reads) == 2
    assert f.exists()


def test_cache_is_bounded(tmp_path: Path) -> None:
    for i in range(transcripts._TITLE_CACHE_MAX + 5):
        _write(tmp_path, [_ai(f"t{i}")], session_id=f"s{i}")
        transcripts.session_title(f"s{i}")
    assert len(transcripts._TITLE_CACHE) <= transcripts._TITLE_CACHE_MAX

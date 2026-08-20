"""Tests for OKF exporter, validator, and memory module."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import pytest

from src.okf_exporter import export_to_okf_bundle, extract_okf_bundle_to_graph, safe_filename
from src.okf_validator import validate_okf_bundle
from src.okf_memory import attach_memory, validate_memory
from src.state import ChatState, State


def test_safe_filename_reserved_windows_names() -> None:
    # Windows reserved device names
    assert safe_filename("CON") == "_CON"
    assert safe_filename("con") == "_con"
    assert safe_filename("PRN") == "_PRN"
    assert safe_filename("AUX") == "_AUX"
    assert safe_filename("aux.md") == "_aux"
    assert safe_filename("NUL") == "_NUL"
    assert safe_filename("COM1") == "_COM1"
    assert safe_filename("com9") == "_com9"
    assert safe_filename("LPT1") == "_LPT1"
    assert safe_filename("lpt8") == "_lpt8"
    
    # Trailing periods and spaces
    assert safe_filename("my_concept... ") == "my_concept"
    assert safe_filename("test. ") == "test"
    assert safe_filename("CON. ") == "_CON"
    
    # Fallback for empty or non-alphanumeric
    assert safe_filename("") == "unnamed_concept"
    assert safe_filename("   ... ") == "unnamed_concept"
    assert safe_filename("???") == "unnamed_concept"
    
    # Normal labels
    assert safe_filename("User Profile Controller") == "User_Profile_Controller"


def test_extract_okf_bundle_relation_types(tmp_path: Path) -> None:
    graph_data = {
        "directed": True,
        "multigraph": False,
        "graph": {},
        "nodes": [
            {
                "id": "node_a",
                "label": "Node A (calls something in description)",
                "file_type": "code",
                "source_file": "src/a.py",
                "source_location": "L10",
                "community": 1,
                "community_name": "Core",
            },
            {
                "id": "node_b",
                "label": "Node B",
                "file_type": "code",
                "source_file": "src/b.py",
                "source_location": "L20",
                "community": 1,
                "community_name": "Core",
            },
            {
                "id": "node_c",
                "label": "Node C",
                "file_type": "code",
                "source_file": "src/c.py",
                "source_location": "L30",
                "community": 2,
                "community_name": "Utils",
            },
        ],
        "links": [
            {
                "source": "node_a",
                "target": "node_b",
                "relation": "depends_on",
                "confidence": "EXTRACTED",
            },
            {
                "source": "node_a",
                "target": "node_c",
                "relation": "imports",
                "confidence": "EXTRACTED",
            },
        ],
    }

    graph_file = tmp_path / "graph.json"
    graph_file.write_text(json.dumps(graph_data), encoding="utf-8")

    bundle_dir = tmp_path / "bundle"
    export_to_okf_bundle(graph_file, bundle_dir)

    node_a_file = bundle_dir / "concepts" / "Core" / f"{safe_filename('Node A (calls something in description)')}.md"
    assert node_a_file.exists()
    content = node_a_file.read_text(encoding="utf-8")
    assert "--(depends_on)-->" in content
    assert "--(imports)-->" in content

    extracted_graph_file = tmp_path / "extracted_graph.json"
    extract_okf_bundle_to_graph(bundle_dir, extracted_graph_file)

    extracted_data = json.loads(extracted_graph_file.read_text(encoding="utf-8"))
    links = extracted_data["links"]
    assert len(links) == 2

    rel_map = {(link["source"], link["target"]): link["relation"] for link in links}
    assert rel_map.get(("node_a", "node_b")) == "depends_on"
    assert rel_map.get(("node_a", "node_c")) == "imports"


def test_validate_okf_bundle_utf8_bom(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "bom_bundle"
    concepts_dir = bundle_dir / "concepts" / "core"
    concepts_dir.mkdir(parents=True, exist_ok=True)

    index_path = bundle_dir / "index.md"
    index_content = "\ufeff# OKF Index\n\n- [Concept 1](/concepts/core/c1.md)\n"
    index_path.write_text(index_content, encoding="utf-8-sig")

    concept_path = concepts_dir / "c1.md"
    concept_content = "\ufeff---\ntype: concept\ntitle: \"Concept 1\"\ndescription: \"Test concept with BOM\"\n---\n\n# Concept 1\nContent here.\n"
    concept_path.write_text(concept_content, encoding="utf-8-sig")

    conformant, issues = validate_okf_bundle(bundle_dir)
    assert conformant is True
    assert not any("lacks validYAML frontmatter" in issue for issue in issues)


def test_attach_memory_with_state(tmp_path: Path) -> None:
    chat_dir = tmp_path / "chat_1"
    chat_dir.mkdir(parents=True, exist_ok=True)

    state = State()
    cs = ChatState(chat_dir=str(chat_dir), turn_count=5, has_session=True, mode="architect")
    state.chats[1001] = cs

    root = attach_memory(str(chat_dir), state=state, bridge_version="0.2.0")
    assert root.exists()

    bridge_state_path = root / "concepts" / "bridge_state.md"
    assert bridge_state_path.exists()
    state_content = bridge_state_path.read_text(encoding="utf-8")
    assert "1001" in state_content
    assert "5 turns" in state_content
    assert "session=active" in state_content
    assert "mode=architect" in state_content

    valid, issues = validate_memory(str(chat_dir))
    assert valid is True
    assert issues == []


async def test_daemon_passes_state_to_attach_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.daemon import _do_turn, InboundMessage
    from src.config import Config, TelegramConfig, AgyConfig

    chat_dir = tmp_path / "chat_42"
    chat_dir.mkdir(parents=True, exist_ok=True)

    state = State()
    cs = ChatState(chat_dir=str(chat_dir))
    state.chats[42] = cs

    attached_states: list[Any] = []

    def fake_attach_memory(cd: str, st: Any, bridge_version: str = "") -> Path:
        attached_states.append(st)
        return Path(cd)

    monkeypatch.setattr("src.daemon.attach_memory", fake_attach_memory)

    async def fake_execute_agy(*args: Any, **kwargs: Any) -> tuple[str, int]:
        return "reply", 0

    monkeypatch.setattr("src.daemon.execute_agy", fake_execute_agy)

    class _FakeTG:
        async def send_chat_action(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def send_message(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def send_file(self, *args: Any, **kwargs: Any) -> None:
            pass

    msg = InboundMessage(update_id=1, chat_id=42, user_id=42, message_id=1, text="hello")
    cfg = Config(telegram=TelegramConfig(bot_token="tok", allowed_user_ids=[42]), agy=AgyConfig())

    await _do_turn(msg, _FakeTG(), cs, cfg, "/bin/true", state=state)

    assert len(attached_states) == 1
    assert attached_states[0] is state

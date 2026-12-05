"""Tests for OKF exporter, validator, and memory module."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import pytest

from src.core.okf_exporter import export_to_okf_bundle, extract_okf_bundle_to_graph, safe_filename
from src.core.okf_validator import validate_okf_bundle
from src.core.okf_memory import attach_memory, validate_memory
from src.core.state import ChatState, State


@pytest.fixture(autouse=True)
def _isolated_memory_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep okf_memory bundles out of the real ~/.antigravity during tests."""
    root = tmp_path / "memory_root"
    monkeypatch.setenv("AGY_BRIDGE_MEMORY_DIR", str(root))
    return root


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
    assert not any("lacks valid YAML frontmatter" in issue for issue in issues)


def test_attach_memory_with_state(tmp_path: Path, _isolated_memory_root: Path) -> None:
    chat_dir = tmp_path / "chat_1"
    chat_dir.mkdir(parents=True, exist_ok=True)

    state = State()
    cs = ChatState(chat_dir=str(chat_dir), turn_count=5, has_session=True, mode="architect")
    state.chats[1001] = cs

    root = attach_memory(str(chat_dir), state=state, bridge_version="0.2.0")
    assert root.exists()
    # BUG-OKF-01: the bundle lives in a bridge-owned dir, never in the workdir.
    assert root.parent == _isolated_memory_root
    assert not (chat_dir / "okf_memory").exists()

    bridge_state_path = root / "concepts" / "bridge_state.md"
    assert bridge_state_path.exists()
    state_content = bridge_state_path.read_text(encoding="utf-8")
    # Intentional change (BUG-OKF-01, §1.3): chat IDs are no longer written.
    assert "1001" not in state_content
    assert "5 turns" in state_content
    assert "session=active" in state_content
    assert "mode=architect" in state_content

    valid, issues = validate_memory(str(chat_dir), state=state)
    assert valid is True
    assert issues == []


async def test_daemon_passes_state_to_attach_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.daemon import _do_turn, InboundMessage
    from src.core.config import Config, TelegramConfig, AgyConfig

    chat_dir = tmp_path / "chat_42"
    chat_dir.mkdir(parents=True, exist_ok=True)

    state = State()
    cs = ChatState(chat_dir=str(chat_dir))
    state.chats[42] = cs

    attached_states: list[Any] = []

    def fake_attach_memory(cd: str, st: Any, bridge_version: str = "", **kwargs: Any) -> Path:
        attached_states.append(st)
        return Path(cd)

    monkeypatch.setattr("src.core.daemon.attach_memory", fake_attach_memory)

    async def fake_execute_agy(*args: Any, **kwargs: Any) -> tuple[str, int]:
        return "reply", 0

    monkeypatch.setattr("src.core.daemon.execute_agy", fake_execute_agy)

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


# ── BUG-OKF-01 regressions ───────────────────────────────────────────


def _concept(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("tags_yaml, expected", [
    ("tags: []", "default"),
    ("tags: null", "default"),
    ('tags: "solo"', "solo"),
    ("tags: 7", "default"),
    ("tags: [code, Core]", "Core"),
])
def test_extract_handles_odd_tags(tmp_path: Path, tags_yaml: str, expected: str) -> None:
    bundle = tmp_path / "b"
    _concept(
        bundle / "concepts" / "x" / "n.md",
        f"---\ntype: Concept Node\ntitle: N\n{tags_yaml}\n---\n\n# N\n",
    )
    out = tmp_path / "g.json"
    extract_okf_bundle_to_graph(bundle, out)
    nodes = json.loads(out.read_text(encoding="utf-8"))["nodes"]
    assert len(nodes) == 1
    assert nodes[0]["community_name"] == expected


def test_extract_title_containing_dashes(tmp_path: Path) -> None:
    bundle = tmp_path / "b"
    _concept(
        bundle / "concepts" / "x" / "n.md",
        '---\ntype: Concept Node\ntitle: "a --- b"\n---\n\n# Body\n\n---\n\nAfter a rule.\n',
    )
    out = tmp_path / "g.json"
    extract_okf_bundle_to_graph(bundle, out)
    nodes = json.loads(out.read_text(encoding="utf-8"))["nodes"]
    assert [n["label"] for n in nodes] == ["a --- b"]

    conformant, issues = validate_okf_bundle(bundle)
    assert conformant is True, issues


@pytest.mark.parametrize("type_yaml", ["type: null", "type: []", "type: {}", "type: 5", 'type: "  "'])
def test_validator_rejects_non_string_type(tmp_path: Path, type_yaml: str) -> None:
    bundle = tmp_path / "b"
    (bundle).mkdir()
    (bundle / "index.md").write_text("# Index\n", encoding="utf-8")
    _concept(bundle / "concepts" / "c.md", f"---\n{type_yaml}\ntitle: C\n---\n\nBody\n")
    conformant, issues = validate_okf_bundle(bundle)
    assert conformant is False
    assert any("'type'" in issue for issue in issues)


def test_validator_unclosed_frontmatter(tmp_path: Path) -> None:
    bundle = tmp_path / "b"
    bundle.mkdir()
    _concept(bundle / "concepts" / "c.md", "---\ntype: x\ntitle: C ---\nBody\n")
    conformant, issues = validate_okf_bundle(bundle)
    assert conformant is False
    assert any("unclosed" in issue for issue in issues)


def test_export_deduplicates_colliding_community_dirs(tmp_path: Path) -> None:
    graph = {
        "nodes": [
            {"id": "n1", "label": "Alpha", "file_type": "code", "community": 1, "community_name": "A/B"},
            {"id": "n2", "label": "Beta", "file_type": "code", "community": 2, "community_name": "AB"},
        ],
        "links": [{"source": "n1", "target": "n2", "relation": "calls"}],
    }
    gfile = tmp_path / "graph.json"
    gfile.write_text(json.dumps(graph), encoding="utf-8")
    bundle = tmp_path / "bundle"
    export_to_okf_bundle(gfile, bundle)

    dirs = sorted(p.name for p in (bundle / "concepts").iterdir())
    assert len(dirs) == 2
    assert dirs[0] == "AB"
    files = sorted(p.relative_to(bundle / "concepts").as_posix() for p in (bundle / "concepts").rglob("*.md"))
    assert len(files) == 2
    assert files[0].split("/")[0] != files[1].split("/")[0]

    out = tmp_path / "g.json"
    extract_okf_bundle_to_graph(bundle, out)
    links = json.loads(out.read_text(encoding="utf-8"))["links"]
    assert [(lk["source"], lk["target"], lk["relation"]) for lk in links] == [("n1", "n2", "calls")]


def test_export_keeps_unicode_readable(tmp_path: Path) -> None:
    graph = {"nodes": [{"id": "u", "label": "Привет", "file_type": "document"}], "links": []}
    gfile = tmp_path / "graph.json"
    gfile.write_text(json.dumps(graph), encoding="utf-8")
    bundle = tmp_path / "bundle"
    export_to_okf_bundle(gfile, bundle)
    concept = next((bundle / "concepts").rglob("*.md")).read_text(encoding="utf-8")
    assert "title: Привет" in concept


def test_attach_memory_isolates_chats(tmp_path: Path, _isolated_memory_root: Path) -> None:
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    state = State()
    state.chats[111] = ChatState(chat_dir=str(dir_a), turn_count=3, mode="plan")
    state.chats[-222] = ChatState(chat_dir=str(dir_b), turn_count=9, mode="auto")

    root_a = attach_memory(str(dir_a), state, chat_id=111)
    root_b = attach_memory(str(dir_b), state, chat_id=-222)

    assert root_a != root_b
    text_a = (root_a / "concepts" / "bridge_state.md").read_text(encoding="utf-8")
    text_b = (root_b / "concepts" / "bridge_state.md").read_text(encoding="utf-8")
    assert "3 turns" in text_a and "9 turns" not in text_a
    assert "9 turns" in text_b and "3 turns" not in text_b
    for root in (root_a, root_b):
        for f in root.rglob("*.md"):
            body = f.read_text(encoding="utf-8")
            assert "111" not in body and "222" not in body
    assert not dir_a.exists() and not dir_b.exists()


def test_attach_memory_reports_real_version_and_caps_log(
    tmp_path: Path, _isolated_memory_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.core.okf_memory as okf_memory

    monkeypatch.setattr(okf_memory, "MAX_LOG_ENTRIES", 3)
    state = State()
    state.chats[5] = ChatState(chat_dir=str(tmp_path / "c"))
    for _ in range(6):
        root = attach_memory(str(tmp_path / "c"), state, chat_id=5)

    version = (Path(okf_memory.__file__).resolve().parents[2] / "VERSION").read_text(encoding="utf-8").strip()
    cfg_text = (root / "concepts" / "bridge_config.md").read_text(encoding="utf-8")
    assert f"Version: {version}" in cfg_text
    assert "Gemini_to_im_bot" not in cfg_text

    log = (root / "log.md").read_text(encoding="utf-8")
    assert log.startswith("# Memory Change Log")
    assert log.count("\n## ") == 3
    assert not list(root.glob("*.tmp.*"))

"""Tests for src.core.project_tree: git status parsing, folder scanning and the HTML page."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from src.core.project_tree import (
    GitInfo, Node, Scan, build_tree_html, human_size, parse_porcelain, read_git, render_html, scan,
)
from src.core.tree_page import PAGE_TEMPLATE


def test_parse_porcelain_maps_codes_and_skips_deletions() -> None:
    raw = (
        b" M src/a.py\0"
        b"A  src/new.py\0"
        b"?? notes.txt\0"
        b"!! config.json\0"
        b"!! build/\0"
        b" D gone.py\0"
        b"R  dst.py\0src.py\0"
        b"?? dir with space/f.txt\0"
    )
    assert parse_porcelain(raw) == {
        "src/a.py": "M",
        "src/new.py": "M",
        "notes.txt": "U",
        "config.json": "I",
        "build/": "I",
        "dst.py": "M",
        "dir with space/f.txt": "U",
    }


def _write(root: Path, rel: str, text: str = "x") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _names(node: Node) -> list[str]:
    return [c.name for c in node.children]


def test_scan_lists_folders_first_and_skips_bulky_folders(tmp_path: Path) -> None:
    _write(tmp_path, "b.txt", "hello")
    _write(tmp_path, "A.md")
    _write(tmp_path, "src/core/x.py")
    _write(tmp_path, "node_modules/pkg/index.js")
    _write(tmp_path, ".venv/lib.py")
    _write(tmp_path, "src/__pycache__/x.pyc")
    (tmp_path / ".git").mkdir()

    result = scan(tmp_path)

    assert _names(result.tree) == ["src", "A.md", "b.txt"]
    assert _names(result.tree.children[0]) == ["core"]
    assert result.tree.children[2].size == 5
    assert result.skipped == [".git", ".venv", "__pycache__", "node_modules"]
    assert result.truncated is False


def test_scan_shows_nested_repo_as_one_closed_row(tmp_path: Path) -> None:
    _write(tmp_path, ".claude/worktrees/feat/.git", "gitdir: elsewhere")
    _write(tmp_path, ".claude/worktrees/feat/src/big.py")

    feat = scan(tmp_path).tree.children[0].children[0].children[0]

    assert feat.name == "feat"
    assert feat.nested_repo is True
    assert feat.children == []


def test_scan_marks_git_state_and_ignored_folders_cascade(tmp_path: Path) -> None:
    _write(tmp_path, "src/a.py")
    _write(tmp_path, "src/b.py")
    _write(tmp_path, "new.txt")
    _write(tmp_path, ".env")
    _write(tmp_path, "build/out/app.js")
    statuses = {"src/a.py": "M", "new.txt": "U", ".env": "I", "build/": "I"}

    tree = scan(tmp_path, statuses=statuses).tree
    by_name = {c.name: c for c in tree.children}

    assert [c.git for c in by_name["src"].children] == ["M", ""]
    assert by_name["new.txt"].git == "U"
    assert by_name[".env"].git == "I"
    build = by_name["build"]
    assert build.git == "I"
    assert build.children[0].git == "I"
    assert build.children[0].children[0].git == "I"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    _git(tmp_path, "init", "-q", "-b", "trunk")
    _write(tmp_path, ".gitignore", "*.log\n")
    _write(tmp_path, "app/main.py", "v1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    _write(tmp_path, "app/main.py", "v2")
    _write(tmp_path, "app/new.py")
    _write(tmp_path, "app/debug.log")
    return tmp_path


def test_read_git_reports_branch_and_statuses_relative_to_root(repo: Path) -> None:
    info = read_git(repo / "app")

    assert info is not None
    assert info.branch == "trunk"
    assert info.statuses == {"main.py": "M", "new.py": "U", "debug.log": "I"}


def test_read_git_returns_none_outside_a_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Test temp dirs live inside this repo's checkout; the ceiling stops git finding it.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert read_git(tmp_path) is None


def _page_data(html: str) -> dict:
    start = html.index("const DATA = ") + len("const DATA = ")
    return json.JSONDecoder().raw_decode(html, start)[0]


def test_render_html_keeps_hostile_names_inside_the_data() -> None:
    # Built by hand: Windows refuses "<" and ">" in real file names.
    tree = Node("<b>proj", True, children=[
        Node("</script><img src=x onerror=alert(1)>.txt", False, size=1),
        Node("__TREE_DATA__.md", False, size=1),
    ])

    html = render_html(Scan(tree, False, []), git=None, generated="2026-12-08 14:32")

    assert html.lower().count("</script") == PAGE_TEMPLATE.lower().count("</script")
    assert "<title>&lt;b&gt;proj</title>" in html
    names = [c["n"] for c in _page_data(html)["tree"]["c"]]
    assert names == ["</script><img src=x onerror=alert(1)>.txt", "__TREE_DATA__.md"]
    assert "http://" not in html and "https://" not in html


def test_render_html_embeds_counts_branch_and_git_codes(tmp_path: Path) -> None:
    _write(tmp_path, "src/a.py", "12345")
    _write(tmp_path, "src/b.py", "1")
    _write(tmp_path, ".env", "12")
    (tmp_path / "wt").mkdir()
    _write(tmp_path, "wt/.git", "x")
    (tmp_path / "node_modules").mkdir()
    git = GitInfo(branch="develop", statuses={"src/a.py": "M", ".env": "I"})
    result = scan(tmp_path, statuses=git.statuses)

    data = _page_data(render_html(result, git=git, generated="2026-12-08 14:32"))

    assert data["meta"] == {
        "root": tmp_path.name, "branch": "develop", "generated": "2026-12-08 14:32",
        "folders": 2, "files": 3, "bytes": 8, "git": True, "truncated": False,
        "skipped": ["node_modules"], "counts": {"M": 1, "U": 0, "I": 1},
    }
    assert data["tree"]["c"] == [
        {"n": "src", "d": 1, "c": [{"n": "a.py", "s": 5, "g": "M"}, {"n": "b.py", "s": 1}]},
        {"n": "wt", "d": 1, "r": 1, "c": []},
        {"n": ".env", "s": 2, "g": "I"},
    ]


def test_render_html_without_git_has_no_branch_or_badges(tmp_path: Path) -> None:
    _write(tmp_path, "a.txt")

    meta = _page_data(render_html(scan(tmp_path), git=None, generated="x"))["meta"]

    assert meta["git"] is False
    assert meta["branch"] is None


def test_build_tree_html_writes_a_named_temp_file(repo: Path) -> None:
    out = build_tree_html(repo / "app", now=datetime(2026, 12, 8, 14, 32))
    try:
        assert out.path.name == "app-tree-20261208-1432.html"
        assert (out.folders, out.files, out.bytes, out.branch) == (0, 3, 4, "trunk")
        meta = _page_data(out.path.read_text(encoding="utf-8"))["meta"]
        assert meta["generated"] == "2026-12-08 14:32"
        assert meta["counts"] == {"M": 1, "U": 1, "I": 1}
    finally:
        shutil.rmtree(out.path.parent)


def test_render_html_survives_names_that_are_not_valid_unicode() -> None:
    # Windows allows lone surrogates in names; they must not break writing the page as UTF-8.
    tree = Node("proj\udc80", True, children=[Node("bad\udc80name.txt", False)])

    page = render_html(Scan(tree, False, []), git=None, generated="x")

    page.encode("utf-8")
    assert _page_data(page)["tree"]["c"][0]["n"] == "bad\udc80name.txt"


def test_build_tree_html_leaves_no_temp_folder_when_the_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    monkeypatch.setattr("tempfile.mkdtemp", lambda prefix="": str(out_dir))

    def disk_full(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", disk_full)

    with pytest.raises(OSError):
        build_tree_html(tmp_path / "missing-is-fine")
    assert not out_dir.exists()


def test_human_size() -> None:
    assert [human_size(n) for n in (0, 1023, 1536, 5 * 1024 * 1024, 3 * 1024 ** 3)] == [
        "0 B", "1023 B", "1.5 KB", "5.0 MB", "3.0 GB",
    ]


def test_scan_stops_at_the_limit_and_says_so(tmp_path: Path) -> None:
    for i in range(5):
        _write(tmp_path, f"f{i}.txt")

    result = scan(tmp_path, limit=3)

    assert result.truncated is True
    assert len(result.tree.children) == 3
    assert _names(result.tree) == sorted(_names(result.tree))


def test_scan_does_not_follow_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write(outside, "secret/deep.txt")
    proj = tmp_path / "proj"
    proj.mkdir()
    try:
        os.symlink(outside, proj / "link", target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            pytest.skip("symlinks unavailable")
        import _winapi  # junctions need no extra rights on Windows

        _winapi.CreateJunction(str(outside), str(proj / "link"))

    link = scan(proj).tree.children[0]

    assert link.name == "link"
    assert link.is_dir is False
    assert link.children == []

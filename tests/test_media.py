"""Edge-case tests for src/media.py."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from src.core.media import (
    ALLOWED_DOC_MIMES,
    INBOX_DIR_NAME,
    MAX_FILE_SIZE,
    MAX_PHOTO_SIZE,
    build_media_prompt,
    clean_inbox,
    is_allowed_document,
    is_allowed_image,
    list_inbox,
    save_to_inbox,
)


class _FakeTG:
    def __init__(self, *, get_file_data: bytes = b"", get_file_error: Exception | None = None) -> None:
        self.sent: list[tuple[int, str]] = []
        self._data = get_file_data
        self._error = get_file_error
        self.get_file_calls: list[str] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int | None:
        self.sent.append((chat_id, text))
        return None

    async def get_file(self, file_id: str) -> bytes:
        self.get_file_calls.append(file_id)
        if self._error:
            raise self._error
        return self._data


class _FakeMsg:
    def __init__(
        self,
        text: str = "",
        chat_id: int = 42,
        photo: list[dict] | None = None,
        document: dict | None = None,
        message_thread_id: int | None = None,
    ) -> None:
        self.text = text
        self.chat_id = chat_id
        self.user_id = 99
        self.photo = photo
        self.document = document
        self.message_thread_id = message_thread_id


class _FakeState:
    def __init__(self, chat_dir: str = "/tmp", photo_enabled: bool = True) -> None:
        self.chat_dir = chat_dir
        self.photo_enabled = photo_enabled


class _FakeCfg:
    pass


# ── MIME validation edge cases ────────────────────────────────────


def test_empty_mime_rejected() -> None:
    assert is_allowed_image("") is False


def test_none_filename_ok() -> None:
    assert is_allowed_document("text/plain", "") is True  # MIME trusted


def test_double_extension() -> None:
    """tar.gz is .gz — rejected unless MIME is trusted."""
    assert is_allowed_document("application/gzip", "archive.tar.gz") is False


def test_uppercase_extension() -> None:
    assert is_allowed_document("application/octet-stream", "README.MD") is True


def test_no_extension() -> None:
    assert is_allowed_document("application/octet-stream", "Dockerfile") is False


def test_hidden_file_dotfile_no_extension() -> None:
    assert is_allowed_document("text/plain", ".env") is True  # MIME trusted
    assert is_allowed_document("application/octet-stream", ".env") is False  # no ext


def test_xml_in_allowlist() -> None:
    assert is_allowed_document("application/xml", "data.xml") is True


def test_csv_in_allowlist() -> None:
    assert is_allowed_document("text/csv", "data.csv") is True


def test_html_in_allowlist() -> None:
    assert is_allowed_document("text/html", "page.html") is True


def test_all_mime_allowlist_self_consistent() -> None:
    for mime in ALLOWED_DOC_MIMES:
        assert is_allowed_document(mime, f"test{os.extsep}bin") is True


# ── save_to_inbox edge cases ──────────────────────────────────────


def test_save_to_inbox_creates_dir(tmp_path: Path) -> None:
    path = save_to_inbox(str(tmp_path), "test.py", b"print(1)")
    assert path.exists()
    assert path.read_bytes() == b"print(1)"
    assert path.parent.name == INBOX_DIR_NAME


def test_save_to_inbox_unique_names(tmp_path: Path) -> None:
    a = save_to_inbox(str(tmp_path), "f.py", b"a")
    time.sleep(0.02)
    b = save_to_inbox(str(tmp_path), "g.py", b"b")
    assert a != b
    assert a.name.startswith(tuple("0123456789"))
    assert b.name.startswith(tuple("0123456789"))


def test_save_to_inbox_empty_file(tmp_path: Path) -> None:
    path = save_to_inbox(str(tmp_path), "empty.txt", b"")
    assert path.exists()
    assert path.read_bytes() == b""


# ── clean_inbox edge cases ────────────────────────────────────────


def test_clean_inbox_nonexistent_dir() -> None:
    assert clean_inbox("/tmp/nonexistent-inbox-xyz") == 0


def test_clean_inbox_removes_old_files(tmp_path: Path) -> None:
    wd = str(tmp_path)
    path = save_to_inbox(wd, "old.py", b"x")
    old_mtime = time.time() - 25 * 3600
    os.utime(path, (old_mtime, old_mtime))
    removed = clean_inbox(wd, max_age_hours=24)
    assert removed == 1
    assert not path.exists()


def test_clean_inbox_keeps_new_files(tmp_path: Path) -> None:
    wd = str(tmp_path)
    path = save_to_inbox(wd, "new.py", b"x")
    removed = clean_inbox(wd, max_age_hours=24)
    assert removed == 0
    assert path.exists()


# ── list_inbox edge cases ─────────────────────────────────────────


def test_list_inbox_empty_dir(tmp_path: Path) -> None:
    assert list_inbox(str(tmp_path / "nonexistent")) == []


def test_list_inbox_respects_limit(tmp_path: Path) -> None:
    wd = str(tmp_path)
    for i in range(10):
        save_to_inbox(wd, f"f{i}.py", b"x")
        time.sleep(0.01)
    files = list_inbox(wd, limit=3)
    assert len(files) == 3


# ── build_media_prompt edge cases ─────────────────────────────────


async def test_prompt_text_only() -> None:
    tg = _FakeTG()
    msg = _FakeMsg(text="hello")
    result = await build_media_prompt(msg, tg, _FakeState(), _FakeCfg())
    assert result is not None
    assert result.startswith("hello")


async def test_prompt_photo_disabled() -> None:
    tg = _FakeTG()
    msg = _FakeMsg(text="", photo=[{"file_id": "abc", "file_size": 100}])
    state = _FakeState(photo_enabled=False)
    result = await build_media_prompt(msg, tg, state, _FakeCfg())
    assert result is None


async def test_prompt_photo_too_large() -> None:
    tg = _FakeTG()
    msg = _FakeMsg(photo=[{"file_id": "abc", "file_size": MAX_PHOTO_SIZE + 1}])
    result = await build_media_prompt(msg, tg, _FakeState(), _FakeCfg())
    assert result is None
    assert any("too large" in s.lower() for _, s in tg.sent)


async def test_prompt_document_too_large() -> None:
    tg = _FakeTG()
    msg = _FakeMsg(
        document={
            "file_id": "abc",
            "file_name": "big.pdf",
            "mime_type": "application/pdf",
            "file_size": MAX_FILE_SIZE + 1,
        }
    )
    result = await build_media_prompt(msg, tg, _FakeState(), _FakeCfg())
    assert result is None
    assert any("too large" in s.lower() for _, s in tg.sent)


async def test_prompt_document_unsupported_mime() -> None:
    tg = _FakeTG()
    msg = _FakeMsg(
        document={
            "file_id": "abc",
            "file_name": "bad.exe",
            "mime_type": "application/x-msdownload",
            "file_size": 100,
        }
    )
    result = await build_media_prompt(msg, tg, _FakeState(), _FakeCfg())
    assert result is None
    assert any("unsupported" in s.lower() for _, s in tg.sent)


async def test_prompt_document_injects_path(tmp_path: Path) -> None:
    tg = _FakeTG(get_file_data=b"contents")
    msg = _FakeMsg(
        text="check this",
        document={
            "file_id": "xyz",
            "file_name": "lib.py",
            "mime_type": "text/x-python",
            "file_size": 100,
        },
    )
    result = await build_media_prompt(msg, tg, _FakeState(str(tmp_path)), _FakeCfg())
    assert result is not None
    assert "check this" in result
    assert "[File:" in result
    assert ".bridge-inbox" in result


async def test_prompt_download_error_reported(tmp_path: Path) -> None:
    tg = _FakeTG(get_file_error=RuntimeError("network down"))
    msg = _FakeMsg(
        document={
            "file_id": "xyz",
            "file_name": "lib.py",
            "mime_type": "text/x-python",
            "file_size": 100,
        }
    )
    result = await build_media_prompt(msg, tg, _FakeState(str(tmp_path)), _FakeCfg())
    assert result is None
    assert any("upload error" in s.lower() for _, s in tg.sent)


async def test_prompt_both_text_and_media(tmp_path: Path) -> None:
    tg = _FakeTG(get_file_data=b"data")
    msg = _FakeMsg(text="analyze", photo=[{"file_id": "p1", "file_size": 100}])
    result = await build_media_prompt(msg, tg, _FakeState(str(tmp_path)), _FakeCfg())
    assert result is not None
    assert result.startswith("analyze [Photo:")

@pytest.mark.parametrize(
    "hostile",
    [
        "../evil.txt",
        "../../evil.txt",
        # The {ts}_ prefix absorbs one level, so three '..' are needed to
        # climb out of the inbox. Two only reach the inbox itself, which is
        # why a weaker case here would pass against vulnerable code.
        "../../../evil.txt",
        "../../../../evil.txt",
        "..\\..\\..\\evil.txt",
        "/etc/passwd",
        "C:\\Windows\\System32\\evil.txt",
        "....//....//evil.txt",
    ],
)
def test_save_to_inbox_blocks_path_traversal(tmp_path, hostile: str) -> None:
    """file_name comes straight from Telegram — it must not escape the inbox."""
    from src.core.media import INBOX_DIR_NAME, save_to_inbox

    workdir = tmp_path / "chat"
    workdir.mkdir()
    inbox = (workdir / INBOX_DIR_NAME).resolve()

    dest = save_to_inbox(str(workdir), hostile, b"x")

    assert dest.resolve().parent == inbox, (
        f"{hostile!r} escaped the inbox to {dest.resolve()}"
    )
    assert not (workdir / "evil.txt").exists()
    assert not (tmp_path / "evil.txt").exists()


def test_save_to_inbox_strips_directory_separators(tmp_path) -> None:
    from src.core.media import INBOX_DIR_NAME, save_to_inbox

    dest = save_to_inbox(str(tmp_path), "a/b\\c.txt", b"x")
    assert dest.resolve().parent == (tmp_path / INBOX_DIR_NAME).resolve()
    assert "/" not in dest.name and "\\" not in dest.name


def test_save_to_inbox_rewrites_windows_reserved_names(tmp_path) -> None:
    """CON, NUL, COM1... are device names on Windows and cannot be files."""
    from src.core.media import save_to_inbox

    dest = save_to_inbox(str(tmp_path), "NUL.txt", b"x")
    assert dest.exists()
    assert dest.read_bytes() == b"x"


def test_save_to_inbox_strips_illegal_windows_characters(tmp_path) -> None:
    from src.core.media import save_to_inbox

    dest = save_to_inbox(str(tmp_path), 'we:ir"d<na>me|?.txt', b"x")
    assert dest.exists()
    for ch in ':"<>|?*':
        assert ch not in dest.name


def test_save_to_inbox_handles_empty_and_dot_names(tmp_path) -> None:
    from src.core.media import save_to_inbox

    for name in ("", ".", "..", "   ", "..."):
        dest = save_to_inbox(str(tmp_path), name, b"x")
        assert dest.exists()
        assert dest.name not in (".", "..")


# ── Output file detection & URI normalization tests ────────────────

def test_normalize_file_uri_decodes_percent_encoding(tmp_path: Path) -> None:
    from src.core.media import normalize_file_uri

    target = tmp_path / "my document with spaces.pdf"
    target.write_bytes(b"content")

    # file:/// URL with percent encoding
    uri = f"file:///{target.as_posix().replace(' ', '%20')}"
    normalized = normalize_file_uri(uri)
    assert normalized is not None
    assert normalized.resolve() == target.resolve()


def test_normalize_file_uri_strips_fragments(tmp_path: Path) -> None:
    from src.core.media import normalize_file_uri

    target = tmp_path / "code.py"
    target.write_text("print(1)", encoding="utf-8")

    uri = f"file:///{target.as_posix()}#L10-L20"
    normalized = normalize_file_uri(uri)
    assert normalized is not None
    assert normalized.resolve() == target.resolve()


def test_normalize_file_uri_relative_path(tmp_path: Path) -> None:
    from src.core.media import normalize_file_uri

    target = tmp_path / "sub" / "output.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"png")

    normalized = normalize_file_uri("sub/output.png", workdir=tmp_path)
    assert normalized is not None
    assert normalized.resolve() == target.resolve()


def test_detect_output_files_markdown_images_and_links(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    img = tmp_path / "chart.png"
    img.write_bytes(b"image")
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"pdf")

    text = f"Here is the report: [Report](file:///{doc.as_posix()})\nAnd chart: ![Chart](file:///{img.as_posix()})"
    detected = detect_output_files(text, workdir=tmp_path)

    assert len(detected) == 2
    assert detected[0].resolve() == doc.resolve()
    assert detected[1].resolve() == img.resolve()


def test_detect_output_files_raw_paths(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    f1 = tmp_path / "data.csv"
    f1.write_text("a,b,c", encoding="utf-8")

    text = f"Saved results to {str(f1)} for your review."
    detected = detect_output_files(text, workdir=tmp_path)

    assert len(detected) == 1
    assert detected[0].resolve() == f1.resolve()


def test_detect_output_files_filters_nonexistent_and_oversized(tmp_path: Path, monkeypatch) -> None:
    from src.core.media import detect_output_files

    valid = tmp_path / "valid.txt"
    valid.write_text("small", encoding="utf-8")

    oversized = tmp_path / "huge.bin"
    oversized.write_bytes(b"huge")

    oversized_name = oversized.name
    import os
    orig_stat = os.stat
    def mock_stat(path, *args, **kwargs):
        st = orig_stat(path, *args, **kwargs)
        try:
            if str(path).endswith(oversized_name):
                class StatResult:
                    st_size = 55 * 1024 * 1024
                    st_mode = st.st_mode
                return StatResult()
        except Exception:
            pass
        return st
    monkeypatch.setattr(os, "stat", mock_stat)

    text = f"Files: file:///{valid.as_posix()} file:///{oversized.as_posix()} file:///nonexistent/file.png"
    detected = detect_output_files(text, workdir=tmp_path)

    assert len(detected) == 1
    assert detected[0].resolve() == valid.resolve()


def test_detect_output_files_deduplicates_preserving_order(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    f1 = tmp_path / "first.png"
    f1.write_bytes(b"1")
    f2 = tmp_path / "second.png"
    f2.write_bytes(b"2")

    text = f"See {str(f1)} and {str(f2)} and again [First](file:///{f1.as_posix()})"
    detected = detect_output_files(text, workdir=tmp_path)

    assert len(detected) == 2
    assert detected[0].resolve() == f1.resolve()
    assert detected[1].resolve() == f2.resolve()


def test_detect_output_files_ignores_http_urls(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    text = "Visit https://example.com/image.png or http://test.org/doc.pdf"
    detected = detect_output_files(text, workdir=tmp_path)
    assert detected == []


def test_detect_output_files_with_parentheses_and_spaces(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    complex_file = tmp_path / "SS_2026-08-20-(15-44)-3842 (copy) [1].png"
    complex_file.write_bytes(b"screenshot data")

    text = f"Saved file to [Screenshot](file:///{complex_file.as_posix()})"
    detected = detect_output_files(text, workdir=tmp_path)

    assert len(detected) == 1
    assert detected[0].resolve() == complex_file.resolve()


def test_detect_output_files_sandboxing_blocks_traversal(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    workdir = tmp_path / "workspace"
    workdir.mkdir()
    inside_file = workdir / "result.txt"
    inside_file.write_text("ok inside", encoding="utf-8")

    outside_file = tmp_path / "secret.env"
    outside_file.write_text("SECRET=123", encoding="utf-8")

    text = f"Inside: {inside_file.as_posix()} | Outside: {outside_file.as_posix()} | Traversal: [leak](../secret.env)"
    detected = detect_output_files(text, workdir=workdir)

    assert len(detected) == 1
    assert detected[0].resolve() == inside_file.resolve()


def test_detect_output_files_requires_workdir(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    f = tmp_path / "result.txt"
    f.write_text("data", encoding="utf-8")
    assert detect_output_files(f.as_posix(), workdir="") == []



# ── BUG-MED-01 regressions: never auto-send secrets or empty files ────


@pytest.mark.parametrize("text_fmt", [
    "Updated `config.json` for you.",
    "See [cfg](config.json).",
    "Wrote [env](.env) and [envlocal](.env.local).",
    "Look at [git](.git/config).",
    "Key: [k](server.pem) and [k2](deploy.key)",
    "State: [s](state.json)",
    "Inbox: [i](.bridge-inbox/upload.png)",
    "Memory: [m](okf_memory/index.md)",
])
def test_detect_output_files_blocks_sensitive_paths(tmp_path: Path, text_fmt: str) -> None:
    from src.core.media import detect_output_files

    for rel in ("config.json", ".env", ".env.local", ".git/config", "server.pem",
                "deploy.key", "state.json", ".bridge-inbox/upload.png", "okf_memory/index.md"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("TOKEN=123456:SECRET", encoding="utf-8")

    assert detect_output_files(text_fmt, workdir=tmp_path) == []


def test_detect_output_files_skips_zero_byte_files(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    (tmp_path / "__init__.py").write_bytes(b"")
    (tmp_path / "empty.png").write_bytes(b"")
    text = "Created `__init__.py`, [init](__init__.py) and [img](empty.png)"
    assert detect_output_files(text, workdir=tmp_path) == []


def test_detect_output_files_backticks_need_artifact_extension(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    (tmp_path / "helpers.py").write_text("x = 1", encoding="utf-8")
    (tmp_path / "chart.png").write_bytes(b"png")
    detected = detect_output_files("Edited `helpers.py`; result in `chart.png`.", workdir=tmp_path)
    assert [p.name for p in detected] == ["chart.png"]


@pytest.mark.skipif(os.name == "nt", reason="Windows filesystems are case-insensitive")
def test_detect_output_files_case_sensitive_on_posix(tmp_path: Path) -> None:
    from src.core.media import detect_output_files

    upper = tmp_path / "Report.png"
    lower = tmp_path / "report.png"
    upper.write_bytes(b"A")
    lower.write_bytes(b"b")
    detected = detect_output_files(f"[a]({upper}) [b]({lower})", workdir=tmp_path)
    assert detected == [upper.resolve(), lower.resolve()]


# ── BUG-MED-02 regressions: URI/path normalization ───────────────────


def test_normalize_rejects_drive_relative_path(tmp_path: Path) -> None:
    from src.core.media import detect_output_files, normalize_file_uri

    assert normalize_file_uri("E:relative.txt", workdir=tmp_path) is None
    assert normalize_file_uri("C:rel.txt", workdir=tmp_path) is None
    assert detect_output_files("see [x](E:rel.txt)", workdir=tmp_path) == []


def test_normalize_file_uri_localhost_case_insensitive(tmp_path: Path) -> None:
    from src.core.media import normalize_file_uri

    target = tmp_path / "out.txt"
    target.write_text("x", encoding="utf-8")
    posix = target.as_posix()
    for host in ("localhost", "LOCALHOST", "LocalHost"):
        uri = f"file://{host}" + (posix if posix.startswith("/") else "/" + posix)
        got = normalize_file_uri(uri)
        assert got is not None and got.resolve() == target.resolve(), uri


def test_raw_path_keeps_hash_and_question_mark(tmp_path: Path) -> None:
    from src.core.media import detect_output_files, normalize_file_uri

    target = tmp_path / "issue#1.txt"
    target.write_text("x", encoding="utf-8")
    got = normalize_file_uri("issue#1.txt", workdir=tmp_path)
    assert got is not None and got.resolve() == target.resolve()
    assert detect_output_files("[i](issue#1.txt)", workdir=tmp_path) == [target.resolve()]


def test_file_uri_tries_exact_name_before_fragment_strip(tmp_path: Path) -> None:
    from src.core.media import normalize_file_uri

    hashed = tmp_path / "notes#2.md"
    hashed.write_text("x", encoding="utf-8")
    plain = tmp_path / "code.py"
    plain.write_text("x", encoding="utf-8")
    p1 = normalize_file_uri(f"file:///{hashed.as_posix().lstrip('/')}")
    p2 = normalize_file_uri(f"file:///{plain.as_posix().lstrip('/')}#L3")
    assert p1 is not None and p1.resolve() == hashed.resolve()
    assert p2 is not None and p2.resolve() == plain.resolve()


def test_raw_path_preserves_balanced_trailing_paren(tmp_path: Path) -> None:
    from src.core.media import normalize_file_uri

    target = tmp_path / "report_(1).pdf"
    target.write_bytes(b"%PDF")
    for cand in ("report_(1).pdf", "report_(1).pdf)", "`report_(1).pdf`"):
        got = normalize_file_uri(cand, workdir=tmp_path)
        assert got is not None and got.resolve() == target.resolve(), cand


def test_posix_regex_covers_more_roots() -> None:
    from src.core.media import _POSIX_PATH_RE

    for root in ("/root/x.png", "/srv/a.csv", "/mnt/d/b.pdf", "/Volumes/USB/c.mp4"):
        assert _POSIX_PATH_RE.search(f"saved to {root}"), root


# ── BUG-MED-02 regressions: inbox ────────────────────────────────────


def test_save_to_inbox_same_tick_does_not_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.core.media as media

    monkeypatch.setattr(media.time, "time_ns", lambda: 1_700_000_000_000_000_000)
    a = save_to_inbox(str(tmp_path), "same.txt", b"first")
    b = save_to_inbox(str(tmp_path), "same.txt", b"second")
    assert a != b
    assert a.read_bytes() == b"first"
    assert b.read_bytes() == b"second"


def test_list_inbox_skips_subdirs_and_broken_symlinks(tmp_path: Path) -> None:
    wd = str(tmp_path)
    save_to_inbox(wd, "real.txt", b"x")
    inbox = tmp_path / INBOX_DIR_NAME
    (inbox / "subdir").mkdir()
    try:
        os.symlink(inbox / "missing-target", inbox / "dangling")
    except (OSError, NotImplementedError):
        pass  # symlinks need privileges on Windows; the subdir case still runs
    listed = list_inbox(wd)
    assert len(listed) == 1
    assert "real.txt" in listed[0]


def test_safe_filename_reserved_name_with_space_and_truncation() -> None:
    from src.core.media import _safe_filename

    assert _safe_filename("CON .txt").startswith("_")
    assert _safe_filename("nul.tar.gz").startswith("_")
    long = _safe_filename(("a" * 118) + ". .pdf")
    assert len(long) <= 120
    assert not long.endswith((".", " "))
    assert long.endswith(".pdf")
    cut = _safe_filename("b" * 119 + ". x")
    assert not cut.endswith((".", " "))


@pytest.mark.parametrize("name, mime", [
    ("a.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("a.doc", "application/msword"),
    ("a.dotx", "application/octet-stream"),
    ("a.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ("a.ppt", "application/vnd.ms-powerpoint"),
    ("a.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("a.xls", "application/vnd.ms-excel"),
    ("a.odt", "application/vnd.oasis.opendocument.text"),
    ("a.odp", "application/vnd.oasis.opendocument.presentation"),
    ("a.ods", "application/vnd.oasis.opendocument.spreadsheet"),
    ("scan.png", "image/png"),
    ("photo.jpg", "application/octet-stream"),
    ("song.mp3", "audio/mpeg"),
    ("clip.mp4", "video/mp4"),
])
def test_office_image_and_av_documents_allowed(name: str, mime: str) -> None:
    assert is_allowed_document(mime, name) is True


async def test_document_with_null_file_size_is_downloaded(tmp_path: Path) -> None:
    tg = _FakeTG(get_file_data=b"data")
    msg = _FakeMsg(document={"file_id": "d1", "file_name": "a.txt", "mime_type": "text/plain", "file_size": None})
    result = await build_media_prompt(msg, tg, _FakeState(str(tmp_path)), _FakeCfg())
    assert result is not None and "[File:" in result


async def test_photo_with_null_file_size_is_downloaded(tmp_path: Path) -> None:
    tg = _FakeTG(get_file_data=b"img")
    msg = _FakeMsg(photo=[{"file_id": "p1", "file_size": None}, {"file_id": "p2"}])
    result = await build_media_prompt(msg, tg, _FakeState(str(tmp_path)), _FakeCfg())
    assert result is not None and "[Photo:" in result


async def test_oversized_download_rejected_after_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.core.media as media

    monkeypatch.setattr(media, "MAX_FILE_SIZE", 10)
    monkeypatch.setattr(media, "MAX_PHOTO_SIZE", 10)
    tg = _FakeTG(get_file_data=b"x" * 11)
    doc = _FakeMsg(document={"file_id": "d", "file_name": "a.txt", "mime_type": "text/plain"})
    assert await build_media_prompt(doc, tg, _FakeState(str(tmp_path)), _FakeCfg()) is None
    photo = _FakeMsg(photo=[{"file_id": "p"}])
    assert await build_media_prompt(photo, tg, _FakeState(str(tmp_path)), _FakeCfg()) is None
    assert sum("too large" in s.lower() for _, s in tg.sent) == 2
    assert not (tmp_path / INBOX_DIR_NAME).exists() or not any((tmp_path / INBOX_DIR_NAME).iterdir())


class _AVMsg(_FakeMsg):
    def __init__(self, **media: Any) -> None:
        reply_to_text = media.pop("reply_to_text", None)
        text = media.pop("text", "")
        super().__init__(text=text)
        self.voice = media.get("voice")
        self.audio = media.get("audio")
        self.video = media.get("video")
        self.video_note = media.get("video_note")
        self.reply_to_text = reply_to_text


@pytest.mark.parametrize("kind, label", [
    ("voice", "[Voice message:"),
    ("audio", "[Audio:"),
    ("video", "[Video:"),
    ("video_note", "[Video note:"),
])
async def test_av_media_downloaded_into_inbox(tmp_path: Path, kind: str, label: str) -> None:
    tg = _FakeTG(get_file_data=b"media-bytes")
    media_obj = {"file_id": f"{kind}-id-123456789", "file_unique_id": "uniq", "file_size": 11}
    msg = _AVMsg(**{kind: media_obj})
    result = await build_media_prompt(msg, tg, _FakeState(str(tmp_path)), _FakeCfg())
    assert result is not None and label in result
    assert ".bridge-inbox" in result
    assert tg.get_file_calls == [media_obj["file_id"]]


async def test_av_media_too_large_rejected_before_download(tmp_path: Path) -> None:
    tg = _FakeTG(get_file_data=b"x")
    msg = _AVMsg(video={"file_id": "v", "file_size": MAX_FILE_SIZE + 1})
    assert await build_media_prompt(msg, tg, _FakeState(str(tmp_path)), _FakeCfg()) is None
    assert tg.get_file_calls == []
    assert any("too large" in s.lower() for _, s in tg.sent)


async def test_reply_context_quoted_and_truncated(tmp_path: Path) -> None:
    from src.core.media import MAX_REPLY_CONTEXT_CHARS

    msg = _AVMsg(text="what about this?", reply_to_text="line one\nline two " + "z" * 2000)
    result = await build_media_prompt(msg, _FakeTG(), _FakeState(str(tmp_path)), _FakeCfg())
    assert result is not None
    assert result.startswith('[Replying to: "line one line two ')
    assert "what about this?" in result
    quoted = result.split('"]', 1)[0]
    assert len(quoted) <= MAX_REPLY_CONTEXT_CHARS + 40


async def test_reply_context_alone_is_not_a_prompt(tmp_path: Path) -> None:
    msg = _AVMsg(reply_to_text="quoted only")
    assert await build_media_prompt(msg, _FakeTG(), _FakeState(str(tmp_path)), _FakeCfg()) is None

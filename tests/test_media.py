"""Edge-case tests for src/media.py."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from src.media import (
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
    from src.media import INBOX_DIR_NAME, save_to_inbox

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
    from src.media import INBOX_DIR_NAME, save_to_inbox

    dest = save_to_inbox(str(tmp_path), "a/b\\c.txt", b"x")
    assert dest.resolve().parent == (tmp_path / INBOX_DIR_NAME).resolve()
    assert "/" not in dest.name and "\\" not in dest.name


def test_save_to_inbox_rewrites_windows_reserved_names(tmp_path) -> None:
    """CON, NUL, COM1... are device names on Windows and cannot be files."""
    from src.media import save_to_inbox

    dest = save_to_inbox(str(tmp_path), "NUL.txt", b"x")
    assert dest.exists()
    assert dest.read_bytes() == b"x"


def test_save_to_inbox_strips_illegal_windows_characters(tmp_path) -> None:
    from src.media import save_to_inbox

    dest = save_to_inbox(str(tmp_path), 'we:ir"d<na>me|?.txt', b"x")
    assert dest.exists()
    for ch in ':"<>|?*':
        assert ch not in dest.name


def test_save_to_inbox_handles_empty_and_dot_names(tmp_path) -> None:
    from src.media import save_to_inbox

    for name in ("", ".", "..", "   ", "..."):
        dest = save_to_inbox(str(tmp_path), name, b"x")
        assert dest.exists()
        assert dest.name not in (".", "..")


# ── Output file detection & URI normalization tests ────────────────

def test_normalize_file_uri_decodes_percent_encoding(tmp_path: Path) -> None:
    from src.media import normalize_file_uri

    target = tmp_path / "my document with spaces.pdf"
    target.write_bytes(b"content")

    # file:/// URL with percent encoding
    uri = f"file:///{target.as_posix().replace(' ', '%20')}"
    normalized = normalize_file_uri(uri)
    assert normalized is not None
    assert normalized.resolve() == target.resolve()


def test_normalize_file_uri_strips_fragments(tmp_path: Path) -> None:
    from src.media import normalize_file_uri

    target = tmp_path / "code.py"
    target.write_text("print(1)", encoding="utf-8")

    uri = f"file:///{target.as_posix()}#L10-L20"
    normalized = normalize_file_uri(uri)
    assert normalized is not None
    assert normalized.resolve() == target.resolve()


def test_normalize_file_uri_relative_path(tmp_path: Path) -> None:
    from src.media import normalize_file_uri

    target = tmp_path / "sub" / "output.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"png")

    normalized = normalize_file_uri("sub/output.png", workdir=tmp_path)
    assert normalized is not None
    assert normalized.resolve() == target.resolve()


def test_detect_output_files_markdown_images_and_links(tmp_path: Path) -> None:
    from src.media import detect_output_files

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
    from src.media import detect_output_files

    f1 = tmp_path / "data.csv"
    f1.write_text("a,b,c", encoding="utf-8")

    text = f"Saved results to {str(f1)} for your review."
    detected = detect_output_files(text, workdir=tmp_path)

    assert len(detected) == 1
    assert detected[0].resolve() == f1.resolve()


def test_detect_output_files_filters_nonexistent_and_oversized(tmp_path: Path, monkeypatch) -> None:
    from src.media import detect_output_files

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
    from src.media import detect_output_files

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
    from src.media import detect_output_files

    text = "Visit https://example.com/image.png or http://test.org/doc.pdf"
    detected = detect_output_files(text, workdir=tmp_path)
    assert detected == []


def test_detect_output_files_with_parentheses_and_spaces(tmp_path: Path) -> None:
    from src.media import detect_output_files

    complex_file = tmp_path / "SS_2026-08-20-(15-44)-3842 (copy) [1].png"
    complex_file.write_bytes(b"screenshot data")

    text = f"Saved file to [Screenshot](file:///{complex_file.as_posix()})"
    detected = detect_output_files(text, workdir=tmp_path)

    assert len(detected) == 1
    assert detected[0].resolve() == complex_file.resolve()


def test_detect_output_files_sandboxing_blocks_traversal(tmp_path: Path) -> None:
    from src.media import detect_output_files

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
    from src.media import detect_output_files

    f = tmp_path / "result.txt"
    f.write_text("data", encoding="utf-8")
    assert detect_output_files(f.as_posix(), workdir="") == []


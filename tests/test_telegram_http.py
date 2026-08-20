"""Tests for the async TelegramClient HTTP wrapper."""
from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from src.telegram import TelegramClient


pytestmark = pytest.mark.asyncio


async def test_get_updates_long_polls_with_offset_and_timeout(
    httpx_mock: HTTPXMock,
) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/getUpdates?offset=42&timeout=30&allowed_updates=%5B%22message%22%2C%22callback_query%22%5D",
        method="GET",
        json={"ok": True, "result": [{"update_id": 50}]},
    )
    async with TelegramClient("TOKEN") as tg:
        updates = await tg.get_updates(offset=42, timeout=30)
    assert updates == [{"update_id": 50}]


async def test_get_updates_raises_on_telegram_error(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/getUpdates?offset=1&timeout=30&allowed_updates=%5B%22message%22%2C%22callback_query%22%5D",
        method="GET",
        json={"ok": False, "description": "Unauthorized"},
        status_code=401,
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="Unauthorized"):
            await tg.get_updates(offset=1)


async def test_send_message_splits_long_text(httpx_mock: HTTPXMock) -> None:
    body = "x" * 9000
    for _ in range(3):
        httpx_mock.add_response(
            url="https://api.telegram.org/botTOKEN/sendMessage",
            method="POST",
            json={"ok": True, "result": {}},
        )
    async with TelegramClient("TOKEN") as tg:
        await tg.send_message(chat_id=10, text=body)
    requests = httpx_mock.get_requests()
    assert len(requests) == 3
    for r in requests:
        assert r.method == "POST"
        assert r.url.path == "/botTOKEN/sendMessage"


async def test_send_message_skips_empty_text(httpx_mock: HTTPXMock) -> None:
    async with TelegramClient("TOKEN") as tg:
        await tg.send_message(chat_id=10, text="")
    assert httpx_mock.get_requests() == []


async def test_send_chat_action_posts_typing(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendChatAction",
        method="POST",
        json={"ok": True, "result": True},
    )
    async with TelegramClient("TOKEN") as tg:
        await tg.send_chat_action(chat_id=10, action="typing")
    req = httpx_mock.get_requests()[0]
    assert req.method == "POST"
    body = req.read().decode()
    assert "typing" in body
    assert "10" in body


async def test_send_message_formats_markdown_to_html(httpx_mock: HTTPXMock) -> None:
    import json
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": True, "result": {"message_id": 101}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_message(chat_id=10, text="**bold** and `code`")
    assert mid == 101
    req = httpx_mock.get_requests()[0]
    payload = json.loads(req.read().decode())
    assert payload["chat_id"] == 10
    assert payload["text"] == "<b>bold</b> and <code>code</code>"
    assert payload["parse_mode"] == "HTML"


async def test_send_message_falls_back_to_plain_text_on_parse_error(httpx_mock: HTTPXMock) -> None:
    import json
    # First attempt with HTML fails with entity error
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": False, "description": "Bad Request: can't parse entities"},
    )
    # Second fallback attempt succeeds
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": True, "result": {"message_id": 102}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_message(chat_id=10, text="**broken<tag")
    assert mid == 102
    requests = httpx_mock.get_requests()
    assert len(requests) == 2
    # Fallback request shouldn't have parse_mode
    fallback_payload = json.loads(requests[1].read().decode())
    assert fallback_payload["text"] == "**broken<tag"
    assert "parse_mode" not in fallback_payload


async def test_edit_message_text_formats_html(httpx_mock: HTTPXMock) -> None:
    import json
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/editMessageText",
        method="POST",
        json={"ok": True, "result": {}},
    )
    async with TelegramClient("TOKEN") as tg:
        await tg.edit_message_text(chat_id=10, message_id=5, text="*italic* update")
    req = httpx_mock.get_requests()[0]
    payload = json.loads(req.read().decode())
    assert payload["chat_id"] == 10
    assert payload["message_id"] == 5
    assert payload["text"] == "<i>italic</i> update"
    assert payload["parse_mode"] == "HTML"


async def test_send_document_posts_multipart(httpx_mock: HTTPXMock, tmp_path) -> None:
    doc_path = tmp_path / "notes.txt"
    doc_path.write_text("hello notes", encoding="utf-8")

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": True, "result": {"message_id": 201}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_document(chat_id=10, file_path=doc_path, caption="Here is notes")
    assert mid == 201
    req = httpx_mock.get_requests()[0]
    assert req.method == "POST"
    assert "multipart/form-data" in req.headers["content-type"]
    body = req.read()
    assert b"notes.txt" in body
    assert b"hello notes" in body
    assert b"Here is notes" in body


async def test_send_photo_posts_multipart(httpx_mock: HTTPXMock, tmp_path) -> None:
    img_path = tmp_path / "photo.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nfakeimagebytes")

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendPhoto",
        method="POST",
        json={"ok": True, "result": {"message_id": 202}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_photo(chat_id=10, file_path=img_path, caption="A photo")
    assert mid == 202
    req = httpx_mock.get_requests()[0]
    assert req.method == "POST"
    assert "multipart/form-data" in req.headers["content-type"]
    body = req.read()
    assert b"photo.png" in body
    assert b"fakeimagebytes" in body


async def test_send_video_posts_multipart(httpx_mock: HTTPXMock, tmp_path) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"\x00\x00\x00\x20ftypisomfakevideo")

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendVideo",
        method="POST",
        json={"ok": True, "result": {"message_id": 203}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_video(chat_id=10, file_path=video_path, caption="A video clip")
    assert mid == 203
    req = httpx_mock.get_requests()[0]
    assert req.method == "POST"
    assert "multipart/form-data" in req.headers["content-type"]
    body = req.read()
    assert b"clip.mp4" in body
    assert b"fakevideo" in body


async def test_send_file_dispatches_photo_for_small_image(httpx_mock: HTTPXMock, tmp_path) -> None:
    img_path = tmp_path / "image.jpg"
    img_path.write_bytes(b"small image content")

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendPhoto",
        method="POST",
        json={"ok": True, "result": {"message_id": 204}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_file(chat_id=10, file_path=img_path)
    assert mid == 204
    req = httpx_mock.get_requests()[0]
    assert req.url.path == "/botTOKEN/sendPhoto"


async def test_send_file_dispatches_document_for_large_image_over_10mb(httpx_mock: HTTPXMock, tmp_path, monkeypatch) -> None:
    img_path = tmp_path / "large.png"
    img_path.write_bytes(b"pretend large image")
    # Mock stat size to 11MB
    import os
    orig_stat = os.stat
    def mock_stat(path, *args, **kwargs):
        st = orig_stat(path, *args, **kwargs)
        if str(path) == str(img_path):
            class StatResult:
                st_size = 11 * 1024 * 1024
                st_mode = st.st_mode
            return StatResult()
        return st
    monkeypatch.setattr(os, "stat", mock_stat)

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": True, "result": {"message_id": 205}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_file(chat_id=10, file_path=img_path)
    assert mid == 205
    req = httpx_mock.get_requests()[0]
    assert req.url.path == "/botTOKEN/sendDocument"


async def test_send_file_dispatches_video_for_video_file(httpx_mock: HTTPXMock, tmp_path) -> None:
    video_path = tmp_path / "lecture.mkv"
    video_path.write_bytes(b"video data")

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendVideo",
        method="POST",
        json={"ok": True, "result": {"message_id": 206}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_file(chat_id=10, file_path=video_path)
    assert mid == 206
    req = httpx_mock.get_requests()[0]
    assert req.url.path == "/botTOKEN/sendVideo"


async def test_send_file_dispatches_document_for_markdown_and_other_files(httpx_mock: HTTPXMock, tmp_path) -> None:
    spec_path = tmp_path / "spec.md"
    spec_path.write_text("# Spec", encoding="utf-8")

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": True, "result": {"message_id": 207}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_file(chat_id=10, file_path=spec_path)
    assert mid == 207
    req = httpx_mock.get_requests()[0]
    assert req.url.path == "/botTOKEN/sendDocument"


async def test_send_file_raises_value_error_if_over_50mb(tmp_path, monkeypatch) -> None:
    big_file = tmp_path / "huge.zip"
    big_file.write_bytes(b"huge")
    import os
    orig_stat = os.stat
    def mock_stat(path, *args, **kwargs):
        st = orig_stat(path, *args, **kwargs)
        if str(path) == str(big_file):
            class StatResult:
                st_size = 51 * 1024 * 1024
                st_mode = st.st_mode
            return StatResult()
        return st
    monkeypatch.setattr(os, "stat", mock_stat)

    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(ValueError, match="50MB"):
            await tg.send_file(chat_id=10, file_path=big_file)


async def test_send_file_raises_file_not_found_if_missing(tmp_path) -> None:
    missing = tmp_path / "does_not_exist.txt"
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(FileNotFoundError):
            await tg.send_file(chat_id=10, file_path=missing)


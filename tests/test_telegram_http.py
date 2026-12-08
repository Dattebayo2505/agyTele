"""Tests for the async TelegramClient HTTP wrapper."""
from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from src.core.telegram import TelegramClient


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


async def test_telegram_client_redacts_token_on_network_error(httpx_mock: HTTPXMock) -> None:
    import httpx
    secret_token = "123456:ABC-DEF_SECRET_KEY"
    httpx_mock.add_exception(
        httpx.ConnectError(f"Connection failed to https://api.telegram.org/bot{secret_token}/getMe"),
        url=f"https://api.telegram.org/bot{secret_token}/getMe",
    )
    async with TelegramClient(secret_token) as tg:
        with pytest.raises(RuntimeError) as exc_info:
            await tg.get_me()
        err_msg = str(exc_info.value)
        assert secret_token not in err_msg
        assert "/bot<REDACTED>/getMe" in err_msg or "<REDACTED>" in err_msg


async def test_send_message_splits_expanded_html_into_multiple_requests(httpx_mock: HTTPXMock) -> None:
    from src.core.telegram import prepare_message_chunks
    text = ("<item> & " * 400).strip()
    expected_chunks = prepare_message_chunks(text, parse_mode="HTML")
    assert len(expected_chunks) > 1
    for _ in expected_chunks:
        httpx_mock.add_response(
            url="https://api.telegram.org/botTOKEN/sendMessage",
            method="POST",
            json={"ok": True, "result": {"message_id": 301}},
        )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_message(chat_id=10, text=text)
    assert mid == 301
    requests = httpx_mock.get_requests()
    assert len(requests) == len(expected_chunks)



async def test_send_message_falls_back_to_plain_text_on_too_long_error(httpx_mock: HTTPXMock) -> None:
    import json
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": False, "description": "Bad Request: message is too long"},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": True, "result": {"message_id": 401}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_message(chat_id=10, text="some text that failed formatting")
    assert mid == 401
    requests = httpx_mock.get_requests()
    assert len(requests) == 2
    fallback_payload = json.loads(requests[1].read().decode())
    assert "parse_mode" not in fallback_payload


async def test_telegram_client_retries_on_http_429_rate_limit(
    httpx_mock: HTTPXMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    slept = []

    async def mock_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", mock_sleep)

    # 1. First attempt returns 429 with parameters.retry_after
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": False, "error_code": 429, "parameters": {"retry_after": 2}},
        status_code=429,
    )
    # 2. Second attempt succeeds
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": True, "result": {"message_id": 999}},
    )

    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_message(chat_id=10, text="hello rate limit")
    assert mid == 999
    assert slept == [2.0]
    assert len(httpx_mock.get_requests()) == 2


async def test_telegram_client_429_retry_exhaustion(
    httpx_mock: HTTPXMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    slept = []

    async def mock_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", mock_sleep)

    # Add 4 consecutive 429 responses (initial + 3 retries)
    for _ in range(4):
        httpx_mock.add_response(
            url="https://api.telegram.org/botTOKEN/sendMessage",
            method="POST",
            json={"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 1}},
            status_code=429,
        )

    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="Too Many Requests"):
            await tg.send_message(chat_id=10, text="spam")
    assert len(slept) == 3
    assert len(httpx_mock.get_requests()) == 4


async def test_get_file_raises_on_download_error(httpx_mock: HTTPXMock) -> None:
    import httpx
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/getFile?file_id=abc123",
        method="GET",
        json={"ok": True, "result": {"file_path": "documents/file_1.txt"}},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/file/botTOKEN/documents/file_1.txt",
        method="GET",
        status_code=404,
    )

    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(httpx.HTTPStatusError):
            await tg.get_file("abc123")


async def test_media_methods_truncate_long_caption(httpx_mock: HTTPXMock, tmp_path) -> None:
    import re
    long_caption = "a" * 2000
    doc_path = tmp_path / "doc.txt"
    doc_path.write_text("content", encoding="utf-8")
    img_path = tmp_path / "img.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nbytes")
    vid_path = tmp_path / "vid.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x20ftypisomfakevideo")

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": True, "result": {"message_id": 501}},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendPhoto",
        method="POST",
        json={"ok": True, "result": {"message_id": 502}},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendVideo",
        method="POST",
        json={"ok": True, "result": {"message_id": 503}},
    )

    async with TelegramClient("TOKEN") as tg:
        await tg.send_document(chat_id=10, file_path=doc_path, caption=long_caption)
        await tg.send_photo(chat_id=10, file_path=img_path, caption=long_caption)
        await tg.send_video(chat_id=10, file_path=vid_path, caption=long_caption)

    requests = httpx_mock.get_requests()
    assert len(requests) == 3
    for req in requests:
        body = req.read()
        # Find caption in multipart body
        match = re.search(rb'name="caption"\r\n\r\n(.*?)\r\n', body, re.DOTALL)
        assert match is not None
        caption_bytes = match.group(1)
        assert len(caption_bytes) <= 1024
        assert len(caption_bytes) == 1024





# --- BUG-TG-03: dead reply / thread targets ---------------------------

async def test_send_message_retries_without_reply_when_reply_target_deleted(httpx_mock: HTTPXMock) -> None:
    import json
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": False, "description": "Bad Request: message to be replied not found"},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": True, "result": {"message_id": 601}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_message(chat_id=10, text="**answer**", reply_to_message_id=55)
    assert mid == 601
    first, second = (json.loads(r.read().decode()) for r in httpx_mock.get_requests())
    assert first["reply_to_message_id"] == 55
    assert "reply_to_message_id" not in second
    # Not a parse error: the HTML formatting must be kept on the retry.
    assert second["parse_mode"] == "HTML"
    assert second["text"] == "<b>answer</b>"


async def test_send_message_retries_without_thread_when_thread_missing(httpx_mock: HTTPXMock) -> None:
    import json
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": False, "description": "Bad Request: message thread not found"},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": True, "result": {"message_id": 602}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_message(chat_id=10, text="hi", message_thread_id=9)
    assert mid == 602
    first, second = (json.loads(r.read().decode()) for r in httpx_mock.get_requests())
    assert first["message_thread_id"] == 9
    assert "message_thread_id" not in second


async def test_send_message_does_not_html_fallback_on_chat_not_found(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        method="POST",
        json={"ok": False, "description": "Bad Request: chat not found"},
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="chat not found"):
            await tg.send_message(chat_id=10, text="**hi**")
    assert len(httpx_mock.get_requests()) == 1


async def test_send_document_retries_without_reply_when_reply_target_deleted(
    httpx_mock: HTTPXMock, tmp_path
) -> None:
    doc_path = tmp_path / "out.txt"
    doc_path.write_text("data", encoding="utf-8")
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": False, "description": "Bad Request: message to be replied not found"},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": True, "result": {"message_id": 603}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_document(chat_id=10, file_path=doc_path, reply_to_message_id=77)
    assert mid == 603
    first, second = (r.read() for r in httpx_mock.get_requests())
    assert b'name="reply_to_message_id"' in first
    assert b'name="reply_to_message_id"' not in second


async def test_send_document_retries_without_thread_when_thread_missing(
    httpx_mock: HTTPXMock, tmp_path
) -> None:
    doc_path = tmp_path / "out.txt"
    doc_path.write_text("data", encoding="utf-8")
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": False, "description": "Bad Request: message thread not found"},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": True, "result": {"message_id": 604}},
    )
    async with TelegramClient("TOKEN") as tg:
        mid = await tg.send_document(chat_id=10, file_path=doc_path, message_thread_id=4)
    assert mid == 604
    first, second = (r.read() for r in httpx_mock.get_requests())
    assert b'name="message_thread_id"' in first
    assert b'name="message_thread_id"' not in second


async def test_send_document_does_not_caption_fallback_on_chat_not_found(
    httpx_mock: HTTPXMock, tmp_path
) -> None:
    doc_path = tmp_path / "out.txt"
    doc_path.write_text("data", encoding="utf-8")
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": False, "description": "Bad Request: chat not found"},
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="chat not found"):
            await tg.send_document(chat_id=10, file_path=doc_path, caption="**c**")
    assert len(httpx_mock.get_requests()) == 1


# --- BUG-TG-02 / BUG-TG-04: client behaviour --------------------------

async def test_send_message_chunks_emoji_by_utf16(httpx_mock: HTTPXMock) -> None:
    import json
    from src.core.telegram import _utf16_len
    for _ in range(4):
        httpx_mock.add_response(
            url="https://api.telegram.org/botTOKEN/sendMessage",
            method="POST",
            json={"ok": True, "result": {"message_id": 1}},
            is_optional=True,
        )
    async with TelegramClient("TOKEN") as tg:
        await tg.send_message(chat_id=10, text="🔥" * 3900)
    requests = httpx_mock.get_requests()
    assert len(requests) >= 2
    for r in requests:
        assert _utf16_len(json.loads(r.read().decode())["text"]) <= 4096


async def test_media_caption_truncated_by_utf16(httpx_mock: HTTPXMock, tmp_path) -> None:
    import re
    doc_path = tmp_path / "doc.txt"
    doc_path.write_text("content", encoding="utf-8")
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/sendDocument",
        method="POST",
        json={"ok": True, "result": {"message_id": 1}},
    )
    async with TelegramClient("TOKEN") as tg:
        await tg.send_document(chat_id=10, file_path=doc_path, caption="🔥" * 1000)
    body = httpx_mock.get_requests()[0].read()
    match = re.search(rb'name="caption"\r\n\r\n(.*?)\r\n', body, re.DOTALL)
    assert match is not None
    assert match.group(1).decode("utf-8") == "🔥" * 512


async def test_aexit_removes_token_filter() -> None:
    from src.core.telegram import LOG

    before = list(LOG.filters)
    tg = TelegramClient("TOKEN")
    async with tg:
        assert tg._filter in LOG.filters
    assert tg._filter not in LOG.filters
    assert LOG.filters == before


async def test_answer_callback_query_truncates_toast(httpx_mock: HTTPXMock) -> None:
    import json
    from src.core.telegram import _utf16_len
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/answerCallbackQuery",
        method="POST",
        json={"ok": True, "result": True},
    )
    async with TelegramClient("TOKEN") as tg:
        await tg.answer_callback_query("cq1", text="🔥" * 150)
    payload = json.loads(httpx_mock.get_requests()[0].read().decode())
    assert _utf16_len(payload["text"]) <= 200
    assert payload["text"] == "🔥" * 100


async def test_answer_callback_query_logs_ok_false(httpx_mock: HTTPXMock, caplog) -> None:
    import logging
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/answerCallbackQuery",
        method="POST",
        json={"ok": False, "description": "query is too old"},
    )
    caplog.set_level(logging.WARNING, logger="antigravity_telegram_bridge.telegram")
    async with TelegramClient("TOKEN") as tg:
        await tg.answer_callback_query("cq1", text="hi")
    assert "query is too old" in caplog.text


async def test_get_file_uses_custom_base_url(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="http://local-bot-api:8081/botTOKEN/getFile?file_id=f1",
        method="GET",
        json={"ok": True, "result": {"file_path": "voice/file_9.oga", "file_size": 4}},
    )
    httpx_mock.add_response(
        url="http://local-bot-api:8081/file/botTOKEN/voice/file_9.oga",
        method="GET",
        content=b"OggS",
    )
    async with TelegramClient("TOKEN", base_url="http://local-bot-api:8081/") as tg:
        data = await tg.get_file("f1")
    assert data == b"OggS"


async def test_get_file_enforces_size_limit(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/getFile?file_id=f2",
        method="GET",
        json={"ok": True, "result": {"file_path": "documents/big.bin"}},
    )
    httpx_mock.add_response(
        url="https://api.telegram.org/file/botTOKEN/documents/big.bin",
        method="GET",
        content=b"x" * 2048,
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="exceeds"):
            await tg.get_file("f2", max_bytes=1024)


async def test_get_file_download_error_does_not_leak_token(httpx_mock: HTTPXMock) -> None:
    import httpx
    token = "123456:SECRET_FILE_TOKEN"
    httpx_mock.add_response(
        url=f"https://api.telegram.org/bot{token}/getFile?file_id=abc",
        method="GET",
        json={"ok": True, "result": {"file_path": "documents/x.txt"}},
    )
    httpx_mock.add_response(
        url=f"https://api.telegram.org/file/bot{token}/documents/x.txt",
        method="GET",
        status_code=500,
    )
    async with TelegramClient(token) as tg:
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            await tg.get_file("abc")
    assert token not in str(exc_info.value)


async def test_non_json_502_raises_clean_runtime_error(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/getMe",
        method="GET",
        status_code=502,
        text="<html><body>Bad Gateway</body></html>",
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="non-JSON response \\(HTTP 502\\)"):
            await tg.get_me()


async def test_set_webhook_raises_on_ok_false(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/setWebhook?url=https%3A%2F%2Fexample.com%2Fhook",
        method="GET",
        json={"ok": False, "description": "Bad Request: bad webhook: HTTPS url must be provided"},
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="bad webhook"):
            await tg.set_webhook("https://example.com/hook")


async def test_delete_webhook_raises_on_ok_false(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/deleteWebhook",
        method="GET",
        json={"ok": False, "description": "Unauthorized"},
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="Unauthorized"):
            await tg.delete_webhook()


async def test_client_outside_context_raises_runtime_error() -> None:
    tg = TelegramClient("TOKEN")
    with pytest.raises(RuntimeError, match="async with"):
        await tg.get_me()


async def test_set_my_commands_posts_command_list(httpx_mock: HTTPXMock) -> None:
    import json

    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/setMyCommands",
        method="POST",
        json={"ok": True, "result": True},
    )
    async with TelegramClient("TOKEN") as tg:
        await tg.set_my_commands([("status", "Status"), ("help", "Help")])
    body = json.loads(httpx_mock.get_requests()[0].content)
    assert body == {"commands": [
        {"command": "status", "description": "Status"},
        {"command": "help", "description": "Help"},
    ]}


async def test_set_my_commands_raises_on_telegram_error(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.telegram.org/botTOKEN/setMyCommands",
        method="POST",
        json={"ok": False, "description": "Bad Request: command is invalid"},
        status_code=400,
    )
    async with TelegramClient("TOKEN") as tg:
        with pytest.raises(RuntimeError, match="command is invalid"):
            await tg.set_my_commands([("Bad!", "x")])

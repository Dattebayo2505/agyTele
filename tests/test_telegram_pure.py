"""Tests for the pure helpers in src.core.telegram."""
from __future__ import annotations

import pytest

from src.core.config import TelegramConfig
from src.core.telegram import (
    InboundMessage,
    balance_html_tags,
    chunk_message,
    is_authorized,
    markdown_to_telegram_html,
    parse_update,
)


# --- parse_update ----------------------------------------------------

def _msg(text: str = "hi", user_id: int = 99999999, chat_id: int = 99999999) -> dict:
    return {
        "update_id": 100,
        "message": {
            "message_id": 1,
            "date": 0,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Test"},
            "text": text,
        },
    }


def test_parse_update_extracts_text() -> None:
    msg = parse_update(_msg(text="hello kimi"))
    assert msg == InboundMessage(
        update_id=100, chat_id=99999999, user_id=99999999, message_id=1,
        text="hello kimi",
    )


def test_parse_update_returns_none_when_no_message() -> None:
    assert parse_update({"update_id": 100}) is None


def test_parse_update_returns_message_for_photo() -> None:
    upd = _msg()
    del upd["message"]["text"]
    upd["message"]["photo"] = [{"file_id": "abc"}]
    result = parse_update(upd)
    assert result is not None
    assert result.photo == [{"file_id": "abc"}]


def test_parse_update_returns_none_for_edited_message() -> None:
    upd = _msg()
    upd["edited_message"] = upd.pop("message")
    assert parse_update(upd) is None


# --- is_authorized ---------------------------------------------------

def _cfg(user_ids: list[int], chat_ids: list[int] | None = None) -> TelegramConfig:
    return TelegramConfig(
        bot_token="x",
        allowed_user_ids=user_ids,
        allowed_chat_ids=chat_ids or [],
    )


def test_is_authorized_allows_listed_user() -> None:
    msg = InboundMessage(update_id=1, chat_id=10, user_id=42, message_id=1, text="hi")
    assert is_authorized(msg, _cfg([42])) is True


def test_is_authorized_blocks_unlisted_user() -> None:
    msg = InboundMessage(update_id=1, chat_id=10, user_id=999, message_id=1, text="hi")
    assert is_authorized(msg, _cfg([42])) is False


def test_is_authorized_with_chat_whitelist_blocks_other_chats() -> None:
    msg = InboundMessage(update_id=1, chat_id=20, user_id=42, message_id=1, text="hi")
    assert is_authorized(msg, _cfg([42], chat_ids=[10])) is False


def test_is_authorized_with_chat_whitelist_allows_listed_chat() -> None:
    msg = InboundMessage(update_id=1, chat_id=10, user_id=42, message_id=1, text="hi")
    assert is_authorized(msg, _cfg([42], chat_ids=[10])) is True


# --- chunk_message ---------------------------------------------------

def test_chunk_short_message_returned_as_single_chunk() -> None:
    assert chunk_message("hello", max_len=4096) == ["hello"]


def test_chunk_empty_message_returned_as_empty_list() -> None:
    assert chunk_message("", max_len=4096) == []


def test_chunk_long_message_splits_on_newlines() -> None:
    body = ("line\n" * 1000).rstrip("\n")
    chunks = chunk_message(body, max_len=100)
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(c if c.endswith("\n") else c + "\n" for c in chunks).rstrip("\n") == body


def test_chunk_long_unbroken_text_hard_splits() -> None:
    body = "a" * 9000
    chunks = chunk_message(body, max_len=4096)
    assert all(len(c) <= 4096 for c in chunks)
    assert "".join(chunks) == body


def test_chunk_default_max_is_3900() -> None:
    body = "x" * 5000
    chunks = chunk_message(body)
    assert all(len(c) <= 3900 for c in chunks)
    assert len(chunks) == 2


# --- markdown_to_telegram_html ---------------------------------------

def test_markdown_to_telegram_html_empty() -> None:
    assert markdown_to_telegram_html("") == ""


def test_markdown_to_telegram_html_bold_and_italic() -> None:
    text = "**bold** and *italic* and ***bold-italic*** and __alt_bold__"
    html = markdown_to_telegram_html(text)
    assert html == "<b>bold</b> and <i>italic</i> and <b><i>bold-italic</i></b> and <b>alt_bold</b>"


def test_markdown_to_telegram_html_preserves_snake_case() -> None:
    text = "variable_name_one and ANOTHER_ENV_VAR"
    html = markdown_to_telegram_html(text)
    assert "<i>" not in html
    assert html == "variable_name_one and ANOTHER_ENV_VAR"


def test_markdown_to_telegram_html_inline_code() -> None:
    text = "Use `print('hello <world> & all')` now"
    html = markdown_to_telegram_html(text)
    assert html == "Use <code>print('hello &lt;world&gt; &amp; all')</code> now"


def test_markdown_to_telegram_html_code_block() -> None:
    text = "```python\ndef test():\n    return 1 < 2\n```"
    html = markdown_to_telegram_html(text)
    assert html == '<pre><code class="language-python">def test():\n    return 1 &lt; 2</code></pre>'


def test_markdown_to_telegram_html_code_block_no_lang() -> None:
    text = "```\nplain code\n```"
    html = markdown_to_telegram_html(text)
    assert html == "<pre>plain code</pre>"


def test_markdown_to_telegram_html_headings_and_blockquotes() -> None:
    text = "## Course Title\n\n> Important quote\n> Second line"
    html = markdown_to_telegram_html(text)
    assert "<b>Course Title</b>" in html
    assert "<blockquote>Important quote\nSecond line</blockquote>" in html


def test_markdown_to_telegram_html_links_and_spoilers() -> None:
    text = "[Google](https://google.com?a=1&b=2) and ||secret|| and ~~struck~~"
    html = markdown_to_telegram_html(text)
    assert '<a href="https://google.com?a=1&amp;b=2">Google</a>' in html
    assert "<tg-spoiler>secret</tg-spoiler>" in html
    assert "<s>struck</s>" in html


def test_markdown_to_telegram_html_user_gerizal_example() -> None:
    raw = (
        "**GERIZAL (The Life and Works of Jose Rizal)** is a general education course mandated by Republic Act 1425...\n"
        "masterpieces—such as *Noli Me Tángere* and *El Filibusterismo*—to modern...\n\n"
        "📊 `Tokens: 98.2k/1M` • `20% used (Reset in 46m)`"
    )
    html = markdown_to_telegram_html(raw)
    assert "<b>GERIZAL (The Life and Works of Jose Rizal)</b>" in html
    assert "<i>Noli Me Tángere</i>" in html
    assert "<i>El Filibusterismo</i>" in html
    assert "<code>Tokens: 98.2k/1M</code>" in html
    assert "<code>20% used (Reset in 46m)</code>" in html


def test_markdown_to_telegram_html_bullet_lists() -> None:
    text = (
        "* Amazon CloudFront\n"
        "* Application Load Balancer (ALB)\n"
        "* Amazon API Gateway\n"
        "- AWS AppSync\n"
        "+ Amazon Cognito User Pools"
    )
    html = markdown_to_telegram_html(text)
    assert "• Amazon CloudFront" in html
    assert "• Application Load Balancer (ALB)" in html
    assert "• Amazon API Gateway" in html
    assert "• AWS AppSync" in html
    assert "• Amazon Cognito User Pools" in html
    assert "*" not in html


def test_markdown_to_telegram_html_nested_bullet_lists() -> None:
    text = (
        "* Level 1\n"
        "  * Level 2\n"
        "    * Level 3"
    )
    html = markdown_to_telegram_html(text)
    assert "• Level 1" in html
    assert "  ◦ Level 2" in html
    assert "    ▪ Level 3" in html


def test_markdown_to_telegram_html_task_lists() -> None:
    text = (
        "- [ ] Pending task\n"
        "- [x] Completed task\n"
        "* [X] Another completed task"
    )
    html = markdown_to_telegram_html(text)
    assert "☐ Pending task" in html
    assert "☑ Completed task" in html
    assert "☑ Another completed task" in html


def test_markdown_to_telegram_html_tables() -> None:
    text = (
        "| Service | Category |\n"
        "|---|---|\n"
        "| CloudFront | CDN |\n"
        "| S3 | Storage |"
    )
    html = markdown_to_telegram_html(text)
    assert "<pre>" in html
    assert "</pre>" in html
    assert "CloudFront" in html
    assert "CDN" in html
    assert "-+-" in html


def test_markdown_to_telegram_html_aws_table_with_hash_header() -> None:
    text = (
        "# | AWS Services Protected by AWS WAF | AWS Perimeter & Firewall Security Services\n"
        ":--- | :--- | :---\n"
        "| 1 | Amazon CloudFront | AWS WAF (Web Application Firewall) |\n"
        "| 2 | Application Load Balancer (ALB) | AWS Shield |\n"
        "| 3 | Amazon API Gateway | AWS Firewall Manager |\n"
        "| 4 | AWS AppSync | AWS Network Firewall |\n"
        "| 5 | Amazon Cognito User Pools | Amazon Route 53 Resolver DNS Firewall |"
    )
    html = markdown_to_telegram_html(text)
    # The entire table must be in a single <pre> block
    assert html.startswith("<pre>")
    assert html.endswith("</pre>")
    assert "Amazon CloudFront" in html
    assert "AWS WAF (Web Application Firewall)" in html
    assert "Amazon Cognito User Pools" in html
    assert "Amazon Route 53 Resolver DNS Firewall" in html
    assert "<b>" not in html  # `#` was part of table header, not a Markdown heading


def test_markdown_to_telegram_html_math_latex() -> None:
    text = "Block math:\n$$\n\\sum_{i=1}^n x_i\n$$\n\nInline math: $E = mc^2$ and $a_1 + b_2$."
    html = markdown_to_telegram_html(text)
    assert "<pre>\\sum_{i=1}^n x_i</pre>" in html
    assert "<code>E = mc^2</code>" in html
    assert "<code>a_1 + b_2</code>" in html
    assert "<i>" not in html


def test_markdown_to_telegram_html_horizontal_rule() -> None:
    text = "Section 1\n\n---\n\nSection 2\n\n***\n\nSection 3"
    html = markdown_to_telegram_html(text)
    assert "───────────────" in html
    assert "---" not in html
    assert "***" not in html


def test_balance_html_tags() -> None:
    text = "<b>Unclosed bold and <i>unclosed italic"
    balanced = balance_html_tags(text)
    assert balanced == "<b>Unclosed bold and <i>unclosed italic</i></b>"


# --- sanitize_token & TokenRedactingFilter ---------------------------

def test_sanitize_token_redacts_bot_urls() -> None:
    from src.core.telegram import sanitize_token

    url1 = "https://api.telegram.org/bot123456:ABC-DEF1234ghIkl/sendMessage"
    assert sanitize_token(url1) == "https://api.telegram.org/bot<REDACTED>/sendMessage"

    url2 = "https://api.telegram.org/file/bot987654:XYZ_SECRET/photos/doc.pdf"
    assert sanitize_token(url2) == "https://api.telegram.org/file/bot<REDACTED>/photos/doc.pdf"


def test_sanitize_token_redacts_explicit_token_in_text() -> None:
    from src.core.telegram import sanitize_token

    secret = "123456:SECRET_TOKEN_VALUE"
    msg = f"Network timeout while connecting to Telegram with token {secret}."
    sanitized = sanitize_token(msg, token=secret)
    assert secret not in sanitized
    assert "<REDACTED>" in sanitized


def test_token_redacting_filter_redacts_log_record() -> None:
    import logging
    from src.core.telegram import TokenRedactingFilter

    token = "999888:BOT_SECRET"
    flt = TokenRedactingFilter(token=token)
    record = logging.LogRecord(
        name="test",
        level=logging.WARNING,
        pathname="test.py",
        lineno=1,
        msg="Error on https://api.telegram.org/bot%s/getMe for %s",
        args=(token, f"token={token}"),
        exc_info=None,
    )
    flt.filter(record)
    assert token not in str(record.msg)
    assert token not in str(record.args)
    assert "<REDACTED>" in str(record.msg) or any("<REDACTED>" in str(a) for a in record.args)


# --- prepare_message_chunks ------------------------------------------

def test_prepare_message_chunks_splits_on_html_expansion() -> None:
    from src.core.telegram import prepare_message_chunks

    # Raw text with characters that expand heavily when converted to HTML (& -> &amp;, < -> &lt;)
    raw = ("<tag> & " * 400).strip()  # ~3200 chars raw, but > 6400 chars in HTML
    chunks = prepare_message_chunks(raw, parse_mode="HTML", max_len=3900)

    assert len(chunks) > 1
    for formatted_text, mode, _ in chunks:
        assert len(formatted_text) <= 3900
        if mode == "HTML":
            assert "&amp;" in formatted_text or "&lt;" in formatted_text


def test_prepare_message_chunks_plain_text_mode() -> None:
    from src.core.telegram import prepare_message_chunks

    text = "hello world\n\nsecond paragraph"
    chunks = prepare_message_chunks(text, parse_mode=None, max_len=3900)
    assert len(chunks) == 1
    assert chunks[0][0] == text
    assert chunks[0][1] is None





# --- BUG-TG-01: invalid Telegram HTML on common Markdown --------------

def test_single_line_fence_keeps_code() -> None:
    assert markdown_to_telegram_html("```hello```") == "<pre>hello</pre>"


def test_four_backtick_fence_wraps_inner_triple_fence() -> None:
    html = markdown_to_telegram_html("````\n```\ninner\n```\n````")
    assert html == "<pre>```\ninner\n```</pre>"


def test_underscores_in_link_url_are_not_italicized() -> None:
    html = markdown_to_telegram_html("see [x](https://example.com/_a_/_b_) ok")
    assert html == 'see <a href="https://example.com/_a_/_b_">x</a> ok'
    assert "<i>" not in html


def test_underscores_in_raw_url_are_not_italicized() -> None:
    html = markdown_to_telegram_html("raw https://example.com/_a_/_b_ here")
    assert html == "raw https://example.com/_a_/_b_ here"


def test_link_url_with_balanced_parentheses() -> None:
    url = "https://en.wikipedia.org/wiki/Python_(programming_language)"
    html = markdown_to_telegram_html(f"[Py]({url}) rocks")
    assert html == f'<a href="{url}">Py</a> rocks'


def test_overlapping_inline_formatting_is_properly_nested() -> None:
    html = markdown_to_telegram_html("**bold _italic** end_")
    assert html == "<b>bold <i>italic</i></b><i> end</i>"


def test_balance_html_tags_drops_orphan_closing_tag() -> None:
    assert balance_html_tags("plain</i> text") == "plain text"


def test_balance_html_tags_reopens_crossed_tags() -> None:
    assert balance_html_tags("<b>a<i>b</b>c</i>") == "<b>a<i>b</i></b><i>c</i>"


def test_inline_code_dollars_are_not_block_math() -> None:
    html = markdown_to_telegram_html("`$$` and $$x$$")
    assert html == "<code>$$</code> and <pre>x</pre>"


def test_currency_range_is_not_inline_math() -> None:
    html = markdown_to_telegram_html("costs $5-$10 today, or $5 and $10")
    assert "<code>" not in html
    assert "$5-$10" in html


def test_pipe_inside_inline_code_does_not_split_table_cell() -> None:
    text = "| Expr | Note |\n|---|---|\n| `a | b` | pipe |"
    html = markdown_to_telegram_html(text)
    assert html.startswith("<pre>") and html.endswith("</pre>")
    assert "a | b | pipe" in html


def test_literal_placeholder_text_is_preserved() -> None:
    html = markdown_to_telegram_html("@@@TG_CB_0@@@ and @@@TG_IC_0@@@ with `x`")
    assert html == "@@@TG_CB_0@@@ and @@@TG_IC_0@@@ with <code>x</code>"


def test_crlf_blockquote_with_empty_line_and_horizontal_rule() -> None:
    html = markdown_to_telegram_html("> q1\r\n>\r\n> q2\r\n\r\n---\r\ntext")
    assert "<blockquote>q1\n\nq2</blockquote>" in html
    assert "───────────────" in html
    assert "\r" not in html
    assert "---" not in html


def test_tab_indented_bullets_keep_nesting() -> None:
    html = markdown_to_telegram_html("* a\n\t* b\n\t\t* c")
    assert html == "• a\n  ◦ b\n    ▪ c"


# --- BUG-TG-02: chunking & UTF-16 limits ------------------------------

def test_utf16_helpers_count_surrogate_pairs() -> None:
    from src.core.telegram import _truncate_utf16, _utf16_len

    assert _utf16_len("🔥") == 2
    assert _utf16_len("a🔥") == 3
    assert _truncate_utf16("🔥🔥", 3) == "🔥"  # never half a surrogate pair
    assert _truncate_utf16("abc", 10) == "abc"


def test_chunk_message_respects_utf16_length() -> None:
    from src.core.telegram import _utf16_len

    body = "🔥" * 3900
    chunks = chunk_message(body)
    assert len(chunks) > 1
    assert all(_utf16_len(c) <= 3900 for c in chunks)
    assert "".join(chunks) == body


def test_chunk_message_rejects_non_positive_max_len() -> None:
    with pytest.raises(ValueError):
        chunk_message("hello world", max_len=0)
    with pytest.raises(ValueError):
        chunk_message("hello world", max_len=-3)


def test_fenced_code_split_across_chunks_is_reopened() -> None:
    from src.core.telegram import _utf16_len, prepare_message_chunks

    text = "```python\n" + "\n".join(f"line {i}" for i in range(2000)) + "\n```"
    chunks = prepare_message_chunks(text, parse_mode="HTML", max_len=3900)
    assert len(chunks) > 1
    for formatted, mode, _raw in chunks:
        assert mode == "HTML"
        assert _utf16_len(formatted) <= 3900
        assert formatted.startswith('<pre><code class="language-python">')
        assert formatted.endswith("</code></pre>")
        assert "```" not in formatted


def test_prepare_message_chunks_emoji_fit_utf16_limit() -> None:
    from src.core.telegram import _utf16_len, prepare_message_chunks

    chunks = prepare_message_chunks("🔥" * 3900, parse_mode="HTML", max_len=3900)
    assert all(_utf16_len(c[0]) <= 3900 for c in chunks)
    assert "".join(c[2] for c in chunks) == "🔥" * 3900


def test_format_caption_truncates_by_utf16() -> None:
    from src.core.telegram import _format_caption, _utf16_len

    caption, mode = _format_caption("🔥" * 1000, "HTML")
    assert mode is None
    assert _utf16_len(caption) <= 1024
    assert caption == "🔥" * 512


# --- BUG-TG-04: parsing, bool IDs, media, redaction -------------------

def test_parse_update_rejects_bool_ids() -> None:
    paths = (("update_id",), ("message", "chat", "id"), ("message", "from", "id"), ("message", "message_id"))
    for path in paths:
        upd = _msg()
        target = upd
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = True
        assert parse_update(upd) is None, path


def test_parse_update_ignores_non_string_text() -> None:
    upd = _msg()
    upd["message"]["text"] = {"not": "text"}
    assert parse_update(upd) is None


def test_parse_update_voice_without_text() -> None:
    upd = _msg()
    del upd["message"]["text"]
    upd["message"]["voice"] = {"file_id": "v1", "duration": 3}
    result = parse_update(upd)
    assert result is not None
    assert result.text == ""
    assert result.voice == {"file_id": "v1", "duration": 3}


@pytest.mark.parametrize("kind", ["audio", "video", "video_note"])
def test_parse_update_other_media_kinds(kind: str) -> None:
    upd = _msg()
    upd["message"]["text"] = ""
    upd["message"]["caption"] = "look"
    upd["message"][kind] = {"file_id": "f1"}
    result = parse_update(upd)
    assert result is not None
    assert result.text == "look"
    assert getattr(result, kind) == {"file_id": "f1"}


def test_parse_update_reply_context() -> None:
    upd = _msg(text="what about this?")
    upd["message"]["reply_to_message"] = {
        "message_id": 7,
        "from": {"id": 5, "username": "some_bot"},
        "caption": "earlier caption",
    }
    result = parse_update(upd)
    assert result is not None
    assert result.reply_to_message_id == 7
    assert result.reply_to_bot_username == "some_bot"
    assert result.reply_to_text == "earlier caption"


def test_parse_update_reply_context_rejects_bool_and_non_str() -> None:
    upd = _msg()
    upd["message"]["reply_to_message"] = {"message_id": True, "text": 123}
    result = parse_update(upd)
    assert result is not None
    assert result.reply_to_message_id is None
    assert result.reply_to_text is None


def test_parse_callback_query_rejects_bool_ids() -> None:
    from src.core.telegram import parse_callback_query

    cq = {
        "id": "cq",
        "from": {"id": 42},
        "message": {"message_id": 3, "chat": {"id": 10}},
        "data": "x",
    }
    assert parse_callback_query({"update_id": 1, "callback_query": cq}) is not None
    assert parse_callback_query({"update_id": True, "callback_query": cq}) is None
    assert parse_callback_query({"update_id": 1, "callback_query": {**cq, "from": {"id": False}}}) is None
    assert parse_callback_query({"update_id": 1, "callback_query": {**cq, "message": "nope"}}) is None


def test_token_redacting_filter_redacts_exception_args() -> None:
    import logging
    from src.core.telegram import TokenRedactingFilter

    token = "999888:BOT_SECRET"
    flt = TokenRedactingFilter(token=token)
    err = RuntimeError(f"failed GET https://api.telegram.org/bot{token}/getMe")
    record = logging.LogRecord("t", logging.ERROR, "x.py", 1, "boom: %s", (err,), None)
    flt.filter(record)
    assert token not in record.getMessage()
    assert "<REDACTED>" in record.getMessage()


def test_token_redacting_filter_redacts_traceback_text() -> None:
    import logging
    import sys
    from src.core.telegram import TokenRedactingFilter

    token = "999888:BOT_SECRET"
    flt = TokenRedactingFilter(token=token)
    try:
        raise ValueError(f"token {token}")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, "x.py", 1, "oops", (), sys.exc_info())
    flt.filter(record)
    rendered = logging.Formatter().format(record)
    assert token not in rendered


def test_sanitize_token_redacts_url_encoded_token() -> None:
    from src.core.telegram import sanitize_token

    token = "123456:ABC_secret"
    assert "ABC_secret" not in sanitize_token("q=123456%3AABC_secret&x=1", token)
    assert "ABC" not in sanitize_token("https%3A%2F%2Fapi.telegram.org%2Fbot123456%3AABC%2FgetMe")
    shaped = "leak 1234567890:AAH" + "x" * 32 + " end"
    assert "AAH" not in sanitize_token(shaped)

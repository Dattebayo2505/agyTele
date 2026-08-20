"""Telegram glue: pure helpers + async HTTP client with media + webhook support."""
from __future__ import annotations

import asyncio
import html
import logging
import mimetypes
from pathlib import Path
import re
from dataclasses import dataclass
from typing import Any

from src.config import TelegramConfig

LOG = logging.getLogger("antigravity_telegram_bridge.telegram")

MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024
MAX_PHOTO_SIZE_BYTES = 10 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv", ".wmv", ".m4v"}


@dataclass(frozen=True)
class InboundMessage:
    update_id: int
    chat_id: int
    user_id: int
    message_id: int
    text: str
    message_thread_id: int | None = None
    photo: list[dict[str, Any]] | None = None
    document: dict[str, Any] | None = None
    reply_to_message_id: int | None = None
    reply_to_bot_username: str | None = None


@dataclass(frozen=True)
class CallbackQuery:
    update_id: int
    callback_query_id: str
    chat_id: int
    user_id: int
    message_id: int
    data: str
    message_thread_id: int | None = None


# Telegram inline keyboards are nested lists of dicts: list[list[Button]].
InlineKeyboard = list[list[dict[str, Any]]]


def parse_update(update: dict[str, Any]) -> InboundMessage | None:
    msg = update.get("message")
    if not isinstance(msg, dict):
        return None
    text = msg.get("text") or msg.get("caption") or ""
    photo = msg.get("photo")
    doc = msg.get("document")
    if not text and photo is None and doc is None:
        return None
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    cid = chat.get("id")
    uid = sender.get("id")
    uid_n = update.get("update_id")
    mid = msg.get("message_id")
    thread_id = msg.get("message_thread_id")
    if not isinstance(cid, int) or not isinstance(uid, int) or not isinstance(uid_n, int) or not isinstance(mid, int):
        return None

    reply_to = msg.get("reply_to_message")
    reply_to_mid = None
    reply_to_bot = None
    if isinstance(reply_to, dict):
        reply_to_mid = reply_to.get("message_id")
        reply_from = reply_to.get("from")
        if isinstance(reply_from, dict):
            reply_to_bot = reply_from.get("username")

    return InboundMessage(
        update_id=uid_n,
        chat_id=cid,
        user_id=uid,
        message_id=mid,
        text=text,
        message_thread_id=thread_id if isinstance(thread_id, int) else None,
        photo=list(photo) if isinstance(photo, list) else None,
        document=doc if isinstance(doc, dict) else None,
        reply_to_message_id=reply_to_mid if isinstance(reply_to_mid, int) else None,
        reply_to_bot_username=reply_to_bot if isinstance(reply_to_bot, str) else None,
    )


def parse_callback_query(update: dict[str, Any]) -> CallbackQuery | None:
    cq = update.get("callback_query")
    if not isinstance(cq, dict):
        return None
    cq_id = cq.get("id")
    sender = cq.get("from") or {}
    user_id = sender.get("id")
    inner_msg = cq.get("message") or {}
    chat = inner_msg.get("chat") or {}
    chat_id = chat.get("id")
    thread_id = inner_msg.get("message_thread_id")
    message_id = inner_msg.get("message_id")
    data = cq.get("data")
    update_id = update.get("update_id")
    if (
        not isinstance(cq_id, str)
        or not isinstance(user_id, int)
        or not isinstance(chat_id, int)
        or not isinstance(message_id, int)
        or not isinstance(data, str)
        or not isinstance(update_id, int)
    ):
        return None
    return CallbackQuery(
        update_id=update_id,
        callback_query_id=cq_id,
        chat_id=chat_id,
        user_id=user_id,
        message_id=message_id,
        data=data,
        message_thread_id=thread_id if isinstance(thread_id, int) else None,
    )


def is_authorized_user(user_id: int, cfg: TelegramConfig) -> bool:
    return user_id in cfg.allowed_user_ids


def is_authorized_chat(chat_id: int, cfg: TelegramConfig) -> bool:
    return not cfg.allowed_chat_ids or chat_id in cfg.allowed_chat_ids


def is_authorized(msg: InboundMessage, cfg: TelegramConfig) -> bool:
    if not is_authorized_user(msg.user_id, cfg):
        return False
    return is_authorized_chat(msg.chat_id, cfg)


def balance_html_tags(text: str) -> str:
    """Ensure all Telegram HTML tags are properly closed and balanced."""
    allowed_tags = {
        "b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
        "code", "pre", "blockquote", "tg-spoiler", "a",
    }
    tag_pattern = re.compile(r"</?([a-zA-Z\-]+)(?:\s+[^>]*)?>")
    stack: list[str] = []

    for match in tag_pattern.finditer(text):
        tag_str = match.group(0)
        tag_name = match.group(1).lower()
        if tag_name not in allowed_tags:
            continue
        if tag_str.startswith("</"):
            if stack and stack[-1] == tag_name:
                stack.pop()
            elif tag_name in stack:
                while stack and stack[-1] != tag_name:
                    stack.pop()
                if stack:
                    stack.pop()
        else:
            stack.append(tag_name)

    if stack:
        text = text + "".join(f"</{t}>" for t in reversed(stack))
    return text


def markdown_to_telegram_html(text: str) -> str:
    """Convert standard CommonMark/Markdown into Telegram-safe HTML.

    Supports:
    - Code blocks with optional language: ```lang\\ncode\\n``` -> <pre><code class="language-lang">code</code></pre>
    - Inline code: `code` -> <code>code</code>
    - LaTeX Math: $$...$$ -> <pre>...</pre> and $...$ -> <code>...</code>
    - Markdown Tables: aligned and wrapped in <pre>...</pre>
    - Task Lists: - [ ] -> ☐ and - [x] -> ☑
    - Bullet Lists: *, -, + -> • (and indented sub-bullets ◦, ▪)
    - Horizontal Rules: ---, ***, ___ -> ───────────────
    - Bold + Italic: ***text*** -> <b><i>text</i></b>
    - Bold: **text** or __text__ -> <b>text</b>
    - Italic: *text* or _text_ -> <i>text</i> (preserving snake_case)
    - Strikethrough: ~~text~~ -> <s>text</s>
    - Spoilers: ||text|| -> <tg-spoiler>text</tg-spoiler>
    - Links: [text](https://...) -> <a href="https://...">text</a>
    - Headings: # Heading -> <b>Heading</b>
    - Blockquotes: > quote -> <blockquote>quote</blockquote>
    - Escapes HTML entities (<, >, &) safely outside code blocks and formatted tags.
    - Automatically balances and closes any open HTML tags.
    """
    if not text:
        return ""

    # 1. Extract code blocks
    code_blocks: list[str] = []

    def _save_code_block(match: re.Match) -> str:
        lang = (match.group(1) or "").strip()
        code = match.group(2)
        if code.endswith("\r\n"):
            code = code[:-2]
        elif code.endswith("\n"):
            code = code[:-1]
        escaped_code = html.escape(code, quote=False)
        if lang:
            escaped_lang = html.escape(lang, quote=False)
            html_block = f'<pre><code class="language-{escaped_lang}">{escaped_code}</code></pre>'
        else:
            html_block = f"<pre>{escaped_code}</pre>"
        idx = len(code_blocks)
        code_blocks.append(html_block)
        return f"@@@TG_CB_{idx}@@@"

    code_block_pattern = re.compile(r"```([a-zA-Z0-9_\-\+#]*)\r?\n?(.*?)```", re.DOTALL)
    processed = code_block_pattern.sub(_save_code_block, text)

    # 2. Extract block math ($$ ... $$)
    def _save_math_block(match: re.Match) -> str:
        math_content = match.group(1).strip()
        escaped_math = html.escape(math_content, quote=False)
        idx = len(code_blocks)
        code_blocks.append(f"<pre>{escaped_math}</pre>")
        return f"@@@TG_CB_{idx}@@@"

    math_block_pattern = re.compile(r"\$\$\r?\n?(.*?)\r?\n?\$\$", re.DOTALL)
    processed = math_block_pattern.sub(_save_math_block, processed)

    # 3. Extract Markdown tables
    def _is_table_separator(line: str) -> bool:
        s = line.strip()
        if "|" not in s:
            return False
        return bool(re.match(r"^[ \t]*\|?[\s:\-|]+\|?[ \t]*$", s) and re.search(r"[-:]{3,}", s))

    lines = processed.split("\n")
    table_processed_lines: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if i + 1 < len(lines) and "|" in line and _is_table_separator(lines[i + 1]):
            table_lines = [line, lines[i + 1]]
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                table_lines.append(lines[i])
                i += 1

            rows: list[list[str]] = []
            for tl in table_lines:
                if _is_table_separator(tl):
                    continue
                raw_cols = tl.strip().split("|")
                if tl.strip().startswith("|"):
                    raw_cols = raw_cols[1:]
                if tl.strip().endswith("|") and raw_cols:
                    raw_cols = raw_cols[:-1]
                cols = [c.strip() for c in raw_cols]
                if cols:
                    rows.append(cols)

            if rows:
                max_cols = max(len(r) for r in rows)
                widths = [0] * max_cols
                for r in rows:
                    for c_idx, c in enumerate(r):
                        widths[c_idx] = max(widths[c_idx], len(c))

                formatted_lines: list[str] = []
                for r_idx, r in enumerate(rows):
                    padded = [
                        (r[c_idx] if c_idx < len(r) else "").ljust(widths[c_idx])
                        for c_idx in range(max_cols)
                    ]
                    formatted_lines.append(" | ".join(padded))
                    if r_idx == 0 and len(rows) > 1:
                        sep = "-+-".join("-" * widths[c_idx] for c_idx in range(max_cols))
                        formatted_lines.append(sep)

                escaped_table = html.escape("\n".join(formatted_lines), quote=False)
                tb_idx = len(code_blocks)
                code_blocks.append(f"<pre>{escaped_table}</pre>")
                table_processed_lines.append(f"@@@TG_CB_{tb_idx}@@@")
            else:
                table_processed_lines.extend(table_lines)
        else:
            table_processed_lines.append(line)
            i += 1

    processed = "\n".join(table_processed_lines)

    # 4. Extract inline code (`...`)
    inline_codes: list[str] = []

    def _save_inline_code(match: re.Match) -> str:
        code = match.group(1)
        escaped_code = html.escape(code, quote=False)
        idx = len(inline_codes)
        inline_codes.append(f"<code>{escaped_code}</code>")
        return f"@@@TG_IC_{idx}@@@"

    inline_code_pattern = re.compile(r"`([^`\n]+)`")
    processed = inline_code_pattern.sub(_save_inline_code, processed)

    # 5. Extract inline math ($...$)
    def _save_inline_math(match: re.Match) -> str:
        math_content = match.group(1).strip()
        escaped_math = html.escape(math_content, quote=False)
        idx = len(inline_codes)
        inline_codes.append(f"<code>{escaped_math}</code>")
        return f"@@@TG_IC_{idx}@@@"

    inline_math_pattern = re.compile(r"(?<!\$)\$(?!\s)([^\$\n]+?)(?<!\s)\$(?!\$)")
    processed = inline_math_pattern.sub(_save_inline_math, processed)

    # 6. Escape HTML characters in remaining text
    processed = html.escape(processed, quote=False)

    # 7. Task lists / Checklists
    processed = re.sub(r"(?m)^([ \t]*)[*\-+]\s+\[ \]\s+(.*)$", r"\1☐ \2", processed)
    processed = re.sub(r"(?m)^([ \t]*)[*\-+]\s+\[[xX]\]\s+(.*)$", r"\1☑ \2", processed)

    # 8. Bullet lists (*, -, +)
    processed = re.sub(r"(?m)^ {4,}[*\-+]\s+(.*)$", r"    ▪ \1", processed)
    processed = re.sub(r"(?m)^ {2,3}[*\-+]\s+(.*)$", r"  ◦ \1", processed)
    processed = re.sub(r"(?m)^[ \t]*[*\-+]\s+(.*)$", r"• \1", processed)

    # 9. Horizontal rules (---, ***, ___)
    processed = re.sub(r"(?m)^[ \t]*[-*_]{3,}[ \t]*$", "───────────────", processed)

    # 10. Links: [text](url)
    def _replace_link(match: re.Match) -> str:
        link_text = match.group(1)
        url = match.group(2).strip().replace('"', '&quot;')
        return f'<a href="{url}">{link_text}</a>'

    link_pattern = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s\)]+)\)")
    processed = link_pattern.sub(_replace_link, processed)

    # 11. Spoilers: ||text||
    processed = re.sub(r"\|\|(.+?)\|\|", r"<tg-spoiler>\1</tg-spoiler>", processed)

    # 12. Bold + Italic: ***text***
    processed = re.sub(r"\*\*\*([^\*\n]+?)\*\*\*", r"<b><i>\1</i></b>", processed)

    # 13. Bold: **text** or __text__
    processed = re.sub(r"\*\*([^\*\n]+?)\*\*", r"<b>\1</b>", processed)
    processed = re.sub(r"(?<!\w)__(?!\s)(.+?)(?<!\s)__(?!\w)", r"<b>\1</b>", processed)

    # 14. Italic: *text* or _text_
    processed = re.sub(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", processed)
    processed = re.sub(r"(?<!\w)_(?!\s)([^_\n]+?)(?<!\s)_(?!\w)", r"<i>\1</i>", processed)

    # 15. Strikethrough: ~~text~~
    processed = re.sub(r"~~([^~\n]+?)~~", r"<s>\1</s>", processed)

    # 16. Headings: # Heading
    def _replace_headings(match: re.Match) -> str:
        heading_text = match.group(2)
        return f"<b>{heading_text}</b>"

    processed = re.sub(r"^(#{1,6})\s+(.+)$", _replace_headings, processed, flags=re.MULTILINE)

    # 17. Blockquotes: > line
    lines = processed.split("\n")
    new_lines: list[str] = []
    in_quote = False
    quote_acc: list[str] = []

    for line in lines:
        if line.startswith("&gt; ") or line == "&gt;":
            q_line = line[5:] if line.startswith("&gt; ") else ""
            in_quote = True
            quote_acc.append(q_line)
        elif in_quote:
            quote_text = "\n".join(quote_acc)
            new_lines.append(f"<blockquote>{quote_text}</blockquote>")
            quote_acc = []
            in_quote = False
            new_lines.append(line)
        else:
            new_lines.append(line)
    if in_quote:
        quote_text = "\n".join(quote_acc)
        new_lines.append(f"<blockquote>{quote_text}</blockquote>")

    processed = "\n".join(new_lines)

    # 18. Restore inline codes and math
    for idx, code_html in enumerate(inline_codes):
        processed = processed.replace(f"@@@TG_IC_{idx}@@@", code_html)

    # 19. Restore code blocks, tables, and math blocks
    for idx, block_html in enumerate(code_blocks):
        processed = processed.replace(f"@@@TG_CB_{idx}@@@", block_html)

    # 20. Ensure all HTML tags are closed and balanced
    return balance_html_tags(processed)


def chunk_message(text: str, max_len: int = 3900) -> list[str]:
    """Split text into chunks that fit within Telegram message limits.

    Prefers splitting on paragraph breaks (\\n\\n), then line breaks (\\n),
    then sentence breaks (. / ! / ?), and finally hard splits if necessary.
    """
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= max_len:
            chunks.append(remaining)
            break

        min_search = int(max_len * 0.5)
        # 1. Try double newline (paragraph break)
        cut = remaining.rfind("\n\n", min_search, max_len)
        if cut != -1:
            chunk = remaining[:cut]
            remaining = remaining[cut + 2:]
        else:
            # 2. Try single newline
            cut = remaining.rfind("\n", min_search, max_len)
            if cut != -1:
                chunk = remaining[:cut]
                remaining = remaining[cut + 1:]
            else:
                # 3. Try sentence boundary
                sentence_match = None
                for boundary in (". ", "! ", "? "):
                    pos = remaining.rfind(boundary, min_search, max_len)
                    if pos != -1 and (sentence_match is None or pos > sentence_match):
                        sentence_match = pos + len(boundary)
                if sentence_match is not None:
                    chunk = remaining[:sentence_match]
                    remaining = remaining[sentence_match:]
                else:
                    # 4. Hard split at max_len
                    chunk = remaining[:max_len]
                    remaining = remaining[max_len:]

        chunks.append(chunk)

    return chunks


def sanitize_token(text: str, token: str = "") -> str:
    """Redact Telegram bot tokens from URLs and error messages."""
    if not text:
        return ""
    if token:
        text = text.replace(token, "<REDACTED>")
    return re.sub(r"(/bot)[^/\s?#]+", r"\1<REDACTED>", text)


class TokenRedactingFilter(logging.Filter):
    """Logging filter that redacts Telegram bot tokens from log records."""

    def __init__(self, token: str = "") -> None:
        super().__init__()
        self.token = token

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = sanitize_token(record.msg, self.token)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    sanitize_token(arg, self.token) if isinstance(arg, str) else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: sanitize_token(v, self.token) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def _prepare_html_chunks(raw: str, max_chars: int = 3900) -> list[tuple[str, str | None, str]]:
    """Convert raw markdown chunk to HTML, splitting adaptively if HTML exceeds max_chars.

    Returns list of (formatted_text, parse_mode, raw_text).
    """
    if not raw:
        return []

    html_text = markdown_to_telegram_html(raw)
    if len(html_text) <= max_chars:
        return [(html_text, "HTML", raw)]

    # If markdown text can be split further, divide and recurse
    if len(raw) > 50:
        sub = chunk_message(raw, max_len=max(len(raw) // 2, 25))
        if len(sub) > 1:
            out: list[tuple[str, str | None, str]] = []
            for s in sub:
                out.extend(_prepare_html_chunks(s, max_chars=max_chars))
            return out

    # If raw cannot be split further or HTML entity explosion still exceeds limit,
    # fall back to plain text chunking
    plain_chunks = chunk_message(raw, max_len=max_chars)
    return [(pc, None, pc) for pc in plain_chunks]


def prepare_message_chunks(
    text: str,
    parse_mode: str | None = "HTML",
    max_len: int = 3900,
) -> list[tuple[str, str | None, str]]:
    """Split text and convert to HTML if requested, ensuring all chunks fit max_len.

    Returns list of tuples: (chunk_text_to_send, parse_mode_or_none, original_raw_chunk).
    """
    if not text:
        return []

    if parse_mode != "HTML":
        return [(c, parse_mode, c) for c in chunk_message(text, max_len=max_len)]

    raw_chunks = chunk_message(text, max_len=max_len)
    final_chunks: list[tuple[str, str | None, str]] = []
    for raw in raw_chunks:
        final_chunks.extend(_prepare_html_chunks(raw, max_chars=max_len))

    return final_chunks


import httpx


class TelegramClient:
    """Thin async wrapper around the Telegram bot HTTP API."""

    def __init__(self, bot_token: str, *, base_url: str = "https://api.telegram.org") -> None:
        self._base = f"{base_url}/bot{bot_token}"
        self._bot_token = bot_token
        self._client: httpx.AsyncClient | None = None
        self._filter = TokenRedactingFilter(bot_token)
        LOG.addFilter(self._filter)

    def _sanitize(self, text: str) -> str:
        return sanitize_token(text, self._bot_token)

    async def __aenter__(self) -> "TelegramClient":
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(35.0))
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._client is not None
        await self._client.aclose()
        self._client = None

    async def _post(self, endpoint: str, **kwargs: Any) -> httpx.Response:
        assert self._client is not None
        url = f"{self._base}/{endpoint.lstrip('/')}"
        max_retries = 3
        for attempt in range(max_retries + 1):
            try:
                r = await self._client.post(url, **kwargs)
            except httpx.HTTPError as exc:
                sanitized = self._sanitize(str(exc))
                raise RuntimeError(f"HTTP request to {endpoint} failed: {sanitized}") from None
            except Exception as exc:
                sanitized = self._sanitize(str(exc))
                raise RuntimeError(f"Request to {endpoint} failed: {sanitized}") from None

            if r.status_code == 429 and attempt < max_retries:
                retry_after = 1.0
                try:
                    data = r.json()
                    if isinstance(data, dict):
                        params = data.get("parameters")
                        if isinstance(params, dict) and "retry_after" in params:
                            retry_after = float(params["retry_after"])
                except Exception:
                    pass
                if "Retry-After" in r.headers:
                    try:
                        retry_after = float(r.headers["Retry-After"])
                    except Exception:
                        pass
                LOG.warning(
                    "Telegram rate limited (429) on %s, retrying after %s seconds (attempt %d/%d)",
                    endpoint,
                    retry_after,
                    attempt + 1,
                    max_retries,
                )
                await asyncio.sleep(retry_after)
                continue
            return r

    async def _get(self, endpoint_or_url: str, **kwargs: Any) -> httpx.Response:
        assert self._client is not None
        if endpoint_or_url.startswith("http://") or endpoint_or_url.startswith("https://"):
            url = endpoint_or_url
            endpoint = endpoint_or_url.split("/")[-1]
        else:
            url = f"{self._base}/{endpoint_or_url.lstrip('/')}"
            endpoint = endpoint_or_url

        max_retries = 3
        for attempt in range(max_retries + 1):
            try:
                r = await self._client.get(url, **kwargs)
            except httpx.HTTPError as exc:
                sanitized = self._sanitize(str(exc))
                raise RuntimeError(f"HTTP request to {endpoint} failed: {sanitized}") from None
            except Exception as exc:
                sanitized = self._sanitize(str(exc))
                raise RuntimeError(f"Request to {endpoint} failed: {sanitized}") from None

            if r.status_code == 429 and attempt < max_retries:
                retry_after = 1.0
                try:
                    data = r.json()
                    if isinstance(data, dict):
                        params = data.get("parameters")
                        if isinstance(params, dict) and "retry_after" in params:
                            retry_after = float(params["retry_after"])
                except Exception:
                    pass
                if "Retry-After" in r.headers:
                    try:
                        retry_after = float(r.headers["Retry-After"])
                    except Exception:
                        pass
                LOG.warning(
                    "Telegram rate limited (429) on %s, retrying after %s seconds (attempt %d/%d)",
                    endpoint,
                    retry_after,
                    attempt + 1,
                    max_retries,
                )
                await asyncio.sleep(retry_after)
                continue
            return r

    async def get_me(self) -> dict[str, Any]:
        r = await self._get("getMe")
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"telegram getMe failed: {data.get('description')}"))
        return dict(data.get("result") or {})

    async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
        r = await self._get("getUpdates", params={
            "offset": offset,
            "timeout": timeout,
            "allowed_updates": '["message","callback_query"]',
        })
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"telegram getUpdates failed: {data.get('description')}"))
        return list(data.get("result") or [])

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        keyboard: InlineKeyboard | None = None,
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int | None:
        if not text:
            return None
        first_message_id: int | None = None
        chunks = prepare_message_chunks(text, parse_mode=parse_mode, max_len=3900)
        for i, (chunk_text, use_parse_mode, raw_chunk) in enumerate(chunks):
            payload: dict[str, Any] = {"chat_id": chat_id, "text": chunk_text}
            if use_parse_mode is not None:
                payload["parse_mode"] = use_parse_mode
            if message_thread_id is not None:
                payload["message_thread_id"] = message_thread_id
            if reply_to_message_id is not None and i == 0:
                payload["reply_to_message_id"] = reply_to_message_id
            if i == 0 and keyboard is not None:
                payload["reply_markup"] = {"inline_keyboard": keyboard}
            r = await self._post("sendMessage", json=payload)
            data = r.json()
            if not data.get("ok"):
                desc = str(data.get("description", ""))
                desc_lower = desc.lower()
                # If Telegram failed due to entity parsing or message length, retry sending as plain text
                if use_parse_mode and (
                    "can't parse entities" in desc_lower
                    or "entity" in desc_lower
                    or "too long" in desc_lower
                    or "bad request" in desc_lower
                ):
                    LOG.warning(
                        "Telegram sendMessage failed on chat=%s with mode=%s (%s), falling back to plain text",
                        chat_id,
                        use_parse_mode,
                        self._sanitize(desc),
                    )
                    plain_subchunks = chunk_message(raw_chunk, max_len=3900)
                    for j, plain_c in enumerate(plain_subchunks):
                        fallback_payload: dict[str, Any] = {"chat_id": chat_id, "text": plain_c}
                        if message_thread_id is not None:
                            fallback_payload["message_thread_id"] = message_thread_id
                        if reply_to_message_id is not None and i == 0 and j == 0:
                            fallback_payload["reply_to_message_id"] = reply_to_message_id
                        if i == 0 and j == 0 and keyboard is not None:
                            fallback_payload["reply_markup"] = {"inline_keyboard": keyboard}
                        r = await self._post("sendMessage", json=fallback_payload)
                        data = r.json()
                        if not data.get("ok"):
                            raise RuntimeError(self._sanitize(f"sendMessage fallback failed: {data.get('description')}"))
                        if i == 0 and j == 0 and first_message_id is None:
                            res = data.get("result") or {}
                            mid = res.get("message_id")
                            if isinstance(mid, int):
                                first_message_id = mid
                else:
                    raise RuntimeError(self._sanitize(f"sendMessage failed: {data.get('description')}"))

            if i == 0 and first_message_id is None:
                res = data.get("result") or {}
                mid = res.get("message_id")
                if isinstance(mid, int):
                    first_message_id = mid
        return first_message_id

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        keyboard: InlineKeyboard | None = None,
        parse_mode: str | None = "HTML",
    ) -> None:
        formatted_text = markdown_to_telegram_html(text) if parse_mode == "HTML" else text
        if parse_mode == "HTML" and len(formatted_text) > 4096:
            formatted_text = text[:4096]
            parse_mode = None
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": formatted_text,
        }
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        if keyboard is not None:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        else:
            payload["reply_markup"] = {"inline_keyboard": []}
        r = await self._post("editMessageText", json=payload)
        data = r.json()
        if not data.get("ok"):
            desc = str(data.get("description", "")).lower()
            if "not modified" in desc:
                return
            if parse_mode and ("can't parse entities" in desc or "entity" in desc or "too long" in desc):
                LOG.warning("HTML parsing/length failed for editMessageText (%s), falling back to plain text", self._sanitize(desc))
                payload["text"] = text[:4096]
                payload.pop("parse_mode", None)
                r = await self._post("editMessageText", json=payload)
                data = r.json()
                if not data.get("ok"):
                    desc2 = str(data.get("description", "")).lower()
                    if "not modified" in desc2:
                        return
                    raise RuntimeError(self._sanitize(f"editMessageText fallback failed: {data.get('description')}"))
                return
            raise RuntimeError(self._sanitize(f"editMessageText failed: {data.get('description')}"))

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = "",
    ) -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        r = await self._post("answerCallbackQuery", json=payload)
        data = r.json()
        if not data.get("ok"):
            return

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        """Delete a message."""
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id}
        r = await self._post("deleteMessage", json=payload)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"deleteMessage failed: {data.get('description')}"))

    async def send_chat_action(self, chat_id: int, action: str = "typing", message_thread_id: int | None = None) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "action": action}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        r = await self._post(
            "sendChatAction",
            json=payload,
        )
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"sendChatAction failed: {data.get('description')}"))

    async def get_file(self, file_id: str) -> bytes:
        r = await self._get("getFile", params={"file_id": file_id})
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"getFile failed: {data.get('description')}"))
        file_path = data["result"]["file_path"]
        r2 = await self._get(f"https://api.telegram.org/file/bot{self._bot_token}/{file_path}")
        r2.raise_for_status()
        return r2.content

    async def set_webhook(self, url: str, secret_token: str = "") -> dict[str, Any]:
        params: dict[str, Any] = {"url": url}
        if secret_token:
            params["secret_token"] = secret_token
        r = await self._get("setWebhook", params=params)
        return r.json()

    async def delete_webhook(self) -> dict[str, Any]:
        r = await self._get("deleteWebhook")
        return r.json()

    async def send_document(
        self,
        chat_id: int,
        file_path: Path | str,
        *,
        caption: str = "",
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int | None:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        mime_type, _ = mimetypes.guess_type(str(p))
        if not mime_type:
            mime_type = "application/octet-stream"

        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            if parse_mode == "HTML":
                formatted_caption = markdown_to_telegram_html(caption)
                if len(formatted_caption) > 1024:
                    formatted_caption = caption[:1024]
                    parse_mode = None
            else:
                formatted_caption = caption[:1024]
            if len(formatted_caption) > 1024:
                formatted_caption = formatted_caption[:1024]
            data["caption"] = formatted_caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if message_thread_id is not None:
            data["message_thread_id"] = str(message_thread_id)
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        file_bytes = p.read_bytes()
        files = {"document": (p.name, file_bytes, mime_type)}
        r = await self._post("sendDocument", data=data, files=files)
        res = r.json()
        if not res.get("ok"):
            desc = str(res.get("description", ""))
            if parse_mode and ("can't parse entities" in desc.lower() or "entity" in desc.lower() or "too long" in desc.lower()):
                LOG.warning("HTML parsing failed in caption (%s), falling back to plain caption", self._sanitize(desc))
                data["caption"] = caption[:1024]
                data.pop("parse_mode", None)
                r = await self._post("sendDocument", data=data, files=files)
                res = r.json()
            if not res.get("ok"):
                raise RuntimeError(self._sanitize(f"sendDocument failed: {res.get('description')}"))
        result = res.get("result") or {}
        mid = result.get("message_id")
        return mid if isinstance(mid, int) else None

    async def send_photo(
        self,
        chat_id: int,
        file_path: Path | str,
        *,
        caption: str = "",
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int | None:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        mime_type, _ = mimetypes.guess_type(str(p))
        if not mime_type:
            mime_type = "image/jpeg"

        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            if parse_mode == "HTML":
                formatted_caption = markdown_to_telegram_html(caption)
                if len(formatted_caption) > 1024:
                    formatted_caption = caption[:1024]
                    parse_mode = None
            else:
                formatted_caption = caption[:1024]
            if len(formatted_caption) > 1024:
                formatted_caption = formatted_caption[:1024]
            data["caption"] = formatted_caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if message_thread_id is not None:
            data["message_thread_id"] = str(message_thread_id)
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        file_bytes = p.read_bytes()
        files = {"photo": (p.name, file_bytes, mime_type)}
        r = await self._post("sendPhoto", data=data, files=files)
        res = r.json()
        if not res.get("ok"):
            desc = str(res.get("description", ""))
            if parse_mode and ("can't parse entities" in desc.lower() or "entity" in desc.lower() or "too long" in desc.lower()):
                LOG.warning("HTML parsing failed in caption (%s), falling back to plain caption", self._sanitize(desc))
                data["caption"] = caption[:1024]
                data.pop("parse_mode", None)
                r = await self._post("sendPhoto", data=data, files=files)
                res = r.json()
            if not res.get("ok"):
                raise RuntimeError(self._sanitize(f"sendPhoto failed: {res.get('description')}"))
        result = res.get("result") or {}
        mid = result.get("message_id")
        return mid if isinstance(mid, int) else None

    async def send_video(
        self,
        chat_id: int,
        file_path: Path | str,
        *,
        caption: str = "",
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int | None:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        mime_type, _ = mimetypes.guess_type(str(p))
        if not mime_type:
            mime_type = "video/mp4"

        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            if parse_mode == "HTML":
                formatted_caption = markdown_to_telegram_html(caption)
                if len(formatted_caption) > 1024:
                    formatted_caption = caption[:1024]
                    parse_mode = None
            else:
                formatted_caption = caption[:1024]
            if len(formatted_caption) > 1024:
                formatted_caption = formatted_caption[:1024]
            data["caption"] = formatted_caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if message_thread_id is not None:
            data["message_thread_id"] = str(message_thread_id)
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        file_bytes = p.read_bytes()
        files = {"video": (p.name, file_bytes, mime_type)}
        r = await self._post("sendVideo", data=data, files=files)
        res = r.json()
        if not res.get("ok"):
            desc = str(res.get("description", ""))
            if parse_mode and ("can't parse entities" in desc.lower() or "entity" in desc.lower() or "too long" in desc.lower()):
                LOG.warning("HTML parsing failed in caption (%s), falling back to plain caption", self._sanitize(desc))
                data["caption"] = caption[:1024]
                data.pop("parse_mode", None)
                r = await self._post("sendVideo", data=data, files=files)
                res = r.json()
            if not res.get("ok"):
                raise RuntimeError(self._sanitize(f"sendVideo failed: {res.get('description')}"))
        result = res.get("result") or {}
        mid = result.get("message_id")
        return mid if isinstance(mid, int) else None

    async def send_file(
        self,
        chat_id: int,
        file_path: Path | str,
        *,
        caption: str = "",
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int | None:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")

        file_size = p.stat().st_size
        if file_size > MAX_FILE_SIZE_BYTES:
            raise ValueError(
                f"File size ({file_size / (1024 * 1024):.1f}MB) exceeds Telegram bot API limit of 50MB: {p.name}"
            )

        suffix = p.suffix.lower()
        if suffix in IMAGE_EXTENSIONS:
            if file_size <= MAX_PHOTO_SIZE_BYTES:
                return await self.send_photo(
                    chat_id,
                    p,
                    caption=caption,
                    message_thread_id=message_thread_id,
                    reply_to_message_id=reply_to_message_id,
                    parse_mode=parse_mode,
                )
            else:
                return await self.send_document(
                    chat_id,
                    p,
                    caption=caption,
                    message_thread_id=message_thread_id,
                    reply_to_message_id=reply_to_message_id,
                    parse_mode=parse_mode,
                )
        elif suffix in VIDEO_EXTENSIONS:
            return await self.send_video(
                chat_id,
                p,
                caption=caption,
                message_thread_id=message_thread_id,
                reply_to_message_id=reply_to_message_id,
                parse_mode=parse_mode,
            )
        else:
            return await self.send_document(
                chat_id,
                p,
                caption=caption,
                message_thread_id=message_thread_id,
                reply_to_message_id=reply_to_message_id,
                parse_mode=parse_mode,
            )


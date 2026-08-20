"""Telegram glue: pure helpers + async HTTP client with media + webhook support."""
from __future__ import annotations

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


import httpx


class TelegramClient:
    """Thin async wrapper around the Telegram bot HTTP API."""

    def __init__(self, bot_token: str, *, base_url: str = "https://api.telegram.org") -> None:
        self._base = f"{base_url}/bot{bot_token}"
        self._bot_token = bot_token
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "TelegramClient":
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(35.0))
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._client is not None
        await self._client.aclose()
        self._client = None

    async def get_me(self) -> dict[str, Any]:
        assert self._client is not None
        r = await self._client.get(f"{self._base}/getMe")
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"telegram getMe failed: {data.get('description')}")
        return dict(data.get("result") or {})

    async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
        assert self._client is not None
        r = await self._client.get(f"{self._base}/getUpdates", params={
            "offset": offset,
            "timeout": timeout,
            "allowed_updates": '["message","callback_query"]',
        })
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"telegram getUpdates failed: {data.get('description')}")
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
        assert self._client is not None
        first_message_id: int | None = None
        chunks = chunk_message(text)
        for i, chunk in enumerate(chunks):
            chunk_text = chunk
            use_parse_mode = parse_mode
            if use_parse_mode == "HTML":
                chunk_text = markdown_to_telegram_html(chunk)

            payload: dict[str, Any] = {"chat_id": chat_id, "text": chunk_text}
            if use_parse_mode is not None:
                payload["parse_mode"] = use_parse_mode
            if message_thread_id is not None:
                payload["message_thread_id"] = message_thread_id
            if reply_to_message_id is not None and i == 0:
                payload["reply_to_message_id"] = reply_to_message_id
            if i == 0 and keyboard is not None:
                payload["reply_markup"] = {"inline_keyboard": keyboard}
            r = await self._client.post(f"{self._base}/sendMessage", json=payload)
            data = r.json()
            if not data.get("ok"):
                desc = str(data.get("description", ""))
                # If Telegram failed due to entity parsing error, retry sending as plain text
                if use_parse_mode and ("can't parse entities" in desc.lower() or "entity" in desc.lower()):
                    LOG.warning("HTML parsing failed on chat=%s (%s), falling back to plain text", chat_id, desc)
                    payload["text"] = chunk
                    payload.pop("parse_mode", None)
                    r = await self._client.post(f"{self._base}/sendMessage", json=payload)
                    data = r.json()

                if not data.get("ok"):
                    raise RuntimeError(f"sendMessage failed: {data.get('description')}")
            if i == 0:
                result = data.get("result") or {}
                mid = result.get("message_id")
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
        assert self._client is not None
        formatted_text = markdown_to_telegram_html(text) if parse_mode == "HTML" else text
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
        r = await self._client.post(f"{self._base}/editMessageText", json=payload)
        data = r.json()
        if not data.get("ok"):
            desc = str(data.get("description", "")).lower()
            if "not modified" in desc:
                return
            if parse_mode and ("can't parse entities" in desc or "entity" in desc):
                LOG.warning("HTML parsing failed for editMessageText (%s), falling back to plain text", desc)
                payload["text"] = text
                payload.pop("parse_mode", None)
                r = await self._client.post(f"{self._base}/editMessageText", json=payload)
                data = r.json()
                if not data.get("ok"):
                    desc2 = str(data.get("description", "")).lower()
                    if "not modified" in desc2:
                        return
                    raise RuntimeError(f"editMessageText fallback failed: {data.get('description')}")
                return
            raise RuntimeError(f"editMessageText failed: {data.get('description')}")

    async def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = "",
    ) -> None:
        assert self._client is not None
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        r = await self._client.post(f"{self._base}/answerCallbackQuery", json=payload)
        data = r.json()
        if not data.get("ok"):
            return

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        """Delete a message."""
        assert self._client is not None
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id}
        r = await self._client.post(f"{self._base}/deleteMessage", json=payload)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"deleteMessage failed: {data.get('description')}")

    async def send_chat_action(self, chat_id: int, action: str = "typing", message_thread_id: int | None = None) -> None:
        assert self._client is not None
        payload: dict[str, Any] = {"chat_id": chat_id, "action": action}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        r = await self._client.post(
            f"{self._base}/sendChatAction",
            json=payload,
        )
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"sendChatAction failed: {data.get('description')}")

    async def get_file(self, file_id: str) -> bytes:
        assert self._client is not None
        r = await self._client.get(f"{self._base}/getFile", params={"file_id": file_id})
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"getFile failed: {data.get('description')}")
        file_path = data["result"]["file_path"]
        r2 = await self._client.get(
            f"https://api.telegram.org/file/bot{self._bot_token}/{file_path}")
        return r2.content

    async def set_webhook(self, url: str, secret_token: str = "") -> dict[str, Any]:
        assert self._client is not None
        params: dict[str, Any] = {"url": url}
        if secret_token:
            params["secret_token"] = secret_token
        r = await self._client.get(f"{self._base}/setWebhook", params=params)
        return r.json()

    async def delete_webhook(self) -> dict[str, Any]:
        assert self._client is not None
        r = await self._client.get(f"{self._base}/deleteWebhook")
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
        assert self._client is not None
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        mime_type, _ = mimetypes.guess_type(str(p))
        if not mime_type:
            mime_type = "application/octet-stream"

        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = markdown_to_telegram_html(caption) if parse_mode == "HTML" else caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if message_thread_id is not None:
            data["message_thread_id"] = str(message_thread_id)
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        file_bytes = p.read_bytes()
        files = {"document": (p.name, file_bytes, mime_type)}
        r = await self._client.post(f"{self._base}/sendDocument", data=data, files=files)
        res = r.json()
        if not res.get("ok"):
            desc = str(res.get("description", ""))
            if parse_mode and ("can't parse entities" in desc.lower() or "entity" in desc.lower()):
                LOG.warning("HTML parsing failed in caption (%s), falling back to plain caption", desc)
                data["caption"] = caption
                data.pop("parse_mode", None)
                r = await self._client.post(f"{self._base}/sendDocument", data=data, files=files)
                res = r.json()
            if not res.get("ok"):
                raise RuntimeError(f"sendDocument failed: {res.get('description')}")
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
        assert self._client is not None
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        mime_type, _ = mimetypes.guess_type(str(p))
        if not mime_type:
            mime_type = "image/jpeg"

        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = markdown_to_telegram_html(caption) if parse_mode == "HTML" else caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if message_thread_id is not None:
            data["message_thread_id"] = str(message_thread_id)
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        file_bytes = p.read_bytes()
        files = {"photo": (p.name, file_bytes, mime_type)}
        r = await self._client.post(f"{self._base}/sendPhoto", data=data, files=files)
        res = r.json()
        if not res.get("ok"):
            desc = str(res.get("description", ""))
            if parse_mode and ("can't parse entities" in desc.lower() or "entity" in desc.lower()):
                LOG.warning("HTML parsing failed in caption (%s), falling back to plain caption", desc)
                data["caption"] = caption
                data.pop("parse_mode", None)
                r = await self._client.post(f"{self._base}/sendPhoto", data=data, files=files)
                res = r.json()
            if not res.get("ok"):
                raise RuntimeError(f"sendPhoto failed: {res.get('description')}")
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
        assert self._client is not None
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        mime_type, _ = mimetypes.guess_type(str(p))
        if not mime_type:
            mime_type = "video/mp4"

        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = markdown_to_telegram_html(caption) if parse_mode == "HTML" else caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if message_thread_id is not None:
            data["message_thread_id"] = str(message_thread_id)
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        file_bytes = p.read_bytes()
        files = {"video": (p.name, file_bytes, mime_type)}
        r = await self._client.post(f"{self._base}/sendVideo", data=data, files=files)
        res = r.json()
        if not res.get("ok"):
            desc = str(res.get("description", ""))
            if parse_mode and ("can't parse entities" in desc.lower() or "entity" in desc.lower()):
                LOG.warning("HTML parsing failed in caption (%s), falling back to plain caption", desc)
                data["caption"] = caption
                data.pop("parse_mode", None)
                r = await self._client.post(f"{self._base}/sendVideo", data=data, files=files)
                res = r.json()
            if not res.get("ok"):
                raise RuntimeError(f"sendVideo failed: {res.get('description')}")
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

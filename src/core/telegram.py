"""Telegram glue: pure helpers + async HTTP client with media + webhook support."""
from __future__ import annotations

import asyncio
import html
import logging
import mimetypes
from pathlib import Path
import re
import secrets
import urllib.parse
from dataclasses import dataclass
from typing import Any

from src.core.config import TelegramConfig

LOG = logging.getLogger("antigravity_telegram_bridge.telegram")

MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024
MAX_PHOTO_SIZE_BYTES = 10 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv", ".wmv", ".m4v"}

# Telegram limits are measured in UTF-16 code units, not Python code points.
MESSAGE_CHUNK_LIMIT = 3900
MESSAGE_HARD_LIMIT = 4096
CAPTION_LIMIT = 1024
CALLBACK_TOAST_LIMIT = 200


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
    # Telegram media objects other than photo/document (raw Telegram dicts).
    voice: dict[str, Any] | None = None
    audio: dict[str, Any] | None = None
    video: dict[str, Any] | None = None
    video_note: dict[str, Any] | None = None
    # Text or caption of the message being replied to, for prompt context.
    reply_to_text: str | None = None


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


def _is_int(value: Any) -> bool:
    # bool is a subclass of int; a JSON `true` must never pass as an ID.
    return isinstance(value, int) and not isinstance(value, bool)


def _opt_int(value: Any) -> int | None:
    return value if _is_int(value) else None


def _opt_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _text_or_caption(msg: dict[str, Any]) -> str:
    text = msg.get("text")
    if isinstance(text, str) and text:
        return text
    caption = msg.get("caption")
    if isinstance(caption, str) and caption:
        return caption
    return ""


def parse_update(update: dict[str, Any]) -> InboundMessage | None:
    if not isinstance(update, dict):
        return None
    msg = update.get("message")
    if not isinstance(msg, dict):
        return None
    text = _text_or_caption(msg)
    photo = msg.get("photo")
    photo_list = [p for p in photo if isinstance(p, dict)] if isinstance(photo, list) else None
    doc = _opt_dict(msg.get("document"))
    voice = _opt_dict(msg.get("voice"))
    audio = _opt_dict(msg.get("audio"))
    video = _opt_dict(msg.get("video"))
    video_note = _opt_dict(msg.get("video_note"))
    has_media = bool(photo_list) or any(m is not None for m in (doc, voice, audio, video, video_note))
    if not text and not has_media:
        return None
    chat = _opt_dict(msg.get("chat")) or {}
    sender = _opt_dict(msg.get("from")) or {}
    cid = chat.get("id")
    uid = sender.get("id")
    uid_n = update.get("update_id")
    mid = msg.get("message_id")
    if not (_is_int(cid) and _is_int(uid) and _is_int(uid_n) and _is_int(mid)):
        return None

    reply_to = msg.get("reply_to_message")
    reply_to_mid = None
    reply_to_bot = None
    reply_to_text = None
    if isinstance(reply_to, dict):
        reply_to_mid = _opt_int(reply_to.get("message_id"))
        reply_from = reply_to.get("from")
        if isinstance(reply_from, dict):
            username = reply_from.get("username")
            reply_to_bot = username if isinstance(username, str) else None
        reply_to_text = _text_or_caption(reply_to) or None

    return InboundMessage(
        update_id=uid_n,
        chat_id=cid,
        user_id=uid,
        message_id=mid,
        text=text,
        message_thread_id=_opt_int(msg.get("message_thread_id")),
        photo=photo_list if photo_list else None,
        document=doc,
        reply_to_message_id=reply_to_mid,
        reply_to_bot_username=reply_to_bot,
        voice=voice,
        audio=audio,
        video=video,
        video_note=video_note,
        reply_to_text=reply_to_text,
    )


def parse_callback_query(update: dict[str, Any]) -> CallbackQuery | None:
    if not isinstance(update, dict):
        return None
    cq = update.get("callback_query")
    if not isinstance(cq, dict):
        return None
    cq_id = cq.get("id")
    sender = _opt_dict(cq.get("from")) or {}
    user_id = sender.get("id")
    inner_msg = _opt_dict(cq.get("message")) or {}
    chat = _opt_dict(inner_msg.get("chat")) or {}
    chat_id = chat.get("id")
    message_id = inner_msg.get("message_id")
    data = cq.get("data")
    update_id = update.get("update_id")
    if (
        not isinstance(cq_id, str)
        or not _is_int(user_id)
        or not _is_int(chat_id)
        or not _is_int(message_id)
        or not isinstance(data, str)
        or not _is_int(update_id)
    ):
        return None
    return CallbackQuery(
        update_id=update_id,
        callback_query_id=cq_id,
        chat_id=chat_id,
        user_id=user_id,
        message_id=message_id,
        data=data,
        message_thread_id=_opt_int(inner_msg.get("message_thread_id")),
    )


def is_authorized_user(user_id: int, cfg: TelegramConfig) -> bool:
    return user_id in cfg.allowed_user_ids


def is_authorized_chat(chat_id: int, cfg: TelegramConfig) -> bool:
    return not cfg.allowed_chat_ids or chat_id in cfg.allowed_chat_ids


def is_authorized(msg: InboundMessage, cfg: TelegramConfig) -> bool:
    if not is_authorized_user(msg.user_id, cfg):
        return False
    return is_authorized_chat(msg.chat_id, cfg)


# --- UTF-16 length helpers --------------------------------------------------

def _utf16_len(text: str) -> int:
    """Length of ``text`` in UTF-16 code units (Telegram's unit of measure)."""
    return len(text.encode("utf-16-le")) // 2


def _utf16_prefix_index(text: str, limit: int) -> int:
    """Largest code-point index ``i`` such that ``text[:i]`` fits ``limit`` UTF-16 units."""
    if limit <= 0:
        return 0
    if len(text) * 2 <= limit or _utf16_len(text) <= limit:
        return len(text)
    units = 0
    for idx, ch in enumerate(text):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > limit:
            return idx
    return len(text)


def _truncate_utf16(text: str, limit: int) -> str:
    """Truncate to at most ``limit`` UTF-16 units without splitting a surrogate pair."""
    return text[: _utf16_prefix_index(text, limit)]


# --- HTML formatting ----------------------------------------------------------

_ALLOWED_TAGS = {
    "b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
    "code", "pre", "blockquote", "tg-spoiler", "a", "span",
}
_TAG_RE = re.compile(r"</?([a-zA-Z][a-zA-Z\-]*)(?:\s+[^<>]*)?>")


def balance_html_tags(text: str) -> str:
    """Ensure all Telegram HTML tags are properly closed and strictly nested.

    A closing tag that crosses other open tags closes them first and reopens
    them afterwards; orphan closing tags are dropped; open tags are closed at
    the end.
    """
    out: list[str] = []
    stack: list[tuple[str, str]] = []  # (tag name, original opening tag)
    pos = 0
    for match in _TAG_RE.finditer(text):
        tag_name = match.group(1).lower()
        if tag_name not in _ALLOWED_TAGS:
            continue
        out.append(text[pos:match.start()])
        pos = match.end()
        tag_str = match.group(0)
        if not tag_str.startswith("</"):
            stack.append((tag_name, tag_str))
            out.append(tag_str)
            continue
        if not any(name == tag_name for name, _ in stack):
            continue  # orphan closing tag
        reopen: list[tuple[str, str]] = []
        while stack:
            name, opener = stack.pop()
            out.append(f"</{name}>")
            if name == tag_name:
                break
            reopen.append((name, opener))
        for name, opener in reversed(reopen):
            stack.append((name, opener))
            out.append(opener)
    out.append(text[pos:])
    result = "".join(out)
    if stack:
        result += "".join(f"</{name}>" for name, _ in reversed(stack))
    # Reopen/close pairs with nothing between them are noise for Telegram.
    return re.sub(r"<(b|i|u|s|code|tg-spoiler)>(</\1>)", "", result)


_FENCE_LINE_RE = re.compile(r"^[ ]{0,3}(`{3,})([^`\n]*)$")


def _find_link_end(text: str, start: int) -> int:
    """Given ``text[start] == '('``, return index of the balancing ')' or -1."""
    depth = 0
    for idx in range(start, len(text)):
        ch = text[idx]
        if ch.isspace():
            return -1
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _trim_raw_url(url: str) -> str:
    """Strip trailing punctuation and unbalanced ')' from a bare URL."""
    while url:
        last = url[-1]
        if last in ".,;:!?'\"":
            url = url[:-1]
        elif last == ")" and url.count(")") > url.count("("):
            url = url[:-1]
        else:
            break
    return url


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

    # NUL never appears in real chat text, so stripping it makes the
    # NUL-delimited, per-call-nonce placeholders collision-proof.
    processed = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    nonce = secrets.token_hex(4)
    stash: list[str] = []          # final HTML per placeholder
    stash_plain: list[str] = []    # plain text per placeholder (used inside tables)

    def _ph(html_value: str, plain_value: str = "") -> str:
        idx = len(stash)
        stash.append(html_value)
        stash_plain.append(plain_value)
        return f"\x00{nonce}p{idx}\x00"

    ph_re = re.compile("\x00" + nonce + r"p(\d+)\x00")

    def _plainify(value: str) -> str:
        return ph_re.sub(lambda m: stash_plain[int(m.group(1))], value)

    # 1. Fenced code blocks (multi-line, then single-line ```code```)
    def _code_block_html(lang: str, code: str) -> str:
        escaped_code = html.escape(code, quote=False)
        if lang:
            escaped_lang = html.escape(lang, quote=True)
            return f'<pre><code class="language-{escaped_lang}">{escaped_code}</code></pre>'
        return f"<pre>{escaped_code}</pre>"

    def _save_fenced(match: re.Match) -> str:
        info = match.group(2).strip()
        lang_match = re.match(r"[A-Za-z0-9_+#.\-]+", info)
        lang = lang_match.group(0) if lang_match else ""
        return _ph(_code_block_html(lang, match.group(3)), match.group(3))

    fenced_re = re.compile(r"(?<!`)(`{3,})([^`\n]*)\n(.*?)\n?[ ]{0,3}\1(?!`)", re.DOTALL)
    processed = fenced_re.sub(_save_fenced, processed)

    def _save_inline_fence(match: re.Match) -> str:
        return _ph(_code_block_html("", match.group(2)), match.group(2))

    processed = re.sub(r"(`{3,})([^\n`](?:[^\n]*?[^\n`])?)\1(?!`)", _save_inline_fence, processed)

    # 2. Inline code, before math and tables so `$$` and `a | b` stay literal.
    def _save_inline_code(match: re.Match) -> str:
        code = match.group(2)
        if len(code) > 2 and code.startswith(" ") and code.endswith(" ") and code.strip():
            code = code[1:-1]
        return _ph(f"<code>{html.escape(code, quote=False)}</code>", code)

    processed = re.sub(r"(?<!`)(`+)(?!`)([^\n]+?)(?<!`)\1(?!`)", _save_inline_code, processed)

    # 3. Block math ($$ ... $$)
    def _save_math_block(match: re.Match) -> str:
        math_content = match.group(1).strip()
        return _ph(f"<pre>{html.escape(math_content, quote=False)}</pre>", math_content)

    processed = re.sub(r"\$\$\n?(.*?)\n?\$\$", _save_math_block, processed, flags=re.DOTALL)

    # 4. Markdown tables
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
                cols = [_plainify(c.strip()) for c in raw_cols]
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
                    formatted_lines.append(" | ".join(padded).rstrip())
                    if r_idx == 0 and len(rows) > 1:
                        sep = "-+-".join("-" * widths[c_idx] for c_idx in range(max_cols))
                        formatted_lines.append(sep)

                table_text = "\n".join(formatted_lines)
                table_processed_lines.append(
                    _ph(f"<pre>{html.escape(table_text, quote=False)}</pre>", table_text)
                )
            else:
                table_processed_lines.extend(table_lines)
        else:
            table_processed_lines.append(line)
            i += 1

    processed = "\n".join(table_processed_lines)

    # 5. Inline math ($...$): pandoc rules, so currency like `$5-$10` stays text.
    def _save_inline_math(match: re.Match) -> str:
        math_content = match.group(1).strip()
        return _ph(f"<code>{html.escape(math_content, quote=False)}</code>", math_content)

    inline_math_pattern = re.compile(r"(?<![\$\w\\])\$(?![\s\$])([^\$\n]+?)(?<![\s\\])\$(?![\$\d])")
    processed = inline_math_pattern.sub(_save_inline_math, processed)

    # 6. Links [text](url) with balanced parentheses in the URL.
    out_parts: list[str] = []
    pos = 0
    for match in re.finditer(r"\[([^\]\n]+)\]\(", processed):
        if match.start() < pos:
            continue
        paren_start = match.end() - 1
        paren_end = _find_link_end(processed, paren_start)
        if paren_end == -1:
            continue
        url = processed[paren_start + 1:paren_end].strip()
        if not re.match(r"https?://", url, re.IGNORECASE):
            continue
        link_text = html.escape(match.group(1), quote=False)
        href = html.escape(url, quote=True)
        out_parts.append(processed[pos:match.start()])
        out_parts.append(_ph(f'<a href="{href}">{link_text}</a>', match.group(1)))
        pos = paren_end + 1
    out_parts.append(processed[pos:])
    processed = "".join(out_parts)

    # 7. Bare URLs: protect so `_` / `*` inside them never become formatting.
    def _save_raw_url(match: re.Match) -> str:
        url = _trim_raw_url(match.group(0))
        tail = match.group(0)[len(url):]
        return _ph(html.escape(url, quote=False), url) + tail

    processed = re.sub(r"https?://[^\s<>\x00]+", _save_raw_url, processed)

    # 8. Escape HTML characters in remaining text
    processed = html.escape(processed, quote=False)

    # 9. Tab-indented list items: one tab is one nesting level.
    processed = re.sub(
        r"(?m)^(\t+)(?=[*\-+]\s)", lambda m: "  " * len(m.group(1)), processed
    )

    # 10. Task lists / Checklists
    processed = re.sub(r"(?m)^([ \t]*)[*\-+]\s+\[ \]\s+(.*)$", r"\1☐ \2", processed)
    processed = re.sub(r"(?m)^([ \t]*)[*\-+]\s+\[[xX]\]\s+(.*)$", r"\1☑ \2", processed)

    # 11. Bullet lists (*, -, +)
    processed = re.sub(r"(?m)^ {4,}[*\-+]\s+(.*)$", r"    ▪ \1", processed)
    processed = re.sub(r"(?m)^ {2,3}[*\-+]\s+(.*)$", r"  ◦ \1", processed)
    processed = re.sub(r"(?m)^[ \t]*[*\-+]\s+(.*)$", r"• \1", processed)

    # 12. Horizontal rules (---, ***, ___)
    processed = re.sub(r"(?m)^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$", "───────────────", processed)

    # 13. Spoilers: ||text||
    processed = re.sub(r"\|\|(.+?)\|\|", r"<tg-spoiler>\1</tg-spoiler>", processed)

    # 14. Bold + Italic: ***text***
    processed = re.sub(r"\*\*\*([^\*\n]+?)\*\*\*", r"<b><i>\1</i></b>", processed)

    # 15. Bold: **text** or __text__
    processed = re.sub(r"\*\*([^\*\n]+?)\*\*", r"<b>\1</b>", processed)
    processed = re.sub(r"(?<!\w)__(?!\s)(.+?)(?<!\s)__(?!\w)", r"<b>\1</b>", processed)

    # 16. Italic: *text* or _text_
    processed = re.sub(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", processed)
    processed = re.sub(r"(?<!\w)_(?!\s)([^_\n]+?)(?<!\s)_(?!\w)", r"<i>\1</i>", processed)

    # 17. Strikethrough: ~~text~~
    processed = re.sub(r"~~([^~\n]+?)~~", r"<s>\1</s>", processed)

    # 18. Headings: # Heading
    processed = re.sub(r"^(#{1,6})\s+(.+)$", r"<b>\2</b>", processed, flags=re.MULTILINE)

    # 19. Blockquotes: > line
    lines = processed.split("\n")
    new_lines: list[str] = []
    quote_acc: list[str] | None = None
    for line in lines:
        stripped = line.rstrip()
        if stripped.startswith("&gt; ") or stripped == "&gt;":
            if quote_acc is None:
                quote_acc = []
            quote_acc.append(stripped[5:] if stripped.startswith("&gt; ") else "")
            continue
        if quote_acc is not None:
            new_lines.append("<blockquote>" + "\n".join(quote_acc) + "</blockquote>")
            quote_acc = None
        new_lines.append(line)
    if quote_acc is not None:
        new_lines.append("<blockquote>" + "\n".join(quote_acc) + "</blockquote>")
    processed = "\n".join(new_lines)

    # 20. Balance before restoring, so stashed code/links can never be re-tagged.
    processed = balance_html_tags(processed)
    for _ in range(3):  # placeholders may nest (inline code inside link text)
        if "\x00" not in processed:
            break
        processed = ph_re.sub(lambda m: stash[int(m.group(1))], processed)
    return processed


# --- Chunking -----------------------------------------------------------------

def chunk_message(text: str, max_len: int = MESSAGE_CHUNK_LIMIT) -> list[str]:
    """Split text into chunks that fit within Telegram message limits.

    Lengths are measured in UTF-16 code units. Prefers splitting on paragraph
    breaks (\\n\\n), then line breaks (\\n), then sentence breaks
    (. / ! / ?), and finally hard splits if necessary.
    """
    if not isinstance(max_len, int) or max_len < 1:
        raise ValueError(f"max_len must be a positive integer, got {max_len!r}")
    if not text:
        return []
    if _utf16_len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    remaining = text

    while remaining:
        limit = _utf16_prefix_index(remaining, max_len)
        if limit >= len(remaining):
            chunks.append(remaining)
            break
        limit = max(limit, 1)

        min_search = int(limit * 0.5)
        # 1. Try double newline (paragraph break)
        cut = remaining.rfind("\n\n", min_search, limit)
        if cut > 0:
            chunk = remaining[:cut]
            remaining = remaining[cut + 2:]
        else:
            # 2. Try single newline
            cut = remaining.rfind("\n", min_search, limit)
            if cut > 0:
                chunk = remaining[:cut]
                remaining = remaining[cut + 1:]
            else:
                # 3. Try sentence boundary
                sentence_match = None
                for boundary in (". ", "! ", "? "):
                    pos = remaining.rfind(boundary, min_search, limit)
                    if pos != -1 and pos + len(boundary) <= limit and (
                        sentence_match is None or pos + len(boundary) > sentence_match
                    ):
                        sentence_match = pos + len(boundary)
                if sentence_match is not None:
                    chunk = remaining[:sentence_match]
                    remaining = remaining[sentence_match:]
                else:
                    # 4. Hard split at the UTF-16 limit (never inside a surrogate pair)
                    chunk = remaining[:limit]
                    remaining = remaining[limit:]

        chunks.append(chunk)

    return chunks


def _scan_fence(chunk: str, state: tuple[str, str] | None) -> tuple[str, str] | None:
    """Return the fence still open at the end of ``chunk`` as ``(fence, info)``."""
    for line in chunk.split("\n"):
        match = _FENCE_LINE_RE.match(line)
        if not match:
            continue
        fence, info = match.group(1), match.group(2)
        if state is None:
            state = (fence, info.strip())
        elif len(fence) >= len(state[0]) and not info.strip():
            state = None
    return state


def chunk_markdown(text: str, max_len: int = MESSAGE_CHUNK_LIMIT) -> list[str]:
    """Like :func:`chunk_message`, but keeps fenced code blocks valid per chunk.

    A fence left open at a chunk boundary is closed at the end of that chunk
    and reopened (with its language) at the start of the next one.
    """
    if not isinstance(max_len, int) or max_len < 1:
        raise ValueError(f"max_len must be a positive integer, got {max_len!r}")
    if "```" not in text:
        return chunk_message(text, max_len=max_len)
    reserve = min(64, max_len // 4)
    raw_chunks = chunk_message(text, max_len=max(1, max_len - reserve))
    out: list[str] = []
    state: tuple[str, str] | None = None
    for raw in raw_chunks:
        chunk = raw
        if state is not None:
            chunk = f"{state[0]}{state[1]}\n{chunk}"
        state = _scan_fence(chunk, None)
        if state is not None:
            chunk = f"{chunk}\n{state[0]}"
        out.append(chunk)
    return out


def sanitize_token(text: str, token: str = "") -> str:
    """Redact Telegram bot tokens from URLs and error messages."""
    if not text:
        return ""
    if token:
        text = text.replace(token, "<REDACTED>")
        quoted = urllib.parse.quote(token, safe="")
        if quoted != token:
            text = text.replace(quoted, "<REDACTED>")
    # Bot path segments, also when the slash is URL-encoded (%2F).
    text = re.sub(r"(/bot|%2[Ff]bot)[^/\s?#&\"'\\]+", r"\1<REDACTED>", text)
    # Anything shaped like a bot token, even outside a URL.
    return re.sub(r"\b\d{6,}(?::|%3[Aa])[A-Za-z0-9_-]{30,}", "<REDACTED>", text)


class TokenRedactingFilter(logging.Filter):
    """Logging filter that redacts Telegram bot tokens from log records."""

    def __init__(self, token: str = "") -> None:
        super().__init__()
        self.token = token

    def _clean(self, value: Any) -> Any:
        if isinstance(value, str):
            return sanitize_token(value, self.token)
        if isinstance(value, BaseException):
            # Exceptions often embed request URLs; render them as redacted text.
            return sanitize_token(f"{type(value).__name__}: {value}", self.token)
        return value

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = sanitize_token(record.msg, self.token)
        elif isinstance(record.msg, BaseException):
            record.msg = self._clean(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(self._clean(arg) for arg in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: self._clean(v) for k, v in record.args.items()}
        if record.exc_info and record.exc_info[0] is not None and not record.exc_text:
            record.exc_text = sanitize_token(
                logging.Formatter().formatException(record.exc_info), self.token
            )
        elif record.exc_text:
            record.exc_text = sanitize_token(record.exc_text, self.token)
        return True


def _prepare_html_chunks(raw: str, max_chars: int = MESSAGE_CHUNK_LIMIT) -> list[tuple[str, str | None, str]]:
    """Convert raw markdown chunk to HTML, splitting adaptively if HTML exceeds max_chars.

    Returns list of (formatted_text, parse_mode, raw_text).
    """
    if not raw:
        return []

    html_text = markdown_to_telegram_html(raw)
    if _utf16_len(html_text) <= max_chars:
        return [(html_text, "HTML", raw)]

    # If markdown text can be split further, divide and recurse
    raw_len = _utf16_len(raw)
    if raw_len > 50:
        sub = chunk_markdown(raw, max_len=max(raw_len // 2, 25))
        if len(sub) > 1 and all(_utf16_len(s) < raw_len for s in sub):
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
    max_len: int = MESSAGE_CHUNK_LIMIT,
) -> list[tuple[str, str | None, str]]:
    """Split text and convert to HTML if requested, ensuring all chunks fit max_len.

    Returns list of tuples: (chunk_text_to_send, parse_mode_or_none, original_raw_chunk).
    """
    if not text:
        return []

    if parse_mode != "HTML":
        return [(c, parse_mode, c) for c in chunk_message(text, max_len=max_len)]

    final_chunks: list[tuple[str, str | None, str]] = []
    for raw in chunk_markdown(text, max_len=max_len):
        final_chunks.extend(_prepare_html_chunks(raw, max_chars=max_len))

    return final_chunks


def _format_caption(caption: str, parse_mode: str | None) -> tuple[str, str | None]:
    """Render a media caption within Telegram's 1024 UTF-16 unit limit."""
    if parse_mode == "HTML":
        formatted = markdown_to_telegram_html(caption)
        if _utf16_len(formatted) <= CAPTION_LIMIT:
            return formatted, "HTML"
        return _truncate_utf16(caption, CAPTION_LIMIT), None
    return _truncate_utf16(caption, CAPTION_LIMIT), parse_mode


# Telegram error descriptions (lower-cased substrings) driving recovery.
_PARSE_ERRORS = ("can't parse entities", "find end of the entity", "message is too long")
_REPLY_GONE_ERRORS = ("message to be replied not found", "replied message not found")
_THREAD_GONE_ERRORS = ("message thread not found",)


def _matches(desc: str, needles: tuple[str, ...]) -> bool:
    lowered = desc.lower()
    return any(n in lowered for n in needles)


import httpx


class TelegramClient:
    """Thin async wrapper around the Telegram bot HTTP API."""

    MAX_429_RETRIES = 3
    MAX_RETRY_AFTER_SECONDS = 60.0

    def __init__(self, bot_token: str, *, base_url: str = "https://api.telegram.org") -> None:
        base_url = base_url.rstrip("/")
        self._base_url = base_url
        self._base = f"{base_url}/bot{bot_token}"
        self._file_base = f"{base_url}/file/bot{bot_token}"
        self._bot_token = bot_token
        self._client: httpx.AsyncClient | None = None
        self._filter = TokenRedactingFilter(bot_token)
        LOG.addFilter(self._filter)

    def _sanitize(self, text: str) -> str:
        return sanitize_token(text, self._bot_token)

    async def __aenter__(self) -> "TelegramClient":
        LOG.addFilter(self._filter)  # idempotent; re-arms after a previous __aexit__
        # Long polls hold reads ~30s and uploads can be 50 MB, so read/write are generous.
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=15.0, read=75.0, write=300.0, pool=15.0)
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        try:
            if self._client is not None:
                await self._client.aclose()
        finally:
            self._client = None
            LOG.removeFilter(self._filter)

    def _require_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("TelegramClient used outside 'async with'")
        return self._client

    def _retry_after(self, r: httpx.Response) -> float:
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
        return min(max(retry_after, 0.0), self.MAX_RETRY_AFTER_SECONDS)

    async def _request_with_429_retry(
        self, method: str, endpoint_or_url: str, **kwargs: Any
    ) -> httpx.Response:
        client = self._require_client()
        if endpoint_or_url.startswith(("http://", "https://")):
            url = endpoint_or_url
            endpoint = endpoint_or_url.rsplit("/", 1)[-1]
        else:
            url = f"{self._base}/{endpoint_or_url.lstrip('/')}"
            endpoint = endpoint_or_url

        attempt = 0
        while True:
            try:
                r = await client.request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                sanitized = self._sanitize(str(exc))
                raise RuntimeError(f"HTTP request to {endpoint} failed: {sanitized}") from None
            except Exception as exc:
                sanitized = self._sanitize(str(exc))
                raise RuntimeError(f"Request to {endpoint} failed: {sanitized}") from None

            if r.status_code == 429 and attempt < self.MAX_429_RETRIES:
                retry_after = self._retry_after(r)
                attempt += 1
                LOG.warning(
                    "Telegram rate limited (429) on %s, retrying after %s seconds (attempt %d/%d)",
                    endpoint,
                    retry_after,
                    attempt,
                    self.MAX_429_RETRIES,
                )
                await asyncio.sleep(retry_after)
                continue
            return r

    async def _post(self, endpoint: str, **kwargs: Any) -> httpx.Response:
        return await self._request_with_429_retry("POST", endpoint, **kwargs)

    async def _get(self, endpoint_or_url: str, **kwargs: Any) -> httpx.Response:
        return await self._request_with_429_retry("GET", endpoint_or_url, **kwargs)

    def _json(self, r: httpx.Response, endpoint: str) -> dict[str, Any]:
        """Decode a Bot API response, turning proxy HTML/502 pages into clean errors."""
        try:
            data = r.json()
        except ValueError:
            raise RuntimeError(
                f"{endpoint} failed: non-JSON response (HTTP {r.status_code})"
            ) from None
        if not isinstance(data, dict):
            raise RuntimeError(f"{endpoint} failed: unexpected response (HTTP {r.status_code})")
        return data

    def _fail(self, endpoint: str, data: dict[str, Any]) -> RuntimeError:
        return RuntimeError(self._sanitize(f"{endpoint} failed: {data.get('description')}"))

    async def get_me(self) -> dict[str, Any]:
        r = await self._get("getMe")
        data = self._json(r, "getMe")
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"telegram getMe failed: {data.get('description')}"))
        result = data.get("result")
        return dict(result) if isinstance(result, dict) else {}

    async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
        r = await self._get("getUpdates", params={
            "offset": offset,
            "timeout": timeout,
            "allowed_updates": '["message","callback_query"]',
        })
        data = self._json(r, "getUpdates")
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"telegram getUpdates failed: {data.get('description')}"))
        result = data.get("result")
        return list(result) if isinstance(result, list) else []

    async def _send_text_chunk(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None,
        raw: str,
        *,
        keyboard: InlineKeyboard | None,
        target: dict[str, int | None],
        use_reply: bool,
    ) -> int | None:
        """Send one chunk, recovering from dead reply/thread targets and bad HTML."""
        for _ in range(4):
            payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
            if parse_mode is not None:
                payload["parse_mode"] = parse_mode
            if target["thread"] is not None:
                payload["message_thread_id"] = target["thread"]
            if use_reply and target["reply"] is not None:
                payload["reply_to_message_id"] = target["reply"]
            if keyboard is not None:
                payload["reply_markup"] = {"inline_keyboard": keyboard}
            r = await self._post("sendMessage", json=payload)
            data = self._json(r, "sendMessage")
            if data.get("ok"):
                res = data.get("result")
                mid = res.get("message_id") if isinstance(res, dict) else None
                return mid if _is_int(mid) else None

            desc = str(data.get("description", ""))
            if "reply_to_message_id" in payload and _matches(desc, _REPLY_GONE_ERRORS):
                LOG.warning("sendMessage reply target gone on chat=%s, sending without reply", chat_id)
                target["reply"] = None
                continue
            if "message_thread_id" in payload and _matches(desc, _THREAD_GONE_ERRORS):
                LOG.warning("sendMessage thread gone on chat=%s, sending without thread", chat_id)
                target["thread"] = None
                continue
            if parse_mode is not None and _matches(desc, _PARSE_ERRORS):
                LOG.warning(
                    "Telegram sendMessage failed on chat=%s with mode=%s (%s), falling back to plain text",
                    chat_id,
                    parse_mode,
                    self._sanitize(desc),
                )
                first_mid: int | None = None
                for j, plain_c in enumerate(chunk_message(raw, max_len=MESSAGE_CHUNK_LIMIT)):
                    mid = await self._send_text_chunk(
                        chat_id, plain_c, None, plain_c,
                        keyboard=keyboard if j == 0 else None,
                        target=target,
                        use_reply=use_reply and j == 0,
                    )
                    if j == 0:
                        first_mid = mid
                return first_mid
            raise RuntimeError(self._sanitize(f"sendMessage failed: {data.get('description')}"))
        raise RuntimeError("sendMessage failed: too many recovery attempts")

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
        target: dict[str, int | None] = {"reply": reply_to_message_id, "thread": message_thread_id}
        chunks = prepare_message_chunks(text, parse_mode=parse_mode, max_len=MESSAGE_CHUNK_LIMIT)
        for i, (chunk_text, use_parse_mode, raw_chunk) in enumerate(chunks):
            mid = await self._send_text_chunk(
                chat_id, chunk_text, use_parse_mode, raw_chunk,
                keyboard=keyboard if i == 0 else None,
                target=target,
                use_reply=i == 0,
            )
            if i == 0:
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
        if _utf16_len(formatted_text) > MESSAGE_HARD_LIMIT:
            formatted_text = _truncate_utf16(text, MESSAGE_HARD_LIMIT)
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
        data = self._json(r, "editMessageText")
        if not data.get("ok"):
            desc = str(data.get("description", ""))
            if "not modified" in desc.lower():
                return
            if parse_mode and _matches(desc, _PARSE_ERRORS):
                LOG.warning("HTML parsing/length failed for editMessageText (%s), falling back to plain text", self._sanitize(desc))
                payload["text"] = _truncate_utf16(text, MESSAGE_HARD_LIMIT)
                payload.pop("parse_mode", None)
                r = await self._post("editMessageText", json=payload)
                data = self._json(r, "editMessageText")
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
            payload["text"] = _truncate_utf16(text, CALLBACK_TOAST_LIMIT)
        r = await self._post("answerCallbackQuery", json=payload)
        data = self._json(r, "answerCallbackQuery")
        if not data.get("ok"):
            # Expired queries are routine; log instead of failing the callback flow.
            LOG.warning("answerCallbackQuery failed: %s", self._sanitize(str(data.get("description", ""))))

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        """Delete a message."""
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id}
        r = await self._post("deleteMessage", json=payload)
        data = self._json(r, "deleteMessage")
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
        data = self._json(r, "sendChatAction")
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"sendChatAction failed: {data.get('description')}"))

    async def get_file(self, file_id: str, *, max_bytes: int = MAX_FILE_SIZE_BYTES) -> bytes:
        r = await self._get("getFile", params={"file_id": file_id})
        data = self._json(r, "getFile")
        if not data.get("ok"):
            raise RuntimeError(self._sanitize(f"getFile failed: {data.get('description')}"))
        result = data.get("result")
        file_path = result.get("file_path") if isinstance(result, dict) else None
        if not isinstance(file_path, str) or not file_path or ".." in file_path.split("/"):
            raise RuntimeError("getFile failed: response has no usable file_path")
        declared = result.get("file_size")
        if _is_int(declared) and declared > max_bytes:
            raise RuntimeError(f"getFile failed: file is {declared} bytes, limit is {max_bytes}")

        client = self._require_client()
        url = f"{self._file_base}/{file_path}"
        try:
            async with client.stream("GET", url) as r2:
                try:
                    r2.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    raise httpx.HTTPStatusError(
                        self._sanitize(str(exc)), request=exc.request, response=exc.response
                    ) from None
                buf = bytearray()
                async for part in r2.aiter_bytes():
                    buf.extend(part)
                    if len(buf) > max_bytes:
                        raise RuntimeError(f"file download exceeds {max_bytes} bytes")
                return bytes(buf)
        except httpx.HTTPStatusError:
            raise
        except httpx.HTTPError as exc:
            raise RuntimeError(f"file download failed: {self._sanitize(str(exc))}") from None

    async def set_webhook(self, url: str, secret_token: str = "") -> dict[str, Any]:
        params: dict[str, Any] = {"url": url}
        if secret_token:
            params["secret_token"] = secret_token
        r = await self._get("setWebhook", params=params)
        data = self._json(r, "setWebhook")
        if not data.get("ok"):
            raise self._fail("setWebhook", data)
        return data

    async def set_my_commands(self, commands: list[tuple[str, str]]) -> None:
        """Register the bot's "/" menu; replaces any list set earlier (e.g. via BotFather)."""
        payload = {"commands": [{"command": c, "description": d} for c, d in commands]}
        r = await self._post("setMyCommands", json=payload)
        data = self._json(r, "setMyCommands")
        if not data.get("ok"):
            raise self._fail("setMyCommands", data)

    async def delete_webhook(self) -> dict[str, Any]:
        r = await self._get("deleteWebhook")
        data = self._json(r, "deleteWebhook")
        if not data.get("ok"):
            raise self._fail("deleteWebhook", data)
        return data

    async def _send_media(
        self,
        endpoint: str,
        field: str,
        default_mime: str,
        chat_id: int,
        file_path: Path | str,
        *,
        caption: str,
        message_thread_id: int | None,
        reply_to_message_id: int | None,
        parse_mode: str | None,
    ) -> int | None:
        """Shared multipart upload with caption/reply/thread recovery."""
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")
        mime_type, _ = mimetypes.guess_type(str(p))
        if not mime_type:
            mime_type = default_mime

        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            formatted_caption, caption_mode = _format_caption(caption, parse_mode)
            data["caption"] = formatted_caption
            if caption_mode:
                data["parse_mode"] = caption_mode
        if message_thread_id is not None:
            data["message_thread_id"] = str(message_thread_id)
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        file_bytes = await asyncio.to_thread(p.read_bytes)
        files = {field: (p.name, file_bytes, mime_type)}
        for _ in range(4):
            r = await self._post(endpoint, data=data, files=files)
            res = self._json(r, endpoint)
            if res.get("ok"):
                result = res.get("result")
                mid = result.get("message_id") if isinstance(result, dict) else None
                return mid if _is_int(mid) else None
            desc = str(res.get("description", ""))
            if "reply_to_message_id" in data and _matches(desc, _REPLY_GONE_ERRORS):
                LOG.warning("%s reply target gone on chat=%s, sending without reply", endpoint, chat_id)
                data.pop("reply_to_message_id")
                continue
            if "message_thread_id" in data and _matches(desc, _THREAD_GONE_ERRORS):
                LOG.warning("%s thread gone on chat=%s, sending without thread", endpoint, chat_id)
                data.pop("message_thread_id")
                continue
            if "parse_mode" in data and _matches(desc, _PARSE_ERRORS):
                LOG.warning("HTML parsing failed in caption (%s), falling back to plain caption", self._sanitize(desc))
                data["caption"] = _truncate_utf16(caption, CAPTION_LIMIT)
                data.pop("parse_mode", None)
                continue
            raise RuntimeError(self._sanitize(f"{endpoint} failed: {res.get('description')}"))
        raise RuntimeError(f"{endpoint} failed: too many recovery attempts")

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
        return await self._send_media(
            "sendDocument", "document", "application/octet-stream", chat_id, file_path,
            caption=caption, message_thread_id=message_thread_id,
            reply_to_message_id=reply_to_message_id, parse_mode=parse_mode,
        )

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
        return await self._send_media(
            "sendPhoto", "photo", "image/jpeg", chat_id, file_path,
            caption=caption, message_thread_id=message_thread_id,
            reply_to_message_id=reply_to_message_id, parse_mode=parse_mode,
        )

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
        return await self._send_media(
            "sendVideo", "video", "video/mp4", chat_id, file_path,
            caption=caption, message_thread_id=message_thread_id,
            reply_to_message_id=reply_to_message_id, parse_mode=parse_mode,
        )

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

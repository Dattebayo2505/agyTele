"""Media handling — photo download, file upload, inbox management."""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from src.strings import t

if TYPE_CHECKING:
    from src.telegram import TelegramClient

MAX_PHOTO_SIZE = 10 * 1024 * 1024
MAX_FILE_SIZE = 20 * 1024 * 1024

ALLOWED_IMAGE_MIMES = frozenset({
    "image/jpeg", "image/png", "image/webp", "image/gif",
})

ALLOWED_DOC_MIMES = frozenset({
    "text/plain", "text/x-python", "text/x-script.python",
    "text/javascript", "text/x-go", "text/x-rust",
    "text/markdown", "text/csv", "text/html", "text/css",
    "application/pdf", "application/json", "application/x-yaml",
    "application/x-toml", "application/xml",
})

INBOX_DIR_NAME = ".bridge-inbox"


def is_allowed_image(mime: str) -> bool:
    return mime in ALLOWED_IMAGE_MIMES


def is_allowed_document(mime: str, filename: str = "") -> bool:
    if mime in ALLOWED_DOC_MIMES:
        return True
    ext = Path(filename).suffix.lower() if filename else ""
    safe_exts = {".py", ".js", ".ts", ".go", ".rs", ".md",
                 ".json", ".yaml", ".yml", ".toml", ".txt",
                 ".csv", ".html", ".css", ".pdf", ".xml", ".sh", ".env"}
    return ext in safe_exts and not ext.startswith(".com")


async def download_photo(tg: "TelegramClient", file_id: str) -> bytes:
    return await tg.get_file(file_id)


async def download_document(tg: "TelegramClient", file_id: str) -> bytes:
    return await tg.get_file(file_id)


# Characters Windows forbids in filenames, plus both separators.
_ILLEGAL_CHARS = '<>:"/\\|?*'

# Device names Windows reserves — a file called NUL.txt cannot be created.
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _safe_filename(name: str) -> str:
    """Reduce a Telegram-supplied filename to a safe single path segment.

    Telegram controls this string, so it must not be able to traverse out
    of the inbox, name a Windows device (NUL.txt), or carry characters the
    filesystem rejects.

    The `{ts}_` prefix applied by save_to_inbox absorbs exactly one level
    of `..`, which is why it never looked exploitable: `../../x` lands
    back in the inbox. Three levels escape it, and four climb above the
    chat working directory entirely.
    """
    # Keep only the final segment — kills ../.. and absolute paths.
    name = name.replace("\\", "/").split("/")[-1]

    name = "".join("_" if ch in _ILLEGAL_CHARS else ch for ch in name)
    # Control characters are illegal on Windows and confusing everywhere.
    name = "".join(ch for ch in name if ch.isprintable())
    # Windows silently strips trailing dots and spaces; do it explicitly so
    # the name on disk is the name we chose.
    name = name.rstrip(". ")

    if not name or set(name) <= {"."}:
        return "upload"
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        name = f"_{name}"
    return name[:120]


def save_to_inbox(workdir: str, filename: str, data: bytes) -> Path:
    inbox = Path(workdir) / INBOX_DIR_NAME
    inbox.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    dest = inbox / f"{ts}_{_safe_filename(filename)}"
    dest.write_bytes(data)
    return dest


def clean_inbox(workdir: str, max_age_hours: int = 24) -> int:
    inbox = Path(workdir) / INBOX_DIR_NAME
    if not inbox.exists():
        return 0
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for f in inbox.iterdir():
        if f.is_file() and f.stat().st_mtime < cutoff:
            f.unlink()
            removed += 1
    return removed


def list_inbox(workdir: str, limit: int = 5) -> list[str]:
    inbox = Path(workdir) / INBOX_DIR_NAME
    if not inbox.exists():
        return []
    files = sorted(inbox.glob("*"), key=lambda f: f.stat().st_mtime, reverse=True)
    result: list[str] = []
    for f in files[:limit]:
        size = f.stat().st_size
        sz = f"{size}B" if size < 1024 else f"{size//1024}K"
        result.append(f"{f.name} ({sz})")
    return result


async def build_media_prompt(
    msg, tg, state, cfg,
) -> str | None:
    """Build prompt from text + media. Returns None if media rejected."""
    parts = [msg.text] if msg.text else []
    wd = state.chat_dir
    if msg.photo and state.photo_enabled:
        prompt = await _handle_photo(msg, tg, wd)
        if prompt is None:
            return None
        parts.append(prompt)
    if msg.document:
        prompt = await _handle_document(msg, tg, wd)
        if prompt is None:
            return None
        parts.append(prompt)
    prompt = " ".join(parts) if parts else None
    if prompt:
        # agy's system prompt ignores the account's preferred-language
        # setting, so the reply language is steered explicitly. Follows the
        # `language` config key rather than being hardcoded.
        prompt += t("prompt_language_directive")
    return prompt



async def _handle_photo(msg, tg, workdir: str) -> str | None:
    largest = max(msg.photo, key=lambda p: p.get("file_size", 0))
    if largest.get("file_size", 0) > MAX_PHOTO_SIZE:
        await tg.send_message(msg.chat_id, t("photo_too_large"), message_thread_id=msg.message_thread_id)
        return None
    try:
        data = await download_photo(tg, largest["file_id"])
        path = save_to_inbox(workdir, f"photo_{largest['file_id'][:12]}.jpg", data)
        clean_inbox(workdir)
        return f"[Photo: {path} — {len(data)//1024}KB]"
    except Exception as e:
        await tg.send_message(msg.chat_id, t("photo_download_error", error=e), message_thread_id=msg.message_thread_id)
        return None


async def _handle_document(msg, tg, workdir: str) -> str | None:
    doc = msg.document
    fname = doc.get("file_name", "unknown")
    mime = doc.get("mime_type", "")
    fsize = doc.get("file_size", 0)
    if fsize > MAX_FILE_SIZE:
        await tg.send_message(msg.chat_id, t("file_too_large"), message_thread_id=msg.message_thread_id)
        return None
    if not is_allowed_document(mime, fname):
        await tg.send_message(msg.chat_id, t("unsupported_format", name=fname), message_thread_id=msg.message_thread_id)
        return None
    try:
        data = await download_document(tg, doc["file_id"])
        path = save_to_inbox(workdir, fname, data)
        clean_inbox(workdir)
        return f"[File: {path} — {len(data)//1024}KB]"
    except Exception as e:
        await tg.send_message(msg.chat_id, t("file_download_error", error=e), message_thread_id=msg.message_thread_id)
        return None

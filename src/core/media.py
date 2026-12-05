"""Media handling — photo download, file upload, inbox management."""
from __future__ import annotations

import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.core.strings import t

if TYPE_CHECKING:
    from src.core.telegram import TelegramClient

MAX_PHOTO_SIZE = 10 * 1024 * 1024
MAX_FILE_SIZE = 20 * 1024 * 1024
# Quoted reply context is a hint, not content; keep it from crowding the prompt.
MAX_REPLY_CONTEXT_CHARS = 500

ALLOWED_IMAGE_MIMES = frozenset({
    "image/jpeg", "image/png", "image/webp", "image/gif",
})

_OFFICE_MIMES = frozenset({
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.presentation",
    "application/vnd.oasis.opendocument.spreadsheet",
})

_AUDIO_MIMES = frozenset({
    "audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav", "audio/ogg",
    "audio/flac", "audio/aac", "audio/mp4", "audio/x-m4a", "audio/aiff",
    "audio/webm",
})

_VIDEO_MIMES = frozenset({
    "video/mp4", "video/mpeg", "video/quicktime", "video/webm",
    "video/x-msvideo", "video/3gpp", "video/x-flv", "video/x-ms-wmv",
})

ALLOWED_DOC_MIMES = frozenset({
    "text/plain", "text/x-python", "text/x-script.python",
    "text/javascript", "text/x-go", "text/x-rust",
    "text/markdown", "text/csv", "text/html", "text/css",
    "application/pdf", "application/json", "application/x-yaml",
    "application/x-toml", "application/xml",
    # Uncompressed images sent "as file" skip Telegram's photo pipeline.
    "image/jpeg", "image/png", "image/webp", "image/gif", "image/heic", "image/heif",
}) | _OFFICE_MIMES | _AUDIO_MIMES | _VIDEO_MIMES

_SAFE_DOC_EXTS = frozenset({
    ".py", ".js", ".ts", ".go", ".rs", ".md",
    ".json", ".yaml", ".yml", ".toml", ".txt",
    ".csv", ".html", ".css", ".pdf", ".xml", ".sh", ".env",
    # Office / OpenDocument (Gemini 4 multimodal)
    ".doc", ".docx", ".dotx", ".odt", ".ppt", ".pptx", ".odp",
    ".xls", ".xlsx", ".ods",
    # Images sent as documents
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif",
    # Audio / video
    ".mp3", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".m4a", ".aiff",
    ".mp4", ".mpeg", ".mpg", ".mov", ".webm", ".avi", ".3gp", ".flv", ".wmv",
})

INBOX_DIR_NAME = ".bridge-inbox"


def is_allowed_image(mime: str) -> bool:
    return mime in ALLOWED_IMAGE_MIMES


def is_allowed_document(mime: str, filename: str = "") -> bool:
    if mime in ALLOWED_DOC_MIMES:
        return True
    ext = Path(filename).suffix.lower() if filename else ""
    return ext in _SAFE_DOC_EXTS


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
_MAX_NAME_LEN = 120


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

    if len(name) > _MAX_NAME_LEN:
        stem, dot, ext = name.rpartition(".")
        if dot and stem and len(ext) <= 16:
            name = stem[: _MAX_NAME_LEN - len(ext) - 1] + "." + ext
        else:
            name = name[:_MAX_NAME_LEN]
    # Windows silently strips trailing dots and spaces; do it explicitly so
    # the name on disk is the name we chose.
    name = name.rstrip(". ")

    if not name or set(name) <= {"."}:
        return "upload"
    # Windows ignores trailing spaces in the device stem ("CON .txt" is CON).
    if name.split(".")[0].strip().upper() in _RESERVED_NAMES:
        name = f"_{name}"
    return name


def save_to_inbox(workdir: str, filename: str, data: bytes) -> Path:
    inbox = Path(workdir) / INBOX_DIR_NAME
    inbox.mkdir(parents=True, exist_ok=True)
    safe = _safe_filename(filename)
    ts = time.time_ns()
    # Exclusive create: two uploads in the same tick must never overwrite each other.
    for attempt in range(1000):
        dest = inbox / (f"{ts}_{safe}" if attempt == 0 else f"{ts}_{attempt}_{safe}")
        try:
            with open(dest, "xb") as fh:
                fh.write(data)
            return dest
        except FileExistsError:
            continue
    raise FileExistsError("could not allocate a unique inbox filename")


def clean_inbox(workdir: str, max_age_hours: int = 24) -> int:
    inbox = Path(workdir) / INBOX_DIR_NAME
    if not inbox.exists():
        return 0
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for f in inbox.iterdir():
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def list_inbox(workdir: str, limit: int = 5) -> list[str]:
    inbox = Path(workdir) / INBOX_DIR_NAME
    if not inbox.is_dir():
        return []
    entries: list[tuple[float, str, int]] = []
    for f in inbox.iterdir():
        try:
            # is_file() follows symlinks, so broken links and subdirs drop out here.
            if not f.is_file():
                continue
            st = f.stat()
        except OSError:
            continue
        entries.append((st.st_mtime, f.name, st.st_size))
    entries.sort(key=lambda e: e[0], reverse=True)
    result: list[str] = []
    for _mtime, fname, size in entries[:limit]:
        sz = f"{size}B" if size < 1024 else f"{size//1024}K"
        result.append(f"{fname} ({sz})")
    return result


def _reply_context(msg: Any) -> str:
    quoted = getattr(msg, "reply_to_text", None)
    if not isinstance(quoted, str) or not quoted.strip():
        return ""
    quoted = " ".join(quoted.split())
    if len(quoted) > MAX_REPLY_CONTEXT_CHARS:
        quoted = quoted[:MAX_REPLY_CONTEXT_CHARS].rstrip() + "…"
    return f'[Replying to: "{quoted}"]'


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
    for kind in _AV_KINDS:
        media = getattr(msg, kind, None)
        if isinstance(media, dict) and media:
            prompt = await _handle_av(msg, tg, wd, kind, media)
            if prompt is None:
                return None
            parts.append(prompt)
    if parts:
        context = _reply_context(msg)
        if context:
            parts.insert(0, context)
    prompt = " ".join(parts) if parts else None
    if prompt:
        # agy's system prompt ignores the account's preferred-language
        # setting, so the reply language is steered explicitly. Follows the
        # `language` config key rather than being hardcoded.
        prompt += t("prompt_language_directive")
    return prompt


def _declared_size(obj: dict) -> int:
    raw = obj.get("file_size")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return 0
    return raw


async def _handle_photo(msg, tg, workdir: str) -> str | None:
    sizes = [p for p in msg.photo if isinstance(p, dict) and p.get("file_id")]
    if not sizes:
        return None
    largest = max(sizes, key=_declared_size)
    if _declared_size(largest) > MAX_PHOTO_SIZE:
        await tg.send_message(msg.chat_id, t("photo_too_large"), message_thread_id=msg.message_thread_id)
        return None
    try:
        data = await download_photo(tg, largest["file_id"])
        # file_size is optional in the Bot API, so the real size is checked too.
        if len(data) > MAX_PHOTO_SIZE:
            await tg.send_message(msg.chat_id, t("photo_too_large"), message_thread_id=msg.message_thread_id)
            return None
        path = save_to_inbox(workdir, f"photo_{str(largest['file_id'])[:12]}.jpg", data)
        clean_inbox(workdir)
        return f"[Photo: {path} — {len(data)//1024}KB]"
    except Exception as e:
        await tg.send_message(msg.chat_id, t("photo_download_error", error=e), message_thread_id=msg.message_thread_id)
        return None


async def _handle_document(msg, tg, workdir: str) -> str | None:
    doc = msg.document
    fname = doc.get("file_name") or "unknown"
    mime = doc.get("mime_type") or ""
    if not isinstance(fname, str):
        fname = "unknown"
    if not isinstance(mime, str):
        mime = ""
    if _declared_size(doc) > MAX_FILE_SIZE:
        await tg.send_message(msg.chat_id, t("file_too_large"), message_thread_id=msg.message_thread_id)
        return None
    if not is_allowed_document(mime, fname):
        await tg.send_message(msg.chat_id, t("unsupported_format", name=fname), message_thread_id=msg.message_thread_id)
        return None
    try:
        data = await download_document(tg, doc["file_id"])
        if len(data) > MAX_FILE_SIZE:
            await tg.send_message(msg.chat_id, t("file_too_large"), message_thread_id=msg.message_thread_id)
            return None
        path = save_to_inbox(workdir, fname, data)
        clean_inbox(workdir)
        return f"[File: {path} — {len(data)//1024}KB]"
    except Exception as e:
        await tg.send_message(msg.chat_id, t("file_download_error", error=e), message_thread_id=msg.message_thread_id)
        return None


# kind -> (prompt label, default extension, allowed MIME prefix)
_AV_KINDS: dict[str, tuple[str, str, str]] = {
    "voice": ("Voice message", ".ogg", "audio/"),
    "audio": ("Audio", ".mp3", "audio/"),
    "video": ("Video", ".mp4", "video/"),
    "video_note": ("Video note", ".mp4", "video/"),
}
_MIME_EXT = {
    "audio/ogg": ".ogg", "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/flac": ".flac",
    "audio/aac": ".aac", "audio/webm": ".webm", "video/mp4": ".mp4", "video/quicktime": ".mov",
    "video/webm": ".webm", "video/mpeg": ".mpeg", "video/3gpp": ".3gp",
}


async def _handle_av(msg, tg, workdir: str, kind: str, media: dict) -> str | None:
    """Download a voice/audio/video/video_note attachment into the inbox."""
    label, default_ext, mime_prefix = _AV_KINDS[kind]
    file_id = media.get("file_id")
    if not isinstance(file_id, str) or not file_id:
        return None
    mime = media.get("mime_type") or ""
    if not isinstance(mime, str):
        mime = ""
    fname = media.get("file_name")
    if not isinstance(fname, str) or not fname.strip():
        unique = media.get("file_unique_id")
        tag = unique if isinstance(unique, str) and unique else file_id[:12]
        fname = f"{kind}_{tag}{_MIME_EXT.get(mime, default_ext)}"
    if mime and not mime.startswith(mime_prefix) and not is_allowed_document(mime, fname):
        await tg.send_message(msg.chat_id, t("unsupported_format", name=fname), message_thread_id=msg.message_thread_id)
        return None
    if _declared_size(media) > MAX_FILE_SIZE:
        await tg.send_message(msg.chat_id, t("file_too_large"), message_thread_id=msg.message_thread_id)
        return None
    try:
        data = await download_document(tg, file_id)
        if len(data) > MAX_FILE_SIZE:
            await tg.send_message(msg.chat_id, t("file_too_large"), message_thread_id=msg.message_thread_id)
            return None
        path = save_to_inbox(workdir, fname, data)
        clean_inbox(workdir)
        return f"[{label}: {path} — {len(data)//1024}KB]"
    except Exception as e:
        await tg.send_message(msg.chat_id, t("file_download_error", error=e), message_thread_id=msg.message_thread_id)
        return None


_FILE_URI_RE = re.compile(r"(?i)file:///?[^\s<>\"`]+")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s*?\"<>|`]+")
_POSIX_PATH_RE = re.compile(
    r"/(?:tmp|var|home|usr|etc|opt|root|srv|mnt|Volumes|Users|Projects)/[^\s*?\"<>|`]+"
)
_BACKTICK_RE = re.compile(r"`([^`\r\n]+)`")
_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:(?![\\/])")

# Backticked prose names (`config.json`, `__init__.py`) are usually references,
# not deliverables, so only artifact-like extensions qualify from backticks.
_BACKTICK_ARTIFACT_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".csv", ".tsv",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp",
    ".mp3", ".wav", ".ogg", ".m4a", ".mp4", ".mov", ".webm", ".zip",
})

# Never auto-send these, whatever the agent's reply says.
_SENSITIVE_DIRS = frozenset({".git", INBOX_DIR_NAME, "okf_memory", ".ssh", ".gnupg", ".aws"})
_SENSITIVE_NAMES = frozenset({
    "config.json", "state.json", ".env", ".netrc", ".npmrc", ".pypirc",
    "credentials.json", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
})
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


def _is_sensitive(path: Path, workdir: Path) -> bool:
    try:
        rel_parts = path.relative_to(workdir).parts
    except ValueError:
        return True
    if any(os.path.normcase(p) in {os.path.normcase(d) for d in _SENSITIVE_DIRS} for p in rel_parts[:-1]):
        return True
    name = path.name.lower()
    if name in _SENSITIVE_NAMES or name.startswith(".env.") or name.startswith("state.json"):
        return True
    return name.endswith(_SENSITIVE_SUFFIXES)


def _extract_markdown_links(text: str) -> list[tuple[int, str]]:
    """Extract markdown link targets supporting nested/balanced parentheses."""
    results: list[tuple[int, str]] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "[" or (text[i] == "!" and i + 1 < n and text[i + 1] == "["):
            start_bracket = i if text[i] == "[" else i + 1
            close_bracket = text.find("]", start_bracket)
            if close_bracket != -1 and close_bracket + 1 < n and text[close_bracket + 1] == "(":
                paren_start = close_bracket + 2
                paren_depth = 1
                j = paren_start
                while j < n and paren_depth > 0:
                    if text[j] == "(":
                        paren_depth += 1
                    elif text[j] == ")":
                        paren_depth -= 1
                    j += 1
                if paren_depth == 0:
                    target = text[paren_start : j - 1].strip()
                    results.append((start_bracket, target))
                    i = j
                    continue
        i += 1
    return results


def _strip_wrapping(s: str) -> str:
    """Strip quotes/brackets around a candidate, keeping balanced parentheses."""
    s = s.strip().strip("'\"<>`")
    while s.endswith(")") and s.count(")") > s.count("("):
        s = s[:-1]
    while s.startswith("(") and s.count("(") > s.count(")"):
        s = s[1:]
    return s.strip().strip("'\"<>`")


def _file_uri_paths(uri: str) -> list[str] | None:
    """Candidate local paths for a file: URI (exact first), or None if remote."""
    rest = uri[len("file:"):]
    if rest[:12].lower() == "//localhost/":
        rest = rest[len("//localhost"):]
    elif rest.startswith("///"):
        rest = rest[2:]
    elif rest.startswith("//"):
        # file://server/share/... is a UNC path; only meaningful on Windows.
        if os.name != "nt":
            return None
        rest = "//" + rest[2:].lstrip("/")
    paths = [urllib.parse.unquote(rest)]
    trimmed = rest.split("#", 1)[0].split("?", 1)[0]
    if trimmed != rest:
        paths.append(urllib.parse.unquote(trimmed))
    # Normalize Windows drive letter with leading slash (e.g. /E:/path -> E:/path)
    return [re.sub(r"^/+([a-zA-Z]:)", r"\1", p) for p in paths if p]


def _resolve_candidate(clean: str, workdir: str | Path) -> Path | None:
    if _DRIVE_RELATIVE_RE.match(clean):
        # "E:rel.txt" is relative to drive E's cwd and would escape workdir.
        return None
    p = Path(clean)
    if not p.is_absolute():
        if clean[:1] in ("/", "\\"):
            # Root-relative on Windows ("\\x" -> current drive root): not under workdir.
            return None
        if not workdir:
            return p.resolve()
        return (Path(workdir) / p).resolve()
    return p.resolve()


def normalize_file_uri(uri_or_path: str, workdir: str | Path = "") -> Path | None:
    """Normalize a file:/// URI, relative path, or absolute path to a Path object."""
    if not uri_or_path:
        return None

    clean = _strip_wrapping(uri_or_path)
    if not clean:
        return None

    if clean.lower().startswith(("http://", "https://", "ftp://", "mailto:", "tg://")):
        return None

    if clean[:5].lower() == "file:":
        options = _file_uri_paths(clean)
        if not options:
            return None
    else:
        # Raw paths are taken literally: '#', '?' and '%' are legal filename characters.
        options = [clean]

    fallback: Path | None = None
    for option in options:
        p = _resolve_candidate(option, workdir)
        if p is None:
            continue
        if p.is_file():
            return p
        # If trailing punctuation was captured (e.g. at end of sentence: "Check E:\file.txt."), test stripped
        stripped = option.rstrip(".,;:!?")
        if stripped and stripped != option:
            ps = _resolve_candidate(stripped, workdir)
            if ps is not None and ps.is_file():
                return ps
        if fallback is None:
            fallback = p
    return fallback


def _extract_candidates(text: str) -> list[tuple[str, bool]]:
    """Return (candidate, from_backticks) pairs in textual order."""
    raw_matches: list[tuple[int, str, bool]] = []

    # Balanced markdown links and image embeds
    raw_matches.extend((pos, s, False) for pos, s in _extract_markdown_links(text))

    for m in _FILE_URI_RE.finditer(text):
        raw_matches.append((m.start(), m.group(0).strip(), False))

    for m in _WIN_PATH_RE.finditer(text):
        raw_matches.append((m.start(), m.group(0).strip(), False))

    for m in _POSIX_PATH_RE.finditer(text):
        raw_matches.append((m.start(), m.group(0).strip(), False))

    for m in _BACKTICK_RE.finditer(text):
        raw_matches.append((m.start(1), m.group(1).strip(), True))

    raw_matches.sort(key=lambda x: x[0])
    return [(s, bt) for _, s, bt in raw_matches]


def detect_output_files(
    text: str,
    workdir: str | Path = "",
    max_size_bytes: int = 50 * 1024 * 1024,
) -> list[Path]:
    """Detect and validate local output files referenced in agent output text.

    Only non-empty regular files inside `workdir` qualify, and secrets or
    bridge-internal paths (config.json, .env*, keys, .git/, the inbox,
    okf_memory/, state.json) are never returned.
    """
    if not text or not workdir:
        return []

    resolved_workdir = Path(workdir).resolve()
    candidates = _extract_candidates(text)
    detected: list[Path] = []
    seen_canonical: set[str] = set()

    for cand, from_backticks in candidates:
        try:
            if from_backticks and Path(_strip_wrapping(cand)).suffix.lower() not in _BACKTICK_ARTIFACT_EXTS:
                continue
            path = normalize_file_uri(cand, workdir=resolved_workdir)
            if path is None:
                continue
            resolved_path = path.resolve()
            if not resolved_path.is_relative_to(resolved_workdir):
                continue
            if not resolved_path.is_file():
                continue
            if _is_sensitive(resolved_path, resolved_workdir):
                continue
            size = resolved_path.stat().st_size
            # Telegram rejects empty uploads, and oversized ones fail anyway.
            if size <= 0 or size > max_size_bytes:
                continue
            canonical = os.path.normcase(str(resolved_path))
            if canonical in seen_canonical:
                continue
            seen_canonical.add(canonical)
            detected.append(resolved_path)
        except Exception:
            continue

    return detected

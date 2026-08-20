# Design Spec: Telegram Bridge File Output Capabilities

**Date:** 2026-08-20  
**Status:** Approved  
**Target:** agyTele / antigravity-telegram-bridge  

---

## 1. Overview

The Telegram bridge currently supports receiving inbound media (photos and documents saved to `.bridge-inbox`). This feature enables outbound media and file output delivery from `agy` turns to Telegram chats.

When an `agy` turn produces or references output files (such as generated charts, diagrams, screenshots, exported videos, logs, or notes), the bridge automatically detects the file references, validates their existence and file sizes, and sends up to **1 file (max 50MB)** to Telegram as a native photo, video, or document.

---

## 2. Constraints & Goals

1. **Telegram Bot API Limits**:
   - File size cap: **50 MB** (`52,428,800 bytes`).
   - Maximum files per turn: **1 file**.
   - Photo upload limit for `sendPhoto`: 10 MB (images $>10\text{MB}$ and $\le 50\text{MB}$ automatically fall back to `sendDocument`).
2. **Path & Format Flexibility**:
   - Supports markdown file links (`[text](file:///...)`, `[text](path)`), markdown images (`![alt](file:///...)`, `![alt](path)`), and explicit path mentions.
   - Decodes URL-encoded `file:///` URIs on Windows (e.g. `file:///E:/Media/OneDrive%20-%20DLSU/...` $\to$ `E:\Media\OneDrive - DLSU\...`).
   - Resolves relative paths against the chat session's `workdir` and absolute paths directly.
3. **Resilience**:
   - Upload failures do not block or crash the daemon; errors are logged and the text reply is still delivered.
   - Respects user privacy and chat thread/topic mapping.

---

## 3. Architecture & Data Flow

```mermaid
flowchart TD
    Agy[agy CLI execution] -->|Markdown response text| Daemon[_do_turn in daemon.py]
    Daemon --> Detect[detect_output_files in media.py]
    Detect -->|Extract file:/// URIs, markdown links & paths| Validate[Validate existence & size <= 50MB]
    Validate -->|Select 1st valid file| Dispatch[TelegramClient.send_file]
    Dispatch -->|Image <= 10MB| Photo[sendPhoto]
    Dispatch -->|Video <= 50MB| Video[sendVideo]
    Dispatch -->|Doc / Markdown / Other <= 50MB| Doc[sendDocument]
    Daemon -->|Markdown text reply| Msg[sendMessage]
```

---

## 4. Component Details

### 4.1 Telegram Client Upload Methods (`src/telegram.py`)

Add multipart/form-data upload methods to `TelegramClient`:

- **`send_photo(chat_id: int, file_path: Path | str, *, caption: str = "", message_thread_id: int | None = None, reply_to_message_id: int | None = None) -> int | None`**:
  Uploads photo to Telegram `/sendPhoto`. If file size $>10\text{MB}$, delegates to `send_document`.
- **`send_video(chat_id: int, file_path: Path | str, *, caption: str = "", message_thread_id: int | None = None, reply_to_message_id: int | None = None) -> int | None`**:
  Uploads video to Telegram `/sendVideo`.
- **`send_document(chat_id: int, file_path: Path | str, *, caption: str = "", message_thread_id: int | None = None, reply_to_message_id: int | None = None) -> int | None`**:
  Uploads any file to Telegram `/sendDocument`.
- **`send_file(chat_id: int, file_path: Path | str, *, caption: str = "", message_thread_id: int | None = None, reply_to_message_id: int | None = None) -> int | None`**:
  Inspects file extension and routes:
  - `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif` $\to$ `send_photo` (if $\le 10\text{MB}$, else `send_document`).
  - `.mp4`, `.mov`, `.mkv`, `.webm`, `.avi` $\to$ `send_video`.
  - All other extensions $\to$ `send_document`.

### 4.2 Output File Path Detection (`src/media.py`)

- **`MAX_OUTPUT_FILE_SIZE = 50 * 1024 * 1024`** (50 MB).
- **`normalize_file_uri(uri_or_path: str, workdir: str) -> Path | None`**:
  - Unquotes URL encodings (e.g. `%20` $\to$ space).
  - Normalizes `file:///` / `file://` schemes.
  - Normalizes Windows drive paths (`/E:/...` $\to$ `E:/...`).
  - Returns `Path(path)` if absolute, or `Path(workdir) / path` if relative.
- **`detect_output_files(text: str, workdir: str, max_size: int = MAX_OUTPUT_FILE_SIZE) -> list[Path]`**:
  - Regex patterns matching:
    1. Markdown images: `!\[.*?\]\((file:\/\/\/[^\)\s]+|[^\)\s]+)\)`
    2. Markdown links: `\[.*?\]\((file:\/\/\/[^\)\s]+|[^\)\s]+)\)`
    3. Explicit Windows / absolute path regex matches
  - Filters to valid existing files where `0 < stat().st_size <= max_size`.
  - Deduplicates while preserving discovery order.

### 4.3 Turn Execution Integration (`src/daemon.py`)

- In `_do_turn`:
  - After `execute_agy` completes, call `detect_output_files(reply, cs.chat_dir)`.
  - If matches found, take `output_file = files[0]` (1 file max).
  - Call `await tg.send_file(msg.chat_id, output_file, message_thread_id=msg.message_thread_id, reply_to_message_id=msg.message_id if msg.chat_id < 0 else None)`.
  - Deliver text response via `tg.send_message`.

---

## 5. Verification & Testing Plan

1. **Unit Tests (`tests/test_media.py`, `tests/test_telegram.py`)**:
   - `test_normalize_file_uri`: Windows paths, `file:///` URLs, spaces, URL-encoding.
   - `test_detect_output_files`: Markdown links, images, size limits ($>50\text{MB}$ skipped, nonexistent files skipped, deduplication).
   - `test_telegram_send_file`: Verify correct multipart payload construction for photo, video, and document endpoints.
2. **Live Service Test**:
   - Stop scheduled task `AntigravityTelegramBridge`.
   - Run `pytest` to ensure 100% pass.
   - Start scheduled task `AntigravityTelegramBridge`.
   - Test outputting:
     - Image: `E:\Media\Screenshots\ShareX\2026\SS_2026-08-20-(15-44)-3842_Telegram.png` (33.9 KB)
     - Video: `C:\Users\seank\Videos\vlc-record-2026-04-09-01h36m54s-[STINTSY] 2026-03-23 (Week 12 [Ensemble Models]).mkv-.mp4` (3.48 MB)
     - Markdown: `E:\Media\OneDrive - De La Salle University - Manila\DLSU\AA_MAIN\SchoolNotes\spec.md` (12.0 KB)

# Telegram Bridge File Output Capabilities Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable the Telegram bridge to automatically detect referenced output files (images, videos, and documents up to 50MB, max 1 file per turn) in `agy` turn responses and deliver them directly to Telegram chats.

**Architecture:** Extend `TelegramClient` with multipart/form-data upload methods (`send_photo`, `send_video`, `send_document`, `send_file`). Add URL decoding and path resolution in `src/media.py` (`detect_output_files`) to discover output files from markdown links, images, and paths. Wire output delivery into `src/daemon.py` post-turn execution, capped at 1 file per turn and 50MB max size.

**Architecture Diagram:**

```mermaid
flowchart TD
    subgraph "Bridge Daemon Execution"
        Agy[agy CLI runner] -->|Plain text / markdown response| Daemon[daemon._do_turn]
        Daemon --> Detect[media.detect_output_files]
        Detect -->|Resolves file:/// URIs & relative paths| ValidList[Validate exists & size <= 50MB]
        ValidList -->|Select first valid file <= 50MB| TGSend[TelegramClient.send_file]
        TGSend -->|Image <= 10MB| SendPhoto[/sendPhoto endpoint]
        TGSend -->|Video <= 50MB| SendVideo[/sendVideo endpoint]
        TGSend -->|Doc / Markdown / Other <= 50MB| SendDoc[/sendDocument endpoint]
        Daemon -->|Deliver text reply| SendMsg[/sendMessage endpoint]
    end
```

**Tech Stack:** Python 3.11+, `httpx` (async HTTP client with multipart/form-data support), `pytest`, `pytest-asyncio`.

---

### Task 1: Add Telegram API Upload Methods

**Files:**
- Modify: `src/telegram.py`
- Test: `tests/test_telegram.py`

- [ ] **Step 1: Write failing unit tests for `send_photo`, `send_video`, `send_document`, and `send_file`**

Add tests in `tests/test_telegram.py` verifying that:
1. `send_document` sends multipart POST to `/sendDocument` with filename and mime type.
2. `send_photo` sends multipart POST to `/sendPhoto`.
3. `send_video` sends multipart POST to `/sendVideo`.
4. `send_file` selects `send_photo` for image files $\le 10\text{MB}$, `send_video` for video files, and `send_document` for documents (and images $> 10\text{MB}$).
5. Files $> 50\text{MB}$ raise `ValueError` or are rejected.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_telegram.py -k "test_send_file or test_send_photo or test_send_video or test_send_document" -v`
Expected: FAIL with AttributeError (`TelegramClient` has no attribute `send_file`).

- [ ] **Step 3: Implement upload methods in `TelegramClient`**

Implement `send_document`, `send_photo`, `send_video`, and `send_file` in `src/telegram.py` using `httpx` multipart file uploads.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_telegram.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/telegram.py tests/test_telegram.py
git commit -m "feat: add multipart upload methods to TelegramClient"
```

---

### Task 2: Implement File Path Normalization and Detection

**Files:**
- Modify: `src/media.py`
- Test: `tests/test_media.py`

- [ ] **Step 1: Write failing unit tests for `normalize_file_uri` and `detect_output_files`**

Add tests in `tests/test_media.py` verifying:
1. `normalize_file_uri` decodes `file:///E:/path/with%20spaces.png` $\to$ `Path("E:/path/with spaces.png")`.
2. `normalize_file_uri` handles relative paths and POSIX paths.
3. `detect_output_files` extracts files from `[doc](file:///...)`, `![image](...)`, and raw file paths.
4. Nonexistent files and files $> 50\text{MB}$ are filtered out.
5. Deduplication preserves order.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_media.py -k "test_normalize_file_uri or test_detect_output_files" -v`
Expected: FAIL with ImportError or AttributeError.

- [ ] **Step 3: Implement `normalize_file_uri` and `detect_output_files` in `src/media.py`**

Add URL unquoting, regex parsing for markdown images/links and Windows/POSIX paths, and size validation ($\le 50\text{MB}$).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_media.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/media.py tests/test_media.py
git commit -m "feat: implement output file detection and URI normalization"
```

---

### Task 3: Integrate Output File Delivery in Daemon

**Files:**
- Modify: `src/daemon.py`
- Modify: `src/turn.py`
- Test: `tests/test_daemon.py`

- [ ] **Step 1: Write failing unit tests for output file sending in `_do_turn`**

Add tests in `tests/test_daemon.py` verifying that when `execute_agy` returns text containing output file references:
1. The first valid detected file is sent via `tg.send_file`.
2. Maximum 1 file is sent.
3. If file sending fails (e.g. exception), the text message is still sent and no exception crashes the loop.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_daemon.py -k "test_do_turn_sends_output_file" -v`
Expected: FAIL.

- [ ] **Step 3: Implement file sending in `_do_turn` (`src/daemon.py`)**

Update `_do_turn` in `src/daemon.py` to call `detect_output_files(reply, cs.chat_dir)` and send at most 1 file.

- [ ] **Step 4: Run all unit tests to verify they pass**

Run: `pytest tests/ -v`
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```bash
git add src/daemon.py tests/test_daemon.py
git commit -m "feat: wire output file delivery into daemon turn flow"
```

---

### Task 4: Live Verification & E2E Testing with Scheduled Task

**Files:**
- Target verification files:
  - `E:\Media\Screenshots\ShareX\2026\SS_2026-08-20-(15-44)-3842_Telegram.png` (Image)
  - `C:\Users\seank\Videos\vlc-record-2026-04-09-01h36m54s-[STINTSY] 2026-03-23 (Week 12 [Ensemble Models]).mkv-.mp4` (Video)
  - `E:\Media\OneDrive - De La Salle University - Manila\DLSU\AA_MAIN\SchoolNotes\spec.md` (Markdown)

- [ ] **Step 1: Run full test suite with pytest**

Run: `pytest tests/`
Expected: 100% pass.

- [ ] **Step 2: Restart Scheduled Task `AntigravityTelegramBridge`**

Run:
```powershell
Stop-ScheduledTask -TaskName AntigravityTelegramBridge
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

- [ ] **Step 3: Verify bridge daemon process status**

Check scheduled task state and daemon logs to confirm healthy startup.

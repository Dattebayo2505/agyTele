"""Turn execution — one agy turn over the ACP or print backend, with inline status."""
from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from src.acp import client as acp_client, permissions as acp_permissions
from src.agents.agy import usage as agy_usage
from src.acp.client import AcpStartError
from src.agents.agy.acp import run_agy_acp
from src.core.options import (
    DEFAULT_PERMISSION_TIMEOUT,
    DEFAULT_PRINT_TIMEOUT,
    is_valid_conversation_id,
    parse_duration_seconds,
)
from src.agents.agy.options import normalize_duration_flag, outer_timeout_seconds
from src.agents.agy.print_runner import run_agy
from src.agents.base import TurnResult
from src.core.skills_gate import gate_prompt
from src.core.strings import t

if TYPE_CHECKING:
    from src.agents.agy.usage import UsageBucket
    from src.core.config import Config
    from src.core.daemon import _TelegramLike
    from src.core.state import ChatState
    from src.core.telegram import InboundMessage

LOG = logging.getLogger("antigravity_telegram_bridge")
# Legacy fixed cap, kept for importers; turns now derive their hard timeout
# from the chat's --print-timeout (see _run_agy_with_retry).
AGY_TIMEOUT_S = 900.0
# A slow `agy usage` must never delay the reply; the fetch keeps running to warm the cache.
_USAGE_FETCH_TIMEOUT_S = 2.0
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _format_tokens(n: int) -> str:
    """Format token count into a human-readable string (e.g. 129.9k, 1M, 500)."""
    if not n:
        return "0"
    if n >= 1_000_000:
        val = round(n / 1_000_000, 1)
        return f"{int(val)}M" if val.is_integer() else f"{val:.1f}M"
    if n >= 1_000:
        val = round(n / 1_000, 1)
        return f"{int(val)}k" if val.is_integer() else f"{val:.1f}k"
    return str(n)


def _format_reset_countdown(reset_time_str: str, fallback_refreshes_in: str = "") -> str:
    """Compute remaining time until quota reset (e.g. '4h33m', '50m', '1d2h')."""
    if reset_time_str and isinstance(reset_time_str, str):
        try:
            dt = datetime.fromisoformat(reset_time_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                # agy reports UTC; a naive timestamp can't be subtracted from an aware one.
                dt = dt.replace(tzinfo=timezone.utc)
            diff_s = int((dt - datetime.now(timezone.utc)).total_seconds())
            if diff_s <= 0:
                return ""
            minutes = (diff_s + 59) // 60
            if minutes < 60:
                return f"{minutes}m"
            hours = minutes // 60
            mins = minutes % 60
            if hours >= 24:
                days = hours // 24
                rem_hours = hours % 24
                return f"{days}d{rem_hours}h" if rem_hours else f"{days}d"
            return f"{hours}h{mins}m" if mins else f"{hours}h"
        except Exception:
            pass
    if fallback_refreshes_in and isinstance(fallback_refreshes_in, str):
        return fallback_refreshes_in.replace(" ", "")
    return ""


def _normalize_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def get_context_window_size(model_name: str) -> int:
    norm = _normalize_key(model_name)
    if "claude" in norm:
        return 200_000
    if "gpt" in norm:
        return 128_000
    # Gemini defaults to 1M (1,048,576)
    return 1_048_576


_MODEL_FAMILIES = ("claude", "gpt", "gemini")


def _model_family(model_name: str) -> str:
    """Quota family for a model; unset/unknown models follow agy's Gemini default."""
    norm = _normalize_key(model_name)
    return next((f for f in _MODEL_FAMILIES if f in norm), "gemini")


def _int_field(usage: dict, key: str) -> int:
    val = usage.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0
    return max(0, int(val))


def _quota_text(used_pct: int, countdown: str) -> str:
    if countdown:
        return f"{used_pct}% used (Reset in {countdown})"
    return f"{used_pct}% used"


def _quota_from_buckets(buckets: list[UsageBucket], model_name: str) -> str:
    """Most constraining `agy usage` bucket for the model's family, as footer text."""
    family = _model_family(model_name)
    matching = [
        b for b in buckets
        if b.remaining_fraction is not None
        and family in _normalize_key(f"{b.group} {b.group_description} {b.id}")
    ]
    if not matching:
        return ""
    bucket = min(matching, key=lambda b: b.remaining_fraction)
    used_pct = max(0, min(100, round((1.0 - bucket.remaining_fraction) * 100)))
    return _quota_text(used_pct, _format_reset_countdown(bucket.reset_time))


def _remaining_pct(entry: object) -> float | None:
    if not isinstance(entry, dict):
        return None
    rem = entry.get("remaining_percentage")
    if isinstance(rem, bool) or not isinstance(rem, (int, float)):
        return None
    return float(rem)


def _quota_from_cache_file(cache_path: Path, model_name: str) -> str:
    """Fallback: third-party `real_quota_cache.json`, matched within the model's family only."""
    if not cache_path.exists():
        return ""
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    raw_models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(raw_models, dict):
        return ""
    models = {
        _normalize_key(str(k)): v for k, v in raw_models.items() if _remaining_pct(v) is not None
    }
    if not models:
        return ""
    norm_model = _normalize_key(model_name)
    quota_info = None
    if norm_model:
        # 1. Exact match
        quota_info = models.get(norm_model)
        # 2. Substring match
        if not quota_info:
            for k, v in models.items():
                if k and (norm_model in k or k in norm_model):
                    quota_info = v
                    break
    # 3. Family match (no cross-family fallback: another model's quota is misleading)
    if not quota_info:
        family = _model_family(model_name)
        family_matches = [v for k, v in models.items() if family in k]
        if family_matches:
            quota_info = min(family_matches, key=_remaining_pct)
    if not quota_info:
        return ""
    used_pct = max(0, min(100, round(100 - _remaining_pct(quota_info))))
    countdown = _format_reset_countdown(
        quota_info.get("reset_time", ""), quota_info.get("refreshes_in", "")
    )
    return _quota_text(used_pct, countdown)


def format_usage_footer(
    usage: dict[str, int] | None,
    model_name: str = "",
    *,
    quota_cache_path: Path | None = None,
    llm_calls: int = 1,
    usage_buckets: list[UsageBucket] | None = None,
) -> str:
    """Format token and live quota usage footer for Telegram messages.

    agy reports `input_tokens` as a cumulative total summed over every LLM round
    trip in the turn, not the size of the conversation context, and parallel
    tool calls share round trips. So the footer shows the raw input, cached,
    output and thinking counters agy reports, never a derived "context" size.

    Quota comes from `usage_buckets` (`agy usage --json`); the legacy
    `real_quota_cache.json` is read only when no buckets were fetched.

    Example output:
      📊 `In: 129.9k • Cache: 16k • Out: 1.5k • Think: 300 • Calls: 2` • `14% used (Reset in 4h33m)`
    """
    if not usage or not isinstance(usage, dict):
        return ""

    input_tokens = _int_field(usage, "input_tokens")
    cache_read = _int_field(usage, "cache_read_tokens")
    output_tokens = _int_field(usage, "output_tokens")
    thinking = _int_field(usage, "thinking_tokens")
    total = _int_field(usage, "total_tokens")

    parts: list[str] = []
    if input_tokens or output_tokens or cache_read or thinking:
        parts.append(f"In: {_format_tokens(input_tokens)}")
        if cache_read:
            parts.append(f"Cache: {_format_tokens(cache_read)}")
        parts.append(f"Out: {_format_tokens(output_tokens)}")
        if thinking:
            parts.append(f"Think: {_format_tokens(thinking)}")
    elif total:
        parts.append(f"Total: {_format_tokens(total)}")
    else:
        return ""
    if llm_calls > 1:
        parts.append(f"Calls: {llm_calls}")
    token_str = " • ".join(parts)

    quota_str = ""
    try:
        if usage_buckets is not None:
            quota_str = _quota_from_buckets(usage_buckets, model_name)
        else:
            cache_path = quota_cache_path or (
                Path.home() / ".gemini" / "tmp" / "real_quota_cache.json"
            )
            quota_str = _quota_from_cache_file(cache_path, model_name)
    except Exception as e:
        LOG.debug("Failed reading quota for footer: %s", e)

    if quota_str:
        return f"📊 `{token_str}` • `{quota_str}`"
    return f"📊 `{token_str}`"


async def _fetch_usage_buckets(agy_path: str) -> list[UsageBucket] | None:
    """`agy usage --json` buckets, or None if unavailable within a short budget."""
    task = asyncio.ensure_future(agy_usage.fetch_usage(agy_path))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=_USAGE_FETCH_TIMEOUT_S)
    except asyncio.TimeoutError:
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)
        task.add_done_callback(lambda tk: tk.cancelled() or tk.exception())
        return None
    except Exception as exc:  # noqa: BLE001 - quota is decoration, never fail a turn
        LOG.debug("agy usage fetch failed: %s", exc)
        return None


class _StopSet(set[asyncio.Event]):
    """Set of active stop events for a chat.

    Calling .set() signals all stop events in the set.
    """

    def set(self) -> None:
        for event in list(self):
            event.set()

    def is_set(self) -> bool:
        return any(event.is_set() for event in self)


ACTIVE_STOPS: dict[int, _StopSet] = {}


def stop_chat(chat_id: int) -> bool:
    """Trigger all active stop events for a given chat_id.

    Returns True if at least one active turn was signalled.
    """
    stops = ACTIVE_STOPS.get(chat_id)
    if stops:
        stops.set()
        return True
    return False


class StatusUpdater:
    """Throttled, serialized edits of the inline status message.

    All edits go through `_edit_lock` so HTTP calls never overlap or land out
    of order, and every edit renders the newest `current_text`, so an update
    that arrives while an edit is in flight is shown by the next one.
    """

    def __init__(self, tg: "_TelegramLike", chat_id: int, message_id: int, min_interval: float = 2.0):
        self.tg = tg
        self.chat_id = chat_id
        self.message_id = message_id
        self.min_interval = min_interval
        self.last_update = float("-inf")
        self.current_text = t("initializing")
        self.pending_task: asyncio.Task | None = None
        self.closed = False
        self._edit_lock = asyncio.Lock()
        # perf_counter is monotonic like time.monotonic() but not limited to
        # Windows' ~16 ms tick, which would break sub-tick throttle intervals.
        self.start_time = time.perf_counter()
        self.spinner = ["🕛", "🕐", "🕑", "🕒", "🕓", "🕔", "🕕", "🕖", "🕗", "🕘", "🕙", "🕚"]
        self.tick = 0
        # Permission prompts shown on top of the status, oldest first: key -> (text, button rows).
        self._overlays: dict[str, tuple[str, list[list[dict]]]] = {}
        self.ticker_task = asyncio.create_task(self._ticker())

    async def _ticker(self):
        while not self.closed:
            await asyncio.sleep(5.0)
            if self.closed:
                break
            if self.current_text:
                await self._edit()

    async def update(self, new_text: str):
        if self.closed:
            return
        self.current_text = new_text
        if self.pending_task is not None:
            return  # the scheduled edit will render current_text
        now = time.perf_counter()
        elapsed = now - self.last_update
        if elapsed >= self.min_interval:
            self.last_update = now
            await self._edit()
        else:
            self.pending_task = asyncio.create_task(
                self._delayed_edit(new_text, self.min_interval - elapsed)
            )

    async def set_overlay(self, key: str, text: str, rows: list[list[dict]]) -> None:
        """Show `text` and extra buttons above Stop until clear_overlay(key); edits at once."""
        if self.closed:
            return
        self._overlays[key] = (text, rows)
        await self._edit()

    async def clear_overlay(self, key: str, note: str = "") -> None:
        """Remove an overlay; `note` (e.g. the decision) becomes the status text."""
        self._overlays.pop(key, None)
        if note:
            self.current_text = note
        if not self.closed:
            await self._edit()

    async def _delayed_edit(self, text: str, delay: float):
        # `text` is kept for signature compatibility; the newest text is always shown.
        await asyncio.sleep(delay)
        # Clear before editing so updates arriving mid-edit schedule a fresh one.
        self.pending_task = None
        if not self.closed:
            self.last_update = time.perf_counter()
            await self._edit()

    async def _edit(self, text: str | None = None):
        async with self._edit_lock:
            if self.closed:
                return
            try:
                self.tick += 1
                spin = self.spinner[self.tick % len(self.spinner)]
                elapsed = int(time.perf_counter() - self.start_time)
                m = elapsed // 60
                s = elapsed % 60
                body = self.current_text if text is None else text
                rows: list[list[dict]] = []
                if self._overlays:
                    body, rows = next(iter(self._overlays.values()))
                display_text = f"{spin} [{m:02d}:{s:02d}] {body}"
                await self.tg.edit_message_text(
                    self.chat_id,
                    self.message_id,
                    display_text,
                    keyboard=[*rows, [{"text": t("btn_stop"), "callback_data": f"stop_turn:{self.chat_id}"}]]
                )
            except Exception:
                pass

    async def close(self):
        """Stop all edits; once this returns no further edit can reach Telegram."""
        self.closed = True
        tasks = [
            task for task in (self.pending_task, getattr(self, "ticker_task", None))
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.pending_task = None
        # Wait out an edit started directly by update() in another task.
        try:
            await asyncio.wait_for(self._edit_lock.acquire(), timeout=5.0)
        except asyncio.TimeoutError:
            return
        self._edit_lock.release()


_PATH_PARAM_KEYS = ("TargetFile", "AbsolutePath", "SearchPath", "Path", "DirectoryPath")


def _path_basename(value: str) -> str:
    # Normalise Windows separators and trailing slashes so directories show their own name.
    return posixpath.basename(value.replace("\\", "/").rstrip("/"))


def _tool_status_extra(tool: str, tool_info: object) -> str:
    params = tool_info.get("parameters") if isinstance(tool_info, dict) else None
    if not isinstance(params, dict):
        return ""
    extra = ""
    cmd = params.get("CommandLine")
    if tool == "run_command" and isinstance(cmd, str) and cmd.strip():
        extra = f": {cmd.strip().splitlines()[0]}"
    else:
        for key in _PATH_PARAM_KEYS:
            val = params.get(key)
            name = _path_basename(val) if isinstance(val, str) else ""
            if name:
                extra = f" ({name})"
                break
    if len(extra) > 60:
        extra = extra[:57] + "..."
    return extra


def _subagent_labels(subagent_info: object) -> list[str]:
    """Return "role (type_name)" for each subagent of an `invoke_subagent` step."""
    subs = subagent_info.get("subagents") if isinstance(subagent_info, dict) else None
    labels: list[str] = []
    for sub in subs if isinstance(subs, list) else ():
        if not isinstance(sub, dict):
            continue
        role, kind = (
            " ".join(v.split())[:40] if isinstance(v, str) else ""
            for v in (sub.get("role"), sub.get("type_name"))
        )
        if role and kind:
            labels.append(f"{role} ({kind})")
        elif role or kind:
            labels.append(role or kind)
    return labels


def _subagents_status(labels: list[str]) -> str:
    if len(labels) == 1:
        return t("executing_subagent", tool=labels[0], extra="")
    names = ", ".join(labels)
    if len(names) > 120:
        names = names[:117] + "..."
    return t("executing_subagents", count=len(labels), names=names)


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# Telegram bot tokens look like "123456789:AA..."; never echo one back to a chat.
_TOKEN_RE = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b")
_ERROR_HINT_RE = re.compile(
    r"(?i)error|failed|denied|not found|quota|invalid|exhausted|limit|unauthori[sz]ed"
)
_MAX_ERROR_CHARS = 400


def _sanitize_error_line(line: str) -> str:
    line = _CONTROL_RE.sub(" ", _ANSI_RE.sub("", line))
    line = _TOKEN_RE.sub("[redacted]", line)
    line = " ".join(line.split())
    if len(line) > _MAX_ERROR_CHARS:
        line = line[: _MAX_ERROR_CHARS - 1] + "…"
    return line


def _error_detail(result: TurnResult) -> str:
    """Sanitized API error, else the first meaningful stderr error line."""
    if result.error:
        detail = _sanitize_error_line(result.error)
        if detail:
            return detail
    lines = [
        _sanitize_error_line(raw)
        for raw in (result.stderr or "").splitlines()
        if raw.strip() and raw.strip() != "[stderr truncated]"
    ]
    lines = [line for line in lines if line]
    for line in lines:
        if _ERROR_HINT_RE.search(line):
            return line
    return lines[-1] if lines else ""


def _record_conversation(cs: "ChatState", cid: str, prompt: str) -> None:
    cs.conversation_id = cid
    # Add to projects if not exists
    projects = [p for p in cs.projects if isinstance(p, dict)]
    if not any(p.get("id") == cid for p in projects):
        snippet = prompt[:40] + "..." if len(prompt) > 40 else prompt
        projects.insert(0, {"id": cid, "snippet": snippet})
    # Keep max 10 projects
    cs.projects = projects[:10]


async def execute_agy(
    tg: "_TelegramLike", chat_id: int, prompt: str, msg: "InboundMessage",
    cs: "ChatState", cfg: "Config", agy_path: str,
) -> tuple[str, int]:
    """Run one agy turn with inline status."""
    # The skills directive goes to agy only; project snippets keep the user's prompt.
    raw_prompt = prompt
    gated_prompt = gate_prompt(prompt, getattr(msg, "text", "") or "")
    # Each completed tool call is an extra LLM round trip; calls = tools + 1.
    tool_calls = 0
    # Subagent labels per spawn step, for the status line.
    spawned: dict[object, list[str]] = {}
    # Committed to chat state only if the turn succeeds.
    pending_cid = ""
    status_msg_id = None
    try:
        sent = await tg.send_message(
            chat_id,
            t("thinking"),
            keyboard=[[{"text": t("btn_stop"), "callback_data": f"stop_turn:{chat_id}"}]],
            message_thread_id=msg.message_thread_id,
            reply_to_message_id=msg.message_id if chat_id < 0 else None
        )
        if sent:
            status_msg_id = sent
    except Exception:
        pass

    updater = None
    if status_msg_id:
        updater = StatusUpdater(tg, chat_id, status_msg_id)

    async def handle_event(data: dict):
        nonlocal tool_calls, pending_cid
        if not isinstance(data, dict):
            return
        event = data.get("event")
        if event == "init":
            # A retry spawns a fresh agy run; only the last one's calls count.
            tool_calls = 0
            spawned.clear()
            cid = data.get("conversation_id")
            pending_cid = cid if is_valid_conversation_id(cid) else ""
            return
        if event == "result":
            res = data.get("result")
            cid = res.get("conversation_id") if isinstance(res, dict) else None
            if not pending_cid and is_valid_conversation_id(cid):
                pending_cid = cid
            return
        if event != "step_update":
            return
        su = data.get("step_update")
        if not isinstance(su, dict):
            return
        stype = su.get("step_type")
        state = su.get("state")
        # Forwarded child steps ("subagent_child") are not the parent's round trips.
        if stype in ("tool", "subagent") and state == "DONE":
            tool_calls += 1

        labels = _subagent_labels(su.get("subagent_info")) if stype == "subagent" else []
        if labels:
            # Children run until they report back, so earlier spawns stay listed.
            step = su.get("step_index")
            spawned[step if step is not None else tuple(labels)] = labels

        if not updater:
            return
        if stype == "subagent" and state == "ACTIVE":
            all_labels = [label for group in spawned.values() for label in group]
            if all_labels:
                await updater.update(_subagents_status(all_labels))
            else:
                tool = su.get("tool_name")
                tool = tool if isinstance(tool, str) and tool else "unknown"
                await updater.update(t("executing_subagent", tool=tool, extra=""))
        elif stype == "subagent_child" and state == "ACTIVE":
            tool = su.get("tool_name")
            if su.get("awaiting_user") is True:
                await updater.update(t("subagent_waiting_answer"))
            elif isinstance(tool, str) and tool:
                await updater.update(t("executing_subagent", tool=tool, extra=""))
            else:
                await updater.update(t("subagent_activity"))
        elif stype == "tool" and state == "ACTIVE":
            tool = su.get("tool_name")
            tool = tool if isinstance(tool, str) and tool else "unknown"
            extra = _tool_status_extra(tool, su.get("tool_info"))
            key = "executing_subagent" if su.get("subagent") is True else "executing_tool"
            await updater.update(t(key, tool=tool, extra=extra))
        elif stype == "agent_response" and state == "ACTIVE":
            await updater.update(t("composing_reply"))
        elif stype == "thinking" and state == "ACTIVE":
            await updater.update(t("thinking"))

    permission_timeout = _permission_timeout_seconds(cfg)

    async def on_permission(params: dict) -> dict:
        return await acp_permissions.ask(
            params, tg=tg, chat_id=chat_id, updater=updater, timeout_s=permission_timeout,
            message_thread_id=msg.message_thread_id,
        )

    hb_stop = asyncio.Event()
    hb_task = asyncio.create_task(_heartbeat(tg, chat_id, msg.message_thread_id, hb_stop))
    stop_event = asyncio.Event()
    if chat_id not in ACTIVE_STOPS:
        ACTIVE_STOPS[chat_id] = _StopSet()
    ACTIVE_STOPS[chat_id].add(stop_event)
    turn_start = time.perf_counter()
    model_before = cs.model
    try:
        result = await _run_agy_with_retry(
            prompt=gated_prompt,
            cs=cs,
            cfg=cfg,
            agy_path=agy_path,
            stop_event=stop_event,
            on_event=handle_event,
            updater=updater,
            on_permission=on_permission,
        )
        if result.exit_code != 0:
            LOG.error("agy exited with %d. stderr: %s", result.exit_code,
                      (result.stderr or "(empty)")[-2000:])
    finally:
        if chat_id in ACTIVE_STOPS:
            ACTIVE_STOPS[chat_id].discard(stop_event)
            if not ACTIVE_STOPS[chat_id]:
                ACTIVE_STOPS.pop(chat_id, None)
        hb_stop.set()
        hb_task.cancel()
        if updater:
            await updater.close()
            try:
                await tg.delete_message(chat_id, status_msg_id)
            except Exception:
                pass
        try:
            await hb_task
        except (asyncio.CancelledError, Exception):
            pass

    if result.exit_code == 0 and pending_cid:
        _record_conversation(cs, pending_cid, raw_prompt)

    reply_text = result.text or ""
    if not reply_text.strip():
        if result.exit_code == 3 or result.finished_reason == "print_timeout":
            reply_text = t("turn_timed_out")
        elif result.exit_code not in (0, 124, 130):
            detail = _error_detail(result)
            if detail:
                reply_text = f"{t('agy_failed', code=result.exit_code)}\n\n{detail}"

    if model_before and not cs.model:
        # Only the invalid-model fallback clears the override mid-turn.
        reply_text = f"{t('model_unavailable_reset', value=model_before)}\n\n{reply_text}".rstrip()

    if result.exit_code == 0 and reply_text and result.usage:
        model_name = cs.model or cfg.agy.model or ""
        buckets = await _fetch_usage_buckets(agy_path)
        footer = format_usage_footer(
            result.usage, model_name, llm_calls=tool_calls + 1, usage_buckets=buckets
        )
        if footer:
            reply_text = f"{reply_text.rstrip()}\n\n{footer}"

    elapsed = int((time.perf_counter() - turn_start) * 1000)
    billed = 0
    if result.usage:
        billed = (result.usage.get("input_tokens") or 0) + (result.usage.get("cache_read_tokens") or 0)
    LOG.info("turn chat=%d cwd=%s exit=%d ms=%d reply_len=%d calls=%d billed_in=%d",
             chat_id, cs.chat_dir, result.exit_code, elapsed, len(reply_text),
             tool_calls + 1, billed)
    return reply_text, result.exit_code



# Retry policy: 3 instant attempts, then 7 attempts every 5 seconds (10 attempts total).
_INSTANT_RETRIES = 3
_DELAYED_RETRIES = 7
_MAX_RETRIES = _INSTANT_RETRIES + _DELAYED_RETRIES
_RETRY_DELAY_S = 5.0

# Permanent errors that should NOT be retried (e.g. quota/credit exhaustion).
_QUOTA_PHRASES = (
    "quota reached",
    "quota exceeded",
    "quota_exceeded",
    "exceeded your quota",
    "exhausted your quota",
    "quota exhausted",
    "insufficient_quota",
    "insufficient quota",
    "out of credits",
    "credit balance is too low",
    "prepaid balance is insufficient",
    "insufficient balance",
    "usage limit reached",
    "free tier limit",
    "billing not enabled",
    "check your quota",
)

# Request/auth failures that fail identically on every attempt.
_PERMANENT_PHRASES = (
    "invalid_argument",
    "unauthenticated",
    "permission_denied",
    "not logged in",
)

# agy >= 1.5.20 fails upfront when --conversation names an unknown ID.
_CONVERSATION_NOT_FOUND_RE = re.compile(
    r"(?i)\bconversation\b[^\n]{0,80}?\b(?:not found|does not exist|doesn't exist|unknown|no such)\b"
    r"|\b(?:unknown|invalid|no such)\s+conversation\b"
)

# agy validates --model upfront against the account's list; retired slugs fail every attempt.
_INVALID_MODEL_RE = re.compile(
    r"(?i)invalid model selection|is not recognized as a known model"
)

# 2 = agy usage/flag error, 3 = agy's own --print-timeout, 124 = our timeout, 130 = user stop.
_NON_RETRYABLE_EXIT_CODES = (0, 2, 3, 124, 130)


def _backend(cfg: "Config") -> str:
    return getattr(cfg.agy, "backend", "print")


def _permission_timeout_seconds(cfg: "Config") -> float | None:
    """Auto-deny delay for approval buttons; None (``0``) waits for the turn timeout."""
    raw = getattr(cfg.agy, "permission_timeout", "") or DEFAULT_PERMISSION_TIMEOUT
    try:
        return parse_duration_seconds(raw)
    except ValueError:
        return parse_duration_seconds(DEFAULT_PERMISSION_TIMEOUT)


def _error_haystack(result: "TurnResult") -> str:
    return f"{result.error or ''} {result.stderr or ''} {result.text or ''}".lower()


def _is_quota_error(result: "TurnResult") -> bool:
    """Return True when error indicates permanent quota/credits exhaustion."""
    haystack = _error_haystack(result)
    return any(p in haystack for p in _QUOTA_PHRASES)


def _is_permanent_error(result: "TurnResult") -> bool:
    haystack = _error_haystack(result)
    return any(p in haystack for p in _PERMANENT_PHRASES)


def _is_conversation_not_found(result: "TurnResult") -> bool:
    if result.exit_code == 0:
        return False
    return bool(_CONVERSATION_NOT_FOUND_RE.search(f"{result.error or ''}\n{result.stderr or ''}"))


def _is_invalid_model(result: "TurnResult") -> bool:
    if result.exit_code == 0:
        return False
    return bool(_INVALID_MODEL_RE.search(f"{result.error or ''}\n{result.stderr or ''}"))


def _is_retryable_failure(result: "TurnResult") -> bool:
    """Check if the agy result is a failure that should be retried."""
    # Success, CLI usage errors, timeouts and user stops — never retried.
    if result.exit_code in _NON_RETRYABLE_EXIT_CODES:
        return False
    if result.finished_reason == "print_timeout":
        return False
    # Quota exhaustion, bad requests and stale conversation IDs — do not retry.
    if (
        _is_quota_error(result) or _is_permanent_error(result)
        or _is_conversation_not_found(result) or _is_invalid_model(result)
    ):
        return False
    # Nonzero exit codes due to transient issues (servers busy, overload, etc.) are retryable.
    return True


def _as_stopped(result: "TurnResult") -> "TurnResult":
    """Report a user stop as exit 130 even if the last attempt failed differently."""
    if result.exit_code == 130:
        return result
    return TurnResult(
        text=(result.text + "\n\n" if result.text else "") + t("stopped_by_user"),
        exit_code=130,
        stderr=(result.stderr + "\n" if result.stderr else "") + "[stopped by user]",
        usage=result.usage,
        error=result.error,
        finished_reason="interrupted",
        denied_actions=result.denied_actions,
    )


async def _run_agy_with_retry(
    prompt: str,
    *,
    cs: "ChatState",
    cfg: "Config",
    agy_path: str,
    stop_event: asyncio.Event,
    on_event: object,
    updater: object,
    on_permission: object = None,
) -> "TurnResult":
    """Run agy, retrying on transient errors and server busy.

    Retry schedule:
    - 3 attempts immediately (0s delay)
    - 7 attempts every 5s (total 10 attempts)
    - Permanent errors (quota reached, user cancel, timeouts, CLI usage
      errors, unknown conversation) are not retried.
    - An unknown model (e.g. a retired slug persisted in state) falls back
      once per level: chat override (cleared) -> config model -> agy default.
    """
    try:
        print_timeout = normalize_duration_flag(cs.print_timeout or DEFAULT_PRINT_TIMEOUT)
    except ValueError:
        print_timeout = DEFAULT_PRINT_TIMEOUT
    # agy exits 3 on its own timeout first; the asyncio timeout is only a hard backstop.
    outer_timeout = outer_timeout_seconds(print_timeout)
    attempt = 0
    model = cs.model or cfg.agy.model

    while True:
        result = None
        client = acp_client.get_active_client() if _backend(cfg) == "acp" else None
        if client is not None:
            try:
                result = await run_agy_acp(
                    client,
                    prompt,
                    chat_dir=cs.chat_dir,
                    has_session=cs.has_session,
                    model=model,
                    mode=cs.mode or cfg.agy.mode,
                    effort=cs.effort,
                    conversation_id=cs.conversation_id if cs.has_session else "",
                    # The chat's /timeout is the turn limit itself; ACP cancels cleanly on expiry.
                    timeout=parse_duration_seconds(print_timeout),
                    on_event=on_event,
                    stop_event=stop_event,
                    on_permission=on_permission,
                )
            except AcpStartError as exc:
                LOG.error("agy acp unavailable (%s); using print mode for this turn", exc)
        if result is None:
            result = await run_agy(
                prompt=prompt,
                chat_dir=cs.chat_dir,
                has_session=cs.has_session,
                model=model,
                mode=cs.mode or cfg.agy.mode,
                agy_path=agy_path,
                timeout=outer_timeout,
                effort=cs.effort,
                print_timeout=print_timeout,
                conversation_id=cs.conversation_id if cs.has_session else "",
                on_event=on_event,
                stop_event=stop_event,
            )

        if cs.has_session and _is_conversation_not_found(result):
            # Forget the stale ID so the next message starts a fresh session.
            LOG.warning("agy conversation not found; clearing session for chat_dir=%s", cs.chat_dir)
            cs.conversation_id = ""
            cs.has_session = False
            return result

        if model and _is_invalid_model(result) and not stop_event.is_set():
            # Clearing the chat override persists the heal; config is operator-owned, so only skip it.
            if cs.model and model == cs.model:
                LOG.warning("agy rejected chat model %r; clearing override, using default", model)
                cs.model = ""
                model = cfg.agy.model if cfg.agy.model != model else ""
            else:
                LOG.warning("agy rejected configured model %r; using agy's default", model)
                model = ""
            continue

        # Success, user cancellation, quota reached, timeouts
        if not _is_retryable_failure(result):
            return result
        if stop_event.is_set():
            return _as_stopped(result)

        attempt += 1
        if attempt > _MAX_RETRIES:
            LOG.error(
                "agy giving up after %d attempts. exit=%d stderr=%s",
                _MAX_RETRIES, result.exit_code, (result.stderr or "unknown")[:200],
            )
            return result

        delay = 0.0 if attempt <= _INSTANT_RETRIES else _RETRY_DELAY_S
        reason = (result.stderr or result.text or "unknown")[:200]
        LOG.warning(
            "agy exit=%d (attempt %d/%d), retrying in %.0fs. reason: %s",
            result.exit_code, attempt, _MAX_RETRIES, delay, reason,
        )

        if updater:
            if delay == 0.0:
                await updater.update(
                    t("retry_instant", attempt=attempt, total=_MAX_RETRIES)
                )
            else:
                await updater.update(
                    t("retry_delayed", delay=int(delay), attempt=attempt, total=_MAX_RETRIES)
                )

        if delay > 0:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
                return _as_stopped(result)  # user hit Stop
            except asyncio.TimeoutError:
                pass
        else:
            if stop_event.is_set():
                return _as_stopped(result)
            await asyncio.sleep(0)  # yield control to event loop

        continue



async def _heartbeat(
    tg: "_TelegramLike", chat_id: int, message_thread_id: int | None, stop_event: asyncio.Event
) -> None:
    """Typing indicator refresh every 4 s."""
    try:
        while not stop_event.is_set():
            try:
                await tg.send_chat_action(chat_id, "typing", message_thread_id=message_thread_id)
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=4.0)
            except asyncio.TimeoutError:
                pass
    except asyncio.CancelledError:
        return

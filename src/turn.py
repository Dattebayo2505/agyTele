"""Turn execution — agy print-mode invocation."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from src.agy_runner import run_agy
from src.skills_gate import gate_prompt
from src.strings import t

if TYPE_CHECKING:
    from src.config import Config
    from src.daemon import _TelegramLike
    from src.state import ChatState
    from src.telegram import InboundMessage

LOG = logging.getLogger("antigravity_telegram_bridge")
AGY_TIMEOUT_S = 900.0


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
    if reset_time_str:
        try:
            dt = datetime.fromisoformat(reset_time_str.replace("Z", "+00:00"))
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
    if fallback_refreshes_in:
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


def format_usage_footer(
    usage: dict[str, int] | None,
    model_name: str = "",
    *,
    quota_cache_path: Path | None = None,
    llm_calls: int = 1,
) -> str:
    """Format billed-token and live quota usage footer for Telegram messages.

    agy reports `input_tokens` as a cumulative total summed over every LLM round
    trip in the turn, not the size of the conversation context. Labelling it as
    context occupancy is wrong and can exceed the window it is divided by, so
    billed total and per-call context are shown separately.

    Example output:
      📊 `Billed: 129.9k • Ctx: ~65k/1M × 2` • `14% used (Reset in 4h33m)`
    """
    if not usage:
        return ""

    billed = (usage.get("input_tokens") or 0) + (usage.get("cache_read_tokens") or 0)
    if not billed:
        billed = usage.get("total_tokens") or 0
    calls = max(1, llm_calls)
    context_max = get_context_window_size(model_name)
    per_call = billed // calls

    token_str = f"Billed: {_format_tokens(billed)}"
    token_str += f" • Ctx: ~{_format_tokens(per_call)}/{_format_tokens(context_max)}"
    if calls > 1:
        token_str += f" × {calls}"

    quota_str = ""
    try:
        cache_path = quota_cache_path or (Path.home() / ".gemini" / "tmp" / "real_quota_cache.json")
        if cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            models = data.get("models", {})
            if isinstance(models, dict) and models:
                norm_model = _normalize_key(model_name)
                # 1. Exact match
                quota_info = models.get(norm_model)
                # 2. Substring match
                if not quota_info:
                    for k, v in models.items():
                        if norm_model and (norm_model in k or k in norm_model):
                            quota_info = v
                            break
                # 3. Family match
                if not quota_info:
                    for family in ("claude", "gemini", "gpt"):
                        if family in norm_model:
                            family_matches = [v for k, v in models.items() if family in k]
                            if family_matches:
                                quota_info = min(
                                    family_matches,
                                    key=lambda m: m.get("remaining_percentage", 100),
                                )
                            break
                # 4. Fallback to lowest remaining model in cache
                if not quota_info:
                    quota_info = min(
                        models.values(),
                        key=lambda m: m.get("remaining_percentage", 100),
                    )

                if quota_info:
                    rem_pct = quota_info.get("remaining_percentage", 100)
                    used_pct = max(0, min(100, round(100 - rem_pct)))
                    reset_time_str = quota_info.get("reset_time", "")
                    fallback_refreshes = quota_info.get("refreshes_in", "")
                    countdown = _format_reset_countdown(reset_time_str, fallback_refreshes)
                    if countdown:
                        quota_str = f"{used_pct}% used (Reset in {countdown})"
                    else:
                        quota_str = f"{used_pct}% used"
    except Exception as e:
        LOG.debug("Failed reading quota cache for footer: %s", e)

    if quota_str:
        return f"📊 `{token_str}` • `{quota_str}`"
    return f"📊 `{token_str}`"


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
    def __init__(self, tg: "_TelegramLike", chat_id: int, message_id: int, min_interval: float = 2.0):
        self.tg = tg
        self.chat_id = chat_id
        self.message_id = message_id
        self.min_interval = min_interval
        self.last_update = 0.0
        self.current_text = t("initializing")
        self.pending_task = None
        self.closed = False
        self.start_time = time.time()
        self.spinner = ["🕛", "🕐", "🕑", "🕒", "🕓", "🕔", "🕕", "🕖", "🕗", "🕘", "🕙", "🕚"]
        self.tick = 0
        self.ticker_task = asyncio.create_task(self._ticker())

    async def _ticker(self):
        while not self.closed:
            await asyncio.sleep(5.0)
            if self.closed:
                break
            if self.current_text:
                await self._edit(self.current_text)

    async def update(self, new_text: str):
        if self.closed:
            return
        self.current_text = new_text
        now = time.time()
        if now - self.last_update > self.min_interval:
            self.last_update = now
            await self._edit(new_text)
        else:
            if not (self.pending_task and not self.pending_task.done()):
                delay = self.min_interval - (now - self.last_update)
                self.pending_task = asyncio.create_task(self._delayed_edit(new_text, delay))

    async def _delayed_edit(self, text: str, delay: float):
        await asyncio.sleep(delay)
        if not self.closed:
            self.last_update = time.time()
            await self._edit(self.current_text)

    async def _edit(self, text: str):
        try:
            self.tick += 1
            spin = self.spinner[self.tick % len(self.spinner)]
            elapsed = int(time.time() - self.start_time)
            m = elapsed // 60
            s = elapsed % 60
            display_text = f"{spin} [{m:02d}:{s:02d}] {text}"
            await self.tg.edit_message_text(
                self.chat_id, 
                self.message_id, 
                display_text,
                keyboard=[[{"text": t("btn_stop"), "callback_data": f"stop_turn:{self.chat_id}"}]]
            )
        except Exception:
            pass

    async def close(self):
        self.closed = True
        if self.pending_task:
            self.pending_task.cancel()
        if hasattr(self, 'ticker_task') and self.ticker_task:
            self.ticker_task.cancel()


async def execute_agy(
    tg: "_TelegramLike", chat_id: int, prompt: str, msg: "InboundMessage",
    cs: "ChatState", cfg: "Config", agy_path: str,
) -> tuple[str, int]:
    """Run one agy turn with inline status."""
    prompt = gate_prompt(prompt, getattr(msg, "text", "") or "")
    # Each completed tool call is an extra LLM round trip; calls = tools + 1.
    tool_calls = 0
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
        nonlocal tool_calls
        if data.get("event") == "init":
            # A retry spawns a fresh agy run; only the last one's calls count.
            tool_calls = 0
            cid = data.get("conversation_id")
            if cid:
                cs.conversation_id = cid
                # Add to projects if not exists
                if not any(p.get("id") == cid for p in cs.projects):
                    snippet = prompt[:40] + "..." if len(prompt) > 40 else prompt
                    cs.projects.insert(0, {"id": cid, "snippet": snippet})
                    # Keep max 10 projects
                    cs.projects = cs.projects[:10]
        
        if data.get("event") == "step_update":
            su_c = data.get("step_update", {})
            if su_c.get("step_type") == "tool" and su_c.get("state") == "DONE":
                tool_calls += 1

        if not updater:
            return
        if data.get("event") == "step_update":
            su = data.get("step_update", {})
            stype = su.get("step_type")
            state = su.get("state")
            if stype == "tool" and state == "ACTIVE":
                tool = su.get("tool_name", "unknown")
                info = su.get("tool_info", {}).get("parameters", {})
                extra = ""
                if tool == "run_command" and "CommandLine" in info:
                    cmd = info["CommandLine"].strip().split("\n")[0]
                    extra = f": {cmd}"
                elif "TargetFile" in info:
                    file_name = info["TargetFile"].split("/")[-1]
                    extra = f" ({file_name})"
                elif "AbsolutePath" in info:
                    file_name = info["AbsolutePath"].split("/")[-1]
                    extra = f" ({file_name})"
                elif "SearchPath" in info:
                    file_name = info["SearchPath"].split("/")[-1]
                    extra = f" ({file_name})"
                
                if len(extra) > 60:
                    extra = extra[:57] + "..."
                
                await updater.update(t("executing_tool", tool=tool, extra=extra))
            elif stype == "agent_response" and state == "ACTIVE":
                await updater.update(t("composing_reply"))

    hb_stop = asyncio.Event()
    hb_task = asyncio.create_task(_heartbeat(tg, chat_id, msg.message_thread_id, hb_stop))
    stop_event = asyncio.Event()
    if chat_id not in ACTIVE_STOPS:
        ACTIVE_STOPS[chat_id] = _StopSet()
    ACTIVE_STOPS[chat_id].add(stop_event)
    turn_start = time.perf_counter()
    try:
        result = await _run_agy_with_retry(
            prompt=prompt,
            cs=cs,
            cfg=cfg,
            agy_path=agy_path,
            stop_event=stop_event,
            on_event=handle_event,
            updater=updater,
        )
        if result.exit_code != 0:
            LOG.error("agy exited with %d. stderr: %s", result.exit_code, result.stderr or "(empty)")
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
    
    reply_text = result.text or ""
    if result.exit_code == 0 and reply_text and result.usage:
        model_name = cs.model or cfg.agy.model or ""
        footer = format_usage_footer(result.usage, model_name, llm_calls=tool_calls + 1)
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
    "insufficient_quota",
    "insufficient quota",
    "out of credits",
    "credit balance is too low",
    "free tier limit",
    "billing not enabled",
    "check your quota",
)


def _is_quota_error(result: "AgyResult") -> bool:
    """Return True when error indicates permanent quota/credits exhaustion."""
    haystack = f"{result.stderr or ''} {result.text or ''}".lower()
    return any(p in haystack for p in _QUOTA_PHRASES)


def _is_retryable_failure(result: "AgyResult") -> bool:
    """Check if the agy result is a failure that should be retried."""
    # Successful execution — no retry needed (even if response text is empty).
    if result.exit_code == 0:
        return False
    # User cancellation (130) or hard timeout (124) — do not retry.
    if result.exit_code in (130, 124):
        return False
    # Quota exhaustion — do not retry.
    if _is_quota_error(result):
        return False
    # Nonzero exit codes due to transient issues (servers busy, overload, etc.) are retryable.
    return True



async def _run_agy_with_retry(
    prompt: str,
    *,
    cs: "ChatState",
    cfg: "Config",
    agy_path: str,
    stop_event: asyncio.Event,
    on_event: object,
    updater: object,
) -> "AgyResult":
    """Run agy, retrying on transient errors and server busy.

    Retry schedule:
    - 3 attempts immediately (0s delay)
    - 7 attempts every 5s (total 10 attempts)
    - Permanent errors (quota reached, user cancel) are not retried.
    """
    attempt = 0

    while True:
        result = await run_agy(
            prompt=prompt,
            chat_dir=cs.chat_dir,
            has_session=cs.has_session,
            model=cs.model or cfg.agy.model,
            mode=cs.mode or cfg.agy.mode,
            agy_path=agy_path,
            timeout=AGY_TIMEOUT_S,
            effort=cs.effort,
            print_timeout=cs.print_timeout or "15m",
            conversation_id=cs.conversation_id if cs.has_session else "",
            on_event=on_event,
            stop_event=stop_event,
        )

        # Success, user cancellation, quota reached, or stop requested
        if stop_event.is_set() or not _is_retryable_failure(result):
            return result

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
                return result  # user hit Stop
            except asyncio.TimeoutError:
                pass
        else:
            if stop_event.is_set():
                return result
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

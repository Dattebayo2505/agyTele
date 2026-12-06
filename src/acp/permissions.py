"""Telegram inline approval buttons for ACP ``session/request_permission``.

When agy asks before a tool call (``ask`` mode, or an action ``auto`` mode
won't take on its own), the turn's status message gets one button per
offered option kind (Allow once / Always allow / Deny) above its Stop button.
Taps arrive as ``perm:<token>:<index>`` callbacks, which the daemon has
already checked against ``telegram.allowed_user_ids``; the token must also
belong to the chat the tap came from. Unanswered requests are auto-denied
after ``agy.permission_timeout``.

Edits don't notify, so on the status-message path a separate notifying copy
of the request (same buttons, replying to the status message) is sent too;
it is edited to the outcome when the request resolves.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.core.strings import t

if TYPE_CHECKING:
    from src.core.daemon import _TelegramLike
    from src.core.turn import StatusUpdater

LOG = logging.getLogger("antigravity_telegram_bridge")

CALLBACK_PREFIX = "perm:"
_BUTTON_KEYS = {
    "allow_once": "btn_perm_allow_once",
    "allow_always": "btn_perm_allow_always",
    "reject_once": "btn_perm_reject",
    "reject_always": "btn_perm_reject",
}
_MAX_ACTION_CHARS = 200


@dataclass
class _Pending:
    chat_id: int
    options: list[dict[str, Any]]
    future: asyncio.Future[str]


_PENDING: dict[str, _Pending] = {}


def pending_count() -> int:
    return len(_PENDING)


def _options(params: dict[str, Any]) -> list[dict[str, Any]]:
    raw = params.get("options")
    if not isinstance(raw, list):
        return []
    return [o for o in raw if isinstance(o, dict) and isinstance(o.get("optionId"), str)]


def describe_action(params: dict[str, Any]) -> str:
    """One-line description of the tool call agy wants to run."""
    call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    title = call.get("title") if isinstance(call.get("title"), str) else ""
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    cmd = raw.get("CommandLine") or raw.get("command")
    detail = cmd.strip().splitlines()[0] if isinstance(cmd, str) and cmd.strip() else ""
    text = title or (call.get("name") if isinstance(call.get("name"), str) else "") or "tool call"
    if detail and detail not in text:
        text = f"{text}: {detail}"
    text = " ".join(text.replace("`", "'").split())
    return text if len(text) <= _MAX_ACTION_CHARS else text[: _MAX_ACTION_CHARS - 1] + "…"


def build_keyboard(token: str, options: list[dict[str, Any]]) -> list[list[dict[str, str]]]:
    """Buttons for allow_once / allow_always and one deny (reject_once preferred)."""
    kinds = [o.get("kind") for o in options]
    deny_kind = "reject_once" if "reject_once" in kinds else "reject_always"
    row: list[dict[str, str]] = []
    for idx, opt in enumerate(options):
        kind = opt.get("kind")
        if kind in ("allow_once", "allow_always") or kind == deny_kind:
            row.append({"text": t(_BUTTON_KEYS[kind]), "callback_data": f"{CALLBACK_PREFIX}{token}:{idx}"})
    if not row:
        # Unknown kinds: fall back to the agent's own labels.
        row = [
            {"text": str(o.get("name") or o.get("optionId"))[:40],
             "callback_data": f"{CALLBACK_PREFIX}{token}:{idx}"}
            for idx, o in enumerate(options)
        ]
    return [row]


def _reject_option(options: list[dict[str, Any]]) -> str | None:
    for kind in ("reject_once", "reject_always"):
        for opt in options:
            if opt.get("kind") == kind:
                return opt["optionId"]
    return None


def _selected(option_id: str) -> dict[str, Any]:
    return {"outcome": {"outcome": "selected", "optionId": option_id}}


async def ask(
    params: dict[str, Any],
    *,
    tg: _TelegramLike,
    chat_id: int,
    updater: StatusUpdater | None,
    timeout_s: float | None,
    message_thread_id: int | None = None,
    agent_label: str = "agy",
) -> dict[str, Any]:
    """Show approval buttons and wait for a tap; returns an ACP permission outcome.

    Cancellation (user /stop, daemon shutdown) propagates; the ACP client then
    answers the agent with outcome ``cancelled``.
    """
    options = _options(params)
    if not options:
        return {"outcome": {"outcome": "cancelled"}}
    token = secrets.token_hex(4)
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _PENDING[token] = _Pending(chat_id=chat_id, options=options, future=future)
    action = describe_action(params)
    text = t("permission_request", action=action, agent=agent_label)
    rows = build_keyboard(token, options)
    own_msg: int | None = None
    notify_msg: int | None = None
    note = ""
    try:
        if updater is not None:
            await updater.set_overlay(token, text, rows)
            try:
                notify_msg = await tg.send_message(
                    chat_id, text, keyboard=rows, message_thread_id=message_thread_id,
                    reply_to_message_id=updater.message_id,
                )
            except Exception as exc:  # noqa: BLE001 - the overlay alone still works
                LOG.warning("cannot send permission notification: %s", type(exc).__name__)
        else:
            try:
                own_msg = await tg.send_message(chat_id, text, keyboard=rows,
                                                message_thread_id=message_thread_id)
            except Exception as exc:  # noqa: BLE001 - no way to ask means deny
                LOG.warning("cannot show permission request: %s", type(exc).__name__)
        try:
            if timeout_s is None:
                option_id = await future
            else:
                option_id = await asyncio.wait_for(asyncio.shield(future), timeout_s)
        except asyncio.TimeoutError:
            LOG.info("permission request timed out chat=%d; denying", chat_id)
            note = t("permission_timed_out", action=action)
            reject = _reject_option(options)
            return _selected(reject) if reject else {"outcome": {"outcome": "cancelled"}}
        kind = next((o.get("kind") for o in options if o["optionId"] == option_id), "")
        allowed = isinstance(kind, str) and kind.startswith("allow")
        note = t("permission_allowed" if allowed else "permission_denied", action=action)
        LOG.info("permission %s chat=%d kind=%s", "granted" if allowed else "denied", chat_id, kind)
        return _selected(option_id)
    finally:
        _PENDING.pop(token, None)
        if not future.done():
            future.cancel()
        if updater is not None:
            with contextlib.suppress(Exception):
                await updater.clear_overlay(token, note)
        if notify_msg:
            try:
                await tg.edit_message_text(chat_id, notify_msg, note or t("permission_cancelled", action=action))
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask the outcome
                LOG.warning("cannot update permission notification: %s", type(exc).__name__)
        if updater is None and own_msg:
            with contextlib.suppress(Exception):
                await tg.edit_message_text(chat_id, own_msg, note or t("permission_cancelled", action=action))


def resolve_callback(data: str, chat_id: int) -> str:
    """Handle a ``perm:<token>:<index>`` tap; returns the toast text."""
    token, _, raw_idx = data[len(CALLBACK_PREFIX):].partition(":")
    pending = _PENDING.get(token)
    if pending is None or pending.chat_id != chat_id or pending.future.done():
        return t("toast_permission_expired")
    if not raw_idx.isdigit() or int(raw_idx) >= len(pending.options):
        return t("toast_unknown_choice")
    option = pending.options[int(raw_idx)]
    pending.future.set_result(option["optionId"])
    kind = option.get("kind")
    allowed = isinstance(kind, str) and kind.startswith("allow")
    return t("toast_permission_allowed" if allowed else "toast_permission_denied")

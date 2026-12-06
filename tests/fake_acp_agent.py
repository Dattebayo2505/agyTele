"""A tiny stand-in for `agy acp`, speaking newline-delimited JSON-RPC 2.0 on stdio.

Message shapes follow real `agy acp` 1.5.25 traffic. Behavior is driven by the
prompt text (first word):

  hello            stream "Hello " + "world", end_turn with usage
  tool             tool_call + tool_call_update, then text
  subagent         a tool call named invoke_subagent
  slow             one chunk, then wait for session/cancel -> stopReason cancelled
  permission       session/request_permission round trip; replies with the outcome
  elicit           unknown agent->client request; replies with the error code it got
  crash            one chunk, then the process exits
  error            session/prompt returns a JSON-RPC error
  settings         reply with the session's current model/mode/thought level
  replay NAME      send the real frames stored under NAME in fixtures/acp_subagent_frames.json

Session ids starting with "missing" can't be resumed or loaded; "loadonly-" ids
can only be loaded (with replayed history). Every received method is appended
to $FAKE_ACP_LOG (one per line) when set.

``--profile claude`` mimics claude-agent-acp 0.115.0 instead: model and effort
are config options (``session/set_model`` is -32601), the default reply is "hi"
plus a rate-limit ``usage_update``, sessions stay listed after ``session/close``
(``session/list`` reports ``updatedAt``, bumped by every prompt), and with
$FAKE_ACP_REMOTE set each session/new and session/resume is followed, 0.3 s
later, by the Remote Control notice, unless a prompt came first (as the real
adapter does). Test-only requests: ``_fake/bump {sessionId}`` (an
outside turn), ``_fake/phone_turn {sessionId}`` (a Remote Control turn served by
this process, streamed to the client with no prompt of its own) and
``_fake/add_session {sessionId, cwd, title, updatedAt}``.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid

MODELS = ["fake-model-high", "fake-model-low", "fake-model-xhigh", "other-model"]
MODES = ["default", "accept-edits", "auto", "plan"]
LEVELS = ["low", "medium", "high", "xhigh"]
CLAUDE = "--profile" in sys.argv and sys.argv[sys.argv.index("--profile") + 1:][:1] == ["claude"]
CLAUDE_MODELS = ["default", "opus", "sonnet", "haiku"]
CLAUDE_MODES = ["default", "acceptEdits", "plan", "auto", "bypassPermissions"]
CLAUDE_LEVELS = ["default", "low", "medium", "high", "xhigh", "max"]
REMOTE_URL = "https://claude.ai/code/session_01FAKEREMOTE000000000000"

_out_lock = threading.Lock()
_sessions: dict[str, dict] = {}
_cancelled: dict[str, threading.Event] = {}
_replies: dict[int, dict] = {}
_reply_events: dict[int, threading.Event] = {}
_next_id = [1000]
_known: dict[str, dict] = {}  # claude profile: sessions on "disk", listed even when closed
_clock = [0]
LOG_PATH = os.environ.get("FAKE_ACP_LOG")
FRAMES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "acp_subagent_frames.json")


def send(obj: dict) -> None:
    with _out_lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def log(method: str) -> None:
    if LOG_PATH:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(method + "\n")


def update(sid: str, upd: dict) -> None:
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": upd}})


def reply(rid, result=None, error=None) -> None:
    msg = {"jsonrpc": "2.0", "id": rid}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    send(msg)


def agent_request(method: str, params: dict, timeout: float = 30.0) -> dict:
    _next_id[0] += 1
    rid = _next_id[0]
    ev = threading.Event()
    _reply_events[rid] = ev
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    ev.wait(timeout)
    return _replies.pop(rid, {"error": {"code": 0, "message": "no reply"}})


def stamp() -> str:
    _clock[0] += 1
    return f"2026-12-05T10:{_clock[0] // 60:02d}:{_clock[0] % 60:02d}.000Z"


def session_state(sid: str, cwd: str) -> dict:
    if CLAUDE:
        st = {"model": "opus", "mode": "bypassPermissions", "thought": "high", "cwd": cwd}
        _sessions[sid] = st
        return st
    st = {"model": "fake-model-high", "mode": "default", "thought": "high", "cwd": cwd}
    _sessions[sid] = st
    return st


def claude_session_result(sid: str) -> dict:
    st = _sessions[sid]
    return {
        "sessionId": sid,
        "modes": {"currentModeId": st["mode"],
                  "availableModes": [{"id": m, "name": m} for m in CLAUDE_MODES]},
        "configOptions": [
            {"id": "model", "name": "Model", "category": "model", "type": "select",
             "currentValue": st["model"],
             "options": [{"value": m, "name": m.capitalize()} for m in CLAUDE_MODELS]},
            {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select",
             "currentValue": st["thought"], "options": [{"value": v, "name": v} for v in CLAUDE_LEVELS]},
            {"id": "mode", "name": "Mode", "category": "mode", "type": "select",
             "currentValue": st["mode"], "options": [{"value": v, "name": v} for v in CLAUDE_MODES]},
        ],
    }


def session_result(sid: str) -> dict:
    if CLAUDE:
        return claude_session_result(sid)
    st = _sessions[sid]
    return {
        "sessionId": sid,
        "models": {"availableModels": [{"modelId": m, "name": m} for m in MODELS],
                   "currentModelId": st["model"]},
        "modes": {"currentModeId": st["mode"],
                  "availableModes": [{"id": m, "name": m} for m in MODES]},
        "configOptions": [
            {"id": "thought_level", "type": "select", "currentValue": st["thought"],
             "options": [{"value": v, "name": v} for v in LEVELS]},
            {"id": "mode", "type": "select", "currentValue": st["mode"],
             "options": [{"value": v, "name": v} for v in MODES]},
        ],
    }


def usage() -> dict:
    return {"inputTokens": 100, "outputTokens": 20, "cachedReadTokens": 50,
            "cachedWriteTokens": 0, "thoughtTokens": 5, "totalTokens": 175}


REMOTE_DELAY_S = 0.3


def remote_notice(sid: str) -> None:
    # Like claude-agent-acp: shortly after session/new or session/resume answers, and only if no
    # prompt arrived in between (the real adapter logs "is busy, so Remote Control does not start").
    if not (CLAUDE and os.environ.get("FAKE_ACP_REMOTE")):
        return
    st = _sessions[sid]
    st["rc_pending"] = True

    def fire() -> None:
        if st.pop("rc_pending", False):
            send_remote_notice(sid)

    threading.Timer(REMOTE_DELAY_S, fire).start()


def send_remote_notice(sid: str) -> None:
    chunk(sid, f"\n\n> **Remote Control connected:** Continue this session from claude.ai/code "
               f"or the Claude mobile app: {REMOTE_URL}\n> Run /remote-control off to disconnect.\n\n")


def chunk(sid: str, text: str) -> None:
    update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})


def handle_prompt(rid, params: dict) -> None:
    sid = params.get("sessionId")
    if sid not in _sessions:
        reply(rid, error={"code": -32002, "message": f"Session not found: {sid}"})
        return
    if _sessions[sid].pop("rc_pending", False):
        log("rc:busy")  # prompted before Remote Control started, so it never will for this open
    blocks = params.get("prompt") or [{}]
    text = (blocks[0].get("text") or "").strip()
    word = text.split()[0] if text else ""
    cancel = _cancelled.setdefault(sid, threading.Event())
    cancel.clear()
    done = {"stopReason": "end_turn", "usage": usage()}
    if CLAUDE:
        if text.startswith("/"):
            log("prompt:" + text)  # slash commands such as /compact, for tests to assert on
        st = _sessions[sid]
        prev = _known.get(sid, {})
        _known[sid] = {"cwd": st["cwd"], "updatedAt": stamp(), "title": prev.get("title") or text[:40]}
    if word == "tool" or word == "subagent":
        name = "invoke_subagent" if word == "subagent" else "run_command"
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": "call_1", "name": name,
                     "args": {"CommandLine": "echo hi"}, "status": "in_progress", "kind": "execute",
                     "title": name, "rawInput": {"CommandLine": "echo hi"}})
        update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": "call_1", "name": name,
                     "status": "completed", "rawOutput": {}})
        chunk(sid, "tool done")
    elif word == "slow":
        chunk(sid, "partial")
        cancel.wait(30)
        done = {"stopReason": "cancelled", "usage": usage()}
    elif word == "permission":
        res = agent_request("session/request_permission", {
            "sessionId": sid,
            "toolCall": {"toolCallId": "call_p", "title": "Write file.txt",
                         "rawInput": {"Path": "file.txt"}},
            "options": [
                {"optionId": "opt-allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "opt-always", "name": "Always", "kind": "allow_always"},
                {"optionId": "opt-reject", "name": "Reject", "kind": "reject_once"},
            ],
        })
        chunk(sid, "permission: " + json.dumps(res.get("result", res.get("error")), sort_keys=True))
    elif word == "elicit":
        res = agent_request("session/elicitation", {"sessionId": sid, "form": {}})
        chunk(sid, f"elicit-error: {res.get('error', {}).get('code')}")
    elif word == "crash":
        chunk(sid, "about to crash")
        time.sleep(0.1)
        os._exit(3)
    elif word == "error":
        reply(rid, error={"code": -32603, "message": "backend exploded"})
        return
    elif word == "replay":
        with open(FRAMES_PATH, encoding="utf-8") as fh:
            frames = json.load(fh)[text.split()[1]]
        for upd in frames:
            update(sid, upd)
    elif word == "settings":
        st = _sessions[sid]
        chunk(sid, f"model={st['model']} mode={st['mode']} thought={st['thought']}")
    elif CLAUDE:
        chunk(sid, "hi")
        update(sid, {"sessionUpdate": "usage_update", "used": 100, "size": 1000000, "_meta": {
            "_claude/rateLimit": {"unifiedWindows": {
                "five_hour": {"utilization": 0.95, "resetsAt": 1796493000},
                "seven_day": {"utilization": 0.72, "resetsAt": 1796706000}}}}})
    else:
        chunk(sid, "Hello ")
        chunk(sid, "world")
    reply(rid, done)


def handle_claude(method: str, rid, params: dict) -> bool:
    """claude-agent-acp behavior for `method`; False when it's shared with agy's."""
    sid = params.get("sessionId", "")
    if method == "session/list":
        cwd = params.get("cwd")
        items = [{"sessionId": k, **v} for k, v in _known.items() if cwd is None or v["cwd"] == cwd]
        reply(rid, {"sessions": items})
    elif method == "session/set_model":
        reply(rid, error={"code": -32601, "message": "Method not found"})
    elif method == "session/set_mode":
        if params.get("modeId") not in CLAUDE_MODES:
            reply(rid, error={"code": -32602, "message": f"Unknown mode: {params.get('modeId')}"})
            return True
        _sessions[sid]["mode"] = params["modeId"]
        reply(rid, {})
    elif method == "session/set_config_option":
        key, allowed = {"model": ("model", CLAUDE_MODELS), "effort": ("thought", CLAUDE_LEVELS)}.get(
            params.get("configId"), ("", []))
        if params.get("value") not in allowed:
            reply(rid, error={"code": -32602, "message": "Invalid value"})
            return True
        _sessions[sid][key] = params["value"]
        reply(rid, {"configOptions": session_result(sid)["configOptions"]})
    elif method == "_fake/bump":
        _known[sid]["updatedAt"] = stamp()
        reply(rid, {})
    elif method == "_fake/phone_turn":
        _known[sid]["updatedAt"] = stamp()
        chunk(sid, "from the phone")
        update(sid, {"sessionUpdate": "usage_update", "used": 1, "size": 200000})
        reply(rid, {})
    elif method == "_fake/add_session":
        _known[sid] = {"cwd": params["cwd"], "title": params.get("title", ""),
                       "updatedAt": params.get("updatedAt") or stamp()}
        reply(rid, {})
    else:
        return False
    return True


def handle(msg: dict) -> None:
    method = msg.get("method")
    rid = msg.get("id")
    params = msg.get("params") or {}
    if method is None:  # a reply to one of our agent->client requests
        _replies[rid] = msg
        ev = _reply_events.pop(rid, None)
        if ev:
            ev.set()
        return
    log(method)
    sid = params.get("sessionId", "")
    if CLAUDE and handle_claude(method, rid, params):
        return
    if method == "initialize":
        reply(rid, {"protocolVersion": 1, "agentCapabilities": {"loadSession": True},
                    "agentInfo": {"name": "Fake ACP", "version": "0.0.1"}, "authMethods": []})
    elif method == "session/new":
        new_sid = str(uuid.uuid4())
        session_state(new_sid, params.get("cwd", ""))
        reply(rid, session_result(new_sid))
        remote_notice(new_sid)
    elif method in ("session/resume", "session/load"):
        if sid.startswith("missing") or (method == "session/resume" and sid.startswith("loadonly-")):
            reply(rid, error={"code": -32603, "message": f"Failed to read session {sid}"})
            return
        session_state(sid, params.get("cwd", ""))
        if method == "session/load":
            update(sid, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "old q"}})
            chunk(sid, "REPLAYED HISTORY")
        reply(rid, session_result(sid))
        if method == "session/resume":
            remote_notice(sid)
    elif method == "session/list":
        items = [{"sessionId": k, "cwd": v["cwd"], "updatedAt": f"2026-12-05T00:00:{i:02d}Z"}
                 for i, (k, v) in enumerate(_sessions.items()) if v["cwd"] == params.get("cwd")]
        reply(rid, {"sessions": items})
    elif method == "session/set_model":
        model = params.get("modelId")
        if model not in MODELS:
            reply(rid, error={"code": -32602, "message": f"Unknown model ID: {model}"})
            return
        _sessions[sid]["model"] = model
        _sessions[sid]["thought"] = model.rsplit("-", 1)[-1] if model.startswith("fake") else "high"
        reply(rid, {})
    elif method == "session/set_mode":
        if params.get("modeId") not in MODES:
            reply(rid, error={"code": -32602, "message": f"Unknown mode: {params.get('modeId')}"})
            return
        _sessions[sid]["mode"] = params["modeId"]
        update(sid, {"sessionUpdate": "current_mode_update", "currentModeId": params["modeId"]})
        reply(rid, {})
    elif method == "session/set_config_option":
        if params.get("value") not in LEVELS:
            reply(rid, error={"code": -32602, "message": "Thinking level not offered"})
            return
        _sessions[sid]["thought"] = params["value"]
        reply(rid, {"configOptions": session_result(sid)["configOptions"]})
    elif method == "session/close":
        _sessions.pop(sid, None)
        reply(rid, {})
    elif method == "session/cancel":
        _cancelled.setdefault(sid, threading.Event()).set()
    elif method == "session/prompt":
        threading.Thread(target=handle_prompt, args=(rid, params), daemon=True).start()
    elif rid is not None:
        reply(rid, error={"code": -32601, "message": f"unknown method {method}"})


def main() -> None:
    if os.environ.get("FAKE_ACP_FAIL_INIT"):
        sys.exit(5)
    for raw in sys.stdin:
        raw = raw.strip()
        if raw:
            handle(json.loads(raw))


if __name__ == "__main__":
    main()

"""Validate the working conversation before saving it or resuming it.

Keep protocol labels intact while removing credentials. A session can
switch between native and delegated models without replaying tool calls.
Version one is also the format used by older standalone snapshots.
"""

import json

from .diagnostics import redact
from .tools import unpack_call


def snapshot_message(message, secrets):
    """Redact data, keeping protocol labels such as user and function intact."""
    if not isinstance(message, dict) or "content" not in message:
        raise ValueError("Invalid conversation message.")
    saved = message.copy()
    content = message["content"]
    if isinstance(content, list):
        # Native tool calls may carry text parts instead of one string.
        if not all(isinstance(part, dict) and part.get("type") == "text"
                   and isinstance(part.get("text"), str) for part in content):
            raise ValueError("Unsupported message content in session.")
        content = "".join(part["text"] for part in content)
    saved["content"] = redact(content, secrets)
    if "tool_call_id" in message:
        saved["tool_call_id"] = redact(message["tool_call_id"], secrets)
    if "tool_calls" in message:
        if not isinstance(message["tool_calls"], list):
            raise ValueError("Invalid tool calls in session.")
        saved["tool_calls"] = []
        for call in message["tool_calls"]:
            unpack_call(call)
            saved["tool_calls"].append({**redact(call, secrets), "type": "function"})
    return saved


def encode_snapshot(history):
    if not valid_history(history):
        raise ValueError("Invalid conversation history.")
    data = {"version": 1, "messages": history}
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")


def valid_history(history):
    """Check message order and require one result per native call.

    Duplicate call IDs occur in provider responses. A list of pending IDs
    lets each result satisfy exactly one call even when the IDs coincide.
    """
    if not isinstance(history, list) or not history:
        return False
    pending = []  # Each call needs a result even when the provider reuses an ID.
    for message in history:
        if not isinstance(message, dict):
            return False
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            if message.keys() != {"role", "content", "tool_call_id"}:
                return False
            call_id = message.get("tool_call_id")
            if not isinstance(content, str) or call_id not in pending:
                return False
            pending.remove(call_id)
        elif pending:
            return False
        elif role == "assistant" and "tool_calls" in message:
            if message.keys() != {"role", "content", "tool_calls"}:
                return False
            calls = message["tool_calls"]
            if not isinstance(calls, list) or not calls or not isinstance(content, (str, type(None))):
                return False
            try:
                pending = [unpack_call(call)[0] for call in calls]
            except RuntimeError:
                return False
        elif role not in ("user", "assistant") or not isinstance(content, str):
            return False
        elif message.keys() != {"role", "content"}:
            if role != "user" or message.get("name") != "tool_result" or len(message) != 3:
                return False
    return not pending and history[-1]["role"] == "assistant"


def text_history(history):
    """Render validated native rounds for a primary model that only accepts text."""
    messages = []
    pending = {}
    for message in history:
        if message.get("tool_calls"):
            lines = [message["content"]] if message["content"] else []
            for call in message["tool_calls"]:
                call_id, name, arguments = unpack_call(call)
                pending.setdefault(call_id, []).append(name)
                lines.append(f"Called {name} {arguments}")
            messages.append({"role": "assistant", "content": "\n".join(lines)})
        elif message["role"] == "tool":
            name = pending[message["tool_call_id"]].pop(0)
            messages.append({"role": "user", "name": "tool_result",
                             "content": f"Tool result for {name}:\n{message['content']}"})
        else:
            messages.append(message)
    return messages


def read_snapshot(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if type(data["version"]) is int and data["version"] == 1:
            # Check round-trip safety. JSON escapes can hide invalid UTF-8.
            encode_snapshot(data["messages"])
            return data["messages"]
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ValueError("Invalid or unsupported saved session.")

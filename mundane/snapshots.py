"""Validate the working conversation before saving it or resuming it.

Keep protocol labels intact while removing credentials. A session can
switch between native and delegated models without replaying tool calls.
Version one is also the format used by older standalone snapshots.
"""

import json
from collections import Counter, defaultdict, deque

from .diagnostics import redact
from .message_times import TimedMessage, timestamp, valid_timestamp
from .tools import message_text, unpack_call


def snapshot_message(message, secrets):
    """Redact data, keeping protocol labels such as user and function intact."""
    if not isinstance(message, dict) or "content" not in message:
        raise ValueError("Invalid conversation message.")
    saved = message.copy()
    saved["content"] = redact(message_text(message["content"]), secrets, session=True)
    if "tool_call_id" in message:
        saved["tool_call_id"] = redact(message["tool_call_id"], secrets, session=True)
    if "tool_calls" in message:
        if not isinstance(message["tool_calls"], list):
            raise ValueError("Invalid tool calls in session.")
        saved["tool_calls"] = []
        for call in message["tool_calls"]:
            call_id, name, arguments = unpack_call(call)
            saved["tool_calls"].append({
                "id": redact(call_id, secrets, session=True), "type": "function",
                "function": redact({"name": name, "arguments": arguments}, secrets, session=True),
            })
    return saved


def encode_snapshot(history):
    if not valid_history(history):
        raise ValueError("Invalid conversation history.")
    data = {"version": 1, "messages": history}
    times = [timestamp(message) for message in history]
    if any(t is not None for t in times):
        data["timestamps"] = times
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")


def delegated_request(history, index):
    """A delegated instruction looks like an answer until its named result follows."""
    following = history[index + 1] if index + 1 < len(history) else None
    return isinstance(following, dict) and following.get("name") == "tool_result"


def valid_history(history):
    """Check message order and require one result per native call.

    Duplicate call IDs occur in provider responses. Count them so each
    result satisfies exactly one call even when results arrive out of order.
    """
    if not isinstance(history, list) or not history:
        return False
    pending = Counter()
    in_turn = False
    for index, message in enumerate(history):
        if not isinstance(message, dict):
            return False
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            if message.keys() != {"role", "content", "tool_call_id"}:
                return False
            call_id = message.get("tool_call_id")
            if not isinstance(content, str) or not isinstance(call_id, str) or not pending[call_id]:
                return False
            pending[call_id] -= 1
            if not pending[call_id]:
                del pending[call_id]
        elif pending:
            return False
        elif role == "assistant" and "tool_calls" in message:
            if message.keys() != {"role", "content", "tool_calls"}:
                return False
            calls = message["tool_calls"]
            if not isinstance(calls, list) or not calls or not isinstance(content, (str, type(None))):
                return False
            try:
                pending.update(unpack_call(call)[0] for call in calls)
            except RuntimeError:
                return False
        elif role not in ("user", "assistant") or not isinstance(content, str):
            return False
        elif message.keys() != {"role", "content"}:
            if role != "user" or message.get("name") not in ("tool_result", "steer") or len(message) != 3:
                return False
            if message["name"] == "steer" and not in_turn:
                return False
        elif role == "user":
            in_turn = True
        elif not delegated_request(history, index):
            in_turn = False
    return not pending and history[-1]["role"] == "assistant"


def text_history(history):
    """Render validated native rounds for a primary model that only accepts text."""
    messages = []
    for message in history:
        if message.get("tool_calls"):
            pending = defaultdict(deque)
            lines = [message["content"]] if message["content"] else []
            for call in message["tool_calls"]:
                call_id, name, arguments = unpack_call(call)
                pending[call_id].append(name)
                lines.append(f"Called {name} {arguments}")
            messages.append({"role": "assistant", "content": "\n".join(lines)})
        elif message["role"] == "tool":
            name = pending[message["tool_call_id"]].popleft()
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
            messages = data["messages"]
            encode_snapshot(messages)
            if "timestamps" in data:
                times = data["timestamps"]
                if (not isinstance(times, list) or len(times) != len(messages)
                        or not all(valid_timestamp(t) for t in times)):
                    raise ValueError("Invalid saved message timestamps.")
                messages = [TimedMessage(m, t) if t is not None else m for m, t in zip(messages, times)]
            return messages
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ValueError("Invalid or unsupported saved session.")

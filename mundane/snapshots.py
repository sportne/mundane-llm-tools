"""Validate the working conversation before saving it or resuming it.

Keep protocol labels intact while removing credentials. A session can
switch between native and delegated models without replaying tool calls.
Version one is also the format used by older standalone snapshots.
"""

import json
import re
from collections import Counter, defaultdict, deque

from .diagnostics import redact
from .message_times import CompactionSummary, TimedMessage, reply_model, timestamp, valid_timestamp
from .tools import message_text, unpack_call


def reader_arguments(raw, secrets, fields):
    """Mask data inside JSON without corrupting escapes or known argument labels."""
    if not secrets:
        return raw
    try:
        values = json.loads(raw)
    except (ValueError, RecursionError):
        # Rejected calls can contain malformed arguments.
        return redact(raw, secrets, session=True)

    def clean(value, labels=()):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()
                    if k in labels or redact(k, secrets, session=True) == k}
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, str):
            return redact(value, secrets, session=True)
        literal = json.dumps(value)
        return value if redact(literal, secrets, session=True) == literal else "[redacted]"

    masked = clean(values, fields)
    if masked == values and redact(raw, secrets, session=True) == raw:
        return raw
    return json.dumps(masked)


def message_content(message, secrets, reader_fields):
    """Keep translated reader labels and one-line JSON requests recognizable."""
    text = message_text(message.get("content"))
    if not text or not secrets:
        return text
    if reader_fields and message.get("name") == "tool_result":
        header, sep, body = text.partition("\n")
        if any(header == f"Tool result for {name}:" for name in reader_fields):
            return header + sep + redact(body, secrets, session=True)
    if reader_fields and message.get("role") == "assistant" and "request" in text.lower():
        lines = []
        for line in text.split("\n"):
            match = re.fullmatch(r"([ \t]*REQUEST[ \t]*:[ \t]*(\w+)[ \t]*)(.*)", line, re.I)
            if match and match[2] in reader_fields:
                lines.append(match[1] + reader_arguments(match[3], secrets, reader_fields[match[2]]))
            else:
                lines.append(redact(line, secrets, session=True))
        return "\n".join(lines)
    return redact(text, secrets, session=True)


def snapshot_message(message, secrets, *, reader_fields=None):
    """Redact data, keeping protocol labels such as user and function intact."""
    if not isinstance(message, dict) or "content" not in message:
        raise ValueError("Invalid conversation message.")
    saved = message.copy()
    if reply_model(saved):
        saved.reply_model = redact(saved.reply_model, secrets)
    saved["content"] = message_content(message, secrets, reader_fields)
    if "tool_call_id" in message:
        saved["tool_call_id"] = redact(message["tool_call_id"], secrets, session=True)
    if "tool_calls" in message:
        if not isinstance(message["tool_calls"], list):
            raise ValueError("Invalid tool calls in session.")
        saved["tool_calls"] = []
        for call in message["tool_calls"]:
            call_id, name, arguments = unpack_call(call)
            if reader_fields is None:
                arguments = redact(arguments, secrets, session=True)
            else:
                arguments = reader_arguments(arguments, secrets, reader_fields.get(name, ()))
            if not reader_fields or name not in reader_fields:
                name = redact(name, secrets, session=True)
            saved["tool_calls"].append({
                "id": redact(call_id, secrets, session=True), "type": "function",
                "function": {"name": name, "arguments": arguments},
            })
    return saved


def encode_snapshot(history, *, pending_only=False):
    if not (pending_only and history == []) and not valid_history(history):
        raise ValueError("Invalid conversation history.")
    # Even an empty list distinguishes ordinary replies quoting the heading
    # from older snapshots that lack provenance entirely.
    summaries = [i for i, message in enumerate(history) if isinstance(message, CompactionSummary)]
    data = {"version": 1, "messages": history, "summaries": summaries}
    times = [timestamp(message) for message in history]
    if any(t is not None for t in times):
        data["timestamps"] = times
    models = [reply_model(message) for message in history]
    if any(models):
        data["reply_models"] = models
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


def legacy_summary(message):
    # A credential may have replaced part or all of the heading on save.
    text = message["content"]
    prefix, redacted, _ = text.partition("[redacted]")
    heading = CompactionSummary.heading
    return text.startswith(heading) or (bool(redacted) and heading.startswith(prefix))


def restore_reply_metadata(data, messages):
    answers = {i for i, m in enumerate(messages) if m["role"] == "assistant"
               and not m.get("tool_calls") and not delegated_request(messages, i)}
    if "summaries" in data:
        indices = data["summaries"]
        if (not isinstance(indices, list) or any(type(i) is not int or i not in answers for i in indices)
                or len(set(indices)) != len(indices)):
            raise ValueError("Invalid saved summary indices.")
    else:
        indices = [i for i in answers if legacy_summary(messages[i])]
    for i in indices:
        messages[i] = CompactionSummary(messages[i], timestamp(messages[i]))
    if "reply_models" in data:
        models = data["reply_models"]
        if not isinstance(models, list) or len(models) != len(messages):
            raise ValueError("Invalid saved reply models.")
        answers.difference_update(indices)
        for i, model in enumerate(models):
            if model is None:
                continue
            if i not in answers or not isinstance(model, str) or not model.isprintable():
                raise ValueError("Invalid saved reply model.")
            messages[i] = TimedMessage(messages[i], timestamp(messages[i]), reply_model=model)


def read_snapshot(path, *, pending_only=False):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if type(data["version"]) is int and data["version"] == 1:
            # Check round-trip safety. JSON escapes can hide invalid UTF-8.
            messages = data["messages"]
            encode_snapshot(messages, pending_only=pending_only)
            if "timestamps" in data:
                times = data["timestamps"]
                if (not isinstance(times, list) or len(times) != len(messages)
                        or not all(valid_timestamp(t) for t in times)):
                    raise ValueError("Invalid saved message timestamps.")
                messages = [TimedMessage(m, t) if t is not None else m for m, t in zip(messages, times)]
            restore_reply_metadata(data, messages)
            return messages
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ValueError("Invalid or unsupported saved session.")

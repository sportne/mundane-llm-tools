"""Save and restore explicit chat snapshots beside the resolved configuration.

A snapshot keeps messages and tool results so a later chat can continue
without replaying actions. The current system prompt and permissions stay
in force. The model suggests a short label, while the CLI validates the
history, chooses the filename and creates a new plaintext file.
"""

import json
import os
import re
from datetime import datetime

from .diagnostics import redact
from .prompts import SESSION_NAME
from .terminal import progress
from .tools import unpack_call


NAME = re.compile(r"[a-z0-9-]{1,19}-(\d{8}-\d{6})(?:-\d+)?", re.ASCII)


def suggest_name(client, history):
    excerpts = []
    for message in reversed(history):
        if message["role"] == "tool" or message.get("name") or message.get("tool_calls"):
            continue
        excerpts.append(message["content"][:300])
        if len(excerpts) == 4:
            break
    prompt = [{"role": "system", "content": SESSION_NAME},
              {"role": "user", "content": "\n".join(reversed(excerpts))}]
    try:
        # Reasoning models can spend the first 128 tokens before emitting a name.
        reply = client.complete(prompt, [], max_tokens=512)
    except (RuntimeError, ValueError, OSError):
        progress("Could not suggest a name. Using session.")
        return "session"
    name = redact(reply.get("content"), client.diagnostics.secrets)
    if not isinstance(name, str) or reply.get("tool_calls") or "[redacted]" in name:
        return "session"
    prefix = re.sub("[^a-z0-9]+", "-", name.lower()).strip("-")
    return prefix[:19].rstrip("-") or "session"


def check_directory(directory):
    if directory.resolve(strict=True) != directory or not directory.is_dir():
        raise ValueError("Expected a regular session directory.")


def saved_names(directory):
    if not directory.exists():
        return []
    check_directory(directory)
    names = [p.stem for p in directory.glob("*.json")
             if NAME.fullmatch(p.stem) and p.is_file() and not p.is_symlink()]
    return sorted(names, key=lambda name: NAME.fullmatch(name)[1], reverse=True)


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


def prepare_directory(directory):
    directory.mkdir(mode=0o700, exist_ok=True)
    check_directory(directory)
    # A project-local config can put the session folder in a Git worktree.
    try:
        with (directory / ".gitignore").open("x", encoding="utf-8") as ignore:
            ignore.write("*\n")
    except FileExistsError:
        pass


def save(directory, client, messages):
    history = [snapshot_message(m, client.diagnostics.secrets) for m in messages[1:]]
    data = encode_snapshot(history)
    prepare_directory(directory)
    progress("Saving plaintext history including tool results. Asking for a name...")
    prefix = suggest_name(client, history)
    stem = f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}"
    check_directory(directory)
    for number in range(100):
        name = stem if not number else f"{stem}-{number}"
        path = directory / (name + ".json")
        try:
            file = open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600))
        except FileExistsError:
            continue
        try:
            with file:
                file.write(data)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return name
    raise FileExistsError("Could not create a unique session filename.")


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


def load(directory, name):
    if not NAME.fullmatch(name):
        raise ValueError("Use /load with a saved session name.")
    check_directory(directory)
    path = directory / (name + ".json")
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Expected a regular session file.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["version"] == 1:
            # Check round-trip safety. JSON escapes can hide invalid UTF-8.
            encode_snapshot(data["messages"])
            return data["messages"]
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ValueError("Invalid or unsupported saved session.")

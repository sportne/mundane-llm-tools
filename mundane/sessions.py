"""Explicit chat snapshots. Only the CLI chooses paths or restores history."""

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
    excerpts = [m["content"][:300] for m in history
                if m["role"] != "tool" and not m.get("name") and m.get("content")]
    prompt = [{"role": "system", "content": SESSION_NAME},
              {"role": "user", "content": "\n".join(excerpts[-4:])}]
    try:
        reply = client.complete(prompt, [], max_tokens=128)
    except (RuntimeError, ValueError, OSError):
        progress("Could not suggest a name. Using session.")
        return "session"
    name = redact(reply.get("content"), client.diagnostics.secrets)
    if not isinstance(name, str) or reply.get("tool_calls") or "[redacted]" in name:
        return "session"
    return re.sub("[^a-z0-9]+", "-", name.lower()).strip("-")[:19].rstrip("-") or "session"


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


def save(directory, client, messages):
    directory.mkdir(mode=0o700, exist_ok=True)
    check_directory(directory)
    # A project-local config can put the session folder in a Git worktree.
    try:
        with (directory / ".gitignore").open("x", encoding="utf-8") as ignore:
            ignore.write("*\n")
    except FileExistsError:
        pass
    history = redact(messages[1:], client.diagnostics.secrets)
    progress("Saving plaintext history including tool results. Asking for a name...")
    prefix = suggest_name(client, history)
    stem = f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}"
    data = json.dumps({"version": 1, "messages": history}, indent=2)
    check_directory(directory)
    for number in range(100):
        name = stem if not number else f"{stem}-{number}"
        path = directory / (name + ".json")
        try:
            file = open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600))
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


def valid_history(history):
    if not isinstance(history, list) or not history:
        return False
    pending = set()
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
            pending = {unpack_call(call)[0] for call in calls}
        elif role not in ("user", "assistant") or not isinstance(content, str):
            return False
        elif message.keys() != {"role", "content"}:
            if role != "user" or message.get("name") != "tool_result" or len(message) != 3:
                return False
    return not pending and history[-1]["role"] == "assistant"


def load(directory, name):
    if not NAME.fullmatch(name):
        raise ValueError("Use /load with a saved session name.")
    check_directory(directory)
    path = directory / (name + ".json")
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Expected a regular session file.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["version"] == 1 and valid_history(data["messages"]):
            return data["messages"]
    except (KeyError, TypeError, ValueError, RuntimeError):
        pass
    raise ValueError("Invalid or unsupported saved session.")

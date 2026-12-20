"""Keep the original exchanges from one interactive chat across compaction.

Capture each round while the agent still has the full tool output. Stage
the current turn in memory until its answer is displayed, so a cancelled
turn does not become searchable. Read only the bytes committed by the
active session. An interrupted save may leave an uncommitted tail, which
the next successful append replaces.
"""

import json
import os

from .diagnostics import redact
from .session_store import check_file


class History:
    def __init__(self, credentials):
        self.credentials = credentials
        self.attach(None)

    def attach(self, path, boundary=0, count=0):
        self.path = path
        self.boundary = boundary
        self.count = count
        self.pending = []

    def begin(self, question, turn):
        self.turn = turn
        self.pending.clear()
        self.record("user", question)

    def record(self, role, content, **details):
        self.pending.append({
            "id": self.count + len(self.pending) + 1,
            "turn": self.turn,
            "role": role,
            "content": redact(content, self.credentials),
            **redact(details, self.credentials),
        })

    def record_round(self, content, completed):
        """Record only executed calls and visible text, in the order they ran."""
        if isinstance(content, list):
            content = "".join(part["text"] for part in content
                              if isinstance(part, dict) and part.get("type") == "text"
                              and isinstance(part.get("text"), str))
        actions = [{"id": call_id, "name": name, "arguments": arguments}
                   for call_id, name, arguments, _ in completed]
        self.record("assistant", content if isinstance(content, str) else "", calls=actions)
        for call_id, name, _, result in completed:
            if name != "search_history":
                self.record("tool", result, name=name, tool_call_id=call_id)

    def append(self, path, answer):
        """Stage bytes on disk. Only publishing the context commits them."""
        self.record("assistant", answer)
        try:
            check_file(path)
            file = path.open("r+b")
        except FileNotFoundError:
            if self.boundary:
                raise
            file = open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600))
        with file:
            if file.seek(0, os.SEEK_END) < self.boundary:
                raise ValueError("Truncated session history.")
            file.seek(self.boundary)
            file.truncate()
            for entry in self.pending:
                line = json.dumps(entry, ensure_ascii=False) + "\n"
                file.write(line.encode("utf-8"))
            return file.tell(), self.count + len(self.pending)

    def searchable(self):
        if self.boundary:
            yield from entries(self.path, self.boundary)
        # A long turn can compact before its final answer. Leave the current
        # question and search requests out so a query cannot match itself.
        for entry in self.pending:
            if entry["role"] == "tool":
                yield entry


def entries(path, boundary):
    check_file(path)
    with path.open("rb") as file:
        while file.tell() < boundary:
            line = file.readline()
            if not line.endswith(b"\n") or file.tell() > boundary:
                raise ValueError("Incomplete session history.")
            try:
                entry = json.loads(line.decode("utf-8"))
                if b"\\u" in line:
                    # Escaped surrogates can decode to text that cannot be sent.
                    json.dumps(entry, ensure_ascii=False).encode("utf-8")
                if (entry["role"] in ("user", "assistant", "tool")
                        and isinstance(entry["content"], str)
                        and isinstance(entry.get("name", ""), str)
                        and isinstance(entry["id"], int) and isinstance(entry["turn"], int)
                        and all(isinstance(c["name"], str) and isinstance(c["arguments"], str)
                                for c in entry.get("calls", []))):
                    yield entry
                    continue
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
            raise ValueError("Invalid session history.")


def validate_log(path, info):
    count = 0
    for entry in entries(path, info.boundary):
        count += 1
        if entry["id"] != count or not 1 <= entry["turn"] <= info.turns:
            raise ValueError("Invalid session history numbering.")
    if count != info.count:
        raise ValueError("Invalid session history length.")

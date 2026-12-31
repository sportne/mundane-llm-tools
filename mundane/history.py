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
from .message_times import valid_timestamp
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
        self.finished = False

    def begin(self, question, turn, *, timestamp=None):
        self.turn = turn
        self.pending.clear()
        self.finished = False
        self.record("user", question, timestamp=timestamp)

    def revise_question(self, question):
        """Keep this turn's original timestamp and all completed tool rounds."""
        self.pending[0]["content"] = redact(question, self.credentials, session=True)

    def record(self, role, content, **details):
        self.pending.append({
            "id": self.count + len(self.pending) + 1,
            "turn": self.turn,
            "role": role,
            "content": redact(content, self.credentials, session=True),
            **redact(details, self.credentials, session=True),
        })

    def record_round(self, content, completed):
        """Record only executed calls and visible text, in the order they ran."""
        actions = [{"id": call_id, "name": name, "arguments": arguments}
                   for call_id, name, arguments, _ in completed]
        self.record("assistant", content or "", calls=actions)
        for call_id, name, _, result in completed:
            if name != "search_history":
                self.record("tool", result, name=name, tool_call_id=call_id)

    def finish(self, answer, *, timestamp=None):
        """Keep the completed turn available if autosave needs a manual retry."""
        self.record("assistant", answer, timestamp=timestamp)
        self.finished = True

    def append(self, path):
        """Stage bytes on disk. Only publishing the context commits them."""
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
                        and valid_timestamp(entry.get("timestamp"))
                        and isinstance(entry.get("name", ""), str)
                        and type(entry["id"]) is int and type(entry["turn"]) is int
                        and isinstance(entry.get("calls", []), list)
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

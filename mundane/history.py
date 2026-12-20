"""Keep the original exchanges from one interactive chat across compaction.

Capture each round while the agent still has the full tool output. Stage
the current turn in memory until its answer is displayed, so a cancelled
turn does not become searchable. Only the current open file is ever read.
Named snapshots are independent and remain the only way to resume a chat.
"""

import json
import os
import re
import secrets
import stat
import time

from .diagnostics import redact
from .sessions import check_directory, prepare_directory
from .terminal import progress


LOG_NAME = re.compile(r"chat-[0-9a-f]{32}\.jsonl")


def remove_expired(directory, days):
    """An old log may still be open in another chat. Retry it at next startup."""
    cutoff = int(time.time()) - days * 86400
    for path in directory.iterdir():
        if not LOG_NAME.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError as error:
            progress(f"Could not clean up history log {path.name}: {error}")


class History:
    def __init__(self, access, credentials):
        prepare_directory(access.session_dir)
        self.directory = access.session_dir / "sessions"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        check_directory(self.directory)
        remove_expired(self.directory, access.history_days)
        self.credentials = credentials
        self.file = None
        self.pending = []
        self.turn = 0
        self.count = 0

    def reset(self):
        if self.file is not None:
            self.file.close()
            self.file = None
        self.pending.clear()
        self.turn = self.count = 0

    def begin(self, question):
        self.pending.clear()
        self.record("user", question)

    def record(self, role, content, **details):
        self.pending.append({
            "id": self.count + len(self.pending) + 1,
            "turn": self.turn + 1,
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

    def commit(self, answer):
        self.record("assistant", answer)
        if self.file is None:
            check_directory(self.directory)
            path = self.directory / f"chat-{secrets.token_hex(16)}.jsonl"
            self.file = open(path, "x+b", opener=lambda p, flags: os.open(p, flags, 0o600))
        start = self.file.seek(0, os.SEEK_END)
        try:
            for entry in self.pending:
                line = json.dumps(entry, ensure_ascii=False) + "\n"
                self.file.write(line.encode("utf-8"))
            self.file.flush()
        except BaseException:
            self.file.truncate(start)
            raise
        self.turn += 1
        self.count += len(self.pending)
        self.pending.clear()

    def searchable(self):
        if self.file is not None:
            self.file.seek(0)
            for line in self.file:
                yield json.loads(line)
        # A long turn can compact before its final answer. Leave the current
        # question and search requests out so a query cannot match itself.
        for entry in self.pending:
            if entry["role"] == "tool":
                yield entry

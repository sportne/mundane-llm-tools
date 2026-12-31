"""Search this chat's earlier evidence without exposing filesystem access.

Return small excerpts directly to the primary model. The application owns
the log handle, so callers can neither select another session nor use this
tool to read arbitrary paths. A hit describes the past, not current state.
"""

import re
from dataclasses import dataclass

from ..interaction import check_cancelled
from . import Tool, page_lines, source_lines


@dataclass
class Search:
    query: str
    start: int = 1
    role: str = ""


def searchable_lines(entry):
    calls = entry.get("calls", [])
    # A delegated request can repeat a search guess in prose. Neither the
    # guess nor its arguments should become evidence on a later search.
    lines = []
    if not any(call["name"] == "search_history" for call in calls):
        # Preserve the LF boundaries and line numbers emitted by read_file.
        lines = source_lines(entry["content"])
    for call in calls:
        if call["name"] != "search_history":
            lines.append(f"{call['name']} {call['arguments']}")
    return lines


def excerpt(line, at, numbered):
    """Show the match and keep a file's line number even if its start is clipped."""
    left = max(0, at - 200)
    text = line[left:left + 600]
    if left:
        number, separator, _ = line.partition(": ")
        prefix = number + separator if numbered and number.isdecimal() else ""
        text = prefix + "…" + text
    if left + 600 < len(line):
        text += "…"
    return text


class SearchHistory(Tool):
    name = "search_history"
    description = ("Recover a missing detail from this chat, including before compaction. "
                   "Case-insensitive literal text. Optional role: user, assistant or tool. "
                   "Start at match 1. Verify current files separately.")
    input_model = Search

    def __init__(self, history):
        self.history = history

    def execute(self, access, args):
        if not args.query.strip() or "\n" in args.query or "\r" in args.query:
            raise ValueError("Use a nonempty, single-line history query.")
        if args.role not in ("", "user", "assistant", "tool"):
            raise ValueError("Use role user, assistant or tool, or omit it.")
        # Escaping keeps the query literal. Match offsets refer to the original
        # Unicode string, whose length can change when case-folded.
        pattern = re.compile(re.escape(args.query), re.IGNORECASE)
        matches = self.matches(pattern, args.role)
        return ("Historical evidence only. Verify current state separately.\n"
                + page_lines(matches, args.start, limit=3000))

    def matches(self, pattern, role):
        for entry in self.history.searchable():
            check_cancelled()
            if role and role != entry["role"]:
                continue
            label = f"Turn {entry['turn']}, message {entry['id']} ({entry['role']})"
            if "name" in entry:
                label += " " + entry["name"][:100]
            lines = searchable_lines(entry)
            numbered = entry.get("name") == "read_file" and lines and lines[0].startswith("working tree:")
            for i, line in enumerate(lines):
                match = pattern.search(line)
                if not match:
                    continue
                source = lines[0][:600] + "\n" if numbered and i else ""
                before = lines[i - 1][-200:] + "\n" if i and not (numbered and i == 1) else ""
                after = "\n" + lines[i + 1][:200] if i + 1 < len(lines) else ""
                text = excerpt(line, match.start(), numbered)
                yield f"{label}\n{source}{before}{text}{after}"

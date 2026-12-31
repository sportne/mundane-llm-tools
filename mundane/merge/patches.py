"""Bounded recognition of pasted diffs. Preserve all unrecognized input as evidence."""

import re

from ..access import relative_path
from ..interaction import check_cancelled


UNIFIED = re.compile(r"@@ -(\d{1,9})(?:,(\d{1,9}))? \+(\d{1,9})(?:,(\d{1,9}))? @@.*")
NORMAL = re.compile(r"(\d{1,9})(?:,(\d{1,9}))?([acd])(\d{1,9})(?:,(\d{1,9}))?")
OLD = re.compile(r"\*\*\* (\d{1,9})(?:,(\d{1,9}))? \*{4}")
NEW = re.compile(r"--- (\d{1,9})(?:,(\d{1,9}))? ----")
EOF = "\\ No newline at end of file"
GIT_HEADERS = ("diff --git ", "diff --cc ", "diff --combined ")


def require(ok):
    if not ok:
        raise ValueError("Incomplete or malformed diff. Check the ranges, line prefixes and final newlines.")


class Reader:
    def __init__(self, text):
        # Normalize transport CRLF only if the whole patch uses it. Git may
        # otherwise include a real CR at the end of a hunk's payload lines.
        if "\n" not in text.replace("\r\n", ""):
            text = text.replace("\r\n", "\n")
        parts = text.split("\n")
        self.lines = [part + "\n" for part in parts[:-1]]
        if parts[-1]:
            self.lines.append(parts[-1])
        self.index = 0

    def peek(self, n=0):
        pos = self.index + n
        return self.lines[pos].removesuffix("\n") if pos < len(self.lines) else ""

    def take(self):
        require(self.index < len(self.lines))
        if self.index % 1024 == 0:
            check_cancelled()
        self.index += 1
        return self.lines[self.index - 1]

    def payload(self, prefixes):
        line = self.take()
        require(line.startswith(prefixes))
        if self.peek() == EOF:
            self.take()
            line = line.removesuffix("\n")
        return line

    def unified(self):
        match = UNIFIED.fullmatch(self.peek())
        require(match)
        self.take()
        left, old_count, right, new_count = match.groups()
        old_count, new_count = int(old_count or 1), int(new_count or 1)
        require((int(left) or not old_count) and (int(right) or not new_count))
        old, new = [], []
        while len(old) < old_count or len(new) < new_count:
            line = self.payload((" ", "-", "+"))
            if line[0] != "+":
                old.append(line[1:])
            if line[0] != "-":
                new.append(line[1:])
        require(len(old) == old_count and len(new) == new_count)
        return old, new

    def normal(self):
        left, last, op, right, end = NORMAL.fullmatch(self.peek()).groups()
        self.take()
        require(not (op == "a" and last or op == "d" and end))
        n = 0 if op == "a" else int(last or left) - int(left) + 1
        m = 0 if op == "d" else int(end or right) - int(right) + 1
        require((op == "a" or n > 0 and int(left)) and (op == "d" or m > 0 and int(right)))
        old = [self.payload("< ")[2:] for _ in range(n)]
        if op == "c":
            require(self.take() == "---\n")
        return old, [self.payload("> ")[2:] for _ in range(m)]

    def context_side(self, pattern, prefixes):
        match = pattern.fullmatch(self.peek())
        require(match)
        self.take()
        first, last = match.groups()
        count = int(last or first) - int(first) + 1
        require(count > 0)
        if not self.peek().startswith(prefixes):
            return count, []
        return count, [self.payload(prefixes) for _ in range(count)]

    def context(self):
        self.take()  # ***************
        n, old = self.context_side(OLD, ("  ", "- ", "! "))
        m, new = self.context_side(NEW, ("  ", "+ ", "! "))
        # A pure addition/deletion can omit the unchanged side entirely.
        left = [s for s in old if s.startswith("  ")]
        right = [s for s in new if s.startswith("  ")]
        if old and new:
            require(left == right)
        if not old:
            require(len(right) == n or not right and n == 1)
            old = right
        if not new:
            require(len(left) == m or not left and m == 1)
            new = left
        return [s[2:] for s in old], [s[2:] for s in new]

    def headers(self):
        return (self.peek().startswith("--- ") and self.peek(1).startswith("+++ ")
                or self.peek().startswith("*** ") and self.peek(1).startswith("--- "))

    def section(self):
        return self.headers() or self.peek().startswith((*GIT_HEADERS, "diff -u "))

    def file(self):
        """Consume exactly one file section, leaving the next header untouched."""
        path, git_header = "", ""
        if self.peek().startswith(("diff --cc ", "diff --combined ")):
            raise ValueError("Combined Git change. Select one parent for transfer.")
        if self.peek().startswith("diff -u "):
            self.take()
            require(self.headers())
        if self.peek().startswith("diff --git "):
            git_header = self.take().removesuffix("\n")
            while self.peek().startswith("index "):
                self.take()
            if not self.headers():
                raise ValueError("Structural, binary or incomplete Git change. Inspect the original input.")
        if self.headers():
            a, b = [self.take()[4:].removesuffix("\n").split("\t", 1)[0] for _ in range(2)]
            if "/dev/null" in (a, b):
                raise ValueError("File creation or deletion requires a decision.")
            if git_header and git_header != f"diff --git {a} {b}":
                raise ValueError("Git paths disagree with the file headers. Check the destination.")
            if a.startswith("a/") and b.startswith("b/"):
                a, b = a[2:], b[2:]
            if git_header and a != b:
                raise ValueError("File labels differ. Confirm the destination and any rename.")
            for name in (a, b):
                if name == "." or name.startswith('"') or relative_path(name).as_posix() != name:
                    raise ValueError("Ambiguous patch filename. Specify the destination explicitly.")
            # Ordinary diff labels can describe two separate source folders.
            # Neither identifies the destination in that case.
            if a == b:
                path = b
        edits = []
        while self.index < len(self.lines):
            check_cancelled()
            line = self.peek()
            if line.startswith("@@ "):
                old, new = self.unified()
            elif line == "***************":
                old, new = self.context()
            elif NORMAL.fullmatch(line):
                old, new = self.normal()
            else:
                break
            if edits:
                # A missing final newline ends that file, even across hunks.
                require(all(not part or part.endswith("\n") for part in edits[-1].values()))
            for side in (old, new):
                require(all(s.endswith("\n") for s in side[:-1]))
            require(old != new)
            edits.append(dict(old_text="".join(old), new_text="".join(new)))
        require(edits)
        return path, edits


def parse(text):
    if text.count("\n") > 100_000:
        raise ValueError("Supply a smaller patch of at most 100,000 lines.")
    reader = Reader(text)
    items = []
    while reader.index < len(reader.lines):
        if len(items) >= 128:
            raise ValueError("Supply at most 128 patch sections.")
        start = reader.index
        line = reader.peek()
        if not (reader.section() or line.startswith(("@@ ", "***************"))
                or NORMAL.fullmatch(line)):
            # Keep snippets and commentary intact, including fenced or partial input.
            kind = "decision" if line.startswith(("diff --", "@@@", "GIT binary patch")) else "transfer"
            items.append(dict(path="", kind=kind, evidence="Unparsed text. Verify intent and destination.\n"
                              + "".join(reader.lines[start:])))
            break
        try:
            path, edits = reader.file()
            require(reader.index == len(reader.lines) or reader.section())
        except (ValueError, PermissionError) as error:
            # Malformed counts may already have consumed the next header.
            # Only an unprefixed Git section boundary is safe to resume at.
            reader.index = start + 1
            while reader.index < len(reader.lines) and not reader.peek().startswith(GIT_HEADERS):
                reader.take()
            raw = "".join(reader.lines[start:reader.index])
            items.append(dict(path="", kind="decision", evidence=str(error) + "\n" + raw))
            continue
        note = f"Input lines {start + 1}-{reader.index}.\n"
        if not path:
            note += "The patch does not identify a single destination path.\n"
        item = dict(path=path, kind="transfer")
        if not reader.lines[reader.index - 1].endswith("\n") and reader.lines[reader.index - 1] != EOF:
            note += "Final newline uncertain. Verify before adapting.\n"
        elif len(edits) <= 32 and all(e["old_text"].strip() for e in edits):
            item["edits"] = edits
        else:
            note += "Missing a nonempty anchor or more than 32 hunks. Inspect the target before adapting.\n"
        item["evidence"] = note + "".join(reader.lines[start:reader.index])
        items.append(item)
    return items

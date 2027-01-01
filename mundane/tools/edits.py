"""Prepare and apply individual working-tree changes under the chat write policy.

An edit replaces one or more unique blocks. A write creates a file or explicitly
replaces its contents. Both prepare the new text in memory and recheck the
target after any approval delay so a stale preview cannot authorize a
different change.
"""

import difflib
import io
import signal
import sys
from collections import Counter
from dataclasses import dataclass

from . import MAX_FILE_BYTES, Tool, text_file
from ..interaction import check_cancelled
from ..terminal import progress, read_approval


def validate_file_text(text):
    if "\0" in text or len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError("Expected UTF-8 text up to 4 MB.")


def writes_enabled(access):
    """Check whether the approval policy allows writes in this interface.

    "never" means never ask for approval. "always" needs a callback or
    interactive input and stderr for the prompt and diff. "disabled" blocks writes.
    A True result still requires a writable directory and a checked target.
    """
    if access.write_approval == "never":
        return True
    return access.write_approval == "always" and (
        access.approve is not None or (sys.stdin.isatty() and sys.stderr.isatty()))


def write_target(access, name):
    if not writes_enabled(access):
        raise PermissionError("File changes are disabled or require an interactive terminal.")
    return access.check_write(name)


def large_diff(before, after):
    """Avoid quadratic line matching on large or repetitive generated files."""
    n, m = before.count("\n") + 1, after.count("\n") + 1
    return n * m > 25_000_000 or max(n, m) > 100_000


def changed_ranges(before, after):
    """Find exact changes in one pass, without promising a minimal alignment."""
    # Only use lines unique on both sides to realign. An edited copy of a
    # repeated line must not jump to its remaining copy far down the file.
    counts = Counter(before)
    positions = {}
    for j, line in enumerate(after):
        if counts[line] == 1:
            positions[line] = -1 if line in positions else j
    del counts

    left = right = 0
    for i, line in enumerate(before):
        j = right + (i - left)
        if j >= len(after) or line != after[j]:
            # A single insertion/deletion can shift a whole repeated suffix.
            j = i + len(after) - len(before)
            if j < right or line != after[j]:
                j = positions.get(line, -1)
            if j < right:
                continue
        if left != i or right != j:
            yield left, i, right, j
        left, right = i + 1, j + 1
    if left != len(before) or right != len(after):
        yield left, len(before), right, len(after)


def replacement_diff(before, after, old_name, new_name):
    """Keep sparse changes separate, with up to three unchanged lines per side."""
    yield f"--- {old_name}\n"
    yield f"+++ {new_name}\n"
    previous = 0
    changes = changed_ranges(before, after)
    change = next(changes, None)
    while change:
        a, b, c, d = change
        change = next(changes, None)
        gap = (change[0] if change else len(before)) - b
        head = min(3, a - previous)
        tail = min(3, gap if not change else gap // 2)
        old_count = b - a + head + tail
        new_count = d - c + head + tail
        old_start = a - head + bool(old_count)
        new_start = c - head + bool(new_count)
        yield f"@@ -{old_start},{old_count} +{new_start},{new_count} @@\n"
        for i in range(a - head, a):
            yield " " + before[i]
        for i in range(a, b):
            yield "-" + before[i]
        for i in range(c, d):
            yield "+" + after[i]
        for i in range(b, b + tail):
            yield " " + before[i]
        previous = b + tail


def change_lines(name, original, proposed):
    """Share LF-only comparison and unambiguous display across interfaces."""
    def only_crlf(text):
        rest = text.replace("\r\n", "")
        return "\n" not in rest and "\r" not in rest

    before = "/dev/null" if original is None else "a/" + name
    crlf = "\r\n" in proposed and only_crlf(original or "") and only_crlf(proposed)
    # Split on LF only. Compare raw lines so an escape spelling cannot hide a change.
    if original == proposed:
        return crlf, iter(())
    generate = replacement_diff if large_diff(original or "", proposed) else difflib.unified_diff
    diff = generate(list(io.StringIO(original or "")), list(io.StringIO(proposed)), before, "b/" + name)
    return crlf, display_lines(diff, crlf)


def display_lines(diff, crlf):
    for line in diff:
        text = line.removesuffix("\n")
        if crlf:
            text = text.removesuffix("\r")
        clean = "".join(c if c.isprintable() and c != "\\" else repr(c)[1:-1] for c in text)
        yield clean
        if not line.endswith("\n"):
            yield "\\ No newline at end of file"


def preview(name, original, proposed):
    crlf, lines = change_lines(name, original, proposed)
    ending = " (CRLF)" if crlf else ""
    print(f"Proposed change to {name!r}{ending}:", file=sys.stderr)
    if original is None and not proposed:
        print("Create empty file.", file=sys.stderr)
    for line in lines:
        print(line, file=sys.stderr)


def confirm(name, original, proposed):
    preview(name, original, proposed)
    try:
        return read_approval(name).strip().lower() == "yes"
    except EOFError:
        return False


def read_original(access, name, path):
    if access.check_read(name) != path:
        raise PermissionError("Cannot safely edit this file.")
    return text_file(path)


def write_change(path, name, proposed, *, create):
    # Tools run on the main thread. Defer Ctrl+C only from open through close
    # so it cannot leave an approved file truncated or partially written.
    cancelled = False
    opened = False

    def cancel(signum, frame):
        nonlocal cancelled
        cancelled = True

    previous = signal.signal(signal.SIGINT, cancel)
    try:
        with path.open("x" if create else "w", encoding="utf-8", newline="") as stream:
            opened = True
            stream.write(proposed)
    except OSError as error:
        warning = f"Write failed for {name!r}. Check the file for partial changes."
        if cancelled:
            progress(warning)
            raise KeyboardInterrupt from error
        if opened:
            return "Tool error: " + warning
        raise
    finally:
        signal.signal(signal.SIGINT, previous)
    if cancelled:
        progress(f"Saved {name!r} before cancellation.")
        raise KeyboardInterrupt
    return f"Saved {name}."


def apply_change(access, name, path, original, proposed):
    """Apply one proposal after any required preview and a fresh target check.

    A person may edit the file while the diff is on screen. Reject a stale
    proposal so approval applies only to the change the user saw.
    """
    if original == proposed:
        return "No change needed."
    validate_file_text(proposed)
    approve = access.approve or confirm
    if access.write_approval == "always" and not approve(name, original, proposed):
        return "User declined. File unchanged."
    if write_target(access, name) != path:
        raise PermissionError("Target changed. Request a new preview.")
    if original is not None and read_original(access, name, path) != original:
        raise ValueError("Stale proposal. Re-read the file and request a new preview.")
    check_cancelled()
    return write_change(path, name, proposed, create=original is None)


@dataclass
class Edit:
    path: str
    old_text: str
    new_text: str


@dataclass
class Replacement:
    old_text: str
    new_text: str


@dataclass
class BatchEdit:
    path: str
    edits: list[Replacement]


def validate_replacements(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise ValueError("edits must be an array of 1 to 32 replacements.")
    edits = []
    for index, item in enumerate(items, 1):
        if (not isinstance(item, dict) or item.keys() != {"old_text", "new_text"}
                or type(item["old_text"]) is not str or type(item["new_text"]) is not str):
            raise ValueError(f"Edit {index}: supply only old_text and new_text strings.")
        edits.append(Replacement(**item))
    # Disjoint blocks must fit in the original and in the final 4 MB file.
    if (sum(len(e.old_text) for e in edits) > MAX_FILE_BYTES
            or sum(len(e.new_text) for e in edits) > MAX_FILE_BYTES):
        raise ValueError("Expected UTF-8 text up to 4 MB.")
    return edits


def uses_crlf(original):
    return "\r\n" in original and "\n" not in original.replace("\r\n", "")


def to_crlf(text):
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


def match_block(original, old, new, crlf):
    """Locate one unique block in the original and preserve uniform Windows line endings."""
    if not old:
        if not original:
            raise ValueError("The file is empty. Exact edits require existing content. "
                             "Use a full-file write if available or report the empty file.")
        raise ValueError("old_text is empty. Use a nonempty block of existing text "
                         "as an anchor for an insertion.")
    if crlf:
        old = to_crlf(old)
        new = to_crlf(new)
    first = original.find(old)
    if first < 0:
        raise ValueError("No exact match for old_text. File unchanged. Read the file again and "
                         "copy the exact text, including whitespace, without line numbers.")
    second = original.find(old, first + 1)  # Include overlapping matches.
    if second >= 0:
        line = original.count("\n", 0, first) + 1
        next_line = line + original.count("\n", first, second)
        if line == next_line:
            previous_lf = original.rfind("\n", 0, first)
            where = f"line {line} at columns {first - previous_lf} and {second - previous_lf}"
        else:
            where = f"lines {line} and {next_line}"
        raise ValueError(f"Expected exactly one match for old_text. The first two matches start on {where}. "
                         "There may be more. Extend old_text to a unique block.")
    return first, first + len(old), new


def replace_block(original, old, new):
    start, end, new = match_block(original, old, new, uses_crlf(original))
    return original[:start] + new + original[end:]


def replace_blocks(original, edits, *, whole_lines=False):
    """Locate every edit before applying any of them, including no-op spans."""
    crlf = uses_crlf(original)
    spans = []
    replacement_bytes = 0
    for index, edit in enumerate(edits, 1):
        check_cancelled()
        try:
            start, end, new = match_block(original, edit.old_text, edit.new_text, crlf)
        except ValueError as error:
            raise ValueError(f"Edit {index}: {error}") from error
        if whole_lines:
            # A hunk can omit its final LF only at EOF. Deletions leave no replacement line.
            if start and original[start - 1] != "\n":
                raise ValueError(f"Edit {index}: expected the start of a line.")
            if end < len(original) and (original[end - 1] != "\n" or new and not new.endswith("\n")):
                raise ValueError(f"Edit {index}: expected complete lines.")
        if "\0" in new:
            raise ValueError(f"Edit {index}: new_text cannot contain NUL.")
        try:
            replacement_bytes += len(new.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError(f"Edit {index}: new_text must be valid UTF-8.") from None
        if replacement_bytes > MAX_FILE_BYTES:
            raise ValueError("Expected UTF-8 text up to 4 MB.")
        spans.append((start, end, index, new))

    parts = []
    cursor = previous = 0
    for start, end, index, new in sorted(spans):
        if start < cursor:
            first, second = sorted((previous, index))
            raise ValueError(f"Edits {first} and {second} overlap. Combine them into one exact edit.")
        parts.extend((original[cursor:start], new))
        cursor, previous = end, index
    parts.append(original[cursor:])
    return "".join(parts)


class EditFile(Tool):
    name = "edit_file"
    description = ("Supply path and either old_text with new_text or edits (1-32 pairs), never both. "
                   "Match each exact block once in the original file. Omit line numbers and avoid overlaps.")
    input_model = Edit
    writes = True

    def schema(self):
        schema = super().schema()
        params = schema["function"]["parameters"]
        params["required"] = ["path"]
        params["properties"]["edits"] = {
            "type": "array", "minItems": 1, "maxItems": 32,
            "items": {"type": "object", "required": ["old_text", "new_text"],
                      "properties": {"old_text": {"type": "string"}, "new_text": {"type": "string"}},
                      "additionalProperties": False}}
        return schema

    def validate(self, values):
        if not isinstance(values, dict) or "edits" not in values:
            return super().validate(values)
        if values.keys() != {"path", "edits"} or type(values["path"]) is not str:
            raise ValueError("For a batch supply only a string path and edits.")
        return BatchEdit(values["path"], validate_replacements(values["edits"]))

    def execute(self, access, args):
        path = write_target(access, args.path)
        original = read_original(access, args.path, path)
        if isinstance(args, BatchEdit):
            proposed = replace_blocks(original, args.edits)
            check_cancelled()
        else:
            proposed = replace_block(original, args.old_text, args.new_text)
        return apply_change(access, args.path, path, original, proposed)


@dataclass
class Write:
    path: str
    content: str
    overwrite: bool = False


class WriteFile(Tool):
    name = "write_file"
    description = "Create a UTF-8 file in an existing directory. Set overwrite=true for full replacement."
    input_model = Write
    writes = True

    def execute(self, access, args):
        path = write_target(access, args.path)
        original = None
        if path.exists():
            if not args.overwrite:
                access.check_read(args.path)
                raise ValueError("File exists. Use edit_file or specify overwrite=true.")
            original = read_original(access, args.path, path)
        return apply_change(access, args.path, path, original, args.content)

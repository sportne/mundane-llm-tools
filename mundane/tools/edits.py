"""Prepare and apply individual working-tree changes under the chat write policy.

An edit replaces one exact match. A write creates a file or explicitly
replaces its contents. Both prepare the new text in memory and recheck the
target after any approval delay so a stale preview cannot authorize a
different change.
"""

import difflib
import io
import signal
import sys
from dataclasses import dataclass

from . import Tool, text_file
from ..interaction import check_cancelled
from ..terminal import progress, read_approval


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


def change_lines(name, original, proposed):
    """Share LF-only comparison and unambiguous display across interfaces."""
    def only_crlf(text):
        rest = text.replace("\r\n", "")
        return "\n" not in rest and "\r" not in rest

    before = "/dev/null" if original is None else "a/" + name
    crlf = "\r\n" in proposed and only_crlf(original or "") and only_crlf(proposed)
    # Split on LF only. Compare raw lines so an escape spelling cannot hide a change.
    diff = difflib.unified_diff(list(io.StringIO(original or "")), list(io.StringIO(proposed)),
                                fromfile=before, tofile="b/" + name)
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
    if "\0" in proposed or len(proposed.encode("utf-8")) > 4_000_000:
        raise ValueError("Expected UTF-8 text up to 4 MB.")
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


def replace_block(original, old, new):
    """Require a unique match and preserve uniform Windows line endings."""
    if not old:
        if not original:
            raise ValueError("The file is empty. Exact edits require existing content. "
                             "Use a full-file write if available or report the empty file.")
        raise ValueError("old_text is empty. Use a nonempty block of existing text "
                         "as an anchor for an insertion.")
    if "\r\n" in original and "\n" not in original.replace("\r\n", ""):
        old = old.replace("\r\n", "\n").replace("\n", "\r\n")
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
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
    return original.replace(old, new, 1)


class EditFile(Tool):
    name = "edit_file"
    description = "Replace one unique exact block of text. Omit line numbers."
    input_model = Edit
    writes = True

    def execute(self, access, args):
        path = write_target(access, args.path)
        original = read_original(access, args.path, path)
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

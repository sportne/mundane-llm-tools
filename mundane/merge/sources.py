"""Collect change evidence without touching the destination or Git state."""

import difflib

from ..interaction import check_cancelled
from ..tools import text_file
from . import patches


def difference(path, before, after):
    """Use LF boundaries and preserve incomplete lines in the evidence."""
    def lines(text):
        if not text:
            return []
        parts = text.split("\n")
        return [line + "\n" for line in parts[:-1]] + ([parts[-1]] if parts[-1] else [])

    # Avoid a quadratic comparison of large, repetitive generated files.
    n, m = before.count("\n") + 1, after.count("\n") + 1
    if n * m > 25_000_000 or max(n, m) > 100_000:
        return "Before\n" + before + "\nAfter\n" + after
    result = []
    for line in difflib.unified_diff(lines(before), lines(after), "a/" + path, "b/" + path):
        result.append(line)
        if not line.endswith("\n"):
            result.append("\n\\ No newline at end of file\n")
    return "".join(result)


def collect(access, options):
    """Return a pinned title and JSON-serializable items for a single intake."""
    check_cancelled()
    mode = options.get("mode")
    if mode == "text":
        text, patch = options.get("text", ""), options.get("patch", "")
        if bool(text) == bool(patch):
            raise ValueError("Supply either pasted text or one patch path.")
        if patch:
            text = text_file(access.check_read(patch))
        if not text.strip() or "\x00" in text or len(text.encode("utf-8")) > 4_000_000:
            raise ValueError("Expected nonempty UTF-8 text up to 4 MB.")
        return ("Patch " + patch if patch else "Pasted change"), patches.parse(text)
    if mode == "files":
        old, new = options.get("before", ""), options.get("after", "")
        if not old or not new:
            raise ValueError("Supply both before and after files.")
        before = text_file(access.check_read(old))
        after = text_file(access.check_read(new))
        name = new.rsplit("/", 1)[-1]
        evidence = difference(name, before, after)
        return f"{old} → {new}", [dict(path=name, kind="transfer" if evidence else "review",
                                       before=before, after=after, evidence=evidence or "Identical files.")]
    from .git_sources import collect_git
    return collect_git(access, options)


def check_active(access, item):
    """Revalidate a pending resolution before approval and again before save."""
    from .git_sources import check_guard
    check_guard(access, item)

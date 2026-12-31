"""Produce optional text proposals without changing the destination or its repository."""

import re
import subprocess
import tempfile
from pathlib import Path

from ..interaction import check_cancelled
from ..tools import MAX_FILE_BYTES
from ..tools.edits import replace_blocks, to_crlf, uses_crlf, validate_replacements
from ..tools.git import find_git, git_environment


MARKER = re.compile(r"^(<{7,}|\|{7,}|={7,}|>{7,})(?: [^\n]*)?\r?$", re.M)


def conflict_blocks(working):
    """Return complete original blocks, including optional diff3 base and closing LF."""
    blocks = []
    state = "start"
    for match in MARKER.finditer(working):
        marker = match[1]
        if state == "start" and marker[0] == "<":
            start, width, state = match.start(), len(marker), "ours"
        elif state == "start" or len(marker) != width:
            raise ValueError("Unexpected conflict marker or inconsistent marker widths.")
        elif state == "ours" and marker[0] == "|":
            state = "base"
        elif state in ("base", "ours") and marker == "=" * width:
            state = "theirs"
        elif state == "theirs" and marker[0] == ">":
            blocks.append(working[start:match.end() + 1])
            state = "start"
        else:
            raise ValueError("Missing or misplaced conflict marker.")
    if state != "start":
        raise ValueError("Incomplete conflict block.")
    return blocks


def merge_text(original, before, after, access):
    """Only merge private snapshots. No repository discovery, index or configured driver."""
    try:
        git = find_git(access.writable + access.git_exclusions)
    except RuntimeError:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="mundane-merge-") as folder:
            root = Path(folder)
            env = git_environment()
            env["GIT_CEILING_DIRECTORIES"] = str(root.parent)
            for name, text in (("work", original), ("base", before), ("incoming", after)):
                check_cancelled()
                (root / name).write_bytes(text.encode("utf-8"))
            result = subprocess.run([git, "--no-pager", "merge-file", "-p", "--diff3",
                                     "work", "base", "incoming"], cwd=root, env=env, timeout=30,
                                    stdin=subprocess.DEVNULL, capture_output=True, shell=False)
            check_cancelled()
            if result.returncode or len(result.stdout) > MAX_FILE_BYTES or b"\0" in result.stdout:
                return None
            output = result.stdout.decode("utf-8")
            return None if MARKER.search(output) else output
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None


def patch_text(original, edits):
    """Use chat's exact batch rules, also requiring whole diff lines at the target."""
    try:
        proposed = replace_blocks(original, validate_replacements(edits), whole_lines=True)
    except ValueError:
        return None
    check_cancelled()
    return proposed if len(proposed.encode("utf-8")) <= MAX_FILE_BYTES else None


def candidate(item, original, access):
    """Return a deterministic draft, or no draft when interpretation is required."""
    check_cancelled()
    if item["kind"] != "transfer":
        return None
    before, after = item.get("before"), item.get("after")
    if original is None:
        if item.get("create") and before is None and isinstance(after, str):
            return "exact", after, "The donor added a regular text file and this destination is absent."
        return None
    if item.get("edits"):
        proposed = patch_text(original, item["edits"])
        if proposed is None:
            return None
        if original == proposed:
            return "unchanged", original, "The matched blocks would leave the destination unchanged."
        return "exact", proposed, "Every hunk matched one complete, non-overlapping block in the destination."
    if not isinstance(after, str):
        return None
    if uses_crlf(original):
        after = to_crlf(after)
        if before is not None:
            before = to_crlf(before)
    if original == after:
        return "unchanged", original, "The destination already matches the donor result."
    if not isinstance(before, str) or len(after.encode("utf-8")) > MAX_FILE_BYTES:
        return None
    if original == before:
        return "exact", after, "The destination matches the complete donor starting file."
    proposed = merge_text(original, before, after, access)
    if proposed is None:
        return None
    if original == proposed:
        return "unchanged", original, "Three-way comparison produced no change."
    return "three-way", proposed, "Git combined the snapshots without text conflicts. Check the behavior."

"""Build a display-only preview. Only the edit tool holds the bytes to write."""

import secrets

from ..diagnostics import redact
from ..interaction import check_cancelled
from ..tools.edits import change_lines


def proposal(turn, name, original, proposed, credentials):
    check_cancelled()
    crlf, lines = change_lines(name, original, proposed)
    # The header identifies the path and whether this is a new file.
    next(lines, None)
    next(lines, None)
    added = removed = 0
    diff = []
    for line in lines:
        check_cancelled()
        added += line.startswith("+")
        removed += line.startswith("-")
        diff.append(line)
    text = "\n".join(diff)
    # Never substitute masked text for the actual change under review.
    if any(redact(value, credentials, session=True) != value for value in (name, text)):
        raise ValueError("Cannot preview this change without exposing a configured credential.")
    # approval.js shows this preview and returns only the turn, the one-time proposal ID and
    # a yes/no decision. The tool still owns the proposed file contents.
    return dict(id=secrets.token_urlsafe(24), turn=turn, path=name, create=original is None,
                crlf=crlf, added=added, removed=removed, diff=text)

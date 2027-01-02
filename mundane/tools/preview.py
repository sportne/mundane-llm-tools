"""Stream one browser page of a pinned Git patch, independently of model tools."""

import re
import subprocess
from threading import Timer

from ..interaction import check_cancelled


PAGE_BYTES = 500_000
PAGE_LINES = 5_000
ESCAPES = "[Patch shows carriage returns as \\r and backslashes as \\\\]"
HUNK = re.compile(rb"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def rows(stream):
    """Keep a bounded prefix even when Git emits a multi-megabyte line."""
    while line := stream.readline(PAGE_BYTES + 1):
        check_cancelled()
        if len(line) > PAGE_BYTES and not line.endswith(b"\n"):
            # Preserve the sign for line numbering, but never expose a partial
            # line that might split a credential or masquerade as a complete edit.
            sign = line[:1] if line[:1] in (b"+", b"-", b" ") else b""
            while line and not line.endswith(b"\n"):
                check_cancelled()
                line = stream.readline(PAGE_BYTES)
            yield sign + b"[Line too long to preview]", True
        else:
            yield line.removesuffix(b"\n"), False


def page(stream, start):
    # A cursor is a raw Git line number. Replaying from the pinned pair avoids
    # keeping subprocesses, unredacted patches or client-supplied counters around.
    lines = []
    result = {}
    base = head = None
    size = extra = 0
    escape = False
    for n, (raw, clipped) in enumerate(rows(stream), 1):
        if n < start:
            if match := HUNK.match(raw):
                base, head = map(int, match.groups())
            elif base is not None:
                base += raw.startswith((b" ", b"-"))
                head += raw.startswith((b" ", b"+"))
            continue
        if not lines and base is not None:
            result["hunk"] = dict(base=base, head=head)

        line = raw.decode("utf-8", errors="replace")
        new_size = size + bool(lines) + len(line.encode("utf-8"))
        new_extra = extra + line.count("\\") + line.count("\r")
        # Match the model's visible CRLF convention, applied to this page only.
        escaped = escape or "\r" in line
        total = new_size + (new_extra + len(ESCAPES) + 1 if escaped else 0)
        if len(lines) + 1 + escaped > PAGE_LINES or total > PAGE_BYTES:
            if lines:
                result["next"] = n
                break
            # Invalid UTF-8 or escaping may expand even a single row past the limit.
            line = (line[:1] if line.startswith((" ", "-", "+")) else "") + "[Line too long to preview]"
            new_size, new_extra, escaped, clipped = len(line), 0, False, True
        if clipped:
            result["clipped"] = True
        lines.append(line)
        size, extra, escape = new_size, new_extra, escaped

    if not lines and start > 1:
        raise ValueError("Patch page is outside this comparison.")
    text = "\n".join(lines)
    if escape:
        text = ESCAPES + "\n" + text.replace("\\", "\\\\").replace("\r", "\\r")
    return dict(result, text=text)


def read_preview(command, cwd, env, start):
    # Only the browser may stop Git early. Never buffer the rest of stdout
    # or leave a child blocked on a full pipe after cancellation or a timeout.
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        timeout = Timer(30, process.kill)
        timeout.start()
        try:
            result = page(process.stdout, start)
            if "next" not in result and process.wait():
                raise ValueError("Git diff failed. Check repository and inputs.")
            return result
        finally:
            timeout.cancel()
            if process.poll() is None:
                process.kill()

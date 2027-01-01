"""Turn platform-specific terminal input into keys for the chat editor.

Windows reports special keys in pairs. Unix terminals send escape sequences
that can begin like a standalone Escape key. Preserve unrelated input during
lookahead so pressing Escape leaves subsequent typing intact.
"""

import codecs
import os
import sys
from contextlib import contextmanager


def windows_keys(polling, partial=None):
    import msvcrt

    if partial is None:
        partial = {}
    while True:
        # A special key or a surrogate pair can straddle polls. Never
        # wait for its second half while a model response could arrive.
        if polling and not msvcrt.kbhit():
            yield None
            continue
        key = msvcrt.getwch()
        prefix = partial.pop("prefix", "")
        if prefix in ("\0", "\xe0"):
            key = {"H": "up", "P": "down", "K": "left", "M": "right",
                   "G": "home", "O": "end", "S": "delete"}.get(key, "")
        elif prefix:
            key = (prefix + key).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        elif key in ("\0", "\xe0") or "\ud800" <= key <= "\udbff":
            partial["prefix"] = key
            continue
        yield key


def read_byte(fd):
    value = os.read(fd, 1)
    if not value:
        raise EOFError
    return value


def unix_keys(polling=False, partial=None):
    import select

    fd = sys.stdin.fileno()
    navigation = {b"[A": "up", b"[B": "down", b"[C": "right", b"[D": "left",
                  b"[H": "home", b"[F": "end", b"[3~": "delete"}
    if partial is None:
        partial = {}
    if "decoder" not in partial:
        partial["decoder"] = codecs.getincrementaldecoder(sys.stdin.encoding)(errors="replace")
    decoder = partial["decoder"]
    pending = b""
    while True:
        if not pending:
            if polling and not select.select([fd], [], [], 0)[0]:
                yield None
                continue
            pending = read_byte(fd)
        key, pending = pending[:1], pending[1:]
        if key != b"\x1b":
            yield from decoder.decode(key)
            continue

        # Look ahead only as long as this could be a navigation key.
        sequence = b""
        while select.select([fd], [], [], 0.05)[0]:
            sequence += read_byte(fd)
            if sequence in navigation or not any(code.startswith(sequence) for code in navigation):
                break
        if sequence in navigation:
            yield navigation[sequence]
        else:
            pending = sequence + pending
            yield "\x1b"


def idle_keys(keys, ready):
    """Group already buffered text for one redraw. Navigation and Enter stay individual keys."""
    chars = []
    for key in keys:
        if len(key) == 1 and key.isprintable():
            chars.append(key)
            if len(chars) == 512 or not ready():
                yield chars
                chars = []
        else:
            if chars:
                yield chars
                chars = []
            yield key


@contextmanager
def keyboard(*, polling=False, partial=None):
    """Carry a split key across model waits and the next idle prompt."""
    if os.name == "nt":
        # Checking kbhit after each character scans the remaining Windows paste.
        yield windows_keys(polling, partial)
    else:
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        previous = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            keys = unix_keys(polling, partial)
            yield keys if polling else idle_keys(keys, lambda: select.select([fd], [], [], 0)[0])
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)

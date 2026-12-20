"""Turn platform-specific terminal input into keys for the chat editor.

Windows reports special keys in pairs. Unix terminals send escape sequences
that can begin like a standalone Escape key. Preserve unrelated input during
lookahead so pressing Escape leaves subsequent typing intact.
"""

import codecs
import os
import sys
from contextlib import contextmanager


def windows_key():
    import msvcrt

    key = msvcrt.getwch()
    if key in ("\0", "\xe0"):
        return {"H": "up", "P": "down", "K": "left", "M": "right",
                "G": "home", "O": "end", "S": "delete"}.get(msvcrt.getwch(), "")
    if "\ud800" <= key <= "\udbff":
        key = (key + msvcrt.getwch()).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return key


def read_byte(fd):
    value = os.read(fd, 1)
    if not value:
        raise EOFError
    return value


def unix_keys():
    import select

    fd = sys.stdin.fileno()
    navigation = {b"[A": "up", b"[B": "down", b"[C": "right", b"[D": "left",
                  b"[H": "home", b"[F": "end", b"[3~": "delete"}
    decoder = codecs.getincrementaldecoder(sys.stdin.encoding)(errors="replace")
    pending = b""
    while True:
        if not pending:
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


@contextmanager
def keyboard():
    if os.name == "nt":
        yield iter(windows_key, None)
    else:
        import termios
        import tty

        fd = sys.stdin.fileno()
        previous = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            yield unix_keys()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)

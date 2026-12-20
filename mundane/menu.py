"""Single-line chat input with a keyboard menu on fixed-layout terminals."""

import codecs
import os
import sys
import unicodedata
from contextlib import contextmanager

from .commands import COMMANDS
from .sessions import saved_names
from .terminal import banner, terminal_size


def windows_key():
    import msvcrt

    key = msvcrt.getwch()
    if key in ("\0", "\xe0"):
        return {"H": "up", "P": "down", "K": "left", "M": "right",
                "G": "home", "O": "end", "S": "delete"}.get(msvcrt.getwch(), "")
    if "\ud800" <= key <= "\udbff":
        key = (key + msvcrt.getwch()).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return key


def unix_key():
    import select

    fd = sys.stdin.fileno()
    key = os.read(fd, 1)
    if not key:
        raise EOFError
    if key == b"\x1b":
        sequence = b""
        while len(sequence) < 12 and select.select([fd], [], [], 0.05)[0]:
            sequence += os.read(fd, 1)
            if len(sequence) > 1 and 64 <= sequence[-1] <= 126:
                break
        if not sequence:
            return "\x1b"
        return {b"[A": "up", b"[B": "down", b"[C": "right", b"[D": "left",
                b"[H": "home", b"[F": "end", b"[3~": "delete"}.get(sequence, "")
    decode = codecs.getincrementaldecoder(sys.stdin.encoding)(errors="replace")
    while not (char := decode.decode(key)):
        key = os.read(fd, 1)
        if not key:
            raise EOFError
    return char


@contextmanager
def keyboard():
    if os.name == "nt":
        yield windows_key
    else:
        import termios
        import tty

        fd = sys.stdin.fileno()
        previous = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            yield unix_key
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)


def choices(text, names):
    if text.startswith("/load "):
        return [("/load " + name, name) for name in names if name.startswith(text[6:])]
    return [(name, f"{name:11} {description}") for name, description in COMMANDS.items()
            if name.startswith(text)]


def visible_input(text, cursor, width):
    """Keep the caret visible without wrapping the last terminal row."""
    def cells(c):
        if unicodedata.combining(c):
            return 0
        return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1

    start = end = cursor
    offset = 0
    while start and offset + cells(text[start - 1]) <= width:
        start -= 1
        offset += cells(text[start])
    used = offset
    while end < len(text) and used + cells(text[end]) <= width:
        used += cells(text[end])
        end += 1
    return text[start:end], offset


def write(text):
    print(text, file=sys.stderr, end="", flush=True)


def close_menu(height, rows):
    # Shift the transcript back down underneath the banner.
    write(f"\x1b[{height-rows-1};1H\x1b[J\x1b[2;1H\x1b[{rows}L")


def draw(text, cursor, options, selected, rows, width, height):
    lines = []
    if rows:
        first = max(0, selected - rows + 1)
        for i, (_, label) in enumerate(options[first:first + rows], first):
            lines.append(("> " if i == selected else "  ") + label)
        if not lines:
            lines.append("  No matching sessions" if text.startswith("/load ") else "  No matching commands")
        lines = [""] * (rows - len(lines)) + lines
        lines.append("Up/Down  Select    Tab  Complete    Enter  Accept    Esc  Cancel"
                     if width >= 66 else "Up/Down   Tab   Enter   Esc")
    else:
        lines.append("Ready   / commands")
    visible, offset = visible_input(text, cursor, width - 4)
    footer = "\r\n".join(line[:width-1] for line in lines)
    write(f"\x1b[{height-len(lines)};1H\x1b[J{footer}\r\n> {visible}\x1b[{offset+3}G")


def read_line(directory):
    width, height = terminal_size()
    rows = min(5, height - 4)
    text = ""
    cursor = selected = 0
    menu = False
    names = None
    with keyboard() as key:
        while True:
            active = text.startswith("/") and not text.startswith("//")
            if active and not menu:
                # Remove the old header and make room using normal scrollback.
                write(f"\x1b[{height-1};1H\x1b[J\x1b[H\x1b[M\x1b[{height-2};1H")
                banner(rows=rows + 2, size=(width, height))
            elif menu and not active:
                close_menu(height, rows)
            menu = active
            if text.startswith("/load ") and names is None:
                try:
                    names = saved_names(directory)
                except (OSError, ValueError, RuntimeError):
                    names = []
            options = choices(text, names or []) if menu else []
            draw(text, cursor, options, selected, rows if menu else 0, width, height)
            k = key()
            if k == "\x03":
                raise KeyboardInterrupt
            if k in ("\x04", "\x1a"):
                write("\r\n")
                raise EOFError
            if k in ("up", "down") and options:
                selected = (selected + (1 if k == "down" else -1)) % len(options)
                continue
            if k in ("\t", "\n", "\r"):
                if options:
                    text = options[selected][0]
                    if text == "/load":
                        text += " "
                    cursor = len(text)
                    selected = 0
                    if k == "\t" or text == "/load ":
                        continue
                elif k == "\t":
                    continue
                if menu:
                    close_menu(height, rows)
                write(f"\x1b[{height-1};1H\x1b[JReady\r\n> {text}\r\n")
                return text
            if k == "\x15" or (k == "\x1b" and menu):
                text = ""
                cursor = 0
            elif k in ("\x08", "\x7f") and cursor:
                text = text[:cursor-1] + text[cursor:]
                cursor -= 1
            elif k == "delete":
                text = text[:cursor] + text[cursor+1:]
            elif k == "left":
                cursor = max(0, cursor - 1)
            elif k == "right":
                cursor = min(len(text), cursor + 1)
            elif k == "home":
                cursor = 0
            elif k == "end":
                cursor = len(text)
            elif len(k) == 1 and k.isprintable():
                text = text[:cursor] + k + text[cursor:]
                cursor += 1
            selected = 0

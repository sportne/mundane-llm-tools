"""Edit a single chat line and select commands or saved sessions by keyboard.

Keep the caret and current match visible in the space available above the
prompt. Matching uses the same command normalization as dispatch so the
selection shown to the user agrees with the line submitted on Enter.
"""

import sys
import unicodedata

from .commands import ARGUMENT_COMMANDS, COMMANDS, SESSION_COMMANDS, normalize
from .keyboard import keyboard
from .terminal import banner, terminal_size


def choices(text, names):
    if text.startswith("/load "):
        prefix = text[6:]
        matches = [(name, label) for name, label in names if name.startswith(prefix)]
        # A collision suffix can make one complete name a prefix of another.
        matches.sort(key=lambda item: item[0] != prefix)
        return [("/load " + name, label) for name, label in matches]
    options = [(name, f"{name:11} {description}") for name, description in COMMANDS.items()
               if name.startswith(text)]
    # /model is a complete command as well as a prefix of /models.
    options.sort(key=lambda item: item[0] != text)
    return options


def edit(text, cursor, key):
    if key == "\x15":
        return "", 0
    if key in ("\x08", "\x7f") and cursor:
        return text[:cursor-1] + text[cursor:], cursor - 1
    if key == "delete":
        return text[:cursor] + text[cursor+1:], cursor
    if key == "left":
        return text, max(0, cursor - 1)
    if key == "right":
        return text, min(len(text), cursor + 1)
    if key == "home":
        return text, 0
    if key == "end":
        return text, len(text)
    # A paste containing the word "left" must be distinct from the left arrow.
    if isinstance(key, list):
        key = "".join(key)
    elif len(key) != 1 or not key.isprintable():
        return text, cursor
    return text[:cursor] + key + text[cursor:], cursor + len(key)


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


def open_menu(width, height, rows, status):
    # Remove the old header and make room using normal scrollback.
    write(f"\x1b[{height-1};1H\x1b[J\x1b[H\x1b[M\x1b[{height-2};1H")
    banner(rows=rows + 2, size=(width, height), status=status)


def close_menu(height, rows):
    # Shift the transcript back down underneath the banner.
    write(f"\x1b[{height-rows-1};1H\x1b[J\x1b[2;1H\x1b[{rows}L")


def menu_lines(query, options, selected, rows, width):
    command, space, _ = query.partition(" ")
    if space and command in ARGUMENT_COMMANDS and command not in SESSION_COMMANDS:
        return [""] * (rows - 1) + [f"  {COMMANDS[command]}", "Enter  Accept    Esc  Cancel"]
    if query.startswith(("/rename ", "/delete ")):
        command = query.partition(" ")[0]
        hint = "New name" if command == "/rename" else "Exact name of an inactive session"
        return [""] * (rows - 1) + [f"  {hint}", "Enter  Accept    Esc  Cancel"]
    first = max(0, selected - rows + 1)
    lines = []
    for i, (_, label) in enumerate(options[first:first + rows], first):
        lines.append(("> " if i == selected else "  ") + label)
    if not lines:
        lines.append("  No matching sessions" if query.startswith("/load ") else "  No matching commands")
    position = f"{selected+1}/{len(options)}   " if options else ""
    hints = "Up/Down  Select    Tab  Complete    Enter  Accept    Esc  Cancel"
    if len(position + hints) >= width:
        hints = "Up/Down  Tab  Enter  Esc"
    return [""] * (rows - len(lines)) + lines + [position + hints]


def draw(text, cursor, lines, width, height):
    visible, offset = visible_input(text, cursor, width - 4)
    footer = "".join(visible_input(line, 0, width - 1)[0] + "\r\n" for line in lines)
    row = max(1, height - len(lines))
    write(f"\x1b[{row};1H\x1b[J{footer}> {visible}\x1b[{offset+3}G")


def menu_rows(width, height):
    return min(5, height - 4) if width >= 40 and height >= 6 else 0


def read_line(session_choices, *, image_hint="", status="", editor=None):
    width, height = terminal_size()
    rows = menu_rows(width, height)
    text, cursor = editor.line if editor else ("", 0)
    held = editor and editor.pending
    selected = 0
    menu = False
    names = None
    with keyboard(partial=editor.partial if editor else None) as keys:
        while True:
            query = normalize(text)
            # Guided agent fields accept literal slashes, never chat commands.
            active = (session_choices is not None and not held and rows > 0
                      and query.startswith("/") and not query.startswith("//"))
            if active and not menu:
                open_menu(width, height, rows, status)
            elif menu and not active:
                close_menu(height, rows)
            menu = active
            if active and query.startswith("/load ") and names is None:
                try:
                    names = session_choices()
                except (OSError, ValueError, RuntimeError):
                    names = []
            options = []
            lines = ["Ready   / commands"] if rows and not image_hint else []
            if menu:
                options = choices(query, names or [])
                lines = menu_lines(query, options, selected, rows - bool(image_hint), width)
            if image_hint and height >= 2:
                hint = visible_input(image_hint, 0, width - 1)[0]
                if hint != image_hint and width > 4:
                    hint = visible_input(image_hint, 0, width - 4)[0] + "..."
                lines.append(hint)
            draw(text, cursor, lines, width, height)
            k = next(keys)
            size = terminal_size()
            if size != (width, height):
                # Reflow can move the transcript into the old menu rows.
                # Reserve fresh space at the bottom before drawing again.
                width, height = size
                rows = menu_rows(width, height)
                if not rows:
                    options = []
                menu = False
                write("\x1b[999B\r")
                if not banner(size=size, status=status):
                    write("\n\n")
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
                    if text in SESSION_COMMANDS + ("/attach",):
                        text += " "
                    cursor = len(text)
                    selected = 0
                    if k == "\t" or text.endswith(" "):
                        continue
                elif k == "\t":
                    continue
                if menu:
                    close_menu(height, rows)
                write(f"\x1b[{max(1, height-1)};1H\x1b[JReady\r\n> {text}\r\n")
                return text
            if k == "\x1b" and active:
                text, cursor = "", 0
            else:
                text, cursor = edit(text, cursor, k)
            selected = 0

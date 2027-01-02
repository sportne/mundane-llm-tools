"""Present activity, approvals and answers without taking over scrollback.

Supported interactive terminals reserve rows for status and input. Other
sessions use plain lines. Keep progress on stderr so stdout can carry a
report, and discard queued input before asking the user to approve a diff.
"""

import os
import sys
import threading
from contextlib import contextmanager
from itertools import cycle

from .tools import primary_schemas


_fixed = None
_tool = None
_context = None
_typing = None


@contextmanager
def chat_input(editor):
    """Only fixed chat turns own a live editor. Commands use normal waits."""
    global _typing
    try:
        _typing = editor if _fixed == "chat" else None
        yield _typing
    finally:
        _typing = None
        reset_tool()


def terminal_size():
    if sys.stderr.isatty():
        try:
            return os.get_terminal_size(sys.stderr.fileno())
        except OSError:
            pass
    return os.terminal_size((0, 0))


@contextmanager
def fixed_layout(command):
    """Use ordinary scrolling without switching screens."""
    global _fixed, _tool, _context
    if not command or not sys.stdin.isatty() or not sys.stdout.isatty():
        yield
        return
    width, height = terminal_size()
    if width < 40 or height < 6:
        yield
        return
    if os.name == "nt":
        import ctypes
        import msvcrt
        console = ctypes.windll.kernel32
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stderr.fileno()))
        mode = ctypes.c_ulong()
        # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        if not (console.GetConsoleMode(handle, ctypes.byref(mode))
                and console.SetConsoleMode(handle, mode.value | 4)):
            yield
            return
    elif os.environ.get("TERM", "dumb") == "dumb":
        yield
        return
    try:
        _fixed = command
        # Moving down stops at the bottom margin without erasing earlier output.
        print("\x1b[999B\r", file=sys.stderr, end="", flush=True)
        yield
    finally:
        _fixed = None
        _tool = None
        _context = None
        if os.name == "nt":
            console.SetConsoleMode(handle, mode.value)


def progress(text):
    print(text, file=sys.stderr, flush=True)


def reset_tool():
    global _tool
    _tool = None


def tool_started(name, message):
    global _tool
    if _fixed:
        _tool = name
    if not _typing:
        progress(message)


@contextmanager
def reading_tool(label):
    """Local reads may block too. Writers keep the keyboard free for approval."""
    if not _typing:
        yield
        return
    with _typing.wait(label):
        _typing.reading = True
        try:
            yield
        finally:
            _typing.reading = False


def activity(message):
    if _typing:
        _typing.report(message)
    else:
        progress(message)


def track_context(model, messages, tools, measure=None):
    """Track ordinary primary history by reference, including in-place compaction.

    Bind each new turn copy and rebind the committed history at the chat prompt.
    The temporary answer-only request never replaces the tracked conversation.
    """
    global _context
    if _fixed:
        schemas = primary_schemas(model, tools)
        _context = messages, schemas, model.context_window, measure


def context_percent():
    # tokens also uses waiting() for rate limits.
    from .tokens import estimate

    if _context is None:
        return 0
    messages, schemas, window, measure = _context
    return min(100, 100 * (measure or estimate)(messages, schemas) // window)


def banner(rows=2, size=None, status=""):
    """Insert a header without overwriting any history or setting scroll margins."""
    if not _fixed:
        return False
    width, height = size or terminal_size()
    if width < 40 or height < 6:
        return False
    meter = f"  CTX {context_percent():02d}%  "
    space = width - 1 - len(meter)
    title = f"  Mundane LLM Tools  |  {_fixed.title()}"
    if _tool:
        title += f"  |  Latest tool  {_tool}"
    room = space - (len(status) + 3 if status else 0)
    if len(title) > room:
        title = f" Mundane | {_fixed.title()}"
        if _tool:
            title += f" | {_tool}"
    if status:
        if len(title) > room:
            title = " Chat" if room >= 5 else ""
        title = f"{title} | {status}" if title else f" {status}"
        if len(title) > space:
            title = title[:space-3] + "..."
    title = title[:space].ljust(space) + meter
    # Make room with normal newlines. Inserting at the top consumes a blank
    # bottom row. Leave the cursor at the first reserved footer row.
    position = height - rows + 1
    print("\n" * rows + "\x1b[H\x1b[L\x1b[7m" + title + f"\x1b[0m\x1b[{position};1H",
          end="", file=sys.stderr, flush=True)
    return True


def show_answer(text):
    if sys.stdout.isatty():
        # Model text must not be able to reposition the terminal cursor.
        text = text.replace("\r\n", "\n")
        text = "".join(c if c.isprintable() or c in "\t\n" else repr(c)[1:-1] for c in text)
        text = f"\n{text}\n"
    print(text, flush=True)


def read_question(session_choices, *, first=False, image_hint="", status="", editor=None):
    if banner(status=status) or (editor and _fixed == "chat"):
        from .menu import read_line
        return read_line(session_choices, image_hint=image_hint, status=status, editor=editor)
    output = sys.stdout if sys.stdout.isatty() and not sys.stderr.isatty() else sys.stderr
    if first:
        if sys.stdin.isatty():
            print("Chat ready. Use /help for commands or /exit to finish.", file=output, flush=True)
        else:
            progress("Chat ready. Use /exit to finish.")
    if status and sys.stdin.isatty():
        print(status, file=output, flush=True)
    if image_hint:
        print(image_hint, file=output, flush=True)
    if not sys.stdin.isatty():
        return input()
    if sys.stdout.isatty():
        return input("> ")
    print("> ", file=sys.stderr, end="", flush=True)
    return input()


def discard_pending_input():
    """Do not let a reply typed during a wait authorize an unseen edit."""
    if _typing:
        _typing.partial.clear()
    if os.name == "nt":
        import ctypes
        import msvcrt
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
        if not ctypes.windll.kernel32.FlushConsoleInputBuffer(handle):
            raise OSError("Could not clear pending input. Edit cancelled.")
    else:
        import termios
        try:
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except termios.error as error:
            raise OSError("Could not clear pending input. Edit cancelled.") from error


def confirm_delete(name):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("Deletion requires an interactive terminal.")
    progress(f"Delete {name} and its recorded history?")
    discard_pending_input()
    print("Type yes to delete: ", end="", file=sys.stderr, flush=True)
    try:
        return input().strip() == "yes"
    except EOFError:
        return False


def leave_choice(command, dirty, images, recipients):
    """An automatic choice must never consume the next command in a pipe."""
    if not sys.stdin.isatty() or not (sys.stderr.isatty() or sys.stdout.isatty()):
        return "discard"
    output = sys.stderr if sys.stderr.isatty() else sys.stdout
    if dirty:
        print("Unsaved chat. Saving keeps plaintext messages and tool results on disk"
              " and may ask the primary model for a name.", file=output)
    if images:
        print("Leaving clears pending images. Saving cannot keep them.", file=output)
    if recipients:
        print("Leaving clears unsent agent selections and draft instructions. Saving cannot keep them.", file=output)
    options = "save or discard" if dirty else "discard"
    try:
        discard_pending_input()
    except (OSError, ValueError) as error:
        print(f"Could not clear pending input. {error}", file=output, flush=True)
        raise EOFError from error
    print(f"Before {command}, type {options}, or press Enter to cancel: ", end="", file=output, flush=True)
    choice = input().strip().lower()
    if choice == "discard" or (dirty and choice == "save"):
        return choice
    return ""


def read_approval(name):
    sys.stderr.flush()
    banner()
    if name is None:
        progress("Type yes to run, Enter to decline")
        prompt = "Run this command? "
    else:
        progress("Type yes to apply, Enter to decline")
        prompt = f"Apply {name!r}? "
        if len(prompt) + 4 >= terminal_size().columns:
            prompt = "Apply this change? "
    discard_pending_input()
    print(prompt, end="", file=sys.stderr, flush=True)
    return input()


@contextmanager
def waiting(label, *, keep=False):
    """Animate only while the main thread is blocked and no other output runs."""
    if _typing and _typing.reading:
        # An SSH or service read may have its own nested network wait.
        yield
        return
    if _typing:
        with _typing.wait(label):
            yield
        if keep:
            _typing.report(label + "...")
        return
    stream = sys.stderr
    width, height = terminal_size()
    if width < 3:
        progress(label + "...")
        yield
        return

    # Leave the last column empty so a redraw cannot advance to the next row.
    line = (" " + label)[:width - 2]
    stop = threading.Event()
    fixed = banner(size=(width, height))
    if fixed:
        paused = "[Input paused]  Ctrl+C to cancel" if _fixed == "chat" else "Review   Read only"
        line += "\n" + paused

    resized = False

    def spin():
        nonlocal resized
        for frame in cycle("/-\\|"):
            if stop.wait(0.15):
                return
            if terminal_size() != (width, height):
                resized = True
                return
            # Change only the spinner cell. Keep the cursor on the bottom row.
            update = "\x1b7\r\x1b[A" + frame + "\x1b8" if fixed else "\r" + frame + line
            print(update, end="", file=stream, flush=True)

    worker = threading.Thread(target=spin, daemon=True)
    print("|" + line, end="", file=stream, flush=True)
    try:
        worker.start()
        yield
    finally:
        stop.set()
        if worker.is_alive():
            worker.join()
        if resized or terminal_size() != (width, height):
            progress("")  # Avoid erasing history after the terminal reflows.
        elif fixed:
            # Clear the two temporary rows and remove the inserted header.
            print(f"\r\x1b[2K\x1b[A\x1b[2K\x1b[H\x1b[M\x1b[{height - 2};1H",
                  end="", file=stream, flush=True)
        else:
            print("\r" + " " * (len(line) + 1) + "\r", end="", file=stream, flush=True)
    if keep:
        progress(label + "...")

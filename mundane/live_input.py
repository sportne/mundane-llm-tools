"""One text slot and one editable line during fixed-terminal chat waits.

Only the spinner reads keys during a wait. The turn owner joins it before
using a model decision, displaying an approval or returning to the prompt.
"""

import _thread
import threading
import time
from contextlib import contextmanager
from itertools import cycle, islice

from .chat import amend_question
from .diagnostics import redact
from .keyboard import keyboard
from .menu import draw, edit, visible_input, write
from .terminal import banner, progress, terminal_size


class LiveInput:
    def __init__(self, credentials):
        self.credentials = credentials
        # The spinner edits the pending slot while the owner polls for a steer.
        self.lock = threading.Lock()
        self.applying = self.after_tools = False
        self.agent_stop = None
        self.preview = None
        self.activity = []
        self.reading = False
        self.started = time.monotonic()
        self.line = ("", 0)
        self.partial = {}
        self.pending = None
        self.steering = self.final_next = False
        self.notice = ""

    def start(self, question):
        self.question = question
        self.started = time.monotonic()
        self.preview = None
        self.activity.clear()
        self.steering = self.after_tools = self.applying = False
        self.agent_stop = None
        self.notice = ""

    def send(self):
        _, text = self.pending
        progress("> " + redact(text, self.credentials))
        self.pending = None
        return text

    def send_blocker(self, worker, must_save):
        if self.pending[0] == "steer":
            return "Use /unqueue then retry the direction manually."
        if worker and worker.uncertain:
            return "Use /unqueue then verify the worker write with read_file."
        if must_save:
            return "Use /save before sending or /unqueue to discard."

    def hold(self):
        self.applying = False
        if not self.pending:
            return
        kind, text = self.pending
        if kind == "steer":
            progress("Direction not applied. Held for review: " + redact(text, self.credentials))
        else:
            progress("Held for review: " + redact(text, self.credentials))

    def open_round(self, step, final_next):
        self.steering = True
        self.after_tools = False
        self.agent_stop = None
        self.final_next = final_next

    def open_tools(self, step, final_next):
        self.open_round(step, final_next)
        self.after_tools = True

    def open_agents(self, step, final_next, stop):
        self.open_round(step, final_next)
        self.agent_stop = stop

    def claim_steer(self):
        with self.lock:
            if self.pending and self.pending[0] == "steer":
                self.applying = True
                return True
            return False

    def take_steer(self, *, translating=False):
        self.agent_stop = None
        if self.claim_steer():
            self.steering = False
            return self.pending[1]
        self.steering = translating

    def steered(self, question, timestamp):
        self.applying = False
        self.question = question
        _, text = self.pending
        self.pending = None
        progress("Added direction: " + redact(text, self.credentials))

    def submit(self):
        with self.lock:
            if self.applying:
                return
            self._submit()

    def _submit(self):
        text = self.line[0].strip()
        if text == "/unqueue":
            self.notice = "Removed." if self.pending else "Nothing pending."
            self.pending = None
        elif self.pending:
            self.notice = "Slot full. Ctrl+U clears this line. /unqueue removes the pending message."
            return
        elif text:
            action = "queue"
            if text.startswith("/steer ") and self.steering:
                action, text = "steer", text[7:].strip()
            elif text.startswith("//"):
                text = text[1:]
            elif text.startswith("/"):
                self.notice = ("Use /steer TEXT or // for a literal slash." if self.steering
                               else "Steering unavailable. Enter queues text.")
                return
            combined = amend_question(self.question, text) if action == "steer" else text
            if len(combined.encode()) > 256 * 1024:
                self.notice = "Question too long. Shorten it to 256 KiB."
                return
            self.pending = action, text
            if action == "steer" and self.agent_stop is not None:
                self.agent_stop.set()
                self.applying = True
        self.line = ("", 0)

    def hint(self):
        if self.applying:
            return "Applying direction..."
        if self.notice:
            return self.notice
        if self.pending:
            action, text = self.pending
            label = "Steering" if action == "steer" else "Queued"
            if action == "steer" and self.after_tools:
                label = "Steering after tools"
            return f"{label}  /unqueue removes  |  " + redact(text, self.credentials)
        hint = "Enter queues"
        if self.steering:
            hint += "   /steer TEXT"
            if self.agent_stop is not None:
                hint += " interrupts agents"
            elif self.after_tools:
                hint += " after tools"
            if self.final_next:
                hint += " (answer only)"
        return hint + "   Ctrl+C stops"

    def poll(self, keys):
        # Yield to the owner between chunks even under a continuous paste.
        for key in islice(keys, 512):
            if key is None:
                break
            if key in ("\x03", "\x04", "\x1a"):
                raise EOFError
            self.notice = ""
            if key in ("\n", "\r"):
                self.submit()
            else:
                self.line = edit(*self.line, key)

    def show_preview(self, text, kind):
        # The network owner replaces one immutable value. Only the spinner draws.
        clean = "".join(c if c.isprintable() else " " for c in text)
        self.preview = (kind, clean) if clean or kind == "thinking" else None

    def report(self, text):
        self.activity = [*self.activity[-2:], text]

    def footer(self, label, frame, width, rows):
        status = f"{frame} {label}   {int(time.monotonic() - self.started)}s"
        preview = None if self.applying else self.preview
        lines = []
        if preview:
            kind, text = preview
            if kind == "thinking":
                status = status.replace("Waiting for model", "Thinking")
            else:
                head = {"draft": "Draft", "commentary": "Update", "summary": "Summary"}[kind] + "  "
                status = status.replace("Waiting for model", "Responding" if kind == "draft" else "Thinking")
                # Keep words together while clipping wide characters by terminal cells.
                text = text.strip()
                for _ in range(min(3, rows - 3)):
                    segment, _ = visible_input(text, len(text), width - len(head) - 1)
                    if not segment:
                        break
                    if segment != text and not text[-len(segment)-1].isspace() and " " in segment:
                        segment = segment.partition(" ")[2]
                    lines.insert(0, segment)
                    text = text[:len(text) - len(segment)].rstrip()
                if lines:
                    lines = [head + lines[0], *(" " * len(head) + line for line in lines[1:])]
        space = rows - 3 - len(lines)
        recent = self.activity[-space:] if space else []
        return [""] * (space - len(recent)) + recent + [status, *lines, self.hint()]

    @contextmanager
    def wait(self, label):
        size = terminal_size()
        rows = min(7, max(3, size[1] // 3))
        fixed = banner(rows=rows, size=size)
        stop = threading.Event()
        interrupted = False

        def display(frame):
            width, height = terminal_size()
            if height >= 3 and width >= 6:
                count = min(rows, height)
                draw(*self.line, self.footer(label, frame, width, count), width, height)

        def spin():
            nonlocal interrupted
            try:
                for frame in cycle("|/-\\"):
                    for _ in range(4):
                        if stop.wait(0.03):
                            return
                        self.poll(keys)
                    display(frame)
            except (EOFError, OSError, ValueError):
                # A disconnected terminal must not let a pending action run.
                with self.lock:
                    interrupted = True
                    if not stop.is_set():
                        if self.agent_stop is not None:
                            self.agent_stop.set()
                        _thread.interrupt_main()

        with keyboard(polling=True, partial=self.partial) as keys:
            display("|")
            worker = threading.Thread(target=spin, daemon=True)
            try:
                worker.start()
                yield
            finally:
                # Serialize shutdown with interrupt_main. An EOF delivered as
                # the owner leaves the wait must not strand the footer.
                try:
                    with self.lock:
                        stop.set()
                    if worker.is_alive():
                        worker.join()
                finally:
                    stop.set()
                    self.preview = None
                    if fixed and size == terminal_size():
                        row = size[1] - rows + 1
                        write(f"\x1b[{row};1H\x1b[J\x1b[H\x1b[M\x1b[{row-1};1H")
                    else:
                        progress("")
            # A read can fail while the owner is joining the spinner. Use the
            # normal interruption path even if no signal was delivered so an
            # in-flight worker write is treated as uncertain.
            if interrupted:
                raise KeyboardInterrupt
            try:
                # Include Enter even for replies faster than one spinner tick.
                self.poll(keys)
            except (EOFError, OSError, ValueError):
                raise KeyboardInterrupt from None

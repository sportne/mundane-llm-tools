"""One text slot and one editable line during fixed-terminal chat waits.

Only the spinner reads keys during a wait. The turn owner joins it before
using a model decision, displaying an approval or returning to the prompt.
"""

import _thread
import threading
from contextlib import contextmanager
from itertools import cycle, islice

from .chat import amend_question
from .diagnostics import redact
from .keyboard import keyboard
from .menu import draw, edit, write
from .terminal import banner, progress, terminal_size


class LiveInput:
    def __init__(self, credentials):
        self.credentials = credentials
        self.line = ("", 0)
        self.partial = {}
        self.pending = None
        self.steering = self.final_next = False
        self.notice = ""

    def start(self, question):
        self.question = question
        self.steering = False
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
            return "Use /unqueue then verify the SSH write with read_file."
        if must_save:
            return "Use /save before sending or /unqueue to discard."

    def hold(self):
        if not self.pending:
            return
        kind, text = self.pending
        if kind == "steer":
            progress("Direction not applied. Held for review: " + redact(text, self.credentials))
        else:
            progress("Held for review: " + redact(text, self.credentials))

    def open_round(self, step, final_next):
        self.steering = True
        self.final_next = final_next

    def take_steer(self, *, translating=False):
        if self.pending and self.pending[0] == "steer":
            self.steering = False
            return self.pending[1]
        self.steering = translating

    def steered(self, question):
        self.question = question
        _, text = self.pending
        self.pending = None
        progress("Added direction: " + redact(text, self.credentials))

    def submit(self):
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
        self.line = ("", 0)

    def hint(self):
        if self.notice:
            return self.notice
        if self.pending:
            action, text = self.pending
            label = "Steering" if action == "steer" else "Queued"
            return f"{label}  /unqueue removes  |  " + redact(text, self.credentials)
        hint = "Enter queues"
        if self.steering:
            hint += "   /steer TEXT" + (" (answer only)" if self.final_next else "")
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

    @contextmanager
    def wait(self, label):
        size = terminal_size()
        fixed = banner(rows=3, size=size)
        stop = threading.Event()
        interrupted = False

        def display(frame):
            width, height = terminal_size()
            if height >= 3 and width >= 6:
                draw(*self.line, [frame + " " + label, self.hint()], width, height)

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
                interrupted = True
                if not stop.is_set():
                    _thread.interrupt_main()

        with keyboard(polling=True, partial=self.partial) as keys:
            display("|")
            worker = threading.Thread(target=spin, daemon=True)
            try:
                worker.start()
                yield
            finally:
                stop.set()
                if worker.is_alive():
                    worker.join()
                if fixed and size == terminal_size():
                    row = size[1] - 2
                    write(f"\x1b[{row};1H\x1b[J\x1b[H\x1b[M\x1b[{row-1};1H")
                else:
                    progress("")
            # A read can fail while the owner is joining the spinner. Use the
            # normal interruption path even if no signal was delivered so an
            # in-flight SSH write is treated as uncertain.
            if interrupted:
                raise KeyboardInterrupt
            try:
                # Include Enter even for replies faster than one spinner tick.
                self.poll(keys)
            except (EOFError, OSError, ValueError):
                raise KeyboardInterrupt from None

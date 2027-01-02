"""Route a turn's feedback and cooperative stops to the active interface."""

import time
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from threading import Event

from . import terminal


class Cancelled(KeyboardInterrupt):
    """Follow existing interruption cleanup without signalling the process."""


class NotDispatched(Cancelled):
    """Stopped before the operation could have reached the host."""


class Superseded(Exception):
    """Only the current decision was interrupted. The enclosing turn continues."""


_output = ContextVar("output", default=terminal)
_stop = ContextVar("stop", default=None)
_chat = ContextVar("chat", default=None)
request_context = ContextVar("request_context", default=None)


@contextmanager
def request_phase(phase, **sizes):
    token = request_context.set(dict(phase=phase, **sizes))
    try:
        yield
    finally:
        request_context.reset(token)


class ChildStop(Event):
    """Stop a batch independently, but observe its parent's Stop at every check."""

    def __init__(self):
        super().__init__()
        self.parent = _stop.get()

    def is_set(self):
        return super().is_set() or (self.parent is not None and self.parent.is_set())

    def wait(self, timeout=None):
        # The owner also sets this event on exit to wake any existing waits.
        return self.is_set() or super().wait(timeout)


@contextmanager
def model_step(steering):
    """Expose the live editor only during a chat decision, never during tools."""
    token = _chat.set(steering.controller if steering else None)
    try:
        yield
    finally:
        _chat.reset(token)


def chat_controller():
    return _chat.get()


def check_steer():
    check_cancelled()
    controller = chat_controller()
    if controller and controller.claim_steer():
        raise Superseded


def preview(text, kind="draft"):
    controller = chat_controller()
    if controller:
        controller.show_preview(text, kind)


@contextmanager
def using(output, stop):
    destination = _output.set(output)
    event = _stop.set(stop)
    try:
        yield
    finally:
        _stop.reset(event)
        _output.reset(destination)


def check_cancelled(error=Cancelled):
    stop = _stop.get()
    if stop is not None and stop.is_set():
        raise error


def pause(delay):
    stop = _stop.get()
    if stop is None:
        time.sleep(delay)
    elif stop.wait(delay):
        raise Cancelled


def show_answer(text):
    _output.get().show_answer(text)


def progress(text):
    _output.get().progress(text)


def notice(text):
    """Report cleanup problems even after Stop or outside an interactive job."""
    getattr(_output.get(), "notice", terminal.progress)(text)


def write_result(text, *, failed=False):
    """Report completed writes even when a stop arrived during file I/O."""
    output = _output.get()
    if output is terminal:
        terminal.progress("Tool request failed." if failed else text)
    else:
        output.write_result(text, failed=failed)


def command_result(text, status):
    """Keep command outcomes separate from file changes, including after Stop."""
    report = getattr(_output.get(), "command_result", None)
    if report:
        report(text, status)
    else:
        write_result(text)


def tool_started(name, message, *, writes, operation=None):
    output = _output.get()
    output.tool_started(name, message)
    if operation is not None and hasattr(output, "begin_operation"):
        output.begin_operation(operation)
    if output is terminal and not writes:
        return terminal.reading_tool(message)
    return nullcontext()


def activity(message, tool=None):
    """Transient status. Keep warnings and write receipts on the durable path."""
    output = _output.get()
    if output is terminal:
        terminal.activity(message)
    elif tool:
        output.progress(message, tool)
    else:
        output.progress(message)


def track_context(client, messages, tools):
    output = _output.get()
    if output is terminal:
        terminal.track_context(client.model, messages, tools, client.history_tokens)
    else:
        output.track_context(client.model, messages, tools)


def waiting(label, *, keep=False):
    check_cancelled()
    return _output.get().waiting(label, keep=keep)


def timed(event, label):
    """Report named stages for controllers that collect diagnostics."""
    diagnostics = getattr(_output.get(), "diagnostics", None)
    return diagnostics.timed(event, label) if diagnostics else nullcontext()

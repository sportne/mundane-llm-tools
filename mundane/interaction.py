"""Route a turn's feedback and cooperative stops to the active interface."""

import time
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

from . import terminal


class Cancelled(KeyboardInterrupt):
    """Follow existing interruption cleanup without signalling the process."""


class NotDispatched(Cancelled):
    """Stopped before the operation could have reached the host."""


_output = ContextVar("output", default=terminal)
_stop = ContextVar("stop", default=None)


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


def write_result(text, *, failed=False):
    """Report completed writes even when a stop arrived during file I/O."""
    output = _output.get()
    if output is terminal:
        terminal.progress("Tool request failed." if failed else text)
    else:
        output.write_result(text, failed=failed)


def tool_started(name, message):
    _output.get().tool_started(name, message)


def track_context(model, messages, tools):
    _output.get().track_context(model, messages, tools)


def waiting(label, *, keep=False):
    check_cancelled()
    return _output.get().waiting(label, keep=keep)


def timed(event, label):
    """Report named stages for controllers that collect diagnostics."""
    diagnostics = getattr(_output.get(), "diagnostics", None)
    return diagnostics.timed(event, label) if diagnostics else nullcontext()

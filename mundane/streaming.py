"""Bound model replies and decode opt-in streams without running partial calls.

The transfer worker owns the parser. Only the caller sampling its immutable
preview can update the UI, so a cancelled transfer cannot touch a later job.
"""

import http.client
import io
import json
import re

from . import interaction
from .diagnostics import redact
from .tools import message_text, reject_duplicates, unpack_call


MAX_BYTES = 32 * 1024 * 1024
MAX_PREVIEW_SOURCE = 32768
INVALID = "Invalid or interrupted model stream. Check the endpoint or set stream = false."


class UnsupportedStream(Exception):
    """An explicit parameter rejection before the endpoint began a response."""


def unsupported(detail):
    try:
        error = json.loads(detail)["error"]
    except (KeyError, TypeError, ValueError, RecursionError):
        return False
    if not isinstance(error, dict):
        return False
    if (error.get("param") in ("stream", "stream_options", "stream_options.include_usage")
            and error.get("code") in ("unsupported_parameter", "unsupported_value", "unknown_parameter")):
        return True
    message = error.get("message")
    return isinstance(message, str) and bool(re.fullmatch(
        r"(?:streaming|stream(?:_options)?)(?: is)? (?:not supported|unsupported)\.?", message, re.I))


def read_buffered(response):
    """Bound a JSON reply even when the server omits Content-Length."""
    too_large = "Model response exceeds 32 MiB."
    if (getattr(response, "length", None) or 0) > MAX_BYTES:
        raise RuntimeError(too_large)
    # A single read(MAX_BYTES + 1) can allocate 32 MiB for a tiny reply.
    data = io.BytesIO()
    remaining = MAX_BYTES
    while chunk := response.read(min(65536, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise RuntimeError(too_large)
        data.write(chunk)
    if getattr(response, "length", 0):
        raise http.client.IncompleteRead(data.getvalue())
    return data.getvalue()


def events(response):
    """Bound the wire size, including comments, multiline events and unterminated lines."""
    remaining = MAX_BYTES
    parts = []
    while line := response.readline(remaining + 1):
        remaining -= len(line)
        if remaining < 0:
            raise ValueError
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            parts.append(line[5:].removeprefix(b" "))
        elif not line and parts:
            data = b"\n".join(parts)
            parts.clear()
            if data == b"[DONE]":
                break
            event = json.loads(data.decode("utf-8"), object_pairs_hook=reject_duplicates)
            if not isinstance(event, dict) or "error" in event:
                raise ValueError
            yield event
    else:
        raise ValueError  # EOF without the protocol's terminal event.


def add_call(calls, part):
    """Only arguments are fragments. Refuse conflicting call identities."""
    if not isinstance(part, dict):
        raise ValueError
    index = part.get("index")
    if type(index) is not int or not 0 <= index <= len(calls):
        raise ValueError
    if index == len(calls):
        calls.append({"function": {}})
    call = calls[index]
    function = part.get("function", {})
    if not isinstance(function, dict):
        raise ValueError
    for source, destination in ((part, call), (function, call["function"])):
        for key, value in source.items():
            if key in ("index", "function") or value is None:
                continue
            if key == "arguments":
                if not isinstance(value, str):
                    raise ValueError
                destination.setdefault(key, []).append(value)
            elif destination.setdefault(key, value) != value:
                raise ValueError


class Stream:
    def __init__(self, responses, display, summaries, secrets):
        self.responses = responses
        self.summaries = summaries
        self.secrets = secrets
        self.hidden = display == "activity"
        self.latest = self.shown = ("", "draft")

    def hide(self):
        self.hidden = True
        self.latest = ("", "draft")

    def update(self, delta, kind="draft"):
        if self.hidden:
            return
        previous, label = self.latest
        if not self.responses and previous and kind == "thinking":
            # A reasoning field can be interleaved with ordinary text. Keep
            # the entire public prefix for split credential/header checks.
            return
        if len(delta) > MAX_PREVIEW_SOURCE:
            self.hide()
            return
        # Removing a control can itself join two parts of a secret.
        delta = "".join(c for c in delta if c.isprintable() or c in "\n\t")
        text = previous + delta if label == kind else delta
        # Keep a bounded source for redaction. Never trim through a header,
        # token or inline reasoning tag to recover space.
        if len(text) > MAX_PREVIEW_SOURCE or re.search(r"<(?:think|reasoning)\b", text, re.I):
            self.hide()
        else:
            self.latest = text, kind

    def publish(self):
        """Called by the owner. Credentials are non-whitespace strings and
        may straddle any number of deltas, so hold the last unfinished word.
        """
        snapshot = self.latest
        if snapshot == self.shown:
            return
        self.shown = snapshot
        text, kind = snapshot
        if text and not text[-1].isspace():
            parts = text.rsplit(None, 1)
            text = parts[0] if len(parts) == 2 else ""
        interaction.preview(redact(text, self.secrets)[-1200:], kind)

    def read(self, response):
        # After a 2xx, even a socket failure must bypass ordinary HTTP retries.
        try:
            headers = getattr(response, "headers", {})
            content_type = headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type == "application/json":
                return json.loads(read_buffered(response), object_pairs_hook=reject_duplicates)
            if content_type != "text/event-stream":
                raise ValueError
            chunks = events(response)
            return self.responses_result(chunks) if self.responses else self.chat_result(chunks)
        except (OSError, http.client.HTTPException, TypeError, ValueError, RecursionError, RuntimeError):
            raise RuntimeError(INVALID) from None

    def chat_result(self, chunks):
        text, calls = [], []
        finish = usage = None
        for chunk in chunks:
            choices = chunk.get("choices")
            if chunk.get("usage") is not None:
                usage = chunk["usage"]
            if choices == [] and (isinstance(chunk.get("usage"), dict) or "prompt_filter_results" in chunk):
                continue
            if finish or not isinstance(choices, list) or len(choices) != 1:
                raise ValueError
            choice = choices[0]
            if (not isinstance(choice, dict) or type(choice.get("index", 0)) is not int
                    or choice.get("index", 0) != 0):
                raise ValueError
            finish = choice.get("finish_reason")
            delta = choice.get("delta")
            if (not isinstance(delta, dict) or delta.get("role", "assistant") != "assistant"
                    or delta.get("function_call") or finish not in (None, "stop", "tool_calls")):
                raise ValueError
            if delta.get("tool_calls") is not None:
                if not isinstance(delta["tool_calls"], list):
                    raise ValueError
                if delta["tool_calls"]:
                    self.hide()
                for part in delta["tool_calls"]:
                    add_call(calls, part)
            if delta.get("reasoning") or delta.get("reasoning_content") or delta.get("thinking"):
                self.update("", "thinking")
            if content := message_text(delta.get("content")):
                text.append(content)
                self.update(content)
        if finish is None or (finish == "tool_calls") != bool(calls):
            raise ValueError
        message = dict(role="assistant", content="".join(text) if text else None)
        if calls:
            for call in calls:
                fn = call["function"]
                if "arguments" in fn:
                    fn["arguments"] = "".join(fn["arguments"])
                unpack_call(call)
            message["tool_calls"] = calls
        return dict(choices=[dict(message=message, finish_reason=finish)], usage=usage)

    def responses_result(self, chunks):
        # The terminal event is authoritative, including replay order, encrypted
        # reasoning, tool calls and usage. Earlier events only drive previews.
        kind = "draft"
        for event in chunks:
            name = event.get("type")
            if name == "response.completed":
                result = event.get("response")
                if not isinstance(result, dict) or result.get("status") != "completed":
                    raise ValueError
                return result
            if name in ("response.failed", "response.incomplete", "error"):
                raise ValueError
            if name == "response.output_item.added":
                item = event.get("item")
                if not isinstance(item, dict):
                    raise ValueError
                if item.get("type") == "message" and item.get("role") == "assistant":
                    kind = "commentary" if item.get("phase") == "commentary" else "draft"
                elif item.get("type") == "reasoning":
                    self.update("", "thinking")
                else:
                    self.hide()
            elif name == "response.function_call_arguments.delta":
                self.hide()
            elif name == "response.output_text.delta" or (
                    self.summaries and name == "response.reasoning_summary_text.delta"):
                if not isinstance(event.get("delta"), str):
                    raise ValueError
                self.update(message_text(event["delta"]), kind if name == "response.output_text.delta" else "summary")
        raise ValueError

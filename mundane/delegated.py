"""Translate one text decision. The normal agent loop still executes the tool."""

import json
import re

from .prompts import DELEGATED, TRANSLATE
from .tools import ARGUMENTS


CLARIFY = "No tool ran. Give one unambiguous REQUEST with exact arguments, then stop. Or give a final ANSWER."


def instructions(schemas):
    descriptions = [json.dumps(t["function"], ensure_ascii=False) for t in schemas]
    return DELEGATED + "\n" + "\n".join(descriptions)


def has_tool_request(text, schemas):
    # An ordinary example such as "Request: GET /health" is not a tool call.
    names = {schema["function"]["name"] for schema in schemas}
    labels = re.findall(r"\bREQUEST\s*:\s*(\w+)\s*(\{?)", text, re.I)
    return any(brace or name.lower() in names for name, brace in labels)


def named_request(text):
    """Return the requested tool, its arguments and whether it is the entire decision."""
    match = re.search(r"\bREQUEST\s*:\s*(\w+)\s*(?=\{)", text, re.I)
    if not match:
        return None, None, False
    try:
        values, end = ARGUMENTS.raw_decode(text, match.end())
    except ValueError:
        return match[1], None, False
    complete = not text[:match.start()].strip() and text[end:].strip().upper() in ("", "END_REQUEST")
    return match[1], values, complete


def translate(translator, message, schemas):
    """Return the original answer, one native call, or a clarification request."""
    text = message.get("content")
    if message.get("tool_calls") or not isinstance(text, str) or not text.strip():
        return "clarify", CLARIFY
    # Labels inside a complete request's JSON strings are ordinary file content.
    _, _, has_request = named_request(text)
    answer = None
    if not has_request:
        requests = re.findall(r"(?i)\bREQUEST\s*:", text)
        has_request = has_tool_request(text, schemas)
        answer = re.search(r"\bANSWER\s*:\s*(.*)", text, re.I | re.S)
        if (len(requests) > 1 or re.search(r"(?im)^\s*Tool result for ", text)
                or (has_request and answer)):
            return "clarify", CLARIFY
    prompt = [{"role": "system", "content": TRANSLATE},
              {"role": "user", "content": text}]
    try:
        reply = translator.complete(prompt, schemas)
    except RuntimeError as error:
        raise RuntimeError(f"Translator failed: {error}") from None

    calls = reply.get("tool_calls") or []
    label = str(reply.get("content") or "").strip().upper()
    if not calls and label == "ANSWER" and not has_request:
        return "answer", answer[1] if answer else text
    if (not answer and isinstance(calls, list) and len(calls) == 1
            and label not in ("ANSWER", "CLARIFY")):
        return "call", calls[0]
    return "clarify", CLARIFY


def check_arguments(text, values, tool, *, require_exact=False):
    """Default values can be omitted. Other values must come from the decision."""
    name, requested, complete = named_request(text)
    if require_exact and not complete:
        raise ValueError("Automatic writes require one REQUEST with the tool name and exact JSON arguments.")
    if name and name != tool.name:
        raise ValueError("Tool differs from the request. Restate a single action.")
    if requested is not None:
        if tool.validate(requested) != tool.validate(values):
            raise ValueError("Arguments were inconsistent. Restate the exact request.")
        return
    for name, value in values.items():
        if getattr(tool.input_model, name, None) == value:
            continue
        literal = json.dumps(value, ensure_ascii=False)
        if literal in text or (isinstance(value, str) and value and value in text):
            continue
        raise ValueError(f"Specify {name} explicitly before requesting this action.")

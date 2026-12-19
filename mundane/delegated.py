"""Translate one text decision. The normal agent loop still executes the tool."""

import json
import re
import sys

from .prompts import DELEGATED, TRANSLATE


CLARIFY = "No tool ran. Give one unambiguous REQUEST with exact arguments, then stop. Or give a final ANSWER."


def instructions(schemas):
    descriptions = [json.dumps(t["function"], ensure_ascii=False) for t in schemas]
    return DELEGATED + "\n" + "\n".join(descriptions)


def translate(translator, message, schemas):
    """Return the original answer, one native call, or a clarification request."""
    text = message.get("content")
    if message.get("tool_calls") or not isinstance(text, str) or not text.strip():
        return "clarify", CLARIFY
    requests = re.findall(r"(?i)\bREQUEST\s*:", text)
    if (len(requests) > 1 or re.search(r"(?im)^\s*Tool result for ", text)
            or (requests and re.search(r"(?i)\bANSWER\s*:", text))):
        return "clarify", CLARIFY
    prompt = [{"role": "system", "content": TRANSLATE},
              {"role": "user", "content": text}]
    print("Translating decision...", file=sys.stderr, flush=True)
    try:
        reply = translator.complete(prompt, schemas)
    except RuntimeError as error:
        raise RuntimeError(f"Translator failed: {error}") from None

    calls = reply.get("tool_calls") or []
    label = str(reply.get("content") or "").strip().upper()
    answer = re.search(r"\bANSWER\s*:\s*(.+)", text, re.I | re.S)
    if not calls and label == "ANSWER" and not requests:
        return "answer", answer[1] if answer else text
    if (not answer and isinstance(calls, list) and len(calls) == 1
            and label not in ("ANSWER", "CLARIFY")):
        return "call", calls[0]
    return "clarify", CLARIFY


def check_arguments(text, values, tool):
    """Default values can be omitted. Other values must come from the decision."""
    request = re.search(r"\bREQUEST\s*:\s*(\w+)\s*(\{.*)", text, re.I | re.S)
    if request:
        if request[1] != tool.name:
            raise ValueError("Tool differs from the request. Restate a single action.")
        try:
            requested, _ = json.JSONDecoder().raw_decode(request[2])
        except ValueError:
            pass  # Malformed text may still express a clear intent.
        else:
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

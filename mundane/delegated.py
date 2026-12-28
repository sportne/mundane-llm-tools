"""Ask a tool-capable model to interpret one text-only assistant response.

The translator starts fresh with the latest response and allowed schemas.
It can identify an answer, return ordered calls or ask for clarification.
The primary retains the conversation, and the shared agent loop checks and
executes calls. Only the answer-only round in chat and commit review
bypasses the translator. A port stage still needs its submission tool.
"""

import json
import re

from .prompts import DELEGATED, TRANSLATE


STOP = ["END_REQUEST", "\nTool result for "]
CLARIFY = "No tool ran. Give unambiguous requests with all required arguments or a final ANSWER."


def instructions(schemas):
    descriptions = [json.dumps(t["function"], ensure_ascii=False) for t in schemas]
    return DELEGATED + "\n" + "\n".join(descriptions)


def has_tool_request(text, schemas):
    # An ordinary example such as "Request: GET /health" is not a tool call.
    names = {schema["function"]["name"] for schema in schemas}
    labels = re.findall(r"\bREQUEST\s*:\s*(\w+)\s*(\{?)", text, re.I)
    return any(brace or name.lower() in names for name, brace in labels)


def translate(translator, message, schemas):
    """Return the original answer, an ordered list of native calls, or a clarification request."""
    text = message.get("content")
    if message.get("tool_calls") or not isinstance(text, str) or not text.strip():
        return "clarify", CLARIFY
    prompt = [{"role": "system", "content": TRANSLATE},
              {"role": "user", "content": text}]
    try:
        reply = translator.complete(prompt, schemas)
    except RuntimeError as error:
        raise RuntimeError(f"Translator failed: {error}") from None

    calls = reply.get("tool_calls") or []
    label = reply.get("content") or ""
    if not isinstance(label, str):
        return "clarify", CLARIFY
    label = label.strip().upper()
    if calls and isinstance(calls, list) and label not in ("ANSWER", "CLARIFY"):
        return "calls", calls
    if not calls and label == "ANSWER":
        return "answer", re.sub(r"^\s*ANSWER\s*:\s*", "", text, flags=re.I)
    return "clarify", CLARIFY

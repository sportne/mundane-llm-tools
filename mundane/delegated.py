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
from .tools import ARGUMENTS, unpack_call


STOP = ["END_REQUEST", "\nTool result for "]
CLARIFY = "No tool ran. Give unambiguous requests with all required arguments or a final ANSWER."


def instructions(schemas):
    descriptions = [json.dumps(t["function"], ensure_ascii=False) for t in schemas]
    return DELEGATED + "\n" + "\n".join(descriptions)


def has_tool_request(text, schemas, *, line_start=False, readers=None):
    # Catch malformed argument objects too, but allow HTTP examples such
    # as "Request: GET /health" and "Request: GET {base}/health".
    names = {schema["function"]["name"] for schema in schemas}
    if readers is not None:
        # Native children can quote examples. Reject an actual request at
        # the start or a complete protocol envelope after a preamble.
        if re.search(r"(?im)^[ \t]*REQUEST\s*:", text) and re.search(r"(?i)\bEND_REQUEST\s*\Z", text):
            return True
        names.update(readers)
        prefix = r"\A\s*"
    else:
        prefix = r"^[ \t]*" if line_start else r"\b"
    labels = re.findall(prefix + r'REQUEST\s*:\s*([\w-]+)\s*(\{(?![\w.-]+\}/))?', text, re.I | re.M)
    return any(brace or name.lower() in names for name, brace in labels)


def requested_commands(text, calls, commands):
    """Before any side effect, require one explicit, ordered batch for project commands."""
    try:
        batch = [unpack_call(call) for call in calls]
        if not any(name in commands for _, name, _ in batch):
            return True  # Other tools still accept ordinary prose.
        # Preserve indentation so Markdown code examples cannot authorize commands.
        lines = [line for line in text.splitlines() if line.strip()]
        if lines and lines[-1].strip() == "END_REQUEST":
            lines.pop()
        if len(lines) != len(batch):
            return False
        for line, (_, name, raw) in zip(lines, batch):
            match = re.fullmatch(r" {0,3}REQUEST:\s*([\w-]+)\s+(\{.*\})\s*", line)
            if not match or match[1] != name:
                return False
            if not isinstance(arguments := ARGUMENTS.decode(match[2]), dict):
                return False
            if name in commands and (arguments or ARGUMENTS.decode(raw) != {}):
                return False
    except (ValueError, RuntimeError, RecursionError):
        return False
    return True


def translate(translator, message, schemas, *, commands=()):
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
    explicit_answer = re.match(r"\s*ANSWER\s*:", text, re.I)
    if calls and not explicit_answer and isinstance(calls, list) and label not in ("ANSWER", "CLARIFY"):
        if commands and not requested_commands(text, calls, commands):
            return "clarify", (CLARIFY + " For project commands send only REQUEST lines in order, "
                               "one per action, with {} for each command and no commentary.")
        return "calls", calls
    if not calls and label == "ANSWER":
        # The translator can miss a request after a prose preamble.
        # Preserve examples inside explicitly labelled answers.
        if not explicit_answer and has_tool_request(text, schemas, line_start=True):
            return "clarify", CLARIFY
        return "answer", re.sub(r"^\s*ANSWER\s*:\s*", "", text, flags=re.I)
    return "clarify", CLARIFY

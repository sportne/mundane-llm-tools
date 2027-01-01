"""Select visible background from the lead's working conversation, once per assignment."""

import json

from .context import combined_question, dialogue, starts_turn, turn_question
from .diagnostics import redact


def validate_context(context, context_turns):
    if context not in ("none", "current", "recent", "full"):
        raise ValueError("Choose parent context none, current, recent or full.")
    if type(context_turns) is not int or context_turns < 0 or (context == "recent") != (context_turns > 0):
        raise ValueError("Give a positive context_turns only with recent context.")


def available(messages):
    count = 0
    compacted = False
    for _, _, summary in dialogue(messages):
        if summary:
            compacted = True
        else:
            count += 1
    return count, compacted


def background(messages, context, context_turns, secrets, *, direct=False):
    validate_context(context, context_turns)
    if context == "none":
        return ""
    # The current assistant decision can be an untranslated request with no
    # result yet. Exclude the entire unfinished exchange, including sibling jobs.
    current = max(i for i, msg in enumerate(messages) if starts_turn(msg))
    pairs = []
    compacted = False
    if context in ("recent", "full"):
        exchanges = list(dialogue(messages[:current]))
        compacted = any(summary for _, _, summary in exchanges)
        if context == "recent":
            # A possible summary from a legacy save could be an ordinary
            # reply. Never reach further back to replace an omitted turn.
            exchanges = exchanges[-context_turns:]
        for questions, answer, summary in exchanges:
            if not summary:
                question, directions = questions[-1]
                text = combined_question(question["content"], [d["text"] for d in directions])
                pairs.append({"user": text, "answer": answer["content"]})
    if not direct:
        pairs.append({"user": turn_question(messages[current:])})
    if compacted:
        pairs.insert(0, {"notice": "Earlier dialogue was compacted and is omitted."})
    # The keys are fixed dialogue roles. Only their text can contain credentials.
    shared = [{key: redact(value, secrets) for key, value in pair.items()} for pair in pairs]
    return json.dumps(shared, ensure_ascii=False) if shared else ""

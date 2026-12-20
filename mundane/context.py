"""Fit the next primary request into the context window and token budget.

Keep the current task and latest tool exchange together so the model can
still associate evidence with the request that produced it. Summarize older
messages in bounded chunks. If the server rejects a local estimate, compact
and retry once with the same request settings.
"""

import sys

from .client import ContextTooLarge
from .delegated import STOP
from .prompts import FINAL_ANSWER, REVIEW_SUMMARY, SUMMARY
from .tokens import encoded, estimate


def request_window(model):
    if model.tokens_per_minute:
        return min(model.context_window, model.tokens_per_minute)
    return model.context_window


def history_budget(model):
    window = request_window(model)
    return window - min(window // 5, 2048)


def split_history(messages):
    current = max(i for i, msg in enumerate(messages)
                  if msg["role"] == "user" and msg.get("name") != "tool_result")
    # Pin the current request and the most recent call with all its results.
    last = max((i for i in range(current + 1, len(messages))
                if messages[i]["role"] == "assistant"), default=current + 1)
    older = messages[1:current] + messages[current + 1:last]
    recent = [messages[current], *messages[last:]]
    return older, recent


def compact(client, messages, tools, budget, *, manual=False, review=False):
    """Replace older messages in place only after the summary fits.

    Automatic compaction pins the current question and latest complete
    exchange. Manual /compact runs between turns and can summarize all
    history after the system prompt. Each summary chunk receives the
    previous notes so one large turn can be processed in several requests.
    """
    older, recent = (messages[1:], []) if manual else split_history(messages)
    summary = {"role": "assistant", "content": "Earlier conversation summary:\n"}
    compacted = [messages[0], summary, *recent]
    summary_space = budget - estimate(compacted, tools)
    if not older or summary_space < 128:
        setting = "tokens_per_minute" if request_window(client.model) < client.model.context_window else "context_window"
        raise ContextTooLarge(f"Task and recent results cannot fit. Increase {setting} or narrow the task.")

    print("Summarizing earlier exchanges...", file=sys.stderr, flush=True)
    transcript = encoded(older)
    notes = ""
    # Bound even a single large exchange. Only the summary request sees chunks.
    while transcript:
        prefix = "Earlier notes:\n" + notes + "\nTranscript:\n"
        batch = [{"role": "system", "content": REVIEW_SUMMARY if review else SUMMARY},
                 {"role": "user", "content": prefix}]
        space = budget - estimate(batch, [])
        if space < 128:
            raise ContextTooLarge("Too little context to summarize earlier exchanges.")
        size = space * 2
        batch[1]["content"] = prefix + transcript[:size]
        while estimate(batch, []) > budget:
            size //= 2
            batch[1]["content"] = prefix + transcript[:size]
        transcript = transcript[size:]
        # Reasoning models can spend much of the output budget before emitting notes.
        generation_space = min(2048, request_window(client.model) - estimate(batch, []))
        if not transcript:
            generation_space = min(generation_space, summary_space)
        result = client.complete(batch, [], max_tokens=generation_space)
        notes = result.get("content")
        if not isinstance(notes, str) or not notes.strip() or result.get("tool_calls"):
            raise RuntimeError("Model failed to summarize the conversation.")

    summary["content"] += notes
    if estimate(compacted, tools) > budget:
        raise ContextTooLarge("Summary and task exceed the available context or token budget.")
    messages[:] = compacted


def next_message(client, messages, schemas, *, review=False, final=False):
    budget = history_budget(client.model)
    tools = schemas
    stop = None
    suffix = []
    if final:
        # Only the outgoing request needs the reminder after the evidence.
        tools = []
        suffix = [{"role": "user", "content": FINAL_ANSWER}]
        budget -= estimate(suffix, [])
    elif client.translator:
        # The primary already has tool descriptions in its system prompt.
        tools = []
        stop = STOP
    if estimate(messages, tools) > budget:
        compact(client, messages, tools, budget, review=review)
    try:
        return client.complete(messages + suffix, tools, stop=stop)
    except ContextTooLarge:
        compact(client, messages, tools, budget, review=review)
        try:
            return client.complete(messages + suffix, tools, stop=stop)
        except ContextTooLarge:
            raise ContextTooLarge("Model still rejected the context after compaction. "
                                  "Check context_window or narrow the task.") from None

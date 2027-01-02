"""Fit the next primary request into the context window and token budget.

Keep the current task and latest tool exchange together so the model can
still associate evidence with the request that produced it. Summarize older
messages in bounded chunks. If the server rejects a local estimate, compact
and retry once with the same request settings.
"""

import time
from collections import deque

from . import interaction
from .client import ContextTooLarge, trace_message
from .images import MAX_IMAGES, count_marker
from .interaction import activity
from .message_times import CompactionSummary, now_ms, timestamp
from .delegated import STOP
from .prompts import FINAL_ANSWER, REVIEW_SUMMARY, SUMMARY
from .snapshots import delegated_request
from .tokens import BYTES_PER_TOKEN, context_parts, encoded, estimate, stop_tokens
from .tools import unpack_call


def request_window(model):
    if model.tokens_per_minute:
        return min(model.context_window, model.tokens_per_minute)
    return model.context_window


def history_budget(model):
    window = request_window(model)
    return window * (100 - model.compaction_buffer_percent) // 100


def user_request(message):
    return message["role"] == "user" and message.get("name") != "tool_result"


def starts_turn(message):
    return message["role"] == "user" and not message.get("name")


def dialogue(messages):
    """Yield retained questions and their public answer or compaction summary."""
    questions = []
    for index, message in enumerate(messages):
        if starts_turn(message):
            directions = []
            questions.append((message, directions))
        elif message.get("name") == "steer" and questions:
            directions.append(dict(text=message["content"], sentAt=timestamp(message)))
        elif message["role"] == "assistant" and not message.get("tool_calls"):
            if delegated_request(messages, index):
                continue
            # A summary may have several pinned user instructions before it.
            summary = isinstance(message, CompactionSummary)
            if questions or summary:
                yield questions, message, summary
            questions = []


def combined_question(original, directions, image_count=None):
    """Project chronological directions into one prompt for retries and display."""
    if not directions:
        return original
    if image_count is None:
        # Completed snapshots contain only the marker. Keep it at the very end.
        image_count = next((n for n in range(1, MAX_IMAGES + 1) if original.endswith(count_marker(n))), 0)
    marker = count_marker(image_count)
    separator = "\n\nUpdated user request (overrides conflicting parts above)\n"
    return separator.join([original.removesuffix(marker), *directions]) + marker


def turn_question(messages):
    """The latest task includes all directions, even across completed tool rounds."""
    directions = []
    for message in reversed(messages):
        if starts_turn(message):
            images = getattr(message, "images", ())
            return combined_question(message["content"], directions[::-1], len(images) or None)
        if message.get("name") == "steer":
            directions.append(message["content"])
    raise ValueError("Missing current question.")


def split_history(messages, tools, keep_budget):
    current = max(i for i, msg in enumerate(messages) if starts_turn(msg))
    # Pin the current request, all its directions, and the latest complete batch.
    last = max((i for i in range(current + 1, len(messages))
                if messages[i]["role"] == "assistant"), default=len(messages))
    pins = {i for i in range(current, last) if user_request(messages[i])}
    # Walk back by full rounds in this turn, then by full previous turns.
    # A small budget can limit optional history but never drops the pins.
    cut = last
    pinned = [messages[i] for i in sorted(pins)]
    remaining = keep_budget - estimate([messages[0], *pinned, *messages[last:]], tools)
    for i in range(last - 1, 0, -1):
        if i in pins:
            continue
        remaining -= estimate([messages[i]], [])
        if remaining < 0:
            break
        if starts_turn(messages[i]) or (i > current and messages[i]["role"] == "assistant"):
            cut = i
    older, recent = [], []
    for i in range(1, len(messages)):
        target = recent if i >= cut or i in pins else older
        target.append(messages[i])
    return older, recent


def recent_requests(older, budget):
    """Only retain earlier instructions when the original and its updates fit."""
    requests = []
    complete = 0
    for message in reversed(older):
        if not user_request(message):
            continue
        budget -= estimate([message], [])
        if budget < 0:
            break
        requests.append(message)
        if starts_turn(message):
            complete = len(requests)
    return list(reversed(requests[:complete]))


def summary_transcript(batch):
    """Keep the first full result. A reference must resolve in this request."""
    seen = {}
    transcript = []
    for message in batch:
        is_result = message["role"] == "tool" or message.get("name") == "tool_result"
        if not is_result or "fragment" in message:
            transcript.append(message)
            continue
        text = message["content"]
        if text in seen:
            first = seen[text]
            header = text.partition("\n")[0] + "\n" if message["role"] == "user" else ""
            marker = f"{header}[Same output as result {first}]"
            if len(marker) + len(encoded({"result_id": first})) < len(text):
                transcript[first - 1]["result_id"] = first
                message = dict(message, content=marker)
        else:
            seen[text] = len(transcript) + 1
            message = message.copy()
        transcript.append(message)
    return transcript


def exchanges(messages):
    """Keep a question, the assistant reply and its entire result batch together."""
    group = []
    for message in messages:
        if group and (user_request(message) or
                      (message["role"] == "assistant" and not user_request(group[-1]))):
            yield group
            group = []
        group.append(message)
    if group:
        yield group


def result_sources(request, results):
    """Find the request to repeat alongside each separated result."""
    calls = request.get("tool_calls")
    if calls:
        # Some providers reuse an ID. Consume those calls in execution order.
        by_id = {}
        for call in calls:
            call_id, name, arguments = unpack_call(call)
            by_id.setdefault(call_id, deque()).append(f"Call {call_id} {name} {arguments}")
        sources = []
        for result in results:
            matches = by_id.get(result.get("tool_call_id"))
            sources.append(matches.popleft() if matches else "Tool result")
        return sources

    # Delegated decisions can be prose. Use an individual request line only
    # when the ordered list matches the tools that actually returned results.
    decision = request.get("content") or ""
    lines = []
    for line in decision.splitlines():
        prefix, _, detail = line.strip().partition(" ")
        if prefix in ("REQUEST:", "Called") and detail:
            lines.append(detail.strip())
    headers = [result["content"].partition("\n")[0] for result in results]
    if headers == [f"Tool result for {line.split()[0]}:" for line in lines]:
        return lines
    if len(results) == 1:
        return [decision]
    return headers


def split_message(message):
    """Keep the same source on both halves, including after repeated splits."""
    calls = message.get("tool_calls") or []
    if len(calls) > 1:
        # The assistant's text belongs to the batch and should appear only once.
        return [[dict(message, tool_calls=[call], content=message.get("content") if i == 0 else None)]
                for i, call in enumerate(calls)]

    text = message.get("fragment")
    if text is None:
        text = encoded(message)
    middle = len(text) // 2
    if not middle:
        raise ContextTooLarge("Too little context to summarize this exchange.")
    source = message.get("source", message["role"])
    if calls:
        source = f"Call {calls[0]['id']} {calls[0]['function']['name']}"
    return [[{"role": message["role"], "source": source, "fragment": part}]
            for part in (text[:middle], text[middle:])]


def smaller_groups(group):
    """Separate the question, then the results, before splitting individual messages."""
    if len(group) == 1:
        return split_message(group[0])
    if user_request(group[0]):
        return [group[:1], group[1:]]

    request, *results = group
    sources = result_sources(request, results)
    pieces = [[request]]
    for i, (result, source) in enumerate(zip(results, sources), 1):
        label = f"Result {i}/{len(results)}: {source[:240]}"
        pieces.append([dict(result, source=label)])
    return pieces


def transcript_bytes(transcript):
    """The JSON transcript is escaped again inside the request's content string."""
    return len(encoded(transcript).encode("utf-8"))


def take_batch(pending, max_bytes):
    """Pack whole groups. Only split one that cannot fit in an empty batch."""
    remaining_bytes = max_bytes
    batch = []
    while pending:
        group = pending[0]
        group_bytes = transcript_bytes(encoded(group))
        if group_bytes > max_bytes:
            pending.popleft()
            pending.extendleft(reversed(smaller_groups(group)))
            continue
        if group_bytes > remaining_bytes:
            break
        batch.extend(pending.popleft())
        remaining_bytes -= group_bytes
    return encoded(summary_transcript(batch))


def summarize(client, older, task, summary_space, review):
    """Update the notes one batch at a time, advancing only on a valid response."""
    # Strip replay-only fields before splitting can turn them into plain text.
    older = [trace_message(message) for message in older]
    window_tokens = request_window(client.model)
    # Allow reasoning overhead on short transcripts and scale with longer ones.
    generation_tokens = max(2048, estimate(older, []) // 5)
    if client.model.max_output_tokens:
        generation_tokens = min(generation_tokens, client.model.max_output_tokens)
    pending = deque(exchanges(older))
    system = {"role": "system", "content": REVIEW_SUMMARY if review else SUMMARY}
    notes = ""
    while pending:
        prefix = f"Current task:\n{task}\nEarlier notes:\n{notes}\nTranscript:\n"
        overhead_tokens = estimate([system, {"role": "user", "content": prefix}], [])
        available_tokens = window_tokens - overhead_tokens
        # Leave input room even if the task itself uses most of the window.
        reserve_tokens = min(generation_tokens, window_tokens // 5, available_tokens // 2)
        if reserve_tokens < 1:
            raise ContextTooLarge("Too little context to summarize earlier exchanges.")
        max_bytes = (available_tokens - reserve_tokens) * BYTES_PER_TOKEN
        output_limit = generation_tokens
        for attempt in range(2):
            rest = pending.copy()
            transcript = take_batch(rest, max_bytes)
            batch = [system, {"role": "user", "content": prefix + transcript}]
            # A smaller retry must not spend the freed input space on output.
            output_limit = min(output_limit, window_tokens - estimate(batch, []))
            if not rest:
                output_limit = min(output_limit, summary_space)
            try:
                with interaction.request_phase("summary", batch_tokens=estimate(batch, [])):
                    result = client.complete(batch, [], max_tokens=output_limit)
                break
            except ContextTooLarge as error:
                if attempt:
                    raise
                # Keep the reduced ceiling for later batches in this compaction.
                output_limit = error.max_tokens or output_limit
                generation_tokens = output_limit
                max_bytes = transcript_bytes(transcript) // 2
        notes = result.get("content")
        if not isinstance(notes, str) or not notes.strip() or result.get("tool_calls"):
            raise RuntimeError("Model failed to summarize the conversation.")
        pending = rest
    return notes


def compact(client, messages, tools, budget, *, manual=False, review=False, rejected=False, used=None):
    """Replace older messages in place only after the summary fits.

    Automatic compaction pins the current question and latest complete
    exchange. Manual /compact runs between turns and can summarize all
    history after the system prompt. Each summary chunk receives the
    previous notes so one large turn can be processed in several requests.
    """
    trigger = "manual" if manual else "rejection" if rejected else "budget"
    started = time.monotonic()
    if used is None:
        used = client.history_tokens(messages, tools)
    status = "failed"
    after = None
    before = estimate(messages, tools)
    parts = context_parts(messages, tools) if client.diagnostics.trace else None
    try:
        compacted = shorter_history(client, messages, tools, budget, manual, review,
                                    keep_recent=used > budget and not rejected)
        after = estimate(compacted, tools)
        if manual and after >= used:
            status = "unchanged"
            return False
        if after > budget:
            raise ContextTooLarge("Summary and task exceed the available context or token budget.")
        if after >= used:
            raise ContextTooLarge("Summary did not reduce context. Narrow the task.")
        messages[:] = compacted
        status = "applied"
    finally:
        client.diagnostics.record("compaction", trigger, seconds=time.monotonic() - started,
                                  budget=budget, local_before=before, before=used, after=after, status=status,
                                  parts=parts)
    if not manual:
        activity(f"Context summarized ({used:,} to {after:,} estimated tokens).")
    return True


def shorter_history(client, messages, tools, budget, manual, review, *, keep_recent):
    """Build a candidate without changing the conversation if summarization fails."""
    keep = 0
    if manual:
        older, recent = messages[1:], []
        task = "Prepare for the next user request."
    else:
        # When a provider rejected a request that looked small enough
        # locally, keep only the required messages for the retry.
        keep = budget // 2 if keep_recent else 0
        older, recent = split_history(messages, tools, keep)
        task = turn_question(recent)
    summary = CompactionSummary({"role": "assistant", "content": CompactionSummary.heading}, None)
    compacted = [messages[0], summary, *recent]
    summary_space = budget - estimate(compacted, tools)
    minimum = min(128, client.model.max_output_tokens or 128)
    if not older or summary_space < minimum:
        setting = "tokens_per_minute" if request_window(client.model) < client.model.context_window else "context_window"
        raise ContextTooLarge(f"Task and recent results cannot fit. Increase {setting} or narrow the task.")
    if keep and not review:
        request_budget = min(budget // 10, summary_space - minimum)
        compacted[1:1] = recent_requests(older, request_budget)
        summary_space = budget - estimate(compacted, tools)

    summary["content"] += summarize(client, older, task, summary_space, review)
    summary.timestamp = now_ms()
    return compacted


def next_message(client, messages, schemas, *, review=False, final=False, base_prompt=None):
    budget = history_budget(client.model)
    tools = schemas
    stop = None
    suffix = []
    final_prefix = None
    if final:
        # Verify the complete ordinary request before removing its tools and
        # temporary instructions. This measurement expires on any compaction.
        if messages and messages[0]["role"] == "system" and schemas:
            final_prefix = client.matching_prefix(messages, schemas)
        if base_prompt is not None:
            messages[0] = {"role": "system", "content": base_prompt}
        # Only the outgoing request needs the reminder after the evidence.
        tools = []
        suffix = [{"role": "user", "content": FINAL_ANSWER}]
        budget -= estimate(suffix, [])
    elif client.translator:
        # The primary already has tool descriptions in its system prompt.
        tools = []
        stop = STOP
        budget -= stop_tokens(stop)

    def request(used, max_tokens=None, prefix=None):
        phase = "final" if final else "review" if review else "chat"
        with interaction.request_phase(phase, history_tokens=used, history_budget=budget):
            return client.complete(messages + suffix, tools, stop=stop, max_tokens=max_tokens, chat=True,
                                   final_prefix=prefix)

    used = client.history_tokens(messages, tools)
    if final_prefix:
        # Carrying removed schemas and both prompts can cost more than
        # estimating the actual final history, especially on short turns.
        adjusted = final_prefix.reported + estimate(final_prefix.final_additions(messages), [])
        if adjusted < used:
            used = adjusted
        else:
            final_prefix = None
    if used > budget:
        compact(client, messages, tools, budget, review=review, used=used)
        final_prefix = None
        used = client.history_tokens(messages, tools)
    try:
        return request(used, prefix=final_prefix)
    except ContextTooLarge as error:
        compact(client, messages, tools, budget, review=review, rejected=True, used=used)
        try:
            return request(client.history_tokens(messages, tools), error.max_tokens)
        except ContextTooLarge:
            raise ContextTooLarge("Model still rejected the context after compaction. "
                                  "Check context_window or narrow the task.") from None

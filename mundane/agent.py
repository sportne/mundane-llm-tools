"""One synchronous conversation turn, including any native tool calls."""

import json
import re
import time

from .context import next_message
from .delegated import check_arguments, has_tool_request, instructions, translate
from .diagnostics import redact
from .terminal import progress, tool_started, track_context
from .tools import ARGUMENTS, unpack_call


def tool_activity(name, args, secrets):
    path = getattr(args, "path", "")
    if not path or path == ".":
        return f"Running {name}..."
    path = redact(path, secrets)
    if len(path) > 120:
        path = "..." + path[-117:]
    return f"Running {name} {path!r}"


def finish_turn(client, messages, schemas, review):
    progress("Final round. Answering from available evidence.")
    history = messages.copy()
    if client.translator:
        text = history[0]["content"].removesuffix("\n\n" + instructions(schemas))
        history[0] = {"role": "system", "content": text}
    message = next_message(client, history, [], review=review, final=True)

    content = message.get("content")
    if isinstance(content, str) and client.translator:
        content = re.sub(r"^\s*ANSWER\s*:\s*", "", content, flags=re.I)
    if (message.get("tool_calls") or not isinstance(content, str) or not content.strip()
            or has_tool_request(content, schemas) or re.search(r"(?im)^\s*Tool result for ", content)):
        raise RuntimeError("Model round limit reached without a final answer. Task incomplete.")
    # Keep any compaction but restore the ordinary system prompt.
    messages[1:] = history[1:]
    messages.append({"role": "assistant", "content": content})
    return content


def run_turn(client, messages, tools, context, *, review=False):
    client.diagnostics.turn += 1
    track_context(client.model, messages, tools)
    schemas = [tool.schema() for tool in tools.values()]
    previous = None
    repeats = 0
    limit = client.model.max_rounds
    for step in range(1, limit):
        client.diagnostics.round = step
        message = next_message(client, messages, [] if client.translator else schemas, review=review)
        calls = message.get("tool_calls") or []
        content = message.get("content")
        if client.translator:
            decision, value = translate(client.translator, message, schemas)
            if decision == "answer":
                content = value
            elif decision == "clarify":
                progress("Requesting clarification from reasoning model...")
                # Never replay simulated results as evidence on the next round.
                messages.append({"role": "assistant", "content": "[Unclear decision discarded]"})
                messages.append({"role": "user", "name": "tool_result", "content": value})
                continue
            else:
                calls = [value]
        if not calls:
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError("Model returned no answer or tool calls.")
            messages.append({"role": "assistant", "content": content})
            return content
        if not isinstance(calls, list):
            raise RuntimeError("Invalid tool calls from model.")
        messages.append({"role": "assistant", "content": content})
        if not client.translator:
            messages[-1]["tool_calls"] = calls
        for call in calls:
            call_id, name, raw = unpack_call(call)
            started = time.monotonic()
            key = raw
            try:
                if name not in tools:
                    raise ValueError("Tool unavailable for this command.")
                tool = tools[name]
                values = ARGUMENTS.decode(raw)
                key = json.dumps(values, sort_keys=True)
                args = tool.validate(values)
                if client.translator:
                    automatic = tool.writes and context.write_approval == "never"
                    check_arguments(content, values, tool, require_exact=automatic)
                tool_started(tool.name, tool_activity(tool.name, args, client.diagnostics.secrets))
                result = tool.execute(context, args) or "(no results)"
            except (OSError, ValueError, RuntimeError) as error:
                if isinstance(error, OSError) and error.filename:
                    error = "File operation failed. Check the path and permissions."
                result = f"Tool error: {error}"
                progress("Tool request failed.")
            client.diagnostics.record("tool", name if name in tools else "unavailable",
                                      seconds=time.monotonic() - started, call_id=call_id,
                                      arguments=raw, result=result)
            current = (name, key, result)
            repeats = repeats + 1 if current == previous else 0
            previous = current
            if repeats == 1:
                result += "\nRepeated result. Try another approach or finish."
            if repeats >= 2:
                raise RuntimeError("Stopped after three identical tool calls without progress.")
            if client.translator:
                messages.append({"role": "user", "name": "tool_result",
                                 "content": f"Tool result for {name}:\n{result}"})
            else:
                messages.append({"role": "tool", "tool_call_id": call_id, "content": result})
    client.diagnostics.round = limit
    return finish_turn(client, messages, schemas, review)

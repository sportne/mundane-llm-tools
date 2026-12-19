"""One synchronous conversation turn, including any native tool calls."""

import json
import sys
import time

from .context import next_message
from .delegated import check_arguments, translate


def progress(text):
    print(text, file=sys.stderr, flush=True)


def unpack(call):
    try:
        fn = call["function"]
        name = fn["name"]
        args = fn["arguments"]
        call_id = call["id"]
        if (call["type"] == "function" and isinstance(name, str)
                and isinstance(args, str) and isinstance(call_id, str) and call_id):
            return call_id, name, args
    except (KeyError, TypeError):
        pass
    raise RuntimeError("Malformed tool call from model.")


def run_turn(client, messages, tools, context):
    client.diagnostics.turn += 1
    schemas = [tool.schema() for tool in tools.values()]
    previous = None
    repeats = 0
    limit = client.model.max_rounds
    for step in range(1, limit + 1):
        client.diagnostics.round = step
        progress(f"Waiting for model (round {step}/{limit})...")
        message = next_message(client, messages, [] if client.translator else schemas)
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
            call_id, name, raw = unpack(call)
            started = time.monotonic()
            key = raw
            try:
                if name not in tools:
                    raise ValueError("Tool unavailable for this command.")
                tool = tools[name]
                values = json.loads(raw)
                key = json.dumps(values, sort_keys=True)
                args = tool.validate(values)
                if client.translator:
                    check_arguments(content, values, tool)
                progress(f"Running {tool.name}...")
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
    raise RuntimeError("Model round limit reached. Task incomplete.")

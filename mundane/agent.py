"""Run a chat question, commit review or migration turn through the same loop.

Native models return calls directly. In delegated mode a translator supplies
the calls and the primary sees plain-text results. Both paths run the same
tools in order and detect repeated outcomes. The last round is reserved
for an answer in chat and review, or a single submission tool in port.
"""

import json
import re
import time

from . import interaction
from .client import EndpointError
from .context import next_message
from .delegated import has_tool_request, instructions, translate
from .diagnostics import redact
from .interaction import check_cancelled, progress, tool_started, track_context, write_result
from .tools import ARGUMENTS, tool_error, tool_schemas, unpack_call
from .tools.remote import service_failure


def argument_key(raw):
    """Ignore JSON layout and key order, retaining invalid requests for comparison."""
    try:
        return json.dumps(ARGUMENTS.decode(raw), sort_keys=True)
    except (ValueError, RecursionError):
        return raw


def system_message(model, text, tools):
    if model.translator and tools:
        if any(t.project_command for t in tools.values()):
            text += ("\nFor project commands use only REQUEST lines, one per action, with no commentary. "
                     "Use {} for each command. When discussing a command without running it, use ANSWER:.")
        text += "\n\n" + instructions(tool_schemas(tools))
    return {"role": "system", "content": text}


def tool_path(args, secrets):
    path = getattr(args, "path", "")
    if not path or path == ".":
        return ""
    path = redact(path, secrets)
    if len(path) > 120:
        path = "..." + path[-117:]
    return f" {path!r}"


def tool_activity(name, args, secrets):
    return f"Running {name}" + (tool_path(args, secrets) or "...")


def tool_summary(name, args, result, secrets):
    """Describe completed operations without copying file contents or queries."""
    path = tool_path(args, secrets)
    if name == "read_file":
        lines = re.findall(r"^(\d+): ", result, re.MULTILINE)
        span = f" (lines {lines[0]}-{lines[-1]})" if lines else ""
        return "Read" + path + span
    if name in ("find_files", "list_directory"):
        rows = result.split("\n")
        more = rows[-1].startswith("[More available:")
        count = 0 if result == "(no lines)" else len(rows) - more
        noun = "entry" if count == 1 and not more else "entries"
        return f"Listed {count}{'+' if more else ''} {noun} in" + (path or " workspace")
    if name == "search_text":
        rows = result.split("\n")[1:]
        if not rows or rows in (["(no lines)"], ["(no files)"]):
            return "No matches in" + (path or " workspace")
        more = rows[-1].startswith("[More available:")
        if getattr(args, "context", 0):
            count = sum(row.startswith("> ") for row in rows)
            if not count:
                return "Searched" + (path or " workspace")
        else:
            count = len(rows) - more
        plural = count != 1 or more
        noun = "matches" if plural else "match"
        if getattr(args, "view", "") == "files":
            noun = "matching files" if plural else "matching file"
        return f"Found {count}{'+' if more else ''} {noun} in" + (path or " workspace")
    return "Completed " + name + path


def execute_tool(tool, context, raw, call_id, diagnostics, *, rejection=None, live=False, declined=None):
    """Run one call and return its repeat-detection key and text result.

    The caller unpacks the envelope first so a malformed call stops the
    turn. Bad arguments, denied access and tool failures become feedback
    the model can use. Ctrl+C escapes immediately to stop the batch.
    """
    started = time.monotonic()
    key = raw
    command = tool is not None and tool.chat_command
    outcome = None
    values = None
    try:
        if tool is None:
            raise ValueError("Tool unavailable for this command.")
        values = ARGUMENTS.decode(raw)
        key = json.dumps(values, sort_keys=True)
        if rejection:
            # Keep rejected saves on the same failed-edit path as invalid arguments.
            raise ValueError(rejection)
        args = tool.validate(values)
        if command and declined is not None and tool.name in declined:
            raise ValueError("Command already declined this turn. Do not retry.")
        label = f"Requested {tool.name}" if command else tool_activity(tool.name, args, diagnostics.secrets)
        operation = tool.name if command else (getattr(args, "path", "") if tool.writes else None)
        with tool_started(tool.name, label, writes=tool.writes, operation=operation):
            result = tool.execute(context, args) or "(no results)"
    except (OSError, ValueError, RuntimeError) as error:
        reason = tool_error(error)
        if command:
            reason = redact(reason, diagnostics.secrets)
        if handler := getattr(tool, "on_error", None):
            handler(values, reason)
        result = f"Tool error: {reason}"
        if command:
            interaction.command_result(f"{tool.name} · {reason}", "error")
        elif tool is not None and tool.writes:
            write_result(redact(result, diagnostics.secrets), failed=True)
        elif isinstance(error, EndpointError):
            # Print setup advice after the live footer clears, outside model feedback.
            progress(service_failure(tool.client.name, error)[1])
        elif live:
            detail = "Permission denied." if isinstance(error, PermissionError) else "Check the tool request."
            progress(f"{tool.name if tool else 'Tool'} failed. {detail}")
        else:
            progress("Tool request failed.")
    else:
        if tool.project_command:
            # Keep the full reply for the model. Timing and Port's per-run ID do
            # not constitute progress on an otherwise identical check.
            outcome = json.loads(result)
            outcome.pop("seconds", None)
            outcome.pop("result_id", None)
        if command:
            if outcome["status"] == "declined" and declined is not None:
                declined.add(tool.name)
            # Output stays in the tool reply, out of the terminal and browser receipts.
            code = outcome.get("returncode")
            summary = f"{tool.name} · {outcome['status']}"
            if type(code) is int:
                summary += f" · exit {code}"
            if outcome.get("truncated"):
                summary += " · output truncated"
            interaction.command_result(summary, outcome["status"])
        elif tool.writes:
            # Local and worker writes return a short status. A later request can fail.
            write_result(redact(result, diagnostics.secrets))
        elif live:
            interaction.activity(tool_summary(tool.name, args, result, diagnostics.secrets), tool.name)
    diagnostics.record("tool", tool.name if tool is not None else "unavailable",
                       seconds=time.monotonic() - started, call_id=call_id,
                       arguments=raw, result=result)
    return (key, outcome or result), result


def finish_turn(client, messages, schemas, base_prompt, review):
    """Ask for an answer using the evidence so far, with tools disabled.

    Work on a copy so the next turn keeps its ordinary system prompt.
    Copy back any compaction and the answer after validation succeeds.
    """
    interaction.activity("Final round. Answering from available evidence.")
    history = [{"role": "system", "content": base_prompt}, *messages[1:]]
    message = next_message(client, history, schemas, review=review, final=True)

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


def model_decision(client, messages, schemas, review, steering, mask, *, commands=()):
    """Return (content, calls), or None if a direction or clarification needs another round."""
    try:
        with interaction.model_step(steering):
            message = next_message(client, messages, schemas, review=review)
            # A steer can arrive while the network worker is returning.
            if steering and steering.revise(translating=bool(client.translator)):
                return None
            if not client.translator:
                return message.get("content"), message.get("tool_calls") or []
            if mask and not message.get("tool_calls"):
                message = mask(message, client.diagnostics.secrets)
            decision, value = translate(client.translator, message, schemas, commands=commands)
            if steering and steering.revise():
                return None
    except interaction.Superseded:
        # The keyboard reader has exited. Only the owner can record the
        # claimed input. The interrupted attempt still costs a round.
        steering.revise()
        return None

    if decision == "answer":
        return value, []
    if decision == "calls":
        return message.get("content"), value
    interaction.activity("Requesting clarification from reasoning model...")
    messages.append({"role": "assistant", "content": "[Unclear decision discarded]"})
    messages.append({"role": "user", "name": "tool_result", "content": value})
    return None


def run_turn(client, messages, tools, context, *, base_prompt, review=False, history=None, submission=None,
             steering=None, workers=None, read_limit=None, mask=None):
    """Advance the caller's working history by one user request.

    A reasoning response, its optional translation and all resulting calls
    count as one round. A clarification also consumes a round. Stop on an
    answer, repeated identical outcomes or the reserved final round.
    A stage requiring a submission uses its last round for that tool alone.
    Chat can discard this history on cancellation. Completed writes persist.
    """
    client.diagnostics.turn += 1
    track_context(client.model, messages, tools)
    schemas = tool_schemas(tools)
    previous = None
    declined = set()
    repeats = 0
    limit = client.model.max_rounds
    for step in range(1, limit + 1):
        check_cancelled()
        client.diagnostics.round = step
        if step == limit:
            if submission is None:
                with interaction.model_step(steering):
                    return finish_turn(client, messages, schemas, base_prompt, review)
            tools = {submission.name: submission}
            schemas = tool_schemas(tools)
            messages.append({"role": "user", "name": "tool_result",
                             "content": f"Last round. Call only {submission.name} now."})
        if steering:
            steering.controller.open_round(step, step + 1 == limit)
        commands = {name for name, tool in tools.items() if tool.project_command}
        decision = model_decision(client, messages, schemas, review, steering, mask, commands=commands)
        if decision is None:
            continue
        content, calls = decision
        if not calls:
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError("Model returned no answer or tool calls.")
            messages.append({"role": "assistant", "content": content})
            if submission is not None:
                messages.append({"role": "user", "name": "tool_result",
                                 "content": f"Text cannot finish this stage. Call {submission.name} separately."})
                continue
            return content
        if not isinstance(calls, list):
            raise RuntimeError("Invalid tool calls from model.")
        messages.append({"role": "assistant", "content": content})
        if not client.translator:
            messages[-1]["tool_calls"] = calls
            if mask:
                messages[-1] = mask(messages[-1], client.diagnostics.secrets)
        completed = []
        batch = map(unpack_call, calls)
        rejection = None
        reports = None
        if read_limit is not None:
            if len(calls) > read_limit:
                notice = f"No calls ran. Agent read limit exceeded. Remaining calls: {read_limit}."
                interaction.activity(notice)
                reports = [f"Tool error: {notice}"] * len(calls)
            else:
                read_limit -= len(calls)
        if submission is not None and len(calls) > 1:
            # Reject a mixed submission before executing any side effects.
            batch = list(batch)
            if any(name == submission.name for _, name, _ in batch):
                rejection = f"No calls ran. Call {submission.name} alone after other tools."
        if workers is not None:
            batch = list(batch)
            reports = workers.dispatch(batch, messages, steering)
        # Agent groups open their own interruptible window. Only advertise
        # "after tools" once we know this batch really runs ordinary tools.
        if steering and reports is None:
            steering.controller.open_tools(step, step + 1 == limit)
        # Siblings can agree. Compare whole agent and reader batches,
        # including rejections, before adding any warning to the last result.
        grouped = reports is not None or read_limit is not None
        group = []
        for index, (call_id, name, raw) in enumerate(batch):
            check_cancelled()
            if reports is not None:
                result = reports[index]
                key = (argument_key(raw), result)
                client.diagnostics.record("tool", name if name in tools else "unavailable",
                                          call_id=call_id, arguments=raw, result=result)
            else:
                key, result = execute_tool(tools.get(name), context, raw, call_id, client.diagnostics,
                                           rejection=rejection, live=steering is not None, declined=declined)
                if grouped and name not in tools:
                    key = (argument_key(raw), result)
            current = (name, key)
            if grouped:
                group.append(current)
                current = group
            if not grouped or index == len(calls) - 1:
                repeats = repeats + 1 if current == previous else 0
                previous = current
                if repeats >= 2:
                    kind = "agent groups" if grouped else "tool calls"
                    raise RuntimeError(f"Stopped after three identical {kind} without progress.")
                if repeats == 1:
                    result += "\nRepeated result. Try another approach or finish."
            if mask:
                result = redact(result, client.diagnostics.secrets, session=True)
            if history:
                completed.append((call_id, name, raw, result))
            if client.translator:
                messages.append({"role": "user", "name": "tool_result",
                                 "content": f"Tool result for {name}:\n{result}"})
            else:
                messages.append({"role": "tool", "tool_call_id": call_id, "content": result})
        if history:
            history.record_round(content, completed)
        if steering:
            # Never split the batch with a user message.
            steering.revise()
        if submission is not None and submission.result is not None:
            return submission.result
    raise RuntimeError(f"Model round limit reached without a valid {submission.name} submission.")

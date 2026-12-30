"""Compare first, then review or inspect only the pinned snapshots."""

import re
from contextlib import nullcontext

from .. import interaction, ssh
from ..diagnostics import redact
from ..review import review
from ..workspace import prepare
from .operations import ERRORS


REVIEW_ACTIONS = {"compare", "review", "evidence"}


def valid_request(data):
    action = data["action"]
    fields = {"action", "revision"}
    if action == "compare":
        return data.keys() == fields | {"base", "head"} and all(
            isinstance(data[k], str) and 0 < len(data[k]) <= 512 for k in ("base", "head"))
    if type(data.get("comparison")) is not int:
        return False
    fields.add("comparison")
    if action == "review":
        return data.keys() == fields
    return (data.keys() == fields | {"kind", "index"} and data["kind"] in ("files", "references")
            and type(data["index"]) is int and data["index"] >= 0)


def comparison(workspace, data, sequence):
    files = []
    for line in workspace.changed.splitlines():
        status, tab, path = line.partition("\t")
        if tab:
            files.append(dict(status=status, path=path))
    return dict(id=sequence, base=workspace.base, head=workspace.head,
                refs=[data["base"], data["head"]], files=files,
                partial="[More available:" in workspace.changed, references=[], report=None)


def references(report):
    # Keep the original report intact. Only explicit citations get shortcuts.
    result = []
    for side, path, number in re.findall(r"\b(base|head):([^:\r\n\x60]+):([1-9]\d{0,8})\b", report):
        item = dict(side=side, path=path, line=int(number))
        if item not in result:
            result.append(item)
    return result


def evidence(workspace, current, data):
    entries = current[data["kind"]]
    if data["index"] >= len(entries):
        raise ValueError("Unknown file or reference.")
    item = entries[data["index"]]
    if data["kind"] == "files":
        name, args = "git_diff", dict(path=item["path"])
    else:
        name = "git_read_file"
        args = dict(path=item["path"], revision=item["side"], start=max(1, item["line"] - 5))
    tool = workspace.tools[name]
    text = tool.execute(workspace.context, tool.validate(args))
    if data["kind"] == "references":
        # A wide line above the citation can consume the entire page.
        marker = f"\n{item['line']}: "
        if marker not in text and args["start"] != item["line"]:
            interaction.check_cancelled()
            args["start"] = item["line"]
            text = tool.execute(workspace.context, tool.validate(args))
        if marker not in text:
            raise ValueError(f"Line {item['line']} is outside {item['side']}:{item['path']}.")
    return dict(item, text=text)


def run_review(chat, data):
    action = data["action"]
    result = dict(action=action, id=chat.sequence)
    current = chat.info.get("comparison")
    try:
        interaction.check_cancelled()
        if action == "compare":
            base, head = data["base"], data["head"]
        else:
            if not current or current["id"] != data["comparison"]:
                raise ValueError("Compare the revisions again.")
            base, head = current["base"], current["head"]
        chat.progress("Checking committed changes…")
        if chat.remote:
            workspace = ssh.connect(chat.settings, chat.client.model, base, head)
        else:
            workspace = nullcontext(prepare(chat.settings, base, head))
        with workspace as pinned:
            interaction.check_cancelled()
            if pinned.access.workspace != chat.context.workspace or pinned.access.readable != chat.context.readable:
                raise ValueError("Workspace scope changed. Restart before continuing.")
            if action == "compare":
                current = comparison(pinned, data, chat.sequence)
            elif action == "review":
                report = review(pinned, lambda: chat.client)
                current = dict(current, report=report, references=references(report))
            else:
                result["evidence"] = evidence(pinned, current, data)
        chat.commit()
        result["message"] = {"compare": "Comparison ready", "review": "Review complete",
                             "evidence": "Committed evidence loaded"}[action]
    except interaction.Cancelled:
        result["error"] = "Stopped. No changes to chat."
    except ERRORS as exc:
        result["error"] = str(exc)
    with chat.lock:
        if "error" not in result:
            chat.info["comparison"] = redact(current, chat.credentials, session=True)
        result["events"] = chat.active["events"]
        chat.finish(result)

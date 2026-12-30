"""Compare first, then review or inspect only the pinned snapshots."""

import re
from contextlib import nullcontext, suppress
from itertools import pairwise

from .. import interaction, ssh
from ..diagnostics import redact
from ..review import review
from ..tools.git import revision_error
from ..workspace import prepare
from .operations import ERRORS


REVIEW_ACTIONS = {"compare", "review", "evidence"}
CITATION = re.compile(r"\b(base|head):([^:\r\n`]+):([1-9]\d{0,8})\b")
FINDING = re.compile(r"### (High|Medium|Low) · (\S.*) — `([^`]+)`")


def valid_request(data):
    action = data["action"]
    fields = {"action", "revision"}
    if action == "compare":
        if "mode" in data:
            if data["mode"] not in ("merge-base", "direct"):
                return False
            fields.add("mode")
        return data.keys() == fields | {"base", "head"} and all(
            isinstance(data[k], str) and 0 < len(data[k]) <= 512 for k in ("base", "head"))
    if type(data.get("comparison")) is not int:
        return False
    fields.add("comparison")
    if action == "review":
        return data.keys() == fields
    return (data.keys() == fields | {"kind", "index"} and data["kind"] in ("files", "references")
            and type(data["index"]) is int and data["index"] >= 0)


# Keep the names the user typed for the form. The base and head IDs identify the exact
# snapshots behind the displayed changes, even if a branch moves.
def comparison(workspace, refs, mode, sequence):
    files = []
    for line in workspace.changed.splitlines():
        status, tab, path = line.partition("\t")
        if tab:
            files.append(dict(status=status, path=path))
    return dict(id=sequence, refs=refs, mode=mode, base=workspace.base, head=workspace.head, files=files,
                partial="[More available:" in workspace.changed, references=[], findings=[], report=None)


def headings(lines):
    """Yield Markdown section boundaries outside fenced code blocks."""
    fence = ""
    for index, line in enumerate(lines):
        if fence:
            closing = line.strip()
            if closing.startswith(fence) and not closing.strip(fence[0]):
                fence = ""
        elif opening := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
            fence = opening[1]
        elif re.match(r"^ {0,3}#{1,6}\s", line):
            yield index
    yield len(lines)


def review_details(report):
    # Preserve every report. Only a heading with one explicit primary citation
    # and an explanation can place a comment. Other citations remain shortcuts.
    refs = {m[0]: dict(side=m[1], path=m[2], line=int(m[3])) for m in CITATION.finditer(report)}
    indexes = {citation: i for i, citation in enumerate(refs)}
    lines = report.splitlines()
    findings = []
    for start, end in pairwise(headings(lines)):
        match = FINDING.fullmatch(lines[start].rstrip())
        if not match:
            continue
        severity, title, citation = match.groups()
        body = "\n".join(lines[start + 1:end]).strip()
        if body and citation in indexes and not CITATION.search(title):
            findings.append(dict(severity=severity, title=title, primary=indexes[citation], body=body))
    return dict(report=report, references=list(refs.values()), findings=findings)


def patch(workspace, path):
    tool = workspace.tools["git_diff"]
    return tool.execute(workspace.context, tool.validate(dict(path=path)))


# A click in review.js sends a list name and position in the current comparison. Look up the
# path here and read it through the same scoped Git tools as the reviewer.
def evidence(workspace, current, data):
    entries = current[data["kind"]]
    if data["index"] >= len(entries):
        raise ValueError("Unknown file or reference.")
    item = entries[data["index"]]
    if data["kind"] == "files":
        return dict(item, text=patch(workspace, item["path"]))

    args = dict(path=item["path"], revision=item["side"], start=max(1, item["line"] - 5))
    tool = workspace.tools["git_read_file"]
    text = tool.execute(workspace.context, tool.validate(args))
    # A wide line above the citation can consume the entire page.
    marker = f"\n{item['line']}: "
    if marker not in text and args["start"] != item["line"]:
        interaction.check_cancelled()
        args["start"] = item["line"]
        text = tool.execute(workspace.context, tool.validate(args))
    if marker not in text:
        raise ValueError(f"Line {item['line']} is outside {item['side']}:{item['path']}.")
    result = dict(item, text=text)
    if any(file["path"] == item["path"] for file in current["files"]):
        with suppress(*ERRORS):  # The numbered source is usable on its own.
            result["patch"] = patch(workspace, item["path"])
    return result


# Compare builds a file list and an optional first patch. Only Review asks the model for a
# report. Evidence loads code on demand as the user follows a link.
def run_review(chat, data):
    action = data["action"]
    result = dict(action=action, id=chat.sequence)
    current = chat.info.get("comparison")
    preview = None
    try:
        interaction.check_cancelled()
        if action == "compare":
            base, head = data["base"], data["head"]
            mode = data.get("mode", "merge-base")
        else:
            if not current or current["id"] != data["comparison"]:
                raise ValueError("Compare the revisions again.")
            base, head = current["base"], current["head"]
            mode = "direct"  # The pinned base already accounts for the selected mode.
        chat.progress("Checking committed changes…")
        if chat.remote:
            workspace = ssh.connect(chat.settings, chat.client.model, base, head, merge_base=mode == "merge-base")
        else:
            workspace = nullcontext(prepare(chat.settings, base, head, merge_base=mode == "merge-base"))
        with workspace as pinned:
            interaction.check_cancelled()
            if pinned.access.workspace != chat.context.workspace or pinned.access.readable != chat.context.readable:
                raise ValueError("Workspace scope changed. Restart before continuing.")
            if action == "compare":
                current = comparison(pinned, [base, head], mode, chat.sequence)
                if current["files"]:
                    first = current["files"][0]
                    with suppress(*ERRORS):  # An optional preview must not block review.
                        preview = dict(first, text=patch(pinned, first["path"]))
            elif action == "review":
                report = review(pinned, lambda: chat.client)
                current = dict(current, **review_details(report))
            else:
                preview = evidence(pinned, current, data)
        chat.commit()
        if preview is not None:
            result["evidence"] = preview
        result["message"] = {"compare": "Comparison ready", "review": "Review complete",
                             "evidence": "Committed evidence loaded"}[action]
    except interaction.Cancelled:
        result["error"] = "Stopped. No changes to chat."
    except ERRORS as exc:
        result["error"] = str(exc)
        if action == "compare":
            # The SSH worker sends startup errors as text.
            for label in ("Base", "Head"):
                if revision_error(label) in str(exc):
                    result["field"] = label.lower()
    # Keep the last successful comparison available if the new request failed. The page can
    # display the error beside the original results.
    with chat.lock:
        if "error" not in result:
            chat.info["comparison"] = redact(current, chat.credentials, session=True)
        result["events"] = chat.active["events"]
        chat.finish(result)

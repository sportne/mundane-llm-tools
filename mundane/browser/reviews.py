"""Compare first, then review or inspect only the pinned snapshots."""

import re
from contextlib import contextmanager, nullcontext, suppress
from itertools import pairwise

from .. import interaction, remote_worker
from ..diagnostics import redact
from ..review import review
from ..tools import source_lines
from ..tools.git import revision_error
from ..tools.preview import PAGE_BYTES
from ..tools.snapshot import LOCAL_MODES, RETRY
from ..workspace import open_local_review, prepare
from .operations import ERRORS


REVIEW_ACTIONS = {"compare", "review", "evidence"}
CITATION = re.compile(r"\b(base|head):([^:\r\n`]+):([1-9]\d{0,8})\b")
FINDING = re.compile(r"### (High|Medium|Low) · (\S.*) — `([^`]+)`")


def valid_request(data):
    action = data["action"]
    fields = {"action", "revision"}
    if action == "compare":
        if data.get("mode") in LOCAL_MODES:
            return data.keys() == fields | {"mode"}
        if "mode" in data:
            if data["mode"] not in ("merge-base", "direct"):
                return False
            fields.add("mode")
        return data.keys() == fields | {"base", "head"} and all(
            isinstance(data[k], str) and 0 < len(data[k]) <= 512 for k in ("base", "head"))
    if action == "review":
        return data.keys() == fields | {"comparison"} and type(data["comparison"]) is int
    return action == "evidence" and valid_evidence(data, fields)


def valid_evidence(data, fields=frozenset()):
    if "start" in data:
        if data.get("kind") != "files" or type(data["start"]) is not int or data["start"] < 1:
            return False
        fields = fields | {"start"}
    return (data.keys() == fields | {"comparison", "kind", "index"} and type(data["comparison"]) is int
            and data["kind"] in ("files", "references")
            and type(data["index"]) is int and data["index"] >= 0)


# Keep the names the user typed for the form. The base and head IDs identify the exact
# snapshots behind the displayed changes, even if a branch moves.
def comparison(workspace, refs, mode, sequence):
    files = []
    for line in source_lines(workspace.changed):
        status, tab, path = line.partition("\t")
        if tab:
            files.append(dict(status=status, path=path))
    result = dict(id=sequence, refs=refs, mode=mode, base=workspace.base, head=workspace.head, files=files,
                  partial="[More available:" in workspace.changed, references=[], findings=[], report=None)
    if mode in LOCAL_MODES:
        result["snapshot_base"] = workspace.snapshot_base
    return result


def retain_review(chat, current):
    """Carry findings forward only when the resolved commits and comparison mode match."""
    previous = chat.comparison
    if previous and all(previous.get(key) == current.get(key) for key in ("base", "head", "mode", "snapshot_base")):
        current.update(report=previous["report"], references=previous["references"], findings=previous["findings"])
        return
    chat.info["reviewActivity"] = None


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
    lines = source_lines(report)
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


def patch(workspace, path, start=1):
    return (workspace.remote or workspace.context).preview(path, start)


def bound_masked_patch(item):
    """Short credentials can expand when masked. Preserve row counts and page cursors."""
    key = "patch" if "side" in item else "text"
    text = item.get(key, "")
    excess = len(text.encode()) - PAGE_BYTES
    if excess <= 0:
        return item
    lines = text.split("\n")
    for i in sorted(range(len(lines)), key=lambda i: len(lines[i].encode()), reverse=True):
        line = lines[i]
        sign = line[:1] if line.startswith((" ", "-", "+")) else ""
        lines[i] = sign + "[Line too long to preview]"
        excess -= len(line.encode()) - len(lines[i])
        if excess <= 0:
            break
    item.update(clipped=True, **{key: "\n".join(lines)})
    return item


# A click in review.js sends a list name and position in the current comparison. Look up the
# path here and read it from the same scoped repository as the reviewer.
def evidence(workspace, current, data):
    entries = current[data["kind"]]
    if data["index"] >= len(entries):
        raise ValueError("Unknown file or reference.")
    item = entries[data["index"]]
    if data["kind"] == "files":
        return dict(item, **patch(workspace, item["path"], data.get("start", 1)))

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
            preview = patch(workspace, item["path"])
            result.update(preview, patch=preview["text"], text=text)
    return result


@contextmanager
def review_workspace(chat, base=None, head=None, *, merge_base=False, pinned=False, mode=None, expected=None):
    """Open a separate read-only workspace for each comparison, review or evidence read."""
    if mode in LOCAL_MODES:
        if chat.remote:
            workspace = remote_worker.connect(chat.settings, chat.client.model, local_mode=mode)
        else:
            workspace = open_local_review(chat.settings, mode)
    elif chat.remote:
        workspace = remote_worker.connect(chat.settings, chat.client.model, base, head, merge_base=merge_base)
    else:
        workspace = nullcontext(prepare(chat.settings, base, head, merge_base=merge_base))
    with workspace as opened:
        interaction.check_cancelled()
        if opened.access.workspace != chat.context.workspace or opened.access.readable != chat.context.readable:
            raise ValueError("Workspace scope changed. Restart before continuing.")
        if expected and (opened.base, opened.head, opened.snapshot_base) != (
                expected["base"], expected["head"], expected["snapshot_base"]):
            raise ValueError(RETRY)
        if pinned and (opened.base, opened.head) != (base, head):
            raise ValueError("Pinned commits changed. Compare the revisions again.")
        yield opened


def reopen_comparison(chat, current):
    if current["mode"] in LOCAL_MODES:
        return review_workspace(chat, mode=current["mode"], expected=current)
    return review_workspace(chat, current["base"], current["head"], pinned=True)


class EvidenceReader:
    """Keep worker feedback and cancellation independent of the active job."""

    def waiting(self, label, *, keep=False):
        return nullcontext()

    def progress(self, text):
        pass


def read_evidence(chat, data):
    """Resolve an index under the state lock, then run Git without holding that lock."""
    if not valid_evidence(data):
        return 400, {"error": "Invalid evidence request."}
    with chat.lock:
        current = chat.comparison
        if not current or current["id"] != data["comparison"]:
            return 409, {"error": "The comparison has changed."}
        entries = current[data["kind"]]
        if data["index"] >= len(entries):
            return 400, {"error": "Unknown file or reference."}
    if not chat.evidence_slots.acquire(blocking=False):
        return 429, {"error": "Evidence reads are busy. Try again."}
    try:
        with chat.diagnostics.timed("action", "evidence"), interaction.using(EvidenceReader(), None):
            with reopen_comparison(chat, current) as workspace:
                preview = evidence(workspace, current, data)
    except ERRORS as error:
        return 422, {"error": redact(str(error) or "Could not read evidence.", chat.credentials)}
    finally:
        chat.evidence_slots.release()
    with chat.lock:
        # A new review replaces citations. Re-comparing the same commits renews the ID.
        if chat.comparison["id"] != data["comparison"] or chat.comparison[data["kind"]] is not entries:
            return 409, {"error": "The comparison or its references changed."}
    return 200, bound_masked_patch(redact(preview, chat.credentials, session=True))


# Compare builds a file list and an optional first patch. Only Review asks the model for a
# report. Evidence loads code on demand as the user follows a link.
def run_review(chat, data):
    action = data["action"]
    result = dict(action=action, id=chat.sequence)
    current = chat.comparison
    preview = None
    try:
        interaction.check_cancelled()
        if action == "compare":
            mode = data.get("mode", "merge-base")
            refs = [] if mode in LOCAL_MODES else [data["base"], data["head"]]
            workspace = review_workspace(chat, *refs, merge_base=mode == "merge-base", mode=mode)
        else:
            if not current or current["id"] != data["comparison"]:
                raise ValueError("Compare the revisions again.")
            mode = current["mode"]
            workspace = reopen_comparison(chat, current)
        chat.progress("Capturing local changes…" if mode in LOCAL_MODES else "Checking committed changes…")
        with workspace as pinned:
            if action == "compare":
                current = comparison(pinned, refs, mode, chat.sequence)
                if current["files"]:
                    first = current["files"][0]
                    with suppress(*ERRORS):  # An optional preview must not block review.
                        preview = dict(first, **patch(pinned, first["path"]))
            elif action == "review":
                report = review(pinned, lambda: chat.client)
                current = dict(current, **review_details(report))
            else:
                preview = evidence(pinned, current, data)
        chat.commit()
        if preview is not None:
            result["evidence"] = preview
        result["message"] = {"compare": "Comparison ready", "review": "Review complete",
                             "evidence": "Local evidence loaded" if mode in LOCAL_MODES else "Committed evidence loaded"}[action]
    except interaction.Cancelled:
        result["error"] = "Stopped. No changes to chat."
    except ERRORS as exc:
        result["error"] = str(exc)
        if action == "compare":
            # The worker sends startup errors as text.
            for label in ("Base", "Head"):
                if revision_error(label) in str(exc):
                    result["field"] = label.lower()
    # Keep the last successful comparison available if the new request failed. The page can
    # display the error beside the original results.
    with chat.lock:
        if "error" not in result and action != "evidence":
            if action == "compare":
                retain_review(chat, current)
            # Use exact paths and object IDs internally, even when their browser labels are masked.
            published = redact(current, chat.credentials, session=True)
            # Resolve citations by index because masking can make file labels identical.
            indexes = {file["path"]: i for i, file in enumerate(current["files"])}
            published["referenceFiles"] = [indexes.get(ref["path"], -1) for ref in current["references"]]
            previous = chat.info.get("comparison")
            if previous and previous["report"] and previous["report"] != published["report"]:
                # Archive only the last distinct public report, without active citation targets.
                chat.info["previousReport"] = {key: previous[key] for key in ("base", "head", "mode", "report")}
            chat.comparison = current
            chat.info["comparison"] = published
        result["events"] = chat.active["events"]
        if action == "review" and current and current["id"] == data["comparison"]:
            chat.finish(result, activity_key="reviewActivity", activity_error=result.get("error"))
        else:
            chat.finish(result)
            if "evidence" in chat.result:
                bound_masked_patch(chat.result["evidence"])

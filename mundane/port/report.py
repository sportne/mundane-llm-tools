"""Render the latest durable checkpoint without a model request."""

import re
from datetime import datetime

from . import checks


def quote(value):
    """Keep supplied text inside one Markdown code span, including pasted logs."""
    text = " ⏎ ".join(str(value).splitlines())
    if not text:
        return ""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    mark = "`" * (longest + 1)
    return f"{mark} {text} {mark}"


def render(record):
    state = record.state
    version = state.get("revision", 0)
    lines = [f"# Migration — {quote(record.name)}", "", quote(state.get("objective", "Awaiting instructions.")),
             "", f"- Source: {quote(record.source)}", f"- Destination: {quote(record.target)}",
             f"- Updated: {datetime.fromtimestamp(record.updated).isoformat(timespec='seconds')}",
             f"- Checkpoint: {record.status} {quote(record.operation)} {quote(record.outcome)}",
             f"- Mode: {state.get('mode', 'planning')}", f"- Test generation: {state.get('tests', 'undecided')}",
             f"- Destination revision: {version}"]
    if state.get("question"):
        lines.append(f"- Awaiting clarification: {quote(state['question'])}")
    for key in ("decisions", "recommendations", "gaps", "changes", "repairs"):
        if state.get(key):
            lines.extend(["", "## " + key.title(), ""])
            lines.extend("- " + quote(value) for value in state[key])
    blocked = [c for c in state.get("components", []) if c["status"] == "blocked" and not c["excluded"]]
    if blocked:
        lines.extend(["", "## Blockers", ""])
        lines.extend(f"- {c['id']}: {quote(c.get('reason', ''))}" for c in blocked)
    lines.extend(["", "## Components in order", ""])
    for item in state.get("components", []):
        status = "excluded" if item["excluded"] else item["status"]
        lines.extend([f"### {item['id']} — {status}", "", quote(item["description"]), "",
                      "- From: " + quote(", ".join(item["sources"])), "- To: " + quote(", ".join(item["targets"]))])
        if item["depends"]:
            lines.append("- Requires: " + quote(", ".join(item["depends"])))
        for key in ("summary", "reason", "attempts"):
            if item.get(key):
                lines.append(f"- {key.title()}: {quote(item[key])}")
        lines.append("")
    lines.extend(["## Reviews", ""])
    if "repair" in state:
        lines.append("- External repair in progress")
    if "final" in state:
        final = state["final"]
        lines.append(f"- Integration: {final['status']} {quote(final.get('reason', ''))}")
    for entry in state.get("reviews", []):
        lines.append(f"- {entry['id']} at revision {entry['revision']}: {quote(entry['result'])}")
    if not state.get("reviews"):
        lines.append("No reviews recorded.")
    lines.extend(["", "## Verification", ""])
    for kind in ("build", "test"):
        latest = next((c for c in reversed(state.get("checks", []))
                       if c["name"] == kind and checks.current(record, c)), None)
        lines.append(f"- Current {kind}: {latest['status'] if latest else 'unrun'}")
    for title, items in (("Baseline", state.get("baseline", {}).values()),
                         ("Subsequent checks", state.get("checks", []))):
        lines.extend(["", f"### {title}", ""])
        for item in items:
            detail = item.get("comparison") or item.get("reason", "")
            lines.append(f"- {item['name']} at revision {item.get('revision', 0)}: {item['status']} {quote(detail)}")
    return "\n".join(line.rstrip() for line in lines).rstrip() + "\n"

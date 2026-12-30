"""Run a single read-only review against a prepared, pinned workspace."""

from .agent import run_turn, system_message
from .prompts import REVIEW


def review(workspace, get_client):
    access = workspace.access
    roots = access.relative_roots(access.readable)
    scope = ""
    if roots != ["."]:
        scope = "Review restricted to " + ", ".join(roots) + ".\n"
    if not workspace.changed:
        return scope + "No changes in the permitted scope."

    task = f"{scope}Base: {workspace.base}\nHead: {workspace.head}\nChanged files:\n{workspace.changed}"
    if workspace.guidance:
        task += "\nRepository guidance from base AGENTS.md:\n" + workspace.guidance
    client = get_client()
    tools = workspace.tools
    messages = [system_message(client.model, REVIEW, tools), {"role": "user", "content": task}]
    return scope + run_turn(client, messages, tools, workspace.context, base_prompt=REVIEW, review=True)

"""Run a single read-only review against a prepared, pinned workspace."""

from .agent import run_turn, system_message
from .prompts import LOCAL_REVIEW, REVIEW
from .tools.snapshot import LOCAL_LABELS


def review(workspace, get_client):
    access = workspace.access
    roots = access.relative_roots(access.readable)
    scope = ""
    if roots != ["."]:
        scope = "Review restricted to " + ", ".join(roots) + ".\n"
    label = LOCAL_LABELS[workspace.local_mode] + ". Untracked files are excluded.\n" if workspace.local_mode else ""
    if not workspace.changed:
        return label + scope + "No changes in the permitted scope."

    task = f"{scope}Base: {workspace.base}\nHead: {workspace.head}\nChanged files:\n{workspace.changed}"
    if workspace.local_mode:
        task = (label + "Use base for the committed HEAD and head for the captured local snapshot.\n" + task)
    if workspace.guidance:
        source = "HEAD" if workspace.local_mode else "base"
        task += f"\nRepository guidance from {source} AGENTS.md:\n" + workspace.guidance
    client = get_client()
    tools = workspace.tools
    prompt = LOCAL_REVIEW if workspace.local_mode else REVIEW
    messages = [system_message(client.model, prompt, tools), {"role": "user", "content": task}]
    return label + scope + run_turn(client, messages, tools, workspace.context, base_prompt=prompt, review=True)

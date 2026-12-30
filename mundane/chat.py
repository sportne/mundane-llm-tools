"""Build a chat and run each turn on a private copy until it succeeds."""

from .agent import run_turn
from .interaction import check_cancelled, progress
from .prompts import CHAT, HISTORY
from .tools import tool_map
from .tools.history import SearchHistory
from .tools.remote import service_tools


def prepare_chat(workspace, diagnostics, services, history):
    """Pair the enabled tools with instructions describing this workspace."""
    access = workspace.access
    tools = list(workspace.tools.values())
    if services:
        tools.extend(service_tools(services, diagnostics).values())
    instructions = CHAT + f"\nReadable roots: {access.relative_roots(access.readable)}"
    if history:
        tools.append(SearchHistory(history))
        instructions += "\n" + HISTORY
    writable = access.relative_roots(access.writable) if any(t.writes for t in tools) else []
    instructions += f"\nWritable roots: {writable}"
    if writable:
        instructions += f"\nWrite approval: {access.write_approval}"
        if access.write_approval == "never":
            progress("Chat can write to permitted directories without prompting.")
    elif access.write_approval == "always" and access.relative_roots(access.writable):
        progress("Write tools unavailable. Approval requires interactive input and stderr.")
    if workspace.guidance:
        instructions += "\nProject guidance from AGENTS.md:\n" + workspace.guidance
    return tool_map(tools), instructions


def chat_turn(client, messages, tools, context, instructions, question, *, history=None, number=1):
    """The caller publishes the answer before adopting the new history."""
    turn = messages.copy()
    turn.append({"role": "user", "content": question})
    if history:
        history.begin(question, number)
    answer = run_turn(client, turn, tools, context, base_prompt=instructions, history=history)
    check_cancelled()
    return turn, answer

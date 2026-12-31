"""Build a chat and run each turn on a private copy until it succeeds."""

from collections.abc import Mapping
from copy import copy
from dataclasses import replace
from types import MappingProxyType

from .agent import run_turn, system_message
from .context import combined_question, turn_question
from .interaction import check_cancelled, progress
from .message_times import TimedMessage, now_ms
from .models import endpoint
from .prompts import CHAT, HISTORY, LIVE_CHAT
from .snapshots import text_history
from .tools import tool_map
from .tools.history import SearchHistory
from .tools.remote import service_tools


def valid_tool_names(names, available):
    # Array entries always mean literal tool names. Only the single-name command
    # accepts the 'all' shortcut.
    return (isinstance(names, list) and 0 < len(names) <= len(available)
            and all(isinstance(name, str) and name in available for name in names)
            and len(set(names)) == len(names))


class ChatTools(Mapping):
    """Only the enabled subset of the startup registry can execute or supply schemas."""

    def __init__(self, workspace, definitions):
        self.available = MappingProxyType(tool_map(definitions))
        self.enabled = self.available
        self.access = workspace.access
        self.guidance = workspace.guidance
        self.instructions = self.prompt(self.enabled)

    def __getitem__(self, name):
        return self.enabled[name]

    def __iter__(self):
        return iter(self.enabled)

    def __len__(self):
        return len(self.enabled)

    def prompt(self, tools):
        access = self.access
        text = CHAT + f"\nReadable roots: {access.relative_roots(access.readable)}"
        if not tools:
            text += "\nNo tools are enabled. Answer directly using only the available conversation."
        if "search_history" in tools:
            text += "\n" + HISTORY
        writable = access.relative_roots(access.writable) if any(t.writes for t in tools.values()) else []
        text += f"\nWritable roots: {writable}"
        if writable:
            text += f"\nWrite approval: {access.write_approval}"
            text += "\nIf an edit is declined, respect that decision and do not retry it."
            if "edit_file" in tools:
                text += "\nPrefer edit_file for small changes."
        if self.guidance:
            text += "\nProject guidance from AGENTS.md:\n" + self.guidance
        return text

    def set_enabled(self, name, enabled, model, messages):
        # Compute the entire selection before updating the prompt or enabling any tool.
        if name == "all":
            targets = self.available.keys()
        else:
            targets = [name] if isinstance(name, str) else name
            if not valid_tool_names(targets, self.available):
                raise ValueError("Unknown or unavailable chat tool. Use /tools to see the list.")
        names = self.keys() | targets if enabled else self.keys() - targets
        selected = {key: tool for key, tool in self.available.items() if key in names}
        instructions = self.prompt(selected)
        prompt = system_message(model, instructions, selected)
        new_writers = any(t.writes and key not in self for key, t in selected.items())
        if self.access.write_approval == "never" and new_writers:
            progress("Chat can write to permitted directories without prompting.")
        self.enabled = MappingProxyType(selected)
        self.instructions = instructions
        messages[0] = prompt


def prepare_chat(workspace, diagnostics, services, history):
    """Build the tool registry once, retaining the original grants and service clients."""
    access = workspace.access
    tools = list(workspace.tools.values())
    if services:
        tools.extend(service_tools(services, diagnostics).values())
    if history:
        tools.append(SearchHistory(history))
    writable = access.relative_roots(access.writable) if any(t.writes for t in tools) else []
    if writable and access.write_approval == "never":
        progress("Chat can write to permitted directories without prompting.")
    elif not writable and access.write_approval == "always" and access.relative_roots(access.writable):
        progress("Write tools unavailable. Approval requires interactive input and stderr.")
    selection = ChatTools(workspace, tools)
    return selection, selection.instructions


def set_delegation(client, enabled, messages, tools):
    """Switch the model protocol without replaying any earlier tool calls."""
    if client.model.api != "chat":
        raise ValueError("Translation requires the Chat Completions API.")
    if enabled == (client.translator is not None):
        return
    translator = endpoint(client, "translator") if enabled else None
    model = replace(client.model, translator=translator.model if translator else None)
    prompt = system_message(model, tools.instructions, tools)
    history = text_history(messages[1:]) if enabled else messages[1:]
    messages[:] = [prompt, *history]
    client.model, client.translator = model, translator


def amend_question(question, direction, image_count=0):
    return combined_question(question, [direction], image_count)


class Steering:
    """Only the turn owner can append directions, between complete tool batches."""

    def __init__(self, controller, session, turn):
        self.controller = controller
        self.session = session
        self.turn = turn
        self.original = turn[-1]

    def open_round(self, step, final_next):
        self.controller.open_round(step, final_next)

    def revise(self, *, translating=False):
        check_cancelled()
        direction = self.controller.take_steer(translating=translating)
        if direction is None:
            return False
        count = len(self.original.images)
        question = amend_question(turn_question(self.turn), direction, count)
        self.session.sent(question, self.original.timestamp, image_count=count, revised=True)
        applied = now_ms()
        self.turn.append(TimedMessage({"role": "user", "name": "steer", "content": direction}, applied))
        if self.session.history:
            self.session.history.record("user", direction, name="steer", timestamp=applied)
        self.controller.steered(question, applied)
        return True


def chat_turn(client, messages, tools, context, question, *, session, sent_at=None, images=(), steering=None):
    """The caller publishes the answer before adopting the new history."""
    sent_at = session.sent(question, sent_at, image_count=len(images))
    turn = messages.copy()
    if (steering and tools and not images and not client.translator
            and client.model.stream and client.model.display != "activity"):
        # The ordinary answer-only request uses the base prompt. Keep the
        # optional progress instruction local to this interactive turn.
        turn[0] = dict(turn[0], content=turn[0]["content"] + "\n" + LIVE_CHAT)
    current = TimedMessage({"role": "user", "content": question}, sent_at, images=images)
    turn.append(current)
    history = session.history
    if history:
        history.begin(question, session.turns + 1, timestamp=sent_at)
    if not tools and client.translator:
        # A plain answer requires no translation. Keep the selected mode for future turns.
        client = copy(client)
        client.translator = None
    try:
        updates = Steering(steering, session, turn) if steering is not None else None
        answer = run_turn(client, turn, tools, context, base_prompt=tools.instructions, history=history,
                          steering=updates)
    finally:
        current.images = ()
    turn[0] = messages[0]
    turn[-1] = TimedMessage(turn[-1], now_ms())
    check_cancelled()
    return turn, answer

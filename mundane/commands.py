"""Handle slash commands locally before a chat line becomes a model turn.

The menu and dispatcher share the command names. History commands update
the caller's working copy, so a failed load or compaction leaves the prior
conversation available. Saving and compaction can call the primary model
without giving it tools or control over snapshot paths.
"""

from . import sessions
from .context import compact, history_budget
from .models import show_models
from .terminal import progress, reset_tool
from .tokens import estimate


COMMANDS = {
    "/help": "Show chat commands",
    "/context": "Show estimated token use and limits",
    "/compact": "Summarize conversation history",
    "/clearctx": "Clear conversation history",
    "/tools": "List available tools",
    "/models": "List models on the primary endpoint",
    "/save": "Save this conversation",
    "/load": "Choose a saved session",
    "/exit": "Leave chat",
    "/quit": "Leave chat",
}


def normalize(text):
    """Keep the space that opens the session picker."""
    text = text.lstrip()
    if text.startswith("/load "):
        return "/load " + text[6:].strip()
    return text.rstrip()


def run(question, client, messages, tools, directory, *, history=None):
    command, _, argument = question.partition(" ")
    if command not in COMMANDS or (argument and command != "/load"):
        raise ValueError("Unknown command or argument. Use /help or // for a literal slash.")
    if command in ("/exit", "/quit"):
        return False

    client.diagnostics.round = 0
    if command == "/help":
        for name, description in COMMANDS.items():
            progress(f"{name:12} {description}")
    elif command == "/tools":
        for tool in tools.values():
            progress(f"{tool.name:20} {tool.description}")
    elif command == "/models":
        show_models(client, output=progress)
    elif command == "/clearctx":
        del messages[1:]
        reset_tool()
        progress("Conversation cleared.")
        if history:
            history.reset()
    elif command == "/load":
        if argument:
            restored = sessions.load(directory, argument)
            if client.model.translator:
                restored = sessions.text_history(restored)
            messages[1:] = restored
            reset_tool()
            progress(f"Loaded {argument}.")
            if history:
                history.reset()
        else:
            names = sessions.saved_names(directory)
            progress("\n".join("/load " + name for name in names) or "No saved sessions.")
    elif command == "/save":
        if len(messages) == 1:
            progress("Nothing to save yet.")
        else:
            name = sessions.save(directory, client, messages)
            progress(f"Saved {name}.")
    elif command in ("/context", "/compact"):
        model = client.model
        schemas = [] if model.translator else [tool.schema() for tool in tools.values()]
        used = estimate(messages, schemas)
        if command == "/context":
            window = model.context_window
            progress(f"Estimated context {used:,} / {window:,} tokens ({100 * used // window}%).")
            if model.tokens_per_minute:
                progress(f"Shared limit {model.tokens_per_minute:,} tokens per minute.")
        elif len(messages) == 1:
            progress("Nothing to compact yet.")
        elif compact(client, messages, schemas, history_budget(model), manual=True):
            progress(f"Compacted from ~{used:,} to ~{estimate(messages, schemas):,} tokens.")
        else:
            progress("Summary did not reduce context. Kept the original conversation.")
    return True

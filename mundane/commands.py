"""Handle slash commands locally before a chat line becomes a model turn.

The menu and dispatcher share the command names. History commands update
the conversation only after validation. A failed load or compaction leaves
the prior conversation available. Saving and compaction can call the
primary model without giving it tools or control over session paths.
"""

from .context import compact, history_budget
from .models import show_models
from .terminal import confirm_delete, progress, reset_tool
from .tokens import estimate
from .tools import primary_schemas


COMMANDS = {
    "/help": "Show chat commands",
    "/context": "Show estimated token use and limits",
    "/compact": "Summarize conversation history",
    "/clearctx": "Start a new chat. Keep saved sessions and scrollback.",
    "/tools": "List available tools",
    "/models": "List models on the primary endpoint",
    "/save": "Name and keep this conversation",
    "/load": "Continue a conversation",
    "/rename": "Rename this stored session (/rename NAME)",
    "/delete": "Delete an inactive session (/delete NAME)",
    "/exit": "Leave chat",
    "/quit": "Leave chat",
}


SESSION_COMMANDS = ("/load", "/rename", "/delete")


def normalize(text):
    """Keep the space that opens a session picker or name prompt."""
    text = text.lstrip()
    command, space, argument = text.partition(" ")
    if command in SESSION_COMMANDS:
        return command + space + argument.strip()
    return text.rstrip()


def save_reminder(session):
    if not session.history:
        progress("Automatic recording is off. Use /save again to keep later turns.")


def restore(session, client, messages, name=None):
    def announce(selected):
        progress(f"Loaded {selected}.")
        save_reminder(session)

    messages[1:] = session.load(client, name, announce=announce)
    reset_tool()


def run(question, client, messages, tools, session):
    command, _, argument = question.partition(" ")
    if command not in COMMANDS or (argument and command not in SESSION_COMMANDS):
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
        progress("Started a new chat. Saved sessions and scrollback are unchanged.")
        session.reset()
        del messages[1:]
        reset_tool()
    elif command == "/load":
        if argument:
            restore(session, client, messages, argument)
        else:
            lines = [f"{label}\n  /load {name}" for name, label in session.choices()]
            progress("\n".join(lines) or "No saved sessions.")
    elif command == "/rename":
        session.rename(argument)
        progress(f"Renamed session to {argument}.")
    elif command == "/delete":
        session.delete(argument, confirm_delete)
    elif command == "/save":
        if len(messages) == 1:
            progress("Nothing to save yet.")
        else:
            name = session.save(messages, client=client)
            progress(f"Saved {name}.")
            save_reminder(session)
    elif command in ("/context", "/compact"):
        model = client.model
        schemas = primary_schemas(model, tools)
        used = estimate(messages, schemas)
        if command == "/context":
            window = model.context_window
            progress(f"Estimated context {used:,} / {window:,} tokens ({100 * used // window}%).")
            if model.tokens_per_minute:
                progress(f"Shared limit {model.tokens_per_minute:,} tokens per minute.")
        elif len(messages) == 1:
            progress("Nothing to compact yet.")
        else:
            compacted = messages.copy()
            if compact(client, compacted, schemas, history_budget(model), manual=True):
                progress(f"Compacted from ~{used:,} to ~{estimate(compacted, schemas):,} tokens.")
                if session.history:
                    session.save(compacted)
                messages[:] = compacted
            else:
                progress("Summary did not reduce context. Kept the original conversation.")
    return True

"""Handle slash commands locally before a chat line becomes a model turn.

The menu and dispatcher share the command names. History commands update
the conversation only after validation. A failed load or compaction leaves
the prior conversation available. Saving and compaction can call the
primary model without giving it tools or control over session paths.
"""

import sys
from dataclasses import dataclass, field

from . import images
from .chat import set_delegation
from .context import compact, history_budget
from .diagnostics import redact
from .models import endpoint, model_state, select_model, show_models
from .terminal import confirm_delete, leave_choice, progress, reset_tool
from .tokens import estimate
from .tools import primary_schemas


COMMANDS = {
    "/help": "Show chat commands",
    "/context": "Show estimated token use and limits",
    "/compact": "Summarize conversation history",
    "/clearctx": "Start a new chat. Keep saved sessions and scrollback.",
    "/attach": "/attach PATH (PNG, JPEG or WebP). Forward slashes, no quotes.",
    "/detach": "Remove all pending images",
    "/tools": "List chat tools or use /tools on|off NAME (or all)",
    "/models": "List primary models or use /models translator",
    "/model": "Show or select the primary model (NAME or --reset)",
    "/mode": "Show tool calling mode or use /mode native or /mode translated",
    "/translator": "Show or change translator (NAME, --on, --off or --reset)",
    "/save": "Keep this chat and autosave future messages",
    "/where": "Show this chat's local save location",
    "/load": "Continue a conversation",
    "/rename": "Rename this stored session (/rename NAME)",
    "/delete": "Delete an inactive session (/delete NAME)",
    "/exit": "Leave chat",
    "/quit": "Leave chat",
}


SESSION_COMMANDS = ("/load", "/rename", "/delete")
MODEL_COMMANDS = ("/model", "/translator", "/models", "/mode")
ARGUMENT_COMMANDS = SESSION_COMMANDS + MODEL_COMMANDS + ("/tools", "/attach")


@dataclass
class Draft:
    """Track what would be lost on leaving the terminal conversation."""
    dirty: bool = False
    images: list = field(default_factory=list)

    def status(self, session):
        if self.dirty:
            return "Unsaved  /save to keep"
        if session.info and session.info.kept:
            return "Autosave  " + redact(session.info.name, session.credentials, session=True)
        if session.history:
            return "History  /save to keep"
        if session.info or session.legacy:
            return "Saved  /save to keep"
        return "New chat  /save to keep"

    def save(self, session, client, messages):
        name = session.save(messages, client=client)
        self.dirty = False
        progress(f"Saved {name}. New messages and compactions will be saved automatically.")
        return name

    def reset(self):
        self.dirty = False
        self.images.clear()


def normalize(text):
    """Keep the space that opens a session picker or name prompt."""
    text = text.lstrip()
    command, space, argument = text.partition(" ")
    if command in ARGUMENT_COMMANDS:
        return command + space + argument.strip()
    return text.rstrip()


def warn_context(client):
    configured = client.model.context_window
    advertised = client.context_by_model.get(client.model.name)
    if advertised and advertised != configured:
        progress(f"Configured context window of {configured:,} tokens differs from the advertised {advertised:,}. "
                 "Mundane keeps the configured limit.")


def show_primary(client, state):
    progress(f"Primary model: {state['model']} (default: {state['defaultModel']})")
    warn_context(client)


def show_translator(state, tools):
    if not state["canDelegate"]:
        progress("Translation is unavailable with the Responses API.")
        return
    paused = state["delegated"] and not tools
    mode = "paused" if paused else "on" if state["delegated"] else "off"
    source = "translator endpoint" if state["translatorConfigured"] else "primary endpoint"
    progress(f"Translator {mode}: {state['translator']} ({source}, default: {state['defaultTranslator']})")
    if paused:
        progress("All chat tools are off. Enabling a tool resumes translation automatically.")


def tools_command(argument, client, messages, tools):
    was_paused = client.translator is not None and not tools
    if argument:
        words = argument.split()
        if len(words) != 2 or words[0] not in ("on", "off"):
            raise ValueError("Use /tools on NAME or /tools off NAME. Use all for every chat tool.")
        mode, name = words
        tools.set_enabled(name, mode == "on", client.model, messages)
        progress(f"Chat tools updated. {len(tools)} of {len(tools.available)} enabled.")
    else:
        for name, tool in tools.available.items():
            state = "on" if name in tools else "off"
            progress(f"{name:20} {state:3}  {tool.description}")
    if client.translator is not None and not tools:
        show_translator(model_state(client), tools)
    elif was_paused:
        progress("Translator resumed automatically.")


def model_command(command, argument, client, messages, tools, pending_images):
    if command == "/mode":
        if argument not in ("", "native", "translated"):
            raise ValueError("Use /mode, /mode native or /mode translated.")
        if argument == "translated":
            set_delegation(client, True, messages, tools)
        elif argument == "native" and client.translator:
            set_delegation(client, False, messages, tools)
        state = model_state(client)
        if state["delegated"]:
            progress("Translated mode. Use /mode native to return to direct tool calling.")
            show_translator(state, tools)
        else:
            progress("Native mode. The primary model calls tools directly.")
            if not tools:
                progress("All chat tools are off.")
            if state["canDelegate"]:
                show_translator(state, tools)
                progress("Translated mode sends replies and tool definitions to the translator. "
                         "Previous tool calls become text in the conversation.")
                progress("Use /translator NAME to choose a model and /mode translated to enable it.")
            else:
                progress("The Responses API supports native mode only.")
        return

    if command == "/models":
        if argument not in ("", "translator"):
            raise ValueError("Use /models or /models translator.")
        show_models(endpoint(client, argument or "primary"), output=progress,
                    wrap_ids=sys.stdin.isatty() and sys.stderr.isatty())
        if not argument:
            warn_context(client)
        return

    role = "primary" if command == "/model" else "translator"
    if role == "translator" and argument in ("--on", "--off"):
        set_delegation(client, argument == "--on", messages, tools)
    elif argument:
        if role == "primary" and pending_images:
            selected = client.startup_model.name if argument == "--reset" else argument
            if selected != client.model.name:
                raise ValueError("Images are pending. Use /detach before changing models, then /attach again.")
        select_model(client, role, None if argument == "--reset" else argument, messages)
    state = model_state(client)
    if role == "primary":
        show_primary(client, state)
    else:
        show_translator(state, tools)


def restore(session, client, messages, name=None, *, tools=None):
    def announce(selected, info=None):
        progress(f"Loaded {redact(selected, session.credentials, session=True)}.")
        if tools is not None:
            state = model_state(client)
            show_primary(client, state)
            show_translator(state, tools)
            policy = "Writes disabled."
            if any(tool.writes for tool in tools.values()):
                policy = ("Chat can write to permitted directories without prompting."
                          if session.access.write_approval == "never" else "Writes require approval.")
            progress(f"Chat tools: {len(tools)} of {len(tools.available)} enabled. {policy}")
        if session.history or (info and info.kept):
            progress("New messages and compactions will be saved automatically.")
        else:
            progress("Use /save to keep this chat and autosave future messages.")
        if info and info.pending:
            prompt = redact(info.pending, session.credentials, session=True)
            progress(f"No saved reply to {prompt!r}. Check for file changes before resending.")
            if info.pending_images:
                progress("Reattach the images with /attach before retrying.")

    messages[1:] = session.load(client, name, announce=announce)
    reset_tool()


def image_recipient(client):
    name = redact(client.model.name, client.diagnostics.secrets)
    return name if name.isprintable() else ascii(name)


def image_hint(client, pending):
    if not pending:
        return ""
    noun = "image" if len(pending) == 1 else "images"
    warning = "No vision  " if client.vision_by_model.get(client.model.name) == "No" else ""
    # An arbitrarily long model ID must not push warnings or the removal command offscreen.
    return f"{warning}/detach  {len(pending)} {noun} -> {image_recipient(client)}"


def run(question, client, messages, tools, session, *, draft=None):
    command, _, argument = question.partition(" ")
    if command not in COMMANDS or (argument and command not in ARGUMENT_COMMANDS):
        raise ValueError("Unknown command or argument. Use /help or // for a literal slash.")
    draft = draft or Draft()
    pending_images = draft.images
    leaving = command in ("/exit", "/quit", "/clearctx") or (command == "/load" and argument)
    if leaving and (draft.dirty or pending_images):
        choice = leave_choice(command, draft.dirty, bool(pending_images))
        if choice == "save":
            # Keeping a temporary session for the first time can change its name.
            same = session.info and argument == session.info.name
            name = draft.save(session, client, messages)
            if same:
                argument = name
        elif choice != "discard":
            progress("Cancelled. Back to chat.")
            return True
    if command in ("/exit", "/quit"):
        return False
    if command in ("/model", "/translator") and argument.startswith("--"):
        options = ("--reset",) if command == "/model" else ("--on", "--off", "--reset")
        if argument not in options:
            raise ValueError(f"Unknown {command} option. Choose a model ID or use {', '.join(options)}.")

    client.diagnostics.round = 0
    if command == "/help":
        for name, description in COMMANDS.items():
            progress(f"{name:12} {description}")
    elif command == "/attach":
        try:
            images.attach(session.access, argument, pending_images)
        except ValueError as error:
            remaining = "No images pending."
            if pending_images:
                noun = "image" if len(pending_images) == 1 else "images"
                remaining = f"{len(pending_images)} {noun} still pending. Use /detach to remove all."
            raise ValueError(f"{error} {remaining}") from None
        progress(f"The next message sends the original images, including metadata, to {image_recipient(client)}.")
        if client.vision_by_model.get(client.model.name) == "No":
            progress("Warning! No vision support advertised for this model. Use /detach to remove the images.")
    elif command == "/detach":
        pending_images.clear()
        progress("Pending images removed.")
    elif command == "/tools":
        tools_command(argument, client, messages, tools)
    elif command in MODEL_COMMANDS:
        model_command(command, argument, client, messages, tools, pending_images)
    elif command == "/clearctx":
        progress("Started a new chat. Saved sessions and scrollback are unchanged.")
        session.reset()
        draft.reset()
        del messages[1:]
        reset_tool()
    elif command == "/load":
        if argument:
            restore(session, client, messages, argument, tools=tools)
            draft.reset()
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
            draft.save(session, client, messages)
    elif command == "/where":
        if session.info:
            label, path = "Local session folder", session.root / session.info.id
        elif session.legacy:
            label, path = "Local snapshot", session.base / (session.legacy + ".json")
        else:
            label, path = "Not saved yet. Local sessions folder", session.root
        location = redact(str(path), session.credentials, session=True)
        progress(f"{label}\n{location if location.isprintable() else repr(location)}")
    elif command in ("/context", "/compact"):
        model = client.model
        schemas = primary_schemas(model, tools)
        used = estimate(messages, schemas)
        if command == "/context":
            window = model.context_window
            progress(f"Estimated context {used:,} / {window:,} tokens ({100 * used // window}%).")
            warn_context(client)
            if model.tokens_per_minute:
                progress(f"Shared limit {model.tokens_per_minute:,} tokens per minute.")
        elif len(messages) == 1:
            progress("Nothing to compact yet.")
        else:
            compacted = messages.copy()
            if compact(client, compacted, schemas, history_budget(model), manual=True):
                progress(f"Compacted from ~{used:,} to ~{estimate(compacted, schemas):,} tokens.")
                if session.autosave:
                    session.save(compacted)
                messages[:] = compacted
                draft.dirty = not session.autosave
            else:
                progress("Summary did not reduce context. Kept the original conversation.")
    return True

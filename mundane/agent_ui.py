"""Collect direct assignments locally. A draft never starts or reserves an agent."""

import sys
from dataclasses import dataclass, replace

from .agent_context import available
from .agents import MAX_GROUP, Followup, PresetSpawn, Spawn, direct_requests, target_label
from .config import EFFORTS, diagnostic_text
from .diagnostics import redact
from .terminal import confirm_delete, progress, read_question


def field(label, choices=(), *, literal=False):
    # Disable slash completion for names, instructions and model IDs.
    while True:
        try:
            value = read_question(None, image_hint=label).strip()
        except EOFError:
            if sys.stdin.isatty():
                raise
            raise ValueError(f"Input ended during agent setup. Expected an answer for '{label}'.") from None
        if choices and not literal:
            value = value.lower()
        if not choices or not value or value in choices:
            return value
        if not sys.stdin.isatty():
            raise ValueError(f"Invalid choice for {label}.")
        progress("Unknown choice. Choose a listed value or press Enter for the default.")


def context_choice(value):
    words = value.split()
    if value in ("none", "full"):
        return value, 0
    if len(words) == 2 and words[0] == "recent" and words[1].isdecimal():
        count = int(words[1])
        if count > 0:
            return "recent", count
    raise ValueError("Use none, recent N (a positive number of exchanges), or full. "
                     "The current message is already the assignment.")


@dataclass
class NamedRecipient(Spawn):
    # CLI-only attribution survives retry without changing the model's tool schema.
    selection: int = 0


class PresetRecipient(NamedRecipient, PresetSpawn):
    pass


def recipient_hint(targets, messages, roster):
    count, compacted = available(messages) if any(t.context != "none" for t in targets) else (0, False)
    labels = []
    for target in targets:
        label = target_label(target, roster.entries)
        if isinstance(target, NamedRecipient) and target.selection:
            label += f" (selection {target.selection})"
        if target.context != "none":
            shared = count if target.context == "full" else min(count, target.context_turns)
            qualifier = "up to " if compacted and target.context == "recent" else ""
            label += f" (+{qualifier}{shared} {'exchange' if shared == 1 else 'exchanges'})"
        labels.append(label)
    detail = "   Earlier dialogue compacted" if compacted else ""
    count_label = f"{len(labels)} agents: " if len(labels) > 1 else ""
    return ("Next message to " + count_label + diagnostic_text(redact(", ".join(labels), roster.secrets))
            + detail + "   /agents cancel")


def sharing_choice():
    while True:
        sharing = field("Parent dialogue [none], recent N or full")
        if sharing == "recent":
            sharing += " " + field("Number of completed exchanges")
        try:
            return context_choice(sharing or "none")
        except ValueError as error:
            if not sys.stdin.isatty():
                raise
            progress(str(error))


def guided_target(roster, client, can_create):
    preset = None
    choices = roster.visible_personalities() if can_create and sys.stdin.isatty() else ()
    if choices:
        for choice in choices:
            progress(f"  {choice.key}: " + diagnostic_text(roster.clean(choice.name, session=True)) + f" ({choice.profile})")
        keys = tuple(p.key for p in choices)
        key = field("Personality key [Enter for ad hoc or #ID]", keys, literal=True)
        if key:
            if key not in keys:
                raise ValueError("Choose a configured agent personality from the list.")
            preset = roster.settings.personality(key)
    name = preset.name if preset else field("Name (or #ID for a follow-up)" if can_create else "#ID for a follow-up")
    if not preset and name.startswith("#"):
        target = Followup(roster.resolve(name), "")
    else:
        if not can_create:
            raise ValueError("Only existing agents are available. Use #ID for a follow-up.")
        if not name:
            raise ValueError("Give the new agent a name.")
        if preset:
            profile, instructions = preset.profile, preset.instructions
            progress(diagnostic_text(roster.clean(name, session=True)) + f" | {profile}")
            preview = roster.clean(instructions, session=True)
            progress("Standing instructions: " + diagnostic_text(preview or "(none)"))
        else:
            profile = field("Profile [opinion] or explorer", ("opinion", "explorer")) or "opinion"
            instructions = field("Standing instructions [optional]")
        choices = (client.model.name, *roster.settings.allowed_models)
        progress("Available models: " + diagnostic_text(redact(", ".join(choices), roster.secrets)))
        model = field("Model [current]", choices, literal=True)
        effort = field("Reasoning effort [inherit] or " + ", ".join(EFFORTS), EFFORTS)
        recipient = PresetRecipient if preset else NamedRecipient
        target = recipient(name, "", instructions, profile, model, effort)
    context, count = sharing_choice()
    return replace(target, context=context, context_turns=count)


def guided(roster, tools, client, selected):
    """Validate a local group, leaving the original selection intact on cancel."""
    if len(selected) >= MAX_GROUP:
        raise ValueError(f"Select at most {MAX_GROUP} recipients.")
    targets = selected
    progress("Set up recipients for one shared brief. Enter accepts defaults. Ctrl+C cancels setup.")
    while True:
        fresh = sum(isinstance(t, Spawn) for t in targets)
        can_create = "spawn_agent" in tools and len(roster.entries) + fresh < roster.settings.max_agents
        can_follow = "followup_agent" in tools and len(targets) - fresh < len(roster.entries)
        # Keep the same field sequence in scripts, including the final yes/no.
        if sys.stdin.isatty() and (len(targets) == MAX_GROUP or not (can_create or can_follow)):
            if targets == selected:
                raise ValueError("No more recipients available. Check /agents and /tools.")
            break
        if targets != selected:
            more = field("Add another recipient? [no]", ("n", "no", "y", "yes"))
            if more in ("", "n", "no"):
                break
            if len(targets) == MAX_GROUP:
                raise ValueError(f"Select at most {MAX_GROUP} recipients.")
        try:
            target = guided_target(roster, client, can_create)
            roster.validate((*targets, target), tools, client)
        except ValueError as error:
            if targets == selected or not sys.stdin.isatty():
                raise
            progress(f"{error} Previous recipients kept.")
            continue
        targets += (target,)
        if isinstance(target, Spawn):
            effort = target.reasoning_effort or client.model.reasoning_effort or "provider default"
            summary = f"{target.name} | {target.profile} | {target.model or client.model.name} | effort {effort}"
            progress(diagnostic_text(redact(summary, roster.secrets)))
    names = [t.name for t in targets if isinstance(t, Spawn)]
    return tuple(replace(t, selection=i) if isinstance(t, NamedRecipient) and names.count(t.name) > 1 else t
                 for i, t in enumerate(targets, 1))


def reconcile_recipients(draft, roster, typing):
    """A held lead turn can close a recipient while the failed brief waits."""
    if not draft.targets and not draft.retry:
        return
    original = draft.targets or draft.retry.targets
    targets = tuple(t for t in original if not isinstance(t, Followup) or t.id in roster.entries)
    if targets == original and not (typing and draft.targets):
        return
    brief = draft.brief if draft.targets else draft.retry.brief
    draft.keep_retry(targets, brief)
    if draft.targets:
        draft.targets = ()
        draft.brief = ""
    if not targets:
        progress("All retry recipients were closed.")
        if brief:
            progress("Unsent brief: " + diagnostic_text(roster.clean(brief)))
    elif targets != original:
        progress("Removed closed agents from retry. Use /agents retry for the others.")
    else:
        progress("Next message goes to the lead. Use /agents retry to restore the failed brief.")


def select(action, value, draft, roster, tools, client):
    if draft.images:
        raise ValueError("Agent assignments are text only. Use /detach to remove pending images.")
    if draft.brief and not draft.targets and action in ("use", "new", "retry"):
        raise ValueError("Send the lead message or clear the line and press Enter before selecting agents.")
    if action in ("use", "new") and (draft.brief or (draft.retry and draft.retry.brief)):
        raise ValueError("Finish the failed assignment or use /agents cancel before selecting other recipients.")
    if action == "new" and not value:
        return guided(roster, tools, client, draft.targets)
    if action == "use" and value:
        # Pin the full ID before any queued lead turn could change the roster.
        requests = direct_requests([item.strip() for item in value.split(",")], "")
        targets = tuple(replace(t, id=roster.resolve(t.id)) if isinstance(t, Followup) else t for t in requests)
    elif action == "context":
        if not draft.targets:
            raise ValueError("Choose recipients first with /agents use or /agents new.")
        context, count = context_choice(value)
        targets = tuple(replace(t, context=context, context_turns=count) for t in draft.targets)
    elif action == "retry" and not value:
        if not draft.retry:
            raise ValueError("No failed recipients to retry.")
        targets = draft.retry.targets
    else:
        raise ValueError("Use /agents for available profiles, IDs and commands.")
    roster.validate(targets, tools, client)
    return targets


def clear(value, draft, roster, session):
    if session.unverified is not None:
        raise ValueError("Use /save to verify the previous save before clearing agents.")
    if draft.targets:
        raise ValueError("Use /agents cancel before clearing agents.")
    if not value:
        progress("Use /agents clear all to close all agents and remove their private histories. Parent reports remain.")
        return
    key = "" if value == "all" else roster.resolve(value)
    saved = session.info.agents if session.info else {}
    confirmation = ""
    if not key and saved:
        progress(f"Clearing {len(saved)} saved agent histories. Parent reports will remain.")
        confirmation = "the agent roster"
    elif key in saved and key != "#" + value.removeprefix("#"):
        confirmation = f"agent {diagnostic_text(roster.clean(roster.entries[key].name))} ({key})"
    if confirmation and not confirm_delete(confirmation):
        progress("Cancelled. No agents removed.")
        return
    staged = session.close_agents(key, dirty=draft.dirty)
    if staged:
        progress("Removed from memory. Use /save to publish the removal. Parent reports remain.")
    else:
        progress(("Cleared all agents." if not key else "Cleared agent.") + " Parent reports remain.")


def agent_notice(tools):
    roster = tools.agents
    if not tools.agents_enabled:
        progress(f"Subagents disabled. Open agents: {len(roster.entries)}/{roster.settings.max_agents}. "
                 "Conversations are preserved. Use /agents on to enable them for this chat.")
        return
    progress("Subagents enabled. Use /agents to choose recipients or inspect reports, /agents off to disable. "
             "Each assignment uses extra model requests. Saving this chat includes private "
             "agent messages and read results in plaintext.")
    if tools.access.write_approval == "never" and any(
            tool.writes and not tool.chat_command for tool in tools.values()):
        progress("Agents are read-only. The lead can act on their reports without asking before edits.")
    if "spawn_agent" not in tools or "followup_agent" not in tools:
        progress("Some agent tools are disabled. Use /tools to inspect them and /tools on NAME to enable one.")


def agents_command(argument, tools, draft, client, session, messages):
    roster = tools.agents
    action, _, value = argument.partition(" ")
    value = value.strip()
    if action in ("on", "off") and not value:
        if session.save_policy(draft.dirty, tools.agents_enabled).required:
            raise ValueError("Use /save before changing agent availability.")
        tools.set_agents(action == "on", client.model, messages)
        agent_notice(tools)
        if draft.targets and tools.agents_enabled:
            progress(recipient_hint(draft.targets, messages, roster))
    elif action == "cancel" and not value:
        if draft.targets:
            draft.brief = ""
        draft.targets = ()
        draft.retry = None
        progress("Agent selection removed.")
    elif not tools.agents_enabled:
        if action:
            raise ValueError("Subagents disabled. Use /agents on to enable them.")
        agent_notice(tools)
    elif not action:
        model = client.model
        route = f"{model.name} (effort: {model.reasoning_effort or 'provider default'})"
        if model.translator:
            route += f" (translator for tools: {model.translator.name})"
        progress("Subagents enabled. Use /agents off to disable them for this chat.")
        progress("Agent defaults: " + diagnostic_text(redact(route, roster.secrets)))
        progress(roster.describe(tools, client))
        progress("The lead can follow up with your agents. Only you can close them.")
        progress("Saving this chat includes private agent messages and read results in plaintext.")
        progress("/agents new sets up ad hoc or configured recipients. /agents use PROFILE[,PROFILE] or /agents use #ID "
                 "selects recipients for one message. /agents context none|recent N|full controls sharing.")
        progress("Use /agents cancel, /agents retry, /agents show #ID, /agents clear #ID or /agents clear all.")
        if draft.targets:
            progress(recipient_hint(draft.targets, messages, roster))
    elif action == "show" and value:
        progress(roster.show(value, tools, client))
    elif action == "clear":
        clear(value, draft, roster, session)
    else:
        draft.targets = select(action, value, draft, roster, tools, client)
        if action != "context":
            draft.brief = draft.retry.brief if action == "retry" else ""
        draft.retry = None
        if action == "retry":
            progress("Retry shares no parent dialogue. Use /agents context to select sharing again.")

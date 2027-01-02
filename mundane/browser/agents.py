"""Validate browser assignments and expose only the public portion of a chat's roster."""

import re
from dataclasses import replace
from time import monotonic

from ..agent_context import available, validate_context
from ..agent_runner import readers, validate_scope
from ..agent_store import KEY
from ..agents import MAX_GROUP, FollowupAgent, PresetSpawn, SpawnAgent, validate_profiles, validate_role
from ..diagnostics import redact


def valid_id(value):
    return isinstance(value, str) and KEY.fullmatch(value) is not None


def valid_action(data):
    fields = {"action", "revision", "conversation"}
    if type(data.get("conversation")) is not int:
        return False
    if data["action"] == "agents":
        return data.keys() == fields | {"enabled"} and type(data["enabled"]) is bool
    return (data.keys() == fields | {"id", "confirm"} and data["confirm"] is True
            and (data["id"] == "all" or valid_id(data["id"])))


def parse_targets(data, settings):
    """Reject forged fields before enqueueing. The worker checks grants and loads history."""
    items = data["targets"]
    if (data.keys() - {"requestId"} != {"question", "revision", "conversation", "targets"}
            or type(data["conversation"]) is not int or "\0" in data["question"]
            or not isinstance(items, list) or not 1 <= len(items) <= MAX_GROUP):
        raise ValueError
    if "requestId" in data and (not isinstance(data["requestId"], str)
                                or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", data["requestId"])):
        raise ValueError
    targets = []
    ids = set()
    for item in items:
        if not isinstance(item, dict) or "task" in item or item.get("context") == "current":
            raise ValueError
        for value in item.values():
            if isinstance(value, str):
                value.encode()
        if "id" in item:
            if not valid_id(item["id"]) or item["id"] in ids:
                raise ValueError
            ids.add(item["id"])
            target = FollowupAgent().validate(dict(item, task=""))
        elif "personality" in item:
            if item.keys() - {"personality", "model", "reasoning_effort", "context", "context_turns"}:
                raise ValueError
            options = dict(item)
            preset = settings.personality(options.pop("personality"))
            resolved = SpawnAgent().validate(dict(options, task="", name=preset.name, profile=preset.profile,
                                                  instructions=preset.instructions))
            target = PresetSpawn(**vars(resolved))
        else:
            if "profile" not in item:
                raise ValueError
            target = SpawnAgent().validate(dict(item, task=""))
            validate_role(target)
        validate_context(target.context, target.context_turns)
        targets.append(target)
    validate_profiles(targets)
    return targets


def pause_reason(chat, entry, allowed):
    if chat.tools.agents_enabled and entry.history is not None:
        try:
            chat.session.roster.access(entry, chat.client, allowed)
        except ValueError as error:
            return chat.session.roster.clean(str(error))
    return ""


def summary(chat, generation=0):
    """Build an immutable snapshot on the owner. Polling never loads or evicts a child."""
    roster = chat.session.roster
    enabled = chat.tools.agents_enabled
    settings = roster.settings
    allowed = readers(roster.workspace, chat.tools)
    entries = []
    for key, entry in roster.entries.items():
        paused = pause_reason(chat, entry, allowed)
        entries.append(dict(id=key, name=roster.clean(entry.name), profile=entry.profile, owner=entry.owner,
                            model=roster.clean(entry.model), effort=entry.reasoning_effort, saved=entry.saved,
                            unloaded=entry.history is None, paused=paused, lastFailure=entry.last_failure))
    exchanges, compacted = available(chat.messages)
    model = chat.client.model
    models = dict.fromkeys((model.name, *settings.allowed_models))
    policy = chat.session.save_policy(chat.dirty, enabled)
    personalities = [dict(key=p.key, name=roster.clean(p.name, session=True), profile=p.profile,
                          instructions=roster.clean(p.instructions, session=True)) for p in roster.visible_personalities()]
    return dict(enabled=enabled, max=settings.max_agents, entries=entries, readers=list(allowed),
                personalities=personalities,
                models=[name for name in models if roster.clean(name) == name], effort=model.reasoning_effort or "",
                exchanges=exchanges, compacted=compacted, generation=generation,
                cleanupPending=chat.session.cleanup_pending, unverified=chat.session.unverified is not None,
                toggleBlocked=policy.required, saveBlocked=policy.blocked)


def detail(chat, data):
    """Read one private report without putting it in every tab's action result."""
    if (data.keys() != {"conversation", "revision", "id"} or not valid_id(data["id"])
            or type(data["conversation"]) is not int or type(data["revision"]) is not int):
        raise ValueError
    registry = chat.registry
    key = data["id"]
    with chat.lock:
        if (registry.stopping or chat not in registry.chats.values() or chat.active or chat in registry.inspecting
                or chat.switched != data["conversation"] or chat.revision != data["revision"]
                or not chat.tools.agents_enabled or key not in chat.session.roster.entries):
            return 409, {"error": "The chat changed or is busy. Refresh and try again."}
        registry.inspecting.add(chat)
    try:
        roster = chat.session.roster
        entry = roster.load(key, roster.entries[key])
        route = entry.route
        validate_scope(route, roster.workspace)
        paused = pause_reason(chat, entry, readers(roster.workspace, chat.tools))
        details = dict(instructions=roster.clean(entry.instructions), report=roster.clean(entry.report),
                       mode=route["mode"], api=route["api"], translator=route["translator"],
                       translatorEffort=route["translator_effort"], paused=paused)
        with chat.lock:
            if registry.stopping or chat.revision != data["revision"]:
                return 409, {"error": "The chat changed. Refresh and try again."}
            roster.entries[key] = replace(entry, last_used=monotonic())
            # Refresh cache status without invalidating this dialog's revision.
            roster.evict()
            state = chat.info["agents"]
            rows = [dict(row, unloaded=False, paused=paused) if row["id"] == key else
                    dict(row, unloaded=True, paused="") if roster.entries[row["id"]].history is None else row
                    for row in state["entries"]]
            chat.info["agents"] = dict(state, entries=rows)
        # These are fixed reader names, also used to compute current access.
        return 200, dict(redact(details, chat.credentials, session=True), allowed=sorted(entry.allowed))
    except ValueError as error:
        return 422, {"error": redact(str(error), chat.credentials)}
    finally:
        with chat.lock:
            registry.inspecting.remove(chat)
            chat.lock.notify_all()

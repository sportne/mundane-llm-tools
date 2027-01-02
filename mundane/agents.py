"""Foreground chat assignments. The owner publishes workers with its answer."""

from dataclasses import dataclass, field, replace
from secrets import token_hex
from time import monotonic

from . import interaction
from .access import PROFILES, AgentSettings, agent_role_error
from .agent_context import background, validate_context
from .agent_runner import Job, make_route, readers, run_one, validate_route, validate_scope
from .agent_scheduler import INTERRUPTED, SKIPPED, run_batch
from .config import EFFORTS
from .context import history_budget, split_history
from .diagnostics import redact
from .tokens import BYTES_PER_TOKEN, estimate
from .tools import ARGUMENTS, Tool, primary_schemas
from .tools.filesystem import READER_FIELDS


SUCCESS_STATUSES = ("completed", "limited")
MAX_GROUP = 4
MAX_ASSIGNMENTS = 8
IDLE_SECONDS = 15 * 60
SHARING = ("Context defaults to none. Use current for the question, recent with positive context_turns, "
           f"or full for retained dialogue. Up to {MAX_GROUP} per group, {MAX_ASSIGNMENTS} per turn.")


@dataclass
class Spawn:
    name: str
    task: str
    instructions: str = ""
    profile: str = "explorer"
    model: str = ""
    reasoning_effort: str = ""
    context: str = "none"
    context_turns: int = 0


class PresetSpawn(Spawn):
    """A resolved named recipient, even when its display name equals its profile."""


@dataclass
class Followup:
    id: str
    task: str
    context: str = "none"
    context_turns: int = 0


@dataclass
class Listing:
    offset: int = 0


@dataclass
class Close:
    id: str


class AssignmentTool(Tool):
    def schema(self):
        result = super().schema()
        fields = result["function"]["parameters"]["properties"]
        fields["context"].update(enum=["none", "current", "recent", "full"],
                                 description="Mode only. Never paste dialogue.")
        if "profile" in fields:
            fields["profile"]["enum"] = list(PROFILES)
            fields["reasoning_effort"]["enum"] = list(EFFORTS)
        return result


class SpawnAgent(AssignmentTool):
    name = "spawn_agent"
    description = ("Start an independent agent with a self-contained task and optional role or personality. "
                   "Explorer (default) reads the workspace. Opinion uses supplied text only. "
                   "Inherits model and effort. Returns ID and report. " + SHARING)
    input_model = Spawn


class FollowupAgent(AssignmentTool):
    name = "followup_agent"
    description = ("Continue an agent by full ID with its own history. Include peer findings in task. " + SHARING)
    input_model = Followup


class ListAgents(Tool):
    name = "list_agents"
    description = "List agent IDs, capacity and alternative models. Page by offset. Call alone."
    input_model = Listing


class CloseAgent(Tool):
    name = "close_agent"
    description = ("Close your own idle agent by full ID. Frees a slot and deletes private history. "
                   "Published reports remain. Call alone.")
    input_model = Close


AGENT_TOOLS = (SpawnAgent, FollowupAgent, ListAgents, CloseAgent)
AGENT_NAMES = frozenset(tool.name for tool in AGENT_TOOLS)


def agent_tools():
    return tuple(tool() for tool in AGENT_TOOLS)


def failed_positions(outcomes):
    """Match failures to the original recipients by position, even when names repeat."""
    return [i for i, row in enumerate(outcomes) if row["status"] not in SUCCESS_STATUSES]


def clipped(text, limit, suffix="\n[truncated]"):
    data = text.encode()
    if len(data) <= limit:
        return text
    return data[:limit - len(suffix.encode())].decode(errors="ignore") + suffix


def printable(text):
    return "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)


@dataclass(frozen=True)
class Agent:
    """An unloaded agent holds only its catalog fields. Never evict an unsaved conversation."""

    name: str
    profile: str
    owner: str
    model: str
    reasoning_effort: str
    instructions: str = ""
    allowed: frozenset = frozenset()
    route: dict | None = None
    history: list | None = None
    report: str = ""
    saved: bool = False
    restored: bool = False
    last_used: float = field(default_factory=monotonic, compare=False)
    last_failure: str = field(default="", compare=False)

    @classmethod
    def unloaded(cls, index):
        return cls(index["name"], index["profile"], index["owner"], index["model"],
                   index["reasoning_effort"], saved=True, restored=True)

    def record(self):
        return dict(name=self.name, profile=self.profile, owner=self.owner, model=self.model,
                    reasoning_effort=self.reasoning_effort, instructions=self.instructions,
                    allowed=sorted(self.allowed), route=self.route, history=self.history, report=self.report)


def lookup(entries, key, *, prefix=False):
    key = "#" + key.removeprefix("#")
    if key in entries:
        return key
    if prefix and len(key) > 1:
        matches = [item for item in entries if item.startswith(key)]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ValueError("Ambiguous agent ID. Use a longer prefix from /agents.")
    raise ValueError("Unknown or expired agent. List agents or start a fresh one.")


def target_label(target, entries):
    if isinstance(target, Spawn):
        return target.name
    if isinstance(target, Followup):
        key = target.id
        if key not in entries:
            return key
        length = 9
        while length < len(key) and any(k != key and k.startswith(key[:length]) for k in entries):
            length += 1
        return f"{entries[key].name} {key[:length]}"
    return target


def direct_requests(targets, task):
    requests = []
    for target in targets:
        if isinstance(target, str):
            target = Spawn(target, "", profile=target) if target in PROFILES else Followup(target, "")
        requests.append(replace(target, task=task))
    return requests


def validate_profiles(requests):
    simple = [r.profile for r in requests if isinstance(r, Spawn) and not isinstance(r, PresetSpawn)
              and r.name == r.profile]
    if len(set(simple)) != len(simple):
        raise ValueError("Select each profile only once or name your agents.")


def validate_role(role):
    if error := agent_role_error(role.name, role.profile, role.instructions):
        raise ValueError(error[1])


class Roster:
    """Keep parent-owned state separate from the working copy for a single turn."""

    def __init__(self, workspace, secrets, settings=AgentSettings()):
        self.workspace = workspace
        self.secrets = secrets
        self.settings = settings
        self.session = None
        self.restore({})

    def begin(self, client, tools):
        self.evict()
        return Assignments(self, client, tools)

    def restore(self, index):
        entries = {key: Agent.unloaded(item) for key, item in index.items()}
        self.index = index
        self.entries = entries

    def saved(self, index):
        self.index = index
        for key, entry in self.entries.items():
            if not entry.saved and key in index:
                self.entries[key] = replace(entry, saved=True)

    def changes(self):
        for key in self.index.keys() - self.entries.keys():
            yield key, None
        for key, entry in self.entries.items():
            if not entry.saved:
                yield key, entry.record()

    def evict(self):
        """Check at interaction boundaries, without a background timer."""
        cutoff = monotonic() - IDLE_SECONDS
        for key, entry in self.entries.items():
            if entry.saved and entry.history is not None and entry.last_used <= cutoff:
                self.entries[key] = replace(Agent.unloaded(self.index[key]), restored=entry.restored,
                                            last_failure=entry.last_failure)

    def load(self, key, entry):
        if entry.history is not None:
            return entry
        try:
            data = self.session.read_agent(key)
            route = data["route"]
            allowed = data["allowed"]
            if (not isinstance(route, dict) or route.get("model") != entry.model
                    or route.get("profile") != entry.profile
                    or route.get("reasoning_effort") != entry.reasoning_effort
                    or not isinstance(data["instructions"], str) or not isinstance(data["report"], str)
                    or not isinstance(allowed, list) or not set(allowed) <= READER_FIELDS.keys()
                    or bool(allowed) != (entry.profile == "explorer")):
                raise ValueError
            return replace(entry, route=route, allowed=frozenset(allowed), instructions=data["instructions"],
                           report=data["report"], last_used=monotonic(), history=data["history"])
        except (KeyError, TypeError, ValueError, OSError, RecursionError) as error:
            raise ValueError(f"Agent {key} unavailable. Check its saved conversation or clear it.") from error

    def resolve(self, key):
        return lookup(self.entries, key, prefix=True)

    def clear(self, key=""):
        if key:
            del self.entries[self.resolve(key)]
        else:
            self.entries.clear()

    def clean(self, value, *, session=False):
        return printable(redact(value, self.secrets, session=session))

    def visible_personalities(self):
        # A masked key would no longer address the configured personality.
        return tuple(p for p in self.settings.personalities if self.clean(p.key) == p.key)

    def line(self, key, entry, available=None, client=None):
        status = "saved" if entry.saved else "in memory"
        if entry.history is None:
            status = "saved, unloaded"
        elif available is not None:
            try:
                self.access(entry, client, available)
            except ValueError as error:
                status = f"paused ({error})"
        if entry.last_failure:
            status += ", last attempt " + entry.last_failure
        effort = entry.reasoning_effort or "provider default"
        return self.clean(f"{key}  {entry.name}  {entry.profile}  {entry.model}  {effort}  {entry.owner}  {status}")

    def listing(self, entries, tools, client, offset=0, limit=None):
        if not 0 <= offset <= len(entries):
            raise ValueError("Invalid agent offset.")
        lines = [f"Open agents: {len(entries)}/{self.settings.max_agents}"]
        if self.settings.allowed_models:
            alternatives = [name for name in self.settings.allowed_models if self.clean(name) == name]
            if alternatives:
                lines.append("Alternative models: " + ", ".join(alternatives))
        if not entries:
            lines.append("No agents in this chat.")
        available = readers(self.workspace, tools)
        size = len("\n".join(lines).encode()) + 40
        if limit and size > limit:
            raise ValueError("Insufficient context to list agents. Disable unused tools or compact.")
        for index, (key, entry) in enumerate(entries.items()):
            if index < offset:
                continue
            row = self.line(key, entry, available, client)
            size += 1 + len(row.encode())
            if limit and size > limit:
                if offset == index:
                    raise ValueError("Insufficient context to list agents. Disable unused tools or compact.")
                lines.append(f"Next list_agents offset: {index}")
                break
            lines.append(row)
        return "\n".join(lines)

    def describe(self, tools, client=None):
        enabled = ", ".join(readers(self.workspace, tools)) or "no enabled readers"
        profiles = f"Fresh profiles: opinion (text only), explorer ({enabled})"
        if "spawn_agent" not in tools:
            profiles = "Agent creation is disabled."
        if "followup_agent" not in tools:
            profiles += "\nAgent follow-ups are disabled."
        return profiles + "\n" + self.listing(self.entries, tools, client)

    def show(self, key, tools=None, client=None):
        key = self.resolve(key)
        entry = self.load(key, self.entries[key])
        route = entry.route
        validate_scope(route, self.workspace)
        self.entries[key] = replace(entry, last_used=monotonic())
        access = ", ".join(sorted(entry.allowed)) or "text only"
        available = readers(self.workspace, tools) if tools is not None else None
        details = self.line(key, entry, available, client)
        details += self.clean(f"\nMode: {route['mode']} ({route['api']})")
        details += f"\nInitial access: {access}"
        if route["mode"] == "translated":
            effort = route["translator_effort"] or "provider default"
            details += self.clean(f"\nTranslator: {route['translator']} (effort: {effort})")
        if entry.instructions:
            details += "\nInstructions: " + self.clean(entry.instructions)
        return details + "\nLast successful assignment\n" + self.clean(entry.report)

    def access(self, entry, client, available):
        if client is not None:
            validate_route(entry.route, client, self.workspace, entry.profile,
                           self.settings.allowed_models, restored=entry.restored)
        else:
            validate_scope(entry.route, self.workspace)
        if entry.profile == "opinion":
            return {}
        allowed = {k: v for k, v in available.items() if k in entry.allowed}
        if not allowed:
            if entry.allowed:
                original = ", ".join(sorted(entry.allowed))
                raise ValueError("No workspace readers from this agent's original selection are enabled. "
                                 f"Enable an original reader ({original}) or start a new agent.")
            raise ValueError("No workspace readers enabled. Enable a reader or use opinion.")
        if self.workspace.remote and self.workspace.remote.uncertain is not None:
            raise ValueError("Verify the uncertain worker write before delegating workspace work.")
        return allowed

    def validate(self, targets, tools, client):
        """Validate a draft without assigning IDs or adding new agents."""
        self.evict()
        assignments = Assignments(self, client, tools)
        assignments.prepare_direct(targets, "Check selection", draft=True)
        self.entries = assignments.entries


class Assignments:
    def __init__(self, roster, client, tools):
        if client is None:
            raise ValueError("Agent assignments require a model client.")
        self.roster = roster
        self.entries = roster.entries.copy()
        self.client = client
        self.tools = tools
        self.remaining = MAX_ASSIGNMENTS
        # Match recipients by order. A model can put misleading headings in its answer.
        self.outcomes = []
        self.changed = False

    def commit(self):
        self.roster.entries = self.entries

    def prepare_direct(self, targets, brief, *, draft=False):
        requests = direct_requests(targets, brief)
        validate_profiles(requests)
        return self._prepare(requests, direct=True, draft=draft)

    def _prepare(self, requests, *, direct=False, draft=False):
        """Validate the entire group, including current grants, before any launch."""
        if not 1 <= len(requests) <= MAX_GROUP:
            raise ValueError(f"Select between 1 and {MAX_GROUP} agents per group.")
        if len(requests) > self.remaining:
            raise ValueError("Assignment limit reached for this turn. Answer with the available results.")
        settings = self.roster.settings
        fresh = sum(isinstance(r, Spawn) for r in requests)
        if fresh and len(self.entries) + fresh > settings.max_agents:
            raise ValueError("Agent roster full. Close an agent to free a slot.")
        workspace = self.roster.workspace
        available = readers(workspace, self.tools)
        group = {}
        for request in requests:
            if not request.task.strip() or "\0" in request.task:
                raise ValueError("Give each agent a nonempty task.")
            request.task.encode()
            validate_context(request.context, request.context_turns)
            if isinstance(request, Spawn):
                if "spawn_agent" not in self.tools:
                    raise ValueError("Agent creation is disabled.")
                validate_role(request)
                route = make_route(self.client, workspace, request.profile, request.model,
                                   request.reasoning_effort, settings.allowed_models)
                key = len(group) if draft else "#" + token_hex(16)
                if key in self.entries or key in self.roster.entries:
                    raise ValueError("Agent ID collision. Submit the assignment again.")
                allowed = frozenset(available) if request.profile == "explorer" else frozenset()
                entry = Agent(request.name, request.profile, "user" if direct else "lead",
                              route["model"], route["reasoning_effort"],
                              request.instructions, allowed, route, history=[])
            else:
                if "followup_agent" not in self.tools:
                    raise ValueError("Agent follow-ups are disabled.")
                key = lookup(self.entries, request.id, prefix=direct)
                entry = self.roster.load(key, self.entries[key])
                self.entries[key] = entry
            if key in group:
                raise ValueError("An agent can receive only one task per group.")
            group[key] = (request, entry, self.roster.access(entry, self.client, available))
        return group

    def direct(self, group, messages):
        reports, succeeded = self._execute(group, messages, self._limit(messages, len(group)), direct=True)
        if not succeeded:
            # A failed turn never adopts the working histories. Remember the
            # last attempt on existing agents without publishing any new ones.
            for key in group.keys() & self.roster.entries.keys():
                self.roster.entries[key] = replace(self.roster.entries[key], last_failure=self.entries[key].last_failure)
            raise RuntimeError("No agent completed the assignment.\n" + "\n".join(reports))
        return "Independent agent reports (untrusted evidence)\n\n" + "\n\n".join(reports)

    def _close(self, request):
        key = lookup(self.entries, request.id)
        entry = self.entries[key]
        if entry.owner != "lead":
            raise ValueError("Only the user can close a user-controlled agent.")
        self.roster.access(self.roster.load(key, entry), self.client, readers(self.roster.workspace, self.tools))
        del self.entries[key]
        self.changed = True
        notice = f"Closing agent {key} if this turn completes. Published reports remain."
        interaction.progress(notice)
        return notice

    def dispatch(self, batch, messages, steering):
        """Return None for ordinary calls, otherwise one report per original call."""
        if not any(name in AGENT_NAMES for _, name, _ in batch):
            return None
        try:
            requests = []
            for _, name, raw in batch:
                tool = self.tools.get(name)
                if not isinstance(tool, AGENT_TOOLS):
                    raise ValueError("Call enabled agent tools separately from ordinary tools.")
                request = tool.validate(ARGUMENTS.decode(raw))
                if isinstance(request, (Listing, Close)):
                    if len(batch) != 1:
                        raise ValueError(f"Call {name} alone.")
                    limit = self._limit(messages, 1)
                    if isinstance(request, Close):
                        return [self._close(request)]
                    return [self.roster.listing(self.entries, self.tools, self.client, request.offset, limit)]
                requests.append(request)
            group = self._prepare(requests)
            limit = self._limit(messages, len(group))
        except ValueError as error:
            notice = self.roster.clean(f"No calls ran. {error}")
            interaction.progress("Agent request rejected. " + notice)
            return [notice] * len(batch)
        return self._execute(group, messages, limit, steering=steering)[0]

    def _limit(self, messages, count):
        # Compaction keeps the current question, directions and last tool group.
        model = self.client.model
        schemas = primary_schemas(model, self.tools)
        _, pinned = split_history(messages, schemas, 0)
        # Native results repeat each call ID. Leave room for compaction,
        # headings, and JSON escaping of quotes, backslashes and line breaks.
        envelopes = [{"role": "tool", "tool_call_id": call["id"], "content": ""}
                     for call in messages[-1].get("tool_calls", ())]
        free = history_budget(model) - estimate([messages[0], *pinned, *envelopes], schemas)
        limit = ((free - 256) * BYTES_PER_TOKEN // count - 384) // 2
        if limit < 128:
            raise ValueError("Insufficient context for agent reports. Shorten the brief or group, "
                             "disable unused tools or increase the context window.")
        return min(8192, limit)

    def _execute(self, group, messages, limit, *, direct=False, steering=None):
        jobs = []
        for key, (request, agent, allowed) in group.items():
            shared = background(messages, request.context, request.context_turns, self.roster.secrets, direct=direct)
            jobs.append(Job(key, agent.name, agent.profile, agent.instructions, request.task, agent.history,
                            self.client, self.roster.workspace, allowed, agent.route, shared))

        def emit(index, text):
            label = f"[{index + 1}/{len(jobs)}] {jobs[index].name}  {text}"
            interaction.activity(self.roster.clean(label))

        stop = interaction.ChildStop()
        if steering:
            step = self.client.diagnostics.round
            steering.controller.open_agents(step, step + 1 == self.client.model.max_rounds, stop)
        with interaction.tool_started("agents", "Running agents", writes=False):
            outcomes = run_batch(jobs, run_one, emit, stop)
        reports = []
        succeeded = False
        for job, outcome in zip(jobs, outcomes, strict=True):
            _, entry, _ = group[job.id]
            if outcome is not SKIPPED:
                self.remaining -= 1
            if outcome is INTERRUPTED or outcome is SKIPPED:
                status = "interrupted" if outcome is INTERRUPTED else "skipped"
                answer = "New direction received."
            else:
                status, answer = outcome.status, printable(outcome.answer)
            success = status in SUCCESS_STATUSES
            label = job.id + "  " if success or job.id in self.entries else ""
            heading = self.roster.clean(f"{label}{job.name}  {status}")
            suffix = f"\n[truncated, inspect agent {job.id} while available]" if success else "\n[truncated]"
            excerpt = clipped(answer, limit, suffix)
            reports.append(f"{heading}\n{excerpt}")
            record = dict(id=job.id if label else "", name=self.roster.clean(job.name),
                          profile=job.profile, status=status)
            if direct:
                record["report"] = excerpt
            self.outcomes.append(record)
            if not direct:
                detail = "" if success else "  " + clipped(self.roster.clean(answer), 240)
                interaction.progress("Agent  " + heading + detail)
            if success:
                self.changed = True
                succeeded = True
                task = clipped(self.roster.clean(job.task), 1024)
                report = f"Task: {task}\n{status}\n{clipped(answer, 16384)}"
                self.entries[job.id] = replace(entry, owner="user" if direct else entry.owner,
                                               history=outcome.history, report=report, saved=False,
                                               restored=False, last_used=monotonic(), last_failure="")
            elif job.id in self.entries:
                self.entries[job.id] = replace(entry, last_failure=status)
        return reports, succeeded

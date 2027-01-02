"""Execute browser turns on the main thread or a read-only worker and publish snapshots."""

import os
import time
from copy import copy, deepcopy
from dataclasses import replace
from threading import BoundedSemaphore

from .. import interaction
from ..agent import system_message
from ..agents import failed_positions
from ..chat import chat_turn, format_direct_question, prepare_chat, set_delegation, turn_question, valid_tool_names
from ..context import compact, history_budget
from ..config import credential_values
from ..diagnostics import Diagnostics, redact
from ..merge.host import Files
from ..message_times import timestamp
from ..models import advertised, endpoint, model_state, remember_catalog, select_model, valid_name
from ..sessions import Session, title_text
from ..tokens import estimate
from ..tools import primary_schemas
from ..access import Access
from ..workspace import prepare
from .services import register
from .operations import ERRORS, Operations
from .inputs import ChatInputs
from .migrations import MigrationActions
from . import agents, merges
from .reviews import REVIEW_ACTIONS, run_review
from .conversations import catalog, public_turn, restore_work, transcript


PAGE_SIZE = 24


# Anyone can change a form in their own tab. Check the fields again here before a request
# from sessions.js or tools.js can reach the workspace.
def valid_request(data, services, available):
    action = data["action"]
    fields = {"action", "revision"}
    if action in ("new", "load") and "discard" in data:
        if type(data["discard"]) is not bool:
            return False
        fields.add("discard")
    if action == "delegation":
        return data.keys() == fields | {"enabled"} and type(data["enabled"]) is bool
    if action == "tool":
        if type(data.get("enabled")) is not bool:
            return False
        if data.keys() == fields | {"names", "enabled"}:
            return valid_tool_names(data["names"], available)
        return (data.keys() == fields | {"name", "enabled"}
                and isinstance(data["name"], str) and (data["name"] == "all" or data["name"] in available))
    if action in ("model", "models"):
        if data.get("role", "primary") not in ("primary", "translator"):
            return False
        if action == "models":
            return data.keys() == fields or data.keys() == fields | {"role"}
        return data.keys() == fields | {"role", "name"} and (data["name"] is None or valid_name(data["name"]))
    if action in ("new", "refresh", "compact"):
        return data.keys() == fields
    if action in ("save", "rename"):
        return data.keys() == fields | {"name"} and isinstance(data["name"], str)
    if action == "check":
        return (data.keys() == fields | {"service"} and isinstance(data["service"], str)
                and data["service"] in services)
    if action == "delete":
        fields.add("confirm")
        if not isinstance(data.get("confirm"), str) or not data["confirm"]:
            return False
    return (action in ("load", "delete") and data.keys() == fields | {"id"}
            and isinstance(data["id"], str) and bool(data["id"]))


class Chat(MigrationActions, Operations):

    def __init__(self, client, access, services=None, *, extra_tools=(), migrations=None, secondary=False,
                 service_registry=None, enabled=()):
        super().__init__(client)
        for value in credential_values(access.credentials):
            self.diagnostics.add_secret(value)
        if services is None:
            services = {}
        if not isinstance(services, dict):
            raise ValueError("Invalid [services] configuration.")
        self.settings = access
        self.inputs = ChatInputs(self)
        self.merge_files = None
        with_merge = not secondary and "merge" in enabled
        self.service_settings = deepcopy(services)
        # register() binds a connection to the owning chat. Keep pristine demo tools.
        extra_tools = tuple(extra_tools)
        self.extra_tools = tuple(copy(tool) for tool in extra_tools)
        try:
            # File operations run in Python, locally or in the worker. In both cases the
            # approval callback lets the page show a proposal and send back a decision.
            if isinstance(access, Access):
                access = replace(access, approve=self.approve)
                workspace = prepare(access)
                if with_merge:
                    self.merge_files = Files(access)
            else:
                from ..remote_worker import Worker
                from ..merge.remote import RemoteFiles
                # None omits Merge from the worker. An empty map enables Merge without checks.
                commands = access.commands.get("merge", {}) if with_merge else None
                self.remote = Worker(access, client.model, None, None, approve=self.approve, merge_commands=commands,
                                     chat=not secondary, approve_command=self.approve_command)
                workspace = self.remote.start()
                if with_merge:
                    self.merge_files = RemoteFiles(self.remote, workspace)
                access = workspace.access
            self._configure(workspace, access, services, extra_tools, secondary, service_registry)
            if migrations is not None:
                self.configure_migrations(*migrations)
            else:
                self.info.update(self.workspace_labels(access))
            self.info.update(withReview=not secondary and "review" in enabled, withMerge=with_merge)
            if with_merge:
                self.info["mergeCommands"] = {name: cmd["permission"] for name, cmd in self.merge_files.commands.items()}
                try:
                    self.info["mergePlans"] = merges.saved(self)
                except ERRORS:
                    self.info["mergePlans"] = []
        except BaseException:
            if self.remote:
                self.remote.close()
            raise

    def configure_migrations(self, host, run_settings=None):
        super().configure_migrations(host, run_settings)
        if self.remote:
            # Chat and Merge share a worker. Migration has another writer on the same files.
            self.remote.before_write = host.require_settled
        # Account for any additional reviewer credentials when displaying startup labels.
        self.info.update(model_state(self.client))
        self.info["agents"] = agents.summary(self, self.info["agents"]["generation"])
        self.info["sessions"] = [dict(row, name=redact(self.items[row["id"]].name, self.credentials))
                                 for row in self.info["sessions"]]

    def open_chat(self):
        """Start from the launch settings, never the current chat's model or tool selection."""
        diagnostics = Diagnostics(self.diagnostics.verbose)
        diagnostics.secrets.extend(self.credentials)
        client = type(self.client)(self.client.startup_model, diagnostics, budget=self.client.budget,
                                   cooldowns=self.client.cooldowns)
        access = self.settings
        readonly = self.registry.parallel
        if readonly:
            access = replace(access, writable=(), write_approval="disabled", commands={}, unavailable_commands={},
                             git_exclusions=access.writable + access.git_exclusions)
        extras = [tool for tool in self.extra_tools if not (readonly and tool.writes)]
        other = Chat(client, access, self.service_settings, extra_tools=deepcopy(extras), secondary=True)
        expected = {name for name, tool in self.tools.registry.items() if not (readonly and tool.writes)}
        if other.tools.registry.keys() != expected or (readonly and other.info["writeTools"]):
            raise ValueError("The available tools changed. Restart the browser server.")
        for key in ("demo", "demoGit", "simulated", "setupWarnings"):
            if key in self.info:
                other.info[key] = self.info[key]
        return other

    def _configure(self, workspace, access, services, extra_tools, secondary, service_registry):
        client = self.client
        self.context = access
        for tool in extra_tools:
            workspace.tools[tool.name] = tool
        self.session = Session(self.context, client.diagnostics.secrets, automatic=bool(access.history_days),
                               cleanup=not secondary, track_work=True)
        self.tools = prepare_chat(workspace, client.diagnostics, services, self.session.history,
                                  agents=self.settings.agents, approve_command=self.approve_command,
                                  service_registry=service_registry)
        self.session.roster = self.tools.agents
        self.tools.agents.session = self.session
        self.services, states = register(self, services)
        commands = {name: dict(permission=tool.permission, writes=tool.rewrites)
                    for name, tool in self.tools.available.items() if tool.chat_command}
        writers = [name for name, tool in self.tools.items() if tool.writes and name not in commands]
        self.messages = [system_message(client.model, self.tools.instructions, self.tools)]
        self.schemas = primary_schemas(client.model, self.tools)
        self.used = estimate(self.messages, self.schemas)
        self.current = self.messages
        # messages holds model context, including internal instructions. turns holds the
        # smaller, displayable conversation used by conversation.js.
        self.turns = []
        self.switched = 0
        self.dirty = False
        self.comparison = None
        self.evidence_slots = BoundedSemaphore(2)
        # Registration gives a new secondary the latest shared catalog.
        self.items, rows = ({}, []) if secondary else catalog(self.session)
        # These values become named properties in the JSON state. For example, app.js reads
        # data.roots to populate the workspace panel.
        self.info = dict(withPort=False, services=states,
                         **model_state(client), primaryRevision=0, window=client.model.context_window,
                         roots=access.relative_roots(access.readable), agents=agents.summary(self), agentReceipts=[],
                         configuredWritable=access.relative_roots(access.writable),
                         configuredPolicy=access.write_approval if writers else "disabled", writeTools=writers,
                         chatCommands=commands, unavailableCommands=self.tools.unavailable_commands,
                         unavailableWorkspace=redact(self.tools.unavailable_workspace, self.credentials),
                         commandHost=redact(self.tools.command_host, self.credentials),
                         commandDirectory=redact(self.tools.command_directory, self.credentials),
                         days=access.history_days, sessions=rows, selected=None, dirty=False, completed=0,
                         pendingSave=False, recentWork=[],
                         activity=None, reviewActivity=None, previousReport=None)
        self.update_tools()

    def update_tools(self):
        enabled = any(name in self.tools for name in self.info["writeTools"])
        self.info.update(tools=list(self.tools), availableTools=list(self.tools.available),
                         descriptions={name: tool.description for name, tool in self.tools.available.items()},
                         writable=self.info["configuredWritable"] if enabled else [],
                         policy=self.info["configuredPolicy"] if enabled else "disabled")

    def enqueue(self, data):
        with self.lock:
            if self.active or data.get("conversation", self.switched) != self.switched:
                return False
            action = data["action"]
            state = self.info["agents"]
            # The offline walkthrough scripts only the lead. Children use a real provider.
            if self.info.get("demo") and (action == "agents" or data.get("targets")):
                return False
            if self.inputs.pending and action != "save":
                # A broken private checkpoint can block both Save and a held follow-up.
                if not (action == "agentClose" and state["saveBlocked"] and self.inputs.pending.held
                        and data["id"] != "all" and any(e["id"] == data["id"] and not e["saved"]
                                                        for e in state["entries"])):
                    return False
            if action == "agentClose" and state["unverified"]:
                return False
            if action == "agents" and state["toggleBlocked"]:
                return False
            if state["saveBlocked"] and action in ("chat", "compact"):
                return False
            targets = data.get("targets")
            if targets or action == "agentClose":
                if not state["enabled"]:
                    return False
                if action == "agentClose" and data["id"] != "all" and data["id"] not in self.tools.agents.entries:
                    return False
                if data.get("requestId") and any(item["requestId"] == data["requestId"]
                                                 for item in self.info["agentReceipts"]):
                    return False
                if targets and any(getattr(t, "id", None) and t.id not in self.tools.agents.entries for t in targets):
                    return False
            job = super().enqueue(data)
            if job and targets:
                question = format_direct_question(targets, data["question"], self.tools.agents.entries)
                self.active.update(direct=True, requestId=data.get("requestId"),
                                   question=redact(question, self.credentials, session=True))
            return job

    def snapshot(self, after=-1, seen=0):
        with self.lock:
            state = super().snapshot(after, seen)
            if state is None:
                return None
            if after >= state.get("mergeRevision", 0):
                state.pop("merge", None)
            # A stale tab's seen count belongs to the previous conversation.
            reset = self.switched > 0 and after < self.switched
            start = max(0 if reset else seen, len(self.turns) - PAGE_SIZE)
            state.update(start=start, pageSize=PAGE_SIZE, used=self.used, historyBudget=history_budget(self.client.model),
                         count=len(self.turns),
                         sessionRoot=redact(str(self.session.root) + os.sep, self.credentials, session=True),
                         pendingInput=self.inputs.preview(), inputReceipts=list(self.inputs.receipts.values()),
                         turns=self.turns[start:], reset=reset, conversation=self.switched)
            return state

    # conversation.js sends the conversation ID and turn count it saw. If either changed,
    # ask the tab to refresh instead of mixing pages from different snapshots.
    def transcript_page(self, conversation, count, start):
        # Public turns are immutable once published. Export is the same data across all pages.
        with self.lock:
            if conversation != self.switched or count != len(self.turns):
                return None
            return self.turns.copy() if start is None else self.turns[start:start + PAGE_SIZE]

    def service_result(self, name, status, hint):
        with self.lock:
            services = self.info["services"].copy()
            services[name] = dict(services[name], status=status, hint=hint, checked=int(time.time() * 1000))
            self.info["services"] = services
            self.revision += 1

    def ask(self, question, result, images=(), targets=()):
        workers = self.tools.agents.begin(self.client, self.tools) if self.tools.agents_enabled else None
        try:
            turn, answer = chat_turn(self.client, self.messages, self.tools, self.context, question,
                                     session=self.session, sent_at=self.active["sentAt"], images=images,
                                     steering=self.inputs, workers=workers, targets=targets)
        finally:
            self.inputs.close_round()
            self.inputs.show_preview("", "draft")
            if workers and not targets:
                result["agentReports"] = workers.outcomes
        self.commit()
        self.messages = turn
        if workers:
            workers.commit()
            if targets:
                result["agentReports"] = workers.outcomes
        self.dirty = True
        self.session.finish_work("answered")
        try:
            if self.session.completed(turn_question(turn), answer, turn):
                result["error"] = "Answer saved after interruption. Review before continuing."
            self.dirty = not self.session.autosave
        except ERRORS as error:
            result["error"] = f"Automatic save failed. Save manually before sending another message or leaving. {error}"
        return answer

    def manage(self, action, data, result):
        session = self.session
        if action in ("load", "delete"):
            item = self.items.get(data["id"])
            if not item:
                raise ValueError("Session unavailable. Refresh the list.")
            if item != data.get("expected", item):
                raise ValueError("Session changed on disk. Refresh the list and try again.")
            if session.info and item.id == session.info.id and not (action == "load" and session.unverified):
                raise ValueError("Choose a different session first.")
        if action in ("new", "load"):
            if action == "new":
                session.reset(into=self.messages)
                turns = []
            else:
                messages = session.load(self.client, item.name, expected=item, into=self.messages)
                turns = transcript(messages, session)
                if session.info.pending:
                    turns.append(public_turn(session.info.pending, None,
                                             sent_at=session.info.pending_at,
                                             error="No saved reply. Check for file changes before retrying."))
                    if session.info.pending_images:
                        turns[-1]["imageCount"] = session.info.pending_images
                restore_work(turns, session)
            self.tools.set_agents(self.settings.agents.enabled, self.client.model, self.messages)
            self.schemas = primary_schemas(self.client.model, self.tools)
            self.dirty = False
            return redact(turns, session.credentials, session=True)
        if action == "save":
            if len(self.messages) == 1 and not session.pending:
                raise ValueError("Send a message before saving.")
            if session.info and session.info.kept:
                session.save(self.messages)
            else:
                session.save(self.messages, name=data["name"])
            self.dirty = False
            result["message"] = "Session saved."
        elif action == "rename":
            session.rename(data["name"])
            result["message"] = "Session renamed."
        elif action == "delete":
            if data["confirm"] != item.name:
                raise ValueError("Confirm the exact session name before deleting.")
            session.delete(item.name, lambda name: name == data["confirm"], expected=item)
            result["message"] = "Session deleted."
        elif action == "compact":
            if len(self.messages) == 1:
                raise ValueError("There is no conversation to compact.")
            session.readable_scope()
            compacted = self.messages.copy()
            if compact(self.client, compacted, self.schemas, history_budget(self.client.model), manual=True):
                self.commit()
                session.commit_compaction(self.messages, compacted)
                self.dirty = not session.autosave
                used = estimate(self.messages, self.schemas)
                result["message"] = f"Context reduced from {self.used:,} to {used:,} tokens."
            else:
                result["message"] = "The summary was longer. Context unchanged."
        elif action == "check":
            if not self.services[data["service"]].check():
                # The connection already published a safe status. Do not
                # include transport details in the chat or action result.
                result["error"] = "Service check failed. See Tools for details."
            self.commit()
        elif action == "models":
            target = endpoint(self.client, result["role"])
            entries = target.list_models()
            self.commit()
            remember_catalog(target, entries)
            result["models"] = [[redact(entry["id"], session.credentials), *advertised(entry)]
                                for entry in entries]
        elif action == "model":
            select_model(self.client, data["role"], data["name"], self.messages)
            result["message"] = f"{data['role'].title()} model updated."
        elif action == "delegation":
            set_delegation(self.client, data["enabled"], self.messages, self.tools)
            self.schemas = primary_schemas(self.client.model, self.tools)
            result["message"] = "Translator enabled." if data["enabled"] else "Translator disabled."
            if data["enabled"] and not self.tools:
                result["message"] = "Translator paused. Enable a chat tool to resume automatically."
        elif action == "agents":
            self.tools.set_agents(data["enabled"], self.client.model, self.messages)
            self.schemas = primary_schemas(self.client.model, self.tools)
            result["message"] = "Agents enabled." if data["enabled"] else "Agents disabled. Existing agents kept."
        elif action == "agentClose":
            key = "" if data["id"] == "all" else data["id"]
            if session.close_agents(key, dirty=self.dirty):
                result["message"] = "Save the chat to finish closing agents."
            else:
                result["message"] = "Agent closed." if key else "All agents closed."
        elif action == "tool":
            targets = data["names"] if "names" in data else data["name"]
            self.tools.set_enabled(targets, data["enabled"], self.client.model, self.messages)
            self.schemas = primary_schemas(self.client.model, self.tools)
            result["message"] = f"{len(self.tools)} of {len(self.tools.available)} chat tools enabled."
        elif action == "refresh":
            result["message"] = "Sessions refreshed."

    def append_turn(self, data, answer, error, reports=()):
        turn = public_turn(self.active["question"], answer, error=error, writes=self.active["writes"],
                           sent_at=self.active["sentAt"], original_question=self.active.get("originalQuestion"),
                           directions=self.active.get("directions"),
                           received_at=timestamp(self.messages[-1]) if answer is not None else None)
        if error and data.get("images"):
            turn["imageCount"] = len(data["images"])
        if reports:
            # A failed lead turn never publishes its working roster or private reports.
            turn["agentReports"] = ([dict(name=r["name"], profile=r["profile"], status=r["status"])
                                     for r in reports] if error else reports)
        if data.get("targets"):
            turn["direct"] = True
            receipt = dict(id=self.sequence, requestId=data.get("requestId"), success=answer is not None,
                           failed=failed_positions(reports))
            self.info["agentReceipts"] = [*self.info["agentReceipts"][-31:], receipt]
        self.turns.append(redact(turn, self.credentials, session=True))

    def finish_chat(self, result, error, answer=None):
        self.finish(result, activity_key="activity", activity_error=error)
        self.inputs.after_turn(answer is not None and not error and "error" not in result)

    def action_result(self, data):
        # The picker needs the role even when cancellation precedes manage().
        result = dict(action=data["action"], id=self.sequence)
        if data["action"] in ("models", "model"):
            result["role"] = data.get("role", "primary")
        return result

    def cancel_waiting(self, data):
        result = self.action_result(data)
        error = "Cancelled before starting."
        if data["action"] == "chat":
            self.append_turn(data, None, error)
            if not self.info.get("first"):
                self.info["first"] = title_text(self.turns[-1]["question"])[:160]
            self.finish_chat(result, error)
        elif data["action"] == "port":
            # Cancelling a queued task has not touched the prior checkpoint.
            previous = self.info.get("portResult") or {}
            if "pausedTask" in previous:
                result["pausedTask"] = previous["pausedTask"]
            self.finish(dict(result, error=error, events=[], eventStart=0))
            self.info["portResult"] = self.result
        elif data["action"] == "merge":
            self.finish(dict(result, task=data["request"]["action"], error=error))
            self.info["mergeResult"] = self.result
        else:
            self.finish(dict(result, error=error))

    # This is where a queued request becomes a call to the shared Python backend. Finish
    # slow work before taking the lock to publish the result to all tabs.
    def execute(self, data):
        action = data["action"]
        if action == "port" and self.host:
            return self.execute_port(data)
        if action == "merge":
            return merges.execute_merge(self, data["request"])
        if action in REVIEW_ACTIONS:
            return run_review(self, data)
        result = self.action_result(data)
        previous_model = self.client.model.name
        answer = error = replacement = None
        try:
            interaction.check_cancelled()
            # Disabling agents preserves the roster. Check idle histories
            # on owner interactions even when no assignment batch begins.
            if action != "chat" or not self.tools.agents_enabled:
                self.session.roster.evict()
            if action == "chat":
                answer = self.ask(data["question"], result, data.get("images", ()), data.get("targets", ()))
            else:
                replacement = self.manage(action, data, result)
        except interaction.Cancelled:
            error = "Stopped. Previous context retained."
        except ERRORS as exc:
            error = str(exc) or "Request failed."
        if action == "chat" and error:
            if self.expired_command is not None:
                self.record_operation("expired", command=self.expired_command)
            elif self.remote and self.remote.uncertain and self.operation_name and not self.already_uncertain:
                self.record_operation("unknown", self.remote.uncertain)
            if self.session.current_work or (self.session.pending and (not self.session.autosave or not self.session.info)):
                self.session.finish_work("stopped" if self.stop.is_set() else "failed")
                if self.session.autosave:
                    try:
                        if self.session.info:
                            self.session.publish_work()
                        else:
                            self.session.save(self.messages)
                    except ERRORS as exc:
                        self.dirty = True
                        result["error"] = f"Could not save operation history. Save manually before leaving. {exc}"
                else:
                    self.dirty = True
        refreshed = None
        # An unsaved turn or compaction cannot change the session list.
        catalog_actions = ("new", "load", "save", "rename", "delete", "refresh", "agentClose")
        if action in catalog_actions or (action in ("chat", "compact") and self.session.autosave):
            try:
                if self.registry:
                    scan = self.registry.begin_scan()
                refreshed = catalog(self.session)
            except ERRORS as exc:
                result.setdefault("error", f"Unable to refresh sessions. {exc}")
        context_actions = ("chat", "compact", "new", "load", "model", "delegation", "tool", "agents")
        used = estimate(self.messages, self.schemas) if action in context_actions else self.used
        generation = self.info["agents"]["generation"]
        if not error and action in ("model", "tool", "delegation", "agents", "agentClose", "compact"):
            generation += 1
        roster = agents.summary(self, generation)

        def publish():
            failure = "Stopped. Previous context retained." if self.stop.is_set() else error
            if failure and action != "chat":
                result["error"] = failure
            if self.remote:
                self.info["uncertain"] = redact(self.remote.uncertain, self.credentials)
            if action in ("models", "model", "delegation"):
                self.info.update(model_state(self.client))
                if self.client.model.name != previous_model:
                    self.info["primaryRevision"] += 1
            self.info["agents"] = roster
            if action in ("tool", "agents", "new", "load"):
                self.update_tools()
            self.current = self.messages
            self.used = used
            if replacement is not None:
                self.turns = replacement
                self.info["activity"] = None
                self.info["agentReceipts"] = []
            elif action == "chat":
                self.append_turn(data, answer, failure, result.pop("agentReports", ()))
            self.info["first"] = next((title_text(q)[:160] for t in self.turns
                                       for q in t.get("retained") or [t["question"]] if q), "")
            if refreshed is not None:
                if self.registry:
                    self.registry.refresh(scan, *refreshed)
                else:
                    self.items, self.info["sessions"] = refreshed
            self.info.update(selected=self.session.info.id if self.session.info else None,
                             dirty=self.dirty, completed=self.session.turns,
                             pendingSave=bool(self.session.pending),
                             recentWork=redact(self.session.work, self.credentials, session=True))
            if action == "chat":
                self.finish_chat(result, failure, answer)
            else:
                self.finish(result)
            if replacement is not None:
                self.switched = self.revision

        with self.lock:
            # A reader remains busy through the last diagnostic write. Publish
            # its answer and release its slot in the same critical section.
            if self.registry and self in self.registry.readers:
                return publish
            publish()

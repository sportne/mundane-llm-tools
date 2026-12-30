"""Main-thread turn execution with revisioned snapshots for HTTP readers."""

import time
from dataclasses import replace

from .. import interaction
from ..agent import system_message
from ..chat import chat_turn, prepare_chat
from ..context import compact, history_budget
from ..diagnostics import redact
from ..models import advertised
from ..sessions import Session
from ..tokens import estimate
from ..tools import primary_schemas
from ..access import Access
from ..workspace import prepare
from .services import register
from .operations import ERRORS, Operations
from .reviews import REVIEW_ACTIONS, run_review
from .conversations import catalog, public_turn, transcript


PAGE_SIZE = 24


# Anyone can change a form in their own tab. Check the fields again here before a request
# from sessions.js or tools.js can reach the workspace.
def valid_request(data, services):
    action = data["action"]
    fields = {"action", "revision"}
    if action in ("new", "load") and "discard" in data:
        if type(data["discard"]) is not bool:
            return False
        fields.add("discard")
    if action in ("new", "refresh", "compact", "models"):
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


class Chat(Operations):

    def __init__(self, client, access, services=None, *, extra_tools=()):
        super().__init__(client)
        if services is None:
            services = {}
        if not isinstance(services, dict):
            raise ValueError("Invalid [services] configuration.")
        self.settings = access
        try:
            # File operations run in Python, locally or in the SSH worker. In both cases the
            # approval callback lets the page show a proposal and send back a decision.
            if isinstance(access, Access):
                access = replace(access, approve=self.approve)
                workspace = prepare(access)
            else:
                from ..ssh import Worker
                self.remote = Worker(access, client.model, None, None, approve=self.approve)
                workspace = self.remote.start()
                access = workspace.access
            self._configure(workspace, access, services, extra_tools)
        except BaseException:
            if self.remote:
                self.remote.close()
            raise

    def _configure(self, workspace, access, services, extra_tools):
        client = self.client
        self.context = access
        for tool in extra_tools:
            workspace.tools[tool.name] = tool
        self.session = Session(self.context, client.diagnostics.secrets, automatic=bool(access.history_days))
        self.tools, self.instructions = prepare_chat(workspace, client.diagnostics, services, self.session.history)
        self.services, states = register(self, services)
        writable = access.relative_roots(access.writable) if any(t.writes for t in self.tools.values()) else []
        self.messages = [system_message(client.model, self.instructions, self.tools)]
        self.schemas = primary_schemas(client.model, self.tools)
        self.used = estimate(self.messages, self.schemas)
        self.current = self.messages
        # messages holds model context, including internal instructions. turns holds the
        # smaller, displayable conversation used by conversation.js.
        self.turns = []
        self.switched = 0
        self.dirty = False
        self.items, rows = catalog(self.session)
        # These values become named properties in the JSON state. For example, app.js reads
        # data.roots to populate the workspace panel.
        self.info = dict(services=states, host=access.ssh_host, model=client.model.name, window=client.model.context_window,
                         workspace=str(access.workspace), name=access.workspace.name or str(access.workspace),
                         roots=access.relative_roots(access.readable), tools=list(self.tools),
                         writable=writable, policy=access.write_approval if writable else "disabled",
                         descriptions={name: tool.description for name, tool in self.tools.items()},
                         days=access.history_days, sessions=rows, selected=None, dirty=False, completed=0,
                         activity=None)

    def snapshot(self, after=-1, seen=0):
        with self.lock:
            state = super().snapshot(after, seen)
            if state is None:
                return None
            # A stale tab's seen count belongs to the previous conversation.
            reset = self.switched > 0 and after < self.switched
            start = max(0 if reset else seen, len(self.turns) - PAGE_SIZE)
            state.update(start=start, pageSize=PAGE_SIZE, used=self.used, count=len(self.turns),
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

    def service_result(self, name, status):
        with self.lock:
            services = self.info["services"].copy()
            services[name] = dict(services[name], status=status, checked=int(time.time() * 1000))
            self.info["services"] = services
            self.revision += 1

    def ask(self, question, result):
        turn, answer = chat_turn(self.client, self.messages, self.tools, self.context,
                                 self.instructions, question, history=self.session.history,
                                 number=self.session.turns + 1)
        self.commit()
        self.messages = turn
        self.dirty = True
        try:
            self.session.completed(question, answer, turn)
            self.dirty = not self.session.history
        except ERRORS as error:
            result["error"] = f"Automatic save failed. Save manually before leaving. {error}"
        return answer

    def manage(self, action, data, result):
        session = self.session
        if action in ("load", "delete"):
            item = self.items.get(data["id"])
            if not item:
                raise ValueError("Session unavailable. Refresh the list.")
            if session.info and item.id == session.info.id:
                raise ValueError("Choose a different session first.")
        if action in ("new", "load"):
            if action == "new":
                session.reset()
                messages, turns = [], []
            else:
                messages = session.load(self.client, item.name, expected=item)
                turns = transcript(messages, session)
            self.messages[1:] = messages
            self.dirty = False
            return redact(turns, session.credentials, session=True)
        if action == "save":
            if len(self.messages) == 1:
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
            copy = self.messages.copy()
            if compact(self.client, copy, self.schemas, history_budget(self.client.model), manual=True):
                self.commit()
                if session.history:
                    session.save(copy)
                self.messages = copy
                self.dirty = not session.history
                used = estimate(copy, self.schemas)
                result["message"] = f"Context reduced from {self.used:,} to {used:,} tokens."
            else:
                result["message"] = "The summary was longer. Context unchanged."
        elif action == "check":
            try:
                self.services[data["service"]].check()
            except (OSError, ValueError, RuntimeError):
                # The connection already published a safe status. Do not
                # include transport details in the chat or action result.
                result["error"] = "Service check failed. See Tools for details."
            self.commit()
        elif action == "models":
            entries = self.client.list_models()
            self.commit()
            result["models"] = [[redact(entry["id"], session.credentials), *advertised(entry)]
                                for entry in entries]
        elif action == "refresh":
            result["message"] = "Sessions refreshed."

    # This is where a queued request becomes a call to the shared Python backend. Finish
    # slow work before taking the lock to publish the result to all tabs.
    def execute(self, data):
        action = data["action"]
        if action in REVIEW_ACTIONS:
            return run_review(self, data)
        result = dict(action=action, id=self.sequence)
        answer = error = replacement = None
        try:
            interaction.check_cancelled()
            if action == "chat":
                answer = self.ask(data["question"], result)
            else:
                replacement = self.manage(action, data, result)
        except interaction.Cancelled:
            error = "Stopped. Previous context retained."
        except ERRORS as exc:
            error = str(exc) or "Request failed."
        rows = self.info["sessions"]
        if not self.stop.is_set() and action not in ("check", "models"):
            try:
                self.items, rows = catalog(self.session)
            except ERRORS as exc:
                result["error"] = f"Unable to refresh sessions. {exc}"
        used = estimate(self.messages, self.schemas) if action in ("chat", "compact", "new", "load") else self.used
        with self.lock:
            if self.stop.is_set():
                error = "Stopped. Previous context retained."
            if error and action != "chat":
                result["error"] = error
            if self.remote:
                self.info["uncertain"] = redact(self.remote.uncertain, self.credentials)
            self.current = self.messages
            self.used = used
            if replacement is not None:
                self.turns = replacement
                self.info["activity"] = None
            elif action == "chat":
                turn = public_turn(data["question"], answer, error=error, writes=self.active["writes"])
                turn = redact(turn, self.credentials, session=True)
                self.turns.append(turn)
                self.info["activity"] = dict(events=self.active["events"], error=turn["error"])
            self.info["first"] = next((q[:160] for t in self.turns
                                       for q in t.get("retained") or [t["question"]] if q), "")
            self.info.update(sessions=rows, selected=self.session.info.id if self.session.info else None,
                             dirty=self.dirty, completed=self.session.turns)
            self.finish(result)
            if replacement is not None:
                self.switched = self.revision

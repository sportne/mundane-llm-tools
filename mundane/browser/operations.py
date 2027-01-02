"""Reserve one job per chat and bind each reply to its pending prompt."""

import queue
import secrets
import threading
import time
from contextlib import contextmanager

from .. import interaction
from ..diagnostics import redact
from ..message_times import now_ms
from ..tokens import estimate
from ..workspace import WorkspaceError
from .approvals import proposal


EVENT_LIMIT = 60
ERRORS = (RuntimeError, ValueError, OSError, WorkspaceError)
CANCELLABLE = {"chat", "compact", "models", "check", "compare", "review", "evidence", "port", "merge"}


# HTTP handlers hand work to the main thread or a local read-only worker.
# Tabs sharing a chat can submit against the version of that chat they saw.
class Operations:
    disconnect_timeout = 90
    remote = None
    session = None
    registry = None

    def __init__(self, client):
        self.client = client
        self.diagnostics = client.diagnostics
        self.diagnostics.role_labels = True
        self.credentials = self.diagnostics.secrets
        self.lock = threading.Condition()
        self.pending = self.decision = self.last_change = None
        self.jobs = queue.Queue()
        self.stop = threading.Event()
        # A job keeps one sequence number from start to finish. Each visible change within
        # that job advances the revision used by the page to ask for updates.
        self.revision = self.sequence = 0
        self.active = self.result = None

    @staticmethod
    def connection_status(remote):
        if remote:
            channel = remote.channel
            return "Connected" if channel and channel.process.poll() is None else "Disconnected"

    def workspace_labels(self, access):
        """Build display fields only after all configured credentials are known."""
        path = getattr(getattr(self.remote, "settings", None), "host_workspace", None)
        return redact(dict(host=access.worker_identity, workerSource=str(path) if path else None,
                           workspace=str(access.workspace), name=access.workspace.name or str(access.workspace),
                           readGrantNotes=access.grant_notes("readable_dirs"),
                           writeGrantNotes=access.grant_notes("writable_dirs")),
                      self.credentials, session=True)

    def publish_uncertain_write(self):
        if self.remote:
            self.info["uncertain"] = redact(self.remote.uncertain, self.credentials)
            if self.remote.uncertain:
                self.info["uncertainId"] = self.remote.uncertain_id
            else:
                self.info.pop("uncertainId", None)

    def snapshot(self, after=-1, seen=0):
        with self.lock:
            if self.pending and self.connected():
                self.last_poll = time.monotonic()
            status = self.connection_status(self.remote)
            if status != self.info.get("connection"):
                self.info["connection"] = status
                self.revision += 1
            if after == self.revision:
                return None
            active = None
            if self.active:
                # The server converts this snapshot to JSON after releasing the lock. Copy
                # the growing lists now so later events cannot change the reply mid-send.
                active = dict(self.active, events=self.active["events"].copy(), stopping=self.stop.is_set())
                if self.pending:
                    active.pop("steerRound", None)
                if "writes" in active:
                    active["writes"] = active["writes"].copy()
            return dict(self.info, revision=self.revision, count=0, active=active,
                        approval=self.pending, result=self.result)

    def enqueue(self, data):
        """Return the job ID reserved for this request, or False on conflict."""
        action = data["action"]
        with self.lock:
            # Check and reserve the slot under one lock. Two tabs can both show an enabled
            # button, but only one can start work at that revision.
            if self.active or data["revision"] != self.revision:
                return False
            if action in ("new", "load") and self.info["dirty"] and data.get("discard") is not True:
                return False
            if self.registry and not self.registry.admit(self, data):
                return False
            self.stop.clear()
            self.last_change = None
            self.operation_name = ""
            self.expired_command = None
            self.sequence = self.registry.sequence if self.registry else self.sequence + 1
            self.result = None
            self.active = dict(id=self.sequence, action=action, events=[], startedAt=now_ms(),
                               queued=False, position=None, cancellable=action in CANCELLABLE)
            self.revision += 1
            if action == "chat":
                self.active.update(question=redact(data["question"], self.credentials, session=True),
                                   sentAt=self.active["startedAt"], writes=[])
            elif action == "check":
                self.active["service"] = data["service"]
            if self.registry:
                self.registry.schedule(self, data)
            else:
                self.jobs.put((time.monotonic(), data))
            return self.sequence

    def cancel(self, turn_id):
        with self.lock:
            if not self.active or self.active["id"] != turn_id or not self.active["cancellable"]:
                return False
            if self.active["queued"]:
                return self.registry.cancel_queued(self)
            self.stop.set()
            self.pending = None
            self.lock.notify_all()
            self.revision += 1
            return True

    def connected(self):
        """With the condition held, expire a prompt before accepting a late response."""
        if time.monotonic() - self.last_poll < self.disconnect_timeout:
            return True
        self.add_event("Approval expired after disconnection.", write="expired")
        # The polling thread may notice first. Only the owner can checkpoint.
        self.expired_command = "command" in self.pending
        self.cancel(self.active["id"])
        return False

    def approve(self, name, original, proposed, *, dependency=None):
        """Wait on the execution thread. The HTTP thread only delivers a decision."""
        preview = proposal(self.sequence, name, original, proposed, self.credentials)
        if dependency:
            preview["dependency"] = redact(dependency, self.credentials)
        return self.wait_reply(preview) is True

    def approve_command(self, name, destination, directory, command):
        preview = dict(name=name, destination=destination, directory=directory, command=command)
        if redact(preview, self.credentials, session=True) != preview:
            raise ValueError("Cannot preview this command without exposing a configured credential.")
        return self.wait_reply(dict(preview, turn=self.sequence, id=secrets.token_urlsafe(24))) is True

    def wait_reply(self, preview):
        with self.lock:
            interaction.check_cancelled()
            self.pending = dict(preview, waitingAt=now_ms())
            self.decision = None
            self.last_poll = time.monotonic()
            self.revision += 1
            try:
                while self.pending and self.connected():
                    # Let Windows deliver Ctrl+C while a proposal is visible.
                    # Waiting temporarily releases the lock so a request can record a reply
                    # or cancellation. The loop checks again after every wake-up.
                    self.lock.wait(0.2)
                interaction.check_cancelled()
                if "path" in preview:
                    self.last_change = {key: preview[key] for key in ("path", "create", "added", "removed")}
                return self.decision
            finally:
                self.pending = self.decision = None

    # One job can ask several questions. Match both the job and the individual prompt so a
    # delayed click cannot answer the next one.
    def decide(self, turn, proposal_id, approved):
        with self.lock:
            if (not self.pending or not self.connected() or self.pending["turn"] != turn
                    or ("prompt" in self.pending) != isinstance(approved, str)
                    or self.pending["id"] != proposal_id or self.stop.is_set()):
                return False
            self.pending = None
            self.decision = approved
            self.revision += 1
            self.lock.notify_all()
            return True

    def add_event(self, text, tool=None, *, write=None, change=None):
        """Retain each chat receipt independently of the rolling activity log."""
        action = self.active["action"]
        at = now_ms()
        if write and action == "chat":
            self.active["writes"].append(dict(write=write, text=text, change=change, at=at))
        events = self.active["events"]
        events.append(dict(text=text, tool=tool, at=at))
        if action in ("chat", "port", "merge") and len(events) > EVENT_LIMIT:
            events.pop(0)
            self.active["eventStart"] = self.active.get("eventStart", 0) + 1
        self.revision += 1

    def begin_operation(self, name):
        self.operation_name = name
        self.already_uncertain = bool(self.remote and self.remote.uncertain)

    def record_operation(self, status, name=None, *, command=False):
        if self.active["action"] != "chat":
            return
        # Validation errors are live feedback. No operation started.
        if not self.operation_name and name is None:
            return
        target = self.operation_name if name is None else name
        if status != "cleanup":
            self.operation_name = ""
        try:
            self.session.record_work(status, target, now_ms(), self.messages, command=command)
        except ERRORS as error:
            # A recording error cannot turn an applied operation into a tool failure.
            with self.lock:
                self.add_event(redact(f"Could not checkpoint operation. {error}", self.credentials))

    def write_result(self, text, *, failed):
        # Publish the outcome even if Stop arrived between opening and closing.
        if failed or text.startswith("Tool error:"):
            status = "failed"
        elif text.startswith("Saved "):
            status = "saved"
        elif text.startswith("User declined"):
            status = "rejected"
        else:
            status = "unchanged"
        with self.lock:
            self.add_event(text, write=status, change=self.last_change)
            self.last_change = None
        self.record_operation(status)

    def command_result(self, text, status):
        receipt = {"passed": "command", "declined": "rejected"}.get(status, "commandFailed")
        with self.lock:
            self.add_event(redact(text, self.credentials), write=receipt)
        self.record_operation("commandUnknown" if status == "unknown" else receipt, command=True)

    def track_context(self, model, messages, tools):
        if self.active["action"] == "chat":
            self.current = messages

    def progress(self, text, tool=None):
        interaction.check_cancelled()
        used = estimate(self.current, self.schemas) if self.active["action"] == "chat" else None
        text = redact(text, self.credentials)
        with self.lock:
            if used is not None:
                self.used = used
            self.add_event(text, tool)

    def notice(self, text):
        with self.lock:
            self.add_event(redact(text, self.credentials), write="cleanup")
        self.record_operation("cleanup", "")

    def show_answer(self, text):
        self.progress(text)

    def tool_started(self, name, message):
        self.progress(message, name)

    @contextmanager
    def waiting(self, label, *, keep=False):
        self.progress(label)
        yield

    def commit(self):
        # A stop either wins here or is rejected once publishing begins.
        with self.lock:
            interaction.check_cancelled()
            self.active["cancellable"] = False
            self.revision += 1

    def finish(self, result, *, activity_key=None, activity_error=None):
        """Publish the result and its state changes under the caller's lock."""
        times = dict(startedAt=self.active["startedAt"], finishedAt=now_ms())
        if activity_key:
            activity = dict(events=self.active["events"], error=activity_error, **times)
            self.info[activity_key] = redact(activity, self.credentials, session=True)
        self.result = redact(dict(result, **times), self.credentials, session=result["action"] != "port")
        if self.registry:
            self.registry.release(self)
        self.active = None
        self.revision += 1

    def run_next(self, timeout=0.2):
        if self.registry:
            return self.registry.run_next(timeout)
        try:
            queued, data = self.jobs.get(timeout=timeout)
        except queue.Empty:
            return
        self.run_job(queued, data)

    def run_job(self, queued, data):
        # Only validated action, task and service names belong in timing output.
        label = data["action"]
        if label == "port":
            label += "." + data["task"]
        elif label == "check":
            label += "." + data["service"]
        self.diagnostics.report("queue", label, time.monotonic() - queued)
        with self.diagnostics.timed("action", label), interaction.using(self, self.stop):
            return self.execute(data)

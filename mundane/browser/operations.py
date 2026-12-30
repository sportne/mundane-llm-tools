"""Serialize browser actions and bind each reply to one pending prompt."""

import queue
import threading
import time
from contextlib import contextmanager

from .. import interaction
from ..diagnostics import redact
from ..tokens import estimate
from ..workspace import WorkspaceError
from .approvals import proposal


EVENT_LIMIT = 60
ERRORS = (RuntimeError, ValueError, OSError, WorkspaceError)


# Chat and the migration dashboard share this handoff between HTTP handlers and the main
# thread. Each tab reads the same state and can submit work against the version it saw.
class Operations:
    disconnect_timeout = 90
    remote = None
    session = None
    port = False

    def __init__(self, client):
        self.client = client
        self.credentials = client.diagnostics.secrets if client else []
        self.lock = threading.Condition()
        self.pending = self.decision = self.last_change = None
        self.jobs = queue.Queue()
        self.stop = threading.Event()
        # A job keeps one sequence number from start to finish. Each visible change within
        # that job advances the revision used by the page to ask for updates.
        self.revision = self.sequence = 0
        self.active = self.result = None

    def connection(self):
        if self.remote:
            channel = self.remote.channel
            return "Connected" if channel and channel.process.poll() is None else "Disconnected"

    def snapshot(self, after=-1, seen=0):
        with self.lock:
            if self.pending and self.connected():
                self.last_poll = time.monotonic()
            status = self.connection()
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
                if "writes" in active:
                    active["writes"] = active["writes"].copy()
            return dict(self.info, revision=self.revision, count=0, active=active,
                        approval=self.pending, result=self.result)

    def enqueue(self, data):
        action = data["action"]
        with self.lock:
            # Check and reserve the slot under one lock. Two tabs can both show an enabled
            # button, but only one can start work at that revision.
            if self.active or data["revision"] != self.revision:
                return False
            if action in ("new", "load") and self.info["dirty"] and data.get("discard") is not True:
                return False
            self.stop.clear()
            self.last_change = None
            self.sequence += 1
            self.result = None
            self.active = dict(id=self.sequence, action=action, events=[],
                               cancellable=action in ("chat", "compact", "models", "check", "compare", "review", "evidence", "port"))
            self.revision += 1
            if action == "chat":
                self.active.update(question=redact(data["question"], self.credentials, session=True), writes=[])
            elif action == "check":
                self.active["service"] = data["service"]
            self.jobs.put(data)
            return True

    def cancel(self, turn_id):
        with self.lock:
            if not self.active or self.active["id"] != turn_id or not self.active["cancellable"]:
                return False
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
        self.cancel(self.active["id"])
        return False

    def approve(self, name, original, proposed, *, dependency=None):
        """Wait on the execution thread. The HTTP thread only delivers a decision."""
        preview = proposal(self.sequence, name, original, proposed, self.credentials)
        if dependency:
            preview["dependency"] = redact(dependency, self.credentials)
        return self.wait_reply(preview) is True

    def wait_reply(self, preview):
        with self.lock:
            interaction.check_cancelled()
            self.pending = preview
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
        if write and action == "chat":
            self.active["writes"].append(dict(write=write, text=text, change=change))
        events = self.active["events"]
        events.append(dict(text=text, tool=tool))
        if action in ("chat", "port") and len(events) > EVENT_LIMIT:
            events.pop(0)
            self.active["eventStart"] = self.active.get("eventStart", 0) + 1
        self.revision += 1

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

    def finish(self, result):
        """Publish the result and its state changes under the caller's lock."""
        self.result = redact(result, self.credentials, session=not self.port)
        self.active = None
        self.revision += 1

    def run_next(self, timeout=0.2):
        try:
            data = self.jobs.get(timeout=timeout)
        except queue.Empty:
            return
        # Route the existing tools' progress and approval callbacks to this controller for
        # the duration of the job.
        with interaction.using(self, self.stop):
            self.execute(data)

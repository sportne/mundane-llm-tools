"""Schedule independent chats in FIFO order with optional overlapping local reads."""

import secrets
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from .operations import CANCELLABLE, ERRORS


class Registry:
    def __init__(self, root, *, parallel=False):
        # The same condition protects admission, publication and approval replies.
        # Waiting for a job or decision releases it. Never run a job under the lock.
        self.root = root
        self.lock = root.lock
        self.chats = {}
        self.limit = 1 if root.port or root.remote or root.info.get("host") else 8
        if parallel and self.limit == 1:
            raise ValueError("Parallel chats require a local chat workspace.")
        self.parallel = parallel
        # TokenBudget settles the most recent reservation. Keep all requests,
        # including translator retries, serialized whenever this ledger is used.
        self.parallel_limit = 2 if parallel and root.client.budget is None else 1
        self.pool = ThreadPoolExecutor(2, thread_name_prefix="chat") if self.parallel_limit == 2 else None
        self.readers = set()
        self.inspecting = set()  # Local agent details reads reserve only their own chat.
        self.scan = self.published = 0
        self.number = self.opening = 0
        self.sequence = root.sequence
        self.ready = deque()
        self.reserved = {}
        self.running = None
        self.stopping = False
        self.primary = self.register(root)

    def register(self, owner):
        key = secrets.token_urlsafe(18)
        self.number += 1
        owner.lock = self.lock
        owner.registry = self
        owner.chat_number = self.number
        owner.info.update(chatId=key, primaryChat=owner is self.root)
        self.chats[key] = owner
        return key

    def lookup(self, key):
        with self.lock:
            return self.chats.get(self.primary if key is None else key)

    def directory(self):
        # Do not call snapshot here. Only polling the owner may extend an approval.
        with self.lock:
            rows = []
            for key, owner in self.chats.items():
                selected = owner.info.get("selected")
                name = next((row["name"] for row in owner.info.get("sessions", []) if row["id"] == selected),
                            f"Chat {owner.chat_number}")
                status = "idle"
                if owner.active:
                    if owner.active["queued"]:
                        status = "queued"
                    else:
                        status = "stopping" if owner.stop.is_set() else "waiting" if owner.pending else "running"
                rows.append(dict(id=key, name=name, selected=selected, dirty=owner.info.get("dirty", False),
                                 pendingInput=not owner.port and owner.inputs.pending is not None,
                                 readonly=all(owner.info.get(key, "disabled") == "disabled"
                                              for key in ("policy", "commandPolicy")),
                                 revision=owner.revision, status=status, action=owner.active and owner.active["action"],
                                 position=owner.active and owner.active["position"],
                                 count=len(getattr(owner, "turns", ())), conversation=getattr(owner, "switched", 0)))
            mode = "parallel" if self.parallel else "queue" if self.limit > 1 else "serial"
            return dict(primary=self.primary, chats=rows, limit=self.limit, mode=mode,
                        parallelLimit=self.parallel_limit, withPort=self.root.info.get("withPort", False),
                        withMerge=self.root.info.get("withMerge", False))

    def change(self, owner, data):
        action = data.get("action")
        with self.lock:
            if self.stopping or owner not in self.chats.values():
                return 404, {}
            if action == "close":
                if (data.keys() - {"discard"} != {"action", "revision"} or type(data["revision"]) is not int
                        or type(data.get("discard", False)) is not bool):
                    raise ValueError
                if (owner is self.root or owner.active or owner in self.readers or owner in self.inspecting
                        or owner.inputs.pending
                        or data["revision"] != owner.revision
                        or (owner.info["dirty"] and not data.get("discard"))):
                    return 409, {}
                key = owner.info["chatId"]
                owner.session.reset()
                del self.chats[key]
                return 200, dict(id=key)
            if data != {"action": "open"}:
                raise ValueError
            if len(self.chats) + self.opening >= self.limit:
                return 409, {}
            self.opening += 1
        try:
            # Construct independent provider and service clients outside the lock.
            other = self.root.open_chat()
            with self.lock:
                if self.stopping or owner not in self.chats.values():
                    return 404, {}
                # Another chat may have saved during construction.
                other.items = self.root.items
                other.info["sessions"] = self.root.info["sessions"]
                return 200, dict(id=self.register(other))
        except ERRORS:
            return 409, dict(error="Unable to open a chat with the launch settings.")
        finally:
            with self.lock:
                self.opening -= 1
                self.lock.notify_all()

    def begin_scan(self):
        with self.lock:
            self.scan += 1
            return self.scan

    def refresh(self, scan, items, rows):
        # Scans run outside the lock and can finish in reverse order.
        if scan <= self.published:
            return
        self.published = scan
        # All chats have the same read scope. Replace whole catalogs, never
        # mutate a list that an HTTP handler is already serializing.
        for owner in self.chats.values():
            if owner.items != items or owner.info["sessions"] != rows:
                owner.items = items
                owner.info["sessions"] = rows
                owner.revision += 1

    def admit(self, owner, data):
        if self.stopping or owner not in self.chats.values() or owner in self.readers or owner in self.inspecting:
            return False
        if data["action"] in ("load", "delete"):
            key = data["id"]
            if key in self.reserved or any(
                    chat is not owner and chat.info.get("selected") == key for chat in self.chats.values()):
                return False
            self.reserved[key] = owner
        self.sequence += 1
        return True

    def release(self, owner):
        self.reserved = {key: chat for key, chat in self.reserved.items() if chat is not owner}

    def schedule(self, owner, data):
        if data["action"] in ("load", "delete"):
            # A session refresh can replace the catalog while this action waits.
            data = dict(data, expected=owner.items.get(data["id"]))
        if self.limit > 1 and (self.ready or not self.available(owner, data)):
            owner.active.update(queued=True, cancellable=True)
        self.ready.append((owner, time.monotonic(), data))
        self.positions()
        self.lock.notify_all()

    def positions(self):
        position = 0
        for owner, _, _ in self.ready:
            if owner.active["queued"]:
                position += 1
                if owner.active["position"] != position:
                    owner.active["position"] = position
                    owner.revision += 1

    def cancel_queued(self, owner):
        # The job has not reached the session, provider or workspace. Publish
        # a retryable message without running the normal action handlers.
        job = next(job for job in self.ready if job[0] is owner)
        self.ready.remove(job)
        owner.cancel_waiting(job[2])
        self.positions()
        self.lock.notify_all()
        return True

    def can_overlap(self, owner, data):
        # Inspect the actual tool registry, not client-supplied flags. With an
        # active turn the owner cannot change its model or tool selection.
        return (self.pool is not None and data["action"] == "chat"
                and not any(tool.writes for tool in owner.tools.values()))

    def available(self, owner, data):
        return self.running is None and (not self.readers or
                                         (len(self.readers) < self.parallel_limit and self.can_overlap(owner, data)))

    def dispatchable(self):
        if self.stopping or not self.ready:
            return False
        # Never pass a waiting writer, review or migration to start a later read.
        owner, _, data = self.ready[0]
        return self.available(owner, data)

    def read(self, owner, queued, data):
        publish = None
        try:
            publish = owner.run_job(queued, data)
        finally:
            with self.lock:
                # Publish and admit a possible follow-up under this same lock.
                # Admission must see that this reader has released its slot.
                self.readers.discard(owner)
                try:
                    if publish:
                        publish()
                    elif owner.active:
                        # Unexpected worker failures have no main-thread caller.
                        # Keep raw exceptions out of browser responses.
                        error = "Chat stopped unexpectedly. Check the conversation before retrying."
                        owner.append_turn(data, None, error)
                        owner.info["dirty"] = owner.dirty
                        owner.finish_chat(dict(action="chat", id=owner.sequence), error)
                finally:
                    self.lock.notify_all()

    def run_next(self, timeout):
        exclusive = None
        try:
            with self.lock:
                self.lock.wait_for(lambda: self.stopping or self.dispatchable(), timeout)
                if not self.dispatchable():
                    return
                owner, queued, data = self.ready.popleft()
                if owner.active["queued"]:
                    owner.active.update(queued=False, position=None, cancellable=data["action"] in CANCELLABLE)
                    owner.revision += 1
                    self.positions()
                if self.can_overlap(owner, data):
                    self.readers.add(owner)
                    self.pool.submit(self.read, owner, queued, data)
                    return
                exclusive = self.running = owner
            owner.run_job(queued, data)
        finally:
            if exclusive is not None:
                with self.lock:
                    self.running = None
                    self.lock.notify_all()

    def stop(self):
        with self.lock:
            self.stopping = True
            for owner, _, _ in self.ready:
                owner.active = None
            self.ready.clear()
            self.reserved.clear()
            for owner in self.chats.values():
                if owner.active:
                    owner.stop.set()
                    owner.pending = None
            self.lock.notify_all()

    def close(self):
        self.stop()
        if self.pool:
            # Workers need the condition to finish publishing and exit.
            self.pool.shutdown(wait=True)
        with self.lock:
            self.lock.wait_for(lambda: not self.running and not self.opening and not self.inspecting)
            for owner in self.chats.values():
                if owner.session:
                    owner.session.reset()
                owner.active = None

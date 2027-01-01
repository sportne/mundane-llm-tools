"""One live chat can hold one steer or one follow-up, shared by all its tabs."""

import json
import re
from dataclasses import dataclass

from ..chat import amend_question, turn_question
from ..diagnostics import redact


@dataclass
class Pending:
    id: str
    kind: str
    text: str
    turn: int
    applying: bool = False
    held: bool = False


def validate(data):
    action = data.get("action")
    fields = {"action", "conversation", "id"}
    if (not isinstance(data.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["id"])
            or type(data.get("conversation")) is not int):
        raise ValueError
    if action in ("queue", "steer"):
        fields.update(("turn", "text"))
        if action == "steer":
            fields.add("round")
            phases = data.keys() & {"afterTools", "duringAgents"}
            if len(phases) > 1 or any(data[key] is not True for key in phases):
                raise ValueError
            fields.update(phases)
            if type(data.get("round")) is not int:
                raise ValueError
        if (type(data.get("turn")) is not int or not isinstance(data.get("text"), str)
                or not data["text"].strip() or "\0" in data["text"]):
            raise ValueError
        data["text"].encode("utf-8")
    elif action == "send":
        fields.add("revision")
        if type(data.get("revision")) is not int:
            raise ValueError
    elif action != "remove":
        raise ValueError
    if data.keys() != fields:
        raise ValueError


class ChatInputs:
    """The worker changes the conversation. HTTP threads only reserve or release the slot."""

    def __init__(self, chat):
        self.chat = chat
        self.pending = None
        self.receipts = {}

    def record(self, item, status, job=None):
        # A tab can miss the acknowledgement and even the entire next job.
        # Keep bounded, immutable receipts without retaining the submitted text.
        self.receipts[item.id] = dict(id=item.id, status=status, job=job or item.turn)
        if len(self.receipts) > 32:
            del self.receipts[next(iter(self.receipts))]
        self.chat.revision += 1

    def blocked(self):
        if self.chat.info.get("uncertain"):
            return "Remove this input and verify the uncertain worker write before continuing."
        if self.chat.session.save_policy(self.chat.dirty, self.chat.tools.agents_enabled).required:
            return "Save the previous answer before sending this question."
        return ""

    def preview(self):
        item = self.pending
        if not item:
            return None
        reason = ""
        sendable = False
        if item.held:
            if item.kind == "steer":
                reason = "This direction was not included. Copy it before removing it to reuse the text."
            else:
                reason = self.blocked()
                sendable = not reason and not self.chat.active
                reason = reason or "The previous turn was interrupted or reported an error. Review before sending."
        return dict(id=item.id, kind=item.kind, text=redact(item.text, self.chat.credentials, session=True),
                    held=item.held, reason=reason, removable=not item.applying, sendable=sendable)

    def request(self, data, limit):
        validate(data)
        chat = self.chat
        action, key = data["action"], data["id"]
        with chat.lock:
            if (chat.registry.stopping or chat not in chat.registry.chats.values()
                    or data["conversation"] != chat.switched):
                return 409
            item = self.pending
            if action in ("remove", "send"):
                if not item or item.id != key or item.applying:
                    return 409
                if action == "remove":
                    self.pending = None
                    self.record(item, "removed")
                elif (not item.held or item.kind != "queue" or data["revision"] != chat.revision
                      or chat.active or self.blocked() or not self.send(item)):
                    return 409
                return 202

            active = chat.active
            if (item or key in self.receipts or not active or active["action"] != "chat"
                    or active["id"] != data["turn"] or not active["cancellable"] or chat.stop.is_set()):
                return 409
            if action == "steer":
                if (chat.pending or data["round"] != active.get("steerRound")
                        or data.get("afterTools") != active.get("steerAfterTools")
                        or data.get("duringAgents") != active.get("steerAgents")):
                    return 409
                # Apply /api/chat's body limit to the revised question, including
                # escapes added by JSON.stringify when the user retries it.
                body = dict(question=amend_question(self.question, data["text"]), revision=chat.revision)
                if len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > limit:
                    return 413
            self.pending = Pending(key, action, data["text"], active["id"])
            if data.get("duringAgents"):
                # Reserve this steer and interrupt the batch before the child
                # can use a late response or the scheduler admits a sibling.
                self.agent_stop.set()
                self.take_steer()
            self.record(self.pending, "waiting")
            return 202

    def open_round(self, step, final_next):
        with self.chat.lock:
            self.question = turn_question(self.chat.current)
            self.chat.active.update(steerRound=step, lastToolRound=final_next)
            self.chat.revision += 1

    def open_tools(self, step, final_next):
        with self.chat.lock:
            self.open_round(step, final_next)
            self.chat.active["steerAfterTools"] = True

    def open_agents(self, step, final_next, stop):
        with self.chat.lock:
            self.open_round(step, final_next)
            self.agent_stop = stop
            self.chat.active["steerAgents"] = True

    def show_preview(self, text, kind):
        # Owner only. Replace the preview instead of appending tokens to history.
        with self.chat.lock:
            active = self.chat.active
            if text or kind == "thinking":
                active["preview"] = dict(text=text, kind=kind)
            elif not active.pop("preview", None):
                return
            self.chat.revision += 1

    def claim_steer(self):
        with self.chat.lock:
            if self.pending and self.pending.kind == "steer":
                self.take_steer()
                return True
            return False

    def close_round(self):
        with self.chat.lock:
            self.question = None
            self.agent_stop = None
            if self.chat.active.pop("steerRound", None) is not None:
                self.chat.active.pop("lastToolRound")
                self.chat.active.pop("steerAfterTools", None)
                self.chat.active.pop("steerAgents", None)
                self.chat.revision += 1

    def take_steer(self, *, translating=False):
        # Close admission under the same lock before any tool or answer can
        # use this decision. A steer that wins stays reserved through autosave.
        with self.chat.lock:
            item = self.pending
            if item and item.kind == "steer":
                self.close_round()
                if not item.applying:
                    item.applying = True
                    self.chat.active.pop("preview", None)
                    self.chat.add_event("Applying direction...")
                return item.text
            if not translating:
                self.close_round()

    def steered(self, question, timestamp):
        with self.chat.lock:
            active = self.chat.active
            active.setdefault("originalQuestion", active["question"])
            direction = redact(self.pending.text, self.chat.credentials, session=True)
            active["directions"] = [*active.get("directions", []), dict(text=direction, sentAt=timestamp)]
            active["question"] = redact(question, self.chat.credentials, session=True)
            self.record(self.pending, "included")
            self.pending = None
            self.chat.add_event("Applied direction.")

    def send(self, item):
        # Called under the scheduler lock. Normal admission assigns a fresh
        # job ID and puts this question behind any existing workspace jobs.
        self.pending = None
        job = self.chat.enqueue(dict(action="chat", question=item.text, revision=self.chat.revision))
        if not job:
            self.pending = item
            return False
        self.record(item, "sent", job)
        return True

    def after_turn(self, success):
        item = self.pending
        if item and item.turn == self.chat.sequence and not item.held:
            if success and item.kind == "queue" and not self.blocked() and self.send(item):
                return
            item.applying = False
            item.held = True
            self.record(item, "held")

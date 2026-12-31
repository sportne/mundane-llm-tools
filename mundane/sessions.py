"""Continue one chat across turns, compaction, saves and restarts.

Keep the active writer and the searchable history together. A load
validates its target before replacing either. Automatic recording and
explicit naming are independent choices for the same conversation.
"""

import re
import secrets
import time
from dataclasses import replace
from datetime import datetime

from . import session_store as store
from .diagnostics import redact
from .history import History, validate_log
from .message_times import now_ms, timestamp
from .prompts import SESSION_NAME
from .snapshots import encode_snapshot, read_snapshot, snapshot_message, text_history
from .interaction import progress


def suggest_name(client, history):
    excerpts = []
    for message in reversed(history):
        if message["role"] == "tool" or message.get("name") or message.get("tool_calls"):
            continue
        excerpts.append(message["content"][:300])
        if len(excerpts) == 4:
            break
    prompt = [{"role": "system", "content": SESSION_NAME},
              {"role": "user", "content": "\n".join(reversed(excerpts))}]
    try:
        # Reasoning models can spend the first 128 tokens before emitting a name.
        reply = client.complete(prompt, [], max_tokens=512)
    except (RuntimeError, ValueError, OSError):
        progress("Could not suggest a name. Using session.")
        return "session"
    name = redact(reply.get("content"), client.diagnostics.secrets)
    if not isinstance(name, str) or reply.get("tool_calls") or "[redacted]" in name:
        return "session"
    prefix = re.sub("[^a-z0-9]+", "-", name.lower()).strip("-")
    return prefix[:19].rstrip("-") or "session"


def unique_name(prefix, names):
    stem = f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}"
    name = stem
    number = 0
    while name in names:
        number += 1
        name = f"{stem}-{number}"
    return name


class Session:
    def __init__(self, access, credentials, *, automatic, cleanup=True):
        self.access = access
        self.base = access.session_dir
        self.root = self.base / "sessions"
        self.credentials = credentials
        self.history = History(credentials) if automatic else None
        self.lock = None
        self.reset()
        if automatic and cleanup:
            self.prepare()
            store.cleanup(self.root, access.history_days)

    def prepare(self):
        store.prepare_directory(self.base)
        self.root.mkdir(mode=0o700, exist_ok=True)
        store.check_directory(self.root)

    def reset(self):
        if self.lock:
            self.lock.close()
        self.lock = self.info = None
        self.legacy = ""
        self.turns = 0
        self.first_question = ""
        self.pending = ""
        if self.history:
            self.history.attach(None)

    def available(self, *, strict=False):
        return sorted((i for i in store.stored(self.root, strict=strict) if i.compatible(self.access)),
                      key=lambda i: i.updated, reverse=True)

    def choices(self):
        items = sorted(store.stored(self.root), key=lambda i: i.updated, reverse=True)
        choices = [(i.name, i.label()) for i in items if i.compatible(self.access)]
        if self.access.ssh_host:
            return choices
        imported = {i.legacy for i in items}
        for name in sorted(store.legacy_names(self.base), reverse=True):
            if name not in imported:
                choices.append((name, f"{name} [legacy]"))
        return choices

    def find(self, name):
        matches = [i for i in self.available() if i.name == name]
        if len(matches) > 1:
            raise ValueError("Ambiguous session name.")
        return matches[0] if matches else None

    def load(self, client, name=None, *, announce=None, expected=None):
        """Finish validation and any interruptible output before detaching."""
        if name is None:
            items = self.available(strict=True)
            if not items:
                raise ValueError("No compatible sessions to resume.")
            info = items[0]
        else:
            info = self.find(name)
        if expected is not None and info != expected:
            raise ValueError("Session changed on disk. Refresh the list and try again.")
        if not info:
            if not store.LEGACY_NAME.fullmatch(name) or name not in dict(self.choices()):
                raise ValueError("No compatible session with that name.")
            progress("Legacy snapshot has no workspace or permission record. Only load trusted files.")
            path = self.base / (name + ".json")
            store.check_file(path)
            messages = read_snapshot(path)
            if client.model.translator:
                messages = text_history(messages)
            if announce:
                announce(name)
            self.reset()
            self.legacy = name
            self.turns = sum(m["role"] == "user" and not m.get("name") for m in messages)
            return messages

        directory = self.root / info.id
        same = self.info and self.info.id == info.id
        lock = self.lock if same else store.open_session(directory)
        try:
            store.check_current(directory, info)
            path = directory / info.context
            store.check_file(path)
            messages = read_snapshot(path)
            if client.model.translator:
                messages = text_history(messages)
            log = directory / "history.jsonl"
            if info.boundary:
                store.check_file(log)
                if log.stat().st_size < info.boundary:
                    raise ValueError("Truncated session history.")
                if self.history:
                    validate_log(log, info)
            if announce:
                announce(info.name, info)
        except BaseException:
            if not same:
                lock.close()
            raise
        if not same:
            self.reset()
        self.lock, self.info, self.turns = lock, info, info.turns
        self.pending = info.pending
        if self.history:
            self.history.attach(log, info.boundary, info.count)
        return messages

    @property
    def autosave(self):
        return self.history is not None or bool(self.info and self.info.kept)

    def readable_scope(self):
        roots = self.access.relative_roots(self.access.readable)
        return [str(self.access.workspace / p) for p in roots]

    def sent(self, question, sent_at=None, *, image_count=0, revised=False):
        """Keep one unanswered prompt outside model context and searchable history."""
        if sent_at is None:
            sent_at = now_ms()
        if not self.info or not self.autosave:
            return sent_at
        directory = self.root / self.info.id
        try:
            store.check_current(directory, self.info)
            pending = redact(question, self.credentials, session=True)
            pending.encode("utf-8")  # Piped input can contain undecodable bytes.
            info = replace(self.info, updated=time.time_ns(), readable=self.readable_scope(),
                           pending=pending, pending_at=sent_at, pending_images=image_count)
            store.publish(directory, info)
        except (ValueError, RuntimeError, OSError) as error:
            if revised:
                raise ValueError(f"Could not save the revised question. The earlier reply was discarded. {error}") from error
            raise ValueError(f"Could not save the message. Nothing was sent. {error}") from error
        self.info = info
        self.pending = info.pending
        return sent_at

    def completed(self, question, answer, messages):
        if not self.turns:
            self.first_question = redact(question, self.credentials)
        self.turns += 1
        # If writing the reply fails, a manual save must also clear its prompt.
        self.pending = ""
        if self.history:
            self.history.finish(answer, timestamp=timestamp(messages[-1]))
        if self.autosave:
            self.save(messages)

    def publish_named(self, directory, info, prefix, name=None):
        # Serialize only name allocation, never the model request.
        with store.acquire(self.root, wait=True):
            items = list(store.stored(self.root))
            names = {i.name for i in items if i.id != info.id}
            if prefix:
                names.update(store.legacy_names(self.base))
                info = replace(info, name=unique_name(prefix, names))
            elif name is not None:
                if name in names or name in store.legacy_names(self.base):
                    raise ValueError("Session name already in use.")
                info = replace(info, name=name, kept=True)
            elif info.name in names or any(i.legacy == info.legacy for i in items):
                raise ValueError("Session already imported. Load it again.")
            store.publish(directory, info)
        return info

    def prepare_save(self, history, client):
        """Choose the session identity and name before writing any files."""
        now = time.time_ns()
        info = self.info or store.Info(
            id=secrets.token_hex(16), name=self.legacy, legacy=self.legacy, kept=bool(self.legacy),
            created=now, updated=now, turns=self.turns, workspace=str(self.access.workspace),
            ssh_host=self.access.ssh_host, readable=[])
        prefix = ""
        if client and not info.kept:
            progress("Saving plaintext history including tool results. Asking for a name...")
            prefix = suggest_name(client, history)
            info = replace(info, kept=True)
        elif not info.name:
            prefix = re.sub("[^a-z0-9]+", "-", self.first_question.lower()).strip("-")
            prefix = prefix[:19].rstrip("-") or "chat"
        return info, prefix

    def save(self, messages, *, client=None, name=None):
        """Explicit saves can supply a name or ask the client to suggest one."""
        if name is not None:
            self.validate_name(name)
        history = [snapshot_message(m, self.credentials) for m in messages[1:]]
        data = encode_snapshot(history)
        self.prepare()
        info, prefix = self.prepare_save(history, None if name is not None else client)
        store.check_directory(self.root)
        directory = self.root / info.id
        if not self.info:
            directory.mkdir(mode=0o700)
        lock = self.lock or store.acquire(directory)
        try:
            if self.info:
                store.check_current(directory, self.info)
            log = directory / "history.jsonl"
            if self.history and self.history.finished:
                boundary, count = self.history.append(log)
                info = replace(info, boundary=boundary, count=count)
            # Alternate slots so publishing metadata is the only commit point.
            first, second = store.CONTEXTS
            slot = second if self.info and self.info.context == first else first
            store.atomic_write(directory / slot, data)
            info = replace(info, context=slot, updated=time.time_ns(), turns=self.turns,
                           pending=redact(self.pending, self.credentials, session=True),
                           pending_at=info.pending_at if self.pending else None,
                           pending_images=info.pending_images if self.pending else 0,
                           readable=self.readable_scope())
            if name is not None:
                info = self.publish_named(directory, info, "", name)
            elif prefix or not self.info:
                info = self.publish_named(directory, info, prefix)
            else:
                store.publish(directory, info)
        except BaseException:
            if not self.info:
                lock.close()
                store.discard_unpublished(directory)
            raise
        previous = self.info
        self.info, self.lock = info, lock
        if self.history:
            self.history.attach(log, info.boundary, info.count)
        if previous:
            try:
                (directory / previous.context).unlink(missing_ok=True)
            except OSError as error:
                progress(f"Could not remove previous context: {error}")
        return info.name

    def validate_name(self, name):
        if redact(name, self.credentials) != name:
            raise ValueError("Choose a name without credentials.")
        if not store.LABEL.fullmatch(name):
            raise ValueError("Use 1-64 lowercase letters, digits or hyphens, starting with a letter or digit.")

    def rename(self, name):
        if not self.info:
            raise ValueError("Save or load a session first.")
        self.validate_name(name)
        with store.acquire(self.root, wait=True):
            if name in store.legacy_names(self.base) or any(i.name == name for i in store.stored(self.root)):
                raise ValueError("Session name already in use.")
            directory = self.root / self.info.id
            store.check_current(directory, self.info)
            info = replace(self.info, name=name, pending=redact(self.info.pending, self.credentials, session=True))
            store.publish(directory, info)
            self.info = info

    def delete(self, name, confirm, *, expected=None):
        info = self.find(name)
        if expected is not None and info != expected:
            raise ValueError("Session changed on disk. Refresh the list and try again.")
        if not info:
            raise ValueError("Select an exact stored session name.")
        if self.info and info.id == self.info.id:
            raise ValueError("Use /clearctx before deleting the active session.")
        if confirm(name):
            store.remove_session(self.root, info)
            progress(f"Deleted {name}.")
        else:
            progress("Deletion cancelled.")

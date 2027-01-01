"""Continue one chat across turns, compaction, saves and restarts.

Keep the active writer and the searchable history together. A load
validates its target before replacing either. Automatic recording and
explicit naming are independent choices for the same conversation.
"""

import re
import secrets
import time
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime

from . import agent_store, session_store as store
from .diagnostics import redact
from .history import History, validate_log
from .message_times import now_ms, timestamp
from .prompts import SESSION_NAME
from .snapshots import encode_snapshot, read_snapshot, snapshot_message, text_history
from .interaction import progress


def title_text(text):
    """Use the actual question instead of its direct-agent routing label."""
    return re.sub(r"^\[Agents [^\n]*\]\n", "", text)


def suggest_name(client, history):
    excerpts = []
    for message in reversed(history):
        if message["role"] == "tool" or message.get("name") or message.get("tool_calls"):
            continue
        text = message["content"]
        excerpts.append((title_text(text) if message["role"] == "user" else text)[:300])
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


def read_context(path, client):
    """Read a stored or legacy snapshot, rendering tool calls as text for delegated chat."""
    store.check_file(path)
    messages = read_snapshot(path)
    return text_history(messages) if client.model.translator else messages


@dataclass(frozen=True)
class SavePolicy:
    required: bool  # Before dispatching queued input or toggling agents.
    blocked: bool   # Also before accepting a fresh turn or compaction.


class Session:
    def __init__(self, access, credentials, *, automatic, cleanup=True):
        self.access = access
        self.base = access.session_dir
        self.root = self.base / "sessions"
        self.credentials = credentials
        self.history = History(credentials) if automatic else None
        self.roster = None
        self.recover_on_save = cleanup and not automatic
        # A failed first save can leave private files under a different ID.
        self.unpublished = set()
        self.lock = None
        self.reset()
        if automatic and cleanup:
            self.prepare()
            store.cleanup(self.root, access.history_days)

    def prepare(self):
        store.prepare_directory(self.base)
        self.root.mkdir(mode=0o700, exist_ok=True)
        store.check_directory(self.root)

    def reset(self, *, into=None):
        self.switch(into, [])

    def switch(self, into, messages, *, info=None, lock=None, cleanup_pending=False, legacy=""):
        """Keep the old writer until the caller's context and its owners agree."""
        previous = self.lock
        # restore and attach replace their collections. Keep the original
        # references for rollback, without copying entire private histories.
        before = [(obj, vars(obj).copy()) for obj in (self, self.roster, self.history) if obj is not None]
        context = into[1:] if into is not None else None
        try:
            if self.roster is not None:
                self.roster.restore(info.agents if info else {})
            if self.history:
                if info:
                    self.history.attach(self.root / info.id / "history.jsonl", info.boundary, info.count)
                else:
                    self.history.attach(None)
            self.lock, self.info = lock, info
            self.legacy = legacy
            self.turns = info.turns if info else sum(m["role"] == "user" and not m.get("name") for m in messages)
            self.first_question = ""
            self.pending = info.pending if info else ""
            self.unverified = None
            self.after_publish = None
            self.agent_cleanup_pending = cleanup_pending
            if into is not None:
                into[1:] = messages
        except BaseException:
            for obj, state in before:
                vars(obj).update(state)
            if into is not None:
                into[1:] = context
            raise
        if previous and previous is not lock:
            previous.close()

    def available(self, *, strict=False):
        return sorted((i for i in store.stored(self.root, strict=strict) if i.compatible(self.access)),
                      key=lambda i: i.updated, reverse=True)

    def choices(self):
        items = sorted(store.stored(self.root), key=lambda i: i.updated, reverse=True)
        choices = [(i.name, i.label()) for i in items if i.compatible(self.access)]
        if self.access.worker_identity:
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

    def load(self, client, name=None, *, announce=None, expected=None, into=None):
        """Finish validation and any interruptible output before detaching."""
        self.retry_cleanup()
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
            messages = read_context(self.base / (name + ".json"), client)
            if announce:
                announce(name)
            self.switch(into, messages, legacy=name)
            return messages

        directory = self.root / info.id
        same = self.info and self.info.id == info.id
        lock = self.lock if same else store.open_session(directory)
        try:
            store.check_current(directory, info)
            messages = read_context(directory / info.context, client)
            log = directory / "history.jsonl"
            if info.boundary:
                store.check_file(log)
                if log.stat().st_size < info.boundary:
                    raise ValueError("Truncated session history.")
                if self.history:
                    validate_log(log, info)
            if announce:
                announce(info.name, info)
            cleanup_pending = store.sweep_agents(directory, info)
            self.switch(into, messages, info=info, lock=lock, cleanup_pending=cleanup_pending)
        except BaseException:
            if self.lock is not lock:
                lock.close()
            raise
        return messages

    def read_agent(self, key):
        """Load a single published conversation without replaying tool calls."""
        if not self.info or key not in self.info.agents:
            raise ValueError("Unknown saved agent.")
        directory = self.root / self.info.id
        store.check_current(directory, self.info)
        path = directory / agent_store.filename(key, self.info.agents[key]["slot"])
        return agent_store.decode(self.info, key, store.read_catalog_json(path))

    def save_policy(self, dirty, enabled):
        """An ordinary chat can recover a failed autosave on its next turn."""
        if self.unverified is not None:
            return SavePolicy(True, True)
        required = dirty and self.autosave
        # Disabled agents and staged removals can still have private data on disk.
        has_agents = enabled or (self.roster and (self.roster.entries or self.roster.index))
        return SavePolicy(required, required and bool(has_agents))

    def close_agents(self, key="", *, dirty=False):
        """Return True if removal must wait for the next full save."""
        self.verify_recovery()
        if dirty and (self.info or self.autosave):
            # An index-only publish would mark other pending agent changes clean.
            self.roster.clear(key)
            return True
        if key:
            key = self.roster.resolve(key)
        if self.info and self.info.agents and (not key or key in self.info.agents):
            index = self.info.agents.copy() if key else {}
            entries = self.roster.entries.copy() if key else {}
            if key:
                del index[key]
                entries.pop(key)
            directory = self.root / self.info.id
            store.check_current(directory, self.info)
            info = replace(self.info, agents=index, version=2 if index else 1, updated=time.time_ns())

            def closed(published):
                self.roster.entries = entries
                # Only the index was written. No sibling history became clean.
                self.roster.index = published.agents
                self.agent_cleanup_pending = store.sweep_agents(directory, published)

            self.publish(directory, info, adopt=closed)
        else:
            self.roster.clear(key)
        return False

    def stage_agents(self, directory, info, changes):
        """Alternate slots per agent. Unchanged slots survive unrelated parent saves."""
        index = info.agents.copy()
        for key, data in changes.items():
            if data is None:
                index.pop(key, None)
                continue
            slot = 1 - index[key]["slot"] if key in index else 0
            try:
                ref, encoded = agent_store.encode(info.id, key, slot, data, self.credentials)
                path = directory / agent_store.filename(key, slot)
                if path.exists():
                    if key in index:
                        # A partial restore can leave only the alternate slot.
                        store.check_file(directory / agent_store.filename(key, index[key]["slot"]))
                    store.check_file(path)
                store.atomic_write(path, encoded)
            except OSError as error:
                raise OSError(f"Could not save agent {key}. {error}") from error
            except (ValueError, RuntimeError) as error:
                raise ValueError(f"Could not save agent {key}. {error}") from error
            index[key] = ref
        return replace(info, agents=index, version=2 if index else 1)

    def verify_recovery(self):
        """Resume writes only if the locked session still has its last known metadata."""
        directory = self.unverified
        if directory is None:
            return
        if self.info:
            if not self.lock or self.lock.closed:
                raise ValueError("Reload the session before saving changes.")
            store.check_current(directory, self.info)
        else:
            # First save released its writer lock. Only retry if we can
            # verify that the marked directory was never published.
            if store.retry_unpublished(directory):
                self.unpublished.add(directory)
            else:
                self.unpublished.discard(directory)
            self.after_publish = None
        self.finish_publication()

    def finish_publication(self):
        """Repeat interrupted adoption only after checking the committed version."""
        if self.after_publish is not None:
            self.after_publish(self.info)
            self.after_publish = None
        self.unverified = None

    @property
    def cleanup_pending(self):
        return self.agent_cleanup_pending or bool(self.unpublished)

    def retry_cleanup(self):
        for directory in self.unpublished.copy():
            try:
                if not store.retry_unpublished(directory, verifying=False):
                    self.unpublished.remove(directory)
            except (OSError, RuntimeError, ValueError) as error:
                progress(f"Agent file cleanup pending: {error}")

    def publish(self, directory, info, *, pending=False, prefix="", name=None, adopt=None):
        """Keep the writer locked through publication, catalog release and adoption."""
        self.verify_recovery()
        naming = not self.info or name is not None or bool(prefix)
        try:
            with store.acquire(self.root, wait=True) if naming else nullcontext():
                if naming:
                    info = self.named_info(info, prefix, name)
                # An interrupt can arrive even after the write or unlock returns.
                # Leave a recovery path until the writer owns this exact version.
                self.unverified = directory
                store.publish(directory, info)
        except (KeyboardInterrupt, OSError, ValueError, RuntimeError) as error:
            if self.unverified is None:
                raise
            try:
                current = store.publication(directory)
            except (OSError, RuntimeError, ValueError):
                raise ValueError("Cannot verify session save. Retry when the session is readable.") from None
            if current == self.info:
                self.unverified = None
                raise
            if current != info:
                raise ValueError("Cannot verify session save. Reload before continuing.") from None
            # It reached disk. Finish adopting this exact version in memory.
            if isinstance(error, KeyboardInterrupt):
                if pending:
                    # A pending prompt must not launch a model request after Stop.
                    self.info = info
                    self.pending = info.pending
                    self.unverified = None
                    raise
                self.save_interrupted = True
        # Keep the recovery guard through history and roster adoption. These
        # updates must be safe to repeat if interrupted partway through.
        self.after_publish = adopt
        self.info = info
        self.finish_publication()

    @property
    def autosave(self):
        return self.history is not None or bool(self.info and self.info.kept)

    def readable_scope(self):
        roots = self.access.relative_roots(self.access.readable)
        readable = [str(self.access.workspace / p) for p in roots]
        # Broadening the parent would hide it on the next launch with the
        # exact roots its saved agents require.
        if self.info and self.info.agents and set(readable) != set(self.info.readable):
            raise ValueError("Restore the original readable directories or close all saved agents before continuing.")
        return readable

    def sent(self, question, sent_at=None, *, image_count=0, revised=False):
        """Keep one unanswered prompt outside model context and searchable history."""
        # The caller may have prepared a turn using a roster that is about
        # to change. Discard that copy and start afresh after recovery.
        if self.after_publish is not None:
            raise ValueError("Session update interrupted. Retry the save or reload before sending.")
        self.verify_recovery()
        if sent_at is None:
            sent_at = now_ms()
        if not self.info:
            return sent_at
        directory = self.root / self.info.id
        try:
            readable = self.readable_scope()
            if not self.autosave:
                return sent_at
            store.check_current(directory, self.info)
            pending = redact(question, self.credentials, session=True)
            pending.encode("utf-8")  # Piped input can contain undecodable bytes.
            info = replace(self.info, updated=time.time_ns(), readable=readable,
                           pending=pending, pending_at=sent_at, pending_images=image_count)
            self.publish(directory, info, pending=True)
        except (ValueError, RuntimeError, OSError) as error:
            if revised:
                raise ValueError(f"Could not save the revised question. The earlier reply was discarded. {error}") from error
            raise ValueError(f"Could not save the message. Nothing was sent. {error}") from error
        self.pending = info.pending
        return sent_at

    def completed(self, question, answer, messages):
        """Adopt even an interrupted publication, but tell the CLI to hold its queue."""
        self.save_interrupted = False
        if not self.turns:
            self.first_question = redact(title_text(question), self.credentials)
        # If writing the reply fails, a manual save must also clear its prompt.
        self.pending = ""
        if self.history:
            self.history.finish(answer, timestamp=timestamp(messages[-1]))
        # The CLI can roll back an interrupted turn until autosave may begin.
        self.turns += 1
        if self.autosave:
            self.save(messages)
        return self.save_interrupted

    def named_info(self, info, prefix, name):
        """Assign the final name under the catalog lock."""
        items = list(store.stored(self.root))
        names = {i.name for i in items if i.id != info.id}
        if name is not None:
            if name in names or name in store.legacy_names(self.base):
                raise ValueError("Session name already in use.")
            return replace(info, name=name, kept=True)
        if prefix:
            names.update(store.legacy_names(self.base))
            return replace(info, name=unique_name(prefix, names))
        if info.name in names or any(i.legacy == info.legacy for i in items):
            raise ValueError("Session already imported. Load it again.")
        return info

    def prepare_save(self, history, client):
        """Choose the session identity and name before writing any files."""
        now = time.time_ns()
        info = self.info or store.Info(
            id=secrets.token_hex(16), name=self.legacy, legacy=self.legacy, kept=bool(self.legacy),
            created=now, updated=now, turns=self.turns, workspace=str(self.access.workspace),
            ssh_host=self.access.worker_identity, readable=[])
        prefix = ""
        if client and not info.kept:
            progress("Saving plaintext history including tool results. Asking for a name...")
            prefix = suggest_name(client, history)
            info = replace(info, kept=True)
        elif not info.name:
            prefix = re.sub("[^a-z0-9]+", "-", self.first_question.lower()).strip("-")
            prefix = prefix[:19].rstrip("-") or "chat"
        return info, prefix

    def commit_compaction(self, messages, compacted):
        """Replace live context only when its summary is ready to use."""
        if self.autosave:
            self.save(compacted, into=messages)
        else:
            messages[:] = compacted

    def save(self, messages, *, client=None, name=None, into=None):
        """Publish a snapshot and optionally adopt it into the live conversation."""
        self.verify_recovery()
        self.retry_cleanup()
        readable = self.readable_scope()
        if name is not None:
            self.validate_name(name)
        history = [snapshot_message(m, self.credentials) for m in messages[1:]]
        data = encode_snapshot(history)
        self.prepare()
        if self.recover_on_save:
            # Retry stale private files even with history off. Never expire parents here.
            store.recover_agents(self.root)
            self.recover_on_save = False
        info, prefix = self.prepare_save(history, None if name is not None else client)
        store.check_directory(self.root)
        directory = self.root / info.id
        if not self.info:
            directory.mkdir(mode=0o700)
        lock = self.lock or store.acquire(directory)
        previous = self.info
        changes = {}
        try:
            if previous:
                store.check_current(directory, previous)
            else:
                with (directory / store.INITIALIZING).open("x", encoding="ascii") as marker:
                    marker.write(info.id)
            changes = dict(self.roster.changes()) if self.roster is not None else {}
            if changes:
                info = self.stage_agents(directory, info, changes)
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
                           readable=readable)

            def saved(published):
                # Adoption can be retried before a later save. Keep the caller's
                # current system prompt and use the original, unredacted summary.
                if into is not None:
                    into[1:] = messages[1:]
                if self.history:
                    self.history.attach(log, published.boundary, published.count)
                if changes:
                    self.roster.saved(published.agents)
                if not previous or changes or self.agent_cleanup_pending:
                    self.agent_cleanup_pending = store.sweep_agents(directory, published)

            self.lock = lock
            self.publish(directory, info, prefix=prefix, name=name, adopt=saved)
        except BaseException:
            if not self.info:
                self.lock = None
                lock.close()
                # Verification may itself have failed. Keep the path even if
                # the user leaves this chat before the next save attempt.
                pending = self.unverified is not None or store.discard_unpublished(directory)
                if pending:
                    self.unpublished.add(directory)
            elif changes:
                self.agent_cleanup_pending = self.unverified is not None or store.sweep_agents(directory, self.info)
            raise
        if previous:
            try:
                (directory / previous.context).unlink(missing_ok=True)
            except OSError as error:
                progress(f"Could not remove previous context: {error}")
        return self.info.name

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
            self.publish(directory, info)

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

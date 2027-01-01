"""Keep one locked, atomically replaced checkpoint per named migration.

Rebuild the workspace and permissions from current settings before exposing
saved plans, destination content, approvals or diagnostic evidence.
"""

import hashlib
import json
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from .. import session_store
from ..access import within
from ..interaction import NotDispatched, check_cancelled
from ..workspace import Workspace, WorkspaceError
from . import report


class CommandNotSent(WorkspaceError):
    """The worker failed before transmission. No result needs reconciliation."""


def location(access, name):
    if not (isinstance(name, str) and 1 <= len(name) <= 64 and name.isprintable() and name == name.strip()):
        raise ValueError("Use a migration name of 1 to 64 printable characters without surrounding spaces.")
    # Never interpolate user-provided names into storage paths.
    key = json.dumps([access.worker_identity, str(access.workspace), name]).encode()
    return access.session_dir / "ports" / hashlib.sha256(key).hexdigest()


def lock(directory, *, create):
    try:
        return session_store.acquire(directory, create=create)
    except FileNotFoundError as error:
        raise ValueError("Incomplete migration storage. Check the saved migration directory.") from error
    except ValueError as error:
        if isinstance(error.__cause__, OSError):
            raise ValueError("Migration is busy. Close its other writer first.") from error
        raise


def check_location(access, source, target):
    if not access.worker_identity and (within(access.session_dir, source) or within(access.session_dir, target)):
        raise ValueError("Use a configuration file outside both projects for migration storage.")


@dataclass
class Migration:
    """Keep component progress in state and the latest operation in status.

    An edit or command moves from pending to unknown just before launch.
    Confirmed means its outcome was recorded, even if the operation failed.
    Resume reads the JSON checkpoint. The Markdown report can be rebuilt.
    """

    name: str
    source: Path
    target: Path
    workspace: Workspace
    _path: Path
    _lock: BinaryIO
    status: str = "idle"
    operation: str = ""
    outcome: str = ""
    state: dict = field(default_factory=dict)
    updated: float = 0
    # Live definitions only. The checkpoint contains digests, never command lines.
    commands: dict = field(default_factory=dict, repr=False)
    baseline: tuple = ()
    display_host: str = "local"

    @property
    def report(self):
        return self._path.with_name("report.md")

    def check_id(self, slot):
        """Identify a baseline name or append-only check index without changing the checkpoint."""
        if self._lock.closed:
            raise ValueError("Resume the migration before reading check output.")
        key = json.dumps([str(self._path), slot]).encode()
        return hashlib.sha256(key).hexdigest()[:20]

    def refresh(self):
        text = report.render(self).encode()
        if self.report.exists():
            session_store.check_file(self.report)
            if self.report.read_bytes() == text:
                return
        session_store.atomic_write(self.report, text)

    def restore_state(self):
        """Discard unsaved decisions without reconnecting to the project host."""
        if self._lock.closed:
            return False  # A failed save already raised the original error.
        session_store.check_file(self._path)
        data = json.loads(self._path.read_text(encoding="utf-8"))
        if data.get("updated", self._path.stat().st_mtime) != self.updated:
            raise ValueError("Migration changed. Reopen its saved checkpoint.")
        self.state = data.get("state", {})
        return True

    def save(self):
        self._save(self.status, self.operation, self.outcome)

    def _save(self, status, operation, outcome=""):
        if self._lock.closed:
            raise ValueError("Resume the migration before updating it.")
        access = self.workspace.access
        record = {
            "version": 2, "name": self.name, "workspace": str(access.workspace),
            "host": access.worker_identity, "source": str(self.source), "target": str(self.target),
            "readable": [str(root) for root in access.readable],
            "status": status, "operation": operation, "outcome": outcome,
            "state": self.state, "updated": time.time(),
        }
        try:
            session_store.atomic_write(self._path, json.dumps(record).encode())
            self.status, self.operation, self.outcome = status, operation, outcome
            self.updated = record["updated"]
            self.refresh()
        except BaseException:
            # An interruption may arrive just after replacement. Force a reload.
            self._lock.close()
            raise

    def begin(self, operation):
        """Record unfinished work before it can have any side effects."""
        if self.status not in ("idle", "confirmed"):
            raise ValueError("Finish or reconcile the previous operation first.")
        if not isinstance(operation, str) or not operation.strip():
            raise ValueError("Specify an operation.")
        self._save("pending", operation)

    def launch(self):
        """Call immediately before the side effect. Never replay an unknown result."""
        if self.status != "pending":
            raise ValueError("Only a pending operation can be launched.")
        self._save("unknown", self.operation)

    def cancel_pending(self, key):
        """Retire an unsent operation atomically, without claiming a launch."""
        if self.status != "pending":
            raise ValueError("Only an undispatched operation can be cancelled.")
        del self.state[key]
        self._save("confirmed", self.operation, "Interrupted before launch.")

    def confirm(self, outcome):
        """Record a confirmed result from execution or subsequent reconciliation."""
        if self.status != "unknown" or not isinstance(outcome, str) or not outcome.strip():
            raise ValueError("Specify a confirmed outcome for the launched operation.")
        self._save("confirmed", self.operation, outcome)


@contextmanager
def dispatch(record, operation, key, details):
    """A pause during either checkpoint must precede the host operation."""
    check_cancelled()
    record.state[key] = details
    record.begin(operation)
    check_cancelled()  # A pending checkpoint already means never dispatched.
    record.launch()
    try:
        check_cancelled(NotDispatched)
        yield
    except (NotDispatched, CommandNotSent):
        # No side effect is possible. Resume may retry under normal approvals.
        del record.state[key]
        record.confirm("Interrupted before launch.")
        raise


@contextmanager
def create(host, name, source, target, *, before_create=check_cancelled):
    access = host.access
    directory = location(access, name)
    source, target, workspace = host.prepare(source, target)
    check_location(access, source, target)
    before_create()
    session_store.prepare_directory(access.session_dir)
    for folder in (directory.parent, directory):
        folder.mkdir(mode=0o700, exist_ok=True)
        session_store.check_directory(folder)
    with lock(directory, create=True) as writer:
        path = directory / "migration.json"
        if path.exists() or path.is_symlink():
            raise ValueError("Migration already exists. Resume it or choose another name.")
        migration = Migration(name, source, target, workspace, path, writer, commands=host.commands,
                              baseline=host.baseline, display_host=host.display_host)
        migration._save("idle", "")
        yield migration


def read_record(path, host, name, writer):
    access = host.access
    session_store.check_file(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if (type(data["version"]) is not int or data["version"] not in (1, 2) or data["name"] != name
            or data["workspace"] != str(access.workspace) or data["host"] != access.worker_identity):
        raise ValueError("Incompatible migration.")
    source, target, workspace = host.prepare(data["source"], data["target"])
    if str(source) != data["source"] or str(target) != data["target"]:
        raise ValueError("Project roots changed.")
    check_location(access, source, target)
    # Granted subdirectories may be narrower than the project itself.
    if not isinstance(data["readable"], list):
        raise ValueError("Invalid migration scope.")
    previous = [type(source)(root) for root in data["readable"]]
    for tree in (source, target):
        if not any(within(root, tree) for root in previous):
            raise ValueError("Missing project scope.")
    for root in previous:
        if ".." in root.parts or not any(within(root, grant) for grant in workspace.access.readable):
            raise ValueError("Incompatible read access.")
    status, operation, outcome = data["status"], data["operation"], data["outcome"]
    if (status not in ("idle", "pending", "unknown", "confirmed")
            or not isinstance(operation, str) or not isinstance(outcome, str)
            or bool(operation.strip()) != (status != "idle")
            or bool(outcome.strip()) != (status == "confirmed")):
        raise ValueError("Invalid migration checkpoint.")
    state = data["state"] if data["version"] == 2 else {}
    if not isinstance(state, dict):
        raise ValueError("Invalid migration data.")
    for log in state.get("log_paths", []):
        if not any(within(type(source)(log), grant) for grant in access.readable):
            raise ValueError("Missing diagnostic log access.")
    return Migration(name, source, target, workspace, path, writer, status, operation, outcome,
                     state, float(data.get("updated", path.stat().st_mtime)),
                     commands=host.commands, baseline=host.baseline, display_host=host.display_host)


@contextmanager
def resume(host, name, *, refresh=True):
    directory = location(host.access, name)
    if not directory.is_dir():
        raise ValueError("No migration with that name in this workspace.")
    # A restored record may be inside one of its own project trees. Avoid
    # creating anything before read_record checks the actual saved roots.
    with lock(directory, create=False) as writer:
        try:
            migration = read_record(directory / "migration.json", host, name, writer)
        except (OSError, ValueError, TypeError, RuntimeError, KeyError) as error:
            raise ValueError("Cannot resume migration. Check saved record, project paths and read access.") from error
        if refresh:
            check_cancelled()
            migration.refresh()
        yield migration


def choices(host):
    """Show only records that could actually be opened with today's grants."""
    access = host.access
    root = access.session_dir / "ports"
    if not root.exists():
        return []
    session_store.check_directory(root)
    rows = []
    for folder in root.iterdir():
        try:
            name = session_store.read_catalog_json(folder / "migration.json")["name"]
            if location(access, name) != folder:
                continue
            with resume(host, name, refresh=False) as item:
                parts = [p for p in item.state.get("components", []) if not p["excluded"]]
                complete = sum(p["status"] == "complete" for p in parts)
                rows.append((item.updated, name, complete, len(parts)))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            continue
    return sorted(rows, reverse=True)

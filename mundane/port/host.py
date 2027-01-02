"""Run the same scoped file and command operations locally and in a packaged worker.

The controller owns prompts, approvals and checkpoints. The host receives
only a reviewed edit with its original contents or a configured operation
name, and checks the stage and current filesystem again before acting.
"""

import hashlib
import os
from contextlib import contextmanager
from dataclasses import replace

from .. import execution
from ..access import Access, relative_path, within
from ..interaction import NotDispatched, check_cancelled
from ..tools import text_file
from ..tools.edits import apply_change, validate_file_text
from ..workspace import WorkspaceError
from . import tools


FINGERPRINT_BATCH = 64


def fingerprint(text):
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


@contextmanager
def connect(settings, *, baseline=(), model=None):
    if isinstance(settings, Access):
        yield LocalHost(settings, settings.commands.get("port", {}), baseline=baseline)
    else:
        from .remote import RemoteHost
        with RemoteHost(settings, model, baseline=baseline) as host:
            yield host


class LocalHost:
    def __init__(self, access, commands, *, baseline=(), remote=False):
        self.access = access
        self.commands = execution.definitions(commands) if remote else commands
        self.baseline = tuple(baseline)
        seen = set()
        for name in self.baseline:
            if (not isinstance(name, str) or name in seen or name not in self.commands
                    or self.commands[name]["writes"]
                    or not remote and self.commands[name]["permission"] not in ("allow", "ask")):
                raise ValueError(f"Invalid Port baseline entry: {name!r}")
            seen.add(name)
        self.display_host = "local"
        self.remote = remote
        self.credentials = access.credentials
        self.workspace = None
        self.current = None

    def prepare(self, source, target):
        self.current = None
        self.workspace = None
        self.source, self.target = tools.resolve_roots(self.access, source, target)
        self.workspace = tools.prepare(self.access, self.source, self.target, stage="planning")
        self.current = "planning"
        return self.source, self.target, self.workspace

    def stage(self, name):
        self._ready()
        self.workspace.tools = tools.read_tools(name)
        self.current = name

    def _ready(self):
        if self.workspace is None:
            raise ValueError("Choose a migration first.")
        return self.workspace.access

    def read(self, path):
        """Return the whole file for comparison, including any CRLFs.

        A new package may have no parents yet. Access still resolves every
        existing ancestor and checks both lexical and resolved locations.
        """
        file = self._ready().check_read(path, deleted=True)
        return text_file(file) if file.exists() else None

    def observations(self, paths, saved):
        # Local reads already have the text on hand, so skip hashing.
        for path in paths:
            yield path, self.read(path)

    def log(self, path):
        """Saved diagnostics retain their lexical path for future grant checks."""
        resolved = self.access.check_read(path)
        if resolved.parts != (self.access.workspace / relative_path(path)).parts:
            raise PermissionError("Use the direct path to a diagnostic file.")
        return text_file(resolved)

    def apply(self, path, original, proposed):
        access = self._ready()
        if self.current not in ("conversion", "repair") or access.write_approval == "disabled":
            raise PermissionError("File changes are disabled.")
        validate_file_text(proposed)
        if self.read(path) != original:
            raise ValueError("Stale proposal. Read the file again.")

        # Never create an absent project or grant root. Restrict new
        # directories to descendants of an existing writable destination.
        file = access.workspace / relative_path(path)
        if not any(within(file, root) and root.is_dir() for root in access.writable):
            raise PermissionError("No writable destination for this file.")
        if file.name.lower() == "config.toml" and file.parent.name.lower() == ".mundane":
            raise PermissionError("Cannot write a Mundane configuration file.")
        missing = []
        parent = file.parent
        while not parent.exists():
            missing.append(parent.relative_to(access.workspace).as_posix())
            parent = parent.parent
        for name in reversed(missing):
            directory = access.check_write(name)
            check_cancelled(NotDispatched)
            directory.mkdir()
        checked = access.check_write(path)
        # Client approval already covered these exact contents. apply_change
        # verifies the write target and original a second time before opening.
        result = apply_change(replace(access, write_approval="never"), path, checked, original, proposed)
        if result.startswith("Tool error:"):
            raise WorkspaceError(result)

    def command(self, name):
        access = self._ready()
        if self.current not in ("baseline", "conversion", "repair"):
            raise PermissionError("Commands unavailable at this stage.")
        definition = self.commands.get(name)
        if (not definition or not self.remote and definition["permission"] not in ("allow", "ask")
                or self.current == "baseline" and (name not in self.baseline or definition["writes"])):
            raise ValueError("Unknown command for this stage.")
        if self.target.resolve(strict=True).parts != self.target.parts or not self.target.is_dir():
            raise PermissionError("Destination directory changed.")
        if definition["writes"] and (access.write_approval == "disabled" or
                                     not any(within(self.target, grant) for grant in access.writable)):
            raise PermissionError("Destination writes are disabled.")
        return execution.execute(definition["argv"], self.target, timeout_seconds=definition["timeout_seconds"],
                                 output_limit=definition["output_limit"], monitor_stdin=self.remote,
                                 credentials=self.credentials)

    def description(self):
        return {"workspace": str(self.access.workspace), "windows": os.name == "nt",
                "readable": self.access.relative_roots(self.access.readable),
                "writable": self.access.relative_roots(self.access.writable),
                "grant_misses": self.access.grant_misses(),
                "write_approval": self.access.write_approval,
                "commands": {name: execution.fields(cmd) for name, cmd in self.commands.items()},
                "baseline": list(self.baseline)}

    def dispatch(self, request):
        """Validate the wire envelope separately from model-supplied tool arguments."""
        match request:
            case {"op": "prepare", "source": str(source), "target": str(target)} if len(request) == 3:
                source, target, workspace = self.prepare(source, target)
                return {"source": str(source), "target": str(target), "tools": list(workspace.tools),
                        "readable": workspace.access.relative_roots(workspace.access.readable),
                        "writable": workspace.access.relative_roots(workspace.access.writable)}
            case {"op": "stage", "name": str(name)} if len(request) == 2:
                self.stage(name)
                return list(self.workspace.tools)
            case {"op": "tool", "name": str(name), "arguments": args} if len(request) == 3:
                access = self._ready()
                tool = self.workspace.tools.get(name)
                if tool is None:
                    raise ValueError("Tool unavailable for this stage.")
                return tool.execute(access, tool.validate(args))
            case {"op": "read", "path": str(path)} if len(request) == 2:
                return self.read(path)
            case {"op": "fingerprints", "paths": list(paths)} if len(request) == 2:
                if not 1 <= len(paths) <= FINGERPRINT_BATCH or not all(isinstance(p, str) for p in paths):
                    raise ValueError("Invalid Port file list.")
                return [fingerprint(self.read(path)) for path in paths]
            case {"op": "log", "path": str(path)} if len(request) == 2:
                return self.log(path)
            case {"op": "apply", "path": str(path), "original": (str() | None) as old,
                  "proposed": str(new)} if len(request) == 4:
                return self.apply(path, old, new)
            case {"op": "command", "name": str(name)} if len(request) == 2:
                return self.command(name)
        raise ValueError("Invalid port operation or arguments.")

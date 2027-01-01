"""Workspace operations shared by local Merge and the packaged worker.

Only the controller has model access, saved plans and approval UI. Keep all
filesystem, path interpretation, Git and command execution on the file host.
"""

import hashlib
import sys
from dataclasses import replace

from ..access import relative_path
from ..interaction import check_cancelled
from .. import execution
from ..tools import text_file, tool_error
from ..tools.edits import apply_change, write_target
from ..tools.filesystem import chat_tools
from . import proposals, sources


class CheckNotStarted(ValueError):
    """The host can positively rule out command execution."""


def checks(table):
    return {name: cmd for name, cmd in table.items()
            if not cmd["writes"] and cmd.get("permission") in ("ask", "allow")}


def fingerprint(content):
    if content is None:
        return None
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def excerpt(content):
    if not content or len(content) <= 16000:
        return content or ""
    return content[:16000] + "\n[Excerpt. Use read_file for more.]"


def read_target(access, name, donors=()):
    path = access.check_read(name)
    protect_inputs(access, path, donors)
    return text_file(path) if path.exists() else None


def protect_inputs(access, path, donors):
    # A link may be repointed after the proposal was prepared. Check both
    # the original resolved inputs and the names supplied by the user.
    for donor in donors:
        if path == access.workspace / relative_path(donor) or path == access.check_read(donor, deleted=True):
            raise ValueError("Select a destination separate from the input files.")


def mark_clean(item, content, candidate):
    """Distinguish unrelated local edits from a missing or incompatible prerequisite."""
    item.pop("clean_snapshot", None)
    if item["kind"] != "transfer" or content is None or content in (item.get("before"), item.get("after")):
        return
    result = candidate(item, content)
    if result and result[0] in ("exact", "three-way", "unchanged"):
        item["clean_snapshot"] = item["snapshot"]


def collect(access, options):
    mode = options["mode"]
    target = options.get("target", "")
    if target:
        access.check_read(target)
    dest = relative_path(options.get("destination") or ".")
    donors = [options[k] for k in ("before", "after", "patch") if k in options]
    inputs = [access.check_read(path).relative_to(access.workspace).as_posix() for path in donors]
    title, items = sources.collect(access, options)
    if not items:
        raise ValueError("No changes found in the readable scope.")
    if target and (len(items) != 1 or mode in ("active", "branches", "merged", "simulate")):
        raise ValueError("Select a target only for a single-file transfer.")
    for item in items:
        check_cancelled()
        name = ""
        if item["kind"] == "conflict":
            name = item["path"]
        elif item["kind"] == "transfer":
            if target:
                name = target
            elif item["path"]:
                name = (dest / relative_path(item["path"])).as_posix()
        item.update(target=name, analysis="", status="pending", current="")
        if name:
            try:
                content = read_target(access, name, donors)
                item["current"] = excerpt(content)
                item["snapshot"] = fingerprint(content)
                if mode == "series":
                    mark_clean(item, content, lambda source, text: proposals.candidate(source, text, access))
            except (ValueError, OSError):
                if target or item["kind"] == "conflict":
                    raise
                item.update(target="", reason="Choose a readable destination separate from the source files.")
    if mode == "text" and "text" in options:
        first = items[0]["target"] or items[0]["path"]
        if first:
            title += " · " + first + (f" (+{len(items) - 1})" if len(items) > 1 else "")
    directory = options.get("destination") or "."
    if mode in ("active", "branches", "merged", "simulate"):
        directory = options.get("source") or "."
    return dict(mode=mode, title=title, items=items, directory=directory, donors=donors, inputs=inputs)


class Files:
    def __init__(self, access, commands=None, *, remote=False):
        if access.worker_identity:
            raise ValueError("Remote Merge requires a connected workspace.")
        self.access = access
        if remote:
            self.commands = execution.definitions(commands)
        else:
            self.commands = checks(access.commands.get("merge", {}) if commands is None else commands)
        self.credentials = access.credentials
        self.remote = remote

    def tools(self):
        return chat_tools(self.access)

    def collect(self, options):
        return collect(self.access, options)

    def read(self, name, *, donors=(), guard=None, writing=False, recovering=False):
        if writing:
            if self.access.write_approval == "disabled":
                raise PermissionError("Writes are disabled.")
            write_target(replace(self.access, write_approval="always"), name)
        if guard:
            sources.check_active(self.access, dict(path=name, guard=guard))
        return read_target(self.access, name, donors)

    def series(self, snapshots):
        for name, expected in snapshots:
            check_cancelled()
            try:
                actual = fingerprint(read_target(self.access, name))
            except (OSError, ValueError) as error:
                raise ValueError(f"Cannot verify series destination {name!r}. {tool_error(error)} "
                                 "Restore the file or replan before continuing.") from error
            if actual != expected:
                raise ValueError(f"Series destination {name!r} changed. Replan before continuing.")

    def candidate(self, item, original):
        return proposals.candidate(item, original, self.access)

    def apply(self, name, original, proposed, donors, guard, snapshots):
        # Recheck the checkpoint's exact target and guard on the machine doing
        # the write. A remote client must also acknowledge the exact preview.
        access = self.access
        if access.write_approval == "disabled":
            raise PermissionError("Writes are disabled.")
        access = replace(access, write_approval="always")
        path = write_target(access, name)
        protect_inputs(access, path, donors)
        self.series(snapshots)
        if guard:
            sources.check_active(access, dict(path=name, guard=guard))
        if self.remote:
            # Finish potentially slow Git and series checks before asking the
            # controller to commit the approved bytes. EOF cancels a queued
            # acknowledgement. No next request is legal during this exchange.
            if not access.approve(name, original, proposed) or execution.readable(sys.stdin.buffer):
                raise ValueError("Remote write not confirmed. File unchanged.")
        result = apply_change(replace(access, write_approval="never"), name, path, original, proposed)
        if result.startswith("Tool error:"):
            raise ValueError(result)
        return result

    def directory(self, directory):
        target = self.access.check_read(directory)
        if target.parts != (self.access.workspace / relative_path(directory)).parts or not target.is_dir():
            raise ValueError("Check directory changed.")
        return str(target)

    def check(self, name, directory, expected):
        if name not in self.commands or self.commands[name]["writes"]:
            raise CheckNotStarted("Choose a configured non-writing check.")
        try:
            target = self.directory(directory)
        except (OSError, ValueError) as error:
            raise CheckNotStarted(tool_error(error)) from error
        if target != expected:
            raise CheckNotStarted("Check directory changed.")
        command = self.commands[name]
        return execution.execute(command["argv"], self.access.workspace / relative_path(directory),
                                 timeout_seconds=command["timeout_seconds"], output_limit=command["output_limit"],
                                 credentials=self.credentials, monitor_stdin=self.remote)

    def dispatch(self, operation, arguments):
        # Never resolve an arbitrary function name from a wire message.
        methods = {"collect": self.collect, "read": self.read, "candidate": self.candidate,
                   "series": self.series, "apply": self.apply, "directory": self.directory, "check": self.check}
        if operation not in methods or not isinstance(arguments, dict):
            raise ValueError("Unsupported merge operation.")
        try:
            return methods[operation](**arguments)
        except CheckNotStarted as error:
            return {"not_started": str(error)}

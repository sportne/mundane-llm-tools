"""Bind ordinary workspace tools to an SSH or command worker at registration time.

Only the user selects the destination. Models see the local definitions
and ordinary tool results. A connection failure stops the batch unless
a read can be retried against the same workspace and pinned revisions.
"""

import sys
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from pathlib import PurePosixPath, PureWindowsPath

from . import execution
from .access import Access
from .config import credential_values
from .diagnostics import redact
from .worker_transport import Channel, Disconnected, archive, configured_channel, ssh_command
from .interaction import NotDispatched, command_result, progress, waiting
from .tools import Tool, tool_map
from .tools.edits import confirm
from .tools.execution import command_approval, unavailable
from .tools.filesystem import chat_definitions
from .tools.preview import PAGE_BYTES, PAGE_LINES
from .tools.review import review_tools
from .tools.snapshot import RETRY
from .workspace import Workspace, WorkspaceError


class WorkspaceTool(Tool):
    def __init__(self, definition, worker):
        self.definition = definition
        self.name = definition.name
        self.description = definition.description
        self.input_model = definition.input_model
        self.writes = definition.writes
        self.worker = worker

    def schema(self):
        return self.definition.schema()

    def validate(self, values):
        return self.definition.validate(values)

    def execute(self, context, args):
        return self.worker.execute(self, asdict(args))


def approve_proposal(name, proposal, approve=None):
    if (not isinstance(proposal, dict) or proposal.keys() != {"name", "original", "proposed"}
            or proposal["name"] != name or not isinstance(proposal["original"], (str, type(None)))
            or not isinstance(proposal["proposed"], str)):
        raise Disconnected("Invalid edit proposal.")
    try:
        return (approve or confirm)(name, proposal["original"], proposal["proposed"])
    except (OSError, ValueError, RuntimeError) as error:
        # The worker is waiting for a decision. End the exchange before any
        # subsequent tool can be mistaken for the answer.
        raise WorkspaceError("Could not confirm the remote edit. File unchanged.") from error


def open_channel(settings, model, credentials):
    timeout = getattr(model, "timeout_seconds", 180)
    if settings.command:
        if settings.host_workspace.resolve(strict=True).parts != settings.host_workspace.parts:
            raise WorkspaceError("Worker host workspace changed. Restart before continuing.")
        return configured_channel(settings, timeout, credentials)
    command = ssh_command(settings, getattr(model, "connect_timeout_seconds", 10))
    return Channel(command, timeout, credentials)


def destination(settings, root, secrets, *, approval=False):
    source = str(settings.host_workspace) if settings.command else settings.host
    values = [source, str(root)]
    host, path = redact(values, secrets)
    if approval and [host, path] != values:
        raise ValueError("Cannot preview this destination without exposing a configured credential.")
    if settings.command:
        return f"Command worker from {host!r} to {path!r}"
    return f"SSH workspace on {host} at {path!r}"


class Worker:
    def __init__(self, settings, model, base, head, *, approve=None, merge_base=False, merge_commands=None,
                 chat=False, approve_command=None, local_mode=None):
        self.approve = approve
        self.approve_command = approve_command
        self.settings = settings
        self.secrets = credential_values(settings.credentials)
        self.model = model
        terminal = sys.stdin.isatty() and sys.stderr.isatty()
        self.request = {"workspace": settings.workspace, "access": settings.access,
                        "interactive": approve is not None or terminal,
                        "base": base, "head": head, "merge_base": merge_base}
        self.merge_commands = merge_commands
        if merge_commands is not None:
            self.request["merge_commands"] = {name: execution.fields(c) for name, c in merge_commands.items()}
        if local_mode:
            self.request["local_mode"] = local_mode
        self.chat = chat and base is None and not local_mode
        if self.chat:
            approval = command_approval(approve_command)
            # Only the worker can resolve the configured grants against its workspace.
            may_rewrite = settings.access.get("write_approval") == "never" and settings.access.get("writable_dirs")
            commands = {name: execution.fields(c) for name, c in settings.commands.get("chat", {}).items()
                        if not unavailable(c, approval) and name not in settings.unavailable_commands
                        and (not c["writes"] or may_rewrite)}
            if commands:
                self.request["chat_commands"] = commands
        self.payload = archive(merge=merge_commands is not None, execution="chat_commands" in self.request)
        self.channel = None
        self.identity = None
        self.uncertain = None
        self.uncertain_id = 0
        self._writer = None
        self.before_write = None

    def close(self, *, failed=False):
        if self.channel:
            channel, self.channel = self.channel, None
            channel.close(failed=failed)

    def destination(self, root, *, approval=False):
        return destination(self.settings, root, self.secrets, approval=approval)

    def start(self, retry=""):
        try:
            for key in ("chat_commands", "merge_commands"):
                for name, command in self.request.get(key, {}).items():
                    preview = [name, command.get("argv")]
                    if redact(preview, self.secrets) != preview:
                        raise ValueError("Cannot send a configured credential to the worker.")
            target = (self.destination(self.settings.workspace) if self.settings.command
                      else redact(self.settings.host, self.secrets))
            with waiting(retry or f"Connecting to {target}", keep=bool(retry)):
                self.channel = open_channel(self.settings, self.model, self.settings.credentials)
                reply = self.channel.exchange(self.request, self.payload)
            return self._ready(reply)
        except OSError as error:
            self.close(failed=True)
            if self.settings.command:
                raise WorkspaceError("Cannot start configured worker. Check worker.command.") from error
            raise WorkspaceError(f"Cannot start SSH: {redact(str(error), self.secrets)}") from error
        except BaseException:
            self.close(failed=True)
            raise

    def _ready(self, reply):
        if "error" in reply:
            reason = redact(str(reply["error"]), self.secrets)
            raise WorkspaceError(f"Remote workspace failed: {reason!r}")
        ready = reply.get("ready")
        if not isinstance(ready, dict):
            raise Disconnected("Invalid worker startup reply.")
        try:
            # Reconnect using the resolved IDs, even if branch names moved.
            identity = {k: ready[k] for k in ("workspace", "windows", "readable", "writable",
                                              "tools", "base", "head")}
            local_mode = self.request.get("local_mode", "")
            if ready.get("local_mode", "") != local_mode:
                raise ValueError
            if local_mode:
                identity["snapshot_base"] = ready["snapshot_base"]
            workspace = self.workspace(ready)
            for key in ("chat_commands", "merge_commands"):
                expected = self.request.get(key, {})
                if key == "chat_commands" and not workspace.access.allows_command_rewrites:
                    expected = {n: c for n, c in expected.items() if not c["writes"]}
                if ready.get(key, {}) != expected:
                    raise WorkspaceError("Unexpected worker command definitions. Restart before continuing.")
                identity[key] = ready.get(key, {})
            if self.identity is not None and identity != self.identity:
                raise WorkspaceError(RETRY if local_mode else "Remote workspace changed. Restart before continuing.")
            version = ready["python"]
            if not isinstance(version, list) or len(version) != 3 or any(type(n) is not int for n in version):
                raise ValueError
            self.python_version = ".".join(map(str, version))
            if self.request["base"] is not None:
                self.request.update(base=ready["base"], head=ready["head"], merge_base=False)
            self.identity = identity
            return workspace
        except (KeyError, TypeError, ValueError) as error:
            raise Disconnected("Invalid workspace description from worker.") from error

    def workspace(self, ready):
        # These paths are for session compatibility and prompt text only.
        path = PureWindowsPath if ready["windows"] else PurePosixPath
        root = path(ready["workspace"])
        access = Access(root, tuple(root / p for p in ready["readable"]),
                        tuple(root / p for p in ready["writable"]), self.settings.config,
                        write_approval=self.settings.access.get("write_approval", "always"),
                        history_days=self.settings.history_days, worker_identity=self.settings.host,
                        remote_grant_misses=ready.get("grant_misses", {}))
        local_mode = self.request.get("local_mode", "")
        if self.request["base"] is None and not local_mode:
            definitions = tool_map(chat_definitions())
        else:
            definitions = review_tools(local=bool(local_mode))
        tools = []
        for name in ready["tools"]:
            definition = definitions[name]
            if definition.writes and (
                    not access.writable or access.write_approval == "disabled"
                    or (access.write_approval == "always" and not self.request["interactive"])):
                raise WorkspaceError("Unexpected write tool in workspace response.")
            tools.append(WorkspaceTool(definition, self))
        return Workspace(access, tool_map(tools), None, ready["guidance"], ready["base"],
                         ready["head"], ready["changed"], remote=self, local_mode=local_mode,
                         snapshot_base=ready.get("snapshot_base", ""))

    def ensure_channel(self, retry=""):
        # Recover an idle disconnect before dispatching any operation.
        if self.channel and self.channel.process.poll() is not None:
            self.close()
        if self.channel is None:
            self.start(retry)
        return self.channel

    def preview(self, path, start):
        for attempt in range(self.model.retries + 1):
            try:
                reply = self.ensure_channel().exchange({"preview": path, "start": start})
                break
            except Disconnected:
                self.close(failed=True)
                if attempt == self.model.retries:
                    raise
        if isinstance(reply.get("error"), str):
            raise ValueError(reply["error"])
        result = reply.get("result")
        if (not isinstance(result, dict) or result.keys() - {"text", "clipped", "next", "hunk"}
                or not isinstance(result.get("text"), str) or len(result["text"].encode()) > PAGE_BYTES
                or result["text"].count("\n") >= PAGE_LINES or type(result.get("clipped", False)) is not bool):
            raise Disconnected("Invalid patch preview reply.")
        if "next" in result and (type(result["next"]) is not int or not start < result["next"] <= start + PAGE_LINES):
            raise Disconnected("Invalid patch continuation.")
        if "hunk" in result:
            hunk = result["hunk"]
            if (not isinstance(hunk, dict) or hunk.keys() != {"base", "head"}
                    or any(type(n) is not int or n < 0 for n in hunk.values())):
                raise Disconnected("Invalid patch line numbers.")
        return result

    def check_git(self):
        reply = self.ensure_channel().exchange({"check_git": True})
        if isinstance(reply.get("error"), str):
            raise ValueError(reply["error"])
        if reply.get("result") is not True:
            raise Disconnected("Invalid Git check reply.")

    def uncertain_write(self, name):
        self.uncertain_id += 1
        self.uncertain = name
        self._writer = self.channel

    @contextmanager
    def verifying(self, name):
        # A read begun while a previous save is still in flight can return
        # stale bytes even if that save finishes before the read returns.
        if name is None or name != self.uncertain:
            yield
            return
        self._writer.require_settled(name)
        yield
        self.uncertain = self._writer = None

    def run_command(self, name):
        """One dispatch, authorized on the controller, with whole-workspace effects."""
        self.require_known()
        channel = self.ensure_channel()
        command = self.identity["chat_commands"].get(name)
        if not command:
            raise ValueError("Worker command unavailable.")
        timeout = channel.timeout
        dispatched = False
        try:
            # Clear the live footer before reporting an outcome. A stop while
            # entering the wait has not yet reached the worker.
            with waiting(f"Running {name}"):
                channel.timeout = max(timeout, command["timeout_seconds"] + 10)
                dispatched = True
                reply = channel.exchange({"chat_command": name})
            if isinstance(reply.get("error"), str):
                raise ValueError(redact(reply["error"], self.secrets))
            try:
                result = execution.validate_result(reply.get("result"))
            except ValueError as error:
                raise Disconnected("Invalid command result.") from error
            if result["status"] in ("timeout", "cancelled"):
                dispatched = False
                self.close(failed=True)
                if result["status"] == "cancelled":
                    raise WorkspaceError(f"{name} cancelled. Inspect the workspace before retrying.")
            return result
        except NotDispatched:
            if channel.interrupted:
                self.close(failed=True)
            raise
        except (Disconnected, OSError, KeyboardInterrupt) as error:
            if not dispatched:
                raise
            warning = f"Command outcome unknown for {name}. Inspect the workspace before retrying."
            self._end_command(warning, interrupted=isinstance(error, KeyboardInterrupt))
            if isinstance(error, KeyboardInterrupt):
                raise
            raise WorkspaceError(f"{error} {warning}") from error
        finally:
            channel.timeout = timeout

    def _end_command(self, warning, *, interrupted=False):
        # Stop can replace the browser's turn error during cleanup. On the
        # terminal a normal exception already prints the warning.
        report = self.approve_command is not None or interrupted
        try:
            if report:
                command_result(warning, "unknown")
        finally:
            try:
                self.close(failed=True)
            except KeyboardInterrupt:
                if not report:
                    command_result(warning, "unknown")
                raise

    def require_known(self):
        if self.uncertain is not None:
            raise WorkspaceError(f"Verify the uncertain write with read_file on {self.uncertain!r} first.")
        if self.before_write:
            self.before_write()

    def execute(self, tool, arguments):
        if tool.writes:
            self.require_known()
        with self.verifying(arguments["path"] if tool.name == "read_file" else None):
            return self._execute(tool, arguments)

    def _execute(self, tool, arguments):
        retry = ""
        for attempt in range(self.model.retries + 1):
            may_have_written = False
            try:
                self.ensure_channel(retry)
                # Redirected output already has the agent's tool activity line.
                with waiting(f"Waiting for remote {tool.name}") if self.approve or sys.stderr.isatty() else nullcontext():
                    may_have_written = tool.writes and self.settings.access.get("write_approval") == "never"
                    reply = self.channel.exchange({"tool": tool.name, "arguments": arguments})
                if "proposal" in reply:
                    if not tool.writes or not self.request["interactive"] or may_have_written:
                        raise Disconnected("Unexpected edit proposal.")
                    approved = approve_proposal(arguments["path"], reply["proposal"], self.approve)
                    with waiting("Saving remote file" if approved else "Declining remote edit"):
                        may_have_written = approved
                        reply = self.channel.exchange({"approved": approved})
                if isinstance(reply.get("error"), str):
                    raise ValueError(reply["error"])
                if not isinstance(reply.get("result"), str):
                    raise Disconnected("Invalid worker tool reply.")
                return reply["result"]
            except (WorkspaceError, OSError, KeyboardInterrupt) as error:
                if isinstance(error, NotDispatched):
                    may_have_written = False
                if may_have_written:
                    self.uncertain_write(arguments["path"])
                self.close(failed=True)
                if may_have_written:
                    warning = f"Write outcome unknown for {self.uncertain!r}. Verify the file before editing."
                    if isinstance(error, Disconnected):
                        raise WorkspaceError(f"{error} {warning}") from error
                    progress(warning)
                if not isinstance(error, Disconnected) or tool.writes or attempt == self.model.retries:
                    raise
                retry = f"{error} Retrying {tool.name} ({attempt + 1}/{self.model.retries})"


@contextmanager
def connect(settings, model, base=None, head=None, *, merge_base=False, chat=False, local_mode=None):
    worker = Worker(settings, model, base, head, merge_base=merge_base, chat=chat, local_mode=local_mode)
    try:
        workspace = worker.start()
        progress(worker.destination(workspace.access.workspace))
        yield workspace
    finally:
        worker.close()

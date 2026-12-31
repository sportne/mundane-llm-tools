"""Bind ordinary workspace tools to an SSH worker at registration time.

Only the user selects the destination. Models see the local definitions
and ordinary tool results. A connection failure stops the batch unless
a read can be retried against the same workspace and pinned revisions.
"""

import sys
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from pathlib import PurePosixPath, PureWindowsPath

from .access import Access
from .diagnostics import redact
from .ssh_transport import Channel, Disconnected, archive, ssh_command
from .interaction import NotDispatched, progress, waiting
from .tools import Tool, tool_map
from .tools.edits import confirm
from .tools.filesystem import chat_definitions
from .tools.review import review_tools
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


class Worker:
    def __init__(self, settings, model, base, head, *, approve=None, merge_base=False, merge_commands=None):
        self.approve = approve
        self.settings = settings
        self.model = model
        self.payload = archive(merge=merge_commands is not None)
        self.command = ssh_command(settings, model.connect_timeout_seconds)
        self.request = {"workspace": settings.workspace, "access": settings.access,
                        "interactive": approve is not None or (sys.stdin.isatty() and sys.stderr.isatty()),
                        "base": base, "head": head, "merge_base": merge_base}
        if merge_commands is not None:
            self.request["merge_commands"] = merge_commands
        self.channel = None
        self.identity = None
        self.uncertain = None

    def close(self):
        if self.channel:
            channel, self.channel = self.channel, None
            channel.close()

    def start(self, retry="", *, secrets=()):
        try:
            with waiting(retry or f"Connecting to {redact(self.settings.host, secrets)}", keep=bool(retry)):
                self.channel = Channel(self.command, self.model.timeout_seconds, self.settings.credentials)
                reply = self.channel.exchange(self.request, self.payload)
        except OSError as error:
            raise WorkspaceError(f"Cannot start SSH: {error}") from error
        if "error" in reply:
            reason = redact(str(reply["error"]), secrets)
            raise WorkspaceError(f"Remote workspace failed: {reason!r}")
        ready = reply.get("ready")
        if not isinstance(ready, dict):
            raise Disconnected("Invalid SSH worker startup reply.")
        try:
            # Reconnect using the resolved IDs, even if branch names moved.
            identity = {k: ready[k] for k in ("workspace", "windows", "readable", "writable",
                                              "tools", "base", "head")}
            if self.identity is not None and identity != self.identity:
                raise WorkspaceError("Remote workspace changed. Restart before continuing.")
            workspace = self.workspace(ready)
            version = ready["python"]
            if not isinstance(version, list) or len(version) != 3 or any(type(n) is not int for n in version):
                raise ValueError
            self.python_version = ".".join(map(str, version))
            if self.request["base"] is not None:
                self.request.update(base=ready["base"], head=ready["head"], merge_base=False)
            self.identity = identity
            return workspace
        except (KeyError, TypeError, ValueError) as error:
            raise Disconnected("Invalid SSH workspace description.") from error

    def workspace(self, ready):
        # These paths are for session compatibility and prompt text only.
        path = PureWindowsPath if ready["windows"] else PurePosixPath
        root = path(ready["workspace"])
        access = Access(root, tuple(root / p for p in ready["readable"]),
                        tuple(root / p for p in ready["writable"]), self.settings.config,
                        write_approval=self.settings.access.get("write_approval", "always"),
                        history_days=self.settings.history_days, ssh_host=self.settings.host)
        if self.request["base"] is None:
            definitions = tool_map(chat_definitions())
        else:
            definitions = review_tools()
        tools = []
        for name in ready["tools"]:
            definition = definitions[name]
            if definition.writes and (not access.writable or access.write_approval == "disabled"
                                      or (access.write_approval == "always" and not self.request["interactive"])):
                raise WorkspaceError("Unexpected write tool in workspace response.")
            tools.append(WorkspaceTool(definition, self))
        return Workspace(access, tool_map(tools), None, ready["guidance"], ready["base"],
                         ready["head"], ready["changed"], remote=self)

    def execute(self, tool, arguments):
        if tool.writes and self.uncertain is not None:
            raise WorkspaceError(f"Verify the uncertain write with read_file on {self.uncertain!r} first.")
        retry = ""
        for attempt in range(self.model.retries + 1):
            may_have_written = False
            try:
                # An idle disconnect is safe to recover before sending any request.
                if self.channel and self.channel.process.poll() is not None:
                    self.close()
                if self.channel is None:
                    self.start(retry)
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
                    raise Disconnected("Invalid SSH tool reply.")
                if tool.name == "read_file" and arguments["path"] == self.uncertain:
                    self.uncertain = None
                return reply["result"]
            except (WorkspaceError, OSError, KeyboardInterrupt) as error:
                if isinstance(error, NotDispatched):
                    may_have_written = False
                if may_have_written:
                    self.uncertain = arguments["path"]
                self.close()
                if may_have_written:
                    warning = f"Write outcome unknown for {self.uncertain!r}. Verify the file before editing."
                    if isinstance(error, Disconnected):
                        raise WorkspaceError(f"{error} {warning}") from error
                    progress(warning)
                if not isinstance(error, Disconnected) or tool.writes or attempt == self.model.retries:
                    raise
                retry = f"{error} Retrying {tool.name} ({attempt + 1}/{self.model.retries})"


@contextmanager
def connect(settings, model, base=None, head=None, *, merge_base=False, secrets=()):
    worker = Worker(settings, model, base, head, merge_base=merge_base)
    try:
        workspace = worker.start(secrets=secrets)
        root = redact(str(workspace.access.workspace), secrets)
        progress(f"SSH workspace on {redact(settings.host, secrets)} at {root!r}")
        yield workspace
    finally:
        worker.close()

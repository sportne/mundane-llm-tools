"""Client side of one port workspace over Mundane's SSH channel."""

from dataclasses import replace
from pathlib import PurePosixPath, PureWindowsPath

from .. import ssh
from ..access import Access
from ..tools import tool_map
from ..workspace import Workspace, WorkspaceError
from . import runner, tools


class RemoteHost:
    def __init__(self, settings, commands, model, credentials):
        self.settings = settings
        self.commands = runner.commands(commands)
        self.credentials = (*settings.credentials, *credentials)
        self.command_line = ssh.ssh_command(settings, getattr(model, "connect_timeout_seconds", 10))
        self.timeout = getattr(model, "timeout_seconds", 180)
        self.channel = self.identity = self.scope = None
        self.current = "planning"

    def __enter__(self):
        try:
            self._start()
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *exc):
        self.close()

    def reconnect(self):
        """Reopen between migrations. Each record will revalidate its own scope."""
        self.close()
        self.scope = None
        self.__enter__()

    def close(self):
        if self.channel is not None:
            channel, self.channel = self.channel, None
            channel.close()

    def _start(self):
        self.channel = ssh.Channel(self.command_line, self.timeout, self.credentials)
        header = {"mode": "port", "workspace": self.settings.workspace,
                  "access": self.settings.access, "interactive": False, "commands": self.commands}
        reply = self.channel.exchange(header, ssh.archive(port=True))
        if "error" in reply:
            raise WorkspaceError(f"Remote port setup failed: {reply['error']!r}")
        ready = reply.get("ready")
        if not isinstance(ready, dict) or ready.get("commands") != self.commands:
            raise WorkspaceError("Invalid remote command definitions.")
        if self.identity is not None and self.identity != ready:
            raise WorkspaceError("Remote workspace or permissions changed. Restart before continuing.")
        self.identity = ready
        self.path = PureWindowsPath if ready["windows"] else PurePosixPath
        root = self.path(ready["workspace"])
        self.access = Access(root, tuple(root / p for p in ready["readable"]),
                             tuple(root / p for p in ready["writable"]), self.settings.config,
                             write_approval=ready["write_approval"],
                             ssh_host=self.settings.host)
        if self.scope is not None:
            result = self._send("prepare", source=self.scope["source"], target=self.scope["target"])
            if result != self.scope or self._send("stage", name=self.current) != self.scope["tools"]:
                raise WorkspaceError("Remote project scope changed. Restart before continuing.")

    def _exchange(self, op, **arguments):
        # An idle disconnect is safe to recover before sending an operation.
        # Once submitted, leave reconciliation to the durable migration record.
        if self.channel is None:
            raise WorkspaceError("SSH connection lost. Resume the migration.")
        try:
            if self.channel.process.poll() is not None:
                self.close()
                try:
                    self._start()
                except ValueError as error:
                    raise WorkspaceError("Could not restore remote project scope.") from error
            return self._send(op, **arguments)
        except (WorkspaceError, KeyboardInterrupt):
            self.close()
            raise
        except OSError as error:
            self.close()
            raise WorkspaceError("SSH connection failed. Verify the operation before resuming.") from error

    def _send(self, op, **arguments):
        timeout = self.timeout
        if op == "command" and arguments["name"] in self.commands:
            timeout = max(timeout, self.commands[arguments["name"]]["timeout_seconds"] + 10)
        self.channel.timeout = timeout
        reply = self.channel.exchange({"op": op, **arguments})
        if "error" in reply:
            raise ValueError(reply["error"])
        if "result" not in reply:
            raise WorkspaceError(reply.get("uncertain", "Invalid port reply."))
        return reply["result"]

    def prepare(self, source, target):
        scope = self._exchange("prepare", source=str(source), target=str(target))
        self.scope = scope
        self.current = "planning"
        self.source, self.target = self.path(scope["source"]), self.path(scope["target"])
        root = self.access.workspace
        access = replace(self.access, readable=tuple(root / p for p in scope["readable"]),
                         writable=tuple(root / p for p in scope["writable"]))
        definitions = tools.read_tools(self.current)
        if scope["tools"] != list(definitions):
            raise WorkspaceError("Inconsistent remote tool list.")
        proxies = tool_map(ssh.WorkspaceTool(t, self) for t in definitions.values())
        self.workspace = Workspace(access, proxies, access)
        return self.source, self.target, self.workspace

    def stage(self, name):
        definitions = tools.read_tools(name)
        if self._exchange("stage", name=name) != list(definitions):
            raise WorkspaceError("Inconsistent remote tool list.")
        self.current = name

    def execute(self, tool, arguments):
        return self._exchange("tool", name=tool.name, arguments=arguments)

    def read(self, path):
        return self._exchange("read", path=path)

    def log(self, path):
        return self._exchange("log", path=path)

    def apply(self, path, original, proposed):
        return self._exchange("apply", path=path, original=original, proposed=proposed)

    def command(self, name):
        return self._exchange("command", name=name)

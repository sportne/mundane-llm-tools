"""Client side of one port workspace over a worker channel."""

from dataclasses import replace
from pathlib import PurePosixPath, PureWindowsPath

from .. import execution, remote_worker
from ..access import Access
from ..config import credential_values
from ..diagnostics import redact
from ..interaction import NotDispatched, notice
from ..tools import tool_map
from ..workspace import Workspace, WorkspaceError
from . import store, tools
from .host import FINGERPRINT_BATCH, fingerprint


class RemoteHost:
    def __init__(self, settings, model, *, baseline=()):
        self.settings = settings
        self.commands = settings.commands.get("port", {})
        self.baseline = tuple(baseline)
        self.display_host = settings.display_host
        self.credentials = settings.credentials
        self.model = model
        self.timeout = getattr(model, "timeout_seconds", 180)
        self.channel = self.identity = self.scope = None
        self._writer = None
        self.current = "planning"

    def __enter__(self):
        try:
            self._start()
            return self
        except BaseException:
            self.close(failed=True)
            raise

    def __exit__(self, *exc):
        self.close()

    def reconnect(self):
        """Reopen between migrations. Each record will revalidate its own scope."""
        self.close()
        self.scope = None
        self.__enter__()

    def close(self, *, failed=False):
        if self.channel is not None:
            channel, self.channel = self.channel, None
            try:
                channel.close(failed=failed)
            finally:
                # The CLI can exit here, losing the live channel on the next resume.
                if self._writer and self._writer[0] is channel:
                    try:
                        self.require_settled()
                    except WorkspaceError as error:
                        notice(str(error))

    def require_settled(self):
        """A replacement worker shares the files but cannot stop an older save."""
        if self._writer:
            channel, path = self._writer
            channel.require_settled(path, port=True)
            self._writer = None

    def _start(self):
        self.channel = remote_worker.open_channel(self.settings, self.model, self.credentials)
        commands = {name: execution.fields(cmd) for name, cmd in self.commands.items()}
        header = {"mode": "port", "workspace": self.settings.workspace,
                  "access": self.settings.access, "interactive": False,
                  "commands": commands, "baseline": list(self.baseline)}
        reply = self.channel.exchange(header, remote_worker.archive(port=True))
        if "error" in reply:
            reason = redact(str(reply["error"]), credential_values(self.credentials))
            raise WorkspaceError(f"Remote port setup failed: {reason!r}")
        ready = reply.get("ready")
        if (not isinstance(ready, dict) or ready.get("commands") != commands
                or ready.get("baseline") != list(self.baseline)):
            raise WorkspaceError("Invalid remote command definitions.")
        identity = {k: v for k, v in ready.items() if k != "grant_misses"}
        if self.identity is not None and self.identity != identity:
            raise WorkspaceError("Remote workspace or permissions changed. Restart before continuing.")
        self.identity = identity
        self.path = PureWindowsPath if ready["windows"] else PurePosixPath
        root = self.path(ready["workspace"])
        self.access = Access(root, tuple(root / p for p in ready["readable"]),
                             tuple(root / p for p in ready["writable"]), self.settings.config,
                             write_approval=ready["write_approval"],
                             worker_identity=self.settings.host, remote_grant_misses=ready.get("grant_misses", {}))
        if self.scope is not None:
            result = self._send("prepare", source=self.scope["source"], target=self.scope["target"])
            if result != self.scope or self._send("stage", name=self.current) != self.scope["tools"]:
                raise WorkspaceError("Remote project scope changed. Restart before continuing.")

    def _exchange(self, op, **arguments):
        # An idle disconnect is safe to recover before sending an operation.
        # Once submitted, leave reconciliation to the durable migration record.
        sending = False
        try:
            if self.channel is None:
                raise WorkspaceError("Worker connection lost. Resume the migration.")
            if self.channel.process.poll() is not None:
                self.close()
                try:
                    self._start()
                except ValueError as error:
                    raise WorkspaceError("Could not restore remote project scope.") from error
            sending = True
            return self._send(op, **arguments)
        except (WorkspaceError, OSError, KeyboardInterrupt) as error:
            self.close(failed=True)
            if op == "command" and not sending:
                if isinstance(error, KeyboardInterrupt):
                    raise NotDispatched from error
                raise store.CommandNotSent(f"Command not sent. {error}") from error
            if isinstance(error, OSError):
                raise WorkspaceError("Worker connection failed. Verify the operation before resuming.") from error
            raise

    def _send(self, op, **arguments):
        timeout = self.timeout
        if op == "command" and arguments["name"] in self.commands:
            timeout = max(timeout, self.commands[arguments["name"]]["timeout_seconds"] + 10)
        self.channel.timeout = timeout
        try:
            reply = self.channel.exchange({"op": op, **arguments})
        except NotDispatched:
            raise
        except (WorkspaceError, OSError, KeyboardInterrupt):
            if op == "apply" and self.channel.interrupted:
                self._writer = self.channel, arguments["path"]
            raise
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
        access = replace(self.access, credentials=self.credentials,
                         readable=tuple(root / p for p in scope["readable"]),
                         writable=tuple(root / p for p in scope["writable"]))
        definitions = tools.read_tools(self.current)
        if scope["tools"] != list(definitions):
            raise WorkspaceError("Inconsistent remote tool list.")
        proxies = tool_map(remote_worker.WorkspaceTool(t, self) for t in definitions.values())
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
        # Recovery must start its comparison after the previous write finishes.
        if self._writer and self.path(path) == self.path(self._writer[1]):
            self.require_settled()
        return self._exchange("read", path=path)

    def observations(self, paths, saved):
        """Fetch full text only for new or changed files. Never cache worker state."""
        for start in range(0, len(paths), FINGERPRINT_BATCH):
            batch = paths[start:start + FINGERPRINT_BATCH]
            known = [path for path in batch if path in saved]
            if self._writer and self.path(self._writer[1]) in map(self.path, known):
                self.require_settled()
            digests = self._exchange("fingerprints", paths=known) if known else []
            if not isinstance(digests, list) or len(digests) != len(known):
                raise WorkspaceError("Invalid Port file fingerprints.")
            current = dict(zip(known, digests))
            for path in batch:
                if path not in current or current[path] != fingerprint(saved[path]):
                    yield path, self.read(path)

    def log(self, path):
        return self._exchange("log", path=path)

    def apply(self, path, original, proposed):
        self.require_settled()
        return self._exchange("apply", path=path, original=original, proposed=proposed)

    def command(self, name):
        self.require_settled()
        command = self.commands.get(name)
        if (not command or command["permission"] not in ("allow", "ask")
                or self.identity["commands"].get(name) != execution.fields(command)):
            raise ValueError("Unknown or changed Port command.")
        return self._exchange("command", name=name)

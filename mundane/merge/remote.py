"""Run workspace operations on the same SSH channel as scoped reader tools."""

from contextlib import contextmanager
from dataclasses import replace

from ..interaction import NotDispatched, progress, waiting
from ..ssh import Worker
from ..ssh_transport import Disconnected
from ..workspace import WorkspaceError
from .host import CheckNotStarted, checks


@contextmanager
def connect(settings, model, commands):
    worker = Worker(settings, model, None, None, merge_commands=checks(commands))
    try:
        workspace = worker.start()
        progress(f"SSH workspace on {settings.host} at {str(workspace.access.workspace)!r}")
        yield RemoteFiles(worker, workspace)
    finally:
        worker.close()


class RemoteFiles:
    def __init__(self, worker, workspace):
        self.worker = worker
        self.access = replace(workspace.access, approve=worker.approve)
        self.readers = {k: v for k, v in workspace.tools.items() if not v.writes}
        self.commands = worker.request["merge_commands"]
        self.credentials = worker.settings.credentials

    def tools(self):
        return self.readers

    @contextmanager
    def _channel(self, operation, minimum_timeout=0):
        worker = self.worker
        try:
            if worker.channel and worker.channel.process.poll() is not None:
                worker.close()
            if not worker.channel:
                worker.start()
            channel = worker.channel
            timeout = channel.timeout
            try:
                channel.timeout = max(timeout, minimum_timeout)
                with waiting(f"Remote merge {operation}"):
                    yield channel
            finally:
                channel.timeout = timeout
        except (WorkspaceError, KeyboardInterrupt, OSError):
            worker.close()
            raise

    def _read(self, operation, **values):
        retries = self.worker.model.retries
        for attempt in range(retries + 1):
            try:
                # A collection can inspect 32 commits and hundreds of blobs.
                with self._channel(operation, 300 if operation == "collect" else 0) as channel:
                    return _result(channel.exchange(dict(merge=operation, arguments=values)))
            except Disconnected as error:
                # A timed-out traversal may still be running.
                if attempt == retries or (operation == "collect" and "timed out" in str(error)):
                    raise
                progress(f"Retrying remote merge {operation} ({attempt + 1}/{retries}).")

    def _require_known(self, error):
        if self.worker.uncertain is not None:
            raise error(f"Verify the uncertain write to {self.worker.uncertain!r} before continuing.")

    def collect(self, options):
        return self._read("collect", options=options)

    def read(self, name, *, recovering=False, **options):
        if options.get("writing"):
            self._require_known(WorkspaceError)
        result = self._read("read", name=name, **options)
        if result is not None and not isinstance(result, str):
            raise WorkspaceError("Invalid remote file content.")
        if recovering and self.worker.uncertain == name:
            self.worker.uncertain = None
        return result

    def series(self, snapshots):
        if snapshots:
            self._read("series", snapshots=snapshots)

    def candidate(self, item, original):
        keys = ("kind", "edits", "before", "after", "create")
        source = {k: item[k] for k in keys if k in item}
        return self._read("candidate", item=source, original=original)

    def apply(self, name, original, proposed, donors, guard, snapshots):
        self._require_known(WorkspaceError)
        expected = dict(name=name, original=original, proposed=proposed)
        values = dict(expected, donors=donors, guard=guard, snapshots=snapshots)
        with self._channel("apply") as channel:
            reply = channel.exchange(dict(merge="apply", arguments=values))
            if "proposal" not in reply:
                _result(reply)  # Propagate host validation errors.
                raise Disconnected("Missing SSH save proposal.")
            if reply["proposal"] != expected or not self.worker.request["interactive"]:
                raise WorkspaceError("Remote proposal differs from the approved edit.")
            # Only the second exchange authorizes a write. Never replay it.
            try:
                result = _result(channel.exchange({"approved": True}))
                if not isinstance(result, str):
                    raise Disconnected("Missing SSH save confirmation.")
                return result
            except NotDispatched:
                raise
            except (WorkspaceError, KeyboardInterrupt, OSError) as error:
                self.worker.uncertain = name
                _unknown(error, "Remote save outcome unknown. Reopen the plan to verify the file.")

    def directory(self, directory):
        # This lookup precedes the check approval prompt.
        self._require_known(CheckNotStarted)
        return self._read("directory", directory=directory)

    def check(self, name, directory, expected):
        self._require_known(CheckNotStarted)
        if name not in self.commands or self.commands[name]["writes"]:
            raise CheckNotStarted("Choose a configured non-writing check.")
        values = dict(name=name, directory=directory, expected=expected)
        dispatched = False
        try:
            with self._channel("check", self.commands[name]["timeout_seconds"] + 10) as channel:
                dispatched = True
                result = _result(channel.exchange(dict(merge="check", arguments=values)))
                if isinstance(result, dict) and isinstance(result.get("not_started"), str):
                    raise CheckNotStarted(result["not_started"])
                if not isinstance(result, dict) or "status" not in result:
                    raise Disconnected("Missing SSH check result.")
                return result
        except NotDispatched:
            raise
        except (WorkspaceError, KeyboardInterrupt, OSError) as error:
            if dispatched:
                _unknown(error, "Remote check outcome unknown. Inspect the project before retrying.")
            if isinstance(error, KeyboardInterrupt):
                raise NotDispatched from error
            raise CheckNotStarted(str(error)) from error


def _result(reply):
    if isinstance(reply.get("error"), str):
        raise ValueError(reply["error"])
    if "result" not in reply:
        raise Disconnected("Invalid SSH merge reply.")
    return reply["result"]


def _unknown(error, message):
    if isinstance(error, KeyboardInterrupt):
        progress(message)
        raise error
    raise WorkspaceError(message) from error

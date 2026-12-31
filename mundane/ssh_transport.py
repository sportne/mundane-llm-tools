"""Ship the workspace code over a single system SSH connection.

The only remote command is a fixed Python launcher. All settings and
requests travel through pipes. One exchange at a time runs on a helper
thread so blocked pipe I/O remains cancellable on Windows and Linux.
"""

import base64
import io
import json
import os
import subprocess
import threading
import time
import zipfile
from concurrent.futures import Future
from contextlib import suppress
from contextvars import copy_context
from pathlib import Path

from .interaction import Cancelled, NotDispatched, check_cancelled, progress
from .tools import ARGUMENTS
from .workspace import WorkspaceError


MODULES = (
    "__init__", "access", "terminal", "interaction", "workspace", "worker",
    "tools/__init__", "tools/edits", "tools/filesystem", "tools/git", "tools/review",
)

# Encode only this constant to avoid shell-specific multiline quoting.
LAUNCHER = """
import json, runpy, sys, tempfile
from pathlib import Path

def fail(reason):
    print(json.dumps({'error': reason}))
    sys.exit(0)

stream = sys.stdin.buffer
header = json.loads(stream.readline())
size = header.pop('size')
if not 0 < size <= 4000000:
    sys.exit('Invalid worker size.')
payload = stream.read(size)
if len(payload) != size:
    sys.exit('Incomplete worker transfer.')
if sys.version_info < (3, 11):
    fail('Mundane requires Python 3.11 or later.')
root = Path(header['workspace'])
if not root.is_absolute():
    fail(f'Use an absolute remote path for ssh.workspace or --workspace: {root}')
try:
    root = root.resolve(strict=True)
except (OSError, RuntimeError, ValueError):
    fail(f'ssh.workspace or --workspace requires an existing directory: {root}')
if Path(tempfile.gettempdir()).resolve().is_relative_to(root):
    fail('The worker needs a temporary directory outside the workspace.')
with tempfile.TemporaryDirectory(prefix='mundane-worker-') as folder:
    archive = Path(folder).resolve() / 'worker.pyz'
    archive.write_bytes(payload)
    runpy.run_path(str(archive), init_globals={'request': header}, run_name='__main__')
"""


def archive(*, port=False, merge=False):
    data = io.BytesIO()
    package = Path(__file__).parent
    modules = MODULES
    if port:
        modules += ("port/__init__", "port/tools", "port/host", "port/runner")
    if merge:
        modules += ("merge/__init__", "merge/host", "merge/sources", "merge/patches",
                    "merge/proposals", "merge/git_sources", "merge/simulation")
        if not port:
            modules += ("port/__init__", "port/runner")
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("__main__.py", "from mundane.worker import main\nmain(request)\n")
        for name in modules:
            bundle.write(package / (name + ".py"), "mundane/" + name + ".py")
    return data.getvalue()


def ssh_command(settings, timeout):
    # Avoid implicit current-directory executable lookup on Windows.
    name = "ssh.exe" if os.name == "nt" else "ssh"
    for entry in os.get_exec_path():
        path = Path(entry) / name
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            break
    else:
        raise WorkspaceError("Install the system SSH client on PATH.")
    encoded = base64.b64encode(LAUNCHER.encode()).decode("ascii")
    code = f"import base64;exec(base64.b64decode('{encoded}'))"
    command = f'{settings.python} -I -u -c "{code}"'
    return [str(path), "-T", "-a", "-x", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes",
            "-o", f"ConnectTimeout={timeout}", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3", "--", settings.host, command]


def encode(message):
    return json.dumps(message).encode("ascii") + b"\n"


class Disconnected(WorkspaceError):
    """The connection failed before a complete reply arrived."""


class Channel:
    def __init__(self, command, timeout, credentials=()):
        self.timeout = timeout
        # Even an SSH alias using SendEnv must not forward configured keys.
        env = os.environ.copy()
        for name in credentials:
            env.pop(name.upper() if os.name == "nt" else name, None)
        check_cancelled()
        # Ctrl+C while waiting for the model must not kill an idle SSH
        # connection. During an exchange the controller stops SSH explicitly.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, shell=False, env=env, creationflags=flags)
        try:
            self.interrupted = False
            self.diagnostic = ""
            self.errors = threading.Thread(target=self.read_errors, daemon=True)
            self.errors.start()
        except BaseException:
            # The caller has no channel to close if setup is interrupted.
            with self.process:
                self.process.kill()
            raise

    def read_errors(self):
        # Drain SSH output independently so it cannot block a reply or overwrite
        # the terminal prompt. Keep just one short diagnostic for startup errors.
        with self.process.stderr as stream:
            while line := stream.readline(4096):
                detail = line.decode("utf-8", "replace").strip()
                if detail:
                    self.diagnostic = "".join(c for c in detail if c.isprintable())[:240]

    def connection_error(self, starting):
        self.errors.join(timeout=0.25)
        detail = self.diagnostic.lower()
        if "timed out" in detail or detail.startswith("timeout, server "):
            return Disconnected("SSH connection timed out.")
        if starting:
            reason = self.diagnostic or "The worker stopped before replying."
            return Disconnected(f"Could not start SSH worker: {reason}")
        return Disconnected("SSH connection lost.")

    def exchange(self, message, payload=None):
        data = encode(message) if payload is None else encode(dict(message, size=len(payload))) + payload
        pending = Future()

        def transfer():
            try:
                check_cancelled()
            except Cancelled:
                pending.cancel()
                return
            # A simultaneous stop can cancel the future until this point.
            if not pending.set_running_or_notify_cancel():
                return
            try:
                self.process.stdin.write(data)
                self.process.stdin.flush()
                # Allow two 4 MB files in an approval, including JSON escaping.
                line = self.process.stdout.readline(64_000_000)
                if not line.endswith(b"\n"):
                    raise EOFError
                reply = ARGUMENTS.decode(line.decode("utf-8"))
                if not isinstance(reply, dict) or len(reply) != 1:
                    raise ValueError("Invalid worker reply.")
                pending.set_result(reply)
            except (OSError, EOFError):
                pending.set_exception(self.connection_error(payload is not None))
            except (ValueError, RecursionError):
                pending.set_exception(Disconnected("Invalid SSH worker reply."))
            except BaseException as error:
                pending.set_exception(error)

        # The helper must see the caller's stop event even if Pause arrives
        # after start() but before the helper gets scheduled.
        thread = threading.Thread(target=copy_context().run, args=(transfer,), daemon=True)
        check_cancelled(NotDispatched)
        try:
            thread.start()
            deadline = time.monotonic() + self.timeout
            while thread.is_alive():
                check_cancelled()
                thread.join(0.05)
                if time.monotonic() >= deadline:
                    raise Disconnected("SSH worker reply timed out.")
            if pending.cancelled():
                raise NotDispatched
            return pending.result()
        except BaseException as error:
            # Kill SSH before closing a buffered pipe held by the I/O thread.
            self.interrupted = True
            self.process.kill()
            if isinstance(error, Cancelled) and pending.cancel():
                raise NotDispatched from None
            raise

    def close(self):
        with suppress(OSError):
            self.process.stdin.close()
        try:
            status = self.process.wait(timeout=3)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            self.process.kill()
            status = self.process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
        finally:
            self.process.stdout.close()
            self.errors.join(timeout=0.25)
        if status and not self.interrupted:
            progress("SSH shutdown failed. Remote cleanup could not be confirmed.")

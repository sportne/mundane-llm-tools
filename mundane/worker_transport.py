"""Ship the workspace code over a system SSH or configured command's pipes.

The only remote command is a fixed Python launcher. All settings and
requests travel through pipes. One exchange at a time runs on a helper
thread so blocked pipe I/O remains cancellable on Windows and Linux.
"""

import base64
import io
import json
import os
import re
import secrets
import subprocess
import threading
import time
import zipfile
from concurrent.futures import Future
from contextlib import suppress
from contextvars import copy_context
from pathlib import Path

from .interaction import Cancelled, NotDispatched, check_cancelled, notice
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
    fail(f'Use an absolute remote path for worker.workspace: {root}')
try:
    root = root.resolve(strict=True)
except (OSError, RuntimeError, ValueError):
    fail(f'worker.workspace requires an existing directory: {root}')
if Path(tempfile.gettempdir()).resolve().is_relative_to(root):
    fail('The worker needs a temporary directory outside the workspace.')
with tempfile.TemporaryDirectory(prefix='mundane-worker-') as folder:
    archive = Path(folder).resolve() / 'worker.pyz'
    archive.write_bytes(payload)
    runpy.run_path(str(archive), init_globals={'request': header}, run_name='__main__')
"""


def archive(*, port=False, merge=False, execution=False):
    data = io.BytesIO()
    package = Path(__file__).parent
    modules = MODULES
    if port or merge or execution:
        modules += ("port/__init__", "port/runner")
    if port:
        modules += ("port/tools", "port/host")
    if execution:
        modules += ("tools/execution",)
    if merge:
        modules += ("merge/__init__", "merge/host", "merge/sources", "merge/patches",
                    "merge/proposals", "merge/git_sources", "merge/simulation")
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


def terminal_save(reply, *, port):
    """Only a final reply proves a save has stopped, regardless of its outcome."""
    if isinstance(reply.get("error"), str):
        return True
    if port:
        return reply == {"result": None} or isinstance(reply.get("uncertain"), str)
    return isinstance(reply.get("result"), str)


def ssh_timeout(detail):
    # OpenSSH prefixes may include the host, port or failing operation.
    # Match a complete diagnostic after the prefix to ignore login policies.
    if re.search(r"(?:^|: )(?:(?:connection|operation) timed out(?: during banner exchange)?"
                 r"|connection to \S+ port \d+ timed out|timeout, server \S+ not responding)\.?$",
                 detail, re.MULTILINE):
        return "SSH connection timed out. Check network access, VPN and firewall settings."
    return ""


def ssh_hint(detail, status):
    """Recognize common OpenSSH startup failures without echoing untrusted stderr."""
    # OpenSSH returns 255 for its own errors. Other exit codes are from
    # the remote command, even if login produced warnings about unused keys.
    if status not in (255, None):
        if "permission denied" in detail or "access is denied" in detail:
            return "Remote permission denied. Check Python execution and temporary directory access."
        if "not found" in detail or "not recognized" in detail or "no such file" in detail:
            return "Remote Python unavailable. Check worker.python and Python 3.11+ on the host."
        return "Check worker.python, Python 3.11+ and temporary directory access on the host."
    if timeout := ssh_timeout(detail):
        return timeout
    if "certificate invalid" in detail or "certificate expired" in detail:
        return "Invalid SSH certificate. Check the certificate validity period, principals and system clocks."
    if "remote host identification has changed" in detail or "host key verification failed" in detail:
        return ("SSH host key verification failed. Verify the host fingerprint with your administrator "
                "before trusting a new or changed key in OpenSSH.")
    if any(reason in detail for reason in ("bad owner or permissions", "unprotected private key file",
                                           "are too open", "could not open user config file")):
        return "Check the ownership and permissions of your local SSH config and private key files."
    if "bad configuration option" in detail:
        return "Invalid OpenSSH configuration. Check the options in your local SSH config."
    if "too many authentication failures" in detail:
        return ("Too many SSH authentication failures. Check which keys your SSH agent offers "
                "and select the intended key with IdentityFile and IdentitiesOnly for this host.")
    if any(reason in detail for reason in ("permission denied", "authentication failed", "agent refused operation",
                                           "no supported authentication methods", "no more authentication methods")):
        return ("SSH authentication failed. Permission denied. Check the login, private key, SSH agent "
                "and any required SSH certificate. Mundane requires noninteractive login.")
    if "could not resolve hostname" in detail:
        return "SSH hostname lookup failed. Check worker.host, your OpenSSH alias, DNS and VPN."
    if "connection refused" in detail:
        return "SSH connection refused. Check the host, SSH port and whether the SSH server is running."
    if "no route to host" in detail or "network is unreachable" in detail:
        return "SSH network unreachable. Check network access, VPN and firewall settings."
    return ("Check noninteractive login with ssh -T -o BatchMode=yes HOST and verify that "
            "worker.python runs Python 3.11+ on that host.")


def configured_channel(settings, timeout, credentials):
    """Only trusted host settings enter these arguments. Expand each placeholder once."""
    from .port.runner import executable
    cwd = settings.config.parent
    run_id = secrets.token_hex(16)
    values = {"id": run_id, "workspace": str(settings.host_workspace)}

    def arguments(template):
        try:
            path = Path(executable(template[0], cwd))
        except (OSError, ValueError) as error:
            raise WorkspaceError("Check the configured worker or cleanup executable and PATH.") from error
        root = settings.host_workspace
        if path.absolute().is_relative_to(root) or path.resolve().is_relative_to(root):
            raise WorkspaceError("Launch and cleanup executables must be outside the host workspace.")
        return [str(path), *(re.sub(r"{(id|workspace)}", lambda m: values[m[1]], arg)
                             for arg in template[1:])]

    # Resolve both executables before creating resources that might need cleanup.
    command = arguments(settings.command)
    cleanup = arguments(settings.cleanup) if settings.cleanup else ()
    command.extend([*settings.python.split(), "-I", "-u", "-c", LAUNCHER])
    return Channel(command, timeout, credentials, run_id=run_id, cleanup=cleanup, cwd=cwd)


class Channel:
    def __init__(self, command, timeout, credentials=(), *, run_id="", cleanup=(), cwd=None):
        self.timeout = timeout
        self.run_id = run_id
        self.label = "Command" if run_id else "SSH"
        self.cleanup = cleanup
        self.cleaned = False
        # Even an SSH alias using SendEnv must not forward configured keys.
        env = os.environ.copy()
        for name in credentials:
            env.pop(name.upper() if os.name == "nt" else name, None)
        check_cancelled()
        # Ctrl+C while waiting for the model must not kill an idle worker.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.options = dict(shell=False, env=env, creationflags=flags, cwd=cwd)
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, **self.options)
        try:
            self.interrupted = None
            self.diagnostic = ""
            self.errors = threading.Thread(target=self.read_errors, daemon=True)
            self.errors.start()
        except BaseException:
            # The caller has no channel to close if setup is interrupted.
            with self.process:
                self.process.kill()
            self.force_cleanup()
            raise

    def force_cleanup(self):
        if not self.cleanup:
            return
        try:
            subprocess.run(self.cleanup, timeout=10, check=True, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **self.options)
            self.cleaned = True
        except (OSError, subprocess.SubprocessError, KeyboardInterrupt) as error:
            notice(f"Worker {self.run_id} cleanup could not be confirmed. Check the worker environment.")
            if isinstance(error, KeyboardInterrupt):
                raise

    def require_settled(self, name, *, port=False):
        """A dead launcher or EOF alone cannot rule out a surviving writer."""
        pending = self.interrupted
        if not pending or pending.cancelled():
            return
        worker = f"worker {self.run_id}" if self.run_id else "SSH worker"
        if not pending.done():
            raise WorkspaceError(f"The previous {worker} may still be writing {name!r}. "
                                 "Wait for it to finish, then verify the file again.")
        if self.cleaned:
            return
        if pending.exception() is None and terminal_save(pending.result(), port=port):
            return
        raise WorkspaceError(f"Before editing {name!r}, confirm the previous {worker} has stopped, "
                             "restart Mundane and verify the file.")

    def read_errors(self):
        # Drain launcher output independently so it cannot block a reply or overwrite
        # the terminal prompt. Keep a short tail for multi-line startup errors.
        with self.process.stderr as stream:
            while line := stream.readline(4096):
                detail = line.decode("utf-8", "replace").strip()
                if detail:
                    self.diagnostic = (self.diagnostic + "\n" + detail.lower())[-4096:]

    def connection_error(self, starting):
        if self.run_id:
            if not starting:
                return Disconnected("Command worker disconnected.")
            with suppress(subprocess.TimeoutExpired):
                self.process.wait(timeout=0.25)
            code = self.process.returncode
            status = f" (exit code {code})" if code is not None else ""
            return Disconnected(f"Cannot start command worker{status}. Check the worker.command executable, "
                                "any image and mounts, worker.python (Python 3.11+) and temporary directory access.")
        self.errors.join(timeout=0.25)
        detail = self.diagnostic
        if starting:
            with suppress(subprocess.TimeoutExpired):
                self.process.wait(timeout=0.25)
            return Disconnected("Could not start SSH worker. " + ssh_hint(detail, self.process.returncode))
        return Disconnected(ssh_timeout(detail) or "SSH connection lost.")

    def exchange(self, message, payload=None):
        data = encode(message) if payload is None else encode(dict(message, size=len(payload))) + payload
        pending = Future()
        flushed = Future()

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
                flushed.set_result(None)
                # Allow two 4 MB files in an approval, including JSON escaping.
                line = self.process.stdout.readline(64_000_000)
                if not line.endswith(b"\n"):
                    if line and payload is not None:
                        raise ValueError("Incomplete startup reply.")
                    raise EOFError
                reply = ARGUMENTS.decode(line.decode("utf-8"))
                if not isinstance(reply, dict) or len(reply) != 1:
                    raise ValueError("Invalid worker reply.")
                if message.get("op") == "apply" and not terminal_save(reply, port=True):
                    raise ValueError("Invalid port save reply.")
                pending.set_result(reply)
            except (OSError, EOFError):
                pending.set_exception(self.connection_error(payload is not None))
            except (ValueError, RecursionError):
                reason = f"Invalid {self.label} worker reply."
                if payload is not None:
                    if self.run_id:
                        reason += " Only worker protocol messages may use stdout."
                    else:
                        reason += " Check for a login banner or shell startup script writing to stdout."
                pending.set_exception(Disconnected(reason))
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
                    raise Disconnected(f"{self.label} worker reply timed out.")
            if pending.cancelled():
                raise NotDispatched
            return pending.result()
        except BaseException as error:
            self.interrupted = pending
            if self.run_id:
                # EOF lets the worker stop its foreground command before close()'s
                # bounded wait expires. Never close stdin while a writer holds it.
                # A wrapper's child may finish reading even after we kill the wrapper.
                flushed.add_done_callback(lambda _: self.close_input())
            if not self.run_id or not flushed.done():
                self.process.kill()
            if pending.cancel() and isinstance(error, Cancelled):
                raise NotDispatched from None
            raise

    def close_input(self):
        with suppress(OSError):
            self.process.stdin.close()

    def close_pipes(self):
        self.close_input()
        self.process.stdout.close()

    def close(self, *, failed=False):
        status = None
        try:
            if not self.interrupted:
                self.close_input()
            status = self.process.wait(timeout=3)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            self.process.kill()
            status = self.process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
        finally:
            try:
                if failed or self.interrupted or status:
                    self.force_cleanup()
            finally:
                if self.interrupted:
                    # A wrapper's child can still be holding the output pipe.
                    self.interrupted.add_done_callback(lambda _: self.close_pipes())
                else:
                    self.process.stdout.close()
                self.errors.join(timeout=0.25)
        if status and not self.interrupted and not self.cleanup:
            notice(f"{self.label} shutdown failed. Remote cleanup could not be confirmed.")

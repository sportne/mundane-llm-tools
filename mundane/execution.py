"""Run authorized processes on the execution host."""

import math
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

from .interaction import NotDispatched, check_cancelled


EXECUTION_FIELDS = ("argv", "timeout_seconds", "output_limit", "writes")


def fields(command):
    """Project a client definition onto the fields permitted on a worker."""
    fixed = {key: command[key] for key in EXECUTION_FIELDS if key in command}
    if isinstance(fixed.get("argv"), list):
        fixed["argv"] = fixed["argv"].copy()
    return fixed


def definitions(table):
    """Validate fixed definitions at the configuration and worker boundaries."""
    if not isinstance(table, dict):
        raise ValueError("Expected a [commands] table.")
    result = {}
    for name, value in table.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) or name == "all":
            raise ValueError("Invalid project command name. Use lowercase names other than 'all'.")
        if not isinstance(value, dict) or value.keys() - set(EXECUTION_FIELDS):
            raise ValueError(f"Invalid commands.{name} settings.")
        argv = value.get("argv")
        timeout = value.get("timeout_seconds", 180)
        limit = value.get("output_limit", 12000)
        writes = value.get("writes", False)
        if (not isinstance(argv, list) or not argv
                or any(not isinstance(arg, str) or "\0" in arg for arg in argv)
                or not argv[0].strip()):
            raise ValueError(f"commands.{name} requires a fixed argv list.")
        if type(timeout) is not int or not 1 <= timeout <= 86400:
            raise ValueError(f"commands.{name}.timeout_seconds must be 1 to 86400.")
        if type(limit) is not int or not 1 <= limit <= 1_000_000:
            raise ValueError(f"commands.{name}.output_limit must be 1 to 1000000 bytes.")
        if type(writes) is not bool:
            raise ValueError(f"commands.{name}.writes must be boolean.")
        result[name] = dict(argv=argv.copy(), timeout_seconds=timeout, output_limit=limit, writes=writes)
    return result


def validate_result(result):
    """Accept only process evidence. Worker replies cannot set workflow fields."""
    if (not isinstance(result, dict)
            or result.keys() != {"status", "output", "seconds", "returncode", "truncated"}
            or result["status"] not in ("passed", "failed", "timeout", "cancelled", "launch_error")
            or not isinstance(result["output"], str) or type(result["truncated"]) is not bool
            or type(result["seconds"]) not in (int, float) or not 0 <= result["seconds"] < math.inf
            or type(result["returncode"]) not in (int, type(None))
            or (result["status"] == "passed" and result["returncode"] != 0)
            or (result["status"] == "failed" and not result["returncode"])):
        raise ValueError("Invalid command result.")
    return result


def executable(name, target):
    """Use only absolute PATH entries. Project wrappers need an explicit path."""
    path = Path(name)
    if path.anchor and not path.is_absolute():
        raise ValueError("Specify an absolute or relative executable.")
    if os.name == "nt":
        if not path.suffix:
            name += ".exe"
        elif path.suffix.lower() != ".exe":
            raise ValueError("Use a Windows executable (.exe). Batch files need a shell.")
    roots = [target] if os.path.dirname(name) else map(Path, os.get_exec_path())
    for root in roots:
        if root.is_absolute():
            candidate = root / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    raise FileNotFoundError(f"Cannot find command executable {name!r}.")


def readable(stream):
    """Pipe data or EOF, without blocking on a child that inherited the pipe."""
    if os.name != "nt":
        import select
        return bool(select.select([stream], [], [], 0)[0])
    import ctypes
    import msvcrt
    available = ctypes.c_ulong()
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
    ok = ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None)
    return not ok or bool(available.value)


def stop(process):
    if os.name == "nt":
        taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([taskkill, "/T", "/F", "/PID", str(process.pid)], timeout=5,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    process.wait()


def execute(argv, cwd, *, timeout_seconds, output_limit, credentials=(), monitor_stdin=False):
    """Capture bounded head and tail evidence while draining both output streams."""
    started = time.monotonic()
    deadline = started + timeout_seconds
    limit = output_limit
    marker = b"\n[output omitted]\n"
    keep = limit - len(marker)
    output = bytearray()
    has_fields = False
    truncated = False
    code = None
    check_cancelled(NotDispatched)
    env = os.environ.copy()
    for key in credentials:
        env.pop(key.upper() if os.name == "nt" else key, None)
    try:
        argv = [executable(argv[0], cwd), *argv[1:]]
        check_cancelled(NotDispatched)
        if monitor_stdin and readable(sys.stdin.buffer):
            return dict(status="cancelled", returncode=None, truncated=False, output="",
                        seconds=round(time.monotonic() - started, 3))
        child = subprocess.Popen(argv, cwd=cwd, shell=False, env=env, bufsize=0,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except (OSError, ValueError) as error:
        status = "launch_error"
        output.extend(str(error).encode("utf-8", "replace"))
        has_fields = b":" in output
        truncated = len(output) > limit
    else:
        with child.stdout as pipe:
            delay = 0.01
            try:
                while True:
                    check_cancelled()
                    if monitor_stdin and readable(sys.stdin.buffer):
                        # No second request is legal before the current reply.
                        status = "cancelled"
                        break
                    if time.monotonic() >= deadline:
                        status = "timeout"
                        break
                    done = child.poll() is not None
                    if readable(pipe) and (chunk := pipe.read(65536)):
                        # Give a verbose writer one quick refill before backing
                        # off. A full idle sleep per pipeful can stall a build.
                        delay = 0.001
                        has_fields = has_fields or b":" in chunk
                        output.extend(chunk)
                        if len(output) > limit:
                            truncated = True
                            if keep > 1:
                                del output[limit // 2 : len(output) - (limit - limit // 2)]
                            else:
                                del output[limit:]
                    elif done:
                        status = "failed" if child.returncode else "passed"
                        break
                    else:
                        time.sleep(delay)
                        delay = 0.01
            finally:
                if child.poll() is None:
                    stop(child)
                code = child.returncode
    if truncated:
        if keep > 1:
            start = len(output) - (keep - keep // 2)
            # The controller masks header values by their labels. If the cut can
            # separate a field from its label, resume at the next complete line.
            if has_fields and output[start - 1] not in b"\r\n":
                start = output.find(b"\n", start)
                start = len(output) if start < 0 else start + 1
            output = output[:keep // 2] + marker + output[start:]
        else:
            output = output[:limit]
    return dict(status=status, returncode=code, truncated=truncated,
                output=output.decode("utf-8", "replace"), seconds=round(time.monotonic() - started, 3))

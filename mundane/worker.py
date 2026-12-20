"""Run one workspace over the SSH process's standard input and output.

Receive a fixed mode and grants from the local CLI at startup. Only the
resulting command's tools can be called. The worker never loads TOML or
model and service clients. While approving an edit, only a yes/no reply
is valid. Closing the pipe discards any pending proposal.
"""

import json
import os
import sys
from pathlib import Path

from .access import Access, directory, roots
from .tools import ARGUMENTS
from .workspace import prepare


def receive():
    line = sys.stdin.buffer.readline()
    if not line:
        raise EOFError
    if not line.endswith(b"\n"):
        raise ValueError("Incomplete worker message.")
    return ARGUMENTS.decode(line.decode("utf-8"))


def send(**message):
    print(json.dumps(message), flush=True)


def approve(name, original, proposed):
    send(proposal={"name": name, "original": original, "proposed": proposed})
    reply = receive()
    return reply.keys() == {"approved"} and reply["approved"] is True


def setup(request):
    root = Path(request["workspace"])
    if not root.is_absolute():
        raise ValueError("Use an absolute remote workspace path.")
    root = directory(root, "ssh.workspace")
    grants = request["access"]
    policy = grants.get("write_approval", "always")
    if policy not in ("always", "never", "disabled"):
        raise ValueError("Invalid write policy.")
    defaults = tuple((p / ".mundane/config.toml").resolve() for p in (Path.home(), root))
    access = Access(root, roots(grants, "readable_dirs", root), roots(grants, "writable_dirs", root),
                    config=None, default_configs=defaults, write_approval=policy,
                    approve=approve if request["interactive"] else None)
    workspace = prepare(access, request["base"], request["head"])
    send(ready={"workspace": str(root), "windows": os.name == "nt",
                "readable": access.relative_roots(access.readable),
                "writable": access.relative_roots(access.writable),
                "tools": list(workspace.tools), "guidance": workspace.guidance,
                "base": workspace.base, "head": workspace.head, "changed": workspace.changed})
    return workspace


def serve(request):
    try:
        workspace = setup(request)
    except (OSError, RuntimeError, ValueError) as error:
        send(error=str(error))
        return

    while True:
        request = receive()
        try:
            tool = workspace.tools.get(request["tool"])
            if tool is None:
                raise ValueError("Tool unavailable for this command.")
            args = tool.validate(request["arguments"])
            result = tool.execute(workspace.context, args)
        except (OSError, ValueError, RuntimeError) as error:
            if isinstance(error, OSError) and error.filename:
                send(error="File operation failed. Check the path and permissions.")
            else:
                send(error=str(error))
        else:
            send(result=result)


def main(request):
    try:
        serve(request)
    except (EOFError, BrokenPipeError):
        pass

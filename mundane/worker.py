"""Run one workspace over the launcher's standard input and output.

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
from .tools import ARGUMENTS, tool_error
from .workspace import WorkspaceError, prepare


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


def workspace_access(request):
    root = Path(request["workspace"])
    if not root.is_absolute():
        raise ValueError("Use an absolute remote workspace path.")
    root = directory(root, "worker.workspace")
    grants = request["access"]
    policy = grants.get("write_approval", "always")
    if policy not in ("always", "never", "disabled"):
        raise ValueError("Invalid write policy.")
    defaults = tuple((p / ".mundane/config.toml").resolve() for p in (Path.home(), root))
    return Access(root, roots(grants, "readable_dirs", root), roots(grants, "writable_dirs", root),
                  config=None, default_configs=defaults, write_approval=policy,
                  approve=approve if request["interactive"] else None)


def setup(request, access):
    workspace = prepare(access, request["base"], request["head"], merge_base=request.get("merge_base", False))
    execution = request.get("execution")
    if execution and request["base"] is None:
        from .tools.execution import RunCommand
        policy = execution["approval"]
        if policy in ("never", "always"):
            workspace.tools["run_command"] = RunCommand(execution)
    send(ready={"workspace": str(access.workspace), "windows": os.name == "nt",
                "python": sys.version_info[:3],
                "readable": access.relative_roots(access.readable),
                "writable": access.relative_roots(access.writable),
                "tools": list(workspace.tools), "guidance": workspace.guidance,
                "base": workspace.base, "head": workspace.head, "changed": workspace.changed})
    return workspace


def serve(request):
    try:
        if request.get("mode") == "port":
            from .port.host import LocalHost
            host = LocalHost(workspace_access(request), request["commands"], remote=True)
            send(ready=host.description())
            while True:
                message = receive()
                try:
                    result = host.dispatch(message)
                except WorkspaceError as error:
                    send(uncertain=str(error))
                except (OSError, RuntimeError, TypeError, ValueError) as error:
                    send(error=tool_error(error))
                else:
                    send(result=result)
        access = workspace_access(request)
        merger = None
        if "merge_commands" in request and request["base"] is None:
            from .merge.host import Files
            merger = Files(access, request["merge_commands"], remote=True)
        workspace = setup(request, access)
    except (OSError, RuntimeError, ValueError) as error:
        send(error=str(error))
        return

    while True:
        request = receive()
        try:
            if request == {"check_git": True}:
                workspace.tools["git_status"].git.check_checkout()
                send(result=True)
                continue
            if "merge" in request:
                if merger is None or request.keys() != {"merge", "arguments"}:
                    raise ValueError("Merge unavailable for this command.")
                result = merger.dispatch(request["merge"], request["arguments"])
                # Send bounded UTF-8 rather than inflating non-ASCII snapshots
                # sixfold through JSON escapes on the way to the controller.
                data = json.dumps(dict(result=result), ensure_ascii=False).encode("utf-8") + b"\n"
                if len(data) > 63_000_000:
                    raise ValueError("Remote result is too large. Narrow the readable scope.")
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
                continue
            tool = workspace.tools.get(request["tool"])
            if tool is None:
                raise ValueError("Tool unavailable for this command.")
            args = tool.validate(request["arguments"])
            result = tool.execute(workspace.context, args)
        except WorkspaceError as error:
            send(timeout=str(error))
            return
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as error:
            send(error=tool_error(error))
        else:
            send(result=result)


def main(request):
    try:
        serve(request)
    except (EOFError, BrokenPipeError):
        pass

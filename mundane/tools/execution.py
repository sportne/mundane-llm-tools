"""Chat shell commands run on an explicitly enabled worker, outside file grants."""

import os
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath

from . import Tool
from ..access import relative_path, within
from ..interaction import progress
from ..terminal import read_approval
from ..port import runner
from ..workspace import WorkspaceError


COMMAND_ACCESS = ("Shell commands can read and change files with the worker's permissions, "
                  "even outside file grants. Output goes to the model.")


@dataclass
class Command:
    command: str
    directory: str = "."


def confirm_command(destination, directory, command):
    progress(f"{destination}, directory {directory!r}. {COMMAND_ACCESS}")
    progress(command)
    try:
        return read_approval(None).strip().lower() == "yes"
    except EOFError:
        return False


class RunCommand(Tool):
    name = "run_command"
    input_model = Command
    writes = True

    def __init__(self, execution=None, *, windows=os.name == "nt"):
        self.execution = execution
        self.windows = windows
        shell = "cmd.exe (one line only)" if windows else "/bin/sh"
        self.description = (f"Run a noninteractive command in a fresh worker shell, {shell}. "
                            "Directory is relative to the workspace and defaults to its root. "
                            f"{COMMAND_ACCESS}")

    def validate(self, values):
        args = super().validate(values)
        if self.windows and "\n" in args.command:
            raise ValueError("Windows workers use cmd.exe. Use one line, joining commands with && if needed.")
        if not args.command.strip() or any(not (c.isprintable() or c in "\n\t") for c in args.command):
            raise ValueError("Use a nonempty command without control characters other than tabs and newlines.")
        relative_path(args.directory, path_type=PureWindowsPath if self.windows else PurePosixPath)
        return args

    def execute(self, access, args):
        if not self.execution:
            raise ValueError("Command execution is unavailable.")
        target = (access.workspace / relative_path(args.directory)).resolve(strict=True)
        if not within(target, access.workspace) or not target.is_dir():
            raise ValueError("Select a directory inside the workspace.")
        result = runner.execute(self.execution, target, shell_command=args.command, monitor_stdin=True)
        if result["status"] in ("timeout", "cancelled"):
            reason = "timed out" if result["status"] == "timeout" else "was cancelled"
            raise WorkspaceError(f"Command {reason}. Files may have changed. Check the workspace before retrying.")
        return result

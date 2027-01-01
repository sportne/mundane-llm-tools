"""Authorize a named Chat command on the controller, once per invocation."""

import json
import sys
from copy import deepcopy

from . import ProjectCommand
from .. import execution, interaction
from ..config import credential_values
from ..diagnostics import redact
from ..interaction import progress
from ..terminal import read_approval


COMMAND_ACCESS = ("Project code can access and change files outside file grants. "
                  "Output goes to the model.")


def confirm_command(name, host, directory, command):
    progress(f"Run {name} once on {host} in {directory!r}?")
    progress(json.dumps(command["argv"]))
    rewrites = "Rewrites source files." if command["writes"] else "No source rewrites declared."
    progress(f"Timeout {command['timeout_seconds']} seconds. Output limit {command['output_limit']} bytes. "
             f"{rewrites} {COMMAND_ACCESS}")
    try:
        return read_approval(None).strip().lower() == "yes"
    except EOFError:
        return False


def command_approval(approve):
    if approve is None and sys.stdin and sys.stderr and sys.stdin.isatty() and sys.stderr.isatty():
        return confirm_command
    return approve


def unavailable(command, approve, access=None):
    if command["permission"] not in ("allow", "ask"):
        return "Denied."
    if command["writes"] and access is not None and not access.allows_command_rewrites:
        return ('Source rewrites require write access to the whole workspace and write_approval = "never". '
                'A command cannot preview an edit diff.')
    if command["permission"] == "ask" and approve is None:
        return "Approval requires an interactive terminal or browser."


class ChatCommands:
    def __init__(self, workspace, diagnostics, approve):
        self.workspace = workspace
        self.remote = workspace.remote
        self.settings = self.remote.settings if self.remote else workspace.access
        if self.remote and approve is None:
            approve = self.remote.approve_command
        self.approve = command_approval(approve)
        self.secrets = diagnostics.secrets
        for value in credential_values(self.settings.credentials):
            diagnostics.add_secret(value)
        self.unavailable = dict(self.settings.unavailable_commands)
        self.directory = str(workspace.access.workspace)
        self.host = self.settings.display_host if self.remote else "this computer"

    def tools(self):
        for name, command in self.settings.commands.get("chat", {}).items():
            if command["permission"] == "deny":
                continue
            if reason := unavailable(command, self.approve, self.workspace.access):
                self.unavailable[name] = reason
            elif self.remote and name not in self.remote.identity["chat_commands"]:
                self.unavailable[name] = "Command unavailable on the worker. Restart to recheck access."
            self.check_preview([name, command["description"], command["argv"]])
            tool = ProjectCommand(name, command["description"], self.run)
            tool.chat_command = tool.writes = True
            tool.permission = command["permission"]
            tool.rewrites = command["writes"]
            yield tool

    def check_preview(self, values):
        if redact(values, self.secrets) != values:
            raise ValueError("Cannot preview a project command containing a configured credential.")

    def proposal(self, name):
        access = self.workspace.access
        command = self.settings.commands.get("chat", {}).get(name)
        if (not command or name in self.unavailable or unavailable(command, self.approve, access)
                or str(access.workspace) != self.directory):
            raise ValueError("Project command unavailable. Check the permission and workspace.")
        fields = execution.fields(command)
        if self.remote:
            self.remote.destination(self.directory, approval=True)
            if (self.remote.settings is not self.settings or self.remote.identity["workspace"] != self.directory
                    or self.remote.identity["chat_commands"].get(name) != fields):
                raise ValueError("Worker command or destination changed. Restart before continuing.")
        else:
            if (access is not self.settings or access.worker_identity
                    or str(access.workspace.resolve(strict=True)) != self.directory):
                raise ValueError("Workspace changed. Restart before continuing.")
        self.check_preview([name, self.host, self.directory, fields["argv"]])
        return command["permission"], fields

    def run(self, name):
        if self.remote:
            self.remote.require_known()
            self.remote.ensure_channel()
        while True:
            permission, command = self.proposal(name)
            if permission == "allow":
                progress(f"{name} · runs immediately on {self.host} in {self.directory!r}")
                break
            if self.approve(name, self.host, self.directory, deepcopy(command)) is not True:
                return json.dumps(dict(status="declined", reason="User declined command. Do not retry it this turn."))
            if self.proposal(name) == (permission, command):
                break
        if self.remote:
            result = self.remote.run_command(name)
        else:
            started = False
            try:
                with interaction.waiting(f"Running {name}"):
                    started = True
                    result = execution.execute(command["argv"], self.settings.workspace,
                                               timeout_seconds=command["timeout_seconds"],
                                               output_limit=command["output_limit"],
                                               credentials=self.settings.credentials)
            except interaction.NotDispatched:
                raise
            except KeyboardInterrupt:
                # The terminal's last keyboard poll can interrupt after the process returned.
                if started:
                    interaction.command_result(f"{name} interrupted. Inspect the workspace before retrying.", "unknown")
                raise
        return json.dumps(dict(result, output=redact(result["output"], self.secrets)))

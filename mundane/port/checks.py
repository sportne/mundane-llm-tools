"""Client-side execution approvals, baseline and independent check results."""

import hashlib
import json

from ..access import within
from ..config import credential_values
from ..diagnostics import redact
from ..interaction import NotDispatched, progress, timed
from ..workspace import WorkspaceError
from .questions import Prompt
from . import store


def signature(record, name, command):
    """Bind permission to this host, directory, operation and complete definition."""
    identity = [record.workspace.access.ssh_host, str(record.target), name, command]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def current(record, result):
    """Historical results cannot verify a new command or destination revision."""
    name = result["name"]
    return (record.status in ("idle", "confirmed") and not result["baseline"] and result.get("tracked", False)
            and result["revision"] == record.state.get("revision", 0)
            and name in record.commands
            and result["definition"] == signature(record, name, record.commands[name]))


def denial(record, name, command, ask):
    """Return a reason when the operation cannot run, or empty text for approval."""
    access = record.workspace.access
    state = record.state
    if command["writes"]:
        if any(part.get("closed") for part in state.get("components", [])):
            return "A rewriting command could change a component kept closed."
        if access.write_approval == "disabled" or not any(within(record.target, root) for root in access.writable):
            return "A rewriting command needs write permission for the entire destination."
        if state.get("write_policy") != "destination":
            return "A rewriting command cannot provide per-file approval."
    digest = signature(record, name, command)
    policy = state.get("execution_approval", "migration")
    approvals = state.setdefault("command_approvals", {})
    if policy == "never" or (policy == "migration" and approvals.get(name) == digest):
        return ""
    if not ask:
        return "Execution approval required."
    period = "for this migration" if policy == "migration" else "once"
    prompt = (f"Command {name} on {access.ssh_host or 'local'} in {str(record.target)!r}: "
              f"{command['argv']!r} (timeout {command['timeout_seconds']}s, writes={command['writes']}).\n"
              "Project code can access files outside the destination and directory grants. "
              f"Approve {period}?")
    if ask(Prompt("command", prompt)).strip().lower() != "yes":
        return "Developer declined execution."
    if policy == "migration":
        approvals[name] = digest
        record.save()
    return ""


def approve(record, host, ask):
    """An unattended migration can collect one-time approvals during setup."""
    if record.state.get("execution_approval", "migration") == "migration":
        for name, command in host.commands.items():
            reason = denial(record, name, command, ask)
            if reason:
                progress(f"{name}: {reason}")


def compare(result, before):
    if result["status"] == "passed":
        return "Passed."
    if result["status"] != "failed":
        return "No conclusive comparison."
    if before and result["definition"] == before["definition"]:
        if before["status"] == "passed":
            return "New failure since the baseline."
        if (before["status"] == "failed" and result["output"].strip()
                and not before["truncated"] and not result["truncated"]
                and (result["returncode"], result["output"]) == (before["returncode"], before["output"])):
            return "Matches a pre-existing failure."
    return "Failure attribution uncertain."


def finish(record, result):
    state = record.state
    # A rewriting command can change files before failing. Earlier checks
    # can no longer verify the destination once that command has run.
    if not result["baseline"] and result["writes"] and result["status"] not in ("unrun", "launch_error"):
        state["revision"] = state.get("revision", 0) + 1
    if result["baseline"]:
        state.setdefault("baseline", {})[result["name"]] = result
    else:
        result["comparison"] = compare(result, state["baseline"].get(result["name"]))
        state.setdefault("checks", []).append(result)
    if state.pop("command_pending", None) is not None:
        record.confirm(f"{result['name']} {result['status']}")
    else:
        record.save()
    progress(f"{result['name']}: {result['status']} {result['reason']}".rstrip())


def reconcile(record, ask):
    """Account for a lost reply without ever retrying the original operation."""
    pending = record.state.get("command_pending")
    if not pending:
        return True
    if record.status == "pending":
        record.launch()
        # No launch took place. Allow the baseline to request it under current approvals.
        del record.state["command_pending"]
        record.confirm("Interrupted before launch.")
        return True
    prompt = (f"Outcome of {pending['name']} unknown. Check the destination and any running "
              "processes.")
    if not ask or ask(Prompt("reconcile", prompt)).strip().lower() != "yes":
        return False
    pending.update(status="unknown", reason="Outcome unknown. Developer acknowledged.")
    finish(record, pending)
    return True


def perform(record, host, name, ask, *, before):
    state = record.state
    command = host.commands.get(name)
    if state.get("command_pending") or record.status in ("pending", "unknown"):
        raise WorkspaceError("Reconcile the prior command before running another.")
    if state.get("mode") == "unattended":
        ask = None
    result = dict(name=name, component=state.get("current", ""), revision=state.get("revision", 0),
                  definition=signature(record, name, command), writes=bool(command and command["writes"]),
                  status="unrun", output="", seconds=0, returncode=None, comparison="", baseline=before,
                  truncated=False, reason="", tracked=not before)
    if before and state.get("revision", 0):
        result["reason"] = "Destination already edited."
    elif not command:
        result["reason"] = "No configured command."
    else:
        result["reason"] = denial(record, name, command, ask)
    if not result["reason"]:
        progress(f"Running {name}...")
        with store.dispatch(record, f"Run {name}", "command_pending", result):
            try:
                with timed("command", name):
                    response = host.command(name)
            except KeyboardInterrupt as error:
                if not record.workspace.access.ssh_host and not isinstance(error, NotDispatched):
                    result.update(status="cancelled", reason="Interrupted locally.")
                    finish(record, result)
                raise
            except (ValueError, RuntimeError, OSError) as error:
                raise WorkspaceError(f"Check the outcome of {name} before continuing. {error}") from error
        result.update(response)
        result["output"] = redact(result["output"], credential_values(host.credentials))
    finish(record, result)
    return result


def baseline(record, host, ask):
    """Run configured build and test once before edits, retaining each outcome."""
    state = record.state
    if state.get("baseline_decision"):
        return True
    host.stage("baseline")
    original = state.setdefault("baseline", {})
    for name in ("build", "test"):
        if name not in original:
            perform(record, host, name, ask, before=True)
    failures = [r for r in original.values() if r["status"] not in ("passed", "unrun")]
    if failures and state.get("mode") != "unattended":
        for result in failures:
            progress(f"Baseline {result['name']} {result['status']}: {result['output']!r}")
        if ask(Prompt("failures", "Continue with these baseline failures?")).strip().lower() != "yes":
            return False
    state["baseline_decision"] = True
    record.save()
    return True


def run(record, host, name, ask):
    """The model can select a configured operation by name, with no options."""
    if name not in host.commands:
        raise ValueError("Unknown port command.")
    if not record.state.get("baseline_decision"):
        raise ValueError("Complete baseline checks before running commands.")
    result = perform(record, host, name, ask, before=False)
    # Digests are for approval and baseline identity, not diagnostic evidence.
    return json.dumps({k: v for k, v in result.items() if k != "definition"}, ensure_ascii=False)

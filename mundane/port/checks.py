"""Client-side execution approvals, baseline and independent check results."""

import hashlib
import json
import re
from dataclasses import dataclass

from .. import execution
from ..access import within
from ..config import credential_values
from ..diagnostics import redact
from ..interaction import NotDispatched, progress, timed
from ..tools import PAGE_LIMIT, Tool
from ..workspace import WorkspaceError
from . import changes, store
from .questions import Prompt


def signature(record, name, command):
    """Bind permission to this host, directory, operation and complete definition."""
    identity = [record.workspace.access.worker_identity, str(record.target), name,
                execution.fields(command) if command else None]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def baseline_names(record):
    """Display the actual saved order, even if the current config has changed."""
    if "baseline_plan" in record.state:
        return [name for name, _ in record.state["baseline_plan"]]
    return list(record.baseline)


def current(record, result):
    """Historical results cannot verify a new command or destination revision."""
    name = result["name"]
    return (record.status in ("idle", "confirmed") and not result["baseline"] and result.get("tracked", False)
            and result["revision"] == record.state.get("revision", 0)
            and name in record.commands
            and result.get("definition") == signature(record, name, record.commands[name]))


def rows(record):
    """Summarize only the live catalog. Keep pre-edit and stale results in history."""
    latest = {}
    applicable = {}
    for _, result in saved_results(record):
        latest[result["name"]] = result
        if current(record, result):
            applicable[result["name"]] = result
    summaries = []
    for name in dict.fromkeys((*record.baseline, *record.commands)):
        if name not in record.commands:
            continue
        result = applicable.get(name)
        last = latest.get(name)
        pending = record.state.get("command_pending") or {}
        if record.status == "unknown" and name == pending.get("name"):
            status, label, reason = "unknown", "Outcome unknown", "Reconcile the interrupted command."
        elif result:
            status = result["status"]
            label = {"unrun": "Not run", "unknown": "Outcome unknown"}.get(
                status, "Current: " + status.replace("_", " "))
            reason = result["reason"]
        elif (last and last["baseline"]
              and last.get("definition") == signature(record, name, record.commands[name])):
            status, label = "unrun", "Baseline only: " + last["status"].replace("_", " ")
            reason = "Baseline · " + last["reason"] if last["reason"] else "Only the baseline ran."
        elif last:
            status, label, reason = "unrun", "Stale", "Earlier result no longer applies."
            if last["status"] != "passed":
                outcome = "outcome unknown" if last["status"] == "unknown" else last["status"].replace("_", " ")
                label += " · " + outcome
        else:
            status, label, reason = "unrun", "Not run", "No result for this revision."
        summaries.append(dict(name=name, status=status, label=label, reason=reason))
    return summaries


def restriction(record, command):
    """Apply the current policy even when the migration has an old approval."""
    if command["permission"] not in ("allow", "ask"):
        return "Command denied in Port."
    access = record.workspace.access
    state = record.state
    if command["writes"]:
        if any(part.get("closed") for part in state.get("components", [])):
            return "A rewriting command could change a component kept closed."
        if access.write_approval == "disabled" or not any(within(record.target, root) for root in access.writable):
            return "A rewriting command needs write permission for the entire destination."
        if state.get("write_policy") != "destination":
            return "A rewriting command cannot provide per-file approval."
    return ""


def same_target(record, host):
    return (host.target.parts == record.target.parts
            and host.access.worker_identity == record.workspace.access.worker_identity)


def policy(record, name, command):
    """Describe this migration's effective permission without exposing the grant."""
    reason = restriction(record, command)
    if reason:
        return reason
    if command["permission"] == "allow":
        return "allow"
    grant = record.state.get("command_approvals", {}).get(name)
    if grant and grant == signature(record, name, command):
        return "approved"
    return "ask"


def denial(record, host, name, command, ask, *, baseline=False):
    """Return a reason when the operation cannot run, or empty text for approval."""
    if not same_target(record, host):
        return "Command host or destination changed."
    permission = policy(record, name, command)
    if permission not in ("allow", "ask", "approved"):
        return permission
    prompt = (f"Command {name} on {host.display_host} in {str(record.target)!r}: "
              f"{command['argv']!r} (timeout {command['timeout_seconds']}s, "
              f"output limit {command['output_limit']} bytes, writes={command['writes']}).\n"
              "Project code can access files outside the destination and directory grants. "
              "Output goes to the model. Approve for this migration?")
    if redact(prompt, credential_values(host.credentials)) != prompt:
        return "Cannot safely preview a command containing credentials."
    if permission != "ask":
        return ""
    if not ask:
        return "Execution approval required."
    digest = signature(record, name, command)
    if ask(Prompt("command", prompt)).strip().lower() != "yes":
        return "Developer declined execution."
    if (not same_target(record, host) or digest != signature(record, name, host.commands.get(name))
            or restriction(record, host.commands[name])):
        return "Command changed during approval."
    # Setup commits the grants together with the write policy. During execution,
    # the dispatch checkpoint persists the grant before the command can start.
    record.state.setdefault("command_approvals", {})[name] = digest
    if baseline and record.state.get("files"):
        changes.observe(record, host)
        if record.state.get("revision", 0):
            return "Destination already edited."
    return ""


def approve(record, host, ask):
    """Collect migration approvals before unattended execution."""
    for name, command in host.commands.items():
        reason = denial(record, host, name, command, ask)
        if reason:
            progress(f"{name}: {reason}")


def compare(result, before):
    if result["status"] == "passed":
        return "Passed."
    if result["status"] != "failed":
        return "No conclusive comparison."
    if before and result["name"] == before["name"] and result["definition"] == before.get("definition"):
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


def reconcile(record, ask, *, refresh=None):
    """Account for a lost reply without ever retrying the original operation."""
    pending = record.state.get("command_pending")
    if not pending:
        return True
    if record.status == "pending":
        if refresh:
            refresh()
        record.cancel_pending("command_pending")
        return True
    prompt = (f"Outcome of {pending['name']} unknown. Check the destination and any running "
              "processes.")
    if not ask or ask(Prompt("reconcile", prompt)).strip().lower() != "yes":
        return False
    # Publish the acknowledgement and observed destination in the same checkpoint.
    if refresh:
        refresh()
    pending.update(status="unknown", reason="Outcome unknown. Developer acknowledged.")
    finish(record, pending)
    return True


def masked_output(result, host, secrets):
    """Mask full captures before taking excerpts, including on a later resume."""
    values = set(credential_values(host.credentials)).union(secrets)
    return redact(result["output"], sorted(values - {""}, key=len, reverse=True))


def perform(record, host, name, ask, *, before, expected=None, secrets=()):
    state = record.state
    command = host.commands.get(name)
    if state.get("command_pending") or record.status in ("pending", "unknown"):
        raise WorkspaceError("Reconcile the prior command before running another.")
    if state.get("mode") == "unattended":
        ask = None
    result = dict(name=name, component=state.get("current", ""), revision=state.get("revision", 0),
                  definition=expected or signature(record, name, command),
                  writes=bool(command and command["writes"]),
                  status="unrun", output="", seconds=0, returncode=None, comparison="", baseline=before,
                  truncated=False, reason="", tracked=not before)
    if before and state.get("revision", 0):
        result["reason"] = "Destination already edited."
    elif not command:
        result["reason"] = "No configured command."
    elif before and (name not in host.baseline or command["writes"]):
        result["reason"] = "No longer eligible for the Port baseline."
    elif expected and expected != signature(record, name, command):
        result["reason"] = "Command definition changed since baseline start."
    else:
        result["reason"] = denial(record, host, name, command, ask, baseline=before)
    if not result["reason"]:
        progress(f"Running {name} ({command['permission']}) on {host.display_host} in {record.target}...")
        with store.dispatch(record, f"Run {name}", "command_pending", result):
            try:
                with timed("command", name):
                    response = execution.validate_result(host.command(name))
            except KeyboardInterrupt as error:
                if not record.workspace.access.worker_identity and not isinstance(error, NotDispatched):
                    result.update(status="cancelled", reason="Interrupted locally.")
                    finish(record, result)
                raise
            except store.CommandNotSent:
                raise
            except (WorkspaceError, ValueError, RuntimeError, OSError) as error:
                raise WorkspaceError(f"Outcome of {name} unknown. Inspect the destination and running processes "
                                     f"before resuming. {error}") from error
        result.update(response)
        result["output"] = masked_output(result, host, secrets)
    finish(record, result)
    return result


def baseline(record, host, ask, *, secrets=()):
    """Freeze order and execution signatures before dispatch, including an empty list."""
    state = record.state
    if state.get("baseline_decision"):
        return True
    original = state.setdefault("baseline", {})
    if "baseline_plan" not in state:
        state["baseline_plan"] = [[name, signature(record, name, host.commands[name])]
                                  for name in host.baseline]
        record.save()
    host.stage("baseline")
    for name, digest in state["baseline_plan"]:
        if name not in original:
            # A previous operation or a manual edit during a pause may have changed a target.
            changes.observe(record, host, changes.check_targets(record))
            perform(record, host, name, ask, before=True, expected=digest, secrets=secrets)
    failures = [r for r in original.values() if r["status"] not in ("passed", "unrun")]
    if failures and state.get("mode") != "unattended":
        for result in failures:
            progress(f"Baseline {result['name']} {result['status']}: {masked_output(result, host, secrets)!r}")
        if ask(Prompt("failures", "Continue with these baseline failures?")).strip().lower() != "yes":
            return False
    state["baseline_decision"] = True
    record.save()
    return True


def run(record, host, name, ask, *, secrets=()):
    """The model can select a configured operation by name, with no options."""
    if name not in host.commands:
        raise ValueError("Unknown port command.")
    if not record.state.get("baseline_decision"):
        raise ValueError("Complete baseline checks before running commands.")
    if host.current not in ("conversion", "repair"):
        raise ValueError("Port commands require a conversion or repair.")
    changes.observe(record, host, changes.check_targets(record))
    result = perform(record, host, name, ask, before=False, secrets=secrets)
    changes.observe(record, host)
    # Digests are for approval and baseline identity, not diagnostic evidence.
    reply = {k: result[k] for k in ("name", "component", "revision", "writes", "status", "seconds",
                                    "returncode", "comparison", "baseline", "truncated", "reason", "tracked")}
    reply["result_id"] = record.check_id(len(record.state["checks"]) - 1)
    reply["output"] = masked_output(result, host, secrets)
    return json.dumps(reply, ensure_ascii=False)


def saved_results(record, *, recent=False):
    """Use distinct string (baseline) and integer (subsequent check) slots."""
    yield from record.state.get("baseline", {}).items()
    checks = record.state.get("checks", [])
    for index in range(max(0, len(checks) - 4) if recent else 0, len(checks)):
        yield index, checks[index]


def verification(record, host, secrets=(), *, include_ids=False):
    summaries = []
    remaining = 6000
    # Give recent diagnostics priority when a large baseline fills the budget.
    for slot, result in reversed(list(saved_results(record, recent=True))):
        limit = min(1000, remaining)
        tail = masked_output(result, host, secrets)[-limit:] if limit else ""
        remaining -= len(tail)
        summary = dict(name=result["name"], status=result["status"], baseline=result["baseline"],
                       current=current(record, result), revision=result["revision"],
                       comparison=result["comparison"], output_tail=tail)
        if include_ids:
            summary["result_id"] = record.check_id(slot)
        summaries.append(summary)
    return summaries[::-1]


@dataclass
class CheckOutput:
    result_id: str
    start: int = 1

    def __post_init__(self):
        if self.start < 1:
            raise ValueError("start must be a positive character number.")


class ReadCheckOutput(Tool):
    name = "read_check_output"
    description = ("Read saved output by result_id from verification or a project command without rerunning. "
                   "Start at character 1 or the previous next_start.")
    input_model = CheckOutput

    def __init__(self, record, host, secrets=()):
        self.record, self.host, self.secrets = record, host, secrets

    def execute(self, context, args):
        if self.host.current not in ("conversion", "repair"):
            raise ValueError("Check output is available only during conversion or repair.")
        for slot, result in saved_results(self.record):
            if self.record.check_id(slot) == args.result_id:
                return self.page(result, args)
        raise ValueError("Unknown result_id. Use a result_id from verification or a project command.")

    def page(self, result, args):
        record = self.record
        name, revision = result["name"], result["revision"]
        if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name)
                or type(revision) is not int or not 0 <= revision < 2**63
                or result["status"] not in ("passed", "failed", "timeout", "cancelled", "launch_error",
                                            "unknown", "unrun")
                or type(result["baseline"]) is not bool or type(result["truncated"]) is not bool
                or not isinstance(result["output"], str)):
            raise ValueError("Invalid saved check result.")
        definition = result.get("definition")
        if not definition:
            command = "unknown"
        elif name not in record.commands:
            command = "unconfigured" if definition == signature(record, name, None) else "removed"
        elif definition != signature(record, name, record.commands[name]):
            command = "changed"
        else:
            command = "unchanged"
        output = masked_output(result, self.host, self.secrets)
        offset = args.start - 1
        if offset and offset >= len(output):
            raise ValueError("start is beyond the saved output. Use character 1 or next_start.")
        capture = "saved" if output else "empty"
        if result["truncated"]:
            capture = "truncated (omitted output unavailable)"
        elif not output and result["status"] not in ("passed", "failed"):
            capture = "unavailable"
        valid = current(record, result)
        page = dict(result_id=args.result_id, name=name, status=result["status"], revision=revision,
                    baseline=result["baseline"], current=valid, stale=not result["baseline"] and not valid,
                    command=command, truncated=result["truncated"], capture=capture, start=args.start)
        # Control characters can expand to six characters in JSON. Count the
        # complete serialized reply, and advance through a single long line too.
        end = min(offset + PAGE_LIMIT, len(output))
        while True:
            page.update(output=output[offset:end], next_start=end + 1 if end < len(output) else None)
            text = json.dumps(page, ensure_ascii=False)
            if len(text) <= PAGE_LIMIT:
                return text
            if end <= offset + 1:
                raise ValueError("Check metadata exceeds the page limit.")
            end -= min(len(text) - PAGE_LIMIT, (end - offset) // 2)

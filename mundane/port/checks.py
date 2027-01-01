"""Client-side execution approvals, baseline and independent check results."""

import hashlib
import json
import re
from dataclasses import dataclass

from ..access import within
from ..config import credential_values
from ..diagnostics import redact
from ..interaction import NotDispatched, progress, timed
from ..tools import PAGE_LIMIT, Tool
from ..workspace import WorkspaceError
from .questions import Prompt
from . import store


def signature(record, name, command):
    """Bind permission to this host, directory, operation and complete definition."""
    identity = [record.workspace.access.worker_identity, str(record.target), name, command]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def current(record, result):
    """Historical results cannot verify a new command or destination revision."""
    name = result["name"]
    return (record.status in ("idle", "confirmed") and not result["baseline"] and result.get("tracked", False)
            and result["revision"] == record.state.get("revision", 0)
            and name in record.commands
            and result.get("definition") == signature(record, name, record.commands[name]))


def denial(record, host, name, command, ask):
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
    location = host.settings.display_host if access.worker_identity else "local"
    prompt = (f"Command {name} on {location} in {str(record.target)!r}: "
              f"{command['argv']!r} (timeout {command['timeout_seconds']}s, writes={command['writes']}).\n"
              "Project code can access files outside the destination and directory grants. "
              f"Approve {period}?")
    if redact(prompt, credential_values(host.credentials)) != prompt:
        return "Cannot safely preview a command containing credentials."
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
            reason = denial(record, host, name, command, ask)
            if reason:
                progress(f"{name}: {reason}")


def compare(result, before):
    if result["status"] == "passed":
        return "Passed."
    if result["status"] != "failed":
        return "No conclusive comparison."
    if before and result["definition"] == before.get("definition"):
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
        record.cancel_pending("command_pending")
        return True
    prompt = (f"Outcome of {pending['name']} unknown. Check the destination and any running "
              "processes.")
    if not ask or ask(Prompt("reconcile", prompt)).strip().lower() != "yes":
        return False
    pending.update(status="unknown", reason="Outcome unknown. Developer acknowledged.")
    finish(record, pending)
    return True


def masked_output(result, host, secrets):
    """Mask full captures before taking excerpts, including on a later resume."""
    values = set(credential_values(host.credentials)).union(secrets)
    return redact(result["output"], sorted(values - {""}, key=len, reverse=True))


def perform(record, host, name, ask, *, before, secrets=()):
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
        result["reason"] = denial(record, host, name, command, ask)
    if not result["reason"]:
        progress(f"Running {name}...")
        with store.dispatch(record, f"Run {name}", "command_pending", result):
            try:
                with timed("command", name):
                    response = host.command(name)
            except KeyboardInterrupt as error:
                if not record.workspace.access.worker_identity and not isinstance(error, NotDispatched):
                    result.update(status="cancelled", reason="Interrupted locally.")
                    finish(record, result)
                raise
            except (ValueError, RuntimeError, OSError) as error:
                raise WorkspaceError(f"Check the outcome of {name} before continuing. {error}") from error
        result.update(response)
        result["output"] = masked_output(result, host, secrets)
    finish(record, result)
    return result


def baseline(record, host, ask, *, secrets=()):
    """Run configured build and test once before edits, retaining each outcome."""
    state = record.state
    if state.get("baseline_decision"):
        return True
    host.stage("baseline")
    original = state.setdefault("baseline", {})
    for name in ("build", "test"):
        if name not in original:
            perform(record, host, name, ask, before=True, secrets=secrets)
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
    result = perform(record, host, name, ask, before=False, secrets=secrets)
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
    for slot, result in saved_results(record, recent=True):
        summary = dict(name=result["name"], status=result["status"], baseline=result["baseline"],
                       current=current(record, result), revision=result["revision"],
                       comparison=result["comparison"], output_tail=masked_output(result, host, secrets)[-1000:])
        if include_ids:
            summary["result_id"] = record.check_id(slot)
        summaries.append(summary)
    return summaries


@dataclass
class CheckOutput:
    result_id: str
    start: int = 1

    def __post_init__(self):
        if self.start < 1:
            raise ValueError("start must be a positive character number.")


class ReadCheckOutput(Tool):
    name = "read_check_output"
    description = ("Read saved output by result_id from verification or run_check without rerunning. "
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
        raise ValueError("Unknown result_id. Use a result_id from verification or run_check.")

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

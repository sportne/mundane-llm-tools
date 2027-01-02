"""A browser controller for the port package's locked checkpoints and workflow."""

import secrets
from dataclasses import replace

from .. import interaction
from ..config import credential_values
from ..diagnostics import redact
from ..port import checks, planning, report, store
from ..port.changes import observe
from ..port.cli import settings_for_run
from ..port.status import paused_recovery, recovery
from ..port.workflow import ReviewPaused, Workflow
from .operations import ERRORS


PAUSE_STEPS = {
    "goal": "migration goal", "tests": "test strategy", "text": "clarification",
    "dryRun": "plan editing", "plan": "plan approval", "mode": "run mode",
    "writes": "write policy", "destination": "directory approval", "command": "command approval",
    "failures": "baseline failures", "reconcile": "command reconciliation", "recover": "save recovery",
    "retry": "retry instructions", "correction": "correction approval", "reopen": "component selection",
}


def next_component(state):
    """Skip components that conversion would defer without a turn."""
    complete = {part["id"] for part in state["components"] if part["status"] == "complete"}
    for part in state["components"]:
        if (not part["excluded"] and part["status"] in ("pending", "converting", "review")
                and (not part.get("closed") or part["status"] == "review")
                and complete.issuperset(part["depends"])):
            return part["id"]


def checkpoint_step(state, task):
    if not state.get("approved"):
        return "planning"
    if not state.get("baseline_decision"):
        return "baseline checks"
    if task == "instruct":
        return "instruction assessment"
    if task == "repair" or "repair" in state:
        return "repair"
    return next_component(state) or "final review"


def valid_request(data):
    task = data.get("task")
    fields = {"action", "revision", "task"}
    if task == "list":
        return data.keys() == fields
    if task not in ("create", "open", "plan", "resume", "reapprove", "reconcile", "repair", "instruct"):
        return False
    fields.add("name")
    if task == "create":
        fields.update(("source", "target"))
    if task in ("instruct", "repair"):
        fields.add("text")
    return data.keys() == fields and all(
        isinstance(data[k], str) and data[k].strip() and "\0" not in data[k]
        for k in fields - {"revision"})


def details(record):
    # Do not serialize the checkpoint. It contains full file contents, pending
    # edits, command digests and other data that the dashboard does not need.
    state = record.state
    verification = checks.rows(record)
    policies = {name: checks.policy(record, name, cmd) for name, cmd in record.commands.items()}
    if state.get("mode") == "unattended":
        for name, policy in policies.items():
            if policy == "ask":
                policies[name] = "Skipped until approved for this migration."
    results = []
    for check in [*state.get("baseline", {}).values(), *state.get("checks", [])]:
        fields = ("name", "status", "reason", "comparison", "baseline", "revision", "output")
        results.append(dict({k: check[k] for k in fields}, current=checks.current(record, check)))
    parts = []
    for item in state.get("components", []):
        fields = ("id", "description", "status", "sources", "targets", "depends", "excluded", "reason", "summary", "closed")
        parts.append({k: item[k] for k in fields if k in item})
    return dict(name=record.name, source=str(record.source), target=str(record.target),
                baseline=checks.baseline_names(record), commandPolicy=policies,
                checkpoint=record.status, operation=record.operation, updated=record.updated,
                tests=state.get("tests"), gaps=state.get("gaps", []), recommendations=state.get("recommendations", []),
                objective=state.get("objective"), mode=state.get("mode"), policy=state.get("write_policy"),
                approved=state.get("approved", False), components=parts, checks=results, verification=verification,
                repairPending="repair" in state,
                recovery=recovery(record),
                final=state.get("final", {}).get("status"), report=report.render(record, verification=verification))


class MigrationActions:
    """Run migrations on the same queue as other jobs, with a separate scoped host."""

    host = None
    record = None
    paused_at = ""
    resume_task = None

    def configure_migrations(self, host, run_settings=None):
        access = host.access
        if replace(access, approve=None, history_days=0) != replace(
                self.context, approve=None, history_days=0, agents=access.agents):
            raise ValueError("Migration workspace or permissions differ from chat. Restart with one configuration.")
        self.reviewer, self.retries = run_settings or settings_for_run({})
        self.host = host
        self.credentials[:] = sorted(set(self.credentials).union(credential_values(host.credentials)),
                                     key=len, reverse=True)
        self.info.update(self.workspace_labels(access))
        self.info.update(withPort=True, baseline=list(host.baseline),
                         commands={name: dict(permission=cmd["permission"], writes=cmd["writes"])
                                   for name, cmd in host.commands.items()},
                         migrations=self.choices(), portResult=None, portConnection=self.port_connection())

    def port_connection(self):
        if self.host and self.host.access.worker_identity:
            return self.connection_status(self.host)

    def choices(self):
        return [dict(name=name, done=done, total=total)
                for _, name, done, total in store.choices(self.host)
                if redact(name, self.credentials) == name]

    def publish(self, record):
        view = redact(details(record), self.credentials) if record else None
        with self.lock:
            if self.info.get("migration") != view:
                self.info["migration"] = view
                self.revision += 1
                self.info["migrationRevision"] = self.revision

    def snapshot(self, after=-1, seen=0):
        with self.lock:
            status = self.port_connection()
            if status != self.info.get("portConnection"):
                self.info["portConnection"] = status
                self.revision += 1
            state = super().snapshot(after, seen)
            if state and after >= state.get("migrationRevision", 0):
                # The tab already has this checkpoint, including its large check outputs.
                state.pop("migration", None)
            return state

    def progress(self, text, tool=None):
        last = self.info.get("migration")
        if self.record and (not last or last["name"] != self.record.name or last["updated"] != self.record.updated):
            self.publish(self.record)
        super().progress(text, tool)

    # The workflow supplies the kind of question and any allowed choices. port-prompts.js
    # picks the corresponding controls and sends the answer to /api/reply.
    def ask_migration(self, prompt):
        self.publish(self.record)
        text = redact(prompt.text, self.credentials)
        if prompt.kind == "command" and text != prompt.text:
            raise ValueError("Cannot preview this command without exposing a credential.")
        item = dict(id=secrets.token_urlsafe(24), turn=self.sequence, kind=prompt.kind, prompt=text)
        if prompt.kind == "plan":
            # graph also updates gaps. Never write display changes to the checkpoint.
            item["errors"] = redact(planning.graph(self.record.state.copy()), self.credentials)
        if prompt.kind == "continue":
            item["next"] = redact(next_component(self.record.state), self.credentials)
        if prompt.eligible is not None:
            item["eligible"] = redact(prompt.eligible, self.credentials)
        value = self.wait_reply(item).strip()
        if value == "/pause":
            raise interaction.Cancelled
        return value

    def wait_reply(self, preview):
        if self.active["action"] != "port":
            return super().wait_reply(preview)
        # Retain only the interrupted step, never a decision, diff or approval token.
        kind = preview.get("kind")
        if "path" in preview:
            change = "dependency" if preview.get("dependency") else "file"
            self.paused_at = f"{change} approval for {preview['path']}"
        elif kind == "continue":
            self.paused_at = "before " + (preview["next"] or "final review")
        else:
            self.paused_at = PAUSE_STEPS.get(kind, "setup")
        value = super().wait_reply(preview)
        if value != "/pause" and not (kind in ("continue", "failures", "reconcile", "recover") and value == "no"):
            self.paused_at = ""
        return value

    def migrate(self, task, data):
        name = data["name"]
        if redact(name, self.credentials) != name:
            raise ValueError("Choose a migration name without credentials.")
        if task == "create":
            context = store.create(self.host, name, data["source"], data["target"], before_create=self.commit)
        else:
            context = store.resume(self.host, name)
        # The tab can stay open while another process edits the checkpoint. Once the store
        # has locked it, check that the user saw the version we are about to run.
        with context as record:
            if task not in ("create", "open"):
                last = self.info.get("migration")
                if not last or last["name"] != name or last["updated"] != record.updated:
                    raise ValueError("Reopen the migration to see its latest checkpoint.")
                # Only replace the paused action once its checkpoint is ready.
                # A failed retry must not turn reapproval into ordinary conversion.
                self.paused_at = ""
                self.resume_task = task
            self.record = record
            worker = None
            try:
                if task in ("open", "plan") and record.state.get("files") and record.status in ("idle", "confirmed"):
                    observe(record, self.host)
                if task in ("open", "create"):
                    return
                # The same workflow runs in the terminal. Here ask_migration displays questions
                # in the dashboard and self.approve opens the shared file preview.
                worker = Workflow(record, self.host, self.client, self.reviewer, self.ask_migration,
                                  self.retries, approve_edit=self.approve)
                text = redact(data.get("text"), self.credentials)
                worker.run(dry_run=task == "plan", instruction=text if task == "instruct" else None,
                           diagnostics=text if task == "repair" else None, reapprove=task == "reapprove",
                           reconcile=task == "reconcile")
            except ReviewPaused as reason:
                self.paused_at = str(reason)
            except interaction.Cancelled:
                if task not in ("create", "open"):
                    self.paused_at = self.paused_at or checkpoint_step(record.state, task)
                raise
            finally:
                # A prompt can preview decisions that were never committed.
                if worker and worker.reapproved:
                    self.resume_task = "resume"
                self.record = None
                saved = None
                try:
                    if record.restore_state():
                        saved = record
                finally:
                    self.publish(saved)

    def execute_port(self, data):
        result = dict(action="port", id=self.sequence)
        rows = self.info["migrations"]
        task = data["task"]
        browsing = task in ("create", "open", "list")
        previous = (self.info.get("migration") or {}).get("name")
        previous_task = self.resume_task
        if not browsing:
            self.resume_task = None  # Set after checkpoint validation, or on early cancellation.
        try:
            # The migration worker has a separate connection to the same files.
            # Only browsing and dry-run planning cannot change the project.
            if not browsing and task != "plan" and self.remote:
                self.host.require_settled()
                if self.remote.uncertain:
                    raise ValueError("Verify the uncertain save in Chat with read_file on "
                                     f"{self.remote.uncertain!r} before continuing the migration.")
            interaction.check_cancelled()
            if self.port_connection() == "Disconnected":
                self.host.reconnect()
                interaction.check_cancelled()
            if task != "list":
                self.migrate(task, data)
            if task != "create":  # Creation commits after checking the roots.
                self.commit()
            if task in ("open", "create"):
                self.paused_at = ""
            result["message"] = {"list": "Migrations refreshed.", "create": "Migration created.",
                                 "open": "Checkpoint loaded.", "plan": "Plan saved."}.get(task, "Checkpoint saved.")
        except interaction.Cancelled:
            if browsing:
                result["message"] = "Paused before creating the migration." if task == "create" else "Paused."
            elif self.resume_task is None:
                self.resume_task = task
                self.paused_at = "saved checkpoint"
            else:
                self.paused_at = self.paused_at or "saved checkpoint"
        except ERRORS as exc:
            result["error"] = str(exc)
            if self.resume_task == task and task in ("repair", "instruct", "reapprove"):
                self.paused_at = self.paused_at or "saved checkpoint"
        except (KeyError, TypeError, IndexError, OverflowError):
            result["error"] = "Invalid migration checkpoint. Check saved data before reopening."
        if not browsing and self.resume_task is None:
            self.resume_task = previous_task  # Failed before validating the selected checkpoint.
        selected = self.info.get("migration") or {}
        if selected.get("name") != previous:
            self.paused_at = ""
        if self.paused_at:
            if not browsing and "error" not in result:
                result["message"] = f"Paused · {self.paused_at}"
            result["pausedTask"] = self.resume_task
            if "recovery" in selected:
                result["recovery"] = paused_recovery(selected["recovery"], self.resume_task,
                                                     selected["repairPending"])
        if not self.stop.is_set() and self.port_connection() != "Disconnected":
            try:
                rows = self.choices()
            except interaction.Cancelled:
                pass
            except ERRORS as exc:
                result.setdefault("error", f"Cannot refresh migrations. {exc}")
        with self.lock:
            result["events"] = self.active["events"]
            result["eventStart"] = self.active.get("eventStart", 0)
            self.info["migrations"] = rows
            self.finish(result)
            self.info["portResult"] = self.result

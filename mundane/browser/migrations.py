"""A browser controller for the port package's locked checkpoints and workflow."""

import secrets

from .. import interaction
from ..config import credential_values
from ..diagnostics import redact
from ..port import checks, report, store
from ..port.changes import observe
from ..port.cli import settings_for_run
from ..port.workflow import Workflow
from .operations import ERRORS, Operations


def valid_request(data):
    task = data.get("task")
    fields = {"action", "revision", "task"}
    if task == "list":
        return data.keys() == fields
    if task not in ("create", "open", "plan", "resume", "reapprove", "repair", "instruct"):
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
    results = []
    for check in [*state.get("baseline", {}).values(), *state.get("checks", [])]:
        fields = ("name", "status", "reason", "comparison", "baseline", "revision", "output")
        results.append(dict({k: check[k] for k in fields}, current=checks.current(record, check)))
    parts = []
    for item in state.get("components", []):
        fields = ("id", "description", "status", "sources", "targets", "depends", "excluded", "reason", "summary", "closed")
        parts.append({k: item[k] for k in fields if k in item})
    return dict(name=record.name, source=str(record.source), target=str(record.target),
                checkpoint=record.status, operation=record.operation, updated=record.updated,
                tests=state.get("tests"), gaps=state.get("gaps", []), recommendations=state.get("recommendations", []),
                objective=state.get("objective"), mode=state.get("mode"), policy=state.get("write_policy"),
                approved=state.get("approved", False), components=parts, checks=results,
                final=state.get("final", {}).get("status"), report=report.render(record))


class Dashboard(Operations):
    port = True
    record = None

    def __init__(self, client, host, options):
        super().__init__(client)
        self.reviewer, self.policy, self.retries = settings_for_run(options)
        self.host = host
        access = host.access
        if access.ssh_host:
            self.remote = host
        self.credentials = [*self.credentials, *credential_values(host.credentials)]
        self.info = dict(port=True, host=access.ssh_host, name=access.workspace.name,
                         workspace=str(access.workspace), model=client.model.name if client else None,
                         execution=self.policy, commands=list(host.commands), migrations=self.choices())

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

    def ask(self, prompt):
        self.publish(self.record)
        text = redact(prompt.text, self.credentials)
        if prompt.kind == "command" and text != prompt.text:
            raise ValueError("Cannot preview this command without exposing a credential.")
        item = dict(id=secrets.token_urlsafe(24), turn=self.sequence, kind=prompt.kind, prompt=text)
        if prompt.eligible is not None:
            item["eligible"] = redact(prompt.eligible, self.credentials)
        value = self.wait_reply(item).strip()
        if value == "/pause":
            raise interaction.Cancelled
        return value

    def migrate(self, task, data):
        name = data["name"]
        if redact(name, self.credentials) != name:
            raise ValueError("Choose a migration name without credentials.")
        if task == "create":
            context = store.create(self.host, name, data["source"], data["target"], before_create=self.commit)
        else:
            context = store.resume(self.host, name)
        with context as record:
            if task not in ("create", "open"):
                last = self.info.get("migration")
                if not last or last["name"] != name or last["updated"] != record.updated:
                    raise ValueError("Reopen the migration to see its latest checkpoint.")
                if not self.client:
                    raise ValueError("Configure a model to run a migration.")
            self.record = record
            try:
                if task in ("open", "plan") and record.state.get("files") and record.status in ("idle", "confirmed"):
                    observe(record, self.host)
                if task in ("open", "create"):
                    return
                record.state["execution_approval"] = self.policy
                worker = Workflow(record, self.host, self.client, self.reviewer, self.ask,
                                  self.retries, approve_edit=self.approve)
                text = redact(data.get("text"), self.credentials)
                worker.run(dry_run=task == "plan", instruction=text if task == "instruct" else None,
                           diagnostics=text if task == "repair" else None, reapprove=task == "reapprove")
            finally:
                # A prompt can preview decisions that were never committed.
                self.record = None
                saved = None
                try:
                    if record.restore_state():
                        saved = record
                finally:
                    self.publish(saved)

    def execute(self, data):
        result = dict(action="port", id=self.sequence)
        rows = self.info["migrations"]
        try:
            interaction.check_cancelled()
            if self.remote and self.connection() != "Connected":
                self.remote.reconnect()
                interaction.check_cancelled()
            task = data["task"]
            if task != "list":
                self.migrate(task, data)
            if task != "create":  # Creation commits after checking the roots.
                self.commit()
            result["message"] = {"list": "Migrations refreshed.", "create": "Migration created.",
                                 "open": "Checkpoint loaded.", "plan": "Plan saved."}.get(task, "Checkpoint saved.")
        except interaction.Cancelled:
            result["message"] = ("Paused before creating the migration." if data["task"] == "create" else
                                 "Paused. Reopen the saved checkpoint to continue.")
        except ERRORS as exc:
            result["error"] = str(exc)
        except (KeyError, TypeError, IndexError, OverflowError):
            result["error"] = "Invalid migration checkpoint. Check saved data before reopening."
        if not self.stop.is_set() and (not self.remote or self.connection() == "Connected"):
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

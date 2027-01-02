"""Drive one saved migration with fresh, stage-specific model turns."""

import json

from ..agent import run_turn, system_message
from ..client import Client, ContextTooLarge
from ..prompts import PORT_CHANGE, PORT_REVIEW
from ..interaction import progress, show_answer
from ..tools import ProjectCommand, tool_map
from . import checks, planning
from .changes import SaveTarget, observe, recover, refresh_files
from .questions import Prompt
from .submissions import SubmitConversion, SubmitPlan, SubmitReview, review_text
from .tools import read_tools


def validate_commands(names):
    """Check the complete registry before permissions or stage filters hide a collision."""
    commands = (ProjectCommand(name, "", None) for name in names)
    tool_map([*read_tools("conversion").values(), SaveTarget, checks.ReadCheckOutput,
              SubmitPlan, SubmitReview, SubmitConversion, *commands])


def choose(ask, prompt, options):
    while True:
        value = ask(prompt).lower() or options[0]
        if value in options:
            return value
        show_answer("Choose " + ", ".join(options))


class ReviewPaused(Exception):
    """The saved migration needs a fresh review before continuing."""


class Workflow:
    """Resume from saved component states with a fresh conversation per stage.

    A successful conversion advances to review. A component is complete
    when review finds no issues and its targets exist. Verification
    results are tracked separately for each destination revision.
    """

    def __init__(self, record, host, client, review_model, ask, retries, *, approve_edit=None):
        self.approve_edit = approve_edit
        self.record = record
        self.state = record.state
        self.host = host
        self.client = client
        self.review_model = review_model
        self.ask = ask
        self.retries = retries
        self.reviewer = None
        self.reapproved = False

    def turn(self, prompt, task, *, stage="planning", save=None):
        """Only conversion and repair turns can receive side-effect tools."""
        record, state = self.record, self.state
        self.host.stage(stage)
        workspace = record.workspace
        definitions = list(workspace.tools.values())
        client = self.client
        if stage == "review" and self.review_model:
            if not self.reviewer:
                self.reviewer = Client(self.review_model, client.diagnostics, budget=client.budget)
            client = self.reviewer
        secrets = client.diagnostics.secrets
        if stage == "planning":
            submission = SubmitPlan(record)
        elif stage == "review":
            submission = SubmitReview()
        elif stage in ("conversion", "repair"):
            submission = SubmitConversion()
            if save:
                definitions.append(save)

            def run(name):
                return checks.run(record, self.host, name, self.ask, secrets=secrets)

            for name, command in self.host.commands.items():
                if checks.restriction(record, command):
                    continue
                if state.get("mode") == "unattended" and checks.denial(record, self.host, name, command, None):
                    continue
                definitions.append(ProjectCommand(name, command["description"], run))
            if self.host.commands or state.get("checks") or state.get("baseline"):
                definitions.append(checks.ReadCheckOutput(record, self.host, secrets))
        else:
            raise ValueError(f"No model turn for stage {stage!r}.")
        tools = tool_map([*definitions, submission])
        access = workspace.access
        scope = {"source": record.source.relative_to(access.workspace).as_posix(),
                 "destination": record.target.relative_to(access.workspace).as_posix(),
                 "readable": access.relative_roots(access.readable)}
        if stage != "planning":
            scope.update(objective=state["objective"], decisions=state["decisions"],
                         tests=planning.STRATEGIES[state["tests"]], gaps=state["gaps"],
                         revision=state["revision"], recent_changes=state.get("changes", [])[-10:],
                         external_edits=list(state.get("manual", {}).items())[-4:],
                         verification=checks.verification(record, self.host, secrets,
                                                          include_ids="read_check_output" in tools))
        messages = [system_message(client.model, prompt, tools),
                    {"role": "user", "content": json.dumps(scope, ensure_ascii=False) + "\n" + task}]
        return run_turn(client, messages, tools, workspace.context, base_prompt=prompt, submission=submission)

    def approve(self):
        """Choose how often to pause and which writes require a preview.

        Destination approval covers the saved writable roots. Dependency
        changes and command execution have their own approval rules.
        """
        state = self.state
        access = self.record.workspace.access
        if access.write_approval == "disabled" or not access.writable:
            raise ValueError("Conversion needs destination write access. Plan saved.")
        mode = choose(self.ask, Prompt("mode", "Mode [guided] (guided, automatic, unattended):"),
                      ("guided", "automatic", "unattended"))
        policy = choose(self.ask, Prompt("writes", "Write approval [file] (file, destination):"),
                        ("file", "destination"))
        if policy == "destination":
            roots = access.relative_roots(access.writable)
            if self.ask(Prompt("destination", f"Approve writes across {roots!r} for this migration?")) != "yes":
                return False
            state["write_roots"] = roots
        state.update(mode=mode, write_policy=policy)
        state.setdefault("revision", 0)
        state.setdefault("current", "")
        if mode == "unattended":
            checks.approve(self.record, self.host, self.ask)
        state["approved"] = True
        return True

    def change(self, item, request, stage="conversion"):
        state = self.state
        state["current"] = item["id"]
        progress(f"{stage.title()} — {item['id']}")
        observe(self.record, self.host, item["targets"])
        tool = SaveTarget(self.record, self.host, self.ask, self.editable_targets(item["targets"]), item,
                          approve=self.approve_edit)
        task = request + "\n" + json.dumps(dict(item, targets=tool.targets), ensure_ascii=False)
        result = self.turn(PORT_CHANGE, task, stage=stage, save=tool)
        reply = result["status"].upper() + " " + result["summary"]
        for risk in result["risks"]:
            reply += "\nRisk: " + risk
        show_answer(reply)
        if tool.refusals:
            return False, "\n".join(tool.refusals.values())
        if result["status"] == "blocked":
            return False, reply
        if not item["id"].startswith("@") and any(state["files"][path] is None for path in item["targets"]):
            return False, "Planned destination files are missing."
        return True, reply

    def check_revision(self, paths=()):
        if refresh_files(self.record, self.host, paths):
            self.record.save()
            raise ReviewPaused("Destination files changed. Resume to review the updated files.")

    def fresh_review(self, item):
        """Record one model assessment against the current destination revision."""
        state = self.state
        task = "Review " + json.dumps(review_scope(item), ensure_ascii=False)
        if item["id"] == "@final":
            task += "\nFinal review of all components:\n" + json.dumps(
                [review_scope(part) for part in state["components"]])
        elif item["id"] == "@repair":
            task += "\nCheck against the external diagnostic evidence:\n" + item["diagnostics"]
        progress(f"Review — {item['id']}")
        review = self.turn(PORT_REVIEW, task, stage="review")
        if item["id"] == "@repair":
            # The saved diagnostics fit this turn. Clear the rejection before
            # checkpointing a finding or pausing for a correction.
            item.pop("context_rejected", None)
        # Check the same files used for the existence check below. Integration
        # also depends on tracked files outside its editable targets.
        self.check_revision(() if item["id"] == "@final" else item["targets"])
        reply = review_text(review)
        state.setdefault("reviews", []).append(dict(id=item["id"], result=reply, **review,
                                                     revision=state["revision"]))
        item["finding"] = reply
        return reply, bool(review["findings"])

    def review(self, item, stage="conversion"):
        """Checkpoint findings before requesting a correction or starting another turn."""
        state = self.state
        while True:
            # A command in a later component or an integration correction
            # can reopen a component the conversion loop already passed.
            if item["id"] == "@final" and any(part["status"] == "review" for part in state["components"]):
                self.record.save()
                raise ReviewPaused("Resume to review rewritten components before integration.")
            # A paused approval belongs to the reviewed revision. An intervening
            # edit requires a fresh review and does not count as a failed fix.
            pending = item.get("pending_correction")
            previous = item.get("finding") if pending is None else None
            if pending == state["revision"]:
                reply = item["finding"]
                needs_fix = True  # Only actionable findings pause for approval.
            else:
                reply, needs_fix = self.fresh_review(item)
            item.pop("pending_correction", None)
            show_answer(reply)
            if not needs_fix:
                # A correction can be interrupted after a failed save but before
                # change() checks its results. A fresh review cannot clear it.
                if item.get("failed_edits"):
                    item["reason"] = "\n".join(item["failed_edits"].values())
                    break
                missing = [path for path in item["targets"] if state["files"][path] is None]
                if missing:
                    item["reason"] = "Missing destination files: " + ", ".join(missing)
                    break
                item.pop("reason", None)
                item["status"] = "complete"
                break
            if (item.get("attempts", 0) >= self.retries
                    or not self.editable_targets(item["targets"])):
                item["reason"] = reply or "No review result."
                break
            if previous == reply and item.get("attempts"):
                item["reason"] = "Repeated finding. " + reply
                break
            if state["mode"] == "guided":
                item["pending_correction"] = state["revision"]
                self.record.save()
                answer = self.ask(Prompt("correction", "Apply a correction?"))
                self.check_revision()
                del item["pending_correction"]
                if answer != "yes":
                    item["reason"] = "Correction declined. " + reply
                    break
            item["attempts"] = item.get("attempts", 0) + 1
            before = state["revision"]
            self.record.save()
            ok, summary = self.change(item, "Correct the review findings. " + reply, stage)
            state.setdefault("repairs", []).append(f"{item['id']} attempt {item['attempts']}: {summary}")
            if not ok or state["revision"] == before:
                item["reason"] = "Correction incomplete or no progress. " + summary
                break
            item["summary"] = summary
        if item.get("reason"):
            item["status"] = "unresolved"
        self.record.save()

    def editable_targets(self, paths):
        """Respect closed components even when another component shares a file."""
        path_type = type(self.record.target)
        closed = {path_type(path) for item in self.state["components"] if item.get("closed")
                  for path in item["targets"]}
        return [path for path in dict.fromkeys(paths) if path_type(path) not in closed]

    def active_targets(self):
        return self.editable_targets(path for c in self.state["components"]
                                     if not c["excluded"] and c["status"] not in ("pending", "blocked")
                                     for path in c["targets"])

    def instructions(self, text):
        state = self.state
        impact = self.turn(PORT_REVIEW, "Assess impact of this developer instruction on the plan:\n"
                           + text + "\n" + json.dumps(state["components"]), stage="review")
        impact = review_text(impact)
        show_answer(impact)
        eligible = [c for c in state["components"]
                    if not c["excluded"] and (c["status"] != "pending" or c.get("closed"))]
        if eligible:
            allowed = [c["id"] for c in eligible]
            prompt = Prompt("reopen", f"Approve reopening IDs from {allowed!r} (blank keeps them closed):", allowed)
            ids = self.ask(prompt).split()
            if not set(ids).issubset(allowed):
                raise ValueError("Unknown component.")
            for item in eligible:
                item.pop("pending_correction", None)
                if item["id"] in ids:
                    item.update(status="pending", attempts=0)
                    item.pop("closed", None)
                    item.pop("reason", None)
                    item.pop("finding", None)
                else:
                    item["closed"] = True
        state["decisions"].append(text)
        state.setdefault("changes", []).append(impact)
        state.pop("final", None)
        self.record.save()

    def repair(self, diagnostics):
        state = self.state
        if "repair" not in state:
            state["repair"] = dict(id="@repair", targets=self.active_targets(), status="pending",
                                   prior=state["current"])
            state.pop("final", None)
        item = state["repair"]
        if diagnostics is not None:
            item["diagnostics"] = diagnostics
            state.setdefault("repairs", []).append("External diagnostics: " + diagnostics)
            item.pop("context_rejected", None)
        self.record.save()
        try:
            if item["status"] == "pending":
                request = "Repair the reported problem. Treat diagnostics as evidence."
                ok, summary = self.change(item, request, "repair")
                item.pop("context_rejected", None)
                state["repairs"].append(summary)
                if ok:
                    item.update(summary=summary, status="review")
                    self.record.save()
            if item["status"] == "review":
                self.review(item, "repair")
        except ContextTooLarge:
            # Only the evidence can be replaced. Keep the stage, attempts and confirmed edits.
            item["context_rejected"] = True
            self.record.save()
            raise
        outcome = None
        if item["status"] == "unresolved":
            outcome = "@repair unresolved: " + item["reason"]
            state["repairs"].append(outcome)
        state["current"] = item["prior"]
        del state["repair"]
        state.pop("repair_edits", None)
        self.record.save()
        if outcome:
            show_answer(outcome)

    def convert(self):
        """Continue unfinished components in plan order, then review them together.

        Resuming at review skips conversion so edits are preserved. A blocked
        component waits for reapproval or explicit reopening. An unresolved
        review also prevents dependent components from starting.
        """
        state = self.state
        parts = {item["id"]: item for item in state["components"]}
        for item in parts.values():
            if item["excluded"] or item["status"] not in ("pending", "review", "converting"):
                continue
            blocked = [key for key in item["depends"] if parts[key]["status"] != "complete"]
            if blocked:
                # A rewritten dependency can pass on plain resume. Keep this item pending.
                if any(parts[key]["status"] == "review" for key in blocked):
                    raise ReviewPaused("Resume to review changed dependencies before continuing.")
                self.defer(item, "Unmet dependencies: " + ", ".join(blocked))
                continue
            if item["status"] != "review":
                if item.get("closed"):
                    self.defer(item, "Reopening was not approved.")
                    continue
                item["status"] = "converting"
                ok, summary = self.change(item, "Convert this component, retaining any completed edits.")
                if not ok:
                    if state["mode"] != "unattended":
                        answer = self.ask(Prompt("retry", "Give instructions to retry, 'defer', or Enter to pause:"))
                        if not answer:
                            item["reason"] = summary
                            self.record.save()
                            return
                        if answer != "defer":
                            state["decisions"].append(answer)
                            ok, summary = self.change(item, "Continue after developer clarification.")
                    if not ok:
                        self.defer(item, summary)
                        continue
                item.update(status="review", summary=summary)
                self.record.save()
            self.review(item)
            if state["mode"] == "guided":
                answer = self.ask(Prompt("continue", "Continue to next component or final review?"))
                self.check_revision()
                if answer != "yes":
                    return
        final = state.setdefault("final", dict(id="@final", status="review"))
        if final["status"] == "review":
            # Reapproval can finish deferred components while resuming an interrupted review.
            final["targets"] = self.active_targets()
            self.review(final)

    def defer(self, item, reason):
        item.update(status="blocked", reason=reason)
        self.record.save()

    def run(self, *, dry_run=False, instruction=None, diagnostics=None, reapprove=False, reconcile=False):
        state = self.state
        if reconcile:
            # Reconcile only: no new approvals, commands, model turns or proposed edits.
            if state.get("command_pending"):
                checks.reconcile(self.record, self.ask, refresh=lambda: refresh_files(self.record, self.host))
            elif recover(self.record, self.host, self.ask) and state.get("files"):
                observe(self.record, self.host)
            return
        if not state.get("approved"):
            if instruction or diagnostics:
                raise ValueError("Approve the migration plan before resuming with instructions or repairs.")
            if not planning.plan(self.record, self.turn, self.ask, show_answer, dry_run=dry_run):
                return
            if not self.approve():
                return
            self.record.save()
        elif dry_run:
            show_answer(planning.display(self.record))
            return
        elif reapprove:
            show_answer(planning.display(self.record))
            if not self.approve():
                return
            for part in state["components"]:
                if part["status"] == "blocked":
                    part["status"] = "pending"
                    part.pop("reason", None)
            # Keep interrupted corrections, but a finding awaiting approval
            # predates any retried components, even if no files change.
            final = state.get("final", {})
            if final.get("status") != "review":
                state.pop("final", None)
            elif final.pop("pending_correction", None) is not None:
                final.pop("finding", None)
            self.record.save()
        # Both initial approval and a change of approvals are now committed.
        self.reapproved = reapprove
        access = self.record.workspace.access
        if access.write_approval == "disabled" or not access.writable:
            raise ValueError("Destination writes are disabled. Restore access to continue.")
        if state["write_policy"] == "destination" and access.relative_roots(access.writable) != state["write_roots"]:
            raise ValueError("Destination permissions changed. Restore the approved grants to continue.")
        ask = self.ask if reapprove or state["mode"] != "unattended" else None
        # Resolve interrupted commands and edits before treating differences
        # on disk as external changes or running any baseline commands.
        if not checks.reconcile(self.record, ask):
            progress("Command outcome unknown. Verify it, then use --resume NAME --reconcile.")
            return
        if not recover(self.record, self.host, ask):
            progress("Paused. The interrupted save remains unconfirmed.")
            return
        if not checks.baseline(self.record, self.host, self.ask, secrets=self.client.diagnostics.secrets):
            return
        observe(self.record, self.host)
        pending = state.get("repair")
        if pending and (instruction or (diagnostics and not pending.get("context_rejected"))):
            raise ValueError("Resume the interrupted repair before supplying new instructions or diagnostics.")
        if instruction:
            self.instructions(instruction)
        elif diagnostics or "repair" in state:
            self.repair(diagnostics)
        else:
            self.convert()


def review_scope(item):
    return {key: item[key] for key in ("id", "description", "sources", "targets", "depends",
                                       "excluded", "status") if key in item}

"""Recovery guidance derived from durable state, with optional unsaved UI intent."""


def recovery(record, paused=None):
    return paused_recovery(saved_recovery(record), paused, bool(record.state.get("repair")))


def saved_recovery(record):
    state = record.state
    repair = state.get("repair")
    if record.status == "unknown" and "command_pending" in state:
        return action("reconcile", "Reconcile command", "Inspect the destination and any running processes. "
                      "Acknowledge the unknown outcome before continuing; Port will not replay the command.",
                      " --reconcile")
    if record.status in ("unknown", "pending") and "pending_edit" in state:
        return action("reconcile", "Reconcile save", "Check the interrupted save before continuing.", " --reconcile")
    if repair and repair.get("context_rejected"):
        return dict(action("replace", "Replace diagnostics", "The saved repair exceeded the model's context budget. "
                           "Submit shorter diagnostics or retry after increasing the budget.",
                           " --repair - (or --repair LOG)"), retry=True)
    if repair:
        return action("resume", "Continue repair", "Continue at the saved repair stage using its diagnostics.")
    if not state.get("approved"):
        label = "Review and start" if state.get("components") else "Build and review plan"
        return action("resume", label, "Review and approve the plan before conversion.")
    final = state.get("final", {}).get("status")
    remaining = [p for p in state["components"] if not p["excluded"] and p["status"] != "complete"]
    if final in ("complete", "unresolved") and all(p["status"] in ("blocked", "unresolved") for p in remaining):
        if any(p["status"] == "unresolved" or p.get("closed") for p in remaining):
            return action("draft", "Reopen components", "Supply instructions and approve reopening affected IDs.",
                          " --instruct TEXT")
        if remaining or final == "unresolved":
            reason = "Retry deferred components." if remaining else "Retry unresolved integration review."
            return action("reapprove", "Change approvals", reason, " --reapprove")
        return action("none", "", "")
    return action("resume", "Run with saved approvals", "Continue from the checkpoint using existing approvals.")


def paused_recovery(saved, paused, repair_pending):
    """Overlay unsaved intent on the latest saved decision, not a cached pause view."""
    if paused == "plan":
        return action("plan", "Continue planning", "Continue planning without writes or checks.", " --dry-run")
    if saved["task"] in ("reconcile", "replace"):
        return saved
    if not repair_pending and paused in ("instruct", "repair"):
        text = "instructions" if paused == "instruct" else "diagnostics"
        flags = " --instruct TEXT" if paused == "instruct" else " --repair - (or --repair LOG)"
        return action("draft", "Return to draft", f"Review your {text} before submitting them to retry.", flags)
    if paused == "reapprove":
        return action("reapprove", "Change approvals", "Choose new approvals and retry deferred components.",
                      " --reapprove")
    return saved


def action(task, label, reason, flags=""):
    return dict(task=task, label=label, reason=reason, flags=flags)

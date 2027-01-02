"""Client-side approval and durable evidence for destination edits."""

import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath

from ..interaction import check_cancelled
from ..tools import Tool, source_lines
from ..tools.edits import confirm, large_diff, preview, replace_block, validate_file_text
from ..workspace import WorkspaceError
from .questions import Prompt
from . import store


def check_targets(record):
    """A command can depend on files assigned to later components."""
    targets = dict.fromkeys(record.state.get("files", {}))
    for item in record.state.get("components", ()):
        if not item["excluded"]:
            targets.update(dict.fromkeys(item["targets"]))
    return targets


def manual_excerpt(old, new):
    if large_diff(old, new) or len(old) + len(new) > 1_000_000:
        # Keep both sides near the first difference. The full destination
        # remains available through read_file.
        pos = 0
        for left, right in zip(old, new):
            if left != right:
                break
            pos += 1
        start = max(0, pos - 200)
        return (f"Large edit, excerpts at character {start + 1}.\n"
                f"Before: {old[start:start + 1400]}\nAfter: {new[start:start + 1400]}")
    diff = difflib.unified_diff(source_lines(old), source_lines(new), n=1)
    return "\n".join(diff)[:3000]


def invalidate_reviews(state, path):
    """A changed target invalidates every completed component that owns it."""
    for part in state.get("components", ()):
        if part["status"] == "complete" and path in part["targets"]:
            part["status"] = "review"


def observe_file(state, path, current):
    saved = state["files"]
    if path in saved and current != saved[path]:
        state.get("repair_edits", {}).pop(path, None)
        old = saved[path] or ""
        excerpt = manual_excerpt(old, current or "")
        detail = f"External change to {path}. Preserve it and apply relevant corrections elsewhere."
        state.setdefault("changes", []).append(detail)
        state.setdefault("manual", {})[path] = excerpt
        state["revision"] += 1
        # Only a completed integration starts a new cycle. A command may
        # rewrite files mid-correction, so keep attempts and unrelated failures.
        if final := state.get("final"):
            if final["status"] == "complete":
                del state["final"]
            else:
                final["status"] = "review"
                final.pop("reason", None)
        resolve_failure(state, path)
        invalidate_reviews(state, path)
    saved[path] = current


def refresh_files(record, host, paths=()):
    """Update tracked snapshots and report whether existing evidence changed."""
    revision = record.state.get("revision", 0)
    saved = record.state.setdefault("files", {})
    for path, current in host.observations(list(paths or saved), saved):
        observe_file(record.state, path, current)
    check_cancelled()
    return revision != record.state.get("revision", 0)


def observe(record, host, paths=()):
    """Compare tracked files with disk before continuing a migration."""
    refresh_files(record, host, paths)
    record.save()


def dependency_keys(record, path):
    """Compare existing keys with the destination host's path rules, keeping saved spellings."""
    host_path = type(record.target)
    target = host_path(path)
    return [key for key in record.state.get("pending_dependencies", {}) if host_path(key) == target]


def edit_items(state):
    return (*state.get("components", ()), state.get("repair", {}), state.get("final", {}))


def resolve_failure(state, path):
    for item in edit_items(state):
        item.get("failed_edits", {}).pop(path, None)


def note_edit(record, host, path, content):
    state = record.state
    saved = state["files"]
    changed = [path]
    if isinstance(record.target, PureWindowsPath):
        # Windows path equality can also match distinct files. Only advance
        # another spelling's snapshot if it saw the same change on disk.
        target = PureWindowsPath(path)
        for key, old in saved.items():
            if key == path or PureWindowsPath(key) != target:
                continue
            if old == saved[path] and host.read(key) == content:
                changed.append(key)
    for key in changed:
        saved[key] = content
        if receipt := state.get("pending_edit", {}).get("repair_receipt"):
            state.setdefault("repair_edits", {}).setdefault(key, []).append(receipt)
        resolve_failure(state, key)
        # Integration and repair review their own edits across components.
        if not state["current"].startswith("@"):
            invalidate_reviews(state, key)
    for key in dependency_keys(record, path):
        del state["pending_dependencies"][key]
    state["revision"] += 1
    state.setdefault("changes", []).append(f"Revision {state['revision']} — {state['current']} saved {path}")


def recover(record, host, ask=None):
    """Reconcile an interrupted save before observation can replace the original."""
    state = record.state
    edit = state.get("pending_edit")
    if not edit:
        if record.status in ("pending", "unknown"):
            raise WorkspaceError("An operation needs reconciliation before continuing.")
        return True
    path = edit["path"]
    # Older checkpoints did not record the failure alongside pending_edit.
    # Only a verified save or an accepted manual change can clear it here.
    for item in edit_items(state):
        if item.get("id") == state.get("current") and path in item.get("targets", ()):
            item.setdefault("failed_edits", {}).setdefault(path, f"{path}: Save not confirmed.")
    if record.status == "pending":
        record.cancel_pending("pending_edit")
        return True
    disk = host.read(path)
    if disk == edit["content"]:
        note_edit(record, host, path, disk)
        result = "Saved content verified on disk."
    elif disk == state["files"][path]:
        result = "Write did not change the file."
    else:
        # A partial write is indistinguishable from a manual repair. Keep both
        # versions in the unknown checkpoint until the user resolves it.
        warning = (f"The interrupted save to {path!r} may have left a partial file. "
                   "Inspect it before continuing.")
        if ask is None:
            raise WorkspaceError(f"{warning} Restore the original or proposed contents and resume, "
                                 "or use --reconcile (Reconcile save) to accept a manual repair.")
        prompt = Prompt("recover", f"{warning} Accept the current file as a manual change "
                                   "and discard the saved original and proposal?")
        if ask(prompt).strip().lower() != "yes":
            return False
        if host.read(path) != disk:
            raise WorkspaceError(f"{path!r} changed during confirmation. Resume to inspect it again.")
        # Publish the inspected contents and invalidate old checks in the same checkpoint.
        observe_file(state, path, disk)
        result = "Developer confirmed a manual change. Preserve the current file."
    state.setdefault("changes", []).append(f"{path}: {result}")
    del state["pending_edit"]
    record.confirm(result)
    return True


def dependency_change(path, original, proposed):
    """Require a separate decision for potential package/build dependency changes."""
    name = PurePosixPath(path).name.lower()
    if name.endswith((
        ".gradle", ".gradle.kts", ".versions.toml", ".cmake", ".cmake.in", ".mk", ".bzl", ".bazel",
        ".csproj", ".vcxproj", ".props", ".targets", ".pro", ".pri", ".prf", ".qbs", ".gemspec",
    )) or name in {
        "cmakelists.txt", "makefile", "gnumakefile", "meson.build", "build", "workspace",
        "vcpkg.json", "vcpkg-configuration.json", "conanfile.txt", "conanfile.py", "conan.lock",
        "pom.xml", "build.xml", "build.sbt", "gradle.lockfile", "cargo.toml", "cargo.lock", "go.mod",
        "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "gemfile", "gemfile.lock",
        "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "pipfile.lock", "poetry.lock", "uv.lock",
    } or name.startswith("requirements"):
        return True
    return any(re.search(r"\b(find_package|fetchcontent_declare|add_dependency|externalproject_add)\s*\(",
                         line, re.I) for line in set(proposed.splitlines()) - set((original or "").splitlines()))


@dataclass
class Change:
    path: str
    content: str
    old_text: str = ""
    dependency: str = ""


class SaveTarget(Tool):
    """Keep failed saves visible to the workflow even if the model reports success.

    A preexisting target can still contain the old code. Remember failures
    on planned paths across turns until a save or observed change clears them.
    """

    name = "save_target"
    description = ("Create or fill an empty planned file with content. For a nonempty file supply old_text "
                   "to replace one unique exact block with content. Declare any new third-party dependency "
                   "and rationale in dependency.")
    input_model = Change
    writes = True

    def __init__(self, record, host, ask, targets, item=None, *, approve=None):
        self.approve = approve
        self.record, self.host, self.ask, self.targets = record, host, ask, targets
        self.item = item
        self.refusals = dict(item.get("failed_edits", {})) if item else {}

    def refuse(self, path, reason, *, persist=True):
        message = f"{path}: {reason}"
        self.refusals[path] = message
        if self.item is not None and path in self.targets:
            self.item.setdefault("failed_edits", {})[path] = message
            if persist:
                self.record.save()
        return message

    def on_error(self, values, reason):
        """Remember failed edits even when decoding or validation prevented execution."""
        path = values.get("path") if isinstance(values, dict) else None
        self.refuse(path if isinstance(path, str) else self.name, reason)

    def execute(self, context, args):
        record, path = self.record, args.path
        state = record.state
        if path not in self.targets:
            raise ValueError("Choose an approved destination file for this component.")
        if state.get("pending_edit") or record.status in ("pending", "unknown"):
            raise WorkspaceError("Resume to reconcile the last operation.")
        old = self.host.read(path)
        if old != state["files"][path]:
            raise WorkspaceError(f"{path} changed. Resume to inspect the manual change.")
        receipt = None
        if state.get("current") == "@repair" and "repair" in state:
            # A replacement can still match inside its own result, even after
            # another block in the same file has been successfully edited.
            payload = json.dumps([args.old_text, args.content])
            receipt = hashlib.sha256(payload.encode()).hexdigest()
            if receipt in state.get("repair_edits", {}).get(path, ()):
                return f"Already saved this edit to {path} during this repair. Read the current file before editing."
        content = args.content
        if old:
            content = replace_block(old, args.old_text, content)
        elif args.old_text:
            raise ValueError("File is empty or absent. Omit old_text and supply its full content.")
        if old == content:
            return "No change needed."
        validate_file_text(content)
        unattended = state["mode"] == "unattended"
        keys = dependency_keys(record, path)
        key = keys[0] if keys else path
        reason = args.dependency.strip() or state.get("pending_dependencies", {}).get(key)
        if reason or dependency_change(path, old, content):
            reason = reason or "Build or dependency file change"
            # A pause or refusal must survive a retry that omits the declaration.
            # Keep the guard until this exact proposal is approved and saved.
            state.setdefault("pending_dependencies", {})[key] = reason
            record.save()
            approved = False
            if not unattended:
                if self.approve:
                    approved = self.approve(path, old, content, dependency=reason)
                else:
                    preview(path, old, content)
                    prompt = Prompt("dependency", f"{reason!r}. Approve dependency change to {path!r} (yes/no)?")
                    approved = self.ask(prompt) == "yes"
            if not approved:
                return self.refuse(path, "Dependency approval missing.")
            state["decisions"].append(f"Approved {path}: {reason}")
        if state["write_policy"] == "file" and (unattended or not (self.approve or confirm)(path, old, content)):
            return self.refuse(path, "File approval missing.")
        try:
            # Store this with the pending edit. An interruption can skip both
            # the normal result and the error handler after dispatch.
            self.refuse(path, "Save not confirmed.", persist=False)
            pending = {"path": path, "content": content}
            if receipt:
                pending["repair_receipt"] = receipt
            with store.dispatch(record, f"Save {path}", "pending_edit", pending):
                try:
                    self.host.apply(path, old, content)
                except (OSError, ValueError) as error:
                    del state["pending_edit"]
                    message = self.refuse(path, str(error), persist=False)
                    record.confirm(f"Rejected {path}: {error}")
                    return message
            note_edit(record, self.host, path, content)
            del state["pending_edit"]
            record.confirm(f"Saved {path}")
        except (ValueError, OSError, RuntimeError) as error:
            raise WorkspaceError("Checkpoint failed. Resume before continuing.") from error
        self.refusals.pop(path, None)
        return f"Saved {path}."

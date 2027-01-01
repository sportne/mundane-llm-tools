"""Collect and revise a migration plan using only scoped read tools."""

import json
import re
from graphlib import CycleError, TopologicalSorter

from ..access import protected, within
from ..config import credential_values
from ..diagnostics import redact
from ..prompts import PORT_PLAN
from . import checks
from .questions import Prompt


STRATEGIES = {"extend": "port tests and add missing coverage", "port": "port existing tests only",
              "none": "leave test creation to the developer"}


def line(value):
    return isinstance(value, str) and value.isprintable() and bool(value.strip())


def strings(obj, key):
    values = obj.get(key, [])
    if not isinstance(values, list) or not all(line(value) for value in values):
        raise ValueError(f"Expected a list of strings for {key}.")
    return list(dict.fromkeys(values))


def files(record, item, key, root):
    """Check paths lexically in the host's path flavor. Tools recheck on use."""
    access = record.workspace.access
    paths = strings(item, key)
    prefix = root.relative_to(access.workspace).as_posix() + "/"
    if not paths:
        raise ValueError(f"Component {item['id']} needs a nonempty '{key}' array of "
                         f"workspace-relative filenames starting with {prefix!r}.")
    for name in paths:
        path = access.workspace / name
        if ("\\" in name or ":" in name or name.startswith("/")
                or any(not p or p.endswith((".", " ")) or type(path)(p).is_reserved()
                       for p in name.split("/"))
                or protected(path) or not within(path, root) or path.parts == root.parts
                or not any(within(path, grant) and path.parts != grant.parts for grant in access.readable)):
            raise ValueError(f"Invalid {key} path {name!r} in {item['id']}. "
                             f"Every path in {key} must start with {prefix!r} and be within a readable grant. "
                             "Remove context-only files. Never put a destination file in sources.")
    return paths


def proposal(record, data):
    if "question" in data:
        if data.keys() != {"question"} or not line(data["question"]) or data["question"].count("?") > 1:
            raise ValueError("Return one clarification question by itself, without a plan or other fields.")
        return data
    items = data.get("components")
    if not isinstance(items, list) or not items:
        raise ValueError("Supply a nonempty components list or one question.")
    excluded = {c["id"] for c in record.state.get("components", []) if c["excluded"]}
    components = []
    ids = set()
    for item in items:
        description = item.get("description") if isinstance(item, dict) else None
        if isinstance(description, str):
            description = re.sub(r"[\r\n\t]+", " ", description)
        if not line(description):
            raise ValueError("Every component needs a nonempty description string without control characters.")
        key = item.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", key) or key in ids:
            raise ValueError("Use a unique short ID for each component.")
        ids.add(key)
        sources = files(record, item, "sources", record.source)
        targets = files(record, item, "targets", record.target)
        components.append(dict(id=key, description=description, sources=sources,
                               targets=targets, depends=strings(item, "depends"),
                               excluded=key in excluded, status="pending"))
    return dict(components=components, plan_notes=strings(data, "gaps"),
                recommendations=strings(data, "decisions"))


def graph(state):
    """Report exclusions but distinguish them from invalid references or cycles."""
    items = state["components"]
    positions = {c["id"]: i for i, c in enumerate(items) if not c["excluded"]}
    errors = [] if positions else ["Include at least one component."]
    excluded = {c["id"] for c in items if c["excluded"]}
    blocked = set()
    gaps = []
    links = TopologicalSorter()
    for item in items:
        key = item["id"]
        if item["excluded"]:
            continue
        for dep in item["depends"]:
            if dep in excluded:
                gaps.append(f"{key} requires excluded component {dep}.")
                blocked.add(key)
            elif dep not in positions:
                errors.append(f"{key} requires missing component {dep}.")
            else:
                links.add(key, dep)
                if positions[dep] > positions[key]:
                    errors.append(f"Move {dep} before {key}.")
    try:
        links.prepare()
    except CycleError as error:
        errors.append("Dependency cycle through " + " -> ".join(error.args[1]))
    if not errors:
        # A valid order already places prerequisites before their consumers.
        for item in items:
            if item["excluded"]:
                continue
            for dep in item["depends"]:
                if dep in blocked:
                    gaps.append(f"{item['id']} requires {dep}, which is blocked by an exclusion.")
                    blocked.add(item["id"])
    state["gaps"] = state.get("plan_notes", []) + gaps + errors
    return errors


def display(record):
    state = record.state
    rows = [f"Objective: {state['objective']}", f"Source: {record.source}",
            f"Destination: {record.target}", f"Tests: {STRATEGIES[state['tests']]}"]
    if record.commands or state.get("baseline_plan"):
        rows.append(f"Project commands on {record.display_host} in {record.target}:")
        for name, command in record.commands.items():
            writes = ", rewrites sources" if command["writes"] else ""
            permission = checks.policy(record, name, command)
            rows.append(f"  {name} ({permission}{writes}) — {command['description']}")
        rows.append("Baseline: " + (", ".join(checks.baseline_names(record)) or "none"))
        rows.append("Project code can access files outside directory grants. Output goes to the model.")
    for item in state["components"]:
        label = " [excluded]" if item["excluded"] else ""
        rows.append(f"{item['id']}{label}  {item['description']}")
        rows.append(f"  {', '.join(item['sources'])} -> {', '.join(item['targets'])}")
        if item["depends"]:
            rows.append("  Requires " + ", ".join(item["depends"]))
    for key, label in (("decisions", "Decision"), ("recommendations", "Proposed"), ("gaps", "Gap")):
        rows.extend(f"{label}: {note}" for note in state.get(key, []))
    return redact("\n".join(rows), credential_values(record.workspace.access.credentials))


def edit(state, command):
    action, _, value = command.partition(" ")
    action, value = action.lower(), value.strip()
    ids = value.split()
    index = {item["id"]: item for item in state["components"]}
    if action == "order" and set(ids) == index.keys() and len(ids) == len(index):
        state["components"] = [index[key] for key in ids]
    elif action in ("exclude", "include") and ids and set(ids) <= index.keys():
        for key in ids:
            index[key]["excluded"] = action == "exclude"
    elif action == "tests" and value in STRATEGIES:
        if state["tests"] != value:
            state["revision_request"] = "Update test files for this strategy: " + STRATEGIES[value]
        state["tests"] = value
    elif action == "revise" and value:
        state["revision_request"] = value
    else:
        raise ValueError("Check the action and component IDs. Order must list every ID exactly once.")


def propose(record, turn):
    """Validate the entire model proposal before replacing the saved plan."""
    state = record.state
    request = {key: state[key] for key in ("objective", "decisions", "revision_request", "components")
               if key in state}
    request["tests"] = STRATEGIES[state["tests"]]
    workspace = record.workspace.access.workspace
    source = record.source.relative_to(workspace).as_posix()
    target = record.target.relative_to(workspace).as_posix()
    task = (f"Use only {source}/ paths in sources and only {target}/ paths in targets.\n"
            "Requirements: " + json.dumps(request, ensure_ascii=False))
    update = turn(PORT_PLAN, task)
    state.update(update)
    if "components" in update:
        if state.get("revision_request"):
            state["decisions"].append(state.pop("revision_request"))
        graph(state)
    record.save()


def plan(record, turn, ask, show, *, dry_run):
    """Return true only after explicit approval outside a dry run."""
    state = record.state
    state.setdefault("decisions", [])
    if not state.get("objective"):
        objective = ask(Prompt("goal", "Describe the migration:")).strip()
        if not objective:
            return False
        state["objective"] = objective
        record.save()
    while not state.get("tests"):
        prompt = Prompt("tests", "Tests [extend] (extend coverage, port existing only, none):")
        tests = ask(prompt).strip().lower() or "extend"
        if tests in STRATEGIES:
            state["tests"] = tests
            record.save()
        else:
            show("Choose extend, port or none.")
    while True:
        if state.get("question"):
            answer = ask(Prompt("text", state["question"])).strip()
            if not answer:
                return False
            state["decisions"].append(state.pop("question") + " " + answer)
            record.save()
        if not state.get("components") or state.get("revision_request"):
            propose(record, turn)
            if state.get("question"):
                continue
        errors = graph(state)
        show(display(record))
        action = "save" if dry_run else "approve"
        try:
            prompt = f"Plan ({action}, order IDs, exclude IDs, include IDs, tests STRATEGY, revise TEXT, pause):"
            command = ask(Prompt("dryRun" if dry_run else "plan", prompt)).strip()
        except EOFError:
            return False
        if command.lower() in ("", "save", "pause", "no"):
            return False
        if command.lower() in ("approve", "yes"):
            if dry_run:
                return False
            if errors:
                show("Resolve the plan errors before approving. " + " ".join(errors))
                continue
            state["decisions"].extend(state.pop("recommendations", []))
            record.save()
            return True
        try:
            edit(state, command)
        except ValueError as error:
            show(str(error))
            continue
        graph(state)
        record.save()

"""Client-side validation and per-workflow selection of project commands."""

from dataclasses import replace
from pathlib import Path

from . import execution
from .access import Access
from .diagnostics import redact


WORKFLOWS = ("chat", "port", "merge")
PERMISSIONS = ("permission", *WORKFLOWS)


def trusted_target(settings, worker):
    """An override can select a different project even at the same guest path."""
    if isinstance(settings, Access):
        parent = settings.config.parent
        if parent.name == ".mundane" and settings.config.name == "config.toml":
            parent = parent.parent
        return worker is None and settings.workspace.parts == parent.parts
    if settings.workspace != worker.get("workspace"):
        return False
    if not settings.command:
        return True
    source = worker.get("host_workspace")
    if source is None:
        return False
    try:
        return Path(source).resolve(strict=True).parts == settings.host_workspace.parts
    except (OSError, RuntimeError, ValueError):
        return False  # An unavailable trust target only disables automatic execution.


def validate_names(names):
    """Check the full namespace before availability, optional logins or tool toggles."""
    from .agents import AGENT_TOOLS
    from .port.workflow import validate_commands
    from .tools import ProjectCommand, tool_map
    from .tools.filesystem import chat_definitions
    from .tools.history import SearchHistory
    from .tools.remote import service_modules

    registry = [*chat_definitions(), *AGENT_TOOLS, SearchHistory]
    for module in service_modules().values():
        registry.extend(module.TOOLS)
    tool_map([*registry, *(ProjectCommand(name, "", None) for name in names)])
    validate_commands(names)


def catalog(table, secrets):
    if not isinstance(table, dict):
        raise ValueError("Expected a [commands] table.")
    definitions = {}
    for name, entry in table.items():
        if not isinstance(entry, dict):
            raise ValueError("Use [commands.NAME] with description and argv.")
        if redact([name, entry], secrets) != [name, entry]:
            raise ValueError("Project commands cannot contain configured credentials.")
        definitions[name] = {k: v for k, v in entry.items() if k not in (*PERMISSIONS, "description")}
    fixed = execution.definitions(definitions)
    for name, entry in table.items():
        description = entry.get("description")
        if not isinstance(description, str) or not description.strip() or not description.isprintable():
            raise ValueError(f"Set commands.{name}.description to a nonempty, single-line description.")
        for key in PERMISSIONS:
            if key in entry and entry[key] not in ("allow", "ask", "deny"):
                raise ValueError(f"Use allow, ask or deny for commands.{name}.{key}.")
    if fixed:
        validate_names(set(fixed))
    return fixed


def configure(args, data, settings, workflows, secrets, warn):
    table = data.get("commands", {})
    port = data.get("port", {}) if "port" in workflows else {}
    baseline = port.get("baseline", []) if isinstance(port, dict) else []
    if not table and isinstance(table, dict) and baseline == []:
        return settings
    if not args.config:
        message = "Project commands require an explicit trusted --config file."
        if ("port" in workflows and baseline != []) or args.command == "merge":
            raise ValueError(message)
        warn(message)
        return settings

    fixed = catalog(table, secrets)
    trusted = None
    commands = {mode: {} for mode in workflows}
    unavailable = {}
    for name, entry in table.items():
        for mode in workflows:
            policy = entry.get(mode, entry.get("permission", "deny"))
            if policy == "deny" or (mode == "merge" and fixed[name]["writes"]):
                continue
            if policy == "allow" and trusted is None:
                trusted = trusted_target(settings, data.get("worker"))
            if policy == "allow" and not trusted:
                reason = ("Automatic execution requires the configured workspace. Check --worker, "
                          "--workspace and worker.host_workspace for command workers, or use ask.")
                if mode == "chat":
                    unavailable[name] = reason
                warn(f"{mode} command {name} unavailable. {reason}")
                continue
            commands[mode][name] = dict(fixed[name], description=entry["description"], permission=policy)

    if "port" in workflows:
        if not isinstance(baseline, list) or any(not isinstance(n, str) for n in baseline):
            raise ValueError("port.baseline must be an ordered list of command names.")
        seen = set()
        for name in baseline:
            if name in seen:
                raise ValueError(f"Duplicate port.baseline entry {name!r}.")
            if name not in commands["port"] or fixed[name]["writes"]:
                shown = redact(name, secrets)
                raise ValueError(f"port.baseline entry {shown!r} needs an available non-writing Port command.")
            seen.add(name)
    return replace(settings, commands=commands, unavailable_commands=unavailable)

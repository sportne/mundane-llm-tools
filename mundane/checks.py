"""Explicit setup checks. Probe each selected target without running workspace tools."""

from contextlib import nullcontext

from . import config, remote_worker
from .client import Client, doctor
from .diagnostics import Diagnostics, redact
from .tools.execution import COMMAND_ACCESS, unavailable
from .tools.remote import SERVICE_NAMES, check_service, service_client
from .workspace import WorkspaceError, prepare


def settings_check(validate, settings):
    validate(settings)
    return "Settings valid."


def workspace_check(args, data, path, base, defaults, check, label):
    remote = args.worker or "worker" in data
    settings = config.workspace_settings(args, data, path, base, defaults, remote=remote, workflows=("chat", "port"))
    if remote:
        # A standalone worker check needs timeouts but no model ID, URL or credentials.
        model = data.get("model")
        timeouts = {}
        for name in ("connect_timeout_seconds", "timeout_seconds"):
            value = getattr(args, name)
            if value is None and isinstance(model, dict):
                value = model.get(name)
            if value is not None:
                if type(value) is not int or not 1 <= value <= 86400:
                    raise ValueError(f"Set model.{name} to an integer from 1 to 86400.")
                timeouts[name] = value
        connection = remote_worker.connect(settings, config.Model("", **timeouts))
    else:
        connection = nullcontext(prepare(settings))
    with connection as workspace:
        access = workspace.access
        secrets = config.credential_values(settings.credentials)

        def display(text):
            print(config.diagnostic_text(redact(text, secrets)))
        if remote:
            connection_type = "Command" if settings.command else "SSH"
            print(f"{connection_type} connected. Worker running Python {workspace.remote.python_version}.")
        display(f"Workspace connection: {'worker connected' if remote else 'local directory available'} · {access.workspace}")
        config.warn_permissions(access, warn=display)
        commands = settings.commands.get("chat", {})
        if not commands and not settings.unavailable_commands:
            print("Chat commands are disabled.")
        for name, reason in settings.unavailable_commands.items():
            print(f"Chat command {name} unavailable. {reason}")
        for name, command in commands.items():
            mode = unavailable(command, True, access) or (
                "Runs immediately." if command["permission"] == "allow" else "Asks each time.")
            print(f"Chat command {name} - {mode}")
        if commands:
            print(COMMAND_ACCESS)
        reads = access.relative_roots(access.readable)
        writes = access.relative_roots(access.writable)
        print(f"File tools - Read roots: {len(reads)}. Write roots: {len(writes)}. Write approval: {access.write_approval}.")
        if reads:
            display(f"Effective read roots: {', '.join(map(repr, reads))}")
        if writes:
            display(f"Effective write roots: {', '.join(map(repr, writes))}")
        from .tools.filesystem import unavailable_tools

        for name, reason in unavailable_tools(access, workspace.tools).items():
            display(f"{name} unavailable. {reason}")
        if "git_status" not in workspace.tools:
            return "Connected. Git tools require a readable checkout."

        def probe():
            if remote:
                workspace.remote.check_git()
            else:
                workspace.tools["git_status"].git.check_checkout()
            return "Git checkout accessible."

        check(f"{label} Git checkout", probe)
        return "Connected."


def service_check(name, services, diagnostics):
    if name not in services:
        raise ValueError(f"Configure [services.{name}] with base_url and token_env.")
    settings = services[name]
    config.warn_service_url(name, settings, config.warning)
    status, hint = check_service(service_client(name, settings, diagnostics))
    if status == "verified":
        return "Credentials verified."
    if status == "reachable":
        return "Reachable. " + hint
    raise ValueError(hint)


def run(args):
    """Keep checking independent targets after an individual failure."""
    if args.service is not None and args.service not in SERVICE_NAMES:
        raise ValueError("Choose a service from " + ", ".join(SERVICE_NAMES) + ".")
    command = "all" if args.all else "worker" if args.worker else "services"
    data, path, base, defaults = config.read_settings(args.config, discover=False, command=command,
                                                      service=args.service)
    diagnostics = Diagnostics(args.verbose)
    if args.all or args.worker:
        # Workspace paths can contain credentials before any client registers them.
        diagnostics.secrets = config.credential_values(config.credential_names(data))
    config.warn_sections(data, config.warning)
    print("Configuration loaded.")
    failures = 0

    def check(label, operation, *params):
        nonlocal failures
        try:
            result = operation(*params)
        except (ValueError, RuntimeError, OSError, WorkspaceError) as error:
            status, result = "FAIL", str(error)
            failures += 1
        else:
            status = "OK"
        detail = config.diagnostic_text(redact(result, diagnostics.secrets))
        print(f"{status} {label} - {detail}")

    if args.worker or args.all:
        worker = data.get("worker")
        label = "Worker" if args.worker or "worker" in data else "Local"
        if isinstance(worker, dict) and worker.get("type") == "ssh":
            label = "SSH"
        check(f"{label} workspace connection", workspace_check, args, data, path, base, defaults, check, label)
    if args.all:
        if "browser" in data:
            check("Browser", settings_check, config.browser_settings, data["browser"])
        if "history" in data:
            check("History", settings_check, config.history_days, data["history"])
        if "agents" in data:
            check("Agents", settings_check, config.agent_settings, data["agents"])
    if not args.worker:
        services = data.get("services", {})
        if args.service is not None:
            check(args.service, service_check, args.service, services, diagnostics)
        elif not services:
            print("No chat services configured.")
        else:
            if services.keys() - set(SERVICE_NAMES):
                print("FAIL Services - Supported services are " + ", ".join(SERVICE_NAMES) + ".")
                failures += 1
            for name in SERVICE_NAMES:
                if name in services:
                    check(name, service_check, name, services, diagnostics)
    if args.all:
        check("Model", lambda: doctor(Client(config.configured_model(args, data), diagnostics)))
    print(f"Failed checks: {failures}" if failures else "Checks complete.")
    return int(bool(failures))

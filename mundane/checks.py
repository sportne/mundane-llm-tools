"""Explicit setup checks. Probe each selected target without running workspace tools."""

from contextlib import nullcontext

from . import config, ssh
from .client import Client, doctor
from .diagnostics import Diagnostics, redact
from .tools.remote import SERVICE_NAMES, check_service, service_client
from .workspace import WorkspaceError, prepare


def settings_check(validate, settings):
    validate(settings)
    return "Settings valid."


def workspace_check(args, data, path, base, defaults, secrets):
    remote = args.ssh or "ssh" in data
    settings = config.workspace_settings(args, data, path, base, defaults, remote=remote)
    if remote:
        # A standalone SSH check needs timeouts but no model ID, URL or credentials.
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
        connection = ssh.connect(settings, config.Model("", **timeouts), secrets=secrets)
    else:
        connection = nullcontext(prepare(settings))
    with connection as workspace:
        access = workspace.access
        if remote:
            print(f"SSH connected. Worker running Python {workspace.remote.python_version}.")
        config.warn_permissions(access, remote=settings if remote else None)
        reads = len(access.relative_roots(access.readable))
        writes = len(access.relative_roots(access.writable))
        git = "Git tools available." if "git_status" in workspace.tools else "Git tools require a readable checkout."
        return f"Read roots: {reads}. Write roots: {writes}. Write approval: {access.write_approval}. {git}"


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
    command = "all" if args.all else "ssh" if args.ssh else "services"
    data, path, base, defaults = config.read_settings(args.config, discover=False, command=command,
                                                      service=args.service)
    diagnostics = Diagnostics(args.verbose)
    if args.all or args.ssh:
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

    if args.ssh or args.all:
        check("SSH workspace" if args.ssh or "ssh" in data else "Local workspace",
              workspace_check, args, data, path, base, defaults, diagnostics.secrets)
    if args.all:
        if "history" in data:
            check("History", settings_check, config.history_days, data["history"])
        if "agents" in data:
            check("Agents", settings_check, config.agent_settings, data["agents"])
    if not args.ssh:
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

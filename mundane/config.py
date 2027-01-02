"""Load home settings, launch-directory overrides and command-line options.

For local work, both default files resolve relative grants from the launch
directory. Workers resolve grants on the execution host. An explicit file
bypasses discovery. HTTP clients look up credentials after merging settings.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field, replace
from difflib import get_close_matches
from pathlib import Path, PurePosixPath, PureWindowsPath

from .access import Access, AgentSettings, Personality, agent_role_error, directory, grant_names, roots


DEFAULT_CONNECT_TIMEOUT = 10
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")


@dataclass(frozen=True)
class Model:
    base_url: str
    name: str = ""  # Discovery can run before a model has been selected.
    api_key_env: str | None = None
    context_window: int = 32768
    max_rounds: int = 20
    timeout_seconds: int = 180
    retries: int = 2
    translator: "Model | None" = None
    tokens_per_minute: int = 0
    connect_timeout_seconds: int = DEFAULT_CONNECT_TIMEOUT
    compaction_buffer_percent: int = 15
    max_output_tokens: int = 0
    reasoning_effort: str | None = None
    api: str = "chat"
    stream: bool = False
    display: str = "live"
    chat_token_parameter: str = "auto"
    chat_token_parameters: dict[str, str] = field(default_factory=dict, hash=False)
    local_stop_models: tuple[str, ...] = ()

    def __post_init__(self):
        parameters = ("auto", "max_tokens", "max_completion_tokens")
        if self.chat_token_parameter not in parameters:
            raise ValueError('Set chat_token_parameter to "auto", "max_tokens" or "max_completion_tokens".')
        if not isinstance(self.chat_token_parameters, dict) or any(
                not isinstance(name, str) or not name.strip() or not name.isprintable() or value not in parameters
                for name, value in self.chat_token_parameters.items()):
            raise ValueError("Set chat_token_parameters to a table of quoted model names and valid token parameters.")
        if not isinstance(self.local_stop_models, tuple) or any(
                not isinstance(name, str) or not name.strip() or not name.isprintable()
                for name in self.local_stop_models):
            raise ValueError("Set local_stop_models to a list of model names.")
        if self.api not in ("chat", "responses"):
            raise ValueError('Set model.api to "chat" or "responses".')
        if type(self.stream) is not bool:
            raise ValueError("model.stream must be a boolean.")
        if self.display not in ("activity", "live", "detailed"):
            raise ValueError('Set model.display to "activity", "live" or "detailed".')
        if self.translator and (self.api == "responses" or self.translator.api == "responses"):
            raise ValueError('api = "responses" is incompatible with [translator].')


def merge(settings, overrides):
    """Merge TOML tables by field. A list replaces the entire inherited list."""
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(settings.get(key), dict):
            merge(settings[key], value)
        else:
            settings[key] = value


def check_endpoint(previous, override, key):
    """Only a table merged into another table can inherit a credential."""
    if not isinstance(previous, dict) or not isinstance(override, dict):
        return
    if ("base_url" in override and override["base_url"] != previous.get("base_url")
            and previous.get(key) and key not in override):
        raise ValueError(f"Set {key} alongside the new base_url to avoid forwarding credentials.")


def check_overrides(settings, data, *, discover, command, service):
    """Check the endpoints this command uses before merging away their origins."""
    if command not in ("worker", "services"):
        check_endpoint(settings.get("model"), data.get("model"), "api_key_env")
        if not discover:
            check_endpoint(settings.get("translator"), data.get("translator"), "api_key_env")
    services = settings.get("services")
    if (command in ("chat", "services", "all", "browser") and isinstance(services, dict)
            and isinstance(data.get("services"), dict)):
        for name, override in data["services"].items():
            if service is None or name == service:
                check_endpoint(services.get(name), override, "token_env")


def diagnostic_text(value):
    """Keep a path or error on one line without terminal control sequences."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(value))


def read_settings(explicit, *, discover, command, service=None):
    """Read each file once and keep both default write targets, even if absent."""
    launch = Path.cwd()
    home = Path.home() / ".mundane" / "config.toml"
    local = launch / ".mundane" / "config.toml"
    defaults = (home, local)
    candidates = [explicit.expanduser()] if explicit else defaults
    layers = []
    use_port = command == "port"
    config = None
    for candidate in candidates:
        source = diagnostic_text(candidate)
        try:
            if not explicit:
                try:
                    candidate.lstat()
                except FileNotFoundError:
                    continue
            path = candidate.resolve(strict=True)
            if config and path.samefile(config):
                continue
            with path.open("rb") as stream:
                data = tomllib.load(stream)
        except tomllib.TOMLDecodeError as error:
            # The parser can quote keys or values. Show just the location,
            # including on Python 3.11 where there are no lineno/colno fields.
            position = re.search(r"\(at (line \d+, column \d+|end of document)\)$", str(error))
            where = " at " + position[1] if position else ""
            raise ValueError(f"Invalid TOML in {source}{where}. Check quotes, tables and duplicate keys.") from None
        except UnicodeDecodeError:
            raise ValueError(f"Save {source} as UTF-8 TOML.") from None
        except FileNotFoundError:
            raise ValueError(f"Configuration file not found: {source}. Check --config.") from None
        except PermissionError:
            raise ValueError(f"Cannot read configuration {source}. Check file permissions.") from None
        except (OSError, RuntimeError, ValueError):
            raise ValueError(f"Cannot read TOML configuration {source}. Check --config.") from None
        if command == "browser":
            # Only a literal true needs reviewer checks. Validate the merged table in load_browser.
            browser = data.get("browser", {})
            use_port = isinstance(browser, dict) and browser.get("port", use_port) is True
        layers.append((source, data))
        config = path
    if not config:
        locations = " or ".join(map(diagnostic_text, defaults))
        raise ValueError(f"No configuration found at {locations}. Check --config.")

    # A project can enable or disable Migration. Check its reviewer only when
    # enabled, before merging away the original endpoint and credential settings.
    settings = {}
    for source, data in layers:
        if command != "services" and not isinstance(data.get("access", {}), dict):
            raise ValueError(f"Invalid [access] settings in {source}.")
        if command in ("chat", "all", "services", "browser") and not isinstance(data.get("services", {}), dict):
            raise ValueError(f"Invalid [services] settings in {source}.")
        if use_port and not isinstance(data.get("port", {}), dict):
            raise ValueError(f"Invalid [port] settings in {source}.")
        if settings:
            check_overrides(settings, data, discover=discover, command=command, service=service)
            if use_port:
                check_endpoint(settings.get("port", {}).get("review_model"),
                               data.get("port", {}).get("review_model"), "api_key_env")
        merge(settings, data)
    worker = settings.get("worker")
    if isinstance(worker, dict) and "execution" in worker:
        raise ValueError("Replace [worker.execution] with named [commands.NAME] in a trusted --config.")
    port = settings.get("port", {})
    if isinstance(port, dict) and ("commands" in port or "execution_approval" in port):
        raise ValueError("Replace port.commands and port.execution_approval with [commands.NAME] and port.baseline.")
    # Standalone configs keep their existing file-relative paths.
    base = launch
    if explicit and not any(p.exists() and config.samefile(p) for p in defaults):
        base = config.parent
    # Resolve existing parent links even for a config that tools might create.
    return settings, config, base, tuple(p.resolve() for p in defaults)


@dataclass(frozen=True)
class BrowserSettings:
    enabled: frozenset[str]
    theme: str


def browser_settings(settings):
    switches = {"review", "merge", "port"}
    if not isinstance(settings, dict) or settings.keys() - switches - {"theme"}:
        raise ValueError("Invalid [browser] settings. Use review, merge, port and theme.")
    for name in switches:
        if type(settings.get(name, False)) is not bool:
            raise ValueError(f"browser.{name} must be a boolean.")
    theme = settings.get("theme", "office")
    if isinstance(theme, str):
        theme = theme.strip().lower()
        if theme == "the office":
            theme = "office"
    if theme not in ("animals", "nature", "naval", "tech", "office"):
        raise ValueError("Set browser.theme to animals, nature, naval, tech or office.")
    return BrowserSettings(frozenset(name for name in switches if settings.get(name)), theme)


def history_days(settings):
    if not isinstance(settings, dict) or settings.keys() - {"enabled", "retention_days"}:
        raise ValueError("Invalid [history] settings. Use enabled and retention_days.")
    enabled = settings.get("enabled", False)
    days = settings.get("retention_days", 30)
    if type(enabled) is not bool:
        raise ValueError("history.enabled must be a boolean.")
    if type(days) is not int or days < 1:
        raise ValueError("history.retention_days must be a positive integer.")
    return days if enabled else 0


def add_agent_option(parser):
    parser.add_argument("--agents", action=argparse.BooleanOptionalAction,
                        help="Override agents.enabled for chat (extra model requests when enabled)")


def add_worker_option(parser, *, doctor=False):
    parser.add_argument("--worker", action="store_true",
                        help="Check only the configured [worker] workspace" if doctor else
                             "Use [worker] from local config (command workers require --config)")


def resume_hint(args, name):
    prefix = "--worker " if args.worker else ""
    options = [f"--{key}" for key in ("config", "workspace") if getattr(args, key)]
    suffix = f" Reuse the same {' and '.join(options)}." if options else ""
    return f"{prefix}--resume {name}.{suffix}"


def agent_personalities(table):
    if not isinstance(table, dict):
        raise ValueError("agents.personalities must be a table.")
    fields = ("name", "profile", "instructions")
    presets = []
    for key, values in table.items():
        path = "agents.personalities." + diagnostic_text(key)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
            raise ValueError(f"{path}: Use 1 to 64 ASCII letters, digits, underscores or hyphens for the key.")
        if not isinstance(values, dict):
            raise ValueError(f"{path} must be a table.")
        for field in values:
            if field not in fields:
                raise ValueError(f"{path}.{diagnostic_text(field)}: Unknown personality field.")
        for field in fields:
            if field not in values:
                raise ValueError(f"{path}.{field} is required.")
        if error := agent_role_error(**values):
            field, why = error
            raise ValueError(f"{path}.{field}: {why}")
        presets.append(Personality(key, **values))
    return tuple(presets)


def agent_settings(settings, override=None):
    if not isinstance(settings, dict):
        raise ValueError("[agents] must be a table.")
    for field in settings:
        if field not in {"enabled", "max_agents", "allowed_models", "personalities"}:
            raise ValueError(f"agents.{diagnostic_text(field)}: Unknown agent setting.")
    enabled = settings.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("agents.enabled must be a boolean.")
    maximum = settings.get("max_agents", AgentSettings.max_agents)
    models = settings.get("allowed_models", [])
    if type(maximum) is not int or maximum < 1:
        raise ValueError("agents.max_agents must be a positive integer.")
    if not isinstance(models, list) or any(
        not isinstance(m, str) or not m or m != m.strip() or not m.isprintable() for m in models
    ):
        raise ValueError("agents.allowed_models must be a list of model IDs without leading or trailing whitespace.")
    return AgentSettings(maximum, tuple(models), enabled if override is None else override,
                         agent_personalities(settings.get("personalities", {})))


@dataclass(frozen=True)
class WorkerSettings:
    host: str
    python: str
    workspace: str
    access: dict
    config: Path
    history_days: int
    credentials: tuple[str, ...] = ()
    agents: AgentSettings = AgentSettings()
    command: tuple[str, ...] = ()
    cleanup: tuple[str, ...] = ()
    host_workspace: Path | None = None
    commands: dict = field(default_factory=dict, repr=False)
    unavailable_commands: dict = field(default_factory=dict, repr=False)

    @property
    def display_host(self):
        """Use the source project in approval prompts, keeping the identity for storage."""
        return f"command worker from {str(self.host_workspace)!r}" if self.command else self.host


def credential_names(data):
    port = data.get("port")
    reviewer = port.get("review_model") if isinstance(port, dict) else None
    sections = (data.get("model"), data.get("translator"), reviewer)
    keys = [s.get("api_key_env") for s in sections if isinstance(s, dict)]
    services = data.get("services", {})
    if isinstance(services, dict):
        keys.extend(s.get("token_env") for s in services.values() if isinstance(s, dict))
    return tuple(key for key in keys if isinstance(key, str) and key)


def credential_values(names):
    """Mask longer values first when one credential is a prefix of another."""
    return sorted({value for key in names if (value := os.getenv(key))}, key=len, reverse=True)


def worker_argv(table, key):
    values = table.get(key)
    if not isinstance(values, list) or not values or any(
            not isinstance(v, str) or "\0" in v for v in values) or not values[0].strip():
        raise ValueError(f"Set worker.{key} to a nonempty array of arguments.")
    if "{workspace}" in values[0] or "{id}" in values[0]:
        raise ValueError(f"Use a fixed executable for worker.{key}.")
    return tuple(values)


def worker_settings(args, data, access, config, days):
    table = data.get("worker")
    if not isinstance(table, dict):
        raise ValueError("Configure [worker] to use --worker.")
    kind = table.get("type")
    if kind not in ("ssh", "command"):
        raise ValueError("Set worker.type to ssh or command.")
    allowed = {"type", "python", "workspace"}
    allowed.update({"host"} if kind == "ssh" else {"command", "cleanup", "host_workspace"})
    if table.keys() - allowed:
        raise ValueError(f"Invalid [worker] settings for {kind}." + suggestion(table.keys() - allowed, allowed))
    if getattr(args, "trace", None):
        raise ValueError("Remote grants cannot authorize a local --trace file.")
    for key in ("readable_dirs", "writable_dirs"):
        grant_names(access, key)
    python = table.get("python", "python3")
    if python not in ("python3", "python", "py -3"):
        raise ValueError("Use python3, python or py -3 for worker.python.")
    path = args.workspace if kind == "ssh" and args.workspace is not None else table.get("workspace")
    if not isinstance(path, str) or not path.isprintable() or not (
            PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()):
        raise ValueError("Set worker.workspace to an absolute worker path.")
    if kind == "command" and not args.config:
        raise ValueError("Use an explicit trusted --config for command workers or command execution.")
    if kind == "ssh":
        host = table.get("host")
        if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host):
            raise ValueError("Set worker.host to a host name or SSH config alias.")
        return WorkerSettings(host, python, path, access, config, days, credential_names(data))

    if not args.worker:
        raise ValueError("Run doctor --worker explicitly to launch a command worker.")
    if "host_workspace" in table:
        source = table["host_workspace"]
        if not isinstance(source, str) or not source.isprintable() or not Path(source).is_absolute():
            raise ValueError("Set worker.host_workspace to an absolute host project directory.")
    local = directory(Path(args.workspace) if args.workspace is not None else Path.cwd(), "--workspace")
    explicit = Path(os.path.abspath(args.config.expanduser()))
    if config.is_relative_to(local) or explicit.is_relative_to(local):
        raise ValueError("Keep the trusted --config file outside the host workspace.")
    command = worker_argv(table, "command")
    cleanup = worker_argv(table, "cleanup") if "cleanup" in table else ()
    if cleanup and not all(any("{id}" in arg for arg in argv) for argv in (command, cleanup)):
        raise ValueError("Use {id} in both worker.command and worker.cleanup to target the same launch.")
    # The same /workspace inside two workers can refer to different host projects.
    identity = json.dumps([str(local), str(config.parent), command, python])
    host = "command:" + hashlib.sha256(identity.encode()).hexdigest()[:20]
    return WorkerSettings(host, python, path, access, config, days, credential_names(data),
                          command=command, cleanup=cleanup, host_workspace=local)


def warning(message):
    print("Warning: " + message, file=sys.stderr)


def suggestion(unknown, allowed, *, name_typo=False):
    # Keep unknown names out of warnings. In access errors identify only
    # likely misspellings, never arbitrary keys or control characters.
    for key in sorted(unknown):
        matches = get_close_matches(key[:64], sorted(allowed), n=1, cutoff=0.75)
        if matches:
            detail = f" Unrecognized {key}." if name_typo and re.fullmatch("[a-z_]{1,32}", key) else ""
            return detail + f" Did you mean {matches[0]}?"
    return ""


def warn_sections(data, warn):
    sections = {"model", "translator", "access", "history", "worker", "services", "port", "agents",
                "commands", "browser"}
    unknown = data.keys() - sections
    if "ssh" in unknown:
        warn('Replace [ssh] with [worker], set type = "ssh" and use --worker instead of --ssh.')
        unknown.remove("ssh")
    if unknown:
        warn("Unrecognized top-level configuration. Check the table names." + suggestion(unknown, sections))


def warn_service_url(name, settings, warn):
    suffixes = {"gitlab": ("/api/v4",), "bitbucket": ("/rest/api/1.0", "/rest/api/latest"),
                "jira": ("/rest/api", "/rest/api/2", "/rest/api/3"),
                "confluence": ("/rest/api",), "sonarqube": ("/api",)}
    url = settings.get("base_url") if isinstance(settings, dict) else None
    if isinstance(url, str) and url.rstrip("/").lower().endswith(suffixes.get(name, ())):
        warn(f"Check services.{name}.base_url. Keep the deployment path and omit the API suffix.")


def warn_permissions(access, warn=warning, remote=None, *, read_only=False):
    """Compare requested grants with those effective on the workspace host."""
    from .diagnostics import redact

    for key, misses in access.grant_misses().items():
        if misses and not (read_only and key == "writable_dirs"):
            for note in access.grant_notes(key):
                warn(diagnostic_text(redact(note, credential_values(remote.credentials if remote else access.credentials))))
    if not read_only and access.writable and access.write_approval == "disabled":
        warn("Writable directories are configured but access.write_approval disables file editing tools.")


def configured_model(args, data, *, discover=False):
    model = load_model(data.get("model", {}), "model", args, discover=discover)
    if not discover and "translator" in data:
        model = replace(model, translator=load_model(data["translator"], "translator"))
    return model


def access_settings(data):
    access = data.get("access", {})
    allowed = {"readable_dirs", "writable_dirs", "write_approval"}
    unknown = access.keys() - allowed
    if unknown:
        raise ValueError("Unknown [access] settings." + suggestion(unknown, allowed, name_typo=True))
    approval = access.get("write_approval", "always")
    if approval not in ("always", "never", "disabled"):
        raise ValueError("access.write_approval must be always, never or disabled.")
    return access


def workspace_settings(args, data, config, base, defaults, *, remote, workflows, warn=warning):
    access = access_settings(data)
    days = history_days(data.get("history", {})) if args.command == "chat" else 0
    if remote:
        settings = worker_settings(args, data, access, config, days)
    else:
        root = Path(args.workspace) if args.workspace is not None else Path.cwd()
        settings = Access(directory(root, "--workspace"), roots(access, "readable_dirs", base),
                          roots(access, "writable_dirs", base), config, default_configs=defaults,
                          write_approval=access.get("write_approval", "always"), history_days=days,
                          credentials=credential_names(data))
    if not workflows:
        return settings
    from .project_commands import configure
    return configure(args, data, settings, workflows, credential_values(settings.credentials), warn)


def load(args, *, warn=warning):
    """Return the model, workspace settings and command-specific options."""
    discover = args.command == "doctor" and (args.list_models or args.probe_all)
    snapshot = read_settings(args.config, discover=discover, command=args.command)
    workflows = (args.command,) if args.command in ("chat", "port") or getattr(args, "check", None) else ()
    model, access = _load(args, warn, workflows, snapshot, discover=discover)
    data = snapshot[0]
    if args.command == "chat":
        return model, access, data.get("services", {})
    if args.command == "port":
        return model, access, data.get("port", {})
    return model, access, {}


def load_browser(args, *, warn=warning):
    """Select tabs and project commands from the same configuration snapshot."""
    snapshot = read_settings(args.config, discover=False, command="browser")
    data = snapshot[0]
    browser = browser_settings(data.get("browser", {}))
    workflows = ["chat"] + [name for name in ("merge", "port") if name in browser.enabled]
    model, access = _load(args, warn, workflows, snapshot)
    port = data.get("port", {}) if "port" in browser.enabled else None
    return model, access, data.get("services", {}), port, browser


def _load(args, warn, workflows, snapshot, *, discover=False):
    data, config, base, defaults = snapshot
    warn_sections(data, warn)
    remote = args.worker
    if args.command != "doctor" and not remote and "worker" in data:
        warn("Using a local workspace. Add --worker to use the configured [worker] workspace.")
    if args.command == "chat":
        for name, settings in data.get("services", {}).items():
            warn_service_url(name, settings, warn)
    model = None
    if args.command != "port" or (not (args.setup or args.reconcile) and ("model" in data or args.name or args.base_url)):
        model = configured_model(args, data, discover=discover)
    if args.command == "doctor":
        access_settings(data)
        return model, None
    if args.command not in ("chat", "review", "port", "merge"):
        raise ValueError(f"Unsupported command: {args.command}")
    permissions = workspace_settings(args, data, config, base, defaults, remote=remote, workflows=workflows, warn=warn)
    if args.command == "chat":
        try:
            agents = agent_settings(data.get("agents", {}), getattr(args, "agents", None))
        except ValueError as error:
            from .diagnostics import redact
            raise ValueError(redact(str(error), credential_values(permissions.credentials))) from None
        permissions = replace(permissions, agents=agents)
    if not remote:
        warn_permissions(permissions, warn, read_only=args.command == "review")
    return model, permissions


def load_model(settings, section, args=None, *, discover=False):
    allowed = {"base_url", "name", "api", "api_key_env", "connect_timeout_seconds", "timeout_seconds",
               "retries", "context_window", "max_output_tokens", "reasoning_effort",
               "chat_token_parameter", "chat_token_parameters"}
    if section == "model":
        allowed.update(("stream", "display", "local_stop_models"))
    if args:
        allowed.update(("max_rounds", "tokens_per_minute", "compaction_buffer_percent"))
    if not isinstance(settings, dict):
        raise ValueError(f"Invalid [{section}] settings. Use a TOML table.")
    settings = settings.copy()
    if isinstance(settings.get("local_stop_models"), list):
        settings["local_stop_models"] = tuple(settings["local_stop_models"])
    unknown = settings.keys() - allowed
    if unknown:
        raise ValueError(f"Invalid [{section}] settings. Use api_key_env for credentials."
                         + suggestion(unknown, allowed))
    for name in ("name", "base_url", "context_window", "max_rounds", "timeout_seconds",
                 "connect_timeout_seconds", "retries", "tokens_per_minute",
                 "compaction_buffer_percent", "max_output_tokens"):
        override = getattr(args, name, None)
        if override is not None:
            if name == "base_url" and settings.get("api_key_env") and override != settings.get(name):
                raise ValueError("Use a separate config to change a keyed endpoint.")
            settings[name] = override

    required = ("base_url",) if discover and "name" not in settings else ("base_url", "name")
    for name in required:
        if not isinstance(settings.get(name), str) or not settings[name].strip() or not settings[name].isprintable():
            raise ValueError(f"Set {section}.{name} in the configuration.")
    model = Model(**settings)
    if model.reasoning_effort is not None and model.reasoning_effort not in EFFORTS:
        raise ValueError(f"Invalid {section}.reasoning_effort.")
    for name in ("tokens_per_minute", "max_output_tokens"):
        value = getattr(model, name)
        if type(value) is not int or value < 0:
            raise ValueError(f"{section}.{name} must be a nonnegative integer.")
    if type(model.compaction_buffer_percent) is not int or not 1 <= model.compaction_buffer_percent <= 99:
        raise ValueError("model.compaction_buffer_percent must be an integer from 1 to 99.")
    for name in ("context_window", "max_rounds", "connect_timeout_seconds", "timeout_seconds", "retries"):
        value = getattr(model, name)
        if type(value) is not int or value < (0 if name == "retries" else 1):
            raise ValueError(f"Invalid {section}.{name}.")
    if model.retries > 5:
        raise ValueError("Use at most 5 retries.")
    if max(model.connect_timeout_seconds, model.timeout_seconds) > 86400:
        raise ValueError("Socket timeout must be at most 86400 seconds.")
    key = model.api_key_env
    if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_]\w*", key)):
        raise ValueError("Invalid api_key_env.")

    return model

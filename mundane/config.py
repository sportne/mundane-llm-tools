"""Load home settings, launch-directory overrides and command-line options.

For local work, both default files resolve relative grants from the launch
directory. SSH sends grants to the worker for resolution. An explicit file
bypasses discovery. HTTP clients look up credentials after merging settings.
"""

import argparse
import os
import re
import sys
import tomllib
from dataclasses import dataclass, replace
from difflib import get_close_matches
from pathlib import Path

from .access import Access, AgentSettings, directory, grant_names, roots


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

    def __post_init__(self):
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
    if command not in ("ssh", "services"):
        check_endpoint(settings.get("model"), data.get("model"), "api_key_env")
        if not discover:
            check_endpoint(settings.get("translator"), data.get("translator"), "api_key_env")
    services = settings.get("services")
    if (command in ("chat", "services", "all") and isinstance(services, dict)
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
    settings = {}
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
        if command != "services" and not isinstance(data.get("access", {}), dict):
            raise ValueError(f"Invalid [access] settings in {source}.")
        if command in ("chat", "all", "services") and not isinstance(data.get("services", {}), dict):
            raise ValueError(f"Invalid [services] settings in {source}.")
        if command == "port" and not isinstance(data.get("port", {}), dict):
            raise ValueError(f"Invalid [port] settings in {source}.")
        if config:
            check_overrides(settings, data, discover=discover, command=command, service=service)
            if command == "port":
                check_endpoint(settings.get("port", {}).get("review_model"),
                               data.get("port", {}).get("review_model"), "api_key_env")
        merge(settings, data)
        config = path
    if not config:
        locations = " or ".join(map(diagnostic_text, defaults))
        raise ValueError(f"No configuration found at {locations}. Check --config.")
    # Standalone configs keep their existing file-relative paths.
    base = launch
    if explicit and not any(p.exists() and config.samefile(p) for p in defaults):
        base = config.parent
    # Resolve existing parent links even for a config that tools might create.
    return settings, config, base, tuple(p.resolve() for p in defaults)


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


def agent_settings(settings, override=None):
    if not isinstance(settings, dict) or settings.keys() - {"enabled", "max_agents", "allowed_models"}:
        raise ValueError("Invalid [agents] settings. Use enabled, max_agents and allowed_models.")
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
    return AgentSettings(maximum, tuple(models), enabled if override is None else override)


@dataclass(frozen=True)
class SSHSettings:
    host: str
    python: str
    workspace: str
    access: dict
    config: Path
    history_days: int
    credentials: tuple[str, ...] = ()
    agents: AgentSettings = AgentSettings()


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


def ssh_settings(args, data, access, config, days):
    settings = data.get("ssh", {})
    if not isinstance(settings, dict) or settings.keys() - {"host", "workspace", "python"}:
        raise ValueError("Use host, workspace and optional python in [ssh].")
    host = settings.get("host")
    if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host):
        raise ValueError("Set ssh.host to a host name or SSH config alias.")
    python = settings.get("python", "python3")
    if python not in ("python3", "python", "py -3"):
        raise ValueError("Use python3, python or py -3 for ssh.python.")
    path = args.workspace if args.workspace is not None else settings.get("workspace")
    if not isinstance(path, str) or not path or not path.isprintable():
        raise ValueError("Set ssh.workspace or pass --workspace with an absolute remote path.")
    if getattr(args, "trace", None):
        raise ValueError("Remote grants cannot authorize a local --trace file.")
    for key in ("readable_dirs", "writable_dirs"):
        grant_names(access, key)
    return SSHSettings(host, python, path, access, config, days, credential_names(data))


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
    sections = {"model", "translator", "access", "history", "ssh", "services", "port", "agents"}
    unknown = data.keys() - sections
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
    for key, paths in (("readable_dirs", access.readable), ("writable_dirs", access.writable)):
        if read_only and key == "writable_dirs":
            continue
        requested = remote.access.get(key) if remote else paths
        if requested and not access.relative_roots(paths):
            warn(f"No access.{key} grants apply here. Check --workspace and the configured directories.")
    if not read_only and access.writable and access.write_approval == "disabled":
        warn("Writable directories are configured but access.write_approval disables edits.")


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


def workspace_settings(args, data, config, base, defaults, *, remote):
    access = access_settings(data)
    days = history_days(data.get("history", {})) if args.command == "chat" else 0
    if remote:
        # Remote paths must reach the worker unchanged, even across OSes.
        return ssh_settings(args, data, access, config, days)
    root = Path(args.workspace) if args.workspace is not None else Path.cwd()
    return Access(directory(root, "--workspace"), roots(access, "readable_dirs", base),
                  roots(access, "writable_dirs", base), config, default_configs=defaults,
                  write_approval=access.get("write_approval", "always"), history_days=days,
                  credentials=credential_names(data))


def load(args, *, warn=warning):
    """Return the model, workspace settings and command-specific options."""
    discover = args.command == "doctor" and (args.list_models or args.probe_all)
    data, config, base, defaults = read_settings(args.config, discover=discover, command=args.command)
    warn_sections(data, warn)
    remote = getattr(args, "ssh", False)
    if args.command != "doctor" and "ssh" in data and not remote:
        warn("Using a local workspace. Add --ssh to use the configured [ssh] workspace.")
    if args.command == "chat":
        for name, settings in data.get("services", {}).items():
            warn_service_url(name, settings, warn)
    model = None
    if args.command != "port" or (not args.setup and ("model" in data or args.name or args.base_url)):
        model = configured_model(args, data, discover=discover)
    if args.command == "doctor":
        access_settings(data)
        return model, None, {}
    if args.command not in ("chat", "review", "port", "merge"):
        raise ValueError(f"Unsupported command: {args.command}")
    permissions = workspace_settings(args, data, config, base, defaults, remote=remote)
    if args.command == "chat":
        agents = agent_settings(data.get("agents", {}), getattr(args, "agents", None))
        permissions = replace(permissions, agents=agents)
    if not remote:
        warn_permissions(permissions, warn, read_only=args.command == "review")
    if args.command == "merge" and getattr(args, "check", None):
        port = data.get("port", {})
        if not isinstance(port, dict):
            raise ValueError("Invalid [port] settings.")
        return model, permissions, dict(commands=port.get("commands", {}), credentials=credential_names(data))
    if args.command == "port":
        return model, permissions, dict(data.get("port", {}), credentials=credential_names(data))
    return model, permissions, data.get("services", {}) if args.command == "chat" else {}


def load_model(settings, section, args=None, *, discover=False):
    allowed = {"base_url", "name", "api", "api_key_env", "connect_timeout_seconds", "timeout_seconds",
               "retries", "context_window", "max_output_tokens", "reasoning_effort"}
    if section == "model":
        allowed.update(("stream", "display"))
    if args:
        allowed.update(("max_rounds", "tokens_per_minute", "compaction_buffer_percent"))
    if not isinstance(settings, dict):
        raise ValueError(f"Invalid [{section}] settings. Use a TOML table.")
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

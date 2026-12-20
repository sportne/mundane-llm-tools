"""Load home settings, launch-directory overrides and command-line options.

Both default files interpret relative grants from the launch directory.
An explicit file bypasses discovery. HTTP clients look up credential
variables only after settings have been combined.
"""

import re
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from .access import Access


DEFAULT_CONNECT_TIMEOUT = 10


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


def directory(path, setting):
    try:
        result = path.resolve(strict=True)
        if result.is_dir():
            return result
    except (OSError, RuntimeError, ValueError):
        pass
    raise ValueError(f"{setting} requires an existing directory: {path}")


def roots(table, key, parent):
    names = table.get(key, [])
    if not isinstance(names, list) or any(
        not isinstance(n, str) or not n.strip() for n in names
    ):
        raise ValueError(f"{key} must be a list of directory names.")
    paths = []
    for name in names:
        path = Path(name)
        if path.anchor and not path.is_absolute():
            raise ValueError(f"Use an absolute or relative path in access.{key}: {path}")
        paths.append(directory(parent / path, f"access.{key}"))
    return tuple(paths)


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


def check_overrides(settings, data, *, discover, chat):
    """Check the endpoints this command uses before merging away their origins."""
    check_endpoint(settings.get("model"), data.get("model"), "api_key_env")
    if not discover:
        check_endpoint(settings.get("translator"), data.get("translator"), "api_key_env")
    services = settings.get("services")
    if chat and isinstance(services, dict) and isinstance(data.get("services"), dict):
        for name, override in data["services"].items():
            check_endpoint(services.get(name), override, "token_env")


def read_settings(explicit, *, discover, chat):
    """Read each file once and keep both default write targets, even if absent."""
    launch = Path.cwd()
    home = Path.home() / ".mundane" / "config.toml"
    local = launch / ".mundane" / "config.toml"
    defaults = (home, local)
    candidates = [explicit.expanduser()] if explicit else defaults
    settings = {}
    config = None
    for candidate in candidates:
        if not explicit:
            try:
                candidate.lstat()
            except FileNotFoundError:
                continue
        try:
            path = candidate.resolve(strict=True)
            if config and path.samefile(config):
                continue
            with path.open("rb") as stream:
                data = tomllib.load(stream)
        except (OSError, RuntimeError, ValueError):
            raise ValueError(f"Cannot read TOML configuration {candidate}. Check --config.") from None
        if not isinstance(data.get("access", {}), dict):
            raise ValueError(f"Invalid [access] settings in {candidate}.")
        if config:
            check_overrides(settings, data, discover=discover, chat=chat)
        merge(settings, data)
        config = path
    if not config:
        raise ValueError(f"No configuration found at {home} or {local}. Check --config.")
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


def load(args):
    discover = args.command == "doctor" and (args.list_models or args.probe_all)
    data, config, base, defaults = read_settings(args.config, discover=discover, chat=args.command == "chat")
    model = load_model(data.get("model", {}), "model", args, discover=discover)
    if not discover and "translator" in data:
        translator = load_model(data["translator"], "translator")
        model = replace(model, translator=translator)
    access = data.get("access", {})
    unknown = access.keys() - {"readable_dirs", "writable_dirs", "write_approval"}
    if unknown:
        raise ValueError(f"Unknown [access] settings: {', '.join(sorted(unknown))}.")
    approval = access.get("write_approval", "always")
    if approval not in ("always", "never", "disabled"):
        raise ValueError("access.write_approval must be always, never or disabled.")
    if args.command == "doctor":
        return model, None, {}
    if args.command not in ("chat", "review"):
        raise ValueError(f"Unsupported command: {args.command}")
    permissions = Access(directory(args.workspace, "--workspace"),
                         roots(access, "readable_dirs", base),
                         roots(access, "writable_dirs", base),
                         config, write_approval=approval, default_configs=defaults,
                         history_days=history_days(data.get("history", {})) if args.command == "chat" else 0)
    return model, permissions, data.get("services", {}) if args.command == "chat" else {}


def load_model(settings, section, args=None, *, discover=False):
    allowed = {"base_url", "name", "api_key_env", "connect_timeout_seconds", "timeout_seconds",
               "retries", "context_window", "max_output_tokens"}
    if args:
        allowed.update(("max_rounds", "tokens_per_minute", "compaction_buffer_percent"))
    if not isinstance(settings, dict) or settings.keys() - allowed:
        raise ValueError(f"Invalid [{section}] settings. Use api_key_env for credentials.")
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
        if not isinstance(settings.get(name), str) or not settings[name].strip():
            raise ValueError(f"Set {section}.{name} in the configuration.")
    model = Model(**settings)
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

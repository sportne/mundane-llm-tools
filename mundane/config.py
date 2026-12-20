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


def directory(path):
    try:
        result = path.resolve(strict=True)
        if result.is_dir():
            return result
    except (OSError, RuntimeError):
        pass
    raise ValueError("Workspace and access roots must be existing directories.")


def roots(table, key, parent):
    names = table.get(key, [])
    if not isinstance(names, list) or any(
        not isinstance(n, str) or not n.strip() for n in names
    ):
        raise ValueError(f"{key} must be a list of directory names.")
    paths = [Path(name) for name in names]
    if any(path.anchor and not path.is_absolute() for path in paths):
        raise ValueError(f"Use absolute or relative paths in {key}.")
    return tuple(directory(parent / path) for path in paths)


def merge(settings, overrides):
    """Merge TOML tables by field. A list replaces the entire inherited list."""
    if "base_url" in overrides and overrides["base_url"] != settings.get("base_url"):
        for key in ("api_key_env", "token_env"):
            if settings.get(key) and key not in overrides:
                raise ValueError(f"Set {key} alongside the new base_url to avoid forwarding credentials.")
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(settings.get(key), dict):
            merge(settings[key], value)
        else:
            settings[key] = value


def read_settings(explicit):
    """Return merged settings, loaded file paths and the base for relative grants."""
    launch = Path.cwd()
    home = Path.home() / ".mundane" / "config.toml"
    local = launch / ".mundane" / "config.toml"
    candidates = [explicit.expanduser().absolute()] if explicit else [home, local]
    settings = {}
    files = []
    for candidate in candidates:
        if not explicit:
            try:
                candidate.lstat()
            except FileNotFoundError:
                continue
        try:
            path = candidate.resolve(strict=True)
            if path in files:
                continue
            with path.open("rb") as stream:
                data = tomllib.load(stream)
        except (OSError, RuntimeError, ValueError):
            raise ValueError(f"Cannot read TOML configuration {candidate}. Check --config.") from None
        files.append(path)
        access = data.get("access", {})
        if not isinstance(access, dict):
            raise ValueError(f"Invalid [access] settings in {candidate}.")
        merge(settings, data)
    if not files:
        raise ValueError(f"No configuration found at {home} or {local}. Check --config.")
    # Standalone configs keep their existing file-relative paths.
    base = files[0].parent if explicit and candidates[0] not in (home, local) else launch
    return settings, files, base


def load(args):
    data, files, base = read_settings(args.config)

    discover = args.command == "doctor" and (args.list_models or args.probe_all)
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
    permissions = Access(directory(args.workspace),
                         roots(access, "readable_dirs", base),
                         roots(access, "writable_dirs", base),
                         files[-1], write_approval=approval, inherited_configs=tuple(files[:-1]))
    return model, permissions, data.get("services", {}) if args.command == "chat" else {}


def load_model(settings, section, args=None, *, discover=False):
    allowed = {"base_url", "name", "api_key_env", "connect_timeout_seconds", "timeout_seconds",
               "retries", "context_window"}
    if args:
        allowed.update(("max_rounds", "tokens_per_minute"))
    if not isinstance(settings, dict) or settings.keys() - allowed:
        raise ValueError(f"Invalid [{section}] settings. Use api_key_env for credentials.")
    for name in ("name", "base_url", "context_window", "max_rounds", "timeout_seconds",
                 "connect_timeout_seconds", "retries", "tokens_per_minute"):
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
    if type(model.tokens_per_minute) is not int or model.tokens_per_minute < 0:
        raise ValueError("model.tokens_per_minute must be a nonnegative integer.")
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

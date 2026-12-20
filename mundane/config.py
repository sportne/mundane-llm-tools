"""Load the selected TOML file and apply command-line model overrides.

Directory settings follow the resolved file location so changing the launch
directory cannot silently move the granted roots. Model discovery can run
before a model is chosen. HTTP clients resolve credential variable names
when they are constructed, and only chat receives service settings.
"""

import re
import tomllib
from dataclasses import dataclass, replace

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
    return tuple(directory(parent / name) for name in names)


def load(args):
    try:
        path = args.config.expanduser().resolve(strict=True)
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError, UnicodeError):
        raise ValueError("Cannot read TOML configuration. Check --config.") from None

    discover = args.command == "doctor" and (args.list_models or args.probe_all)
    model = load_model(data.get("model", {}), "model", args, discover=discover)
    if not discover and "translator" in data:
        translator = load_model(data["translator"], "translator")
        model = replace(model, translator=translator)
    access = data.get("access", {})
    if not isinstance(access, dict):
        raise ValueError("Invalid [access] settings.")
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
                         roots(access, "readable_dirs", path.parent),
                         roots(access, "writable_dirs", path.parent), path,
                         write_approval=approval)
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

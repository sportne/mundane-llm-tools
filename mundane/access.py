"""Check working-tree paths against the workspace and configured directories.

The CLI chooses the workspace. The merged settings independently grant read and
write access. A tool path must satisfy both boundaries, including after
resolving links. Session storage and active traces have extra restrictions
because they may contain material from other requests.
"""

import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePath


SESSION_DIR = ".mundane-llm-tools"
PROTECTED_NAMES = (".git", SESSION_DIR)


def directory(path, setting):
    try:
        result = path.resolve(strict=True)
        if result.is_dir():
            return result
    except (OSError, RuntimeError, ValueError):
        pass
    raise ValueError(f"{setting} requires an existing directory: {path}")


def grant_names(table, key):
    names = table.get(key, [])
    if not isinstance(names, list) or any(
        not isinstance(n, str) or not n.strip() for n in names
    ):
        raise ValueError(f"{key} must be a list of directory names.")
    return names


def roots(table, key, parent):
    paths = []
    for name in grant_names(table, key):
        path = Path(name)
        if path.anchor and not path.is_absolute():
            raise ValueError(f"Use an absolute or relative path in access.{key}: {path}")
        paths.append(directory(parent / path, f"access.{key}"))
    return tuple(paths)


def protected(path):
    return any(part.lower() in PROTECTED_NAMES for part in path.parts)


def within(path, root):
    # WindowsPath folds some distinct NTFS names together (e.g. K and K).
    # Compare the actual components, including after resolving links.
    return path.parts[:len(root.parts)] == root.parts


def relative_path(name: str, *, path_type=Path) -> PurePath:
    # Tool paths use forward slashes, including on Windows.
    parts = name.split("/")
    if (not name or "\\" in name or ":" in name or not name.isprintable()
            or any(p in ("", "..") for p in parts)
            or any(p != "." and p.endswith((" ", ".")) for p in parts)):
        raise PermissionError("Invalid workspace path.")
    path = path_type(name)
    if protected(path) or path.anchor or any(path_type(p).is_reserved() for p in parts):
        raise PermissionError("Invalid workspace path.")
    return path


@dataclass(frozen=True)
class AgentSettings:
    max_agents: int = 8
    allowed_models: tuple[str, ...] = ()
    enabled: bool = False


@dataclass(frozen=True)
class Access:
    """Permissions for one invocation, with absolute roots from the trusted config.

    A readable directory grants no write access and a writable directory
    grants no read access. Creating a file needs a permitted write target.
    Editing an existing file also requires the caller to check read access.
    """

    workspace: Path
    readable: tuple[Path, ...]
    writable: tuple[Path, ...]
    config: Path | None
    trace: Path | None = None
    write_approval: str = "always"
    default_configs: tuple[Path, ...] = ()
    history_days: int = 0  # Zero means no automatic chat history.

    worker_identity: str = ""
    approve: Callable[[str, str | None, str], bool] | None = None  # Worker relays a proposal to the CLI.
    # A read-only chat must still distrust Git executables writable by its siblings.
    git_exclusions: tuple[Path, ...] = ()
    agents: AgentSettings = AgentSettings()
    credentials: tuple[str, ...] = ()  # Environment variable names only, as for SSH.

    commands: dict = field(default_factory=dict, repr=False)
    unavailable_commands: dict = field(default_factory=dict, repr=False)

    @property
    def session_dir(self):
        return self.config.parent / SESSION_DIR

    @property
    def allows_command_rewrites(self):
        """Mundane cannot limit a process to a subdirectory or preview its edits."""
        return self.write_approval == "never" and "." in self.relative_roots(self.writable)

    def relative_roots(self, roots):
        """Express grants inside the workspace as paths for listings and Git.

        A grant covering the workspace becomes ".". Disjoint grants vanish.
        An empty result means no access, so callers must avoid unscoped Git
        commands when the list is empty.
        """
        if protected(self.workspace):
            return []
        if any(within(self.workspace, root) for root in roots):
            return ["."]
        return [root.relative_to(self.workspace).as_posix() for root in roots
                if within(root, self.workspace) and not protected(root)]

    def _require_allowed(self, path, roots):
        if protected(path):
            raise PermissionError("Git metadata and saved sessions are unavailable to tools.")
        if not within(path, self.workspace):
            raise PermissionError("Outside workspace.")
        if not any(within(path, root) for root in roots):
            raise PermissionError("Directory access denied.")

    def _check(self, name, roots, *, deleted=False):
        path = self.workspace / relative_path(name)
        self._require_allowed(path, roots)
        # Only Git deletions can refer to children of a directory replaced by a file.
        missing = (FileNotFoundError, NotADirectoryError) if deleted else FileNotFoundError
        try:
            resolved = path.resolve(strict=True)
        except missing:
            # A deletion can remove the parent too. Resolve existing
            # ancestors, but keep requiring a real parent for writes.
            if path.is_symlink():
                raise PermissionError("Broken link.")
            resolved = path.parent.resolve(strict=not deleted) / path.name
        except RuntimeError:
            raise PermissionError("Cannot resolve workspace path.") from None
        self._require_allowed(resolved, roots)
        if resolved == self.trace:
            raise PermissionError("Active trace is unavailable to tools.")
        try:
            info = resolved.stat()
        except missing:
            return resolved
        # A second name can be in a private directory. Resolving links cannot tell.
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise PermissionError("Hard-linked files are unavailable to tools.")
        return resolved

    def check_read(self, name: str, *, deleted=False) -> Path:
        return self._check(name, self.readable, deleted=deleted)

    def discovery_path(self, name: str) -> Path | None:
        """Skip links during discovery, allowing ordinary Windows case differences."""
        resolved = self.check_read(name)
        requested = self.workspace / name
        if requested.parts == resolved.parts:
            return resolved
        if requested != resolved:
            return None
        # Windows path equality folds case. A case-only difference can
        # still hide a junction, so inspect each component on this slow path.
        path = self.workspace
        for part in requested.relative_to(self.workspace).parts:
            path /= part
            if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return None
        return resolved

    def check_write(self, name: str) -> Path:
        """Return a permitted target. The edit tool separately enforces approval."""
        path = self._check(name, self.writable)
        if path.parts != (self.workspace / relative_path(name)).parts:
            raise PermissionError("Writes through links are forbidden.")
        # A new override could change permissions on the next invocation.
        if path.name.lower() == "config.toml" and path.parent.name.lower() == ".mundane":
            raise PermissionError("Cannot write a Mundane configuration file.")
        for config in (self.config, *self.default_configs):
            if config is None:
                continue
            if path == config or (path.exists() and config.exists() and path.samefile(config)):
                raise PermissionError("Cannot write a Mundane configuration file.")
        return path

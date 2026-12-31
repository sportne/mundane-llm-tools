"""Store chat sessions and expire unkept ones beside the active config.

The metadata file selects a complete context and a committed prefix of
the original exchanges. Hold a process lock while writing or deleting.
Only application-generated IDs determine new session directory names.
"""

import json
import os
import re
import stat
import time
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Lock

from .access import within
from .images import MAX_IMAGES
from .message_times import valid_timestamp
from .terminal import progress


LEGACY_NAME = re.compile(r"[a-z0-9-]{1,19}-(\d{8}-\d{6})(?:-\d+)?", re.ASCII)
SESSION_ID = re.compile("[0-9a-f]{32}")
LABEL = re.compile("[a-z0-9][a-z0-9-]{0,63}")
LOG_NAME = re.compile(r"chat-[0-9a-f]{32}\.jsonl")
CONTEXTS = ("context.json", "context-2.json")
# On Windows, even resolving a file during a catalog scan can block
# replacement. Guard validation through close, never a whole scan or save.
catalog_lock = Lock()


def remove_expired_logs(directory, days):
    """An old log may still be open in another chat. Retry it at next startup."""
    cutoff = int(time.time()) - days * 86400
    for path in directory.iterdir():
        if not LOG_NAME.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError as error:
            progress(f"Could not clean up history log {path.name}: {error}")


def check_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve(strict=True).parts != path.parts:
        raise ValueError("Expected a regular session file.")


def check_directory(directory):
    if directory.resolve(strict=True).parts != directory.parts or not directory.is_dir():
        raise ValueError("Expected a regular session directory.")


def prepare_directory(directory):
    directory.mkdir(mode=0o700, exist_ok=True)
    check_directory(directory)
    # A project-local config can put the session folder in a Git worktree.
    try:
        with (directory / ".gitignore").open("x", encoding="utf-8") as ignore:
            ignore.write("*\n")
    except FileExistsError:
        pass


@dataclass(frozen=True)
class Info:
    id: str
    name: str
    workspace: str
    readable: list[str]
    created: int
    updated: int
    turns: int
    kept: bool
    context: str = "context.json"
    boundary: int = 0
    count: int = 0
    version: int = 1
    legacy: str = ""
    ssh_host: str = ""
    pending: str = ""
    pending_at: int | None = None
    pending_images: int = 0

    def path(self, name):
        if not self.ssh_host:
            return Path(name)
        # The worker reports its native canonical spelling, including UNC paths.
        return PurePosixPath(name) if self.workspace.startswith("/") else PureWindowsPath(name)

    def compatible(self, access):
        if self.ssh_host != access.ssh_host or self.workspace != str(access.workspace):
            return False
        return all(any(within(self.path(path), root) for root in access.readable)
                   for path in self.readable)

    def label(self):
        stamp = datetime.fromtimestamp(self.updated / 1e9).strftime("%Y-%m-%d %H:%M")
        marker = " [kept]" if self.kept else ""
        unit = "turn" if self.turns == 1 else "turns"
        return f"{self.name}{marker}  {stamp}  {self.turns} {unit}"


def valid_scope(info):
    workspace = info.path(info.workspace)
    if not workspace.is_absolute() or not isinstance(info.readable, list):
        return False
    for name in info.readable:
        path = info.path(name)
        if ".." in path.parts or not within(path, workspace):
            return False
    return True


def read_catalog_json(path):
    with catalog_lock:
        check_file(path)
        text = path.read_text(encoding="utf-8")
    return json.loads(text)


def metadata(directory):
    check_directory(directory)
    try:
        data = read_catalog_json(directory / "metadata.json")
        if isinstance(data, dict):
            data.setdefault("ssh_host", "")  # Sessions created before SSH are local.
            data.setdefault("pending", "")  # Older sessions only stored completed turns.
            data.setdefault("pending_at", None)
            data.setdefault("pending_images", 0)
        info = Info(**data)
        if data.keys() == asdict(info).keys() and valid_metadata(info, directory):
            return info
    except (TypeError, ValueError, RecursionError):
        pass
    raise ValueError("Invalid session metadata.")


def valid_metadata(info, directory):
    if not isinstance(info.ssh_host, str) or not isinstance(info.workspace, str):
        return False
    if not isinstance(info.pending, str) or not valid_timestamp(info.pending_at):
        return False
    if (type(info.pending_images) is not int or not 0 <= info.pending_images <= MAX_IMAGES
            or (info.pending_images and not info.pending)):
        return False
    info.pending.encode("utf-8")  # Reject invalid surrogate escapes before displaying the prompt.
    if type(info.version) is not int or info.version != 1:
        return False
    if info.id != directory.name.removeprefix("deleting-") or info.context not in CONTEXTS:
        return False
    if not LABEL.fullmatch(info.name) or (info.legacy != "" and not LEGACY_NAME.fullmatch(info.legacy)):
        return False
    numbers = (info.created, info.updated, info.turns, info.boundary, info.count)
    if not all(type(n) is int and n >= 0 for n in numbers):
        return False
    return (info.updated < 2**63 and info.count <= info.boundary
            and isinstance(info.kept, bool) and valid_scope(info))


def check_current(directory, info):
    if metadata(directory) != info:
        raise ValueError("Session changed on disk. Reload it before continuing.")


def acquire(directory, *, wait=False, create=True):
    """Lock a directory. Use create=False when opening must not create files."""
    check_directory(directory)
    path = directory / ".lock"
    file = None
    if create:
        try:
            file = open(path, "x+b", opener=lambda p, flags: os.open(p, flags, 0o600))
        except FileExistsError:
            pass
    if file is None:
        check_file(path)
        file = path.open("r+b")
    try:
        if os.name == "nt":
            import msvcrt
            mode = msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK
            msvcrt.locking(file.fileno(), mode, 1)
        else:
            import fcntl
            mode = fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(file, mode)
        return file
    except OSError as error:
        file.close()
        if wait:
            raise ValueError("Session list is busy. Try again.") from error
        raise ValueError("Session is busy. Close the other chat first.") from error
    except BaseException:
        file.close()
        raise


def open_session(directory):
    # Deletion must release the session lock to rename a directory on Windows.
    # Serialize that gap with new writers, then release the catalog immediately.
    with acquire(directory.parent, wait=True):
        return acquire(directory)


def _replace(temp, path):
    # Readers in other processes can still block a rename. Retry only
    # the replacement of the closed file, releasing the lock between tries.
    for delay in (0.01, 0.02, 0.04, 0.08, None):
        try:
            with catalog_lock:
                os.replace(temp, path)
            return
        except PermissionError as error:
            if delay is None or os.name != "nt" or getattr(error, "winerror", None) not in (5, 32):
                raise
            time.sleep(delay)


def atomic_write(path, data):
    check_directory(path.parent)
    temp = path.with_suffix(".tmp")
    if temp.exists():
        check_file(temp)
        temp.unlink()
    file = open(temp, "xb", opener=lambda p, flags: os.open(p, flags, 0o600))
    try:
        with file:
            file.write(data)
        _replace(temp, path)
    except BaseException:
        # A locked temp can also resist cleanup. Preserve the save error.
        with suppress(OSError):
            temp.unlink()
        raise


def publish(directory, info):
    atomic_write(directory / "metadata.json", json.dumps(asdict(info)).encode("utf-8"))


def stored(root, *, strict=False):
    if not root.exists():
        return
    check_directory(root)
    for directory in root.iterdir():
        if SESSION_ID.fullmatch(directory.name):
            try:
                yield metadata(directory)
            except (OSError, ValueError, RuntimeError) as error:
                if isinstance(error, FileNotFoundError):
                    # An empty directory may be waiting for its first save.
                    if not strict or not any((directory / f).exists() for f in (*CONTEXTS, "history.jsonl")):
                        continue
                if strict:
                    raise ValueError("Cannot determine the latest session. Start chat and use /load.") from error
                progress(f"Cannot list session {directory.name}: {error}")


def legacy_names(base):
    if base.exists():
        check_directory(base)
        for path in base.glob("*.json"):
            if LEGACY_NAME.fullmatch(path.stem) and path.is_file() and not path.is_symlink():
                yield path.stem


def discard_unpublished(directory):
    """A failed first write has no session to clean up at later startups."""
    try:
        check_directory(directory)
        if not (directory / "metadata.json").exists():
            # A reader may have released a temp since atomic_write tried to remove it.
            for name in ("context.json", "history.jsonl", ".lock", "context.tmp", "metadata.tmp"):
                (directory / name).unlink(missing_ok=True)
            directory.rmdir()
    except OSError as error:
        progress(f"Could not clean up incomplete session: {error}")


def session_files(directory):
    files = list(directory.iterdir())
    for path in files:
        if path.name not in (*CONTEXTS, ".lock", "metadata.json", "history.jsonl",
                             "metadata.tmp", "context.tmp", "context-2.tmp"):
            raise ValueError("Unexpected file in session directory.")
        check_file(path)
    return files


def finish_removal(directory):
    # Keep the identifying metadata until every data file has been removed.
    metadata(directory)
    for path in session_files(directory):
        if path.name != "metadata.json":
            path.unlink()
    (directory / "metadata.json").unlink()
    directory.rmdir()


def remove_session(root, info):
    """Take the complete session out of the picker before deleting any files."""
    directory = root / info.id
    pending = root / ("deleting-" + info.id)
    with acquire(root, wait=True):
        with acquire(directory):
            check_current(directory, info)
            session_files(directory)
        directory.rename(pending)
        try:
            finish_removal(pending)
        except OSError as error:
            raise OSError("Session removed from list. File cleanup pending until recording is enabled.") from error


def cleanup(root, days):
    remove_expired_logs(root, days)
    for directory in root.glob("deleting-*"):
        if SESSION_ID.fullmatch(directory.name.removeprefix("deleting-")):
            try:
                with acquire(root, wait=True):
                    finish_removal(directory)
            except (OSError, ValueError, RuntimeError) as error:
                progress(f"Could not finish deleting session {directory.name}: {error}")

    cutoff = time.time_ns() - days * 86400 * 10**9
    for info in stored(root):
        if not info.kept and info.updated < cutoff:
            try:
                remove_session(root, info)
            except (ValueError, OSError, RuntimeError) as error:
                progress(f"Could not expire session {info.id}: {error}")

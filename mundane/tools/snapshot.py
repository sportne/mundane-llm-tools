"""Capture local review evidence in disposable Git trees, never the user's index."""

import hashlib
import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

from ..access import protected, within
from ..interaction import check_cancelled
from .git import Repository, WorkingTree, object_id, pathspecs


LOCAL_MODES = ("staged", "uncommitted")
LOCAL_LABELS = {"staged": "Staged changes (HEAD → index)",
                "uncommitted": "Working-tree changes (HEAD → tracked working files)"}
RETRY = "Local review evidence changed. Compare again (or rerun review) to capture fresh evidence."
CONFLICTS = "The index contains unresolved conflicts. Resolve and stage them before retrying review."
MAX_CAPTURE_FILE = 16 * 1024 * 1024
MAX_CAPTURE_SCAN = 1024 * 1024 * 1024
MAX_CAPTURE_COPY = 256 * 1024 * 1024
CAPTURE_HINT = "Narrow the readable roots or use staged review."


def records(data):
    return data.rstrip(b"\0").split(b"\0") if data else []


def file_version(info, *, cross_source=False):
    # On Windows only the path lookup infers execute bits from the filename.
    # The path and handle can also disagree on ctime. Keep both checks when
    # comparing two observations from the same source.
    windows_pair = cross_source and os.name == "nt"
    mode = info.st_mode & ~0o111 if windows_pair else info.st_mode
    version = (info.st_dev, info.st_ino, mode, info.st_nlink, info.st_size, info.st_mtime_ns)
    return version if windows_pair else (*version, info.st_ctime_ns)


class LocalRepository(Repository):
    def __init__(self, access, mode, storage):
        WorkingTree.__init__(self, access)
        self.check_checkout()
        if self.run("prefix").strip():
            raise ValueError("Use the Git repository root as --workspace.")
        self.base = self.head_commit()
        self.storage = Path(storage)
        objects = self._invoke(["rev-parse", "--path-format=absolute", "--git-path", "objects"])
        # C-style quoting also handles directories containing the alternate-list separator.
        alternate = '"' + ''.join(f"\\{byte:03o}" for byte in objects.removesuffix(b"\n")) + '"'
        # Keep repository-local attributes, filters, index extensions and other
        # configuration out of the conversion and evidence commands. Only the
        # original objects are available as a read-only alternate.
        fmt = "sha256" if len(self.base) == 64 else "sha1"
        self.snapshot_env = {"GIT_DIR": str(self.storage / ".git"), "GIT_WORK_TREE": str(self.storage),
                             "GIT_ALTERNATE_OBJECT_DIRECTORIES": alternate, "GIT_ATTR_NOSYSTEM": "1"}
        self.private = False
        self.in_snapshot(["init", "--quiet", "--template=", f"--object-format={fmt}"])
        self.in_snapshot(["config", "--local", "core.attributesFile", os.devnull])
        self.object_format = fmt
        self.base_entries = self.committed_entries()
        if mode == "uncommitted":
            self.filemode = self.config_bool("core.filemode")
            self.symlinks = self.config_bool("core.symlinks")
            autocrlf = self._invoke(["config", "--default", "false", "--get", "core.autocrlf"]).decode().rstrip("\n")
            self.in_snapshot(["config", "--local", "core.autocrlf", autocrlf])
        first = self.capture(mode)
        check_cancelled()
        if self.capture(mode) != first or self.head_commit() != self.base:
            raise ValueError(RETRY)
        self.base_tree = self.tree(self.base_entries)
        self.head = self.tree(first)
        self.private = True

    def in_snapshot(self, args, data=b"", attributes=None, *, worktree=None, preview_start=None):
        env = self.snapshot_env if worktree is None else self.snapshot_env | {"GIT_WORK_TREE": str(worktree)}
        return super()._invoke(args, data, attributes, cwd=worktree or self.storage, extra_env=env,
                               preview_start=preview_start)

    def _invoke(self, args, stdin=b"", attributes=None, **kwargs):
        if getattr(self, "private", False):
            return self.in_snapshot(args, stdin, attributes, **kwargs)
        return super()._invoke(args, stdin, attributes, **kwargs)

    def attribute_source(self, oid):
        return self.base

    def head_commit(self):
        try:
            return self.resolve("HEAD")
        except ValueError:
            raise ValueError("Local review needs a HEAD commit. Make an initial commit before retrying.") from None

    def config_bool(self, name):
        return self._invoke(["config", "--bool", "--default", "true", "--get", name]).strip() == b"true"

    def allowed(self, raw_path):
        name = os.fsdecode(raw_path)
        if not any(r == "." or name == r or name.startswith(r + "/") for r in self.roots):
            return False
        path = self.workspace / name
        if protected(path) or (self.access.trace and within(path, self.access.trace)):
            return False
        try:
            normalized, = self.paths(name)
        except (OSError, ValueError):
            normalized = None
        if normalized != name:
            raise ValueError(f"Local review cannot represent the tracked path {ascii(name)}. "
                             "Rename the file or narrow the readable roots.")
        return True

    def committed_entries(self):
        result = {}
        for entry in records(self._invoke(["ls-tree", "-r", "-z", self.base, "--", *self.roots])):
            header, path = entry.split(b"\t", 1)
            if self.allowed(path):
                mode, _, oid = header.split()
                result[path] = (mode, oid)
        return result

    def capture(self, mode):
        staged = records(self._invoke(["ls-files", "--stage", "-t", "-z"]))
        if any(entry.split(b"\t", 1)[0].split()[-1] != b"0" for entry in staged):
            raise ValueError(CONFLICTS)
        if os.name == "nt" and "." not in self.roots:
            # Include staged deletions. Check spelling without opening any working files.
            names = self._invoke(["ls-files", "--cached", "-z", "--with-tree=" + self.base, "--",
                                  *pathspecs(self.roots, icase=True)])
            self.check_index_case(self.roots, map(os.fsdecode, records(names)))
        if mode == "staged":
            # Unlike ls-files --stage, this treats intent-to-add entries as unstaged.
            changes = iter(records(self._invoke([
                "diff", "--cached", "--raw", "--no-abbrev", "-z", "--ita-invisible-in-index",
                "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none",
                self.base, "--", *pathspecs(self.roots),
            ])))
            result = self.base_entries.copy()
            for header, path in zip(changes, changes, strict=True):
                _, new_mode, _, oid, status = header.split()
                if status == b"U":
                    raise ValueError(CONFLICTS)
                if self.allowed(path):
                    if new_mode == b"000000":
                        result.pop(path, None)
                    else:
                        result[path] = (new_mode, oid)
            return result
        entries = {}
        for entry in staged:
            check_cancelled()
            header, path = entry.split(b"\t", 1)
            if self.allowed(path):
                tag, index_mode, oid, _ = header.split()
                entries[path] = (tag, index_mode, oid)
        for path, (_, index_mode, _) in entries.items():
            if index_mode == b"160000":
                raise ValueError(f"Working-tree review does not capture submodule state: {os.fsdecode(path)}. "
                                 "Use staged review for recorded gitlinks.")
        return self.working_entries(entries, self.check_attributes(entries))

    def check_attributes(self, entries):
        convert = {}
        if not entries:
            return convert
        # A named driver may be configured globally (e.g. LFS) even though the
        # isolated Git process can't see it. Never guess what it would produce.
        reply = iter(records(self.in_snapshot(["check-attr", "-z", "--stdin", "--all"],
                                             b"\0".join(entries) + b"\0", self.base)))
        filters = {}
        for path, attribute, value in zip(reply, reply, reply, strict=True):
            if attribute == b"filter":
                filters[path] = entries[path][1:]
            elif attribute in (b"working-tree-encoding", b"text", b"eol", b"crlf", b"ident"):
                convert.setdefault(path, set()).add(attribute)
        if filters:
            # check-attr prints the same text for filter=set and a bare filter.
            # Exclude boolean and unspecified attributes, leaving named drivers.
            self.load_index(filters)
            drivers = records(self.in_snapshot(["ls-files", "-z", "--", ":(exclude,attr:filter)",
                                                ":(exclude,attr:-filter)", ":(exclude,attr:!filter)"],
                                               attributes=self.base))
            if drivers:
                raise ValueError("Working-tree review cannot apply an external clean filter: "
                                 f"{os.fsdecode(drivers[0])}. Use staged review for the recorded blob.")
        return convert

    def working_entries(self, entries, convert):
        result, normalized, links = {}, [], []
        copied = scanned = 0
        with TemporaryDirectory(prefix="files-", dir=self.storage) as scratch:
            worktree = Path(scratch)
            for path, (tag, index_mode, oid) in entries.items():
                check_cancelled()
                item = self.working_entry(os.fsdecode(path), index_mode, skipped=tag == b"S",
                                          remaining=MAX_CAPTURE_SCAN - scanned)
                if item is None:
                    continue
                mode, data = item
                result[path] = (mode, oid)
                if data is None:
                    continue
                scanned += len(data)
                # HEAD attributes can transform even bytes identical to the index.
                attrs = convert.get(path, ())
                needs_conversion = (b"working-tree-encoding" in attrs or
                                    b"ident" in attrs and b"$Id:" in data or
                                    attrs and b"\r\n" in data)
                if not needs_conversion or mode == b"120000":
                    digest = hashlib.new(self.object_format)
                    digest.update(f"blob {len(data)}\0".encode())
                    digest.update(data)
                    if digest.hexdigest().encode() == oid:
                        continue
                copied += len(data)
                if copied > MAX_CAPTURE_COPY:
                    raise ValueError(f"Working-tree review exceeds its capture copy limit "
                                     f"({MAX_CAPTURE_COPY} bytes). {CAPTURE_HINT}")
                target = worktree / os.fsdecode(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(data)
                (links if mode == b"120000" else normalized).append(path)

            if normalized:
                # Unlike hashing a stream with --path, Git's check-in path loads the
                # reference index for autocrlf's existing-CRLF rule. Give it only
                # captured copies, in a repo with no external driver configuration.
                self.load_index({path: entries[path][1:] for path in normalized})
                specs = b"".join(b":(literal)" + path + b"\0" for path in normalized)
                self.in_snapshot(["add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul"],
                                 specs, self.base, worktree=worktree)
                converted = {}
                for entry in records(self.in_snapshot(["ls-files", "--stage", "-z"])):
                    header, path = entry.split(b"\t", 1)
                    _, oid, _ = header.split()
                    converted[path] = oid
                if converted.keys() != set(normalized):
                    raise ValueError("Git could not normalize all captured files. Use staged review.")
                for path, oid in converted.items():
                    result[path] = (result[path][0], oid)
            if links:
                # Printable workspace paths cannot contain LF. Prefix with ./ so Git
                # never treats a leading quote in a pathname as C-style quoting.
                oids = self.in_snapshot(["hash-object", "-w", "--no-filters", "--stdin-paths"],
                                        b"".join(b"./" + path + b"\n" for path in links),
                                        worktree=worktree).splitlines()
                for path, oid in zip(links, oids, strict=True):
                    result[path] = (b"120000", object_id(oid.decode()).encode())
        return result

    def working_entry(self, name, index_mode, *, skipped, remaining):
        path = self.workspace / name
        try:
            # Check the parent even for symlinks, whose text (not target) is Git evidence.
            parent = self.access.check_read(path.parent.relative_to(self.workspace).as_posix(), deleted=True)
            if parent.parts != path.parent.parts:
                raise PermissionError("Working-tree review cannot read through a directory link.")
            before = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return (index_mode, None) if skipped else None
        if stat.S_ISLNK(before.st_mode):
            data = os.fsencode(os.readlink(path))
            mode = b"120000"
        elif getattr(before, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            raise PermissionError("Working-tree review cannot read a reparse point.")
        elif stat.S_ISDIR(before.st_mode):
            return None
        elif stat.S_ISREG(before.st_mode):
            self.check_regular(name, path, before)
            if before.st_size > MAX_CAPTURE_FILE:
                raise ValueError(f"Working-tree file exceeds the capture limit ({MAX_CAPTURE_FILE} bytes): "
                                 f"{name}. {CAPTURE_HINT}")
            if before.st_size > remaining:
                raise ValueError(f"Working-tree review exceeds its capture scan limit "
                                 f"({MAX_CAPTURE_SCAN} bytes). {CAPTURE_HINT}")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if file_version(opened, cross_source=True) != file_version(before, cross_source=True):
                    raise ValueError(RETRY)
                data = stream.read(before.st_size + 1)
                if (len(data) != before.st_size
                        or file_version(os.fstat(stream.fileno())) != file_version(opened)):
                    raise ValueError(RETRY)
            self.check_regular(name, path, before)
            if index_mode == b"120000" and not self.symlinks:
                mode = index_mode
            elif not self.filemode:
                mode = b"100755" if index_mode == b"100755" else b"100644"
            else:
                mode = b"100755" if before.st_mode & stat.S_IXUSR else b"100644"
        else:
            raise ValueError("Working-tree review needs regular files or Git symlinks. Check tracked paths.")
        if len(data) > remaining:  # Link text has no portable lstat size on Windows.
            raise ValueError(f"Working-tree review exceeds its capture scan limit "
                             f"({MAX_CAPTURE_SCAN} bytes). {CAPTURE_HINT}")
        if file_version(path.lstat()) != file_version(before):
            raise ValueError(RETRY)
        # Recheck the parent too: a link's text is allowed, reading through one is not.
        if self.access.check_read(path.parent.relative_to(self.workspace).as_posix(),
                                  deleted=True).parts != path.parent.parts:
            raise ValueError(RETRY)
        return mode, data

    def check_regular(self, name, path, before):
        if (self.access.check_read(name).parts != path.parts
                or file_version(path.lstat()) != file_version(before)):
            raise ValueError(RETRY)

    def load_index(self, entries):
        self.in_snapshot(["read-tree", "--empty"])
        data = b"".join(mode + b" " + oid + b"\t" + path + b"\0"
                        for path, (mode, oid) in entries.items())
        if data:
            self.in_snapshot(["update-index", "-z", "--index-info"], data)

    def tree(self, entries):
        self.load_index(entries)
        return object_id(self.in_snapshot(["write-tree"]).decode().strip())

    def revision(self, name):
        if name in ("base", self.base):
            return self.base_tree
        return super().revision(name)

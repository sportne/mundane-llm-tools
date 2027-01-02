"""Run a fixed set of Git operations for working-tree chat and commit review.

Resolve the executable once and construct argument lists here so model
inputs stay separate from command options. Reviews pin both revisions to
object IDs and read committed blobs directly. Historical paths are checked
against permitted roots independently of the current checkout.
"""

import errno
import os
import re
import stat
import subprocess
from pathlib import Path

from ..access import PROTECTED_NAMES, relative_path
from ..interaction import check_cancelled
from . import MAX_FILE_BYTES, page
from .preview import read_preview


def git_environment():
    """Give each Git invocation a fresh environment without inherited credentials or Git settings."""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
           if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    return env


def page_patch(text, start):
    # Keep CRLF changes visible and distinct from a literal backslash followed by r.
    if "\r" not in text:
        return page(text, start)
    return "[Patch shows carriage returns as \\r and backslashes as \\\\]\n" + page(text, start, escape_cr=True)


def find_git(writable):
    """Trust absolute PATH entries, never a working-directory search or PATHEXT."""
    name = "git.exe" if os.name == "nt" else "git"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(entry)
        if not directory.is_absolute():
            continue
        candidate = directory / name
        try:
            target = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if any(candidate.is_relative_to(root) or target.is_relative_to(root) for root in writable):
            continue
        if os.name == "nt" and target.suffix.lower() != ".exe":
            continue
        if target.is_file() and os.access(target, os.X_OK):
            return str(target)
    raise RuntimeError("Git executable required on an absolute PATH entry outside writable directories.")


def object_id(value):
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value):
        raise ValueError("Expected a full Git object ID.")
    return value


def pathspecs(paths, *, icase=False):
    # Only fixed exclusions use Git globs. Keep caller paths literal.
    if not paths:
        raise ValueError("Git requires a readable path.")
    prefix = ":(literal,icase)" if icase else ":(literal)"
    specs = [prefix + path for path in paths]
    for name in PROTECTED_NAMES:
        specs.append(f":(exclude,icase,glob)**/{name}")
        specs.append(f":(exclude,icase,glob)**/{name}/**")
    return specs


class WorkingTree:
    def __init__(self, access):
        self.access = access
        self.workspace = access.workspace
        self.roots = access.relative_roots(access.readable)
        if not self.roots:
            raise PermissionError("No readable directories in workspace.")
        self.git = find_git(access.writable + access.git_exclusions)

    def check_checkout(self):
        if self._invoke(["rev-parse", "--is-inside-work-tree"]).strip() != b"true":
            raise ValueError("Use a Git working tree as the workspace.")

    def paths(self, path):
        if not path or path == ".":
            return self.roots
        # Git tree names are case-sensitive even on Windows. Never resolve
        # staged or committed paths through files or links in the working tree.
        name = relative_path(path).as_posix()
        if not any(r == "." or name == r or name.startswith(r + "/") for r in self.roots):
            raise PermissionError("Path outside readable directories.")
        return [name]

    def check_worktree(self, paths, *, deleted=False):
        # Git for Windows follows directory junctions even in ls-files.
        # Recheck before each operation in case the checkout changed.
        pending = []
        for name in paths:
            path = self.access.check_read(name, deleted=deleted)
            if path.parts != (self.workspace / name).parts:
                raise PermissionError("Git scope changed. Check the readable directories.")
            if os.name == "nt" and path.is_dir():
                pending.append(path)
        while pending:
            check_cancelled()
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.name.lower() in PROTECTED_NAMES:
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        raise PermissionError("Git scope contains a Windows link. Select a narrower path.")
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)

    @staticmethod
    def check_index_case(paths, files):
        prefixes = tuple(path + "/" for path in paths)
        if any(name not in paths and not name.startswith(prefixes) for name in files):
            raise ValueError("Path case differs from the Git index. Align the spelling or search "
                             "from a readable parent directory.")

    def working_files(self, paths, matches=None):
        """List existing files by name. A match grants no access to its contents."""
        self.check_worktree(paths)
        def names(flags, *, icase=False):
            args = ["ls-files", "-z", *flags, "--", *pathspecs(paths, icase=icase)]
            return set(os.fsdecode(self._invoke(args)).split("\0")) - {""}

        if os.name == "nt" and "." not in paths:
            # Git's index can retain an older spelling after a case-only rename.
            # Probe only the index with icase. Never broaden a working-tree scan.
            files = names(["--cached"], icase=True)
            self.check_index_case(paths, files)
            # A tracked regular file cannot also contain untracked children.
            # Recheck its type because a directory can replace an index entry.
            if (len(paths) != 1 or files != {paths[0]}
                    or not (self.workspace / paths[0]).is_file()):
                files.update(names(["--others", "--exclude-standard"]))
        else:
            files = names(["--cached", "--others", "--exclude-standard"])
        directories = {}
        for name in sorted(files):
            check_cancelled()
            if matches is not None and not matches(name):
                continue
            if not name.isprintable():
                continue
            parent, _, leaf = name.rpartition("/")
            try:
                if parent not in directories:
                    # Cached paths may still name children of a directory
                    # replaced by a symlink in the working tree.
                    directories[parent] = self.access.discovery_path(parent or ".")
                folder = directories[parent]
                if folder is not None and stat.S_ISREG((folder / leaf).lstat().st_mode):
                    yield name
            except (OSError, RuntimeError, ValueError):
                continue

    def allowed_change(self, name):
        # Git can report a deletion after the whole directory is gone.
        try:
            self.access.check_read(name, deleted=True)
            return True
        except (OSError, RuntimeError, ValueError):
            return False

    def status(self, paths):
        self.check_worktree(paths, deleted=True)
        args = ["status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                "--ignore-submodules=all", "--", *pathspecs(paths)]
        # Porcelain names start at the repository root, even in a subdirectory.
        prefix = ""
        if not (self.workspace / ".git").exists():
            prefix = self.run("prefix").removesuffix("\n")
        lines = []
        for record in os.fsdecode(self._invoke(args)).split("\0"):
            if not record:
                continue
            if len(record) < 4 or record[2] != " " or not record[3:].startswith(prefix):
                raise ValueError("Unexpected Git status output.")
            name = record[3 + len(prefix):]
            if name.isprintable():
                lines.append(record[:3] + name)
        return "\n".join(lines)

    def working_diff(self, paths, *, staged=False):
        args = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                "--ignore-submodules=all", "--relative"]
        if staged:
            args.append("--cached")
        else:
            self.check_worktree(paths, deleted=True)
            changes = self._invoke([*args, "--name-only", "-z", "--", *pathspecs(paths)])
            paths = [name for name in os.fsdecode(changes).split("\0")
                     if name and self.allowed_change(name)]
            if not paths:
                return ""  # An empty pathspec would ask for the entire patch.
        return self._invoke([*args, "--", *pathspecs(paths)]).decode("utf-8", errors="replace")

    def run(self, operation, *, paths=(), ref="", oid="", query="", commits=(), preview_start=None):
        if operation in ("changed", "patch", "search", "history"):
            paths = pathspecs(paths)
        stdin = b""
        attributes = None
        match operation:
            case "ignored":
                args = ["check-ignore", "-z", "--stdin"]
                stdin = ("\0".join(paths) + "\0").encode()
            case "prefix":
                args = ["rev-parse", "--show-prefix"]
            case "resolve":
                if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", ref) or ".." in ref:
                    raise ValueError("Expected a commit ID or local ref.")
                args = ["rev-parse", "--verify", "--end-of-options", ref + "^{commit}"]
            case "merge-base":
                base, head = commits
                args = ["merge-base", "--all", object_id(base), object_id(head)]
            case "changed" | "patch":
                base, head = commits
                attributes = self.attribute_source(head)
                flag = "--name-status" if operation == "changed" else "--patch"
                args = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                        "--no-color", "--ignore-submodules=none", flag,
                        object_id(base), object_id(head), "--", *paths]
                if preview_start is not None:
                    return self._invoke(args, attributes=attributes, preview_start=preview_start)
            case "entry":
                args = ["ls-tree", "-z", object_id(oid), "--", *paths]
            case "size" | "blob":
                args = ["cat-file", "-s" if operation == "size" else "blob", object_id(oid)]
            case "search":
                attributes = self.attribute_source(oid)
                if not query or "\0" in query or "\n" in query:
                    raise ValueError("Specify a single literal search term.")
                args = ["grep", "--no-textconv", "--no-color", "-n", "-I", "-F",
                        "-e", query, object_id(oid), "--", *paths]
            case "history":
                base, head = commits
                attributes = head
                # Subjects can name files outside a restricted scope.
                fmt = "%h %as %s" if self.roots == ["."] else "%h %as"
                args = ["log", "--no-show-signature", "--no-notes", "--format=" + fmt,
                        object_id(base) + ".." + object_id(head), "--", *paths]
            case _:
                raise ValueError("Unsupported Git operation.")

        return self._invoke(args, stdin, attributes).decode("utf-8", errors="replace")

    def attribute_source(self, oid):
        return oid

    def environment(self):
        return git_environment()

    def _invoke(self, args, stdin=b"", attributes=None, *, cwd=None, extra_env=None, preview_start=None):
        options = ["--literal-pathspecs"] if args[0] == "ls-tree" else []
        if attributes:
            # An older Git must reject the option rather than silently use
            # uncommitted attributes to classify committed files as binary.
            options.append("--attr-source=" + object_id(attributes))
        command = [self.git, "--no-pager", *options, "--no-replace-objects",
                   "--no-optional-locks", "-c", "core.fsmonitor=false",
                   "-c", "core.quotePath=false", "-c", "color.ui=false", *args]
        try:
            check_cancelled()
            env = self.environment() | (extra_env or {})
            if preview_start is not None:
                return read_preview(command, cwd or self.workspace, env, preview_start)
            if args == ["config", "--default", "false", "--get", "core.autocrlf"]:
                # The checkout can inherit this setting from Git for Windows or
                # the user's defaults. Only the fixed lookup sees those files.
                # Conversion, filters and all evidence commands stay isolated.
                env.pop("GIT_CONFIG_NOSYSTEM", None)
                env.pop("GIT_CONFIG_GLOBAL", None)
                env.update({k: os.environ[k] for k in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME") if k in os.environ})
            result = subprocess.run(command, cwd=cwd or self.workspace, env=env,
                                    timeout=30,
                                    capture_output=True, input=stdin, shell=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Git {args[0]} timed out.") from None
        except OSError as error:
            if error.errno == errno.E2BIG or getattr(error, "winerror", None) == 206:
                raise ValueError("Git argument list too long. Select a narrower path.") from None
            raise
        if result.returncode == 1 and args[0] == "merge-base":
            raise ValueError("No common ancestor found in the available history. "
                             "Choose Branch tips to compare the commits directly.")
        if result.returncode and not (args[0] in ("check-ignore", "grep") and result.returncode == 1):
            if b"detected dubious ownership" in result.stderr:
                raise ValueError("Git rejected the repository ownership. Run Git as the project owner "
                                 "or match the worker account to the owner of the mounted checkout.")
            if attributes and b"--attr-source" in result.stderr:
                raise ValueError("Review requires Git with --attr-source support. Upgrade Git on the workspace host.")
            raise ValueError(f"Git {args[0]} failed. Check repository and inputs.")
        return result.stdout


def revision_error(label):
    return (f"Cannot resolve {label}. Use a local branch, tag or commit ID available in this "
            "repository. Revision expressions such as HEAD~1 are unsupported.")


class Repository(WorkingTree):
    def __init__(self, access, base, head, *, merge_base=False):
        super().__init__(access)
        if self.run("prefix").strip():
            raise ValueError("Use the Git repository root as --workspace.")
        self.base = self.resolve(base, "Base")
        self.head = self.resolve(head, "Head")
        if merge_base:
            # Pin one baseline for patches, source reads and repository guidance.
            ancestor = self.run("merge-base", commits=(self.base, self.head)).strip()
            if "\n" in ancestor:
                raise ValueError("Multiple best common ancestors found. "
                                 "Choose Branch tips to compare the commits directly.")
            self.base = object_id(ancestor)

    def resolve(self, ref, label="revision"):
        try:
            value = self.run("resolve", ref=ref)
        except ValueError:
            raise ValueError(revision_error(label)) from None
        return object_id(value.strip())

    def revision(self, name):
        if name in ("base", self.base):
            return self.base
        if name in ("head", self.head):
            return self.head
        raise ValueError("Use base or head.")

    def preview(self, path, start):
        if not isinstance(path, str) or not path or path == "." or type(start) is not int or start < 1:
            raise ValueError("Expected a patch path and positive starting line.")
        return self.run("patch", commits=(self.revision("base"), self.head),
                        paths=self.paths(path), preview_start=start)

    def diff(self, path="", start=1, *, names=False):
        text = self.run("changed" if names else "patch", commits=(self.revision("base"), self.head),
                        paths=self.paths(path))
        if not text:
            return ""
        return page(text, start) if names else page_patch(text, start)

    def read(self, revision, path, start=1, *, optional=False):
        rev = self.revision(revision)
        if not path or path == ".":
            raise ValueError("Specify a file.")
        name, = self.paths(path)
        entry = self.run("entry", oid=rev, paths=[name])
        if not entry.startswith(("100644 blob ", "100755 blob ")):
            if optional:
                return ""
            raise ValueError("Expected a regular file in this revision.")
        oid = entry.partition("\t")[0].split()[2]
        if int(self.run("size", oid=oid)) > MAX_FILE_BYTES:
            if optional:
                return ""
            raise ValueError("File exceeds 4 MB. Use search.")
        text = self.run("blob", oid=oid)
        if "\0" in text:
            if optional:
                return ""
            raise ValueError("Binary file.")
        if optional:
            return text[:8000]
        return f"{rev}:{name}\n" + page(text, start, numbered=True)

    def search(self, revision, query, path="", start=1):
        text = self.run("search", query=query, oid=self.revision(revision), paths=self.paths(path))
        return page(text, start)

    def history(self, path="", start=1):
        text = self.run("history", commits=(self.base, self.head), paths=self.paths(path))
        return page(text, start)

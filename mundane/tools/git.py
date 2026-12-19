"""Scoped Git commands for review and working-tree inspection."""

import os
import re
import subprocess
from pathlib import Path

from ..access import relative_path


def page(text, start, *, numbered=False, limit=12000):
    return page_lines(text.splitlines(), start, numbered=numbered, limit=limit)


def page_lines(source, start, *, numbered=False, limit=12000):
    if start < 1:
        raise ValueError("start must be a positive line number.")
    lines = []
    size = 0
    for n, line in enumerate(source, 1):
        if n < start:
            continue
        if lines and size + len(line) + 24 > limit:
            lines.append(f"[More available: repeat with start={n}]")
            break
        if len(line) > limit:
            line = line[:limit] + " [long line truncated]"
        lines.append(f"{n}: {line}" if numbered else line)
        size += len(lines[-1]) + 1
    return "\n".join(lines) or "(no lines)"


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


class WorkingTree:
    def __init__(self, access):
        self.workspace = access.workspace
        self.roots = access.relative_roots(access.readable)
        if not self.roots:
            raise PermissionError("No readable directories in workspace.")
        self.git = find_git(access.writable)

    def run(self, operation, *, paths=(), ref="", oid="", query="", commits=()):
        # Only these operations can reach subprocess.run. Paths are always
        # literal operands after --, or NUL-delimited input to check-ignore.
        stdin = b""
        match operation:
            case "files":
                args = ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths]
            case "ignored":
                args = ["check-ignore", "-z", "--stdin"]
                stdin = ("\0".join(paths) + "\0").encode()
            case "status":
                args = ["status", "--short", "--no-renames", "--untracked-files=all",
                        "--ignore-submodules=all", "--", *paths]
            case "unstaged" | "staged":
                flags = ["--cached"] if operation == "staged" else []
                args = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                        "--ignore-submodules=all", "--relative", *flags, "--", *paths]
            case "prefix":
                args = ["rev-parse", "--show-prefix"]
            case "resolve":
                if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", ref) or ".." in ref:
                    raise ValueError("Expected a commit ID or local ref.")
                args = ["rev-parse", "--verify", "--end-of-options", ref + "^{commit}"]
            case "changed" | "patch":
                base, head = commits
                flag = "--name-status" if operation == "changed" else "--patch"
                args = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                        "--no-color", "--ignore-submodules=none", flag,
                        object_id(base), object_id(head), "--", *paths]
            case "entry":
                args = ["ls-tree", "-z", object_id(oid), "--", *paths]
            case "size" | "blob":
                args = ["cat-file", "-s" if operation == "size" else "blob", object_id(oid)]
            case "search":
                if not query or "\0" in query or "\n" in query:
                    raise ValueError("Specify a single literal search term.")
                args = ["grep", "--no-textconv", "--no-color", "-n", "-I", "-F",
                        "-e", query, object_id(oid), "--", *paths]
            case "history":
                base, head = commits
                # Subjects can name files outside a restricted scope.
                fmt = "%h %as %s" if self.roots == ["."] else "%h %as"
                args = ["log", "--no-show-signature", "--no-notes", "--format=" + fmt,
                        object_id(base) + ".." + object_id(head), "--", *paths]
            case _:
                raise ValueError("Unsupported Git operation.")

        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
               if k in os.environ}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")
        literal = [] if operation == "ignored" else ["--literal-pathspecs"]
        command = [self.git, "--no-pager", *literal, "--no-replace-objects",
                   "--no-optional-locks", "-c", "core.fsmonitor=false",
                   "-c", "core.quotePath=false", "-c", "color.ui=false", *args]
        try:
            result = subprocess.run(command, cwd=self.workspace, env=env, timeout=30,
                                    capture_output=True, input=stdin, shell=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Git {args[0]} timed out.") from None
        if result.returncode and not (operation in ("ignored", "search") and result.returncode == 1):
            raise ValueError(f"Git {args[0]} failed. Check repository and inputs.")
        return result.stdout.decode("utf-8", errors="replace")


class Repository(WorkingTree):
    def __init__(self, access, base, head):
        super().__init__(access)
        if self.run("prefix").strip():
            raise ValueError("Use the Git repository root as --workspace.")
        self.base = self.resolve(base)
        self.head = self.resolve(head)

    def resolve(self, ref):
        return object_id(self.run("resolve", ref=ref).strip())

    def revision(self, name):
        if name in ("base", self.base):
            return self.base
        if name in ("head", self.head):
            return self.head
        raise ValueError("Use base or head.")

    def paths(self, path):
        if not path or path == ".":
            return self.roots
        # Git tree names are case-sensitive even on Windows. Never resolve
        # historical paths through files or links in the working tree.
        name = relative_path(path).as_posix()
        if not any(r == "." or name == r or name.startswith(r + "/") for r in self.roots):
            raise PermissionError("Path outside review scope.")
        return [name]

    def diff(self, path="", start=1, *, names=False):
        text = self.run("changed" if names else "patch", commits=(self.base, self.head),
                        paths=self.paths(path))
        return page(text, start) if text else ""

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
        if int(self.run("size", oid=oid)) > 4_000_000:
            raise ValueError("File exceeds 4 MB. Use search.")
        text = self.run("blob", oid=oid)
        if "\0" in text:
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

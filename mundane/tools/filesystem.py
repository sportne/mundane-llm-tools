"""Expose permitted working-tree operations to chat.

Discovery uses Git's tracked and non-ignored file list when available and
walks ordinary directories elsewhere. A listed name can still be unreadable.
Search and direct reads check the full path before opening each file.
The chat tool list reflects the workspace, Git availability and whether the
current approval policy permits edits in this terminal.
"""

import os
import stat
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from ..access import PROTECTED_NAMES, protected, within
from . import Tool, page, page_lines, source_lines, text_file, tool_map
from .edits import EditFile, WriteFile, writes_enabled
from .git import WorkingTree, page_patch


def in_git(access):
    # Respect Git's discovery boundary for workspaces nested in a checkout.
    ceilings = os.environ.get("GIT_CEILING_DIRECTORIES", "").split(os.pathsep)
    for folder in (access.workspace, *access.workspace.parents):
        if folder != access.workspace and str(folder) in ceilings:
            break
        if (folder / ".git").exists():
            return True
    return False


def discover(access, path, git, pattern=None):
    def matches(name):
        return (pattern is None or fnmatchcase(name, pattern)
                or fnmatchcase(name.rpartition("/")[2], pattern))

    if path in (".", ""):
        base = access.workspace
        roots = access.relative_roots(access.readable)
    else:
        base = access.check_read(path)
        roots = [base.relative_to(access.workspace).as_posix()]
    if not roots:
        return
    if git:
        yield from git.working_files(roots, matches)
        return

    # A nested grant may be readable even if its parent cannot be listed.
    # Walk it independently and skip it during the parent's traversal.
    grants = dict.fromkeys(roots)
    for grant in access.readable:
        if within(grant, base) and not protected(grant):
            grants[grant.relative_to(access.workspace).as_posix()] = None
    for root in grants:
        try:
            folder = access.check_read(root)
        except (OSError, RuntimeError, ValueError):
            continue
        if folder.parts != (access.workspace / root).parts:
            continue  # A grant may have been replaced by a link.
        if folder.is_file():
            if matches(root):
                yield root
            continue
        for directory, dirs, files in os.walk(folder):
            here = Path(directory)
            prefix = here.relative_to(access.workspace).as_posix()
            # Validate each child directory before os.walk enters it. A link
            # or junction does not have the same resolved path components.
            allowed = []
            for child in sorted(dirs):
                name = child if prefix == "." else prefix + "/" + child
                if name in grants:
                    continue
                try:
                    if access.check_read(name).parts == (here / child).parts:
                        allowed.append(child)
                except (OSError, RuntimeError, ValueError):
                    continue
            dirs[:] = allowed
            for file in sorted(files):
                name = file if prefix == "." else prefix + "/" + file
                if not matches(name) or not file.isprintable() or file.lower() in PROTECTED_NAMES:
                    continue
                try:
                    if stat.S_ISREG((here / file).lstat().st_mode):
                        yield name
                except OSError:
                    continue


@dataclass
class Location:
    path: str = "."
    start: int = 1


@dataclass
class File:
    path: str


@dataclass
class Read:
    path: str
    start: int = 1
    end: int = 0


@dataclass
class Find:
    pattern: str
    path: str = "."
    start: int = 1


@dataclass
class Search:
    query: str
    path: str = "."
    start: int = 1


class TreeTool(Tool):
    def __init__(self, git):
        self.git = git


class ListDirectory(TreeTool):
    name = "list_directory"
    description = "List immediate entries at path (default .). Start at result 1."
    input_model = Location

    def execute(self, access, args):
        if args.path in (".", ""):
            roots = access.relative_roots(access.readable)
            if roots != ["."]:
                return page_lines([name + "/" for name in roots], args.start)
        folder = access.check_read(args.path or ".")
        # Keep the leading ./ at the root so Git treats a leading colon literally.
        prefix = folder.relative_to(access.workspace).as_posix()
        entries = {}
        with os.scandir(folder) as directory:
            for entry in directory:
                leaf = entry.name
                if not leaf.isprintable() or leaf.lower() in PROTECTED_NAMES:
                    continue
                name = f"{prefix}/{leaf}"
                entries[name] = leaf + ("/" if entry.is_dir(follow_symlinks=False) else "")
        if entries and self.git:
            ignored = self.git.run("ignored", paths=entries)
            for name in ignored.split("\0"):
                entries.pop(name, None)
        return page_lines(sorted(entries.values()), args.start)


class FindFiles(TreeTool):
    name = "find_files"
    description = "Find non-ignored files recursively by glob, e.g. *.py. Start at result 1."
    input_model = Find

    def execute(self, access, args):
        matches = discover(access, args.path, self.git, args.pattern)
        return page_lines(matches, args.start)


class FileInfo(Tool):
    name = "get_file_info"
    description = "Inspect a file or directory in the working tree."
    input_model = File

    def execute(self, access, args):
        path = access.check_read(args.path)
        return "directory" if path.is_dir() else f"file, {path.stat().st_size} bytes"


class ReadFile(Tool):
    name = "read_file"
    description = "Read numbered UTF-8 lines. Optional start (1) and inclusive end (0 for EOF)."
    input_model = Read

    def execute(self, access, args):
        if args.end and args.end < args.start:
            raise ValueError("end must be at least start.")
        content = text_file(access.check_read(args.path))
        lines = source_lines(content)[:args.end or None]
        return f"working tree:{args.path}\n" + page_lines(lines, args.start, numbered=True)


class SearchText(TreeTool):
    name = "search_text"
    description = "Find literal text in non-ignored UTF-8 files up to 4 MB. Start at match 1."
    input_model = Search

    def execute(self, access, args):
        if not args.query:
            raise ValueError("Specify a nonempty search query.")

        def matches():
            for name in discover(access, args.path, self.git):
                try:
                    content = text_file(access.check_read(name))
                except (OSError, ValueError):
                    continue
                for number, line in enumerate(source_lines(content), 1):
                    if args.query in line:
                        yield f"{name}:{number}: {line}"

        return "working tree\n" + page_lines(matches(), args.start)


class Status(TreeTool):
    name = "git_status"
    description = "Show scoped Git status including untracked files. Start at result 1."
    input_model = Location

    def execute(self, access, args):
        return page(self.git.status(self.git.paths(args.path)), args.start)


@dataclass
class Changes(Location):
    staged: bool = False


class WorkingDiff(TreeTool):
    name = "git_diff"
    description = "Show unstaged changes, or staged changes with staged=true. Start at patch line 1."
    input_model = Changes

    def execute(self, access, args):
        paths = self.git.paths(args.path)
        return page_patch(self.git.working_diff(paths, staged=args.staged), args.start)


def chat_definitions(git=None):
    """Describe all workspace tools without probing the client filesystem."""
    return [ListDirectory(git), FindFiles(git), FileInfo(), ReadFile(), SearchText(git),
            Status(git), WorkingDiff(git), EditFile(), WriteFile()]


def chat_tools(access):
    git = WorkingTree(access) if in_git(access) and access.relative_roots(access.readable) else None
    allow_writes = writes_enabled(access) and bool(access.relative_roots(access.writable))
    tools = []
    for tool in chat_definitions(git):
        if isinstance(tool, (Status, WorkingDiff)) and not git:
            continue
        if tool.writes and not allow_writes:
            continue
        tools.append(tool)
    return tool_map(tools)

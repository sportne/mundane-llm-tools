"""Expose permitted working-tree operations to chat.

Discovery uses Git's tracked and non-ignored file list when available and
walks ordinary directories elsewhere. Direct reads still check their paths.
The chat tool list reflects the workspace, Git availability and whether the
current approval policy permits edits in this terminal.
"""

import os
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from ..access import SESSION_DIR
from . import Tool, page, page_lines, text_file
from .edits import EditFile, WriteFile, writes_enabled
from .git import WorkingTree


def in_git(access):
    root = access.workspace
    return any((p / ".git").exists() for p in (root, *root.parents))


def scope(access, path):
    if path in (".", ""):
        return access.relative_roots(access.readable)
    checked = access.check_read(path)
    return [checked.relative_to(access.workspace).as_posix()]


def discover(access, path, git):
    roots = scope(access, path)
    if not roots:
        return
    if git:
        names = git.run("files", paths=roots)
        for name in sorted(set(names.split("\0")) - {""}):
            try:
                if access.check_read(name).is_file():
                    yield name
            except (OSError, RuntimeError, ValueError):
                continue
        return

    for root in roots:
        folder = access.check_read(root)
        if folder.is_file():
            yield root
            continue
        for directory, dirs, files in os.walk(folder):
            here = Path(directory)
            # Never descend into a link, junction or nested repository metadata.
            dirs[:] = sorted(d for d in dirs if d.lower() not in (".git", SESSION_DIR)
                             and not (here / d).is_symlink()
                             and (here / d).resolve().parts == (here / d).parts)
            for file in sorted(files):
                name = (here / file).relative_to(access.workspace).as_posix()
                try:
                    if access.check_read(name).is_file():
                        yield name
                except (OSError, RuntimeError, ValueError):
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
        roots = scope(access, args.path)
        if args.path in (".", "") and roots != ["."]:
            return page_lines([name + "/" for name in roots], args.start)
        folder = access.check_read(args.path or ".")
        entries = {}
        for entry in folder.iterdir():
            name = entry.relative_to(access.workspace).as_posix()
            try:
                allowed = access.check_read(name)
            except (OSError, RuntimeError, ValueError):
                continue
            entries[name] = entry.name + ("/" if allowed.is_dir() else "")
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
        matches = (name for name in discover(access, args.path, self.git)
                   if fnmatchcase(name, args.pattern) or fnmatchcase(Path(name).name, args.pattern))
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
        lines = content.splitlines()[:args.end or None]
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
                for number, line in enumerate(content.splitlines(), 1):
                    if args.query in line:
                        yield f"{name}:{number}: {line}"

        return "working tree\n" + page_lines(matches(), args.start)


class Status(TreeTool):
    name = "git_status"
    description = "Show scoped Git status including untracked files. Start at result 1."
    input_model = Location

    def execute(self, access, args):
        return page(self.git.run("status", paths=scope(access, args.path)), args.start)


@dataclass
class Changes(Location):
    staged: bool = False


class WorkingDiff(TreeTool):
    name = "git_diff"
    description = "Show unstaged changes, or staged changes with staged=true. Start at patch line 1."
    input_model = Changes

    def execute(self, access, args):
        operation = "staged" if args.staged else "unstaged"
        return page(self.git.run(operation, paths=scope(access, args.path)), args.start)


def chat_definitions(git=None):
    """Describe all workspace tools without probing the client filesystem."""
    return [ListDirectory(git), FindFiles(git), FileInfo(), ReadFile(), SearchText(git),
            Status(git), WorkingDiff(git), EditFile(), WriteFile()]


def chat_tools(access):
    git = WorkingTree(access) if in_git(access) and access.relative_roots(access.readable) else None
    allow_writes = writes_enabled(access) and bool(access.relative_roots(access.writable))
    tools = {}
    for tool in chat_definitions(git):
        if isinstance(tool, (Status, WorkingDiff)) and not git:
            continue
        if tool.writes and not allow_writes:
            continue
        tools[tool.name] = tool
    return tools

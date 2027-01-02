"""Expose permitted working-tree operations to chat.

Discovery uses Git's tracked and non-ignored file list when available and
walks ordinary directories elsewhere. A listed name can still be unreadable.
Search and direct reads check the full path before opening each file.
The chat tool list reflects the workspace, Git availability and whether the
current approval policy permits edits in this terminal.
"""

import os
import stat
from dataclasses import dataclass, fields
from fnmatch import fnmatchcase
from pathlib import Path

from ..access import PROTECTED_NAMES, protected, within
from ..interaction import check_cancelled
from . import PAGE_LIMIT, Tool, page, page_lines, source_lines, text_file, tool_map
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


def discover(access, path, git, pattern=None, *, direct_file=False):
    def matches(name):
        return (pattern is None or fnmatchcase(name, pattern)
                or fnmatchcase(name.rpartition("/")[2], pattern))

    if path in (".", ""):
        base = access.workspace
        roots = access.relative_roots(access.readable)
    else:
        base = access.discovery_path(path)
        if base is None:
            raise ValueError("Search skips links. Use a direct path to the target.")
        roots = [base.relative_to(access.workspace).as_posix()]
        # An explicit text search can read a permitted ignored file. Keep
        # glob discovery and directory searches on the normal Git path.
        if git and direct_file and base.is_file():
            yield roots[0]
            return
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
            folder = access.discovery_path(root)
        except (OSError, RuntimeError, ValueError):
            continue
        if folder is None:
            continue  # A grant may have been replaced by a link.
        if folder.is_file():
            if matches(root):
                yield root
            continue
        for directory, dirs, files in os.walk(folder):
            check_cancelled()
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
                    if access.discovery_path(name) is not None:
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


@dataclass
class ChatSearch(Search):
    context: int = 0
    view: str = "lines"

    def __post_init__(self):
        if self.view not in ("lines", "files"):
            raise ValueError("view must be 'lines' or 'files'.")
        if self.view == "files":
            if self.context:
                raise ValueError("context must be 0 for view='files'. Use view='lines' for context.")
            if self.start < 1:
                raise ValueError("start must be a positive file number.")
        if not 0 <= self.context <= 5:
            raise ValueError("context must be between 0 and 5.")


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
                check_cancelled()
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
        lines = source_lines(content)
        if args.end:
            del lines[args.end:]
        return f"working tree:{args.path}\n" + page_lines(lines, args.start, numbered=True)


class SearchText(TreeTool):
    name = "search_text"
    description = "Find literal text in non-ignored UTF-8 files up to 4 MB. Start at match 1."
    input_model = Search

    def files(self, access, args):
        if not args.query:
            raise ValueError("Specify a nonempty search query.")
        for name in discover(access, args.path, self.git, direct_file=True):
            check_cancelled()
            try:
                content = text_file(access.check_read(name))
            except (OSError, ValueError):
                continue
            lines = source_lines(content) if args.query in content else None
            del content  # Do not hold a second copy while yielding or reading the next file.
            if lines:
                yield name, lines

    def matches(self, access, args):
        for name, lines in self.files(access, args):
            for index, line in enumerate(lines):
                if args.query in line:
                    yield name, lines, index

    def execute(self, access, args):
        hits = (f"{name}:{i + 1}: {lines[i]}" for name, lines, i in self.matches(access, args))
        return "working tree\n" + page_lines(hits, args.start)


class ChatSearchText(SearchText):
    description = ("Find literal text in UTF-8 files up to 4 MB. Scope path to a file (even if ignored) or "
                   "folder (skips Git-ignored files). Default view='lines' shows 0-5 context lines per side. "
                   "Use view='files' for counts and sample line numbers (context=0). "
                   "Start at match 1 or matching file 1.")
    input_model = ChatSearch

    def schema(self):
        schema = super().schema()
        fields = schema["function"]["parameters"]["properties"]
        fields["context"].update(minimum=0, maximum=5)
        fields["start"].update(minimum=1)
        fields["view"].update(enum=["lines", "files"])
        return schema

    def execute(self, access, args):
        if args.view == "files":
            return file_page(self.files(access, args), args)
        if not args.context:
            return super().execute(access, args)
        if args.start < 1:
            raise ValueError("start must be a positive match number.")
        header = "working tree (> marks a match)"
        parts = [header]
        remaining = PAGE_LIMIT - len(header)
        previous, end = None, 0
        for number, (name, lines, i) in enumerate(self.matches(access, args), 1):
            if number < args.start:
                continue
            # Add each hit once. Context stops at another hit, even if that
            # hit belongs to a different page. Reuse lines already printed.
            rows = match_window(lines, i, args, end if name == previous else 0)
            path = f"\n{name}" if name != previous else ""
            # Reserve a continuation for the next hit. Never split a window
            # across pages or return a cursor pointing back to the same hit.
            space = remaining - len(path) - len(more_matches(number + 1))
            # Check lengths before copying potentially multi-megabyte lines.
            prefixes = [f"\n{'>' if j == i else ' '} {j + 1}: " for j in rows]
            size = sum(len(p) + len(lines[j]) for p, j in zip(prefixes, rows))
            if size <= space:
                window = "".join(p + lines[j] for p, j in zip(prefixes, rows))
            else:
                if previous is not None:
                    parts.append(more_matches(number))
                    break
                if space < 64:  # Even a numbered excerpt needs room for its label.
                    parts.append("\n[Match omitted because its path exceeds the page budget]")
                    remaining = 0
                    previous = name
                    continue
                window = short_match(lines[i], i, args.query, space)
            parts.extend((path, window))
            remaining -= len(path) + len(window)
            previous, end = name, rows.stop
        return "".join(parts) if previous is not None else "working tree\n(no lines)"


def file_page(files, args):
    header = "working tree (start counts matching files, keep query, path and view=files)"
    parts = [header]
    remaining = PAGE_LIMIT - len(header)
    number = 0
    for name, lines in files:
        count = 0
        sample = []
        for i, line in enumerate(lines, 1):
            if i % 4096 == 0:
                check_cancelled()
            if args.query in line:
                count += 1
                if number + 1 < args.start:
                    break  # Earlier pages only need a single hit to count the file.
                if count <= 5:
                    sample.append(str(i))
        if not count:
            continue
        number += 1
        if number < args.start:
            continue
        unit = "line" if count == 1 else "lines"
        label = "first 5: " if count > 5 else ""
        summary = f" | {count} matching {unit} | {label}{','.join(sample)}"
        # Reserve the next cursor even for the first row, which must always advance.
        space = remaining - len(more_matches(number + 1))
        if 1 + len(name) + len(summary) > space:
            if number > args.start:
                parts.append(more_matches(number))
                break
            name = "[Path omitted because it exceeds the page budget]"
        row = f"\n{name}{summary}"
        parts.append(row)
        remaining -= len(row)
    return "".join(parts) if number >= args.start else header + "\n(no files)"


def match_window(lines, index, args, end):
    left = index
    right = index + 1
    while left > max(end, index - args.context) and args.query not in lines[left - 1]:
        left -= 1
    while right < min(len(lines), index + args.context + 1) and args.query not in lines[right]:
        right += 1
    return range(left, right)


def more_matches(start):
    return f"\n[More available: repeat with start={start}]"


def short_match(line, index, query, space):
    """A single oversized window must still return its hit and make progress."""
    prefix = f"\n> {index + 1}: "
    if len(prefix) + len(line) + len("\n[context omitted]") <= space:
        return prefix + line + "\n[context omitted]"
    note = "\n[long line truncated, context omitted]"
    width = space - len(prefix) - len(note)
    # Keep the literal visible even when it is near the end of a long line.
    start = min(line.index(query), max(0, len(line) - width))
    return prefix + line[start:start + width] + note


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


# Delegation is opt-in. A new chat tool does not automatically become an agent reader.
READERS = (ListDirectory, FindFiles, FileInfo, ReadFile, ChatSearchText, Status, WorkingDiff)
READER_FIELDS = {tool.name: {f.name for f in fields(tool.input_model)} for tool in READERS}


def chat_definitions(git=None):
    """Describe all workspace tools without probing the client filesystem."""
    return [ListDirectory(git), FindFiles(git), FileInfo(), ReadFile(), ChatSearchText(git),
            Status(git), WorkingDiff(git), EditFile(), WriteFile()]


def can_edit(access):
    """An exact replacement must be able to read and write the same file."""
    return any(within(read, write) or within(write, read)
               for read in access.readable if access.relative_roots((read,))
               for write in access.writable if access.relative_roots((write,)))


def chat_tools(access):
    allow_reads = bool(access.relative_roots(access.readable))
    git = WorkingTree(access) if allow_reads and in_git(access) else None
    allow_writes = writes_enabled(access) and bool(access.relative_roots(access.writable))
    tools = []
    for tool in chat_definitions(git):
        if not tool.writes and not allow_reads:
            continue
        if isinstance(tool, (Status, WorkingDiff)) and not git:
            continue
        if tool.writes and not allow_writes:
            continue
        if isinstance(tool, EditFile) and not can_edit(access):
            continue
        tools.append(tool)
    return tool_map(tools)


def unavailable_tools(access, tools):
    """Explain missing registrations without probing the controller's filesystem."""
    def reason(tool):
        key = "writable_dirs" if tool.writes else "readable_dirs"
        roots = access.writable if tool.writes else access.readable
        if not access.relative_roots(roots):
            return " ".join(access.grant_notes(key)) or f"No applicable access.{key} grants."
        if not tool.writes:
            return "Git tools require a readable checkout."
        if access.write_approval == "disabled":
            return "access.write_approval disables file editing tools."
        if isinstance(tool, EditFile) and not can_edit(access):
            return "Editing requires overlapping access.readable_dirs and access.writable_dirs."
        return "File edits need an interactive approval interface."

    return {tool.name: reason(tool) for tool in chat_definitions() if tool.name not in tools}

"""Define the complete read-only tool list for a two-commit review.

Tools ask a scoped Repository for changes, files, searches and history.
Keeping these registrations separate from chat keeps working-tree edits
and service results out of a report about two specific snapshots.
"""

from dataclasses import dataclass

from . import Tool, tool_map


@dataclass
class Range:
    path: str = ""
    start: int = 1


@dataclass
class Read:
    revision: str
    path: str
    start: int = 1


@dataclass
class Search:
    revision: str
    query: str
    path: str = ""
    start: int = 1


class ChangedFiles(Tool):
    name = "git_changed_files"
    description = "List changed paths and status. Optional path filter. Start at result line 1."
    input_model = Range

    def execute(self, repo, args):
        return repo.diff(args.path, args.start, names=True)


class Diff(Tool):
    name = "git_diff"
    description = "Show the base-to-head patch. Optional path filter. Start at patch line 1."
    input_model = Range

    def execute(self, repo, args):
        return repo.diff(args.path, args.start)


class ReadFile(Tool):
    name = "git_read_file"
    description = "Read numbered file lines at revision base or head. Start defaults to line 1."
    input_model = Read

    def execute(self, repo, args):
        return repo.read(args.revision, args.path, args.start)


class SearchText(Tool):
    name = "git_search"
    description = "Find literal text at revision base or head. Optional path. Start at match 1."
    input_model = Search

    def execute(self, repo, args):
        return repo.search(args.revision, args.query, args.path, args.start)


class History(Tool):
    name = "git_history"
    description = "List commits in base..head. Optional path filter. Start at result line 1."
    input_model = Range

    def execute(self, repo, args):
        return repo.history(args.path, args.start)


def review_tools(*, local=False):
    tools = [ChangedFiles(), Diff(), ReadFile(), SearchText()]
    if not local:
        tools.append(History())
    return tool_map(tools)

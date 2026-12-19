"""The complete set of tools available to a review."""

from dataclasses import dataclass

from . import Tool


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


def review_tools():
    allowed = [ChangedFiles(), Diff(), ReadFile(), SearchText(), History()]
    return {tool.name: tool for tool in allowed}

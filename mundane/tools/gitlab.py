"""Search GitLab projects and inspect files and merge requests in chat.

Encode a project ID or namespace path for GitLab's v4 API. File reads
include their ref and line numbers. Merge request details, commits and
changed files share a project and request ID so the model can relate
the discussion of a change to the affected source.
"""

from dataclasses import dataclass

from . import page
from .remote import RemoteTool, positive, segment, selected, show


def project(name):
    return "api/v4/projects/" + segment(name)


@dataclass
class Search:
    project: str
    query: str
    ref: str = ""
    page: int = 1
    start: int = 1


class SearchGitLab(RemoteTool):
    name = "search_gitlab_code"
    description = "Search GitLab project (ID or group/repo) blobs. 20 matches per page. start is a result line."
    input_model = Search

    def read(self, args):
        params = {"scope": "blobs", "search": args.query, "page": positive(args.page), "per_page": 20}
        if args.ref:
            params["ref"] = args.ref
        hits = self.client.fetch(project(args.project) + "/search", params)
        matches = [selected(hit, "path", "ref", "startline", "data") for hit in hits[:20]]
        return show({"project": args.project, "matches": matches}, args.start)


@dataclass
class File:
    project: str
    path: str
    ref: str = "HEAD"
    start: int = 1


class ReadGitLabFile(RemoteTool):
    name = "read_gitlab_file"
    description = "Read numbered GitLab file lines at a branch or commit. start defaults to 1."
    input_model = File

    def read(self, args):
        route = project(args.project) + "/repository/files/" + segment(args.path) + "/raw"
        text = self.client.fetch(route, {"ref": args.ref}, raw=True)
        return f"{args.project}@{args.ref}:{args.path}\n" + page(text, args.start, numbered=True)


@dataclass
class MergeRequest:
    project: str
    merge_request_iid: int
    page: int = 1
    start: int = 1


class ReadMergeRequest(RemoteTool):
    name = "read_gitlab_merge_request"
    description = "Inspect GitLab MR details, commits and changed files. 20 per page. start is a result line."
    input_model = MergeRequest

    def read(self, args):
        route = f"{project(args.project)}/merge_requests/{positive(args.merge_request_iid)}"
        params = {"per_page": 20, "page": positive(args.page)}
        mr = self.client.fetch(route)
        result = selected(mr, "iid", "title", "description", "state", "web_url", "diff_refs",
                          "source_branch", "target_branch")
        commits = self.client.fetch(route + "/commits", params)
        changes = self.client.fetch(route + "/diffs", params)
        result["commits"] = [selected(c, "id", "title") for c in commits[:20]]
        result["changes"] = [selected(c, "old_path", "new_path", "new_file", "deleted_file",
                                      "renamed_file", "diff", "collapsed", "too_large")
                             for c in changes[:20]]
        # Give the pager real line boundaries instead of one escaped JSON string.
        for change in result["changes"]:
            if isinstance(change.get("diff"), str):
                change["diff"] = change["diff"].splitlines(keepends=True)
        return show(result, args.start)


TOOLS = [SearchGitLab, ReadGitLabFile, ReadMergeRequest]

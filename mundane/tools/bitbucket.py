"""Read Bitbucket Data Center code, files and pull requests from chat.

Search sends a project query in a POST body. File and pull request reads
use repository routes. Keep server offsets separate from output line
numbers so a caller can page through commits or changes and still resume
a truncated result.
"""

from dataclasses import dataclass

from . import page
from .remote import RemoteTool, offset, positive, segment, selected, show


def repository(args):
    return f"rest/api/1.0/projects/{segment(args.project_key)}/repos/{segment(args.repository_slug)}"


@dataclass
class Search:
    project_key: str
    query: str
    offset: int = 0
    start: int = 1


class SearchBitbucket(RemoteTool):
    name = "search_bitbucket_code"
    description = "Search Bitbucket code in a project. offset is zero-based, start is a result line."
    input_model = Search

    def read(self, args):
        body = {"query": f"project:{args.project_key} {args.query}",
                "entities": {"code": {"start": offset(args.offset), "limit": 20}}}
        result = self.client.fetch("rest/search/latest/search", body=body)
        return show(result.get("code", result), args.start)


@dataclass
class File:
    project_key: str
    repository_slug: str
    path: str
    ref: str = ""
    start: int = 1


class ReadBitbucketFile(RemoteTool):
    name = "read_bitbucket_file"
    description = "Read numbered file lines from Bitbucket at a ref or default branch. start defaults to 1."
    input_model = File

    def read(self, args):
        path = "/".join(segment(part) for part in args.path.split("/"))
        route = repository(args) + "/raw/" + path
        text = self.client.fetch(route, {"at": args.ref} if args.ref else {}, raw=True)
        label = f"{args.project_key}/{args.repository_slug}@{args.ref or 'HEAD'}:{args.path}"
        return label + "\n" + page(text, args.start, numbered=True)


@dataclass
class PullRequest:
    project_key: str
    repository_slug: str
    pull_request_id: int
    offset: int = 0
    start: int = 1


class ReadPullRequest(RemoteTool):
    name = "read_bitbucket_pull_request"
    description = "Read Bitbucket PR, commits and changes. offset is zero-based, start is a result line."
    input_model = PullRequest

    def read(self, args):
        route = f"{repository(args)}/pull-requests/{positive(args.pull_request_id)}"
        params = {"limit": 20, "start": offset(args.offset)}
        pr = self.client.fetch(route)
        result = selected(pr, "id", "title", "description", "state", "links")
        for ref in ("fromRef", "toRef"):
            result[ref] = selected(pr.get(ref, {}), "id", "latestCommit")
        commits = self.client.fetch(route + "/commits", params)
        changes = self.client.fetch(route + "/changes", params)
        result["commits"] = [selected(c, "id", "message") for c in commits["values"][:20]]
        result["changes"] = [selected(c, "type", "path", "srcPath") for c in changes["values"][:20]]
        result["next_commit_offset"] = commits.get("nextPageStart")
        result["next_change_offset"] = changes.get("nextPageStart")
        return show(result, args.start)


TOOLS = [SearchBitbucket, ReadBitbucketFile, ReadPullRequest]

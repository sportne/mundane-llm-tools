"""Look up Jira Data Center issues by JQL or issue key.

Search returns a short list of candidates. A separate read retrieves
selected details for one issue. Restricting the fields at the API keeps
large issue records from filling the conversation during discovery.
"""

from dataclasses import dataclass

from .remote import RemoteTool, offset, segment, selected, show


FIELDS = ("summary", "description", "status", "issuetype", "priority", "assignee",
          "labels", "fixVersions", "updated")


def issue(data):
    fields = selected(data["fields"], *FIELDS)
    if fields.get("assignee"):
        fields["assignee"] = fields["assignee"].get("displayName")
    return {"key": data["key"], **fields}


@dataclass
class Search:
    jql: str
    offset: int = 0
    start: int = 1


class SearchJira(RemoteTool):
    name = "search_jira"
    description = "Search Jira issues with JQL. offset is zero-based, start is a result line."
    input_model = Search

    def read(self, args):
        result = self.client.fetch("rest/api/2/search", {
            "jql": args.jql, "startAt": offset(args.offset), "maxResults": 20,
            "fields": "summary,status,issuetype,priority,updated"})
        return show({"total": result.get("total"), "offset": args.offset,
                     "issues": [issue(i) for i in result["issues"][:20]]}, args.start)


@dataclass
class Issue:
    issue_key: str
    start: int = 1


class ReadIssue(RemoteTool):
    name = "read_jira_issue"
    description = "Read a Jira issue by key, for example PROJ-42. start is a result line."
    input_model = Issue

    def read(self, args):
        route = "rest/api/2/issue/" + segment(args.issue_key)
        data = self.client.fetch(route, {"fields": ",".join(FIELDS)})
        return show(issue(data), args.start)


TOOLS = [SearchJira, ReadIssue]

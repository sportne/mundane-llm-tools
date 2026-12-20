"""Read SonarQube Server analysis results for a project or component.

Use project search to find keys, then inspect issues, quality gates,
measures and rules. Branch and pull request selectors are mutually
exclusive so a finding can be traced to a single analysis scope.
"""

from dataclasses import dataclass

from .remote import RemoteTool, positive, selected, show


def analysis(parameter, key, args):
    if not key.strip() or "," in key:
        raise ValueError("Supply one SonarQube project or component key.")
    if args.branch and args.pull_request:
        raise ValueError("Choose either branch or pull_request.")
    params = {parameter: key}
    if args.branch:
        params["branch"] = args.branch
    if args.pull_request:
        params["pullRequest"] = args.pull_request
    return params


@dataclass
class Projects:
    query: str = ""
    page: int = 1
    start: int = 1


class SearchProjects(RemoteTool):
    name = "search_sonarqube_projects"
    description = ("Find SonarQube project keys by name or key. Omit query to list projects. "
                   "page and result line start are one-based.")
    input_model = Projects

    def read(self, args):
        params = {"qualifiers": "TRK", "p": positive(args.page), "ps": 20}
        if args.query:
            params["q"] = args.query
        data = self.client.fetch("api/components/search", params)
        projects = [selected(c, "key", "name") for c in data["components"][:20]]
        return show({"paging": data["paging"], "projects": projects}, args.start)


@dataclass
class Issues:
    component: str
    branch: str = ""
    pull_request: str = ""
    new_code_only: bool = False
    include_resolved: bool = False
    rule_key: str = ""
    page: int = 1
    start: int = 1


class SearchIssues(RemoteTool):
    name = "search_sonarqube_issues"
    description = ("Find SonarQube issues by project or file component key. Defaults to unresolved. "
                   "Optionally specify branch or pull_request. page and result line start are one-based.")
    input_model = Issues

    def read(self, args):
        params = analysis("components", args.component, args)
        params.update(p=positive(args.page), ps=20)
        if not args.include_resolved:
            params["resolved"] = "false"
        if args.new_code_only:
            params["inNewCodePeriod"] = "true"
        if args.rule_key:
            params["rules"] = args.rule_key
        data = self.client.fetch("api/issues/search", params)
        paths = {c["key"]: c["path"] for c in data.get("components", []) if "path" in c}
        issues = []
        for row in data["issues"][:20]:
            issue = selected(row, "key", "rule", "message", "component", "line", "textRange",
                             "type", "severity", "impacts", "status", "issueStatus", "resolution")
            if row["component"] in paths:
                issue["path"] = paths[row["component"]]
            issues.append(issue)
        return show({"paging": data["paging"], "issues": issues}, args.start)


@dataclass
class QualityGate:
    project_key: str
    branch: str = ""
    pull_request: str = ""
    start: int = 1


class ReadQualityGate(RemoteTool):
    name = "read_sonarqube_quality_gate"
    description = ("Read SonarQube quality gate status and conditions for a project, optionally "
                   "on a branch or pull_request. start is a result line.")
    input_model = QualityGate

    def read(self, args):
        params = analysis("projectKey", args.project_key, args)
        data = self.client.fetch("api/qualitygates/project_status", params)
        return show(data["projectStatus"], args.start)


@dataclass
class Measures:
    component: str
    metric_keys: str = "coverage,ncloc,duplicated_lines_density"
    branch: str = ""
    pull_request: str = ""
    start: int = 1


class ReadMeasures(RemoteTool):
    name = "read_sonarqube_measures"
    description = ("Read SonarQube metrics by project or file component key and optional branch or "
                   "pull_request. metric_keys is comma-separated and defaults to coverage,ncloc,"
                   "duplicated_lines_density. start is a result line.")
    input_model = Measures

    def read(self, args):
        params = analysis("component", args.component, args)
        params["metricKeys"] = args.metric_keys
        data = self.client.fetch("api/measures/component", params)
        return show(selected(data["component"], "key", "name", "path", "measures"), args.start)


@dataclass
class Rule:
    rule_key: str
    start: int = 1


class ReadRule(RemoteTool):
    name = "read_sonarqube_rule"
    description = "Read the explanation and remediation for a SonarQube issue's rule key. start is a result line."
    input_model = Rule

    def read(self, args):
        data = self.client.fetch("api/rules/show", {"key": args.rule_key})
        rule = data["rule"]
        result = selected(rule, "key", "name", "langName", "severity", "impacts")
        result["description"] = rule.get("descriptionSections") or rule.get("htmlDesc")
        return show(result, args.start)


TOOLS = [SearchProjects, SearchIssues, ReadQualityGate, ReadMeasures, ReadRule]

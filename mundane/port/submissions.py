"""Stage results are tool arguments. Only the workflow updates the migration."""

from ..tools import Tool
from . import planning


def fields(required=(), **properties):
    return dict(type="object", properties=properties, required=list(required), additionalProperties=False)


def array(items):
    return dict(type="array", items=items)


TEXT = {"type": "string"}
COMPONENT = fields(("id", "description", "sources", "targets"), id=TEXT, description=TEXT,
                   sources=array(TEXT), targets=array(TEXT), depends=array(TEXT))
FINDING = fields(("issue",), issue=TEXT, file=TEXT, line={"type": "integer", "minimum": 1},
                 severity=TEXT)


def check_fields(values, schema):
    if not isinstance(values, dict):
        raise ValueError("Expected an argument object.")
    for key in values:
        if key not in schema["properties"]:
            raise ValueError(f"Unknown field {key}.")
    for key in schema["required"]:
        if key not in values:
            raise ValueError(f"Missing field {key}.")


def text(values, key):
    value = values[key]
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"Supply nonempty text for {key}.")
    value.encode("utf-8")
    return value.strip()


class Submission(Tool):
    """A fresh instance collects one validated result for one agent turn."""

    result = None

    def schema(self):
        return {"type": "function", "function": dict(name=self.name, description=self.description,
                                                     parameters=self.parameters)}

    def validate(self, values):
        check_fields(values, self.parameters)
        return values

    def execute(self, context, args):
        self.result = self.parse(args)
        return "Submitted."


class SubmitPlan(Submission):
    name = "submit_plan"
    description = "Submit either a complete plan or one clarification question alone. Call separately."
    parameters = fields(components=array(COMPONENT), decisions=array(TEXT), gaps=array(TEXT), question=TEXT)

    def __init__(self, record):
        self.record = record

    def parse(self, args):
        if isinstance(args.get("components"), list):
            for item in args["components"]:
                check_fields(item, COMPONENT)
        return planning.proposal(self.record, args)


class SubmitConversion(Submission):
    name = "submit_conversion"
    description = ("After checking save results, submit actual changes or explain the blocker. "
                   "Call separately after all edits and checks.")
    parameters = fields(("status", "summary"), status={"type": "string", "enum": ["done", "blocked"]},
                        summary=TEXT, risks=array(TEXT))

    def parse(self, args):
        if args["status"] not in ("done", "blocked"):
            raise ValueError("Choose done or blocked.")
        summary = text(args, "summary")
        risks = planning.strings(args, "risks")
        return dict(status=args["status"], summary=summary, risks=risks)


class SubmitReview(Submission):
    name = "submit_review"
    description = ("Submit evidence, coverage limits and all actionable findings. Each issue requires "
                   "correction. Only use an empty findings array if none remain. Call separately.")
    parameters = fields(("evidence", "findings"), evidence=TEXT, findings=array(FINDING), limitations=TEXT)

    def parse(self, args):
        if not isinstance(args["findings"], list):
            raise ValueError("Supply an array of actionable findings.")
        for finding in args["findings"]:
            check_fields(finding, FINDING)
            for key in finding.keys() - {"line"}:
                text(finding, key)
            if "line" in finding and (type(finding["line"]) is not int or finding["line"] < 1):
                raise ValueError("Use a positive line number.")
        return dict(evidence=text(args, "evidence"), findings=args["findings"],
                    limitations=text(args, "limitations") if "limitations" in args else "")


def review_text(review):
    """Format for display and existing reports. Never parse this to decide the verdict."""
    issues = []
    for finding in review["findings"]:
        location = finding.get("file", "")
        if "line" in finding:
            location += ":" + str(finding["line"])
        issues.append(" ".join(filter(None, (location, finding.get("severity"), finding["issue"]))))
    summary = "FIX " + "\n".join(issues) if issues else "PASS " + review["evidence"]
    return "\n".join(filter(None, (summary, review["evidence"] if issues else "", review["limitations"])))

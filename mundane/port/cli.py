"""Plan and perform a named migration between two existing projects."""

import sys
from datetime import datetime

from ..client import Client, ContextTooLarge
from ..config import add_worker_option, credential_values, load_model, resume_hint, warn_permissions
from ..diagnostics import Diagnostics, redact
from ..terminal import discard_pending_input, show_answer
from . import checks
from .questions import Prompt
from .status import recovery


def register(commands):
    parser = commands.add_parser("port", help="Plan or resume a software migration",
                                 description=__doc__)
    add_worker_option(parser)
    task = parser.add_mutually_exclusive_group()
    task.add_argument("--setup", action="store_true", help="Only create or inspect the migration record")
    task.add_argument("--dry-run", action="store_true", help="Save a plan without edits or execution")
    task.add_argument("--repair", metavar="LOG", help="Repair from a workspace log path or - for pasted text")
    task.add_argument("--instruct", metavar="TEXT", help="Assess revised instructions for a saved plan")
    task.add_argument("--reconcile", action="store_true", help="Resolve an interrupted operation without continuing")
    task.add_argument("--reapprove", action="store_true", help="Change approvals and retry deferred components")
    parser.add_argument("--workspace", help="Root containing both projects (absolute remote path for SSH workers)")
    parser.add_argument("--source", help="Existing source directory, relative to the workspace or absolute")
    parser.add_argument("--target", help="Existing destination directory, relative to the workspace or absolute")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--name", dest="migration_name", metavar="NAME",
                        help="New migration name (default: destination directory name)")
    action.add_argument("--resume", metavar="NAME", help="Reopen a migration using its saved paths")
    return parser


def project_path(value, label):
    if value is None:
        print(f"{label} directory: ", file=sys.stderr, end="", flush=True)
        try:
            value = input().strip()
        except EOFError:
            raise ValueError(f"Missing {label.lower()} directory.") from None
    if not value.strip():
        raise ValueError(f"Missing {label.lower()} directory.")
    return value


def ask(prompt):
    text = prompt.text
    if prompt.kind in ("command", "destination", "failures", "correction", "continue", "recover"):
        text += " Type yes:"
    elif prompt.kind == "reconcile":
        text += " Type yes after confirming it is safe to continue without replay:"
    if prompt.kind not in ("goal", "tests", "text") and sys.stdin.isatty():
        try:
            discard_pending_input()
        except OSError as error:
            # Windows also reports NUL as a terminal. Never read an uncleared reply.
            print("Could not clear pending input.", file=sys.stderr)
            raise EOFError from error
    print(text, file=sys.stderr, end=" ", flush=True)
    value = input().strip()
    if value == "/pause" or (prompt.kind in ("plan", "dryRun") and value.lower() == "pause"):
        raise EOFError
    return value


def select(rows):
    if not rows:
        return None
    for number, (updated, name, done, total) in enumerate(rows, 1):
        when = datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M")
        show_answer(f"{number}. {name}  {done}/{total} complete  {when}")
    answer = ask(Prompt("select", "Migration number or Enter for new:"))
    if not answer:
        return None
    if answer.isdecimal() and 1 <= int(answer) <= len(rows):
        return rows[int(answer) - 1][1]
    raise ValueError("Unknown migration number.")


def read_log(record, host, path):
    if path == "-":
        print("Paste diagnostics. Finish with a line containing only a dot.", file=sys.stderr)
        lines = []
        while (line := input()) != ".":
            lines.append(line)
        text = "\n".join(lines)
    else:
        text = host.log(path)
        record.state.setdefault("log_paths", []).append(str(host.access.workspace / path))
    if not text.strip():
        raise ValueError("Empty repair diagnostics.")
    return redact(text, credential_values(host.credentials))


def settings_for_run(options):
    unknown = options.keys() - {"baseline", "correction_retries", "review_model"}
    if unknown:
        raise ValueError(f"Unknown port settings: {sorted(unknown)}")
    retries = options.get("correction_retries", 2)
    if type(retries) is not int or retries < 0:
        raise ValueError("Use a nonnegative integer for port.correction_retries.")
    if not isinstance(options.get("review_model", {}), dict):
        raise ValueError("Use a [port.review_model] table.")
    review = load_model(options["review_model"], "review_model") if "review_model" in options else None
    return review, retries


def run(args, settings, model, options):
    from .host import connect

    if model is None and (args.dry_run or args.repair or args.instruct or args.reapprove):
        raise ValueError("Configure a model to plan, revise or repair a migration.")
    if args.repair == "" or (args.instruct is not None and not args.instruct.strip()):
        raise ValueError("Specify nonempty instructions or a diagnostic path.")
    if (args.repair or args.instruct or args.reapprove or args.reconcile) and not args.resume:
        raise ValueError("Specify --resume NAME for repairs, approvals or new instructions.")
    review, retries = settings_for_run(options)
    with connect(settings, baseline=options.get("baseline", ()), model=model) as host:
        if args.worker:
            from ..remote_worker import destination
            print(destination(settings, host.access.workspace, credential_values(host.credentials)), file=sys.stderr)
            warn_permissions(host.access, remote=settings)
        migrate(args, host, model, review, retries)


def migrate(args, host, model, review, retries):
    from . import store

    if all(value is None for value in (args.resume, args.migration_name, args.source, args.target)):
        try:
            args.resume = select(store.choices(host))
        except EOFError:
            print("Paused before selecting a migration.", file=sys.stderr)
            return

    if args.resume is not None:
        if args.source is not None or args.target is not None:
            raise ValueError("--resume uses saved paths. Omit --source and --target.")
        migration = store.resume(host, args.resume)
        action = "Reopened"
    else:
        source = project_path(args.source, "Source")
        target = project_path(args.target, "Destination")
        name = args.migration_name if args.migration_name is not None else type(host.access.workspace)(target).name
        migration = store.create(host, name, source, target)
        action = "Created"

    with migration as record:
        if (model is None or args.dry_run) and record.state.get("files") and record.status in ("idle", "confirmed"):
            # Inspection still needs to retire stale verification after a manual edit.
            from .changes import observe
            observe(record, host)
        scoped = record.workspace.access
        reads = ", ".join(scoped.relative_roots(scoped.readable))
        show_answer(f"{action} migration {record.name!r}.\n"
                    f"Source: {record.source}\nDestination: {record.target}\n"
                    f"Readable roots: {reads}\nCheckpoint: {record.status}\nReport: {record.report}")
        show_recovery(args, record)
        if model is None and not args.reconcile:
            show_verification(record)
            show_answer("Setup only. No project files changed.")
            return
        from .workflow import ReviewPaused, Workflow
        client = Client(model, Diagnostics(args.verbose)) if model is not None else None
        workflow = Workflow(record, host, client, review, ask, retries)
        try:
            diagnostics = read_log(record, host, args.repair) if args.repair else None
            workflow.run(dry_run=args.dry_run, instruction=args.instruct, diagnostics=diagnostics,
                         reapprove=args.reapprove, reconcile=args.reconcile)
        except EOFError:
            paused = ("plan" if args.dry_run else "instruct" if args.instruct else
                      "reapprove" if args.reapprove and not workflow.reapproved else "repair" if args.repair else None)
            show_recovery(args, record, paused, prefix="Paused. ")
        except ContextTooLarge:
            if record.state.get("repair", {}).get("context_rejected"):
                show_recovery(args, record, prefix="Paused. ")
            raise
        except ReviewPaused as reason:
            print(f"Paused. {reason}", file=sys.stderr)
        else:
            if args.reconcile or recovery(record)["task"] in ("draft", "reapprove"):
                show_recovery(args, record)
        parts = [p for p in record.state.get("components", []) if not p["excluded"]]
        done = sum(p["status"] == "complete" for p in parts)
        final = record.state.get("final", {}).get("status", "pending")
        show_answer(f"Saved {record.name!r}. {done}/{len(parts)} components complete. "
                    f"Integration review: {final}.")
        show_verification(record)
        show_answer(f"Report: {record.report}")


def show_recovery(args, record, paused=None, *, prefix=""):
    decision = recovery(record, paused)
    if decision["task"] == "none":
        return
    print(f"{prefix}{decision['label']}: {decision['reason']} "
          f"Use {resume_hint(args, 'NAME' + decision['flags'])}", file=sys.stderr)
    if decision.get("retry"):
        print(f"Retry saved diagnostics after increasing the budget: {resume_hint(args, 'NAME')}", file=sys.stderr)


def show_verification(record):
    rows = checks.rows(record)
    show_answer("Verification: " + ("; ".join(f"{row['name']} — {row['label']}" for row in rows)
                                    or "No checks configured"))

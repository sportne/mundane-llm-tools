"""One CLI action per invocation. Reading a patch never consumes an approval."""

import sys

from ..diagnostics import redact
from ..terminal import discard_pending_input, progress, show_answer
from . import engine


def register(commands):
    parser = commands.add_parser("merge", help="Review a Git merge or transfer changes between baselines")
    parser.add_argument("--ssh", action="store_true", help="Use the [ssh] workspace from local config")
    parser.add_argument("--workspace", help="Root for source and destination (absolute remote path with --ssh)")
    parser.add_argument("--trace", metavar="PATH",
                        help="Write a new JSONL trace including model requests and tool results (local only)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--active", action="store_true", help="Inspect the current Git merge")
    mode.add_argument("--branches", nargs=2, metavar=("OURS", "THEIRS"))
    mode.add_argument("--merged", metavar="MERGE_COMMIT")
    mode.add_argument("--commit", metavar="COMMIT", help="Transfer a single commit")
    mode.add_argument("--simulate", nargs=2, metavar=("OURS", "THEIRS"),
                      help="Simulate in isolation with full read access. Ignores custom merge drivers")
    mode.add_argument("--series", nargs=2, metavar=("FIRST", "LAST"),
                      help="Transfer consecutive linear commits including both endpoints")
    mode.add_argument("--compare", nargs=2, metavar=("BASE", "HEAD"), help="Net change between snapshots")
    mode.add_argument("--files", nargs=2, metavar=("BEFORE", "AFTER"))
    mode.add_argument("--text", help="Pasted diff or change description")
    mode.add_argument("--patch", help="Workspace diff path, or - for stdin")
    mode.add_argument("--list", action="store_true", help="Show saved merge plans")
    mode.add_argument("--resume", metavar="ID", help="Continue unfinished analysis")
    mode.add_argument("--open", metavar="ID", help="Inspect an existing plan")
    parser.add_argument("--source", help="Git repository directory inside workspace")
    parser.add_argument("--destination", help="Destination directory inside workspace")
    parser.add_argument("--target", help="Explicit workspace file for a single transfer")
    parser.add_argument("--parent", help="Parent number for a single merge commit")
    parser.add_argument("--reimplement", action="store_true",
                        help="With --draft and --instructions, propose equivalent behavior in a new design")
    parser.add_argument("--instructions", help="Constraints or expected behavior")
    parser.add_argument("--item", type=int, help="Change number starting at 1")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--replan", action="store_true", help="Reanalyze the whole plan and discard unsaved drafts")
    actions.add_argument("--draft", action="store_true", help="Prepare a diff without writing")
    actions.add_argument("--apply", action="store_true", help="Review a saved proposal and approve at the prompt")
    actions.add_argument("--skip", action="store_true", help="Set this change aside")
    actions.add_argument("--check", metavar="NAME", help="Run a configured non-writing check for the plan")
    actions.add_argument("--ask", metavar="QUESTION", help="Ask about an opened change")
    return parser


def options(args):
    values = {k: v for k in ("source", "destination", "target", "parent", "instructions")
              if (v := getattr(args, k)) is not None}
    for mode, fields in engine.MODES.items():
        value = getattr(args, mode)
        if value is None or value is False:
            continue
        if fields:
            values.update(zip(fields, [value] if len(fields) == 1 else value, strict=True))
        return dict(mode=mode, **values)
    return dict(mode="text", patch=args.patch, **values)


def approve_check(prompt):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise PermissionError("Running a check requires an interactive terminal.")
    progress(prompt)
    discard_pending_input()
    progress("Type yes to run this command once, Enter to decline")
    try:
        return input().strip().lower() == "yes"
    except EOFError:
        return False


def validate(args):
    """Build the request before connecting. Read stdin only after setup succeeds."""
    for name in ("ask", "check", "open", "resume", "target"):
        value = getattr(args, name)
        if value is not None and not value.strip():
            raise ValueError(f"--{name} cannot be blank.")
    if args.item is not None and (args.replan or args.check):
        raise ValueError("--replan and --check affect the whole plan. Omit --item.")
    if args.open or args.resume or args.list:
        if args.source is not None or args.destination is not None or args.parent is not None:
            raise ValueError("Source, destination and parent are fixed when creating a plan.")
        if not args.draft and (args.target is not None or args.instructions is not None):
            raise ValueError("Use --open ID --item NUMBER --draft to change the target or instructions.")
    if args.parent is not None and args.commit is None:
        raise ValueError("Use --parent with --commit.")
    operation = next((k for k in ("ask", "draft", "apply", "skip") if getattr(args, k)), None)
    if args.reimplement and not args.draft:
        raise ValueError("Use --reimplement with --draft and --instructions.")
    if (operation or args.check or args.replan) and not args.open:
        raise ValueError("Select an existing plan with --open ID.")
    if operation and (not args.item or args.item < 1):
        raise ValueError("Use --open ID --item NUMBER with the selected action.")
    if args.item is not None and not args.open:
        raise ValueError("Use --item with --open ID.")
    if args.list:
        return dict(action="list")
    if args.resume:
        return dict(action="resume", id=args.resume)
    if not args.open:
        inputs = options(args)
        if error := engine.option_error(inputs):
            raise ValueError(error)
        return dict(action="plan", options=inputs)
    if args.replan:
        return dict(action="replan", id=args.open)
    if args.check:
        return dict(action="check", id=args.open, name=args.check)
    request = dict(action=operation or "open", id=args.open)
    if operation:
        request["index"] = args.item - 1
    if args.ask:
        request["question"] = args.ask
    if args.draft:
        request.update(target=args.target, instructions=args.instructions or "")
        if args.reimplement:
            request["strategy"] = "reimplement"
    return request


def run(args, client, files, request):
    if args.list:
        for plan in redact(engine.saved(files.access), client.diagnostics.secrets):
            show_answer(f"{plan['id']}  {plan['title']}")
        return 0
    if request["action"] == "plan":
        if args.patch == "-":
            text = sys.stdin.read(4_000_001)
            if not text.strip():
                raise ValueError("No patch received on stdin. Check the diff passed to --patch -.")
            del request["options"]["patch"]
            request["options"]["text"] = text
        progress("Saving plaintext evidence and analysis beside the configuration under .mundane-llm-tools/merges.")

    result = engine.run(client, files, request, confirm=approve_check)
    show_answer(f"{result['title']}  [{result['id']}]")
    if args.check:
        check = result["checks"][-1]
        code = f" (exit {check['returncode']})" if check["returncode"] is not None else ""
        show_answer(f"{check['name']}  {check['status']}{code}\n{check['output']}")
        return 0 if check["status"] == "passed" else 1
    if args.open and result["instructions"]:
        show_answer(f"Plan instructions\n{result['instructions']}")
    if any(item["status"] == "pending" for item in result["items"]):
        remote = "--ssh " if files.access.ssh_host else ""
        progress(f"Analysis pending. Continue with {remote}--resume {result['id']}.")
    for result_check in result["checks"]:
        suffix = " (older version)" if result_check.get("stale") else ""
        show_answer(f"Check history  {result_check.get('started', '')}  {result_check['name']}  "
                    f"{result_check['status']}{suffix}\n{result_check.get('command', '')}\n{result_check['output']}")
    if args.item is not None and not 1 <= args.item <= len(result["items"]):
        raise ValueError("No such change number.")
    for n, item in enumerate(result["items"], 1):
        if args.item is not None and args.item != n:
            continue
        show_answer(f"\n{n}. {item['path'] or 'Input'}  {item['status']}  {item['target']}")
        for key in ("evidence", "base", "ours", "theirs", "working", "current", "previous", "analysis",
                    "question", "answer", "method", "reason", "diff"):
            if not item.get(key) or (key == "current" and item.get("working") and item["status"] != "saved"):
                continue
            label = {"working": "Working file at analysis", "current": "Last destination excerpt"}.get(key, key.title())
            show_answer(f"\n{label}\n{item[key]}")
    return 0

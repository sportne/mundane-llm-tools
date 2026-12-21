"""Start chat, a two-commit review or an endpoint check from the command line.

This is where trusted configuration, repository guidance and command-specific
tools come together. Chat owns its conversation across turns. Review builds
one task from committed revisions. Doctor needs no workspace access.
"""

import argparse
import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from . import commands
from .agent import run_turn
from .client import Client, doctor
from .config import load
from .workspace import WorkspaceError, prepare
from .diagnostics import Diagnostics, open_trace
from .sessions import Session
from .models import show_models
from .delegated import instructions as delegated_instructions
from .prompts import CHAT, HISTORY, REVIEW
from .terminal import banner, fixed_layout, progress, read_question, show_answer, track_context
from .tools import tool_map, tool_schemas
from .tools.history import SearchHistory
from .tools.remote import service_tools


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="python -m mundane")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="Review two Git commits")
    review.add_argument("base")
    review.add_argument("head")
    doctor = commands.add_parser("doctor", help="Check model connectivity and tool calling")
    discovery = doctor.add_mutually_exclusive_group()
    discovery.add_argument("--list", dest="list_models", action="store_true",
                           help="List models advertised by the primary endpoint without running them")
    discovery.add_argument("--probe-all", action="store_true",
                           help="Test native tool calling on every listed model (may incur charges)")
    chat = commands.add_parser("chat", help="Chat about the working tree")
    chat.add_argument("--resume", action="store_true", help="Continue the most recent compatible chat")
    for command in (review, chat):
        command.add_argument("--ssh", action="store_true", help="Use the [ssh] workspace from local config")
        command.add_argument("--workspace",
                             help="Project root for tool paths and Git (default: launch directory or ssh.workspace). "
                                  "Relative SSH grants follow the remote root.")
        command.add_argument("--fixed", action=argparse.BooleanOptionalAction, default=True,
                             help="Use the fixed layout on supported terminals (default). "
                                  "Use --no-fixed for line-by-line output.")
        command.add_argument("--trace", metavar="PATH", help="New JSONL file inside a writable local workspace directory (local mode only)")
    for command in (review, doctor, chat):
        command.add_argument("--verbose", action="store_true", help="Show model and tool timings")
        command.add_argument("--config", type=Path,
                             help="Use only this TOML file. Default: ~/.mundane/config.toml "
                                  "with overrides from ./.mundane/config.toml.")
        command.add_argument("--model", dest="name")
        command.add_argument("--base-url")
        command.add_argument("--context-window", type=int)
        command.add_argument("--compaction-buffer-percent", type=int,
                             help="Percentage of the effective window to reserve (1-99, default 15)")
        command.add_argument("--max-output-tokens", type=int,
                             help="Cap primary model output per request (0 disables the cap)")
        command.add_argument("--max-rounds", type=int)
        command.add_argument("--tokens-per-minute", type=int,
                             help="Shared model token limit per rolling minute (0 disables)")
        command.add_argument("--connect-timeout-seconds", type=int, help="Connection timeout (default: 10)")
        command.add_argument("--timeout-seconds", type=int, help="Response inactivity timeout (default: 180)")
        command.add_argument("--retries", type=int, help="Transient retries, 0-5 (default: 2)")
    return parser.parse_args(argv)


def review(model, workspace, diagnostics):
    access = workspace.access
    roots = access.relative_roots(access.readable)
    scope = ""
    if roots != ["."]:
        scope = "Review restricted to " + ", ".join(roots) + ".\n"
    if not workspace.changed:
        return scope + "No changes in the permitted scope."

    task = f"{scope}Base: {workspace.base}\nHead: {workspace.head}\nChanged files:\n{workspace.changed}"
    if workspace.guidance:
        task += "\nRepository guidance from base AGENTS.md:\n" + workspace.guidance
    tools = workspace.tools
    messages = [system_message(model, REVIEW, tools), {"role": "user", "content": task}]
    client = Client(model, diagnostics)
    return scope + run_turn(client, messages, tools, workspace.context, base_prompt=REVIEW, review=True)


def system_message(model, text, tools):
    if model.translator:
        text += "\n\n" + delegated_instructions(tool_schemas(tools))
    return {"role": "system", "content": text}


def prepare_chat(workspace, diagnostics, services, history):
    """Pair the enabled tools with instructions describing this workspace."""
    access = workspace.access
    tools = list(workspace.tools.values())
    if services:
        tools.extend(service_tools(services, diagnostics).values())
    instructions = CHAT + f"\nReadable roots: {access.relative_roots(access.readable)}"
    if history:
        tools.append(SearchHistory(history))
        instructions += "\n" + HISTORY
    writable = access.relative_roots(access.writable) if any(t.writes for t in tools) else []
    instructions += f"\nWritable roots: {writable}"
    if writable:
        instructions += f"\nWrite approval: {access.write_approval}"
        if access.write_approval == "never":
            progress("Chat can write to permitted directories without prompting.")
    elif access.write_approval == "always" and access.relative_roots(access.writable):
        progress("Write tools unavailable. Approval requires interactive input and stderr.")
    if workspace.guidance:
        instructions += "\nProject guidance from AGENTS.md:\n" + workspace.guidance
    return tool_map(tools), instructions


def chat(model, workspace, diagnostics, services, session, resume):
    """Own the session history and commit each turn after displaying its answer.

    Model turns use a shallow copy so cancellation can discard partial
    results. Commands switch the working context and session together.
    """
    client = Client(model, diagnostics)
    history = session.history
    tools, instructions = prepare_chat(workspace, diagnostics, services, history)
    messages = [system_message(model, instructions, tools)]
    if resume:
        commands.restore(session, client, messages)
    first = True
    while True:
        track_context(model, messages, tools)
        try:
            question = commands.normalize(read_question(session.choices, first=first))
            first = False
        except EOFError:
            break
        if not question:
            continue
        command = question.startswith("/") and not question.startswith("//")
        try:
            if command:
                if not commands.run(question, client, messages, tools, session):
                    break
                continue
            if question.startswith("//"):
                question = question[1:]
            turn = messages.copy()
            turn.append({"role": "user", "content": question})
            if history:
                history.begin(question, session.turns + 1)
            answer = run_turn(client, turn, tools, workspace.context, base_prompt=instructions, history=history)
            show_answer(answer)
            messages = turn
            try:
                session.completed(question, answer, messages)
            except (OSError, ValueError, RuntimeError) as error:
                progress(f"Could not record this turn: {error}")
        except KeyboardInterrupt:
            if not sys.stdin.isatty():
                raise
            progress("Cancelled. Back to chat.")
        except (RuntimeError, ValueError, OSError, WorkspaceError) as error:
            if not sys.stdin.isatty():
                raise
            action = "Command" if command else "Turn"
            progress(f"{action} failed: {error}")


def main(argv=None):
    args = parse_args(argv)
    try:
        model, access, services = load(args)
        with ExitStack() as stack:
            trace = None
            if getattr(args, "trace", None):
                trace = stack.enter_context(open_trace(access, args.trace))
                access = replace(access, trace=Path(trace.name))
            stack.enter_context(fixed_layout(args.command if getattr(args, "fixed", False) else None))
            diagnostics = Diagnostics(args.verbose, trace)
            if args.command == "doctor":
                client = Client(model, diagnostics)
                if args.list_models or args.probe_all:
                    show_models(client, probe_all=args.probe_all)
                else:
                    print(doctor(client))
                return 0
            if args.command == "review":
                progress("Checking committed changes...")
            base, head = getattr(args, "base", None), getattr(args, "head", None)
            if args.ssh:
                from .ssh import connect
                workspace = stack.enter_context(connect(access, model, base, head))
                access = workspace.access
            else:
                workspace = prepare(access, base, head)
            if args.command == "chat":
                automatic = bool(access.history_days and sys.stdin.isatty())
                if automatic:
                    progress("History enabled. Saving plaintext chat and tool results on disk.")
                session = Session(access, diagnostics.secrets, automatic=automatic)
                try:
                    chat(model, workspace, diagnostics, services, session, args.resume)
                finally:
                    session.reset()
            elif args.command == "review":
                show_answer(review(model, workspace, diagnostics))
                progress("Review complete.")
                banner(rows=1)
            else:
                raise ValueError(f"Unsupported command: {args.command}")
    except KeyboardInterrupt:
        progress("Cancelled.")
        return 130
    except (ValueError, RuntimeError, OSError, WorkspaceError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Windows pipes can otherwise use a legacy code page.
    if not sys.stdin.isatty():
        sys.stdin.reconfigure(encoding="utf-8")
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

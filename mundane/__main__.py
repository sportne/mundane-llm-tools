"""Start chat, a two-commit review or an endpoint check from the command line.

This is where trusted configuration, repository guidance and command-specific
tools come together. Chat owns its conversation across turns. Review builds
one task from committed revisions. Doctor needs no workspace access.
"""

import argparse
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from . import commands
from .agent import run_turn
from .client import Client, doctor
from .config import load
from .diagnostics import Diagnostics, open_trace
from .sessions import Session
from .models import show_models
from .delegated import instructions as delegated_instructions
from .prompts import CHAT, HISTORY, REVIEW
from .terminal import banner, fixed_layout, progress, read_question, show_answer, track_context
from .tools import text_file
from .tools.filesystem import chat_tools
from .tools.git import Repository
from .tools.history import SearchHistory
from .tools.review import review_tools
from .tools.remote import service_tools


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="python -m mundane")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="Review two local Git commits")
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
        command.add_argument("--workspace", type=Path, default=Path.cwd(),
                             help="Project root for tool paths and Git (default: launch directory). "
                                  "Does not change config lookup or grant permissions.")
        command.add_argument("--fixed", action=argparse.BooleanOptionalAction, default=True,
                             help="Use the fixed layout on supported terminals (default). "
                                  "Use --no-fixed for line-by-line output.")
        command.add_argument("--trace", metavar="PATH", help="New JSONL file inside a writable workspace directory")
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


def review(model, access, base, head, diagnostics):
    progress("Checking committed changes...")
    repo = Repository(access, base, head)
    scope = ""
    if repo.roots != ["."]:
        scope = "Review restricted to " + ", ".join(repo.roots) + ".\n"
    changed = repo.diff(names=True)
    if not changed:
        return scope + "No changes in the permitted scope."

    guidance = ""
    if repo.roots == ["."]:
        guidance = repo.read("base", "AGENTS.md", optional=True)
    task = f"{scope}Base: {repo.base}\nHead: {repo.head}\nChanged files:\n{changed}"
    if guidance:
        task += "\nRepository guidance from base AGENTS.md:\n" + guidance
    tools = review_tools()
    messages = [system_message(model, REVIEW, tools), {"role": "user", "content": task}]
    client = Client(model, diagnostics)
    return scope + run_turn(client, messages, tools, repo, base_prompt=REVIEW, review=True)


def system_message(model, text, tools):
    if model.translator:
        text += "\n\n" + delegated_instructions([tool.schema() for tool in tools.values()])
    return {"role": "system", "content": text}


def chat(model, access, diagnostics, services, session, resume):
    """Own the session history and commit each turn after displaying its answer.

    Model turns use a shallow copy so cancellation can discard partial
    results. Commands switch the working context and session together.
    """
    client = Client(model, diagnostics)
    history = session.history
    tools = chat_tools(access)
    if services:
        tools.update(service_tools(services, diagnostics))
    instructions = CHAT + f"\nReadable roots: {access.relative_roots(access.readable)}"
    if history:
        tools["search_history"] = SearchHistory(history)
        instructions += "\n" + HISTORY
    writable = access.relative_roots(access.writable) if any(t.writes for t in tools.values()) else []
    instructions += f"\nWritable roots: {writable}"
    if writable:
        instructions += f"\nWrite approval: {access.write_approval}"
        if access.write_approval == "never":
            progress("Chat can write to permitted directories without prompting.")
    elif access.write_approval == "always" and access.relative_roots(access.writable):
        progress("Write tools unavailable. Approval requires interactive input and stderr.")
    try:
        guidance = text_file(access.check_read("AGENTS.md"))
    except (OSError, ValueError):
        pass
    else:
        instructions += "\nProject guidance from AGENTS.md:\n" + guidance[:8000]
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
            answer = run_turn(client, turn, tools, access, base_prompt=instructions, history=history)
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
        except (RuntimeError, ValueError, OSError) as error:
            if not sys.stdin.isatty():
                raise
            action = "Command" if command else "Turn"
            progress(f"{action} failed: {error}")


def main(argv=None):
    args = parse_args(argv)
    try:
        model, access, services = load(args)
        trace_file = open_trace(access, args.trace) if getattr(args, "trace", None) else nullcontext()
        with trace_file as trace, fixed_layout(args.command if getattr(args, "fixed", False) else None):
            if trace:
                access = replace(access, trace=Path(trace.name))
            diagnostics = Diagnostics(args.verbose, trace)
            if args.command == "doctor":
                client = Client(model, diagnostics)
                if args.list_models or args.probe_all:
                    show_models(client, probe_all=args.probe_all)
                else:
                    print(doctor(client))
            elif args.command == "chat":
                automatic = bool(access.history_days and sys.stdin.isatty())
                if automatic:
                    progress("History enabled. Saving plaintext chat and tool results on disk.")
                session = Session(access, diagnostics.secrets, automatic=automatic)
                try:
                    chat(model, access, diagnostics, services, session, args.resume)
                finally:
                    session.reset()
            elif args.command == "review":
                show_answer(review(model, access, args.base, args.head, diagnostics))
                progress("Review complete.")
                banner(rows=1)
            else:
                raise ValueError(f"Unsupported command: {args.command}")
    except KeyboardInterrupt:
        progress("Cancelled.")
        return 130
    except (ValueError, RuntimeError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Redirected Windows reports should preserve Unicode paths and findings.
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

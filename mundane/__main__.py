"""Start chat, review, merge assistance, migration or an endpoint check.

This is where trusted configuration, repository guidance and command-specific
tools come together. Chat owns its conversation across turns. Review builds
one task from committed revisions. Doctor probes only the selected targets.
"""

import argparse
import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from . import commands, images
from .agent import system_message
from .agent_ui import agent_notice, recipient_hint, reconcile_recipients
from .agents import failed_positions
from .client import Client, doctor
from .config import add_agent_option, add_worker_option, credential_values, diagnostic_text, load, warn_permissions
from .context import history_budget
from .workspace import WorkspaceError, open_local_review, prepare
from .diagnostics import Diagnostics, open_trace
from .sessions import Session
from .models import show_models
from .port import cli as port
from .merge import cli as merge
from .review import review
from .terminal import banner, chat_input, fixed_layout, progress, read_question, show_answer, track_context
from .chat import chat_turn, prepare_chat, turn_question
from .live_input import LiveInput
from .tools import primary_schemas


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="python -m mundane")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="Review two Git commits or uncommitted changes",
                                 usage="%(prog)s (BASE HEAD | --staged | --uncommitted) [options]")
    review.add_argument("base", nargs="?", metavar="BASE")
    review.add_argument("head", nargs="?", metavar="HEAD")
    comparison = review.add_mutually_exclusive_group()
    comparison.add_argument("--staged", dest="local_mode", action="store_const", const="staged",
                            help="Compare HEAD with the index")
    comparison.add_argument("--uncommitted", dest="local_mode", action="store_const", const="uncommitted",
                            help="Compare HEAD with tracked working files (excludes untracked files)")
    doctor = commands.add_parser("doctor", help="Check the model, workspace or chat services",
                                 description="By default, check model connectivity and tool calling.",
                                 epilog="Timeout options apply to model and worker checks. --retries applies only "
                                        "to model checks. Service checks always use a 10-second connection "
                                        "timeout, a 30-second response timeout and up to 2 retries.")
    discovery = doctor.add_mutually_exclusive_group()
    discovery.add_argument("--list", dest="list_models", action="store_true",
                           help="List models advertised by the primary endpoint without running them")
    discovery.add_argument("--probe-all", action="store_true",
                           help="Test native tool calling on every listed model (may incur charges)")
    discovery.add_argument("--all", action="store_true",
                           help="Check configured browser, agent and history settings, the workspace "
                                "(SSH if configured), services and model (may incur charges)")
    add_worker_option(discovery, doctor=True)
    discovery.add_argument("--services", action="store_true", help="Check only the configured chat services")
    discovery.add_argument("--service", metavar="NAME", help="Check only this configured chat service")
    doctor.add_argument("--workspace", help="Override the workspace for --worker or --all")
    chat = commands.add_parser("chat", help="Chat about the working tree")
    chat.add_argument("--resume", action="store_true", help="Continue the most recent compatible chat")
    add_agent_option(chat)
    migration = port.register(commands)
    merging = merge.register(commands)
    for command in (review, chat):
        add_worker_option(command)
        command.add_argument("--workspace",
                             help="Local project root (default: launch directory). For SSH workers, "
                                  "override worker.workspace with an absolute remote path.")
        command.add_argument("--fixed", action=argparse.BooleanOptionalAction, default=True,
                             help="Use the fixed layout on supported terminals (default). "
                                  "Use --no-fixed for line-by-line output.")
        command.add_argument("--trace", metavar="PATH", help="New JSONL file inside a writable local workspace directory (local mode only)")
    for command in (review, doctor, chat, migration, merging):
        command.add_argument("--config", type=Path,
                             help="Use only this TOML file. Default: ~/.mundane/config.toml "
                                  "with overrides from ./.mundane/config.toml.")
        command.add_argument("--verbose", action="store_true",
                             help="Show timings and provider-reported prompt cache usage")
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
    args = parser.parse_args(argv)
    if args.command == "review":
        if args.local_mode and (args.base is not None or args.head is not None):
            review.error("Do not supply BASE or HEAD with --staged or --uncommitted.")
        if not args.local_mode and (args.base is None or args.head is None):
            review.error("Supply BASE and HEAD, --staged, or --uncommitted.")
    if args.command == "doctor" and args.workspace is not None and not (args.worker or args.all):
        doctor.error("--workspace requires --worker or --all")
    return args


def chat(model, workspace, diagnostics, services, session, resume, *, agents):
    """Own the session history and commit each turn after displaying its answer.

    Model turns use a shallow copy so cancellation can discard partial
    results. Commands switch the working context and session together.
    """
    client = Client(model, diagnostics)
    tools = prepare_chat(workspace, diagnostics, services, session.history, agents=agents)
    roster = tools.agents
    session.roster = roster
    roster.session = session
    if tools.agents_enabled:
        agent_notice(tools)
    messages = [system_message(model, tools.instructions, tools)]
    if resume:
        commands.restore(session, client, messages, tools=tools)
    draft = commands.Draft()
    pending_images = draft.images
    live = LiveInput(diagnostics.secrets)
    worker = workspace.remote
    advance = False
    first = True
    while True:
        track_context(client.model, messages, tools, client.history_tokens)
        save = session.save_policy(draft.dirty, tools.agents_enabled)
        eof = False
        queued, advance = advance, False
        try:
            if not queued:
                # An unfinished line typed during a wait belongs to the lead.
                reconcile_recipients(draft, roster, bool(live.line[0]))
                if live.line[0] and draft.retry:
                    text = live.line[0]
                    draft.brief = "" if commands.is_command(text.lstrip()) else text
                elif draft.brief and not live.pending and not live.line[0]:
                    live.line = (draft.brief, len(draft.brief))
                hint = commands.image_hint(client, pending_images)
                if draft.targets:
                    hint = (recipient_hint(draft.targets, messages, roster) if tools.agents_enabled
                            else "Recipients paused. Use /agents on or /agents cancel.")
                elif draft.retry and not pending_images:
                    hint = "Next message to the lead   /agents retry"
                if save.blocked:
                    hint = "Save failed. Use /save before another turn."
                if live.pending:
                    blocker = live.send_blocker(worker, save.required)
                    hint = blocker or "Held   /send or /unqueue"
                try:
                    question = commands.normalize(read_question(session.choices, first=first, image_hint=hint,
                                                                status=draft.status(session), editor=live))
                finally:
                    live.line = ("", 0)
                first = False
                if live.pending:
                    if question == "/unqueue":
                        live.pending = None
                        progress("Removed.")
                        continue
                    if question == "/send":
                        if blocker:
                            progress(blocker)
                            continue
                        queued = True
                    elif (question not in ("/save", "/help", "/context", "/where", "/agents", "/agents cancel")
                          and not question.startswith(("/agents clear ", "/agents show "))):
                        if not commands.is_command(question):
                            live.line = (question, len(question))
                        live.hold()
                        continue
            if queued:
                question = live.send()
        except EOFError:
            if live.pending:
                progress("Input ended. Discarding held question.")
                live.pending = None
            if draft.targets and not sys.stdin.isatty():
                raise ValueError("Input ended before a brief was sent to the selected agents.")
            if save.required and not sys.stdin.isatty():
                raise ValueError("Input ended before the failed session save was resolved.")
            if not sys.stdin.isatty() or not draft.needs_confirmation:
                break
            eof = True
            question = "/exit"
        except KeyboardInterrupt:
            if live.pending:
                live.hold()
                continue
            if not sys.stdin.isatty() or not draft.needs_confirmation:
                raise
            question = "/exit"
        if not question:
            draft.brief = ""
            continue
        command = not queued and commands.is_command(question)
        if not queued and not command:
            draft.brief = question if draft.targets or save.blocked else ""
        try:
            roster.evict()
            if save.blocked and (not command or question == "/compact"):
                raise ValueError("Use /save before sending another message or compacting. "
                                 "Use /clearctx to discard the unsaved turn.")
            if command:
                if not commands.run(question, client, messages, tools, session, draft=draft):
                    break
                continue
            if not queued and draft.targets and not tools.agents_enabled:
                raise ValueError("Recipients paused. Use /agents on to resume or /agents cancel for the lead.")
            if not queued and question.startswith("//"):
                question = question[1:]
            with diagnostics.timed("action", "chat"):
                workers = roster.begin(client, tools) if tools.agents_enabled else None
                targets = () if queued else draft.targets
                question += images.marker(pending_images)
                live.start(question)
                try:
                    with chat_input(live) as steering:
                        turn, answer = chat_turn(client, messages, tools, workspace.context, question,
                                                 session=session, images=pending_images, steering=steering,
                                                 workers=workers, targets=targets)
                except (KeyboardInterrupt, RuntimeError, ValueError, OSError, WorkspaceError):
                    if pending_images:
                        progress("Images cleared. Reattach with /attach before retrying.")
                    raise
                finally:
                    pending_images.clear()
                reset_sharing = queued and any(t.context != "none" for t in draft.targets)
                previous = messages, roster.entries, draft, session.first_question, session.pending
                turns = session.turns
                try:
                    show_answer(answer)
                    messages = turn
                    draft = replace(draft, dirty=True)
                    if workers is not None:
                        workers.commit()
                    if reset_sharing:
                        # A held lead question changes the meaning of "recent".
                        draft.targets = tuple(replace(t, context="none", context_turns=0) for t in draft.targets)
                    if targets:
                        draft.keep_retry(targets[i] for i in failed_positions(workers.outcomes))
                        draft.targets = ()
                        draft.brief = ""
                    try:
                        interrupted = session.completed(turn_question(turn), answer, messages)
                    except (OSError, ValueError, RuntimeError) as error:
                        progress("Could not record this turn. Use /save before sending another message "
                                 f"or leaving. {error}")
                    else:
                        draft.dirty = not session.autosave
                        if workers is not None and workers.changed:
                            if session.autosave:
                                progress("Agent changes saved with this chat.")
                            elif session.info:
                                progress("Agent changes are unsaved. Use /save to keep them.")
                        if not interrupted and live.pending and not live.send_blocker(worker, False):
                            advance = True
                except KeyboardInterrupt:
                    # Once completed advances the turn, autosave may already
                    # have published it. Until then discard the entire turn.
                    if session.turns == turns:
                        messages, roster.entries, draft, session.first_question, session.pending = previous
                        if session.history:
                            session.history.pending.clear()
                            session.history.finished = False
                    elif session.history and session.history.finished:
                        progress("Recording interrupted. Use /save before the next message to keep this turn "
                                 "in searchable history.")
                    raise
                if reset_sharing:
                    progress("Chat changed. Kept agent recipients without parent dialogue. "
                             "Use /agents context to select sharing again.")
                if targets and draft.retry:
                    progress("Next message goes to the lead. Use /agents retry for failed recipients only.")
                if (targets and client.history_tokens(messages, primary_schemas(client.model, tools))
                        > history_budget(client.model)):
                    progress("Agent reports have filled the lead's context. Use /compact to summarize earlier turns.")
        except EOFError:
            if eof:
                progress("Input ended. Leaving without saving pending changes.")
                break
            progress("Cancelled. Back to chat.")
        except KeyboardInterrupt:
            advance = False
            if not sys.stdin.isatty():
                raise
            progress("Cancelled. Back to chat.")
        except (RuntimeError, ValueError, OSError, WorkspaceError) as error:
            if not sys.stdin.isatty():
                raise
            action = "Command" if command else "Turn"
            progress(f"{action} failed: {error}")
        finally:
            # A prior staged roster may retain entire private conversations.
            previous = workers = targets = None
            if not command and not advance:
                if not queued and draft.targets and not live.line[0] and sys.stdin.isatty():
                    progress("Agent selection kept for retry. Use /agents cancel to return to the lead.")
                live.hold()


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.command == "doctor" and (args.all or args.worker or args.services or args.service is not None):
            from .checks import run
            return run(args)
        if args.command == "merge":
            request = merge.validate(args)
        model, access, options = load(args)
        if args.command == "port":
            port.run(args, access, model, options)
            return 0
        with ExitStack() as stack:
            trace = None
            if getattr(args, "trace", None):
                trace = stack.enter_context(open_trace(access, args.trace))
                access = replace(access, trace=Path(trace.name))
            stack.enter_context(fixed_layout(args.command if getattr(args, "fixed", False) else None))
            diagnostics = Diagnostics(args.verbose, trace)
            if args.command == "merge":
                if args.worker:
                    from .merge.remote import connect as connect_merge
                    files = stack.enter_context(connect_merge(access, model))
                    warn_permissions(files.access, remote=access)
                else:
                    from .merge.host import Files
                    files = Files(access)
                return merge.run(args, Client(model, diagnostics), files, request)
            if args.command == "doctor":
                client = Client(model, diagnostics)
                if args.list_models or args.probe_all:
                    show_models(client, probe_all=args.probe_all)
                else:
                    print(doctor(client))
                return 0
            local_mode = getattr(args, "local_mode", None)
            if args.command == "review":
                stack.enter_context(diagnostics.timed("action", "review"))
                progress("Capturing local changes..." if local_mode else "Checking committed changes...")
            base, head = getattr(args, "base", None), getattr(args, "head", None)
            # The local configuration also controls agents for worker workspaces.
            agents = access.agents
            if args.command == "chat":
                diagnostics.secrets.extend(credential_values(access.credentials))
            if args.worker:
                from .remote_worker import connect
                workspace = stack.enter_context(connect(access, model, base, head, chat=args.command == "chat",
                                                        local_mode=local_mode))
                warn_permissions(workspace.access, remote=access, read_only=args.command == "review")
                access = workspace.access
            elif local_mode:
                workspace = stack.enter_context(open_local_review(access, local_mode))
            else:
                workspace = prepare(access, base, head)
            if args.command == "chat":
                automatic = bool(access.history_days and sys.stdin.isatty())
                if automatic:
                    progress("History enabled. Saving plaintext chat and tool results on disk.")
                session = Session(access, diagnostics.secrets, automatic=automatic)
                try:
                    chat(model, workspace, diagnostics, options, session, args.resume, agents=agents)
                finally:
                    session.reset()
            elif args.command == "review":
                show_answer(review(workspace, lambda: Client(model, diagnostics)))
                progress("Review complete.")
                banner(rows=1)
            else:
                raise ValueError(f"Unsupported command: {args.command}")
    except KeyboardInterrupt:
        progress("Cancelled.")
        return 130
    except (ValueError, RuntimeError, OSError, WorkspaceError) as error:
        print(f"Error: {diagnostic_text(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Windows pipes can otherwise use a legacy code page.
    if not sys.stdin.isatty():
        sys.stdin.reconfigure(encoding="utf-8")
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

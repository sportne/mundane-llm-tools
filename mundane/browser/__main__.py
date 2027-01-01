"""Launch workspace chat and commit review or the migration dashboard on loopback."""

import argparse
import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from ..access import AgentSettings
from ..client import Client
from ..config import add_agent_option, add_worker_option, diagnostic_text, load_browser, warn_permissions
from ..diagnostics import redact
from ..tools.remote import service_tools
from ..workspace import WorkspaceError
from .chat import Chat
from .server import serve


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m mundane.browser", description=__doc__)
    add_worker_option(parser)
    add_agent_option(parser)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--port", action="store_true", help="Open only the migration dashboard")
    modes.add_argument("--with-port", action="store_true", help="Enable the Migration tab")
    parser.add_argument("--workspace", help="Local project root or absolute remote root for SSH workers")
    parser.add_argument("--config", type=Path, help="Use only this TOML file")
    parser.add_argument("--model", dest="name", help="Override the configured model name")
    parser.add_argument("--no-open", action="store_true", help="Print the URL without opening a tab")
    parser.add_argument("--parallel-chats", action="store_true",
                        help="Allow two local read-only chats at once. Additional chats cannot edit files.")
    parser.add_argument("--verbose", action="store_true", help="Print queue, action, model and tool timings to stderr")
    parser.set_defaults(setup=False, base_url=None)
    args = parser.parse_args(argv)
    if args.parallel_chats and (args.worker or args.port):
        parser.error("--parallel-chats requires local chat without --worker or standalone --port")
    warnings = []

    def warn(message):
        # Print immediately, even if startup fails before the page can open.
        if message not in warnings:
            print(f"Warning: {message}", file=sys.stderr)
            warnings.append(message)

    try:
        # Use the same settings as the terminal command. Here --port selects a code
        # migration. The operating system chooses the network port separately in server.py.
        args.command = "port" if args.port else "chat"
        model, access, options, settings = load_browser(args, warn=warn)
        # Validate configured endpoints and credentials before starting either worker.
        client = Client(model) if model else None
        services = service_tools(options, client.diagnostics) if not args.port and options else None
        with ExitStack() as stack:
            migrations = None
            if settings is not None:
                from ..port.cli import settings_for_run
                from ..port.host import connect
                from .migrations import Dashboard
                run_settings = settings_for_run(settings)
                review, _ = run_settings
                if review and client:
                    Client(review, client.diagnostics, "review")
                port_access = replace(access, history_days=0, agents=AgentSettings())
                host = stack.enter_context(connect(port_access, baseline=settings.get("baseline", ()), model=model))
                migrations = host, run_settings
            if args.port:
                chat = Dashboard(client, *migrations)
            else:
                chat = Chat(client, access, options, migrations=migrations, service_registry=services)
            if args.worker:
                warn_permissions(host.access if args.port else chat.context, warn, access)
            if warnings:
                chat.info["setupWarnings"] = redact(warnings, chat.credentials)
            chat.diagnostics.verbose = args.verbose
            serve(chat, launch=not args.no_open, parallel=args.parallel_chats)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, WorkspaceError) as error:
        print(f"Error: {diagnostic_text(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Launch workspace chat and commit review or the migration dashboard on loopback."""

import argparse
import sys
from pathlib import Path

from ..client import Client
from ..config import load
from ..workspace import WorkspaceError
from .chat import Chat
from .server import serve


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m mundane.browser", description=__doc__)
    parser.add_argument("--ssh", action="store_true", help="Use the configured SSH workspace")
    parser.add_argument("--port", action="store_true", help="Open only the migration dashboard")
    parser.add_argument("--workspace", help="Local or remote workspace root")
    parser.add_argument("--config", type=Path, help="Use only this TOML file")
    parser.add_argument("--model", dest="name", help="Override the configured model name")
    parser.add_argument("--no-open", action="store_true", help="Print the URL without opening a tab")
    parser.set_defaults(setup=False, base_url=None)
    args = parser.parse_args(argv)
    try:
        # Use the same settings as the terminal command. Here --port selects a code
        # migration. The operating system chooses the network port separately in server.py.
        args.command = "port" if args.port else "chat"
        model, access, options = load(args)
        # Both screens use the same HTTP server. The object passed to serve decides which
        # actions the page can request.
        if args.port:
            from ..port.host import connect
            from .migrations import Dashboard
            with connect(access, options.get("commands", {}), model=model, credentials=options["credentials"]) as host:
                serve(Dashboard(Client(model) if model else None, host, options), launch=not args.no_open)
        else:
            serve(Chat(Client(model), access, options), launch=not args.no_open)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, WorkspaceError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

# Development

See the [specification](SPEC.md) for behavior, the [plan](PLAN.md) for
open work and [history](HISTORY.md) for earlier decisions and results.
Run `python -m unittest discover -s tests -v`
for the offline suite. Network tests use temporary loopback servers.
Run `python -m unittest discover -s tests -p test_examples.py -v` for
the [example configurations](../examples/README.md). The CLI and cancellation
tests also exercise the [scripted sessions](../examples/fake-provider/README.md).
To check just the tool schemas, run
`python -B -m unittest discover -s tests -p test_review.py -k test_schema -v`.

To try chat without a model or credentials, run `python tests/fake_provider.py`.
In a second terminal at the repo root, run the chat command it prints.
The [interactive walkthrough](../tests/UX.md) covers edit approvals, slow
replies and how to script other sessions.

## Following a turn

Start with `test_follow_up_and_usage` in [test_cli.py](../tests/test_cli.py).
[Chat](../mundane/__main__.py) copies history for each turn and keeps the
copy after displaying the answer. Cancelling discards that copy. Completed
edits stay on disk. The context meter follows the active history, including
tool descriptions and compaction. It excludes temporary final instructions.

[run_turn](../mundane/agent.py) handles rounds, batches and repeated calls.
[next_message](../mundane/context.py) budgets the request and selects tools
and stop strings. [translate](../mundane/delegated.py) sends only the latest
primary response to the translator alongside its instructions and tools.
Both modes use `execute_tool` to validate arguments and run each call.

[Workspace setup](../mundane/workspace.py) runs locally or in a temporary
[worker](../mundane/worker.py). [SSH registration](../mundane/ssh.py) binds
the same definitions to the worker's available tools. Include any new
workspace modules in [the archive](../mundane/ssh_transport.py). Test the
packaged code without an SSH server with
`python -B -m unittest discover -s tests -p test_ssh.py -v`.

## Adding a tool

Follow [FileInfo from schema to execution](../examples/adding-a-tool/README.md)
or [trace the review command](../examples/adding-a-mode/README.md) to see
how a mode limits its tools.

| Kind | Example | Where to register |
| --- | --- | --- |
| Working tree | [FileInfo](../mundane/tools/filesystem.py) uses `Access` for scoped paths | `chat_definitions`, filtered by `chat_tools` |
| Commit review | [ReadFile](../mundane/tools/review.py) uses `Repository` for committed content | `review_tools` |
| Service | [ReadGitLabFile](../mundane/tools/gitlab.py) implements `read(args)` with a configured client | Module `TOOLS` list and, for a new service, [service_tools](../mundane/tools/remote.py) |

Use a lowercase name with underscores. Give the input dataclass concrete
`str`, `int` or `bool` annotations. [Tool.schema](../mundane/tools/__init__.py)
reads those types directly, so avoid quoted or postponed annotations.
For edits, set `writes = True` and use [write_target and apply_change](../mundane/tools/edits.py)
to enforce the configured paths and approval policy.

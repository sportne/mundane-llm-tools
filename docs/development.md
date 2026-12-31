# Development

See the [specification](SPEC.md) for behavior and the [plan](PLAN.md) for open work.
Run `python -m unittest discover -s tests -v`
for the offline suite. Network tests use temporary loopback servers.

For browser changes, also run the [desktop checks](../mundane/browser/README.md#implementation-and-testing).
Run both Python suites without site packages from the checkout.

```sh
python -B -S -m unittest discover -s tests -q
python -B -S -m unittest discover -s mundane/browser/tests -q
```

Run `python -m unittest discover -s tests -p test_examples.py -v` for
the [example configurations](../examples/README.md). The CLI and cancellation
tests also exercise the [scripted sessions](../examples/fake-provider/README.md).
To check just the tool schemas, run
`python -B -m unittest discover -s tests -p test_review.py -k test_schema -v`.

To try chat without a model or credentials, run `python tests/fake_provider.py`.
In a second terminal at the repo root, run the chat command it prints.
The [interactive walkthrough](../tests/UX.md) covers edit approvals, slow
replies and how to script other sessions.

## Disposable workspaces

Tests and the fake provider use [scratch_workspace](../tests/scratch.py).
In a test, use `root = self.enterContext(scratch_workspace())`. For a
one-off benchmark run from the checkout, use the same helper.

```python
from tests.scratch import scratch_workspace

with scratch_workspace() as root:
    (root / "sample.txt").write_text("benchmark input", encoding="utf-8")
    # Run the benchmark against root and print the results here.
```

Each call creates `.scratch/run-…/work`. Temporary files from child
processes go in the enclosing run directory. The helper temporarily sets
the process's temp directory and `GIT_CEILING_DIRECTORIES`. Use separate
processes for parallel runs. Create a Git fixture with `git init` in
`root` when needed. The standalone fake provider initializes its own
repository when Git is available. A second terminal does not inherit the
provider's Git ceiling and would otherwise skip files under `.scratch/`.

Exiting the block removes its run directory, including on Ctrl+C. A
forced process kill may leave that directory behind. Check `.scratch/`
for the specific run before removing anything. Keep intentional results
outside the run directory.

## Where to start reading

Start at [main](../mundane/__main__.py). [Configuration](../mundane/config.py)
selects the model and grants. [Access](../mundane/access.py) checks paths
on the workspace host. Follow the command you want to change.

| Command | Path through the code |
| --- | --- |
| `doctor` | [Model discovery](../mundane/models.py) lists the primary endpoint's model IDs. [Client probes](../mundane/client.py) check tool calls without opening a workspace. |
| `chat` | [Chat](../mundane/chat.py) prepares tools and runs a turn. [Commands](../mundane/commands.py) handle slash input. [Sessions](../mundane/sessions.py) manage conversation state and [snapshots](../mundane/snapshots.py) encode it for storage. |
| `review` | [Workspace setup](../mundane/workspace.py) pins two commits. [Review](../mundane/review.py) builds the read-only turn. [Review tools](../mundane/tools/review.py) expose only committed evidence to a single turn. |
| `merge` | [Merge CLI](../mundane/merge/cli.py) selects the workflow. The [engine](../mundane/merge/engine.py) manages analysis and saved plans. [Changes](../mundane/merge/changes.py) handles drafts, approvals and recovery. |
| `port` | [Port CLI](../mundane/port/cli.py) opens a named migration. [Workflow](../mundane/port/workflow.py) runs fresh turns for planning, conversion and review. [Submissions](../mundane/port/submissions.py) validate each stage's result. |

The optional [desktop interface](../mundane/browser/README.md) calls the
same chat, review, Merge and Port code. Keep browser-specific code, tests
and assets under `mundane/browser/`. [Interaction](../mundane/interaction.py)
routes feedback and cancellation without a dependency on the browser.
When adding a migration question, give the [prompt](../mundane/port/questions.py)
a kind at the workflow call site. The terminal formats its instructions
and the [dashboard](../mundane/browser/static/port-prompts.js) picks the controls.

## Following a turn

Start with `test_follow_up_and_usage` in [test_cli.py](../tests/test_cli.py).
[Chat](../mundane/chat.py) copies history for each turn. The caller adopts
the copy on success. Cancelling discards that copy. Completed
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

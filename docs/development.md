# Development

See the [specification](SPEC.md) for expected behavior. Run both offline
suites from the checkout with Python 3.11 or later, Git and no site
packages. Network tests use temporary loopback servers. For browser changes,
also run the [desktop checks](../mundane/browser/README.md#implementation-and-testing).
For migration changes, cover the [Port regression scenarios](PORT.md#regression-scenarios).

```sh
python -B -S -m unittest discover -s tests -q
python -B -S -m unittest discover -s mundane/browser/tests -q
```

After a defect fix lands, [record the correction](defect-history.md#adding-a-fix)
so future reviews can compare failure patterns across workflows.

Run `python -m unittest discover -s tests -p test_examples.py -v` for
the [example configurations](../examples/README.md). The CLI and cancellation
tests also exercise the [scripted sessions](../examples/fake-provider/README.md).
To check just the tool schemas, run
`python -B -m unittest discover -s tests -p test_review.py -k test_schema -v`.

To try chat without a model or credentials, run `python tests/fake_provider.py`.
In a second terminal at the repo root, run the chat command it prints.
The [interactive walkthrough](../tests/UX.md) covers edit approvals, slow
replies and how to script other sessions.

## What still needs live verification

- Loopback tests exercise 250k, 500k and 1M token windows. Check summary
  quality and supported output limits with a provider serving those sizes.
- [Service tests](../tests/test_services.py) use fixtures and dummy credentials.
  Verify authentication, permissions and API behavior on the deployments you use.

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

## Design conventions

- Use the standard library, Git and the system SSH client. Prefer ordinary
  functions, dataclasses, lists and dictionaries. Keep each module focused.
- Process turns and tool calls sequentially within each chat. The browser
  can schedule [separate read-only chats](concurrent-chats.md) in parallel.
- Register each command's tools explicitly by name. Share the conversation
  loop, [permission checks](SPEC.md#directory-permissions), argument
  validation and authenticated HTTP code. Keep endpoint paths and response
  parsing in each service module.

## Where to start reading

Start at [main](../mundane/__main__.py). [Configuration](../mundane/config.py)
selects the model and grants. [Access](../mundane/access.py) checks paths
on the workspace host. Follow the command you want to change.

| Command | Path through the code |
| --- | --- |
| `doctor` | [Model discovery](../mundane/models.py) lists model IDs. The default [model probe](../mundane/client.py) checks tool calls without opening a workspace. [Setup checks](../mundane/checks.py) handle SSH, services and `--all`. |
| `chat` | [Chat](../mundane/chat.py) prepares tools and runs a turn. [Commands](../mundane/commands.py) handle slash input. [Sessions](../mundane/sessions.py) manage conversation state and [snapshots](../mundane/snapshots.py) encode it for storage. |
| `review` | [Workspace setup](../mundane/workspace.py) pins two commits or captures [staged or working-tree evidence](../mundane/tools/snapshot.py). [Review](../mundane/review.py) builds a single turn using [read-only tools](../mundane/tools/review.py) bound to the comparison. |
| `merge` | [Merge CLI](../mundane/merge/cli.py) selects the workflow. The [engine](../mundane/merge/engine.py) manages analysis and saved plans. [Changes](../mundane/merge/changes.py) handles drafts, approvals and recovery. |
| `port` | [Port CLI](../mundane/port/cli.py) opens a named migration. [Workflow](../mundane/port/workflow.py) runs fresh turns for planning, conversion and review. [Submissions](../mundane/port/submissions.py) validate each stage's result. |

The optional [desktop interface](../mundane/browser/README.md) calls the
same chat, review, Merge and Port code. Keep browser-specific code, tests
and assets under `mundane/browser/`. Keep the CLI usable without that package
and leave browser assets out of the SSH worker. [Interaction](../mundane/interaction.py)
routes feedback and cancellation without importing the browser.
When adding a migration question, give the [prompt](../mundane/port/questions.py)
a kind at the workflow call site. The terminal formats its instructions
and the [dashboard](../mundane/browser/static/port-prompts.js) picks the controls.

## Following a turn

Start with `test_follow_up_and_usage` in [test_cli.py](../tests/test_cli.py).
[Chat](../mundane/chat.py) copies history for each turn. The caller adopts
the copy on success. Cancelling discards that copy. Completed
edits stay on disk. The context meter follows the active history, including
tool descriptions and compaction. It excludes temporary final instructions.

With `--trace` pointing to a new file in a writable directory, inspect response rows
for `phase`, `history_tokens`, `history_budget`, `local_input`,
`estimated_input` and `reported_input`. The last three compare the local
wire estimate, the calibrated estimate and the provider input count.
`parts` breaks down the local estimate by message role, tool results,
schemas, replay and images. Rounding and framing can affect the sum.
Each `compaction` row gives its trigger, threshold, elapsed seconds,
before and candidate sizes and whether the replacement succeeded. Summary
requests have a separate phase. Trace files can contain source and prompts.
Keep raw traces private.

Run `python -B -S tests/context_replay.py` for a scripted comparison of
wide and focused reads in a disposable workspace. It also checks which
versions of a changed value reach the summarizer at two batch sizes.
It never sends a request.
Optionally pass one study `events.jsonl` file per attempt to simulate
calibration using adjacent size measurements. The simulation assumes an
unchanged prefix when the estimate grows. Only the live client checks the
contents and schema fingerprint.

[run_turn](../mundane/agent.py) handles rounds, batches and repeated calls.
[next_message](../mundane/context.py) budgets the request and selects tools
and stop strings. [translate](../mundane/delegated.py) sends only the latest
primary response to the translator alongside its instructions and tools.
Both modes use `execute_tool` for ordinary calls. Chat routes agent groups
through [Assignments.dispatch](../mundane/agents.py), which validates the
whole group before the [scheduler](../mundane/agent_scheduler.py) starts work.

[Workspace setup](../mundane/workspace.py) runs locally or in a temporary
[worker](../mundane/worker.py). [Remote registration](../mundane/remote_worker.py) binds
the same definitions to the worker's available tools. Include any new
workspace modules in [the archive](../mundane/worker_transport.py). Test the
packaged code without an SSH server with
`python -B -m unittest discover -s tests -p test_ssh.py -v`.

The command transport tests run the packaged worker in a disposable
Python process. For the optional Docker test, build the local
[`mundane-minimal` image](../examples/docker-worker/README.md), set
`MUNDANE_TEST_DOCKER=1` in the test environment and run
`python -B -S -m unittest discover -s tests -p test_docker_worker.py -v`.
It checks the offline network, Git access to a scratch project with a comma in its path,
and disposal on timeout and cancellation while another worker stays usable.

## Adding a tool

For a fixed command, start with a [project command](configuration.md#project-commands)
in TOML. The [catalog](../mundane/project_commands.py) selects commands
for each workflow. Chat and Port bind them to zero-argument tools and
Merge offers them as manual checks.

A tool that needs typed inputs can validate and authorize its own argument
list, then call [execute](../mundane/execution.py) with the resolved
directory, limits and credential variable names. Keep approval and result
handling in the caller. Worker project commands accept only pinned names.
See the [executor contract](project-commands-proposal.md#executor-contract).

Follow [FileInfo from schema to execution](../examples/adding-a-tool/README.md)
or [trace the review command](../examples/adding-a-mode/README.md) to see
how a mode limits its tools.

| Kind | Example | Where to register |
| --- | --- | --- |
| Working tree | [FileInfo](../mundane/tools/filesystem.py) uses `Access` for scoped paths | `chat_definitions`, filtered by `chat_tools` |
| Commit review | [ReadFile](../mundane/tools/review.py) uses `Repository` for committed content | `review_tools` |
| Service | [ReadGitLabFile](../mundane/tools/gitlab.py) implements `read(args)` with a configured client | Service module's `TOOLS` list |

Use a lowercase name with underscores. Give the input dataclass concrete
`str`, `int` or `bool` annotations. [Tool.schema](../mundane/tools/__init__.py)
reads those types directly, so avoid quoted or postponed annotations.
For edits, set `writes = True` and use [write_target and apply_change](../mundane/tools/edits.py)
to enforce the configured paths and approval policy.

For a new service, register its module in `service_tools` and its read-only
probe in `CHECK_ROUTES` in [remote.py](../mundane/tools/remote.py). The route
keys define the accepted service names. Validate the response in
`check_service` using `IDENTITY_TEXT_FIELDS` for account fields or an explicit
check for other formats. Add the [browser label](../mundane/browser/static/tools.js)
and [probe tests](../tests/test_services.py) for valid, denied and unexpected
replies. Check [CLI selection and output](../tests/test_setup.py) too.

Test schemas and execution together with the tool enabled and disabled in
native and translated modes. For workspace tools, exercise local and packaged
SSH runs, denied paths, long lines, CRLF and stale cursors where applicable.
Check cancellation and history replay. Mock service responses. Measure the
extra prompt tokens on questions that never call the tool. See the
[search experiment and tool proposals](tool-ideas.md) for examples.

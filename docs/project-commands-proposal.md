# Project commands

**Design and rationale.** For usage see [configuration](configuration.md#project-commands),
[Port](PORT.md#optional-commands-and-baseline) and [Merge](merge.md#checks-and-limits).

Define a command once in TOML with a name, description and fixed argument
list. Give it a default permission and override it only where needed.
Chat and Port expose **one zero-argument tool per eligible command**.
Merge offers eligible checks as explicit user actions. All three use
the same internal runner. **The caller decides what may run. The executor
runs the authorized process.**

## What a project would configure

This example assumes a CMake project with an existing build directory.
The same file would contain the usual model and access settings.

```toml
[port]
baseline = ["compile_targets", "regression_suite"]

[commands.compile_targets]
description = "Compile the configured CMake targets in the existing build directory."
argv = ["cmake", "--build", "build"]
timeout_seconds = 600
permission = "ask"
merge = "deny"

[commands.regression_suite]
description = "Run the compiled CTest suite and print diagnostics for failing tests."
argv = ["ctest", "--test-dir", "build", "--output-on-failure"]
permission = "allow"
chat = "ask"

[commands.format_check]
description = "Report formatting differences in C++ sources without rewriting them."
argv = ["clang-format", "--dry-run", "--Werror", "src/main.cpp"]
permission = "ask"

[commands.format]
description = "Rewrite src/main.cpp in place using the project formatting rules."
argv = ["clang-format", "-i", "src/main.cpp"]
writes = true
chat = "ask"
```

All four names come from this file. A Python project could define
`unit_tests` with `argv = ["python", "-m", "unittest", "discover"]`
and use `baseline = ["unit_tests"]`. No code changes are required.

For “Run the compiled tests” in chat, the model sees `regression_suite`
with its description and sends `{}` as the arguments. Mundane resolves
the host, directory and argument list. The model cannot supply flags,
paths, environment variables or a shell string. Reject extra arguments
before asking or dispatching. A local approval could read

```text
Run regression_suite once on this computer in /work/widget?
["ctest", "--test-dir", "build", "--output-on-failure"]
Timeout 180 seconds. No source rewrites declared.
Project code can access files outside this directory. Output goes to the model.
[Run once]  [Decline]
```

## Why individual tools

We compared individual tools (A) with `run_check(name)` (B) using an enum
and the same eight descriptions. At `0324122`, Gemma 4 26B and Qwen 3.8
27B saw 16 synthetic prompts over three shuffled rounds with seven reader
tools. Delegated runs used the same model for both roles. Exact selection
counted reading first as a miss. Ordered pairs could use a simulated
success for the first call. No selected command ran.

| Measure | A | B |
| --- | ---: | ---: |
| Native, exact decisions | 65/96 | 63/96 |
| Delegated, exact decisions | 62/96 | 57/96 |
| Single check, accepting an accompanying reader | 104/144 | 91/144 |
| Ordered pair of checks | 22/24 | 22/24 |

Every proposed check on the single-check prompts was the intended one.
The common miss was choosing a reader alone. Even with opaque names,
both layouts correctly identified every check they proposed. Descriptions
matter. B cost fewer input tokens. Two prompts accounted for A's entire
net lead, so the evidence favors A modestly for a small catalog.
Individual tools also fit the existing per-tool controls. Ship one
layout and revisit grouping only if large catalogs become a problem.

Explicit requests to use the matching check without file inspection
scored 24/24 for both layouts in native mode. In delegated mode A scored
23/24 and B scored 19/24. Guide the model to use the matching check
directly when the user clearly asks to run it, and answer questions
about a check without running it.

## Permissions

Set `permission` once per command. A `chat`, `port` or `merge` value
overrides it for that workflow. All four keys accept `allow`, `ask` or
`deny`. If neither the workflow nor the command specifies a permission,
use `deny`. The order of keys in TOML makes no difference.

Use the same rules in chat, Port and Merge.

- **`allow`** runs an eligible request without prompting or saving a grant.
- **`ask`** requires explicit approval. If approval is unavailable, do not run.
- **`deny`** hides the command and rejects any attempt to dispatch it.

Permission determines whether a command may run. The workflow determines
when it is requested. Enabling a tool in chat cannot expand its permission.

| Workflow | What requests a run | Approval scope for `ask` | Working directory |
| --- | --- | --- | --- |
| Chat | An enabled tool call | Each invocation | Active workspace root |
| Port | A baseline entry or a conversion or repair tool call | This migration | Migration destination |
| Merge | A CLI `--check NAME` or browser click | Each invocation | Merge plan directory |

In Port, **Approve for this migration** covers repeated runs of the same
command name and execution definition on the same host and destination.
A refusal creates no grant. Recheck current policy before using a grant.

In the example, `regression_suite` asks in chat. Port runs it during
the baseline without prompting. In Merge, clicking **Run regression_suite**
starts it immediately. Opening or saving a plan never initiates a check.
`format_check` asks everywhere. The rewriting `format` is chat-only.

Use an explicit, trusted `--config` for commands in the first version.
It loads one complete file. This avoids a project override inheriting
automatic approval from a different definition in the home config.
If discovery finds commands, explain how to enable them. Keep ordinary
chat usable without them. Stop an affected Port run before it records a
missing baseline, and give an explicit Merge check a configuration error.

Determine the trusted target for `allow` at startup, before applying
`--workspace`. Require an exact match with the active workspace.

| Execution host | Trusted target in the explicit config |
| --- | --- |
| Local, without `[worker]` | Resolved config directory, or the project root for `.mundane/config.toml` |
| SSH | Configured SSH host and original `worker.workspace` on that host |
| Command worker | Configured launcher and guest `worker.workspace`, plus the absolute host project root in `worker.host_workspace` |

Command workers can mount different projects at the same guest path.
For these workers, `worker.host_workspace` is optional for `ask` and
required for `allow`. Compare both host paths after resolving them.

If the trusted target is missing or differs from the active one, including
when a worker config is used locally, make `allow` unavailable in all
workflows. Explain how to select the trusted target or configure `ask`.
Reuse the existing worker identity for approvals and reconnects.
Never run locally after worker failure.

Workspace trust covers eligible Port destinations and Merge directories
within it. Show the effective permission, host and actual directory before
dispatch, including before Port plan approval and immediate Merge actions.

**Every command can have side effects.** A build may write artifacts or
run project code with the host account's access. The `writes` field
declares intentional source rewrites. It cannot enforce read-only behavior.

- For a declared rewrite in chat, require write access covering the whole
  workspace and `write_approval = "never"`. Keep command approval
  independent. A formatter cannot provide the normal pre-edit diff.
  Explain why a rewrite is unavailable. Never infer a companion check
  from a command's name.
- Preserve Port's whole-destination and closed-component restrictions.
  Exclude declared rewrites from Port baselines and Merge checks, regardless
  of permission.
- The model can select only fixed commands by exact name. A trusted
  config can invoke an interpreter or script. Approving a name does
  not freeze the code on disk.

## Delegated command requests

Before enabling automatic execution of delegated commands, resolve the
[name-only regression](tool-ideas.md#follow-up-for-delegated-chat).
In the individual-tool trials, the translator turned three of six
answers to “Just tell me its name” into calls. A prompt reminder alone
cannot prevent those calls from running under `allow`.

For a translated batch containing project commands, require an explicit
request from the primary model for each command. Check the names,
order and number of requests before any call in the batch runs. A bare
name, quoted example or explanation does not authorize execution. If
the batch is ambiguous or mismatched, use the existing clarification
path. Apply the same permission rules to eligible calls in both modes.

Keep this check specific to project commands. Preserve ordinary prose
translation for other tools. A line containing `REQUEST:` alone is
insufficient evidence of intent. Before release, cover quoted examples,
hyphenated names, mixed reader and command batches, repeated names and
live switches into delegated mode. Keep the broader translation review
separate.

## Port baseline

`[port].baseline` lists the commands Port requests once, in order, after
plan approval and before edits. Omit the list or use `[]` to skip the
baseline. No command name has special meaning, including `build` and
`test`. Listing a command never grants permission. Omitting an eligible
command leaves it available during conversion and repair.

In the example, Port requests `compile_targets` first and then
`regression_suite`, regardless of TOML table order. It leaves
`format_check` for later requests.

The **execution signature** hashes the host identity, resolved destination,
command name and normalized `argv`, `timeout_seconds`, `output_limit` and
`writes`. Exclude descriptions, display labels and permissions. Check
current Port permissions separately before using any saved approval.

1. Validate the list before starting Port. Reject duplicates, unknown
   names, commands denied in Port and commands declaring `writes = true`.
   Identify the offending entry. Enforce the same membership and rewrite
   checks on the execution host, including workers.
2. At baseline start, before any dispatch, save an immutable ordered
   list of `(name, execution signature)` pairs in the migration checkpoint.
   Save even an empty list. An absent list means the baseline has yet
   to start. A dry run never starts it.
3. On resume, use Port's existing interrupted-command recovery first.
   An acknowledged unknown outcome counts as recorded. A request known
   to be undispatched remains eligible. Recheck tracked destination
   files for edits before continuing a partial baseline.
4. Walk the saved list in order, skipping every name in the existing
   `baseline` result map, including failures and refusals. Never add or
   reorder entries. Recheck current list membership, eligibility,
   signature and approval before each request. Record `unrun` with a reason
   for removed, ineligible or changed entries, declined or unavailable
   approval, or a destination already edited. Save each outcome by name
   and continue in order. Keep `baseline_decision` separate so pausing
   over failures never repeats a check.

Compare later checks only with the same name and execution signature.
Generate current verification rows once for the report and browser.
List configured Port checks in baseline order first, then the remaining
names. Keep pre-edit results and removed commands in history. An empty
catalog has no current checks.

In model verification summaries, cap output excerpts across all baseline
and recent checks at 6,000 characters combined per turn. Keep statuses
and result IDs even when excerpts are omitted. Use `read_check_output`
to page through saved captures during conversion and repair.

## Implementation boundaries

1. **Settings.** Read one settings snapshot on the client. Derive each
   workflow's view from it, copying mutable model options before applying
   CLI overrides. When the browser enables chat and Port together, run
   both workflows' endpoint and credential checks before opening either
   worker. Reject obsolete `[port.commands]`, `[port].execution_approval`
   and `[worker.execution]` settings with a migration hint. Keep worker
   launcher and cleanup settings separate.
2. **Catalog.** Validate `[commands.NAME]` once on the client. Require
   a nonempty description. Retain the existing name grammar, executable
   resolution, validation ranges and defaults of 180 seconds and 12,000
   bytes of combined output. Keep descriptions and permissions separate
   from the [execution signature](#port-baseline). Reject known credentials
   in names, descriptions and arguments before displaying them, publishing
   schemas or sending definitions to workers. This includes `allow`.
3. **Registration.** Use one `Tool` class with an empty input dataclass,
   the configured name and description, and a callback bound to the
   workflow. Reuse schema generation and argument validation. Check each
   complete registry with [`tool_map`](../mundane/tools/__init__.py)
   before filtering for availability. Reserve `all` for the CLI. Remove
   the old `run_command` and `run_check` tools and their name-based
   special cases so both names become available. Identify commands by
   tool metadata.
4. **Authorization.** The client looks up the command, checks workflow
   eligibility and target trust, and applies the effective permission.
   Approval prompts take the actual host, directory, argument list and
   limits from the proposed invocation. If those change, repeat authorization
   before dispatch. The workflow owns grants, receipts and result handling.
5. **Transport.** At worker setup send only the names and execution
   fields allowed for each workflow, plus Port's ordered baseline for a
   Port worker. Validate and pin them on the worker. Recheck them and the
   worker identity on reconnect. Keep chat and Merge catalogs distinct
   even on a shared worker. Each call selects a name from the worker's
   pinned catalog. Reject per-call argument and limit overrides. Merge's
   controller also supplies the plan directory and expected target for
   revalidation. Preserve pre-write checks and timeouts. Dispatch once,
   outside automatic read retries.
   After a lost reply, report an unknown outcome and ask the user to
   inspect the target.

## Executor contract

The shared [executor](../mundane/execution.py) is included in the
worker archive. For configured commands, both local and worker hosts
call it after checking the target and resolving the approved arguments
from their own catalog.

```python
execute(argv, cwd, *, timeout_seconds, output_limit, credentials=(), monitor_stdin=False)
```

The executor receives the argument vector, resolved working directory,
limits and process controls. It has no dependency on TOML, tool names,
model inputs, permission rules, approval prompts or workflow state.
It resolves the executable, strips configured credential variables and
launches directly with stdin disabled. It handles timeout, cancellation,
worker disconnect and cleanup. It returns `status`, `returncode`, `seconds`,
`output` and `truncated`, retaining the bounded head and tail of combined
stdout and stderr.

### Adding other callers later

A purpose-built tool can validate typed inputs, construct its own
argument vector and authorize it before calling `execute`. A future
arbitrary-command tool would own its input validation, wildcard rules
and approval decisions. If it supports shell expressions, that tool must
interpret and authorize the expression and prepare the platform-specific
shell invocation before calling the same executor.

Remote support for arbitrary commands would require a separate worker
operation. A project-command grant can never authorize model-supplied
arguments. Keep the current worker operation name-only and remove the
old free-form shell branch. Defer the new tool, pattern matcher and
shell parsing until that capability is requested.

Keep [Git](../mundane/tools/git.py) specialized. It needs scoped paths,
pinned revisions, binary input, a controlled environment and Git-specific
exit handling. Moving it would expand the runner without helping the
first configured tools.

## Workflow behavior

**Browser.** Derive each workflow's controls, permission labels and
warnings from its filtered command list. A single global policy cannot
represent a mix of `ask` and `allow`. In chat, show which enabled
commands can run immediately, including when enabling several at once.
Explain unavailable commands separately from the toggles.

**Chat.** Register commands in [prepare_chat](../mundane/chat.py).
Show each command's description, approval behavior and declared rewrites
in `/tools` and the browser Tools panel under **Project commands**.
Keep every command out of review, child agents and read-only secondary
chats. Mark every chat command tool as side-effecting (`Tool.writes`)
for scheduling even when its definition says `writes = false`. Distinguish
commands from file editors in the UI and result handling.

Before approval, show the actual host, resolved directory, exact argument
list, timeout, rewrite intent and approval duration. Warn that project code
can reach outside file grants and output goes to the model. Refuse a
preview containing known credentials. Return bounded, redacted output and
structured status to the model. Keep receipts short, for example
`regression_suite · failed · exit 8 · output truncated`. After a refusal,
skip further requests for that command for the rest of the chat turn,
including duplicates in the same batch. Treat output as untrusted. Keep
timings out of repeat detection.

**Port.** Generate the tools only in conversion and repair. Preserve
[observation around checks](../mundane/port/changes.py) and
[Port's ownership of results](../mundane/port/checks.py). Collect
migration approvals up front for unattended runs and skip commands still
awaiting approval. Use the configured baseline in both the client and
[host](../mundane/port/host.py). Replace fixed command names in the
[report](../mundane/port/report.py) and [browser](../mundane/browser/static/port.js)
with the shared verification rows.

**Merge.** Keep checks manual through the CLI and browser. Supply the
filtered Merge catalog directly, independent of whether the browser enables
Migration. In [Merge's check handler](../mundane/merge/changes.py),
require an approval callback only for `ask`. An allowed CLI check works
without an interactive terminal. Include the resolved plan directory in
the [browser's plan view](../mundane/merge/engine.py) before the first
click. Label actions **Runs immediately** or **Asks first**. Keep the credential
check even when skipping the prompt because history stores the arguments.
Preserve directory revalidation, plan history and interrupted-check
handling. Never expose a command through Merge's model tools.

## Implementation sequence and acceptance criteria

1. Extract the runner, validate the new catalog and migrate Port and Merge.
   The runner must be callable with an authorized argument vector and
   process settings alone, without constructing a catalog or model tool.
   Test custom baseline names and order, omitted and empty lists,
   invalid entries, configuration changes during resume, stale approvals,
   saved output, dry runs and worker packaging. Verify that a command
   called `test` outside the list never runs as a baseline.
2. Add local and worker chat tools together with terminal and browser
   controls. Test rejected arguments, hidden tools, name collisions, mixed
   approval policies, changed targets, read-only chats, credential masking,
   disconnects and cancellation. Across all three workflows verify that
   `allow` dispatches without prompting, `ask` requires approval and
   `deny` never dispatches. Include noninteractive Merge and browser
   checks. Confirm one dispatch at most per request. Two different host
   projects mounted at the same guest path must never share automatic
   approval merely because that path matches.
3. Repeat the selection cases with the registered schemas. Confirm that
   clear requests work and name-only questions never start a process.
   Require the [delegated command criteria](#delegated-command-requests)
   before enabling automatic execution of translated calls.

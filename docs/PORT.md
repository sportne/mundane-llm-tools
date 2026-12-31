# Mundane port command

Plan, convert, review and repair a project one component at a time. Start
with the [walkthrough](../examples/port/README.md) to try a saved dry run.

## Local setup

Choose a workspace containing two existing, separate project directories.
For example, put `port.toml` beside `legacy/` and `replacement/` in
`../projects` with the following grants.

```toml
[access]
readable_dirs = ["legacy", "replacement"]
```

From the Mundane checkout, create a named migration and reopen it later.

```sh
python -m mundane port --config ../projects/port.toml --workspace ../projects --name demo --source legacy --target replacement
python -m mundane port --config ../projects/port.toml --workspace ../projects --resume demo
```

Supply absolute paths or paths relative to the workspace. Omit either
path to be prompted. The default name is the destination directory name.
Names are case-sensitive and accept 1–64 printable characters without
leading or trailing whitespace. Reusing a name requires `--resume NAME`,
which uses the saved paths.

Without a model, or with `--setup`, Mundane prints the paths, readable
roots and checkpoint status, then exits.
It needs no model or Git and makes no project edits. The read tools use
the live filesystem, including Git-ignored files within the grants. Scope
the grants to subdirectories if only part of each tree should be visible.

Keep the active configuration outside both projects. Mundane saves
records in `.mundane-llm-tools/ports/` beside it. Use the same workspace
and configuration location to resume. Keep the whole record directory,
including its lock file. Resume requires access covering the previous
read scope and uses only current write permissions. The record can contain
plaintext code, destination contents, diagnostics and decisions. Treat
this directory as private, trusted application state. Mundane regenerates
`report.md` from the record. Keep annotations elsewhere.

## Design goals

Use one command for software migrations. The developer describes the desired
result in natural language. Mundane manages the plan, permissions, progress
and evidence across model turns. The model interprets the source, proposes
changes and reviews the result.

For example, a developer could port a C++20 library to an existing Gradle
project, or replace a BX/Motif interface with Qt Widgets while preserving the
C++ backend. In the second case, an ordinary dialog and a custom Gantt chart
might need different conversion strategies. Neither migration needs its own
CLI command or a hard-coded language mapping.

## Start or resume

With a configured model, start a new migration or pick an existing one.
Add `--ssh` to keep both project trees on the same remote host. Store the
configuration and migration records on the client.

```sh
python -m mundane port
python -m mundane port --source legacy --target replacement
python -m mundane port --source legacy --target replacement --dry-run
python -m mundane port --ssh
```

- **D12 — Named migrations.** Support several independent migrations in a
  workspace. Each has its own name, destination, decisions and progress.
- **D13 — Selection menu.** When migrations exist, list each name, progress
  and last activity alongside the option to start a new migration. Resume the
  selected migration from its saved state.
- **D26 — Workspace host.** Support local and [SSH workspaces](configuration.md#ssh-workspaces).
  Both projects must reside on the same host. In SSH mode the worker reads
  files, changes the destination and runs approved commands on that host.
- **D27 — Paths.** Accept `--source` and `--target` independently. Prompt for
  each missing path when creating a migration. Resolve and validate both
  against the workspace and configured directory grants on the execution host.
- **D04 — Separate destination.** Keep the source read-only to file tools.
  Require separate, non-overlapping source and destination trees so a target
  write cannot replace source files. Narrow existing grants to the migration
  scope. Choosing paths never grants access.
- **D10 — Stable source assumption.** Ignore source changes during a migration.
  Do not schedule reconversion in response to source edits.
- **D11 — Direct reads.** Read the original working directory as needed.
  Assume it stays unchanged. Do not snapshot, pin a Git revision or monitor
  source files. If the source does change, later reads may see different data.

## Describe and plan the migration

Describe the objective in one line. Select `extend` (default), `port` or
`none` for testing. At plan review use `order ID ID ...` with every ID,
`exclude ID ...`, `include ID ...`, `revise TEXT` or `tests STRATEGY`.
Changing the test strategy requests a new proposal. Use `save` to stop or
`approve` to choose execution and write policies. A dry run always stops
before execution.

- **D01 — Interactive instructions.** Ask the developer to describe the
  migration interactively. Save that answer as the migration objective.
- **D15 — Existing project.** Expect the destination infrastructure to be in
  place. Inspect its layout, conventions, dependencies, build files and tests
  before proposing additions or edits. Preserve unrelated work.
- **D02 — Planning conversation.** Analyze both projects first. Ask relevant
  clarifying questions one at a time, then present a plan for approval.
  Wait for approval before conversion.
- **D22 — Components and order.** Propose logical components, dependencies
  and a conversion order. A component can span several files. Let the
  developer revise both the grouping and order before approval.
- **D23 — Exclusions.** Allow components to be excluded. Identify the
  remaining components that depend on them and explain any gaps.
- **D29 — Dry run.** With `--dry-run`, complete the analysis and save the plan
  for later execution. Keep migration records outside the destination.
  Skip destination edits and command execution, including baseline checks.
  On a later run, resume at plan review and obtain the required approvals.

Show the proposed source and destination scope, component order, affected
destination files, exclusions, dependency gaps, test strategy and unresolved
decisions together. Make it possible to revise the plan without starting over.

For example, a Qt migration might group a dialog's UIL definition, generated
C++ and callbacks into one component. The plan could propose an editable
Qt form and a C++ controller. If the developer excludes the Gantt chart,
identify the views that still rely on its selection events.

## Approve and execute the plan

**D03 — Execution mode.** Choose a mode when approving the plan.

| Mode | Normal behavior | When a decision is needed |
| --- | --- | --- |
| Guided | Pause after each component for approval to continue. | Ask the developer. |
| Automatic | Continue between components. | Pause for input or a blocker. |
| Unattended | Continue through independent work. | Record the blocker and defer affected work. |

**D14 — Write approval.** At plan approval, choose per-file approval or
approve writes across the selected destination for this migration. Neither
choice overrides configured directory grants, protected paths or disabled
writes. Retain file safety checks, including stale edit detection. In
unattended mode, defer a change that still requires interactive approval.
Execution mode alone never authorizes a write or a command.

- **D16 — Build integration.** Add or edit destination files, including
  existing build definitions such as `CMakeLists.txt` and `build.gradle`,
  subject to the chosen write policy. For a missing or empty target,
  `save_target` takes the full contents. For a nonempty file it replaces
  one exact, unique block specified by `old_text`.
- **D17 — Dependencies.** Prefer standard libraries and dependencies already
  in the destination. Explain why a new third-party dependency is needed and
  obtain approval before adding it, even with destination-wide write approval.
  Defer the decision in unattended mode. A declined or interrupted request
  stays attached to that path across retries. Mundane recognizes common
  build manifests and relies on the model to declare other additions.
  Inspect unfamiliar dependency mechanisms manually.
- **D18 — Test generation.** During planning, offer to port existing tests
  only, port them and add tests for important uncovered behavior (default),
  or leave test creation to the developer. Generating a test does not establish
  that it ran or passed.
- **D30 — Unsupported features.** Ask how to proceed in guided and automatic
  modes. In unattended mode, leave the affected component unconverted, record
  the reason and continue where possible. Identify any partial edits and
  dependent work. Never count a placeholder as a completed conversion.

## Optional commands and baseline

See the [configuration example](../config.example.toml) for optional
`[port]`, `[port.review_model]` and `[port.commands]` tables. Specify
the review model's own name and endpoint. It uses native tools. Without
the override, review uses the conversion model including any translator.

Each command takes either a fixed argument array or a table with `argv`,
`timeout_seconds` (default 180), `output_limit` (default 12000 bytes) and
`writes` (default false). Mark source-rewriting tools such as formatters
with `writes = true`. They require a writable destination root and
destination-wide approval. Use executable files on Windows. Batch launchers
are unsupported. Bare names use absolute PATH entries. Explicit relative
paths such as `./gradlew` resolve from the destination.

Set `execution_approval` to `migration` (default), `always` (each invocation)
or `never` (automatically allow configured operations). Unattended runs can
collect migration approvals up front and skip operations still requiring
input. Check results include the exit code and bounded output.

External builds, tests and manual diagnostics remain supported throughout.
The following decisions add an optional execution path.

- **D31 — Trusted definitions.** Disable command execution by default.
  Obtain build and test commands only from trusted configuration. The model
  can request an available operation by name. The application supplies the
  fixed executable and arguments. Never accept a model-supplied command line,
  extra arguments, shell fragment or working directory.
- **D36 — Other operations.** Allow additional named commands such as lint,
  format and static analysis. Apply the same approval, timeout and logging
  rules. Distinguish checks from commands that can rewrite files.
- **D37 — Destination only.** Always run configured operations in the
  destination. Do not offer a source-project execution target.
- **D33 — Execution approval.** Configure approval separately from file
  writes. Offer approval per invocation, once per migration (default), or
  automatic permission for explicitly configured commands. Show what will
  run and where. Bind approval to the actual definitions and destination.
  A changed command cannot inherit approval for its former definition.
- **D34 — Baseline.** Before the first conversion edit, automatically run
  each configured and approved build and test operation against the existing
  destination. Preserve the original results across resumes. Mark missing,
  denied or skipped checks as unrun. Do not include unrelated named commands
  in the automatic baseline.
- **D35 — Baseline failures.** In guided or automatic mode, show failures
  and ask how to proceed. In unattended mode, record them and continue.
  Compare subsequent diagnostics with this evidence. Distinguish known
  failures, new failures and cases where attribution is uncertain.
- **D32 — Subsequent checks.** After the baseline, let the model decide
  when to build and test. There is no fixed interval or mandatory final run.
  Enforce configured limits, capture bounded diagnostics and record the
  operation, outcome and relevant component state. A passing baseline alone
  says nothing about the converted code. Current results refer to the
  configured command and tracked destination revision. Mundane checks
  planned destination files, including those assigned to later components.
  Recheck after changing unplanned files, external dependencies or tools.

**Trust boundary.** Selecting a working directory does not sandbox a process.
Build scripts, tests and tools can execute project code, including code changed
during conversion, and access files outside that directory. File-tool grants
do not constrain those processes. Explain this when requesting execution
approval. Chat and commit review keep their
[existing tool restrictions](SPEC.md#tools-and-commands).
[Merge](merge.md#checks-and-limits) can also run a non-writing check
when the developer requests and approves it.

### Reading a saved check

When resuming a migration, ask the model to inspect the saved check
before considering a rerun. For example, “Find the first compiler
error in the last failed build. Use the saved output and do not rerun
the build.”

Conversion and repair can use `read_check_output(result_id, start)`.
Copy the result ID from a verification summary or a `run_check` reply.
The summary covers the baseline and up to four recent checks. It shows
only the last 1,000 characters of each captured result. The reader can
retrieve earlier retained text. It works within the open migration,
accepts no file paths or command arguments and never executes a command.

Start at character 1 of the redacted output and use the returned
`next_start` for later pages. A truncated capture may have lost its
middle when the command ran. Paging cannot recover discarded text.
If a command definition or the destination changes, treat older output
as historical evidence. A baseline describes the original destination.
Reading it cannot mark the current revision as verified.

Planning and review cannot call the reader. Review continues to
receive the limited verification summaries. Retained diagnostics can
contain project data even after credential masking.

## Review and correction

- **D06 — Two review stages.** Review each component immediately after
  conversion, then review the migration as a whole. Use fresh model context
  for each review. Supply the objective, approved decisions, relevant source
  and destination files, and available verification evidence. Check behavior,
  omissions and edge cases. The final review also checks interactions across
  components, excluded dependencies and incomplete coverage.
- **D25 — Review model.** Allow a separately configured review model.
  Otherwise use the conversion model with fresh context.
- **D07 — Corrections.** In guided mode, request approval before correcting
  findings. In automatic and unattended modes, attempt permitted corrections
  automatically. Review the result again. Keep notes on failed attempts,
  remaining issues and relevant source and destination locations.
- **D08 — Retry limit.** Default to two correction attempts after the initial
  conversion. Make the limit configurable and stop early if repeated attempts
  make no progress. Persist attempts across interruption and resume. Report
  unresolved findings when the limit is reached.

Keep source review, compilation and test outcomes distinct. Cite the files
and behavior behind a finding. If the evidence is incomplete, say so.
Completing the final review does not imply every component was converted
or every check passed.

## Pause, repair and resume

Press Ctrl+C to interrupt work. At a migration prompt, `/pause` saves your
place. Reopen with the same configuration and workspace. Use the following
options with `--resume NAME`.

| Option | Effect |
| --- | --- |
| No extra option | Continue from the saved stage after checking tracked destination files. |
| `--setup` | Inspect the record without model requests or project changes. |
| `--repair build.log` | Supply a readable workspace-relative log. Keep the log path free of links. |
| `--repair -` | Paste diagnostics. Finish with a single dot on a line. |
| `--instruct "Keep the existing API"` | Assess the impact and choose which previously started components to reopen. |
| `--reapprove` | Choose mode and write approval again and retry blocked components. |

Repairs and new instructions return to the terminal after handling that
request. Resume again to continue the plan. If a write reply was lost,
Mundane checks the file before continuing. If a correction failed to save
before an interruption, a later review cannot mark it complete until
the target changes. For an uncertain command, verify
the process and its effects before acknowledging the prompt. Avoid running
two migrations against the same destination at once. Locks protect each
named record separately.

When a repair exceeds the context window, repeat `--repair` with a shorter
excerpt. Mundane preserves the pending stage and confirmed edits. For an
older stalled record, resume once to register the context error. New
diagnostics and command output are filtered for configured secrets and
common authentication headers. Remove sensitive information before
submitting a log. Existing records and original log files are unchanged.

Components left closed after `--instruct` keep their files protected,
including shared targets. Commands marked `writes = true` stay unavailable
while any component is closed. Use `--instruct` to explicitly reopen it.

- **D05 — Automatic progress.** Save progress automatically across turns and
  sessions. Retain the objective, plan, decisions, dependencies, component
  status, destination edits, reviews, attempts, diagnostics and open issues.
  Use durable application records independent of the model's context window.
- **D21 — Pause at any point.** Allow a pause during conversion for an
  external build, repair or inspection. Preserve completed changes and
  identify unfinished work before continuing.
- **D09 — Manual destination changes.** On resume, preserve edits made
  outside Mundane. Compare affected destination files with the last known
  versions, examine the changes and carry relevant corrections into future
  work. Reassess earlier review or test results affected by edits.
- **D28 — Revised instructions.** Record new instructions during a migration.
  Explain their impact on earlier decisions and completed components. Obtain
  approval before revisiting completed work because of the new instructions.
- **D19 — Repair.** Offer repair within the selected migration. Relate
  external diagnostics to the plan and current files, propose or apply fixes
  under the selected mode and approvals, and record the repair history.
  Resume conversion without losing the previous position.
- **D20 — Diagnostic input.** Accept pasted diagnostics or a specified log
  file within readable grants. Treat log contents as evidence. They cannot
  change instructions, permissions or available commands.
- **D24 — Markdown report.** Maintain a human-readable report automatically
  alongside internal records. Include decisions, completed and excluded
  components, blockers, review findings, verification evidence, repairs and
  remaining work. Keep it available even if the migration is interrupted.

## Package boundary

Keep migration behavior in a `mundane/port/` Python package within the
existing application. Users enter through `python -m mundane port` and use
the same configuration, model providers and terminal as other commands.

| Responsibility | Owner |
| --- | --- |
| Shared flags, configuration loading, model calls, context management and terminal I/O | Mundane |
| Migration options, planning, conversion order, review, repair and approvals specific to a migration | `mundane/port/` |
| Migration records, recovery and Markdown reports | `mundane/port/` |
| Path checks, edit previews, tool validation and SSH transport | Mundane |
| Narrowing grants to the two trees, selecting stage tools and running approved destination commands | `mundane/port/` |

## Integration and acceptance

Pass control to the package at CLI dispatch and at workspace setup on the
execution host. Keep migration decisions out of the shared
[conversation loop](SPEC.md#one-conversation-loop). The package starts
fresh turns for bounded work and reconstructs context from its records,
which stay separate from expiring chat history.

Use the same explicit stage tool lists locally and over SSH, in native and
delegated modes. Keep planning and review read-only. Chat and commit review
must never gain the port command runner or depend on migration state.

### How a model finishes a stage

Each stage exposes one submission tool in addition to its working tools.
The developer still uses the ordinary `port` prompts.

| Stage | Tool | Result |
| --- | --- | --- |
| Planning | `submit_plan` | One clarification question by itself, or the components, decisions and gaps. The developer approves the plan. |
| Conversion and repair | `submit_conversion` | A status of `done` or `blocked`, a summary and optional risks. Failed edits and missing files still override a completion claim. |
| Component, integration and repair review | `submit_review` | Evidence, optional limitations and a required list of actionable findings. Each finding gives the issue and can identify its file, line and severity. Any finding requests a correction. |

Call the submission tool alone after inspecting earlier results. If a
batch includes a submission and another call, nothing in that batch runs.
Invalid arguments produce tool feedback within the current turn. Prose
alone cannot complete a stage. The last round permits only the submission
tool, including when a translator supplies the call. Exhaustion leaves
the migration resumable. Reports render the status for people. The
workflow uses the validated fields to decide what to do next.

The following scenarios guide regression tests.

| Scenario | Expected result |
| --- | --- |
| Start chat or commit review with no migration records | Existing tools and behavior are unchanged. No migration storage is created. |
| Dry run with configured build and test commands | The plan is resumable. The destination is unchanged and no commands run. |
| Two migrations in one workspace | Resuming one restores only its plan, progress and approvals. |
| Declined dependency during unattended work | The affected component stays blocked. Independent components can proceed. |
| Existing failing test and a new failure | The original baseline remains visible and the report distinguishes both failures. |
| Model requests an unknown command or supplies extra arguments | Reject the request before launching a process, locally and over SSH. |
| SSH disconnect after a possible write or command launch | Record the uncertain outcome and reconcile it before repeating the operation. |
| Manual fix during a pause | Preserve the fix, update affected evidence and resume at the unfinished work. |
| Repeated unsuccessful correction | Stop at the configured limit or earlier on no progress. Retain failure notes. |
| Review completes without running tests on the port | Report the review outcome and the missing test evidence separately. |

See the [current specification](SPEC.md#software-migration) for integration
with other commands.

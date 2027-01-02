# Mundane port command

Plan, convert, review and repair a project one component at a time. Start
with the [walkthrough](../examples/port/README.md) to try a saved dry run.
The terminal command works independently of browser settings. For the
[Migration tab](../mundane/browser/README.md#migration-dashboard), set
`port = true` under [`[browser]`](configuration.md#browser-workflows) in
your active config and launch the browser with a chat model.

## Local setup

Choose two existing, non-overlapping project directories in one workspace.
Set up the destination's build system first. For example, put `port.toml`
beside `legacy/` and `replacement/` in `../projects` with these read grants.

```toml
[access]
readable_dirs = ["legacy", "replacement"]
```

From the Mundane checkout, create a named migration and inspect it again.

```sh
python -m mundane port --config ../projects/port.toml --workspace ../projects --name demo --source legacy --target replacement --setup
python -m mundane port --config ../projects/port.toml --workspace ../projects --resume demo --setup
```

With `--setup` or no model configured, Mundane prints the paths, readable
roots, checkpoint and report location. Setup needs no Git or model request.
It verifies read scope. Conversion also requires writable destination
directories and a model. See the [example configuration](../examples/port/config.toml).

File tools can read both trees, including Git-ignored files within the
grants. Planning can send those contents to the model. Narrow the grants
if needed. File tools cannot write to the source. Keep it stable throughout
the migration. Mundane reads live files without pinning a revision or
rescheduling work when a source changes.

Keep the active configuration outside both projects. Mundane saves
progress automatically in `.mundane-llm-tools/ports/` beside it. Records
can contain plaintext code, diagnostics and decisions. Keep the directory
private and intact, including its lock files. Avoid running two migrations
against one destination at once. Each lock protects only one named record.

## Start or resume

With a configured model, run `python -m mundane port` to start a migration.
The menu lists accessible records with progress and last activity.
Enter a number to resume or press Enter to start a new migration.
Busy, damaged or incompatible records can be missing. If you expected
a saved migration, try `--resume NAME` to see the error before starting another.

You can also specify the projects directly. These examples assume your default
configuration and workspace. Repeat `--config` and `--workspace` if needed.

```sh
python -m mundane port --source legacy --target replacement
python -m mundane port --source legacy --target replacement --dry-run --name pilot
python -m mundane port --resume pilot
python -m mundane port --worker
```

Supply absolute paths or paths relative to the workspace. Mundane prompts
for each missing path. Choosing a path cannot expand your grants.
The default name is the destination directory name. Names are case-sensitive
and accept 1–64 printable characters without leading or trailing whitespace.

Use `--resume NAME` with the same workspace and configuration location.
Omit both paths. Keep read grants for the saved scope, including paths
used for earlier file-based repair logs.
For [SSH workspaces](configuration.md#ssh-workspaces), add `--worker` each time.
Both trees and approved commands use the same remote host. Configuration
and migration records stay on the client.

## Describe and plan the migration

Describe the objective in one line. Choose `extend` (default) to port tests
and add missing coverage, `port` for existing tests only or `none` to write
tests yourself. Answer any clarification questions one at a time.

Review the proposed source and destination files, component order,
dependencies, exclusions, decisions and gaps. A component can span
several files. For example, a Qt migration might group a dialog's form
and callbacks together. Excluding a chart could leave views that still
depend on its selection events.

| Plan command | Effect |
| --- | --- |
| `order ID ID ...` | List every ID exactly once, prerequisites first. |
| `exclude ID ...` or `include ID ...` | Change the scope and check for dependent components that would be blocked. |
| `revise TEXT` | Request a new proposal, for example to regroup files. |
| `tests STRATEGY` | Change the test strategy and request a revised plan. |
| `save` | Stop and keep the plan for later. |
| `approve` | Accept the plan and choose the run mode and write policy. |

A dry run saves the plan and stops before approval. It skips destination
edits and all commands, including the baseline. Resume without `--dry-run`
to review and approve the plan.

## Approve and execute the plan

Choose how often to pause, then decide how to approve writes.

| Mode | Normal behavior | When a decision is needed |
| --- | --- | --- |
| `guided` | Ask before corrections and after each component review. | Ask the developer. |
| `automatic` | Continue between components. | Pause for input or a blocker. |
| `unattended` | Continue through independent work. | Record the blocker and defer affected work. |

- **`file`** previews each edit for approval. Type `yes` to apply it.
  Unattended mode cannot obtain per-file approval and defers these edits.
- **`destination`** approves writes across the displayed writable roots for
  this migration. If the roots change, restore them or use `--reapprove`.

Both policies respect disabled writes, protected paths and stale edit
checks. The model can edit planned destination files, including existing
build definitions. Its `save_target` tool takes full contents for a missing
or empty file and replaces one exact, unique `old_text` block otherwise.

Prefer existing dependencies. New dependencies require separate approval,
even with destination-wide writes. Mundane checks common build manifests
and relies on the model to declare other additions. Inspect unfamiliar
mechanisms manually. A declined or interrupted request stays attached to
the path across retries. In unattended mode such changes are deferred.

If conversion stalls and you see the retry prompt, give instructions
for a retry, type `defer` or press Enter to pause. Unattended mode defers
blocked work. Check the report for partial edits and unmet dependencies.

## Optional commands and baseline

**Run only trusted commands.** Build scripts, tests and tools can execute
project code, including code changed during conversion. They run with your
account's permissions and can read or modify files outside the grants.
The working directory and `writes = false` do not sandbox a process.
[Merge](merge.md#checks-and-limits) can also run a requested, approved
check declared non-writing.

Without configured commands, run your own checks and [supply diagnostics](#pause-repair-and-resume).
To let Mundane run commands, use an explicit trusted `--config` with
[project commands](configuration.md#project-commands). Port runs them in
the destination. With `port = "ask"`, approval covers the same name and
execution settings on this host and destination for this migration.
Unattended runs collect approvals up front and skip operations still
requiring input. Port saves the mode, write policy and initial approvals
together. Pausing during reapproval leaves the last completed policy in
effect. `allow` runs without prompting. Declared rewrites require
write access to the entire destination and destination-wide approval.

Set `baseline = ["compile_targets", "suite"]` under `[port]` to run those
checks in order after plan approval and before conversion. See the
[example](../examples/port/config.toml). Omit the list or use `[]` for
no baseline. No names are special. Each entry must be unique, enabled
for Port and declared non-writing. Other eligible commands remain
available to the model during conversion and repair.

Port saves the baseline order and a fingerprint of each execution
definition before the first check. On resume it skips recorded outcomes
and ignores additions and reordering. It checks the current permissions
and skips pending entries removed from the list or changed since the
baseline started. If tracked destination files have changed, Port skips
the remaining baseline checks. Declined and skipped checks appear as
unrun with a reason.

Guided and automatic runs ask whether to continue after a baseline failure.
Unattended runs record failures and continue. Resuming never reruns a
recorded baseline check, even if it failed or you declined it.
If reconnection failed before Port sent a command, that entry remains
eligible on resume. An unrun check alone does not stop conversion.

Later checks depend on model requests. There is no mandatory final run.
The report compares failures with the baseline where possible. A passing
baseline alone says nothing about converted code. Current results depend
on the command definition and tracked destination revision. Recheck after
changing unplanned files, external dependencies or tools.

### Reading a saved check

Conversion, repair and review receive a summary of the baseline and up to
four recent checks. Port includes up to the last 1,000 characters per
result and gives the newest results priority within a 6,000-character
limit on all excerpts. During conversion and repair the model can use a result ID
from the summary or a command reply to call `read_check_output(result_id, start)`.
The tool reads only this migration's retained output, starting at character
1 and paging via `next_start`. It accepts no paths or command arguments
and runs nothing. It cannot recover text discarded during capture.

Planning and review cannot call the reader. The report lists check outcomes
without result IDs. Plain resume continues the workflow without a prompt
for questions about logs. A repair can edit files and run approved commands.

## Review and correction

Mundane reviews each converted component in fresh model context, then
reviews the migration as a whole, including interactions, exclusions and
remaining gaps. Review uses the conversion model and any translator unless
you set a separate name and endpoint under `[port.review_model]`. A separate
review model uses native tools.

Guided mode asks before correcting a finding. Other modes attempt permitted
corrections automatically. Mundane reviews successful changes again.
Each component, repair and integration review gets up to two correction
attempts by default. Set `correction_retries` under `[port]` to a
nonnegative integer to change the limit.
Attempts survive interruption. Repeated findings, a declined correction
or a lack of progress can leave a review unresolved before the limit.

Port rechecks tracked files when you answer a guided review prompt and
before recording the final review. If files changed, Port marks old checks
as outdated and pauses for you to resume. When a command or another
component rewrites a completed component's file, Port reviews that component
again before integration. This can pause the migration even in unattended
mode. Resuming keeps the attempts already used by the interrupted review.

Read the generated `report.md` for component status, decisions, blockers,
review findings, repairs and verification results. Keep annotations
elsewhere because Mundane regenerates the report. A completed integration
review does not guarantee every component was converted or every test ran.
The CLI, dashboard and report show **Verification** separately. **No checks
configured** means there are no live verification commands. A baseline-only
result applies before edits, a stale result no longer applies, and a current
result can pass or fail. An unknown outcome is not a pass. Historical results
remain in the report even when the corresponding command is removed.

## Pause, repair and resume

Press Ctrl+C to interrupt work. Port's decision prompts also accept
`/pause`, including the dependency question. **At a file Apply prompt,
use Ctrl+C.** Typing `/pause` there declines the edit and work can continue.
At a directory prompt it is a path, and during log entry it becomes data.
Wait for each decision prompt before typing. Port clears queued terminal
input before asking for approval. Port reads piped answers to decision
prompts in order. File Apply requires a terminal.

Use `--resume NAME` with the same `--worker`, `--config` and `--workspace`
options you used originally. If a save was interrupted and Mundane could
not confirm the worker stopped, verify its shutdown before restarting.
Use `--setup` to inspect the checkpoint.

| Situation | How to continue |
| --- | --- |
| Saved work, including an ordinary saved repair | Plain resume continues from the checkpoint and can run immediately with saved approvals. |
| Saved diagnostics rejected by the context budget | Choose **Replace diagnostics**, then submit a shorter log. In the CLI use `--resume NAME --repair -` or `--resume NAME --repair LOG`. After increasing the budget, **Retry saved diagnostics** (plain `--resume NAME`) keeps the original input. |
| Planning only | Repeat `--dry-run` to keep execution disabled. |
| Interrupted approval change | Repeat `--reapprove` if the new approvals were not saved. |
| Unsaved instructions or diagnostics | Repeat `--instruct "your instruction"`, `--repair LOG` or `--repair -` and supply the input again. |
| Blocked component | Resolve unmet dependencies. Use `--reapprove` to choose mode and write policy again and retry blocked work. Execution can continue immediately with prior command approvals. |
| Unresolved integration review | Use `--reapprove` to revisit approvals and start a fresh integration review. Reopen unresolved or closed components first if they need changes. |
| Unresolved component | Plain resume skips it. Use `--instruct "Retry after fixing the dependency"` with an appropriate instruction. Select its ID, affected blocked dependents and any shared-file owners you need to reopen. Resume again to continue. |
| Uncertain command outcome | Check for running processes and inspect their effects before acknowledging the prompt. Use `--resume NAME --reconcile` or **Reconcile command** to acknowledge without changing approvals, replaying the command or continuing conversion. |
| External build failure | Use `--repair replacement/build.log` for a readable workspace-relative log with no links, or `--repair -` to paste diagnostics. Finish pasted text with a single dot on a line. |

**Interrupted file save.** If the file matches neither the original nor the
proposal, it may be incomplete. Port keeps both versions in `migration.json`
under `state.files[path]` and `state.pending_edit.content`. A `null` original
means the file did not exist. If the save stopped mid-character, restore
valid UTF-8 before resuming. Inspect the file before continuing.
Restore either version and resume, or explicitly accept
a manual repair. Only the proposed version counts as a verified save.
Accepting a manual repair replaces the saved original and discards the
proposal. To keep both copies, pause and back up the checkpoint first.
Use `--resume NAME --reconcile` or **Reconcile save** to handle the interrupted save without running the migration.

**Repeated edits during repair.** Port remembers confirmed replacements for
each file during the active repair. If the model repeats an identical edit
after a retry, Port skips it and asks the model to read the file again.
An observed external change clears that file's record. A new repair starts
with an empty record.

**Reopening work.** On an approved plan, `--instruct` assesses the change
and lists eligible IDs. Enter the IDs to reopen, separated by spaces.
Their attempt counts reset. **Every other listed component is closed**,
including all listed components if you press Enter. Closed components
protect shared targets and prevent commands marked `writes = true`.
Use `--instruct` again to reopen them. Reapproval alone leaves them closed.

Manual edits to tracked destination files can send completed components
back to review. Neither a manual edit nor a repair reopens an unresolved
component. A failed save still requires a confirmed edit or an observed
change to the file before review can mark the component complete.

**Repairs.** After plan approval a repair uses your current policies to
address the supplied diagnostics. The model can edit planned targets of
started components. Pending, blocked and excluded components contribute
no targets. Files shared with closed components stay protected. Fix
unplanned files manually. Resume again afterward to continue
conversion. Finish an interrupted repair before giving new instructions.
If diagnostics exceed the context window, repeat `--repair` with a shorter
excerpt. Opening **Replace diagnostics** only focuses the draft; the
migration stays paused until you submit. Mundane retains the stage, attempts,
approvals and confirmed edits. For an older stalled record without a recorded
context rejection, resume once to register the error.

Remove sensitive information before submitting logs. Mundane masks
configured secrets and common authentication headers in new diagnostics
and command output. Existing records and original logs remain unchanged.

## Integration and acceptance

The [software migration specification](SPEC.md#software-migration) describes
the package boundary. `mundane/port/` owns migration records, stage tools,
approvals and command results. It reconstructs each stage from records separate
from chat history and uses the [shared conversation loop](SPEC.md#one-conversation-loop).
Stage restrictions apply locally and over SSH, in native and delegated modes.
Planning and review are read-only. Chat uses its own command permissions
and approvals. Commit review cannot run project commands.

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

### Regression scenarios

| Scenario | Expected result |
| --- | --- |
| Start chat or commit review with no migration records | Existing tools and behavior are unchanged. No migration storage is created. |
| Dry run with configured build and test commands | The plan is resumable. The destination is unchanged and no commands run. |
| Two migrations in one workspace | Resuming one restores only its plan, progress and approvals. |
| Unapproved dependency during unattended work | The affected component stays blocked. Independent components can proceed. |
| Existing failing test and a new failure | The report preserves the baseline and identifies uncertain comparisons. |
| Model requests an unknown command or supplies extra arguments | Reject the request before launching a process, locally and over SSH. |
| SSH disconnect after a possible write or command launch | Record the uncertain outcome and reconcile it before repeating the operation. |
| Manual fix during a pause | Preserve the fix, update affected evidence and resume at the unfinished work. |
| Repeated unsuccessful correction | Stop at the configured limit or earlier on no progress. Retain failure notes. |
| Review completes without running tests on the port | Report the review outcome and the missing test evidence separately. |

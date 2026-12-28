# Phased implementation plan for `port`

**Status — Phases 1–9 implemented.** [PORT.md](PORT.md) defines the
behavior. The checks below use disposable workspaces, a scripted provider
and packaged workers. Real model quality, external toolchains and live
SSH deployment still need project-specific validation.

| Phase | Deliverable | Depends on |
| --- | --- | --- |
| 1 | Scoped local workspace and durable migration records | Existing access and storage helpers |
| 2 | Interactive planning and resumable dry runs | 1 |
| 3 | Guided conversion of one component with safe recovery | 2 |
| 4 | Component and whole-migration review with bounded corrections | 3 |
| 5 | All execution modes, revised instructions and external repair | 4 |
| 6 | Trusted command runner and separate execution approvals | 3 |
| 7 | Automatic baseline and model-selected checks | 5, 6 |
| 8 | Same-host SSH support and recovery | 7 |
| 9 | End-to-end pilots and release documentation | 8 |

**First usable milestones.** Phase 2 lets a developer evaluate a plan without
touching either project. Phase 5 supports a complete local migration with
external builds and tests. Phase 6 can proceed independently after phase 3.
Keep its runner unavailable to model turns until phase 7 can enforce the
baseline before the first edit.

## Package layout

The package initializer does no startup work. The SSH worker imports
workspace code without the local CLI, model clients or migration store.

| Module under `mundane/port/` | First phase | Responsibility |
| --- | --- | --- |
| `cli.py` | 1 | Register port options, handle the migration menu and start or resume work. |
| `tools.py` | 1 | Narrow workspace grants and assemble explicit tool lists for each stage on the execution host. |
| `store.py` | 1 | Own migration records, checkpoints, locks and recovery. |
| `workflow.py` | 2 | Sequence planning, conversion, review and repair using ordinary functions and shared model turns. |
| `report.py` | 2 | Render the current record as Markdown. |
| `planning.py` | 2 | Collect decisions, validate the graph and revise the plan. |
| `changes.py` | 3 | Approve destination changes and reconcile tracked files. |
| `host.py` | 3 | Resolve project roots and apply scoped operations on the workspace host. |
| `runner.py` | 6 | Validate and execute approved named operations on the destination host. |
| `checks.py` | 7 | Approve commands, preserve the baseline and compare results. |
| `remote.py` | 8 | Bind the same operations to the packaged SSH worker. |

Keep shared integration small. The top-level CLI registers and dispatches
`port`. The existing configuration loader supplies trusted settings, and
the package interprets migration-specific options. Keep built-in prompt
text in [mundane/prompts.py](../mundane/prompts.py) per the
[prompt conventions](SPEC.md#prompts-and-repository-instructions).
Build per-turn objectives and evidence in the package.

The package calls shared helpers directly. Keep the model client, agent
loop, access checks and edit helpers independent of `port`. If a helper
currently lives in the CLI, move just the reusable function to a shared
module when needed. Avoid importing `__main__` from the package.

## Phase 1 — Establish scope and durable state

Decisions D04, D05, D10, D11, D12, D27.

- [x] Register `port` from `__main__.py` and allow it in `config.load`.
  Dispatch to `port/cli.py` before chat or commit review workspace setup.
  Accept `--source` and `--target` independently and prompt for missing paths.
- [x] Have `port/tools.py` return the existing `Workspace` type with scoped
  read tools only. Select the stage explicitly. The absence of review
  revisions currently selects chat in `workspace.prepare`, so do not use
  that fallback for porting.
- [x] Resolve both existing trees on the workspace host. Reject overlapping
  paths, including aliases. Intersect readable grants with the two trees and
  writable grants with the destination only. Use direct source reads without
  snapshots, change tracking or Git requirements.
- [x] In `port/store.py`, choose a versioned record format and location outside both
  project trees. Reuse the locking and atomic publication patterns in
  `session_store.py`. Keep records independent of chat expiration. Bind the
  migration identity to its workspace, host and paths. Recheck current grants
  on resume before exposing saved material.
- [x] Define how to checkpoint an operation before a side effect, record a
  confirmed outcome and distinguish unfinished work from an unknown outcome.
  Keep this state independent of model summaries.

**Exit check.** Create two named migrations, restart and recover each in
isolation. Reject a second writer, overlapping roots even through links and
access outside the grants. Interrupt a record update and recover a complete prior or
new version. Confirm that a restricted restart cannot restore old permissions.

## Phase 2 — Deliver a resumable dry run

Decisions D01, D02, D13, D15, D18, D22, D23, D24, D29.

- [x] Offer new or existing migrations with progress and last activity.
  Capture the objective interactively. In `port/workflow.py`, call
  `agent.run_turn` to inspect both projects, then ask one clarification at
  a time.
- [x] Save an editable plan with component identities, dependencies, order,
  destination files, exclusions, gaps and open decisions. Check references
  after revisions. Show cycles or missing dependencies before approval.
  Offer all three test strategies, defaulting to porting existing tests and
  adding coverage for important gaps.
- [x] Render the saved record in `port/report.py`. Refresh the report at each
  checkpoint and regenerate it after an interrupted update. Extend it with
  findings, repairs and verification evidence as those phases land.
- [x] Make `--dry-run` stop at plan review. Never register write or command
  tools in planning. Reopen a saved plan for revision and approval without
  repeating settled questions.

**Exit check.** With a scripted provider, plan a multi-file component,
reorder the plan and exclude a dependency. Confirm the gap appears in the
report. Resume in a new process at plan review. Compare both project trees
before and after and verify zero command launches, even with writable grants.

## Phase 3 — Convert one component and recover safely

Decisions D09, D14, D16, D17, D21.

- [x] Start with one approved component in guided mode. Present the scope
  and choose per-file or destination-wide approval. Reuse `Access` and the
  preview, stale-content and write checks in `tools/edits.py`. Decide how to
  create missing package subdirectories under an existing destination safely.
- [x] Generate source and tests according to the plan. Allow edits to existing
  build definitions. Require separate approval for new dependencies before
  applying the relevant change. Test a dependency added through a build file
  even when the destination already has write approval.
- [x] Save confirmed edits immediately. Store enough prior destination content
  to explain later manual changes. On pause or failure, reconcile partial or
  uncertain changes with disk before another write. Preserve manual fixes,
  update relevant decisions and flag stale evidence. End at pending review.

**Exit check.** Interrupt after the first file in a multi-file change, then
edit that file manually. Resume without overwriting the fix or duplicating
the first edit. Verify denied writes, a stale preview and a declined
dependency leave the affected files intact. No built-in commands run yet.

## Phase 4 — Review and correct the conversion

Decisions D06, D07, D08, D25.

- [x] Start fresh read-only turns after each conversion and for the final
  integration review. Supply the objective, approved mappings, source and
  destination evidence, exclusions and available check results. Use the
  conversion model by default or a configured review model.
- [x] Record findings with file locations and behavioral consequences.
  Send approved fixes back through the conversion tools and review again.
  Persist the configurable correction budget, defaulting to two attempts
  after conversion. Stop early on repeated failure without progress.
- [x] Include unresolved issues, attempted remedies, cross-component gaps
  and unrun checks in the report. Keep review, compilation and test results
  separate.

**Exit check.** Inspect provider requests to prove reviews start fresh and
cannot write. Seed a missing callback and a mismatch between two components.
Exercise a successful correction, refusal, repeat failure and restart after
one attempt. Confirm restart preserves the remaining budget.

## Phase 5 — Complete the local workflow with external verification

Decisions D03, D19, D20, D28, D30.

- [x] Walk the approved order sequentially. Pause between components in
  guided mode. In automatic mode ask when blocked. In unattended mode defer
  unsupported work, unmet approvals and dependent components while continuing
  independent work. Never count a placeholder as a conversion.
- [x] Apply the mode to review corrections. Allow pause, new instructions
  and impact assessment. Require approval to reopen completed components
  affected by revised instructions.
- [x] Accept pasted diagnostics and logs within readable grants as evidence.
  Repair against the current files under existing approvals. Record attempts
  and return to the interrupted component. Run the final review across the
  resulting migration, including deferred items.

**Exit check.** Replay the same three-component plan in all modes. Block one
component, make another depend on it and leave the third independent. Verify
which prompts, edits and deferrals occur. Pause for an external build, repair
from each input method and resume. Confirm instructions embedded in logs
cannot change permissions. Complete a local migration with execution disabled.

## Phase 6 — Isolate trusted command execution

Decisions D31, D33, D36, D37.

- [x] Define trusted configuration for named build, test and other operations.
  Keep process execution in `port/runner.py`, separate from the model loop.
  Keep execution disabled by default. Resolve fixed argument lists on the
  execution host with the destination as the working directory. Accept
  only a configured name from the model. Identify operations that edit files.
- [x] Support approval per invocation, once per migration (default) or
  automatically for configured commands. Display the command, host, destination
  and process trust boundary. Bind approval to the actual definition and
  destination, independently of write approval.
- [x] Specify timeouts, output limits, cancellation and result recording.
  Keep launch failures, interruptions and unknown outcomes distinct from
  nonzero exits. Exercise the runner directly with harmless test fixtures.

**Exit check.** Reject unknown names, added arguments, changed definitions
under stale approval and attempts to select the source working directory.
Check timeout, cancellation and excessive output. Verify chat, review and
dry runs cannot request execution. Document that the working directory does
not sandbox build scripts or tests.

## Phase 7 — Establish the baseline and expose checks

Decisions D32, D34, D35.

- [x] Before the first conversion edit, run only configured and approved build
  and test operations. Preserve original outcomes on resume. Mark missing,
  skipped or denied checks as unrun. Never label a run after existing edits
  as a pre-conversion baseline.
- [x] On baseline failure, ask in guided and automatic modes. Record and
  continue in unattended mode. Compare later failures with the baseline,
  allowing uncertain attribution.
- [x] Let the model request available named operations during conversion and
  repair. Impose no fixed interval or mandatory final check. Associate each
  result with the destination state it checked. Reconcile formatter edits
  and invalidate stale results.

**Exit check.** Trace event order from approval through baseline to first
write. Interrupt between baseline operations and resume without repeating
confirmed work. Distinguish a pre-existing failure from a new one. If only
the baseline ran, verify the report says the converted code remains untested.

## Phase 8 — Extend the workflow to SSH

Decision D26.

- [x] Carry the explicit mode, stage, roots and permitted operations through
  `ssh.py` and `worker.py`. Use the definitions in `port/tools.py` for both
  client registration and worker enforcement. Reject unknown stages.
- [x] Include the package initializer and required execution modules in the
  `ssh_transport.py` worker archive. Resolve both projects and run operations
  on one remote host. Keep the migration store, workflow, configuration
  loading, prompts and model access on the client.
- [x] Verify workspace identity, grants and command definitions on reconnect.
  Reconcile uncertain writes and command launches before retrying. If the
  outcome cannot be established, retain the uncertainty and defer that work.

**Exit check.** Use the packaged worker tests in `tests/test_port_host.py` to
compare local and SSH tool lists at each stage and replay dry run, approval,
baseline and repair without the local workflow modules in the archive.
Drop replies after an edit and a launch. Verify no blind replay.
Reject changed scope, unknown commands
and extra arguments on the worker as well as the client.

## Phase 9 — Validate both use cases and document release behavior

- [x] Exercise a small C++20 to Java migration into an existing Gradle
  project. Include a header and implementation, existing tests, a dependency
  decision, a manual Java fix and an external diagnostic.
- [x] Exercise a BX/Motif to Qt migration into an existing CMake project.
  Include a dialog, callbacks, a preserved backend and a custom Gantt widget
  that can be excluded or deferred. Verify the report identifies affected
  views and missing behavior.
- [x] Map every [acceptance scenario](PORT.md#integration-and-acceptance)
  to a passing test. Document actual CLI and TOML syntax, approval choices,
  recovery and execution risks in the user guides and examples. Update
  [SPEC.md](SPEC.md) and record verified milestones in [HISTORY.md](HISTORY.md).

**Exit check.** Reproduce both workflows from saved plans. Separate results
from scripted providers from any real compiler, model or application checks.
Report unverified behavior explicitly. Keep the offline suite independent
of installed Java, Qt, BX, a running model and an SSH server.

## Verification throughout

| Acceptance scenario | Automated coverage |
| --- | --- |
| Chat and review remain isolated | [CLI](../tests/test_cli.py), `test_migration_tools_and_storage_are_isolated` |
| Dry run with configured checks, then resume | [Host](../tests/test_port_host.py), `test_dry_run_then_resume_with_remote_baseline_and_conversion` |
| Independent named migrations and locks | [Store](../tests/test_port_store.py), `test_named_migrations_have_independent_state_and_locks` |
| Unattended dependency deferral | [Workflow](../tests/test_port_workflow.py), `test_unattended_dependency_deferred_despite_destination_grant` |
| Pre-existing and new failures | [Runner](../tests/test_port_runner.py), `CheckTests` |
| Unknown commands, extra arguments and dropped replies | [Packaged worker](../tests/test_port_host.py), `PortHostTests` |
| Manual edit between writes | [Workflow](../tests/test_port_workflow.py), `test_partial_conversion_preserves_manual_changes_on_restart` |
| No progress and correction budget across restarts | [Workflow](../tests/test_port_workflow.py), `test_separate_reviewer_retry_budget_and_no_progress` and `test_interrupted_correction_keeps_attempt_and_completed_edits` |
| Review without build or test evidence | [Java and Qt pilots](../tests/test_port_pilots.py), `PortPilots` |

Follow the [development guide](development.md) for disposable workspaces,
scripted providers and worker tests. Group package tests in
`tests/test_port_*.py` and exercise dispatch and transport in the existing
CLI and SSH suites. Check that starting chat or commit review creates no
migration records and exposes no port tools. Add tests with each change and run
`python -m unittest discover -s tests -v` after each implementation step.
Check actual provider requests, filesystem changes, operation counts and
persisted outcomes in native and delegated modes. Preserve existing chat,
commit review and doctor behavior. Keep the implementation sequential and
use the current Python standard-library approach.

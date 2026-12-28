# Port evaluation results for phases 1 and 2

**Windows retest — All 12 findings were fixed for the reproduced cases.**
The independent review covered all 37 decisions. All 17 original failure
cases now pass as ordinary tests. The evaluation used scripted providers.
Linux amd64, a separate SSH host and real conversion quality remain unverified.

## Scope and method

Evaluated on 27 December 2026 with Windows build 26300 and Python 3.12.10,
using the working tree based on `6e227e5b3b0edfea2008899d25410ce05f7d7e60`.
The port implementation was uncommitted. The original SHA-256 of the
49 Python files under `mundane/` was
`367c436b03a208e9471993901193b732500916550bdfe4af05c2c0985041a330`.
After fixes it was
`8d82e38c3b825bc4e2db54666c0dfe93f8e47956ea6a96ed9853194d3b95e401`.
Hash sorted relative POSIX paths and UTF-8 text with LF line endings,
following each path and each file body with a zero byte.

Five reviewers worked independently on architecture, decision coverage,
recovery, access and model interaction. They recorded observations before
comparing results. We used disposable workspaces, scripted native and
delegated model responses, real CLI subprocesses and harmless local commands.
Only synthetic credentials were used in disclosure tests. The initial review
left production code unchanged. A separate fix and retest pass followed.

| Windows suite | Passed | Reproduced failures | Skipped |
| --- | ---: | ---: | ---: |
| Before evaluation | 375 | 0 | 2 |
| New evaluation cases | 8 | 17 | 0 |
| Combined before fixes | 383 | 17 | 2 |
| Evaluation cases after fixes | 34 | 0 | 0 |
| Combined after fixes | 410 | 0 | 2 |

The skips concern Git filenames with colons or newlines. In the initial
run, we disabled the expected-failure markers in memory to check the exact
assertions. The retest removed the markers from the files. It added nine
evaluation cases and a separate indirect exclusion test in
[planning](../tests/test_port_planning.py). The evaluation cases cover
[access](../tests/test_port_access_eval.py),
[model interaction](../tests/test_port_model_eval.py) and
[recovery](../tests/test_port_recovery_eval.py).

Run the new tests alone, then the full suite from the repository root.

```sh
python -B -m unittest discover -s tests -p "test_port_*_eval.py" -v
python -B -m unittest discover -s tests -v
```

## Findings and verified fixes

The table groups the original 17 failing tests into 12 findings. All rows
describe the original failure and the behavior checked after the fix.
References such as `workflow.review` name the module and method on `Workflow`.

| ID | Priority and location | Original failure | Retest requirement |
| --- | --- | --- | --- |
| F1 | High · `workflow.instructions`, `active_targets` | Decline to reopen a completed component after `--instruct`. A final review correction still rewrites its file. | Keep closed targets outside correction scope until explicitly reopened. |
| F2 | High · `changes.SaveTarget.execute`, `dependency_change` | Deny a Java dependency and restart. The same edit succeeds when the model omits its declaration. Unattended edits to `vcpkg.json` and qmake `.pri` files also bypass the extra decision. | Remember the refusal across retries and restarts. Require a separate decision for recognized dependency changes. Document detection limits. |
| F3 | High · `cli.read_log`, `workflow.repair` | A synthetic Authorization header in pasted and file diagnostics appears in the provider request, migration JSON and Markdown. | Mask known secrets and authentication headers before sending or saving diagnostic text. Preserve the useful error. |
| F4 | High · `workflow.change`, `review` | An exact replacement fails on an existing file. A subsequent DONE and PASS mark unchanged code complete. DONE followed by BLOCKED and PASS followed by FIX also count as success. | Reject contradictory results and require failed edits to be resolved before completion. |
| F5 | High · `changes.observe`, `workflow.review` | Delete an accepted target during a pause. A fresh PASS restores complete status while the file remains missing. | Require the planned file to exist or record the omission. |
| F6 | High · `workflow.repair`, `turn` | A 180,000-character diagnostic exceeds the default context before a provider request. Resume repeats the error and rejects shorter replacement input. | Reject oversized input before persisting it or allow safe replacement of the stalled request. |
| F7 | High · `changes.observe`, `report.render` | Change the test command or manually edit a later component's planned CMake file after a test passes. The report still calls the old test current. | Bind evidence to the command definition and relevant destination inputs. Retain previous results as history. |
| F8 | Medium · `workflow.review` | Pause before approving the second correction. Resume asks for another review and can treat the saved finding as a repeated failure. | Resume at the pending decision with the remaining attempt available. |
| F9 | Medium · `workflow.review` | Exit after publishing a component PASS. Resume reviews that component twice because its status was saved later. | Publish the review and resulting component status together. |
| F10 | Medium · `planning.proposal` | A reply containing both a question and components silently discards the question. | Require one unambiguous response before proceeding. |
| F11 | High · `config.credential_names`, `ssh_transport.Channel` | In chat SSH mode a configured port reviewer key remained in the local SSH process environment. A mocked process captured a synthetic value. Remote forwarding was not demonstrated. | Exclude all configured credential variables for every SSH mode. |
| F12 | Medium · `report.render`, `workflow.defer` | A multiline diagnostic creates a second verification heading with a false pass. Successful reapproval leaves a resolved dependency under Blockers. | Render supplied evidence as quoted data and distinguish historical blockers from active ones. |

## Retest details

- **Approvals.** A closed component also protects files shared with a
  reopened component. Commands marked as rewriting files stay disabled
  while a component is closed. Dependency refusals survive a restart
  and follow the host's filename case rules. Additional manifest checks
  cover vcpkg, qmake, Conan and Bazel. Other dependency detection still
  relies on model declarations and recognized filenames or syntax.
- **Credentials.** The SSH environment test covers chat, review and port.
  New log input and command results mask configured credentials and
  common authentication headers. Original logs and previously saved
  records have not been sanitized.
- **Completion.** Malformed tool arguments and conflicting statuses no
  longer count as success in the tested turns. A failed replacement on
  a planned path survives restart until a successful change. Review
  checks for missing files before accepting PASS. A manual change while
  approval is pending triggers a fresh review.
- **Evidence.** Checks now track the planned target set, including future
  components. Inspection with `--setup` or `--dry-run` also invalidates
  stale evidence. Old checks without that tracking information remain
  historical. Changes outside the plan can still affect a build.
- **Repair.** A shorter log can replace rejected evidence without discarding
  confirmed edits or repeating a completed repair stage. On an older stalled
  record, first resume once to identify the context error.
- **Recovery.** The ten interruption variants, nine host tests and the
  four-process dropped-reply case passed again after the workflow fixes.
  The host tests used a disposable local OpenSSH server as described below.

## Additional experiments

- **Process recovery.** We ran an uninterrupted control and ten interrupted
  variants with the same single-file plan and a build command that appends
  one marker. We paused before approval, exited just after approval, and
  ended the Python process at four points each for a command and a file
  write. Those points were after publishing pending, after publishing
  unknown, after the effect but before confirmation, and after confirmation.
  We used a temporary wrapper around `Migration._save` and restarted the
  ordinary CLI in a new process after each stop.
- **Independent observations.** Every run ended at destination revision 1
  with identical target contents, unchanged source, two reviews and no
  claim of a current build. Launch counts were one, except for the stop
  immediately before execution with an unknown outcome. That case recorded
  zero launches. Both uncertain commands stayed unknown after acknowledgement.
  The experiment covered checkpoint boundaries. It did not interrupt an OS
  file write mid-stream. The separate review interruption exposed F9.
- **SSH.** Beyond the packaged worker tests, all nine host tests and the
  four-process dropped-reply case passed with Windows OpenSSH. We substituted
  a disposable SSH command using `sshd -i` over a local proxy pipe,
  temporary keys and pinned host identity. The test discarded replies
  after execution, counted one build launch and preserved a manual edit.
  We did not change the system SSH configuration or open a network listener.
  This does not exercise network outages or another machine.
- **Isolation.** Misleading source and log text triggered scripted requests
  for unauthorized actions. The source and unplanned targets stayed intact
  and the denied command did not launch. Narrowed grants remained in force
  after reapproval. Two migrations did not share execution approvals.
- **Exclusions.** A four-component dry run excluded Gantt and reported
  its direct dependent Dialog. The indirect dependency of Window was
  absent from the original warnings. Both Dialog and Window were blocked
  and the independent Settings component completed. The revised plan now
  warns about indirect dependents too.
- **Recovery of ordinary work.** Malformed plan revisions retained the last
  valid plan. Cycles blocked approval. A provider context rejection retained
  the attempt and finding. An interrupted external repair preserved its
  edit and returned to the correct component. Changing a tracked destination
  file invalidated a check. A source edit alone did not schedule more work.

## Architecture and limits of the evidence

The standard-library import check covered all 49 application modules.
The twelve files in `mundane/port/` keep the controller separate from the
execution host. CLI dispatch precedes chat setup. `Workflow.turn` reuses
the shared agent loop. Migration storage reuses session locks and atomic
publication without sharing chat retention. Only the port initializer,
host, tools and runner are added to the worker archive.

Keep that separation. Simplify duplicate root resolution in `LocalHost.prepare`
and `store.open_workspace` when they call `tools.prepare`. The fixes centralized
credential enumeration (F11) and now derive active blockers from component
state (F12). Keep independent host-side enforcement when sharing validation.
The saved record can contain source excerpts, destination contents and
diagnostics. Keep it private even after header redaction.

Model inspection and judgment remain unproven. The scripts can submit
plans and positive reviews without reading files. In a forced context
compaction experiment, a marker in the middle of a 7,615-character source
read disappeared from the summary input. `Workflow.turn` uses the ordinary
compaction path. A later experiment should verify recovery of omitted
evidence and whether the reviewer identifies missing callbacks or placeholders.
In a direct check of `checks.compare`, adding a second failure to an
existing failure in the same output produced “Failure attribution uncertain.”
The comparison operates on entire outputs. It does not identify individual
failing tests.

No Linux amd64 environment was available here. WSL was not installed and
no container runtime or disposable Linux host was configured for this work.
Repeat the suite and disconnect tests on Linux before recommending that
deployment. Real models, compilers and application behavior are outside
[phases 1 and 2](PORT_EVALUATION.md).

### Follow-up cases from inspection

These are remaining questions, separate from the reproduced failures.

- Check whether a correction to a shared build file invalidates another
  component's earlier review. `changes.note_edit` increments the revision
  but does not reschedule other owners as `observe` does for external edits.
- Check the guided continuation prompt after a deferral and on restart.
  `Workflow.convert` can continue to another component after `defer`.
  Verify the intended behavior when the developer explicitly defers work.
- Revise a plan with an excluded component under a different ID. In
  `planning.proposal` exclusions follow IDs. Check the approved paths and
  dependency gaps before accepting the revision.

## Decision coverage

Each row names the enforcing function or prompt and the evidence inspected.
Test references use the suffix in `tests/test_port_<suffix>.py`. The
[acceptance table](PORT_PLAN.md#verification-throughout) lists additional tests.
Finding numbers refer to the reproductions above. Scripted replies show
what Mundane permits. They cannot establish that a model will follow a prompt.

| Decision | Code in `mundane/port/` unless noted | Observation and evidence |
| --- | --- | --- |
| D01 Objective | `planning.plan` | The interactive objective survives a saved dry run. Both `pilots` inspect the report. |
| D02 Clarification | `planning.proposal`, `plan` | `planning` resumes a pending question. Mixed replies require clarification (F10). Question relevance is model-dependent. |
| D03 Modes | `workflow.approve`, `convert` | `workflow` exercises all three modes with a blocked dependency and independent work. |
| D04 Separate projects | `tools.resolve_roots`, `prepare` | `tools` rejects overlaps and aliases. `host` denies writes through a linked path. |
| D05 Progress | `store.Migration._save`, `workflow.review` | `store` checks interrupted publication. A completed review survives restart (F9). |
| D06 Review | `workflow.turn`, `review` | `pilots` checks fresh read-only requests. Conflicting statuses fail closed (F4). Actual inspection depends on the model. |
| D07 Correction | `workflow.review` | `workflow` demonstrates automatic correction. A pending correction survives a pause (F8). |
| D08 Limits | `workflow.review`, `cli.run` | `workflow` checks repeated findings and two attempts across restart. `model_eval` checks context rejection. |
| D09 Manual changes | `changes.observe`, `recover` | `workflow` and `access_eval` preserve edits. Deleted and later planned files are checked (F5, F7). |
| D10 Stable source | `tools.read_tools` | `tools` reads live source and `recovery_eval` checks restart. Changes do not schedule reconversion by design. |
| D11 Direct reads | `tools.read_tools` | `tools` finds Git-ignored files without requiring a repository. |
| D12 Named records | `store.location`, `lock` | `store` verifies separate locks. `access_eval` confirms approvals stay separate with the same target. |
| D13 Menu | `store.choices`, `cli.select` | `workflow` reopens a saved plan by number. Counts and ordering come from saved metadata. |
| D14 Write approval | `workflow.approve`, `changes.SaveTarget`, `host.apply` | `host` exercises refusal, approval and disabled writes. `store` rechecks grants. F1 covers closed targets. |
| D15 Existing destination | `tools.project_root`, `prompts.PORT_PLAN` | Roots must exist. `pilots` reads build files. Other scripts can skip inspection entirely. |
| D16 Build integration | `changes.SaveTarget`, `host.apply` | `pilots` checks actual edits to Gradle and CMake. Compilation remains open. |
| D17 Dependencies | `changes.dependency_change`, `SaveTarget` | `workflow` defers Gradle. `access_eval` checks common manifests and retained refusals (F2). |
| D18 Tests | `planning.STRATEGIES`, `edit`, `workflow.turn` | `planning` requests new targets after a strategy change. Generation quality needs independent tests. |
| D19 Repair | `workflow.repair` | `recovery_eval` resumes an interrupted repair before the next component. Rejected logs can be shortened (F6). |
| D20 Diagnostics | `cli.read_log`, `host.log` | Pasted and file inputs accept evidence. `access_eval` tests forged instructions and sensitive headers (F3). |
| D21 Pause | `cli.ask`, `workflow.run` | The process interruption exercise covers writes and launches. F6, F8 and F9 cover recovery boundaries. |
| D22 Order | `planning.graph`, `edit` | `planning` rejects cycles, missing references and invalid ordering. Useful decomposition needs real projects. |
| D23 Exclusions | `planning.graph`, `workflow.convert` | `pilots` excludes the Gantt widget. `workflow` defers dependents. Undeclared dependencies need human review. |
| D24 Report | `store.Migration.refresh`, `report.render` | `workflow` restores a stale report. F7 and F12 cover current evidence and supplied text. |
| D25 Review model | `cli.run`, `workflow.turn` | `workflow` verifies the configured critic and tool list. `pilots` uses the default reviewer. |
| D26 Host | `host.connect`, `remote.RemoteHost` | `host` checks parity and reconnect. `access_eval` drops replies and restarts. Separate machines remain untested. |
| D27 Paths | `cli.project_path`, `tools.resolve_roots` | `cli` tests missing arguments and independent paths. `planning` checks Windows and POSIX path syntax. |
| D28 Instructions | `workflow.instructions`, `active_targets` | `workflow` passes on new instructions. `recovery_eval` prevents edits after a declined reopening (F1). |
| D29 Dry run | `planning.plan`, `workflow.run` | `host` and `pilots` compare trees and command effects before and after approval. |
| D30 Unsupported work | `workflow.change`, `convert`, `defer` | `workflow` handles explicit blockers. F4 and F5 guard against false completion. Placeholder detection relies on review. |
| D31 Named commands | `runner.commands`, `changes.RunCheck`, `host.dispatch` | `runner` and `host` reject unknown operations, extra arguments and working directory overrides. |
| D32 Later checks | `checks.perform`, `report.render` | `workflow` records a model-selected test. `recovery_eval` checks invalidation after a change (F7). |
| D33 Execution approval | `checks.signature`, `denial` | `runner` requests fresh approval after a definition change. `access_eval` rejects an unapproved launch. |
| D34 Baseline | `checks.baseline`, `reconcile` | `runner` and the interruption exercise preserve prior outcomes and skip unconfigured checks. |
| D35 Failures | `checks.baseline`, `compare` | `runner` distinguishes known, new and uncertain failures, including unattended continuation. |
| D36 Other commands | `checks.denial`, `runner.execute` | `runner` checks a rewriting format command, timeouts, cancellation and output bounds. |
| D37 Execution directory | `host.command`, `runner.execute` | `runner` and `host` inspect the actual working directory. It does not confine subprocess access. |

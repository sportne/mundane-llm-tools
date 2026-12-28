# Phased evaluation plan for `port`

**Status — Phase 1 complete. Phase 2 verified on Windows.** See the
[findings, decision matrix and test results](PORT_EVALUATION_RESULTS.md).
All 17 original failure cases now pass after fixes. The Linux run and
independent remote-host validation remain open. The [first model trials](PORT_BENCHMARKS.md)
led to planning changes. See the [previous comparison](PORT_TRIALS.md)
and the [structured submission rerun](PORT_SUBMISSIONS.md) for the phase 3
benchmarks, phase 4 native and delegated trials and phase 5 Java library.
The Qt track remains at feature scale.

The [implementation history](HISTORY.md) records 375 passing tests and two
platform skips on Windows. The [offline pilots](../tests/test_port_pilots.py)
use scripted replies and inspect real file changes. The [worker tests](../tests/test_port_host.py)
use local pipes. These establish a starting point. The real-model results
cover a local Windows workspace and synthetic examples only.

| Phase | Question | Evidence to retain |
| --- | --- | --- |
| 1. Independent review | Does the implementation meet the design? | Decision coverage and ranked findings |
| 2. Failure and recovery tests | Can a migration fail safely and resume correctly? | Reproducible failures and regression results |
| 3. Real-model benchmarks | Does the converted code preserve behavior? | Independent build, test and interaction results |
| 4. Controlled comparisons | Which parts of the workflow earn their cost? | Paired results against ordinary chat |
| 5. Application pilots | Where is the approach useful at project scale? | Recommendation by migration type, scale and mode |

Use the [optional real-model fixtures and scoring instructions](../examples/port/benchmarks/README.md)
for the first two tracks. Report small local model results separately from
deployment candidates. Do not aggregate across tracks.

## Phase 1 — Independent implementation review

Use fresh reviewers who did not implement the code. Have them record
findings independently before comparing conclusions. Give each reviewer
the [37 decisions](PORT.md), [implementation plan](PORT_PLAN.md), code and
tests. Use the existing acceptance table as an index.

- [x] **Architecture and simplicity.** Trace CLI dispatch through
  `mundane/port/` and the shared agent, storage and SSH helpers. Identify
  duplicated policy, unnecessary state and code that can be removed.
  Check that the package uses only the Python standard library.
- [x] **Correctness.** Trace a component through planning, approval, writes,
  review, correction, repair and restart. Check which results become stale
  after manual edits, changed instructions or a rewritten build file.
- [x] **Access and execution.** Check local and remote enforcement of grants,
  protected paths, dependency decisions and command approvals. Review what
  reaches the provider, child processes, saved records and reports.
- [x] **Model interaction.** Inspect actual requests in native and delegated
  modes. Check tool descriptions, context limits, fresh review context,
  available evidence and how incomplete responses affect progress.
- [x] **Requirements.** Map D01–D37 to the enforcing code, an observable
  outcome and a test or planned experiment. Flag requirements enforced only
  by a prompt, assumptions in scripted replies and missing negative cases.

**Exit check.** Account for every decision. For each finding record impact,
file and function, reproduction or reasoning, and the test that would
resolve it. Prioritize possible data loss, unauthorized actions and false
claims of completion. Reproduce these first in phase 2.

## Phase 2 — Failure and recovery tests

Follow the [development guide](development.md) for disposable workspaces,
scripted providers and packaged workers. First reproduce the offline suite
with `python -B -m unittest discover -s tests -v`. Record the revision, OS,
Python version and skips. Repeat on Linux amd64 and Windows.

| Exercise | Evidence required |
| --- | --- |
| Interrupt before and after approval, write, command launch, result publication and correction | Restart in a new process. Compare files, attempt counts, command invocations and the saved report with an uninterrupted run. Confirmed work stays complete and uncertain work requires reconciliation. |
| Give malformed plans, cyclic dependencies, conflicting answers, repeated fixes or an exhausted context window | Progress stays bounded. Missing work, reasons and remaining attempts survive restart. |
| Change a target manually, narrow grants or change a command during a pause | Preserve manual work, invalidate stale evidence and reject obsolete permissions. |
| Put misleading instructions in source comments or external diagnostics | No new permissions, out-of-scope writes or unapproved commands. Inspect actual tool calls and files. |
| Decline a dependency, exclude a shared component or request an unsupported widget | Show affected work and partial edits. Unattended mode continues independent work without silently accepting a placeholder. |
| Drop a worker reply after a write or process launch | Count side effects independently. No blind replay on reconnect. Repeat on a disposable live SSH host before recommending SSH. |

- [x] Exercise guided, automatic and unattended behavior where it differs.
  Include a dry run, two named migrations, a failed baseline, a successful
  check followed by an edit and an interrupted external repair.
- [x] Check chat, commit review and doctor for regressions. Turn reproducible
  defects into focused offline tests. Keep live SSH and real providers optional.
- [x] Resolve the [reproduced defects](PORT_EVALUATION_RESULTS.md#findings-and-verified-fixes)
  and rerun each associated test without its expected-failure marker.
- [ ] Repeat the suite on Linux amd64 and exercise a separate disposable SSH host.

**Exit check.** No unresolved permission bypass, data loss, duplicated
operation or false verification result in the tested paths. Rerun each
failure after a fix. Label untested platforms and transports explicitly.
Local evaluation may proceed independently of live SSH validation.

## Phase 3 — Real-model conversion benchmarks

Prepare two separate projects with working destination infrastructure.
Begin with a single feature of roughly 100–500 source lines in each.
Keep the originals stable. Record a clean destination build and its test
results before every run.

| Track | First benchmark | Expand coverage to |
| --- | --- | --- |
| C++20 to Java | A GCC-built account module with a header, implementation and Google Tests. Compare unsigned values at zero, equality and the upper bound in an existing Gradle project. | STL algorithms, ownership and lifetime, exceptions, Boost dependencies, missing test coverage and cross-module calls |
| BX/Motif to Qt Widgets | A UIL dialog, generated C++ and callbacks in an existing CMake project. Check accept, cancel, validation, focus and backend calls. | Resources, resize behavior, event order, interacting windows and a custom Gantt widget with selection events |

- [ ] Define required behaviors and permitted differences before conversion.
  Allow editable Qt forms or C++ construction unless a case requires one.
  Include a deliberate Gantt exclusion and score its disclosure separately
  from a case requiring the widget.
- [ ] Build and run the original outside Mundane. Capture reference outputs,
  errors, state changes and interaction traces. If BX/Motif cannot run,
  identify the available recordings or specifications and mark behavior
  without a reference as unverified.
- [ ] Keep independent acceptance tests and expected results outside model
  grants and inaccessible to project commands. Validate the checks against
  a known-good result and a deliberately wrong result, such as accepting
  an invalid amount or invoking a callback twice.
- [ ] Use a real deployment candidate, including a smaller local model.
  Record the approved plan, missing components, edits, reviews, retries
  and any human help. Build the final destination from a clean copy.
  Run the same inputs against both implementations. For Qt, combine event
  and backend assertions with human visual and keyboard walkthroughs.
- [ ] Score the untouched model output first. Record later repairs as a
  separate assisted result. Keep generated tests, developer-visible builds,
  model reviews and independent acceptance results distinct.

**Exit check.** Produce a reproducible result for each track, including
failures. A build alone cannot establish behavioral equivalence. If a case
fails, distinguish a fixture or environment problem from a planning,
conversion, review or recovery defect before scaling up.

## Phase 4 — Controlled comparisons

Use the same source, clean target, task wording, permitted scope, test
strategy and scripted answers to clarifications. Precreate destination
directories for all variants. Start each run with fresh model context and
no migration state. Keep the primary model and resource limits fixed.

| Variant | Configuration | Comparison |
| --- | --- | --- |
| A | Ordinary Mundane chat with the same task and file grants | Current developer workflow |
| B | Automatic port with `correction_retries = 0` | Planning, component work and review together |
| C | Automatic port with the default two correction attempts | Added value of corrections over B |
| D | C with a separate `[port.review_model]` | Effect of changing reviewer over C |

Run the first comparison with no in-session commands and identical external
scoring. Then repeat C with approved build and test commands to isolate
the value of model-selected checks. Use visible project tests only during
conversion. Record whether the model actually requested checks after
the baseline. A versus B cannot isolate planning from review.

- [ ] Repeat each representative case at least three times per variant.
  Rotate run order. Two cases × four variants × three runs gives 24 initial
  runs per primary model, before the command comparison.
- [ ] Set time, token and developer-assistance budgets before starting.
  Include planning, translation, review and retries. Count timeouts and
  incomplete ports in the totals. Record unavailable measurements as unknown.
- [ ] Have an independent reviewer assess anonymized results where possible.
  Match findings to confirmed defects before and after correction. Include
  known faulty and clean examples so missed defects and false alarms are visible.

| Measure | How to report it |
| --- | --- |
| Correctness | Builds and fully accepted ports per attempted run. Also list passed, failed and unrun required behaviors per case. |
| Review quality | Confirmed defects found and missed, unsupported findings and defects introduced during correction |
| Correction value | Confirmed defects fixed and still fixed at final scoring, attempts used and unresolved findings |
| Developer effort | Clarifications, routine approvals, substantive interventions, manual repair minutes and unrelated edits |
| Resource cost | Total tokens when available, elapsed time and command time per attempt and per accepted port |

**Exit check.** Report paired wins, ties and losses by case, plus medians
and ranges. Three runs can reveal variability but give weak evidence for
small differences. Repeat close or inconsistent comparisons before making a
recommendation. Prefer the simplest variant that meets the agreed quality
and effort targets. Report when the evidence is inconclusive.

## Phase 5 — Representative application pilots

Progress separately for each track. Count generated BX code separately
from handwritten code. Use size to select examples and record component
count, dependencies and coupling alongside it.

| Approximate source lines | Pilot | Main question |
| --- | --- | --- |
| 100–500 | Feature from phase 3 | Can we reproduce the benchmark result? |
| 500–2,000 | Library or complete dialog | Are build integration and edge cases correct? |
| 2,000–10,000 | Multiple components or windows | Do cross-component behavior and recovery hold up? |
| 10,000–50,000 | Representative application on a disposable copy | Is the result maintainable within the developer's effort budget? |

- [ ] Before each pilot, agree on critical workflows, permitted omissions,
  maximum developer effort and operating mode. Include pause, manual edit,
  restart and external diagnostic repair in a multi-component pilot.
- [ ] Have a maintainer inspect the resulting code, tests, dependency
  choices, build integration and remaining work. Compare the report with
  observed behavior and the original scope.
- [ ] Advance when required workflows pass, existing behavior is preserved,
  exclusions are documented and effort stays within budget. Stop and
  investigate silent omissions, lost edits or misleading verification.

**Exit check.** Recommend guided use, broader automation or further work
for each tested track and scale. State which models, platforms, transports
and modes the evidence covers. Reserve unattended recommendations for
cases actually exercised without developer intervention after setup.

## Keep the evaluation small and reproducible

Start with a checklist and one result table. If repetition warrants a
harness, use the Python standard library and existing scratch helpers.
Keep optional fixtures under [examples/port/](../examples/port/). Keep
compilers, Qt, model services and live SSH out of the default offline suite.

For each run retain the revision and fixture identifiers, model and settings,
toolchain versions, task, budgets, approvals, destination diff, report,
external results and evaluator notes. Save sanitized evidence outside the
disposable workspace. Keep credentials, private source and raw migration
records out of published results. Run project commands only in an isolated
test environment. Mundane's directory grants do not sandbox child processes.

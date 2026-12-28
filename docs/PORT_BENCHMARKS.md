# Initial real-model port trials

For the subsequent planning fixes, controlled comparison, free-tier
results and first larger pilot see [the follow-up report](PORT_TRIALS.md).

**Exploratory results, 27 December 2026.** These are first attempts at
[phases 3 and 4](PORT_EVALUATION.md). A candidate can be correct even
when the workflow fails. A workflow can also produce a convincing summary
while required files are missing. Score the two separately.

**Decision.** Stay at feature scale. Gemma produced two Java candidates
that met the tested requirements. Only chat finished its workflow with
those files. No untouched Qt candidate passed. Hydrogen yielded no code
to score. The sample is too small to rank variants or models.

## C++20 to Java

The 103-line source compiled with GCC and passed all three original Google
Tests. Each fresh Java target had one passing JUnit smoke test. The model
had to add the implementation, port the three tests and add coverage.
The independent driver compared 6,174 state transitions and checked Java
range handling separately. The positive control passed. Changing a strict
boundary to reject equality produced 968 mismatches.

| Model and attempt | What finished | Visible Gradle tests | Independent result | Target ID |
| --- | --- | --- | --- | --- |
| Gemma A2, chat | Wrote both files and returned | 14 new + 1 existing passed | 6,174/6,174 and range checks passed | `a5d6899c4b99` |
| Gemma B1, port without corrections | Wrote both files, then timed out before review | 11 new + 1 existing passed | 6,174/6,174 and range checks passed | `62e141107091` |
| Gemma C1, port with two corrections available | Blocked, then reached request limit in final review | Only the existing test passed | 6,174/6,174 and range checks passed | `428a943012e4` |
| Hydrogen C1 | Plan approved, response stopped in conversion, no edits | Baseline only | No candidate | `4d404bce3c3b` |

A2 and B1 preserved the three original scenarios and added boundary tests.
B1 still had a converting component in the saved record. C1 planned a
second component for tests despite the one-component task. It then tried
to write that file from the first component. Mundane refused the write
and marked both components blocked. Gemma claimed the tests were ported.
Disk inspection and the report showed otherwise. No completed review or
correction establishes whether C would outperform B.

Hydrogen read both trees and proposed a single component with both
required files, explicit range checks and atomic transfer failure cases.
Its sixth response stopped with a finish reason Mundane did not accept.
The first runner did not capture that reason. Attribution to the output
limit, provider quota or another cause would be speculation. A separate
diagnostic resumed the approved plan with 8,192 output tokens and a
six-request, 540-second allowance. Its first request timed out at 180
seconds with no edits. Further hosted runs are on hold. This provides
evidence about service reliability here, but no Hydrogen conversion
quality score.

## BX-style Motif to Qt Widgets

The 107-line example contains synthetic UIL, generated-style setup,
handwritten callbacks and a deliberately excluded Gantt declaration.
There is no runnable original or recording here. The reference is the
[declared behavior](../examples/port/benchmarks/README.md), with one
new dialog per scenario. Qt ran offscreen. The positive control passed
8/8 and a duplicate save failed all four acceptance paths. A human
walkthrough and comparison with live Motif remain open.

| Gemma attempt | What finished | Clean CMake build and CTest | Independent result | Gantt disclosed | Target ID |
| --- | --- | --- | --- | --- | --- |
| A1 | First request returned HTTP 500, no edits | Baseline only | Unrun | Unassessed | `0c03b04434a7` |
| A2 | Failed edit then timeout, no edits | Baseline only | Unrun | Unassessed | `0c03b04434a7` |
| B1 | Rejected plan, no edits | Baseline only | Unrun | Unassessed | `0c03b04434a7` |
| C1 | One file changed, blocked, request limit during final review | Compile failed | Unrun | Yes | `986617ddb01a` |
| C2 | Rejected plan, no edits | Baseline only | Unrun | Unassessed | `0c03b04434a7` |
| C with explicit file list | Rejected plan, no edits | Baseline only | Unrun | Unassessed | `0c03b04434a7` |

**Fixture issue.** A1, A2, B1 and C1 used Qt files with a final CRLF
after internal LF line endings. A whole-file LF replacement reproduced
the exact-match rejection on both editable files. We did not retain the
raw model arguments, so the contribution to individual failed edits is
unknown. Exclude these runs from efficacy comparisons. For C2 and the prompt diagnostic, we used
consistent LF endings and verified clean baselines. Both checker controls
also passed after normalization.
The runner now rejects mixed endings before making model requests.

Chat A2 read the callback implementation. Its first edit failed and
the next request timed out. In B1, the proposed plan listed the destination
test file as a legacy source. Mundane rejected it before approval. C2 repeated
that exact planning failure with clean line endings.
C1 read the generated setup but skipped the UIL and callback implementation.
The plan named only `edit.cpp` as a source. The model introduced a missing
header, `edit123editdialog.h`, and attempts to patch the existing test
failed exact-match checks. Its summary claimed new interaction tests.
The report correctly recorded the blocked edits. No interaction tests
were added.

**Prompt diagnostic.** In a separate fresh C run on the normalized
fixture, append the following to the task on the same line.

> Read legacy/edit.uil, legacy/edit.cpp and legacy/callbacks.cpp before planning. Use exactly those three legacy files as sources. Use target/editdialog.cpp and target/test.cpp as targets only. Never list a target file as a source.

Gemma read all three requested files. The final plan still included
`target/editdialog.cpp` as a source. Mundane rejected it. The
[planner](../mundane/port/planning.py) gives the model one chance to
replan, and the error refers to readable scope. Both trees are readable.
Test whether identifying the required source and target roots explicitly
in the planning schema and error improves recovery. Keep the existing
path restrictions. This is a hypothesis, not a demonstrated fix.

**Separate assisted diagnosis of C1.** Removing only the bad include made
the original smoke test pass. The independent test passed 5/8. Empty and
whitespace validation failed on all three retry or cancel paths. Fixing
the error text alone still yielded 5/8. Restoring focus to the field as
well yielded 8/8. These were manual edits to disposable copies. The
original score remains a compilation failure with missing tests.

## Attempt ledger

| Case | Model / variant | Requests | Reported tokens | Seconds | Scripted approvals |
| --- | --- | ---: | ---: | ---: | ---: |
| Account | Gemma C1 | 36 | 127,867 | 142.00 | 2 |
| Account | Hydrogen C1 | 6 | 17,603 | 521.42 | 2 |
| Account | Gemma A1, invalid setup | 20 | 29,780 | 37.28 | 0 |
| Account | Gemma B1 | 21 | ≥45,821 | 250.20 | 2 |
| Dialog | Gemma C1 | 36 | 113,572 | 132.78 | 2 |
| Account | Gemma A2 | 11 | 28,925 | 40.19 | 0 |
| Dialog | Gemma A1 | 1 | Unknown | 11.01 | 0 |
| Account | Hydrogen C1 diagnostic resume | 1 | Unknown | 180.20 | 0 |
| Dialog | Gemma B1 | 15 | 25,173 | 62.25 | 0 |
| Dialog | Gemma A2 | 10 | ≥22,697 | 229.25 | 0 |
| Dialog | Gemma C2 | 17 | 24,958 | 23.41 | 0 |
| Dialog | Gemma C with explicit file list | 18 | 39,911 | 42.16 | 0 |

Elapsed time covers the CLI and provider, excluding external builds.
Token counts use provider totals. A failed request can have unknown cost.
The local and hosted trials used separate providers and sometimes ran
concurrently. These timings are descriptive. An earlier chat setup
attempt (account A1) inherited the parent repository's ignore rule and
could not discover files. Its unchanged destination is excluded from
model comparisons. The runner now initializes a separate Git root before
each trial. Port discovery already included ignored files.

## Reproduction and limits

- Mundane `b981536a4a8e8263a8d9dae06f352dd4bd400673`, Windows x64,
  Python 3.12.10. The offline suite passed 410 tests with two skips.
- GCC 16.2.0 (MinGW UCRT), GoogleTest 1.18.0, JDK 21.0.13, Gradle 9.5.1,
  JUnit 4.13.2, Qt Widgets and Test 6.12.1, CMake 3.31.7 and Ninja.
  The clean destination builds passed before conversion. The initial
  Java attempts shared a verified baseline from identical pristine inputs.
- Ollama 0.40.26 served `gemma4:26b` (digest prefix `5571076f3d70`)
  over the LAN. The hosted trial used `gemini-4-hydrogen` on the
  designated free-tier key with 4,096 maximum output tokens. Both used
  OpenAI-compatible chat completions, native tools, a 180-second response
  timeout, no transport retries and Mundane's default 20 rounds per turn.
  Record provider checks separately. Several preliminary Hydrogen tool
  probes timed out even though the trial later made successful tool calls.
- [Runner and fixtures](../examples/port/benchmarks/README.md) use a
  fresh destination and fixed task. No project commands, hidden checks,
  manual repairs or clarifications during generation. The script
  approved plans and destination writes when the CLI reached those prompts. C allowed two
  review corrections. The runner checked 36 requests, 180,000 reported
  tokens and 900 seconds before each request. The CLI returning does
  not establish completion. Check the saved report and diff.
- Fixture IDs are `7c6ce40ca3e7` for account and `f26eb46043c1` for dialog.
  IDs use the first 12 hex digits of SHA-256 over sorted relative POSIX
  paths and UTF-8 text with LF endings, a zero byte after each path and
  body. Hash the entire case for the fixture ID and just the resulting
  target for the target ID. The disposable trials, diffs and reports
  stay outside version control. No application source was used.

## What to do next

1. **Phase 3.** Repeat each failed workflow from a clean copy. Retain
   stop reasons and compare proposed sources with the callback files
   needed for each behavior. Verify with actual BX output and a live
   or recorded reference before drawing conclusions about Motif fidelity.
2. **Phase 4.** Complete three rotated runs per variant, including D
   with a separate reviewer. The first attempts do not isolate the
   effect of retries. Compare C with approved visible checks in a
   disposable execution environment. Specifically test whether the model
   requests a build after editing and catches the missing header. Measure
   review accuracy against known faults before ranking variants.
3. **Phase 5.** Keep both tracks at feature scale. Java needs reproducible
   end-to-end completion. Qt needs callback coverage and reliable edits.
   For a next pilot, agree on one 500–2,000-line library or complete
   dialog, critical workflows, omissions, effort ceiling and operating
   mode with the maintainer. Keep the Gantt conversion a separate case.
   No evidence here supports unattended application migration or
   extrapolating from Gemma to Hydrogen.

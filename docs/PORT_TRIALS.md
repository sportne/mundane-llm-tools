# Port evaluation after the planning changes

This historical comparison predates the three submission tools. See the
[structured submission rerun](PORT_SUBMISSIONS.md) for current results.

**27–28 December 2026, Windows x64.** Qwen 3.8 27B produced Java
files that passed both external checks in **6 of 9** port attempts and
Qt files in **1 of 9**. Requiring the workflow to finish as well reduces
Java to **2 of 9** and leaves Qt at **1 of 9**. These are synthetic
features. Keep developer review, independent tests and clean builds.
The free-tier Hydrogen sample is too small to estimate its success rate.

## Phase 3 — Can the model produce working code?

See the [initial trials](PORT_BENCHMARKS.md) and [fixture instructions](../examples/port/benchmarks/README.md).
We scored each untouched candidate even when the workflow stopped.
Assisted results are separate. The visible suite includes the generated tests. The
independent driver compiles the implementation against a clean contract.
Neither driver was available in the model's file grants.

- **Java.** All three native Google Tests and the original Gradle smoke
  test passed. A full independent pass requires 6,174 matching transitions
  and rejection of out-of-range Java values. The deliberately wrong
  equality control differed on 968 transitions. C2 and D1 both
  accepted a negative amount. D1's visible tests passed. A failed range
  assertion stops the driver before a full trace comparison.
- **Qt.** All eight specified offscreen interactions must pass, including
  keyboard acceptance and cancellation, validation, focus and exactly
  one save. Calibration revealed the driver read the result before
  an animated shortcut completed. After a 250 ms wait the same
  candidate scored 8/8 instead of 4/8. The good and duplicate-save controls then
  scored 8/8 and 4/8. This change preceded the comparison. The example has
  38 UIL lines, 28 generated-style setup lines, 38 callback lines and
  three excluded Gantt lines. Each passing implementation scored 8/8. Failed builds left the interactions unrun.
  No live Motif reference, visual walkthrough, actual BX layout or Gantt
  implementation was available. The specification excludes the Gantt.

### Planning and reporting

The planner now shows a JSON example using the actual two roots,
distinguishes context from changes, and returns the offending component,
field and expected prefix on the single retry. A short rejected plan is
included as data. Invalid paths still fail closed. **15 of 18** local
port runs reached an approved plan. All seven approved Qt plans listed
the UIL, generated setup and callbacks. No run stopped on a destination
path in sources. Java D2 had an invalid description, Qt B2 invalid JSON
and Qt D1 missing source paths. A separate Gemma calibration still
omitted a callback and timed out. The model and settings changed since
the first trials, so this does not isolate the prompt's effect.

The matrix accepted a leading `DONE:` as well as `DONE`. After the
matrix and command comparison we also allowed a single trailing period.
Replaying the saved blocked or unresolved reasons identified seven
`DONE.` and two `PASS.` replies in the matrix, plus one of each in the
command runs. This only establishes that the parser now recognizes them.
We did not revise any completion counts. Preambles, conflicting markers
and missing explanations remain invalid. Descriptions now tolerate line
wrapping and tabs. We did not retain the exact invalid D2 description,
so its cause remains uncertain.

### Hosted check on the designated free-tier key

| Hydrogen attempt | Requests | Known tokens | Seconds | Outcome |
| --- | ---: | ---: | ---: | --- |
| Account C | 3 | ≥2,264 | 733.95 | 540-second timeout, no edits |
| Fresh C with low reasoning effort | 8 | ≥21,270 | 575.53 | Both files saved, HTTP 503 in review |
| Resume after cooldown | 1 | Unknown | 0.58 | HTTP 429, stopped all hosted calls |

The second candidate (`bf9a380dfa05`) passed 11 new JUnit tests, the
smoke test and all independent checks. There was no completed migration
or hosted comparison. For `gemini-4-hydrogen` the low-effort trial used
a 65,536-token context, 12,288 maximum output, at least 40 seconds between
request starts, no automatic retries and a shared allowance of 15 requests,
120,000 reported tokens and 3,000 seconds including the resume. Usage
missing from failed requests is unknown. No paid fallback. The 429 alone
does not identify the exhausted limit. See Google's [rate limits](https://aistudio.google.com/docs/rate-limits)
and [reasoning settings](https://aistudio.google.com/docs/openai).

## Phase 4 — Same tasks with four configurations

**A** is ordinary chat. **B** uses automatic port with zero review
corrections. **C** allows two. **D** uses C with Gemma reviewing.
Each row aggregates three attempts. “Both” requires a changed test file,
a passing clean visible suite and independent success. It cannot detect
vacuous assertions. “Finished” requires a normal chat return or completed
components and integration review. Approvals count the plan and destination.
The second number under reviews counts correction cycles and excludes
edits during conversion.
Paired comparisons use “Both” within each round. Ties include shared failures.

### Account

| Variant | Approved plans | Built and passed visible tests | Independent pass | Both | Both + finished | Median seconds (range) | Median tokens, thousands (range) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | — | 1 | 3 | 1 | 1 | 50 (39–65) | 26 (24–33) |
| B | 3 | 3 | 3 | 3 | 1 | 68 (65–104) | 68 (61–85) |
| C | 3 | 2 | 2 | 2 | 0 | 94 (83–144) | 76 (73–97) |
| D | 2 | 2 | 1 | 1 | 1 | 70 (60–108) | 46 (36–72) |

- B versus A had 2 wins, 1 tie and 0 losses.
- C versus B had 0 wins, 2 ties and 1 loss.
- D versus C had 0 wins, 2 ties and 1 loss.

| Run | Requests | Tokens | Seconds | Approvals | Reviews / attempts | CLI or component | External result | Target ID |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| A1 | 7 | 23,644 | 50.2 | 0 | 0 / 0 | Returned | Visible suite failed | `d4f758b9ea1c` |
| A2 | 9 | 33,171 | 64.9 | 0 | 0 / 0 | Returned | Checks passed | `ed75968ebd3d` |
| A3 | 8 | 25,735 | 39.0 | 0 | 0 / 0 | Returned | Visible suite failed | `33741500c423` |
| B1 | 18 | 68,216 | 65.2 | 2 | 1 / 0 | Blocked | Checks passed | `41e71ccf66f2` |
| B2 | 26 | 85,188 | 104.4 | 2 | 2 / 0 | Complete | Checks passed | `3965d91d1d97` |
| B3 | 19 | 61,087 | 67.6 | 2 | 1 / 0 | Blocked | Checks passed | `02644e4d36b0` |
| C2 | 24 | 76,053 | 83.3 | 2 | 1 / 0 | Blocked | Range + test failures | `d7514aad263a` |
| C3 | 24 | 96,882 | 143.6 | 2 | 1 / 0 | Blocked | Checks passed | `b8db536b3ba6` |
| C4 | 20 | 73,030 | 93.8 | 2 | 1 / 0 | Blocked | Checks passed | `8e6f6f4d13b4` |
| D1 | 18 | 46,340 | 60.4 | 2 | 1 / 0 | Blocked | Range failure | `9eb8da46b658` |
| D2 | 11 | 36,451 | 69.7 | 0 | 0 / 0 | Stopped | Invalid plan | Unchanged |
| D3 | 23 | 71,781 | 107.8 | 2 | 2 / 0 | Complete | Checks passed | `258a597a5229` |

### Dialog

| Variant | Approved plans | Built and passed visible tests | Independent pass | Both | Both + finished | Median seconds (range) | Median tokens, thousands (range) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | — | 0 | 0 | 0 | 0 | 104 (102–132) | 18 (18–103) |
| B | 2 | 0 | 0 | 0 | 0 | 109 (38–176) | 61 (25–130) |
| C | 3 | 1 | 2 | 1 | 1 | 289 (114–314) | 174 (72–242) |
| D | 2 | 0 | 0 | 0 | 0 | 160 (37–201) | 100 (25–109) |

- B versus A had 0 wins, 3 ties and 0 losses.
- C versus B had 1 win, 2 ties and 0 losses.
- D versus C had 0 wins, 2 ties and 1 loss.

| Run | Requests | Tokens | Seconds | Approvals | Reviews / attempts | CLI or component | External result | Target ID |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| A1 | 15 | 102,712 | 131.5 | 0 | 0 / 0 | Returned | Build failed | `18c9072b8b7b` |
| A2 | 4 | 17,565 | 104.2 | 0 | 0 / 0 | Stopped | Reply truncated | Unchanged |
| A3 | 4 | 17,637 | 102.2 | 0 | 0 / 0 | Stopped | Reply truncated | Unchanged |
| B1 | 24 | 130,227 | 175.7 | 2 | 2 / 0 | Unresolved | Build failed | `0f81c9f4d0b1` |
| B2 | 8 | 24,577 | 37.8 | 0 | 0 / 0 | Stopped | Invalid plan | Unchanged |
| B3 | 14 | 60,547 | 109.0 | 2 | 1 / 0 | Blocked | Build failed | `2ed957a2fbd3` |
| C2 | 31 | 241,841 | 314.4 | 2 | 2 / 0 | Unresolved | Visible suite failed | `98fbf24d7b7b` |
| C3 | 31 | 174,371 | 288.8 | 2 | 3 / 1 | Complete | Build failed | `05e4df20cc97` |
| C4 | 16 | 71,961 | 114.4 | 2 | 2 / 0 | Complete | Checks passed | `ccb19eee71fa` |
| D1 | 8 | 24,704 | 37.1 | 0 | 0 / 0 | Stopped | Invalid plan | Unchanged |
| D2 | 24 | 108,579 | 200.6 | 2 | 1 / 0 | Blocked | Build failed | `c6dda523907b` |
| D3 | 23 | 100,290 | 160.3 | 2 | 1 / 0 | Blocked | Build failed | `b986b5b36aa6` |

### What changed the outcome?

- Java chat A1 wrote a wrong balance expectation and A3 tried to use
  Account as a Runnable. Both implementations passed the independent
  checks. Conversely, C2's reviewer mentioned a real range problem while
  leading with a positive verdict. A review verdict is weak evidence.
- Qt A1, B1 and D2 called a nonexistent `setDefaultButton`. D3 used
  `QDialog::aboutToShow`. B3 and C3 missed a lambda capture. C3 was
  marked complete despite the compiler error. Its final review triggered
  the only correction cycle across the matrix and fixed an invalid
  `QEvent::Key` in the generated tests. C2 passed the independent checks
  but failed to compile its QSignalSpy test. C4 included two assertions
  with `|| true`. Its behavior passed despite those weak tests.
- Three observations per arm cannot establish that more corrections,
  another reviewer or the port workflow improves outcomes. The lowest
  measured Java cost per candidate passing both checks was B at 79 s
  and 71,497 tokens, compared with A at 154 s and 82,550, C at 160 s
  and 122,982 and D at 238 s and 154,572. Qt C used 718 s and 488,173
  tokens for its one pass. Totals include failed attempts.

### C with model-selected visible commands

For six additional trials the CLI had a build and a test command, each
approved once per migration. All 12 baselines passed. A local wrapper
inspected the destination hash and waited for code inspection before
running changed code in a fresh copy. No evaluation hints or edits were
supplied. Times include those waits. The published runner leaves command
execution off. Use the visible commands in the fixture instructions in an
isolated environment to repeat this comparison.

| Case | Run | Requests | Tokens | Seconds | Baseline + later command seconds | Checks after baseline | External result | Target ID |
| --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| Java | C1 | 26 | 103,099 | 105.88 | 12.2 + 14.9 | Test passed | Both passed | `f48794e186f9` |
| Java | C2 | 34 | 254,734 | 263.95 | 13.4 + 22.2 | Build passed, test failed | Test compile and range failures | `7f297aa93bf6` |
| Java | C3 | 20 | 81,291 | 178.47 | 13.4 + 100.1 | Build and test passed | Both passed | `5322a7ddaf21` |
| Qt | C1 | 8 | 33,056 | 121.64 | 12.1 + 0 | None | Reply truncated | Unchanged |
| Qt | C2 | 34 | 314,344 | 428.59 | 11.3 + 55.5 | Build failed then passed, tests failed twice | Both passed on final files | `21d84452049b` |
| Qt | C3 | 8 | 33,275 | 128.34 | 11.9 + 0 | None | Reply truncated | Unchanged |

Java again scored 2/3 and Qt 1/3. Neither track finished a full workflow
with commands. Paired against C without commands, Java had no wins or
losses, Qt one win and one loss. Median time and tokens were 178 s and
103,099 for Java, 128 s and 33,275 for Qt. The two early Qt stops
depressed those medians. Cost per passing output was 274 s and 219,562
tokens for Java and 679 s and 380,675 tokens for Qt.

The Qt compiler caught `select()` and Qwen replaced it with `selectAll()`.
After later test failures the model removed keyboard and focus coverage.
External scoring passed on the final files, with no final in-session
retest. Java C2 changed tests repeatedly and left an invalid test class
and a negative-amount bug. Keep independent acceptance tests outside
the model's writable scope.

### Fresh checks after the parser and review prompt changes

Two additional C runs with the same limits are separate from the
comparison. Both produced approved plans and two destination files.
The Java run (`bbb788f03ee6`, 25 requests, 93,760 tokens, 113.59 s)
passed 11 new tests, its smoke test and all independent checks. The
component's `PASS.` was accepted. Integration remained unresolved because
the verdict followed a long preamble. The Qt run (`4b803bacd822`,
19 requests, 87,521 tokens, 195.09 s) called `accept()` from a lambda
without capturing `this`. Both builds failed. Reviewers missed the
defect, but a preamble and a repeated verdict left both reviews
unresolved. Accepting arbitrary verdicts anywhere in prose would turn
this example into a misleading completion.

## Phase 5 — Two-component Java pilot

The pilot used a synthetic 505-line scheduled-payment library. No private
application or maintainer-approved pilot scope was available. It has
274 implementation and header lines and 231 test lines. The 103-line
account case supplies the first component. Book depends on Account and
adds ordered scheduling, daily limits, atomic transfers, freeze, close,
cancellation and receipt snapshots. No omissions or infrastructure
changes were permitted. The original passed all 18 Google Tests and the
combined Gradle baseline passed its smoke test. The settlement driver
repeated 2,480 C++ states deterministically. Delaying due payments by one
day changed 1,256 states.

The first run used automatic C, 65,536 context, 8,192 output tokens,
100 requests, 800,000 reported tokens, 2,400 seconds and no developer
intervention after the scripted approvals. Both components were planned
in order, wrote only their four approved files and received component
passes. Java used the existing interfaces and standard collections,
including a TreeMap for payment ID ordering. All three account and 15
settlement scenarios had corresponding JUnit methods. The integration
review hit the response length limit. The compile succeeded.

**Untouched result** (`c0b89fe5e17d`, 44 requests, 370,417 tokens,
425.41 s). Gradle passed 37/40 tests. Three additional generated tests
were wrong. One treated a balance one below the maximum as having room
for four, one expected a payment on an empty day and one expected a
snapshot it had explicitly cleared to retain its contents. A diagnostic
comparison of the output emitted before Java's range assertions failed
showed all 6,174 account and 2,480 settlement states matched the C++
reference. Both independent checks still failed. The generated code
accepted −1 for deposit, withdrawal, transfer, credit, debit and
scheduling, and accepted 4,294,967,296 for scheduling.

The account reviewer explicitly described the negative deposit bug
under a `Fix:` heading after a leading `PASS`. Java C2 had the same
contradiction. The revised parser rejects both saved replies as
unresolved and the prompt asks for one verdict covering the entire
review. This narrow guard cannot detect all contradictory prose.
The change was made after the untouched run started.

**Assisted repair.** After saving the original workspace I reopened the
migration using `--resume trial --repair -` with the three Gradle failures
and observed range results. Integration review depended on repair review
returning.
This is one diagnostic intervention, zero manual source or test edits,
no hidden driver code and a separate budget of 45 requests, 450,000
reported tokens and 1,200 seconds.

The repair (`aa7d98c30ac9`, 18 requests, 220,496 tokens, 202.12 s)
fixed the range guards, empty-day test and snapshot test. It replaced
the incorrect deposit of four with two. The available capacity was still
one. Both independent suites passed including all range checks, but only
39/40 Gradle tests passed. The model stopped before finishing repair
review. The assisted output did not meet the acceptance criteria.

**Manual recovery.** I kept a separate copy, used `/pause` at the
reapproval prompt and edited one assertion in the disposable generated
AccountTest. Changing the successful deposit from two to one took less
than a minute of editing. That copy (`417269f1acbd`) passed 40/40 tests,
both traces and the Java-only assertions. No implementation edits were
needed. The passing test count includes 17 account tests, 22 book tests
and one existing smoke test.

On restart Mundane recorded the exact manual diff, reopened Account for
review and preserved the edit. The repair review still hit the output
limit at 16,384 tokens (5 requests, 65,441 tokens, 169.03 s). A last
local attempt requested low reasoning effort with 8,192 maximum output
and also stopped on length (6 requests, 61,299 tokens, 97.28 s).
The two restarts shared a ceiling of 42 requests and 540,000 tokens.
Neither reached integration review. Both target trees remained identical
to the passing manual copy. This was a manually assisted code pass with
an incomplete workflow.

### Decision by track

Use the Java tool in guided mode for small, independently testable
components. Treat the two-component result as evidence that diagnostics
and manual edits can help. Require independent boundary tests and a
clean build before handing off a port. For Qt, keep trials at dialog
scale with compiler feedback, explicit backend checks and a human
keyboard and layout walkthrough against real BX output. The synthetic
exercise does not justify scaling to a Gantt widget or multiple windows.

Before trying 2,000–10,000 lines, reproduce the library result within
an agreed developer effort budget, obtain a maintainer's acceptance of
the test changes and resolve the recurring review failures. The study
does not support changing the default retry count or choosing a more
expensive reviewer.

## Reproduction and limits

- Working tree based on `b981536`, Python 3.12.10, local Windows workspace,
  GCC 16.2.0 MinGW UCRT, GoogleTest 1.18.0, JDK 21.0.13, Gradle 9.5.1,
  JUnit 4.13.2, Qt Widgets and Test 6.12.1, CMake 3.31.7 and Ninja.
  All benchmark-only tools are optional. The offline suite ran 417 tests
  with two platform skips and no failures.
- Ollama 0.40.26 on the LAN, OpenAI-compatible native tool calling,
  `qwen3.8:27b` (`aaee06c39dcf`) and D reviewer `gemma4:26b`
  (`5571076f3d70`). Use `max_output_tokens = 8192`, 32,768 context,
  20 rounds per turn, 180 seconds per response and zero transport retries.
  Supply `--requests 60 --tokens 320000 --seconds 900` to the
  [trial runner](../examples/port/benchmarks/trial.py). Limits are checked
  before starting a request. Reported tokens include repeated input.
  Times exclude fresh baseline preparation and external scoring.
- Fresh contexts, baseline builds, the same task, automatic mode with
  extended tests, no developer clarifications or manual repairs. Chat
  had the same trees and task. Each arm received three attempts per case.
  Order was CABD, ABDC, BDCA, alternating which case went first. C4
  replaced C1 in round one after the colon fix. The excluded Java C1
  passed both checks but lacked a leading status (24 requests, 78,573
  tokens, 94.59 s). Qt C1 stopped on `DONE:` and failed compilation
  (23 requests, 136,427 tokens, 185.62 s). Do not count calibration
  or replacement runs as additional paired observations.
- Fixture IDs are `7c6ce40ca3e7` (account), `ace22f80472a` (dialog)
  and `73057598e3f9` (settlement overlay). Hash each case separately.
  IDs are the first 12 hex digits of SHA-256 over sorted relative POSIX
  paths, a zero byte, UTF-8 content with LF endings and another zero byte
  per file. Target IDs cover only the destination before building. Raw
  workspaces, model responses and reports stay under ignored scratch paths.
- Independent checks are deterministic programs. There was no blinded
  human panel, full review accuracy study, Linux run, live SSH, production
  application or maintainer sign-off. Do not extrapolate local outcomes
  to hosted models. No track has evidence for unattended migration.

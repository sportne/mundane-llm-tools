# Structured port submissions — 28 December 2026

**Use native calls with approved build and test commands for small Java
ports. Keep independent checks.** All three such Java runs finished and
passed both external checks. The comparable native runs without commands
passed twice, as did ordinary chat. With three runs per configuration,
this is a practical choice for the next trial, not an estimate of a
general success rate.

**Keep Qt at dialog scale.** No Qt run passed both layers. Three
implementations passed the eight independent interactions, but each
had a failing generated suite. Do not use a completed migration as a
release criterion on either track.

## What changed

The [three stage tools](PORT.md#how-a-model-finishes-a-stage) report
plans, conversion outcomes and review findings through the shared tool
loop. Developer approvals are unchanged. A rejected submission gets
feedback, a text answer cannot advance the stage, and a nonempty findings
list triggers the existing correction policy.

| Native port, no commands | [Previous trials](PORT_TRIALS.md) | This run |
| --- | ---: | ---: |
| Approved plans | 15/18 | 18/18 |
| Finished component and integration reviews | 4/18 | 9/18 |
| Java passing both external checks | 6/9 | 3/9 |
| Qt passing both external checks | 1/9 | 0/9 |
| Finished and passing both checks, Java | 2/9 | 3/9 |
| Finished and passing both checks, Qt | 1/9 | 0/9 |

Thirteen plans went through on the first submission. The other five
succeeded on the second. Six of nine finished migrations still failed at
least one external check. The older comparison also preceded prompt and
parser changes, and model sampling varies. These results support the
mechanics of structured submissions. They do not establish improved
conversion quality.

## Cases worth inspecting

- **Java C1.** The integration reviewer flagged a test that prohibited
  deposits into an account with zero daily spending allowance. The
  correction passed 16 generated tests, the smoke test, all 6,174 sampled
  states and range checks. C3 passed its own suite and both model reviews
  while accepting a negative amount.
- **Java B2 and B3.** With zero corrections, real findings remained
  unresolved. B2 accepted negative amounts. B3 expected a withdrawal
  despite a zero spending allowance. This distinction is visible in the
  saved structured findings.
- **Qt.** Seven of the nine native port attempts without commands hit
  the response length limit. D1 and D3 finished but failed compilation
  on UI setup and an invalid call to `QWidget::accept` respectively.
  B1 and B3 passed all eight interactions. Their test suites used a
  protected key event method and a nonexistent selection method. D2
  passed seven interactions and failed the initial state check.
- **Delegated calls.** Java C1 exercised all three submission tools and
  completed. C2 and C3 produced passing files before exhausting 60
  requests during review. Each translated round can take two requests.
  For Qt, C1 and C2 stopped on HTTP 500 from the translator. Their token
  counts are lower bounds. C3 hit the primary response length limit.
  The generated Qt file lacked the required MOC include. A separate
  Qt diagnostic with Gemma translating reached 20 rounds without a valid
  plan (40 requests, 72,898 tokens, 815.22 s). It is outside the comparison.
- **Model-selected checks.** Java C1 repaired a wrong expected remaining
  allowance after a failed test. C3 passed tests before review caught a
  negative-amount defect, then added coverage and reran the tests. Qt C1
  hit the output limit. C2 filled in the dependency field with a statement
  that there were no new dependencies. The runner stopped at the unexpected
  approval question. C3 ran out of rounds without submitting its conversion.
  Its final files passed the independent interactions and failed CTest.

| Commands C | Baseline seconds | Subsequent command seconds | Model requests after baseline, in order |
| --- | ---: | ---: | --- |
| Java 1 | 15.5 | 28.3 | Test failed, test passed |
| Java 2 | 13.3 | 17.2 | Build passed, test passed |
| Java 3 | 12.3 | 43.8 | Build passed, test failed, test passed twice |
| Qt 1 | 13.4 | 0 | None |
| Qt 2 | 11.1 | 0 | None |
| Qt 3 | 11.3 | 63.3 | Build failed twice, build passed, test failed, build passed, test failed |

## Phase 5 — Scheduled payments

The same 505-line synthetic C++ library and preconfigured Gradle target
were used as in the [earlier pilot](PORT_TRIALS.md#phase-5--two-component-java-pilot).
The first run completed two components and integration review. It took
two plan submissions and two correction cycles. Structured findings
triggered a fix for negative amounts in Account and a correction to an
invalid-opening test that had used a preexisting ID. The model still
missed two defects. Preserve the distinction between each result below.

| Stage | Requests | Tokens | Seconds | Target ID | External result |
| --- | ---: | ---: | ---: | --- | --- |
| Untouched C | 81 | 750,545 | 656.91 | `2f2dd048fa20` | Account passed. Book failed compilation. |
| After compiler diagnostic | 24 | 207,917 | 169.76 | `40177e6fa95f` | All 29 visible tests passed. Scheduling still accepted invalid amounts. |
| After range diagnostic | 21 | 196,805 | 196.70 | `bafc99546fda` | 29/29 visible tests, 6,174 account and 2,480 settlement states and Java range and snapshot checks passed. |

The first `--resume trial --repair -` supplied only the compiler error.
The model changed `frozen.remove(id) != null` to the boolean return value.
The valid-input traces then matched, but scheduling accepted −1 and
4,294,967,296. The second repair supplied those observations. The model
bounded the amount and added two assertions. Both repairs completed
review and integration on resume. These were two external interventions,
zero manual edits and zero changes to build infrastructure. Totals were
126 requests and 1,155,267 reported tokens. The successful result required
external diagnostics. The first run alone was insufficient.

## Comparison details

Each arm ran three times per fixture. A is chat, B is automatic port
with no review corrections, C allows two corrections, and D adds a
separate native Gemma reviewer to C. Delegated C used Qwen for both
roles, separating reasoning and tool translation. Commands C used
native Qwen with the two visible project commands. Independent tests
remained outside the model grants.

Finished means normal chat return or complete components and integration
review. Visible includes compiling the generated tests. Both requires
a changed test file, a passing visible suite and independent success.
Compile means the implementation failed to build, Range means a Java
boundary failure, Behavior means an interaction failed and Suite means
only the visible suite failed. Truncated means the provider reported
length. Paired scores give wins/ties/losses using Both in run order.
Shared failures count as ties.

### Java

| Arm | Plans | Finished | Visible | Independent | Both | Both + finished | Seconds, median (range) | Tokens, median (range) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | — | 3 | 2 | 2 | 2 | 2 | 46 (42–64) | 28,928 (25,586–31,151) |
| B | 3 | 1 | 0 | 1 | 0 | 0 | 130 (110–132) | 83,665 (79,684–92,137) |
| C | 3 | 3 | 3 | 2 | 2 | 2 | 150 (144–171) | 106,891 (93,259–122,878) |
| D | 3 | 3 | 1 | 2 | 1 | 1 | 115 (94–136) | 137,952 (113,868–144,144) |
| Delegated C | 3 | 1 | 3 | 3 | 3 | 1 | 227 (215–312) | 155,340 (148,636–167,714) |
| Commands C | 3 | 3 | 3 | 3 | 3 | 3 | 225 (137–280) | 144,919 (135,215–304,276) |

- B vs A scored 0/1/2.
- C vs B scored 2/1/0.
- D vs C scored 1/0/2.
- Delegated C vs C scored 1/2/0.
- Commands C vs C scored 1/2/0.

| Run | Plan calls | Reviews / corrections | Workflow | External result | Requests | Tokens | Seconds | Target ID |
| --- | ---: | ---: | --- | --- | ---: | ---: | ---: | --- |
| A1 | — | 0 / 0 | Returned | Compile | 8 | 28,928 | 42.3 | `af894ee2eca9` |
| A2 | — | 0 / 0 | Returned | Pass | 7 | 25,586 | 63.9 | `ccfead33415d` |
| A3 | — | 0 / 0 | Returned | Pass | 8 | 31,151 | 46.3 | `123d8705ba42` |
| B1 | 1 | 2 / 0 | Complete | Range | 23 | 83,665 | 110.1 | `1d6a0cfcf6ee` |
| B2 | 1 | 2 / 0 | Unresolved | Range | 21 | 79,684 | 129.8 | `9dd2c83d5e84` |
| B3 | 1 | 2 / 0 | Unresolved | Suite | 24 | 92,137 | 132.5 | `0f7107113b99` |
| C1 | 1 | 3 / 1 | Complete | Pass | 33 | 122,878 | 171.4 | `0532df75787e` |
| C2 | 1 | 2 / 0 | Complete | Pass | 26 | 93,259 | 149.5 | `28ec3ccfcb87` |
| C3 | 2 | 2 / 0 | Complete | Range | 26 | 106,891 | 143.6 | `f7d6a2cb9760` |
| D1 | 2 | 2 / 0 | Complete | Suite | 37 | 144,144 | 114.6 | `09d9396e029a` |
| D2 | 2 | 2 / 0 | Complete | Range | 34 | 113,868 | 93.6 | `adbe74192490` |
| D3 | 1 | 2 / 0 | Complete | Pass | 36 | 137,952 | 135.6 | `0fb526d2f589` |
| Delegated C1 | 1 | 2 / 0 | Complete | Pass | 56 | 155,340 | 311.8 | `7dd613d4900e` |
| Delegated C2 | 3 | 0 / 0 | Stopped | Pass | 60 | 167,714 | 215.0 | `abbea807c173` |
| Delegated C3 | 1 | 1 / 1 | Stopped | Pass | 60 | 148,636 | 227.0 | `0864217c6f56` |
| Commands C1 | 1 | 2 / 0 | Complete | Pass | 29 | 144,919 | 225.4 | `1767a3713c90` |
| Commands C2 | 1 | 2 / 0 | Complete | Pass | 28 | 135,215 | 137.2 | `4e67f90f2ebe` |
| Commands C3 | 1 | 3 / 1 | Complete | Pass | 46 | 304,276 | 279.6 | `1a25222f8c72` |

### Qt

| Arm | Plans | Finished | Visible | Independent | Both | Both + finished | Seconds, median (range) | Tokens, median (range) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | — | 3 | 0 | 0 | 0 | 0 | 82 (67–148) | 80,861 (46,591–83,021) |
| B | 3 | 0 | 0 | 2 | 0 | 0 | 328 (321–465) | 161,344 (139,609–178,909) |
| C | 3 | 0 | 0 | 0 | 0 | 0 | 237 (165–290) | 112,340 (46,847–160,188) |
| D | 3 | 2 | 0 | 0 | 0 | 0 | 215 (153–234) | 133,609 (119,302–134,452) |
| Delegated C | 2 | 0 | 0 | 0 | 0 | 0 | 41 (5–412) | 34,187 (3,795–139,046) |
| Commands C | 3 | 0 | 0 | 1 | 0 | 0 | 128 (45–310) | 37,150 (33,544–246,316) |

- B vs A scored 0/3/0.
- C vs B scored 0/3/0.
- D vs C scored 0/3/0.
- Delegated C vs C scored 0/3/0.
- Commands C vs C scored 0/3/0.

| Run | Plan calls | Reviews / corrections | Workflow | External result | Requests | Tokens | Seconds | Target ID |
| --- | ---: | ---: | --- | --- | ---: | ---: | ---: | --- |
| A1 | — | 0 / 0 | Returned | Compile | 12 | 83,021 | 147.9 | `79ce89d5b8e6` |
| A2 | — | 0 / 0 | Returned | Compile | 12 | 80,861 | 82.1 | `a99939b0f8f8` |
| A3 | — | 0 / 0 | Returned | Compile | 9 | 46,591 | 67.4 | `51e5810dfdbe` |
| B1 | 1 | 1 / 0 | Truncated | Suite | 25 | 161,344 | 327.5 | `91e5dd5f9c9d` |
| B2 | 2 | 1 / 0 | Truncated | Compile | 24 | 139,609 | 320.9 | `def5d873a9c1` |
| B3 | 1 | 1 / 0 | Truncated | Suite | 27 | 178,909 | 464.7 | `47a95859bd07` |
| C1 | 1 | 0 / 0 | Truncated | Compile | 19 | 112,340 | 236.9 | `2e333e7671a4` |
| C2 | 1 | 0 / 0 | Truncated | Compile | 10 | 46,847 | 165.4 | `d7d7e179edcb` |
| C3 | 1 | 1 / 0 | Truncated | Compile | 27 | 160,188 | 289.8 | `5d0cdec68fe1` |
| D1 | 1 | 2 / 0 | Complete | Compile | 33 | 133,609 | 153.2 | `44bcf69c5771` |
| D2 | 1 | 0 / 0 | Truncated | Behavior | 24 | 119,302 | 215.2 | `667ddb73e3d9` |
| D3 | 2 | 2 / 0 | Complete | Compile | 29 | 134,452 | 233.7 | `cb6c19c39eab` |
| Delegated C1 | 0 | 0 / 0 | Stopped | No edits | 4 | ≥3,795 | 5.0 | Unchanged |
| Delegated C2 | 1 | 0 / 0 | Stopped | No edits | 20 | ≥34,187 | 41.2 | Unchanged |
| Delegated C3 | 1 | 0 / 0 | Truncated | Compile | 35 | 139,046 | 411.6 | `2a25360fa6d2` |
| Commands C1 | 1 | 0 / 0 | Truncated | No edits | 8 | 33,544 | 128.0 | Unchanged |
| Commands C2 | 1 | 0 / 0 | Paused | No edits | 10 | 37,150 | 45.4 | Unchanged |
| Commands C3 | 1 | 0 / 0 | Stopped | Suite | 25 | 246,316 | 309.6 | `bed61a651992` |

## Prompt cache sample

Three additional account runs used local Ollama with `qwen3.8:27b`,
including the translator, in the order below. Each used a fresh workspace
with commands disabled. All 88 requests reported cache counts. The server
cache was left in place between runs.

| Mode | Requests | Cached / input tokens | Hit rate | Outcome |
| --- | ---: | ---: | ---: | --- |
| Native C | 41 | 119,687 / 157,656 | 75.92% | Complete |
| Delegated C | 39 | 50,453 / 70,523 | 71.54% | Paused for JUnit approval |
| Chat A | 8 | 19,984 / 25,773 | 77.54% | Returned |
| Combined | 88 | 190,124 / 253,952 | 74.87% | |

These runs measured cache reuse only. The delegated sample ends during
conversion. A single run per mode is too little to rank them.

## Reproduction

Use the [fixtures and runner](../examples/port/benchmarks/README.md)
from the working tree based on `b981536`. The same local Windows x64
toolchains and account, dialog and settlement fixture IDs as the
[previous comparison](PORT_TRIALS.md#reproduction-and-limits) apply.
The Qt case uses synthetic BX-style inputs and an offscreen specification.
There was no live Motif reference or human visual walkthrough.

- Local Ollama with `qwen3.8:27b` as primary and `gemma4:26b` for D
  review. No hosted requests in this rerun. Use a standalone model file
  with zero retries, 8,192 output tokens, 32,768 context, 180-second
  response timeout and 20 rounds per turn.
- Use `--requests 60 --tokens 320000 --seconds 900` with fresh workspaces.
  The native order was CABD, ABDC, BDCA, alternating the first case
  between rounds. Repeat C with `--translator` pointing to the same model
  file, then separately with visible commands enabled and native calls.
  The stock runner leaves command execution disabled. The local wrapper
  approved each command once per migration and gated each changed tree
  on inspection before building a temporary copy. Command times include
  those waits. No evaluation code was in the model's grants.
- The pilot used 65,536 context, 100 requests, 800,000 reported tokens
  and 2,400 seconds. Each diagnostic plus resume had its own budget of
  45 requests, 450,000 tokens and 1,200 seconds. Score each saved target
  in a fresh copy. Neither case used additional Python dependencies.
- The 36 comparison runs exclude the alternate translator diagnostic
  and the larger pilot. Each aggregate has only three observations.
  Qt delegated token summaries use reported counts only. Usage for
  the two HTTP failures was unavailable, so the median and range are approximate. Totals exclude external scoring
  and baseline preparation. Target IDs follow the earlier SHA-256 convention.
  The offline suite ran 420 tests with two platform skips and no failures.

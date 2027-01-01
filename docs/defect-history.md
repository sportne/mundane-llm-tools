# Defect history

[Open the register](defect-history.csv) to filter by system, cause, effect or commit.
The CSV is the running record. It covers D001–D268. Sort on `fixed_on` for
dates and keep the IDs stable. The historical analysis below covers D001–D266.

## Repository lifetime • December 19, 2026 through January 1, 2027

**The most widespread recurring problem was losing meaning when data changed
form.** We found 37 such product fixes across 22 commits and eight systems.
For example, a file excerpt could refer to the wrong line after a search, and
a quoted example could become a tool request. Port still has the clearest
concentration of recovery problems within one workflow.

We reviewed **all 94 commits** from the initial license commit `3fd11b4` through
[`c12ebc5` on main](https://github.com/sportne/mundane-llm-tools/commits/c12ebc5ae1ead6f613f665c6b6c49e0636dc1f1e/).
The checkout was complete and all local and remote-tracking refs were covered.
We counted corrections in 62 commits. The other 32 had no qualifying change.
The register excludes uncommitted work.

| Period | Commits reviewed | Product fixes | Guidance | Tooling | Evaluation findings |
| --- | ---: | ---: | ---: | ---: | ---: |
| Dec 19–21 · D139–D239 | 53 | 90 | 9 | 2 | 0 |
| Dec 26–29 · D113–D138 | 9 | 4 | 6 | 1 | 15 |
| Dec 30–Jan 1 · D001–D112 | 25 | 104 | 7 | 1 | 0 |
| Jan 1 after `e3de561` · D240–D266 | 7 | 27 | 0 | 0 | 0 |
| Lifetime | 94 | 225 | 22 | 4 | 15 |

No commits landed December 22–25. The first three days account for 90 of
225 product corrections (40%), including 23 of the 37 fidelity fixes and
17 of the 19 scope fixes.

The **225 product corrections in 55 commits** changed previously committed
behavior. Of these, 183 cite a Python test, 33 cite a browser JavaScript check
and nine rely on the diff alone. We inspected historical source and tests
and replayed selected cases. All counts below use only `Product` rows unless
explicitly labeled otherwise.

### January 1 update after the architecture review

The five architecture changes corrected **19 distinct behaviors**. The table
groups them by the rule each change enforces. The CSV retains one row per
failure so the affected systems remain searchable.

| Change | Commit | Register | What changed |
| --- | --- | --- | --- |
| A01 · Port | `ffaea3e` | D248–D249 | A direct or recovered component save reopens completed reviews of a shared file. Windows aliases must agree on the old and new contents. D111 covered integration starting after a command rewrite had already reopened a review. |
| A02 · Browser actions | `205dde1` | D250–D260 | A press stays bound to its original target across polls, local selection changes and overlapping input. The 11 rows cover distinct decisions across six systems, all in one commit. |
| A03 · Merge | `67afd7d` | D261 | A save known to have stopped before dispatch keeps its drafts and requires fresh approval. Uncertain writes still need reconciliation. |
| A04 · Chat | `785a912` | D262 | The live conversation adopts the compacted summary when the session publishes it, including on recovery. D081 covered adoption of the saved session itself. |
| A05 · Review and Merge | `c12ebc5` | D263–D266 | Git filenames, report parsing, rendered citations and conflict checks preserve Unicode separators within LF-delimited lines. This extends the line handling in D234 and D040. |

The other **eight corrections** came from `51bb975` (D240–D247). They cover
misleading comparisons and edit excerpts, excessive memory use, input and
command delays, and failed transfers retaining requests. In a comparison
with its parent, a two-change preview around 6,000 repeated lines shrank from
12,008 lines to 15. We excluded routine batching and the welcome artwork
change (`271111f`).

### Where fixes landed

| System | Product fixes | Distinct commits | Most frequent cause |
| --- | ---: | ---: | --- |
| Chat | 54 | 24 | Fidelity (13) |
| Port | 35 | 13 | Recovery (15) |
| Model | 34 | 18 | Limits (9) |
| Workspace | 29 | 13 | Scope (15) |
| Setup | 15 | 8 | Validation (8) |
| Review | 15 | 9 | Fidelity (6) |
| Worker | 11 | 6 | Lifetime, feedback and confidentiality (3 each) |
| Merge | 10 | 6 | Fidelity, freshness, ownership and validation (2 each) |
| Storage | 7 | 3 | Contention and recovery (2 each) |
| Diagnostics | 6 | 5 | Confidentiality (4) |
| Services | 5 | 4 | Fidelity (2) |
| Dashboard | 4 | 2 | Ownership (3) |

A single commit may appear under several systems. Count each commit once
when aggregating across systems.

### What the full history changes

**Start with one example that crosses several systems.** Follow a file excerpt
from a Git patch through a numbered read, a compacted conversation and a history
search. Check that the path, revision, line number and quoted text stay together.
D234 aligned reads with Git line boundaries. D194 preserved the connection between
calls and results during compaction. D040 later corrected history search splitting
the same kind of text. A single test covering the full trip could reveal where
the components still make different assumptions.

| Design question | Product evidence | What to check |
| --- | --- | --- |
| When can a model response trigger an action? | 28 validation fixes across 13 commits. An automatic edit could differ from the request (D139), a later invalid call could follow an executed edit (D233), and a positive review could hide a finding (D117). | Identify which decision the caller authorized and what must be validated before the first side effect. |
| What survives an interruption or a file change? | 43 recovery or freshness fixes across 21 commits. In Port, 22 of 35 fixes fall into these categories across eight commits. | Compare a save stopped before dispatch (D261), a lost Port reply (D108), a failed checkpoint after a Merge edit (D080) and a published summary (D262). At each step, compare the actual change, the saved record and what retry will do. |
| Which names and file contents belong to a workspace? | 15 of 29 Workspace fixes concern scope, across six commits. Examples include Git session exclusions (D186), deletions below replaced directories (D216) and a changed search root (D048). | Compare the same file through the working tree, index, saved revision and search results. Include a path that no longer exists. |
| Which operation owns an action or result? | 21 of 24 ownership fixes occurred in the browser, across seven systems and seven commits. A02 accounts for 11 of those 21 cases. | Change the selection between press and release (D260), then repeat with an unchanged target. Also deliver replies out of order across tabs and check citations (D005), drafts (D034) and cancellation (D058). |
| Can later formatting expose or destroy information? | 15 confidentiality fixes across nine systems and 11 commits. JSON field names (D221), markup (D045) and truncated logs (D099) all mattered. Overly broad masking also damaged saved examples (D236, fidelity). | Check the final displayed and stored text after decoding, truncation and replay. Also verify that harmless examples still round-trip. |

The largest mixed-fix commit, `8e28031`, accounts for 29 of 225 product rows.
Excluding it leaves 36 fidelity corrections and 18 Port recovery or freshness
corrections. Both patterns still recur without that review.

### What the initial Port evaluation adds

D124–D138 are **15 separately documented findings** corrected before the first
committed version of Port. The parent has no equivalent implementation to compare.
The December 27 snapshot contains [two reproduced issues from the first milestone](https://github.com/sportne/mundane-llm-tools/blob/b981536a4a8e8263a8d9dae06f352dd4bd400673/docs/HISTORY.md#port-phase-1--local-workspace-and-checkpoints)
and [12 retested findings plus an indirect exclusion warning](https://github.com/sportne/mundane-llm-tools/blob/b981536a4a8e8263a8d9dae06f352dd4bd400673/docs/PORT_EVALUATION_RESULTS.md#findings-and-verified-fixes).
The report groups 17 failing test cases into those 12 findings. We preserve that
grouping in D126–D137. The report's F1–F12 are separate from the later review IDs.
Both documents were retired, but remain available in Git.

| Earlier evidence | Later product corrections | Question for the design review |
| --- | --- | --- |
| D133–D134 lost a pending approval or repeated a completed review. | D107–D108 could spend a correction attempt twice after a rewrite or a lost reply. | Can the decision, attempt count and result be saved together at every interruption point? |
| D132 retained a passing check after its inputs changed. | D109–D110 let files change during a prompt or review. | Does the workflow verify the exact inputs again when it accepts a result? |
| D129 caught conflicting uppercase markers in a reply. | D116–D117 exposed punctuation and mixed-case findings that still changed the outcome. | Can a finding be lost when a reply becomes a workflow decision? |

These pairs show related failure modes. They do not establish that the same defect
was reintroduced. To inspect the model trials behind D116–D117, use
`git show 59ea6f9:docs/PORT_TRIALS.md`.

### How to read the counts

Each row describes a corrected behavior. A single root cause can have several
independently testable consequences. The later Port review findings F01 and F02 map
to D105 and D106. F03 spans D107–D108. F04 spans D109–D110, with related
ordering cases D111–D112. Count distinct commits too when judging recurrence.

Counts of corrections say little about frequency in production, severity or the
relative reliability of systems. We have no usage denominator, and both feature
work and review effort varied sharply. A historical correction describes the
behavior at that revision. For example, D139 tightened the rules for automatic
writes. Batch support in `ab56a59` subsequently changed how the translator
interpreted intent, and D086 later addressed conflicts with explicit requests.

<details>
<summary>32 reviewed commits with no qualifying correction</summary>

`3fd11b4`, `f674aca`, `df68ade`, `fbd5025`, `4f0ff68`, `5a0443f`,
`cf10d37`, `3f40984`, `01fb65d`, `b760639`, `02d1955`, `626cac6`,
`59c963e`, `d6055fb`, `b4db534`, `6058cf2`, `ad3c0b1`, `22014ba`,
`2a4786e`, `73986b1`, `6e227e5`, `8313b3b`, `154a935`, `8d35446`,
`37d69a7`, `776a7ac`, `77d8255`, `7142c31`, `e9eebc1`, `fe19a18`,
`ce2d297`, `271111f`.

</details>

## Adding a fix

1. Check the fixing commit against its parent. Record an observable failure
   in the earlier behavior and what the change corrected. Skip open findings,
   feature additions, refactors without a behavior change and purely preventive tests.
2. Append one row to [defect-history.csv](defect-history.csv) per distinct
   failure. Combine multiple tests, interfaces or affected files for the same
   underlying behavior. Split cases that can fail independently and need
   different corrections. Check existing rows by commit and symptom first.
3. Assign the next unused `D` number. Keep IDs stable when sorting. Use the
   committer date as recorded in Git and a unique commit prefix of at least
   12 characters. Enter the row after the fix has a commit ID, in a subsequent
   documentation change or batch. Never amend the fix just to record its own ID.
4. Choose the primary system and one best-fitting cause and effect. Put the
   triggering condition and observable failure in `failure` and the actual
   change in `correction`. Use the historical path of the principal change in
   `source`. Keep sensitive data and real user content out of examples.
5. Verify the evidence at that revision. A test can support a scenario without
   proving that every earlier version failed. If no specific check was found,
   use `Diff` with a searchable symbol or phrase. Keep one UTF-8 CSV record per line.

Use `git show -s --format="%cs %H" <commit>` for the date and hash,
`git show <commit> -- <source>` for the change and
`git show <commit>:<test-path>` for historical tests.
For the next review start at `git log --reverse c12ebc5..main`, then use
the last reviewed revision as the next boundary. Include feature commits
because many corrections ship alongside larger additions.

For an evaluation before the first commit, require a dated report documenting
a failure and its correction. Check that it does not duplicate a product row.
Keep one row per reported finding, with `kind=Evaluation` and `basis=Report`.
Use the first commit containing the corrected code and report for `commit`
and `fixed_on`. This dates the evidence, since the exact edit time may be unknown.
Use the report path and a searchable heading, phrase or finding ID separated by
`::` as evidence. Keep these rows separate when comparing product counts.

### Classification

- **kind** separates `Product`, `Guidance`, `Tooling` and `Evaluation`.
- **system** identifies the workflow or shared component that owns the change.
  Use `Dashboard` for browser controls shared by several workflows.
- **surface** records the most specific relevant execution context. Use `Shared`
  for common paths, `Browser` or `CLI` for interface-specific behavior,
  `Remote` for worker exchanges, `Windows` for platform behavior, and
  `Docs` or `Dev` for guidance and test infrastructure.
- **effect** describes the primary possible user consequence, such as
  `Wrong result`, `Wrong status`, `Lost work` or `Blocked`. A row marked
  `Disclosure` describes possible exposure, with no inference of a real incident.
- **basis** distinguishes `Python`, `Browser JS`, `Diff` and `Report`. The `evidence`
  field gives a test path followed by `::` and a method, function or assertion
  fragment, a lookup hint in the source diff, or a report locator.

| Cause | Choose it when |
| --- | --- |
| Recovery | Resuming, retrying or recovering a failed save loses or repeats work. |
| Freshness | A prior result, check or approval no longer matches the files or configuration. |
| Ownership | A result or action is associated with the wrong job, tab, draft or session. |
| Contention | Concurrent reads, writes or cancellations interfere with one another. |
| Validation | Invalid data or an incorrect contract is accepted, or valid input is rejected. |
| Fidelity | Parsing, formatting or replay changes the meaning of data. |
| Lifetime | Startup, cancellation, cleanup or expiry happens at the wrong time. |
| Limits | A size, context or repetition budget is applied incorrectly. |
| Scope | Discovery or access uses the wrong set of paths. |
| Confidentiality | Sensitive content can survive masking or cross a boundary. |
| Feedback | Controls, status or diagnostics misrepresent the operation or obstruct recovery. |
| Guidance | Written instructions describe the wrong behavior or action. |

### Recounting the register

From the repository root, this PowerShell query ranks recurring patterns by
the number of distinct fixing commits, then by the number of cases.

```powershell
Import-Csv docs/defect-history.csv |
    Where-Object kind -eq Product |
    Group-Object system, cause |
    ForEach-Object {
        [pscustomobject]@{
            Pattern = $_.Name
            Commits = ($_.Group.commit | Sort-Object -Unique | Measure-Object).Count
            Cases = $_.Count
        }
    } | Sort-Object Commits, Cases -Descending
```

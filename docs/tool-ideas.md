# Which tools would save a model a round trip?

**First experiment — nearby lines in `search_text`.** This helps across
languages, fits the existing file permissions and needs no new service.
Measure it before adding more tool definitions to every prompt. These
ideas are research proposals. [Tools and services](tools.md) lists the
features available today.

## A small search improvement to try first

Ask “Which read checks skip a file on permission failure, and which
propagate the failure?” At commit `77d8255`, the literal
`access.check_read(` occurs on 14 lines in five production Python files
under `mundane/`. A matching line alone often omits the surrounding
`try` and `except`. In [the existing implementation](../mundane/tools/filesystem.py),
the next step is to request file slices.

On the current checkout we searched for `select_model(` under `mundane`
and read two lines on either side of each match. Three files required
four tool calls and returned 1,168 UTF-8 bytes in total. All three
windows would fit on one page.

Add an optional integer `context` from 0 to 5 to the chat search tool.
For example, `{"query":"access.check_read(","path":"mundane","context":3}`
would return up to three lines on either side of each hit, similar to
[Git's context option](https://git-scm.com/docs/git-grep). Keep the
current default and search implementation so non-Git workspaces, ignored
files and permissions behave consistently.

- Keep zero-context output identical. Preserve numbered paths, LF
  boundaries and the existing 4 MB input limit. Mark matches separately,
  merge overlapping windows on a page and keep `start` as a hit number.
  Fit results within the existing page budget. Trim context before
  clipping a long hit, label omissions and always advance the cursor.
- Start with chat. [Migration readers](../mundane/port/tools.py) also
  instantiate `SearchText` and include ignored files. Keep their schema
  stable until separately tested. Keep pinned review searches separate.
- Compare the same prompts with and without context on a disposable
  tree. Include a question with three callers in three files, one with
  adjacent matches and one with an obvious one-line answer. Score exact
  citations, missing callers, total model requests, tool calls, elapsed
  time and input tokens including schemas. A model can batch reads, so
  four tool calls need not mean four requests. Retain the option if it
  saves a follow-up request on multi-file questions without hurting
  accuracy or increasing typical total input.

## Ranked additions

| Priority | Proposed tool | Question it answers | First version and test |
| --- | --- | --- | --- |
| 1 | `python_outline(path, start)` | Where are this class's methods defined? | Return qualified names, kinds and line ranges in one readable file. Compare with two literal searches and a targeted read. |
| 2 | `read_check_output(result_id, start)` | What was the first compiler error before a migration paused? | Page the captured output of one check in the locked migration. Test an early error, a resumed record and a changed command definition. |
| 3 | `git_change_ranges(path, start)` | Which regions changed in this 2,000-line patch? | Return base and head ranges with counts for a pinned review. Test pure insertions, deletions, binary changes and a moved branch tip. |
| 4 | `git_read_index(path, start, end)` | What will I actually commit when the working file has more edits? | Read one staged regular file and include its blob ID. Test a partial stage, a conflict and a symlink. |
| 5 | `gitlab_pipeline_status(project, sha)` | Did CI fail on the exact commit I'm investigating? | Offer only with the configured GitLab service. List matching pipelines and failed job names with pagination. Test multiple pipelines and a missing permission. |

### How to keep each addition small

**Python outline.** Use [Python's AST line ranges](https://docs.python.org/3.11/library/ast.html#ast.AST)
for classes, methods, functions and async definitions. Never import the
file. Use a small input cap and a bounded parser process because
[complex input can exhaust the parser stack](https://docs.python.org/3/library/ast.html#ast.parse).
Fall back to numbered reading on invalid syntax, unsupported Python,
missing positions or ambiguous bare carriage returns. A static outline
cannot resolve runtime imports or dynamically created methods.

We simulated the current numbered reads and separate `def ` and `class `
searches on two modules from `77d8255`. A prototype used `ast.parse` to
list top-level declarations and direct methods with their original
declaration lines and start and end numbers. The table counts returned
UTF-8 bytes including page headers. It excludes requests and schemas.

| File | Full read | Both searches | Outline |
| --- | ---: | ---: | ---: |
| `mundane/tools/git.py` | 16,186 | 1,564 | 1,176 |
| `mundane/port/workflow.py` | 20,040 | 1,119 | 814 |

For known names, a direct search can win. Searching for `def turn(`
and reading 40 lines used 2,675 bytes. The outline followed by the exact
method used 3,377. Test outlines on unfamiliar modules first.

**Check output.** A fresh non-planning [migration stage](../mundane/port/workflow.py)
receives the last 1,000 characters per baseline and up to four recent
checks. A new `run_check` returns its captured result directly. Include
stable result IDs in the stage summaries and let conversion
and repair request more of the already captured output without reopening
paths or running a command. Re-mask credentials, label captured gaps and
distinguish baseline, current and stale evidence. Keep larger logs off
the separate reviewer endpoint unless explicitly allowed.

**Git evidence.** Reuse the existing path and pinned-attribute checks.
Parse hunk headers from a fixed zero-context diff, retain zero counts
and flag non-text changes. For staged reads, inspect the
[index mode, object and stage](https://git-scm.com/docs/git-ls-files#Documentation/git-ls-files.txt---stage)
for an exact permitted path. Require an unambiguous stage-zero regular
blob and enforce the file size cap before reading. Accept no raw flags
or arbitrary revision expressions.

**CI status.** [GitLab pipelines](https://docs.gitlab.com/api/pipelines/)
can be filtered by commit SHA and [jobs](https://docs.gitlab.com/api/jobs/#list-all-jobs-in-a-pipeline)
listed per pipeline. Reuse the configured instance and token, require
an exact commit match and bound page counts. Omit logs, artifacts,
variables and retry actions. The project and SHA go to the service,
so keep this optional and out of offline and review workflows.

## Release checks

Use the [tool guide](../examples/adding-a-tool/README.md). Verify
schema and execution together in native and translator modes, with
the tool both enabled and disabled. Exercise local and packaged SSH
workspaces, denied paths, huge lines, CRLF, stale cursors, cancellation
and replay through history. Mock services and count prompt overhead
on questions that never use the tool.

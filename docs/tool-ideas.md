# Which tools would save a model a round trip?

**First experiment completed.** [Chat search](tools.md) can now return
nearby lines. The five ranked tools below remain proposals.

## Search context results

A question about which `access.check_read(` calls skip files after
permission failures needs the surrounding `try` and `except` blocks.
At commit `77d8255`, that literal occurred on 14 lines in five production
Python files under `mundane/`. Inspired by [Git's context option](https://git-scm.com/docs/git-grep),
[chat search](../mundane/tools/filesystem.py) accepts up to five nearby
lines per side. The default remains zero. The migration and pinned
review tools are unchanged.

On the checkout based on `9859dd9`, searching for `select_model(` under
`mundane` and reading two lines on each side of each hit took one search
and three reads (1,245 UTF-8 bytes). A single search with `context=2`
returned all three excerpts in 958 bytes.

### Model behavior

A small Ollama comparison used `gemma4:26b` on disposable Python files.
We ran the same prompts with the original search schema and the new
one. For the first two questions we explicitly requested two lines
of surrounding context if supported. The last question asked for a
constant and its location. Each pair below shows original → new.

| Question | Tool calls | Model requests | Total input tokens | Elapsed |
| --- | ---: | ---: | ---: | ---: |
| Name three callers in separate files | 4 → 1 | 5 → 2 | 3,192 → 1,149 | 3.84 → 1.31 s |
| Explain two adjacent calls | 2 → 1 | 3 → 2 | 1,656 → 1,096 | 2.62 → 1.19 s |
| Look up one constant | 1 → 1 | 2 → 2 | 935 → 989 | 0.64 → 0.72 s |

Both versions returned the right names, values and call-site citations
in these runs. The token counts sum reported prompt usage across all
requests, including schemas. The new schema cost 27 extra input tokens
per request in the one-line example. Timings include model and tool
calls, and depend on provider load and cache state.

In separate trials without an explicit request for nearby lines, the
model sometimes omitted caller names or made follow-up reads instead
of choosing context. Ask for surrounding lines when they matter.
These examples show possible savings. They do not establish an average
speedup or guarantee automatic use.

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

# Review the last commit

Use a trusted project with at least two commits and
[Git with attribute source support](../../docs/tools.md). Start at the root of
`my-app` with [the checkout on PYTHONPATH](../README.md#run-from-another-directory).
Copy [config.toml](config.toml) to `my-app/.mundane/config.toml` and set
a tool-capable model ID.

## Choose the revisions

Inspect `git log -2 --oneline`. For the latest change, let Git resolve
the parent and current revision. You can substitute any two commit hashes
with the older one first. Mundane accepts simple local refs and IDs.
Let Git evaluate expressions such as `HEAD~1` before invoking Mundane.

**PowerShell**

```powershell
$base = git rev-parse HEAD~1
$head = git rev-parse HEAD
python -m mundane review $base $head --config .mundane/config.toml > review.md
```

**Bash**

```bash
base=$(git rev-parse HEAD~1)
head=$(git rev-parse HEAD)
python -m mundane review "$base" "$head" --config .mundane/config.toml > review.md
```

Choose a fresh output filename. The shell creates or replaces `review.md`.
Progress goes to stderr. Without redirection the report appears in the terminal.

| Setting | Effective value |
| --- | --- |
| Config | Only `my-app/.mundane/config.toml`, explicitly selected |
| Workspace | `my-app`, the Git repository root |
| Reads | Committed files under `my-app` at base and head, plus scoped Git history |
| Writes and services | None. The review has only five Git tools. |

The working copy and staged edits are excluded. When the whole repository
is readable, review uses up to 8,000 characters from the base commit's
root `AGENTS.md`. It skips missing, binary or oversized (over 4 MB)
guidance. A successful run can still report problems.

To review changes before committing, use `review --staged` for the index
or `review --uncommitted` for tracked working files instead of supplying
commit IDs. See [Review local changes](../../docs/interactive.md#review-local-changes)
for the commands, evidence coverage and limits.

## Read the report

For a commit that changed `>=` to `>` in the [stock example](../interactive-chat/README.md),
a possible finding is

> **src/stock.py:2** — An exact-stock order now fails. With five available
> and five requested the check returns false. Restore `>=` and test the
> equality case.

The model can investigate using `git_diff`, `git_changed_files`,
`git_read_file`, `git_search` and `git_history`. See [how review restricts
tools](../adding-a-mode/README.md).

## From the Mundane checkout

Copy the sample to `my-app/review.toml`. Use the hashes obtained above
in the same terminal after changing into `mundane-llm-tools`.

```sh
python -m mundane review "$base" "$head" --workspace ../my-app --config ../my-app/review.toml
```

This selects one standalone config beside the project files. Its `.` and
the workspace both resolve to `my-app`. The checkout is outside the grant.
For a reproducible run without a model, use the [scripted review](../fake-provider/README.md#review-a-real-diff).

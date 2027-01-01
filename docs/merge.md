# Merge assistance and change transfer

Run `python -m mundane merge --help` in the terminal. To open **Merge** in
the [browser](../mundane/browser/README.md), set `merge = true` under
[`[browser]`](configuration.md#browser-workflows) in your active config
and restart the server. Both interfaces use the same saved plans.
Use your existing model and [directory permissions](configuration.md).
Both local and SSH workspaces use the same controls. No extra packages are needed.

## Choose a workflow

**Help with a Git merge** examines commits in the workspace or a merge Git has already
started. You start, stage, finish and abort the merge yourself. Mundane can
propose edits to outstanding text conflicts. Saving an edit leaves the
unmerged index entries in place. Inspect the result before staging it.

**Transfer changes** takes a description, diff, before/after files or a change
from another baseline. It proposes edits in a destination working tree, even
a directory without Git. It never merges branches, cherry-picks, stages files
or creates commits. Later Git merges can encounter the same changes again.

Plan data is plaintext under `.mundane-llm-tools/merges` beside the active
configuration. It can include the supplied text, file contents, model replies
and check output. Only open trusted configurations and workspaces. The model
endpoint receives source evidence and can request additional readable files
for active merges and transfers. Plans are scoped to the original workspace
and readable directories. Use the same configuration and workspace to
resume. No project files change during analysis or drafting.

## Use an SSH workspace

With [SSH configured](configuration.md#ssh-workspaces), add `--worker` to
each CLI invocation or launch the browser with it. For example, inspect an
in-progress merge and then open the plan in the browser.

```sh
python -m mundane merge --worker --active
python -m mundane.browser --worker
```

Choose **Merge** and select the plan under **Saved plans**. Use the same
configuration, SSH alias, workspace and readable directories in both
interfaces. Check the host and path before approving a save.

Git, temporary simulations, patch files, before/after files, destinations
and approved checks all use the remote host. The source and destination
must be under the same workspace. To transfer a diff from your computer,
paste it in the browser or pipe it to `python -m mundane merge --worker --patch -`.
The model client, approvals and saved plans stay on your computer.

After a disconnect, reopen the plan with `--worker --open ID` or **Saved plans**.
Mundane compares an interrupted save with the remote file. If the
contents differ, the change stays blocked. A remote write may finish
late, so inspect the file and reopen the plan again before redrafting.
Mundane never automatically retries a save or a check. Inspect the project before
retrying a check with an unknown outcome.

## Inspect a Git merge

The following examples assume your normal configuration and a repository
at the workspace root. Add `--source subdirectory` to select a repository
under the workspace. Revisions must be available in that repository.

| Command after `python -m mundane merge` | What you see |
| --- | --- |
| `--branches main feature` | Possible interactions between changes since the common ancestor. This does not predict whether Git will report conflicts. |
| `--simulate main feature` | An isolated approximation using committed snapshots and built-in Git behavior. |
| `--active` | The base, current side, incoming side and working file for readable conflicts, plus staged changes compared with both parents. |
| `--merged HEAD` | The committed result of a two-parent merge compared with each parent. |

A clean text merge can still break a caller, change the meaning of a
configuration value or violate an assumption on the other branch. Use the
analysis to choose checks. A model can miss a problem or report a false alarm.

For an active merge, draft and approve only ordinary text conflicts with
complete markers and three compatible index stages. The host replaces just
the marked blocks, preserving other edits. If a file has already been
resolved manually or staged, review it in Git. After a change to Git's
merge state, start a fresh `--active` plan. Rebase, cherry-pick, revert and
multi-head operations are outside this workflow.

**Simulation** is optional and requires full read access to a trusted
repository and Git with modern `merge-tree --write-tree` support. Mundane
creates a private temporary bare repository, reads local objects and writes
simulation objects only in temporary storage. It ignores local merge
drivers, repository overrides and working edits. Its result can differ
from the actual merge. Use `--branches` for scoped analysis or large repos.
Simulation requires a single common base and complete local history without
object alternates. Each tree can contain up to 4,096 regular files, with
a limit of 4 MB per file and 16 MB per tree.

## Transfer changes

All paths use forward slashes relative to `--workspace`. For example,
`upstream` and `product` can be separate checkouts under one workspace.
Grant read access to source and destination and write access only where
needed. A single-file `--target` names a workspace file directly and
overrides path mapping. `--destination` maps source-relative paths into
an existing directory and sets the working directory for checks. Include
it even with `--target` if checks should run inside `product`.

```sh
python -m mundane merge --source upstream --commit HEAD --destination product
python -m mundane merge --source upstream --series v1-fix-start v1-fix-end --destination product
python -m mundane merge --files old/limits.ini new/limits.ini --target product/limits.ini --destination product
python -m mundane merge --patch incoming.diff --destination product
python -m mundane merge --text "Increase upload timeout from 2 to 5 seconds" --target product/client.py --destination product
```

- **Single commit** compares with its parent. Use `--parent 1` or another
  explicit parent number for a merge commit.
- **Consecutive series** includes both named commits and every step between
  them, up to 32 commits on one linear parent chain. There is no selection
  of scattered commits. A series cannot cross a merge commit. Each file
  shows the net change and its individual steps. A reversal can leave
  nothing to apply.
- **Net comparison** with `--compare BEFORE AFTER` compares snapshots.
  Unlike a series, the first snapshot is the starting state, and there is
  no per-commit sequence.
- **Text** accepts pasted input, `--patch PATH` or `--patch -` from stdin.
  Recognized unified, context and normal diffs can yield exact proposals.
  Missing context, renamed files, unsupported sections or malformed hunks
  may require explicit mapping or manual review. Keep the original input
  available. When ordinary diff labels differ, set an explicit target.
  For oversized browser pastes, save the diff in a readable directory
  and choose **Patch file**. After an invalid section the parser can
  resume at a Git section header. In a non-Git diff, inspect the
  remaining text and submit valid sections separately if necessary.
  Patch text is never executed or passed to a patch utility.

## Review and save

Each plan prints its ID. Replace `ID` below with that value. Change numbers
start at 1. Add the same `--config` and `--workspace` on every invocation
when overriding defaults.

```sh
python -m mundane merge --list
python -m mundane merge --open ID
python -m mundane merge --open ID --item 1 --ask "Which callers rely on the old behavior?"
python -m mundane merge --open ID --item 1 --draft
python -m mundane merge --open ID --item 1 --apply
```

By default, drafting tries a unique exact match, then a private three-way
file comparison when complete snapshots are available. Plan or draft
instructions can change the intended result, so Mundane asks the model
to review the draft even when the patch matches exactly. For a new regular
file added by Git, the model can adapt the donor text before you preview it.
Other adaptations need a nonempty destination. For a different file
or a revised approach, draft again with `--target` or `--instructions`.
An approval always covers one file. A draft can be inspected even with
no write grant. Saving requires a permitted target and an interactive
approval even under `write_approval = "never"`. A stale proposal is refused.
Review binary files, symlinks, structural conflicts, file deletions and mode
changes manually. New files from Git require mode `100644` (regular,
non-executable text) and an existing parent directory.

For a destination with a different design, select reimplementation and
explain what to change and what to preserve.

```sh
python -m mundane merge --open ID --item 1 --draft --reimplement --target product/client.py --instructions "Upload clients should wait 5000 ms. Keep other clients at 2000 ms. Check both cases."
```

The model must describe the intended behavior, dependencies, local invariant
and proposed test alongside its edits or explain why it cannot proceed.
A suggested test has not run. Check the target diff before approving.

Choose `--open ID --item 1 --skip` to set a change aside. Rejecting or
skipping a change discards its draft. In a series it also discards the
other unsaved drafts. To leave the drafts intact, cancel the approval
prompt with Ctrl+C in the terminal or **Stop merge task** in the browser.
A revised draft can change what another file needs. If series analysis
becomes pending, run `--resume ID` before drafting or saving. Check the
revised drafts together, especially when an API or its callers differ
from the donor.

Both `--replan` and `--check` apply to the plan as a whole. Omit `--item`
when using them. Use `--open ID --replan` to
reread destinations, discard unsaved drafts and reconsider the remaining
work against pinned evidence. Changed sources require a new plan. Earlier
saves stay on disk. A multi-file transfer can be partially complete.
If interrupted during a save, reopen the plan to reconcile the file.
Subsequent transfers compare previous receipts with actual destination
contents. An earlier draft with its own instructions needs fresh review,
even when the file still matches that save. Review any differences before
relying on an earlier result.

## Checks and limits

Use `--open ID --check suite` to run a non-writing
[project command](configuration.md#project-commands) named `suite`.
Browser Merge checks work independently of Migration. An `allow` check
starts immediately, even in a noninteractive CLI. An `ask` check requires
approval each time. Opening or saving a plan never runs a check. Only run
trusted project code. A command declared `writes = false` can still read
or modify files outside the directory grants with your account's permissions.

Check the displayed command and directory before approving. Transfers use
`--destination` and Git merge assistance uses the selected Git root. Both
default to the workspace root. The directory must be directly readable
without following links. The plan fixes it at creation. Choosing another
`--target` later leaves it unchanged.

The CLI prints the requested check and exits successfully only if it passes.
Reopen the plan with `--open ID` to see the full check history. Run checks
again after edits.

Analysis uses bounded excerpts and can ask for more evidence. Keep
individual UTF-8 files within 4 MB and saved plans within 32 MB.

- Git comparisons allow 128 changed paths per diff and 128 distinct paths
  across a series. The combined source snapshot limit is 16 MB. Each
  series step that reads a file counts its size again. Narrow the readable
  directories or split large work into smaller series.
- Keep patches within 100,000 lines and 128 sections. Exact matching
  requires at most 32 hunks per section and a nonblank original block
  for each hunk. Split larger changes or inspect the target before adapting.

Your model's context window can impose a smaller limit.

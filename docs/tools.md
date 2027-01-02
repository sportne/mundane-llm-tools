# Tools and services

Run `/tools` to see which chat tools are available and enabled. Turn one
off with `/tools off search_text` and restore it with `/tools on search_text`.
Use `all` in place of a name to change the entire list. In the browser,
open **Tools** to change individual tools. Filter the list to enable or
disable all matching tools together. Hidden tools keep their current
settings. Clear the filter to change the entire list.

Tool choices stay with the open chat, even when you load another conversation.
In a local browser workspace, **New chat** starts from the launch settings,
so check **Tools** again if you disabled a tool. Additional chats in
[parallel mode](concurrent-chats.md) are read-only. With a worker, **New chat**
clears the conversation and keeps your individual tool choices.

[Subagent availability](configuration.md#saving-subagents) is a separate
chat setting. Enable it with `/agents on` or **Agents** before using the
delegation tools. Changing all available tools never enables the feature
while it is off. Disabling and re-enabling agents preserves individual
tool exclusions. Clearing or loading a conversation restores the launch
default for agent availability.

Disabled tools cannot execute even if the model requests them. Earlier
results remain in the conversation. Disabling `search_history` leaves
recording unchanged. With every tool off, the primary answers directly
and the selected translator resumes when you enable a tool. Enabling a
tool cannot expand [configured grants](configuration.md). Review, Merge
and Port have separate tool lists.

| Task | Chat | Review |
| --- | --- | --- |
| Explore files | `list_directory`, `find_files`, `get_file_info`, `read_file`, `search_text` | `git_read_file`, `git_search` at base or head |
| Inspect Git | `git_status`, `git_diff` for working-tree and staged changes | `git_changed_files`, `git_diff`, `git_history` between pinned commits |
| Delegate read-only work | `spawn_agent`, `followup_agent`, `list_agents`, `close_agent` when agents are enabled | Unavailable |
| Change files | `edit_file` and `write_file` if permitted | Unavailable |
| Run project commands | Configured names in local or worker chat, including queued local chats | Unavailable |
| Look up earlier chat evidence | `search_history` when [interactive history](configuration.md#interactive-history) is enabled | Unavailable |
| Query remote services | Configured services with tokens | Unavailable |

Each [project command](configuration.md#project-commands) is a separate
tool with the configured name and description. Call it with `{}`. The
host supplies the working directory, executable, arguments and limits.
Results include the status, exit code, elapsed seconds and bounded
combined stdout and stderr. Review the configured permissions before
enabling commands. File grants do not confine a process. Read-only
parallel chats and child agents never receive command tools.

[Port](../examples/port/README.md) uses the five filesystem readers across
the source and destination, including Git-ignored files within the grants.
Keep credentials outside both trees. Only conversion and repair can use
`save_target` on planned destinations, named project commands
or [`read_check_output`](PORT.md#reading-a-saved-check) for retained
diagnostics from this migration.
Each stage ends with a [submission tool](PORT.md#how-a-model-finishes-a-stage).
Port has no Git, chat history or service tools.

In a checkout, Chat uses Git's file list for discovery and directory
searches, skipping ignored files. Use the exact spelling of granted paths
and Git paths, including on Windows. Within a grant, recursive discovery skips links and accepts
ordinary Windows case differences in the starting directory.
If a case-only rename leaves the Git index with a different spelling,
use the current on-disk name for a direct file search. For Git-backed
discovery, align the names or search from a readable parent directory.
An explicit `read_file` can read ignored files or follow links when both
the requested and resolved paths are readable.
Keep secrets outside those grants. Read permissions
protect file contents sent to the model. Write permissions control which
files the tools may change. Filenames can still appear in messages,
activity output and traces.

Local and SSH tools exclude `.git` and `.mundane-llm-tools`. Inside
readable directories, listings, find and Git status can show names of
unreadable files, including hard links and the active local trace.
On Windows, a reparse point such as a junction stops live Git operations
in that scope.

Git may inspect working files internally to detect changes. Mundane
checks each path before returning contents in reads, searches or
unstaged patches. Status can therefore show a change with no corresponding
patch. Seeing a name never grants permission to edit the file.

Chat can propose several changes to one file in a single `edit_file` call.
For example, ask it to “Update both limits in one proposal.” The model
can send these arguments for one combined diff and approval decision.

```json
{
  "path": "limits.ini",
  "edits": [
    {"old_text": "min_jobs = 2", "new_text": "min_jobs = 3"},
    {"old_text": "max_jobs = 8", "new_text": "max_jobs = 12"}
  ]
}
```

Use either one top-level `old_text` and `new_text` pair or an `edits`
array of 1–32 pairs. Each block must match exactly once in the original
file. Blocks may touch but cannot overlap. A replacement cannot supply
the text for a later match. If any match fails, the entire proposal
stops before approval and the file stays unchanged.

If an exact edit fails, the tool asks for an existing block of text to
anchor an insertion or a fresh read if the text is missing. An empty
file has no anchor. For repeated text the tool reports the first two
locations so the model can include enough surrounding text to identify
the right copy. Only a unique match can proceed to approval.

For large projects, give `git_status` or `git_diff` a narrower `path` when
you know the relevant directory or Git's argument list is too long.
For `find_files`, a specific pattern such as `settings.toml` skips individual
checks on nonmatching files. The directory and junction checks still apply.

`git_diff` with `staged=true` shows changes in the index, even if the
working copy in a readable directory is hard-linked. The diff can omit
unchanged lines. Chat has no tool for reading an entire staged file.

Review reads committed versions. It requires Git with `--attr-source` on
the workspace host so an uncommitted `.gitattributes` cannot hide changes.
Diffs use the head commit's attributes. Searches use the revision being
searched.

Numbered file reads and searches count lines at LF boundaries, including
CRLF. In Git patches that contain carriage returns, Mundane displays each
one as `\r` and doubles literal backslashes to keep the two cases distinct.

In browser and CLI chat, ask for nearby lines when a match alone would
leave out the caller or a surrounding condition. For example, “Find
calls to `select_model(` and include two lines on each side.” The model
can use `search_text` with
`{"query":"select_model(","path":"mundane","context":2}`.
When the relevant folder or file is known, set `path` to it. Naming a
regular file searches it directly without invoking Git, even if Git
ignores it. Search still skips links and checks read access on every
call. On Windows, a broad Git search also checks directories for
junctions before asking Git for names.

- `context` accepts integers from 0 to 5. Zero (the default) returns
  matching lines only. Each file must be readable UTF-8 text up to 4 MB.
- With context, each path heads a group of numbered lines. `>` marks
  matches. Overlapping excerpts share lines within a page.
- `start` is the one-based match number. Repeat the same search with
  the suggested `start` to continue. If a single excerpt exceeds the page
  budget, the tool drops surrounding lines before shortening the match
  and labels omissions.

For a broad search, ask “Which files mention approval, and how many
lines match in each?” The model can use
`{"query":"approval","path":"mundane","view":"files"}`. Each file
appears once with its matching line count and up to five line numbers.
Several occurrences on one line count once. A sample can omit later
matches. Use `read_file` or search the file in the default `"lines"`
view to check the actual text.

In `"files"` view, `start` counts matching files, beginning at 1.
Keep the query, path and view when continuing. Files can shift between
pages if the working tree changes. Omit `context` or set
it to zero. Both views work over SSH. Migration searches, commit
review and history searches keep their own arguments.

`search_history` searches the current session for literal text, ignoring
case. For example, `{"query":"migration_ticket","role":"tool","start":1}`
returns excerpts of matching tool output with turn and message numbers.
Omit `role` to search all roles or choose `user`, `assistant` or `tool`.
Pages start at match 1. File excerpts include the original working-tree
path and line number. The tool accepts no path or session name. Earlier
history queries and results are excluded so a guess in a lookup cannot
become evidence in a later search.

To extend these lists, follow [adding a tool](../examples/adding-a-tool/README.md)
or [building a mode](../examples/adding-a-mode/README.md).

## Optional services for chat

Copy the service sections you need from the [example config](../config.example.toml).
Use the instance URL including any deployment
subpath, without an API suffix. Supply read-only tokens through the named
environment variables. Missing tokens disable only the affected service.

```toml
[services.confluence]
base_url = "https://wiki.example.internal/confluence"
token_env = "CONFLUENCE_API_TOKEN"
```

| Service | Available operations |
| --- | --- |
| [GitLab](https://docs.gitlab.com/api/search/) | Search project code, read files and inspect merge requests |
| [Bitbucket Data Center](https://support.atlassian.com/bitbucket-data-center/kb/bitbucket-search-api-results-do-not-go-beyond-999-records/) | Search indexed code, read files and inspect pull requests |
| [Jira Data Center](https://developer.atlassian.com/server/jira/platform/jira-rest-api-examples/) | Search with JQL and read issues |
| [Confluence Data Center](https://developer.atlassian.com/server/confluence/rest/v9230/api-group-content-resource/) | Search with CQL, read pages including CDATA code blocks and retrieve UTF-8 text attachments |
| [SonarQube Server](https://docs.sonarsource.com/sonarqube-server/extension-guide/web-api) | Find projects, search issues, inspect quality gates and measures, and explain rules |

To trace a ticket to code, use `/tools` to check that `read_jira_issue`
and `read_gitlab_file` are both on. Choose an issue with acceptance criteria
in its description. The Jira reader omits comments and custom fields.

> Read Jira STOCK-42. Compare the criteria in its description with src/stock.py
> on main in the GitLab project shop/orders. Would an order for the last
> five units succeed? Cite the requirement and the exact file and line.

Look for evidence from both services. If only one is available, check the
other service's token in the shell that launched Mundane.

For SonarQube, set `SONAR_TOKEN` to a user token with Browse access to the
projects you need. In chat, try “Check the quality gate for pull request
42 in `acme:api`. Show unresolved issues with file paths and line numbers
and explain the rules they triggered.” You can also specify a branch.
Omit both to use the main branch. Issue searches default to unresolved
findings and can be restricted to new code.

Remote results enter the conversation and can be sent to the configured
models. Use trusted endpoints. Service responses are limited to 4 MB and
redirects are refused. Attachments are read in memory. Saving text uses
the normal file tools and write policy. Review and doctor give the model
no service tools. The [connection checks](troubleshooting.md) in
`doctor --service NAME`, `--services` and `--all` contact services directly.

# Mundane LLM Tools

Mundane runs from source with Python 3.11+ and the standard library.
This specification covers the behavior that must survive changes to the
implementation. See the [quick start](../README.md#quick-start) for setup,
[examples](../examples/README.md) for workflows and the
[development guide](development.md) for testing and open verification work.

## Commands

### Optional desktop browser interface

Run `python -m mundane.browser` from source with a chat model. Start
with Chat alone. Read the independent boolean settings `review`, `merge`
and `port` under [`[browser]`](configuration.md#browser-workflows) at
launch. Each defaults to false. Hide disabled workflows and reject
their API requests. Skip Merge and Migration setup when disabled.
Keep terminal workflows, chat tools, grants, command trust and approval
policies independent of these settings. The disposable demo enables
Chat, Merge and Migration, plus Review when Git setup succeeds.

Load the same workspace grants and write policy as terminal chat.
Show the effective mode, roots, workspace tools, configured service tools
and history search when recording is enabled. Keep credentials and service
requests in Python. Expose only a fixed check per enabled service and a
timestamped last result. Never probe automatically or accept a service
URL from the page. Keep slash command execution in the CLI and keep the
CLI usable without the browser package.

Use the same session store, scope checks, locks, retention and compaction
as interactive terminal chat. Start fresh and list compatible scoped
sessions. Let the user choose the first save name locally. Require explicit
confirmation before deleting an inactive session or discarding unsaved
context. Keep rejected names editable in place. Match spaces and hyphens
equally in the session filter. Unsent drafts belong to the tab. Ask before
replacing a draft with a suggestion or retry. A stale selection cannot
authorize changes to a different session.
Switch the transcript and context together. Page the displayed transcript
and export all its pages as Markdown, text or JSON. Include user exchanges,
final answers, saved summaries, errors and file outcomes. Exclude internal
prompts and raw tool records. Never replay model calls on load.
Show local send and reply times on hover when known. Preserve the original
times across saves, loads and compaction for retained messages. Store epoch
milliseconds alongside the context and in recorded exchanges. Keep these
values out of model requests. Leave times unknown for older messages.
Use the same public entries for paging and export. Limit state polls to
24 completed entries. Keep up to 60 activity events for the latest chat
turn separately from file outcomes. Clear that activity on a session switch.
Use server wall-clock milliseconds for activity entries, file outcomes,
pending decisions and job start and finish times. Keep the original times
across polls and reloads. Use a monotonic clock for elapsed time and expiry.
Listing advertised models leaves the active chat and model unchanged.
Keep model IDs, translator state and tool selection per open chat. Use
the primary chat's selections for browser review and enabled migrations.
Preserve a separately configured migration review model.

Bind to IPv4 loopback on a dynamically assigned port. Serve only named
first-party assets. Authenticate API calls per launch, validate the host
and reject foreign origins. Render untrusted responses as text. Preserve
the active turn across page reloads without replaying submissions. Support
up to eight live chats per local launch, each with a distinct ID, session,
history, client, diagnostics and stop event. Select a chat independently in
each tab. Scope requests to the intended chat and revision. Polling the list
of chats must never extend an approval's lifetime. Allow one outstanding
job per chat. Execute jobs in submission order by default. Cancelling a
queued turn must never dispatch it or write to its saved conversation.
Check for cancellation before dispatching queued
work. Stopping a chat turn discards its working copy, preserves
previous exchanges and prevents any further calls for that turn.
Show live activity and estimated context, then publish the complete answer.
Shutting down stops workers before releasing all session locks. Warn
interactive users before discarding idle unsaved messages on Ctrl+C.

With `--parallel-chats`, allow up to two local read-only chat turns to
overlap. Keep additional chats read-only. Keep write-capable turns and
all other jobs exclusive on the main thread. Never pass a queued
exclusive job. Serialize turns with a configured token budget.

With `write_approval = "always"`, show the path and a unified or side-by-side
diff before enabling a decision. Only one authenticated
decision for the current turn and random proposal ID may release the
waiting tool. Never accept file contents or paths from the decision.
Keep the approved text in the tool, recheck the target and reject stale
files. Rejecting skips that change. Stopping cancels the turn. Expire a
pending decision after 90 seconds without an authenticated state poll.
Keep approvals out of saved sessions. Report actual tool write outcomes
independently of the model response, including on cancellation or failure.

Resolve both revisions on the workspace host. Browser review defaults to
comparing their unique best common ancestor with Head. If there is no
unique merge base, report the problem and leave the last comparison intact.
Offer **Branch tips** for direct comparison. Pin the effective pair once
and use it for the file list, guidance, review, citations and export,
including after an SSH reconnect. Keep chat context, history, write tools
and uncommitted files out of the review.

Show the scoped file list, persistent changes and narrative
overview for the same comparison. Place inline findings only at explicit
primary locations matching the revision side, path and patch line.
Keep the whole report available when a finding cannot be placed. Link
supporting evidence to pinned code. Distinguish the previous result from
edited inputs or a failed comparison, even when opening a citation.
Copy and download the report locally. Keep the latest comparison in
server memory across page reloads.

Stream one file's patch preview at a time, up to 500,000 UTF-8 bytes
or 5,000 lines per page. Mark partial pages and omitted oversized lines.
Support forward and backward paging with accurate line numbers on both
sides. Apply these bounds only to the browser display. Review tools must
retain access to the full pinned comparison regardless of navigation.

Let the browser read committed evidence during a review without modifying
its job, progress, result or cancellation state. Use an authenticated
comparison ID, list and index to resolve paths on the server. Bound
concurrent reads and check each independent workspace against the pinned
commits and read scope. Reject stale comparisons and superseded citations.
Resolve refs again on every comparison. Assign a fresh comparison ID on
success and reject evidence from earlier IDs, including in-flight reads.
When the effective base, head and comparison mode are unchanged, retain
the report, findings, citations and review activity. Otherwise clear the
active review and retain one previous report for separate viewing and
download with its original commit IDs and mode. Keep this copy through
unreviewed comparisons. Never apply its citations to the new diff.

With `--worker`, use the configured worker and keep HTTP, model requests,
approvals and storage local. Report disconnections and uncertain saves.
Require verification through the same worker configuration before further
edits, including migrations that can edit files or run checks.

Offer Migration only alongside Chat. When enabled, apply both chat and
migration configuration checks. Require matching workspace grants and
start a separate migration worker with `--worker`.
Serialize migrations with other jobs and reject
stale or mismatched replies. Preserve the selected checkpoint, pause
state and migration activity across chat and review jobs.

Use the CLI workflow and its
locked checkpoints, recheck current grants, and bind each interactive
response to a unique pending prompt. Use the workflow's question type
and eligible IDs to choose controls. Treat model questions as plain text.
Allow pausing creation until directory checks finish and before writing
the first checkpoint. Never accept a command definition
over HTTP. Explain blocking plan errors at the approval action. Name the
next guided step and keep resume actions beside the paused state. Show
configured check outcomes separately from integration review completion.
Show components, dependencies, recovery state, approvals and reports.
Keep setup and inspection without a model available in the Port CLI.

### Merge assistance and change transfer

[Merge](merge.md) shares plans between the CLI and the primary browser
chat. Analyze Git changes, inspect conflicts or transfer changes to a
working tree. Leave staging, commits and control of Git operations to the
user. Analysis and drafting must leave project files unchanged.

Scope saved plans to the workspace, host and readable directories.
Lock each plan for updates. Recheck the destination and relevant Git
state before saving. Require write access and explicit approval of each
file diff even under `write_approval = "never"`. Treat custom draft
instructions and changed destinations as reasons to review earlier saves
again. Record an interrupted save for reconciliation against the file.
Run only approved, named non-writing checks. Never automatically repeat
a save or check with an uncertain outcome.

### Software migration

[Port](PORT.md) coordinates planning, conversion, review and repair.
Only the port package owns migration state and approvals. Each stage
starts a fresh turn with a restricted set of tools. Planning and review
are read-only. Conversion and repair can edit approved destinations and
request Port commands. Keep migration tools out of chat and commit review.
For a missing or empty planned file, accept full contents. For a nonempty
file, require a unique exact block to replace.

Require two separate existing trees within the workspace and readable
grants in both. Clip writes to the destination. Port reads live files,
including ignored files, and assumes a stable source. Store the migration
outside both trees. Allow one writer per migration. Atomically record an
unknown outcome before launching each edit or command. Confirm it only
after execution or reconciliation. Never automatically replay uncertain work.

On resume, recheck host, workspace, canonical project paths and read scope.
Reconcile edits against disk and preserve manual changes. Bind command
approval to the host, destination and command definition. Record baseline
checks separately from later checks and [model reviews](PORT.md#review-and-correction).

### Chat

Keep a conversation in memory with optional [saved sessions](#chat-commands-and-sessions).
Apply the [write policy](configuration.md#workspace-and-directory-permissions)
in native and delegated modes. Omit unavailable tools and recheck permission
at execution. Terminal approval requires interactive input and stderr.
Only a case-insensitive `yes` after trimming whitespace approves a terminal preview.
Respect refusals. Trace output grants no edit tools.

Allow up to four PNG, JPEG or WebP images totaling 6 MiB per chat turn.
Check signatures and require canonical base64 data URLs in authenticated
browser submissions. Preserve the existing text limit. Never fetch an
image from a URL. Terminal `/attach PATH` reads a local file through the
workspace read grants. Reject this command under SSH. Clear pending
images on `/detach`, submission, loading a chat or clearing context.
Show the pending count and recipient before each terminal prompt.
Preserve earlier attachments on a failed addition and require detaching
before changing the primary model ID. On failure or cancellation of an
image turn, remind the user to reattach before retrying.

Use only the latest successful explicit primary model listing to warn
about advertised lack of vision. Treat missing information as unknown.
Track actual primary ID changes for browser attachment consent even if
display names are redacted.

Include images only in the current turn's primary inference calls,
including retries, tool follow-ups and final requests. Use Chat
Completions `image_url` or Responses `input_image` parts. Keep a count
in the text conversation. Omit attachment data and filenames from
summaries, translator requests, traces, activity, saved chats and
exports. Reject direct echoes of the attachment before logging replies.

Report each confirmed local or SSH save on stderr immediately, even if
the next model request fails. If writing or closing an opened file fails,
warn the user and the model to check that file for partial changes.

For a small change, prefer `edit_file(path, old_text, new_text)`. Require
one exact match for a nonempty `old_text`. For empty `old_text`, request
an existing anchor if the file has content, otherwise explain that
an exact edit is unavailable. For a missing match, request a fresh read. For
ambiguous text, report the first two starting lines, or columns on the
same line, including overlaps. Require a unique block before proposing
any change. Port uses the same checks on existing files.

Chat also accepts `edit_file(path, edits)` with 1–32 pairs of `old_text`
and `new_text`. Reject mixed forms. Match every pair against the same
original file, in any order. Reject the whole batch on a failed match
or overlapping blocks, identifying the affected entries by their
one-based positions. Adjacent blocks are valid. Apply the existing size,
approval and write checks to the combined proposal once.

If the file changes while approval is pending, reject the stale edit and
tell the model to reread the file. Require a new proposal and fresh
approval. The reread is guidance,
with no separate tool-call requirement for stale proposals.

For a diff that keeps uniform Windows line endings, label the preview
CRLF once. Keep mixed endings, line-ending changes, control characters
and missing final newlines visible. Compare the original and proposed text
before escaping it for display. Distinguish literal escape sequences from
control characters. Preview formatting never changes the bytes written.

### Review

Run one noninteractive conversation with a predefined review prompt and a
read-only set of tools. Pin the comparison before contacting the model.
Two-commit terminal review compares the two supplied snapshots directly, as in
`git diff <base> <head>`. Never check out either commit or mix uncommitted
changes into the evidence.
Use Git's [attribute source](https://git-scm.com/docs/git)
option to read `.gitattributes` from the head revision for comparisons
and history, and from the searched revision for `git_search`. Fail review
if Git lacks `--attr-source` support. Keep the existing trust assumption
for Git configuration and repository metadata.

Give the model the resolved IDs and access to the permitted diff, history,
and file reads and searches at those revisions. Exclude working-tree tools from
review. Let the model choose which surrounding code to inspect. Large diffs
must be available in smaller pieces by file or range.

`review --staged` compares HEAD with the index. `review --uncommitted`
compares HEAD with the net tracked working changes, including staged
additions, intent-to-add files present on disk, and tracked deletions.
Missing sparse-checkout files use their index versions. Neither mode
includes untracked files, changes the checkout or index, or offers history
tools. Both use permitted HEAD `AGENTS.md` and HEAD attributes, and keep
changed paths, patch, source, search and citations on the same captured
versions. `base` is committed HEAD and `head` is the captured target.
Require an initial commit and an index without unresolved conflicts. If a
capture changes while being taken, stop and ask the user to retry. The
browser also checks snapshot identity when reopening local evidence.

Working-tree capture uses built-in Git conversion, not external drivers
or checkout-local attribute overrides. If HEAD assigns a named filter to
a permitted tracked path, or the index contains an in-scope gitlink, stop
and suggest staged review. Per pass, capture allows up to 16 MiB per
regular file, 1 GiB of file data scanned, and 256 MiB of raw data copied
into temporary storage for conversion. If a limit is exceeded, stop and
suggest narrowing scope or using staged review. Staged review uses recorded
blobs and gitlinks as-is.

The review prompt asks for regressions introduced by the change. Follow
changed behavior into callers, dependencies, and tests where relevant.
Start with an overall assessment. Order findings by impact. For each, give
a severity and cite a primary revision, path and line in its heading.
Describe a concrete failure scenario, consequence and suggested fix. Report
missing evidence or incomplete coverage. Say when no actionable issues
were found. An empty diff can be reported immediately without a model call.
For a restricted review, state the permitted scope and qualify any claim
about an empty diff or absence of findings accordingly.

Write the report to stdout. A completed review exits successfully even
when it finds problems. Invalid revisions and failed or incomplete runs
produce a diagnostic on stderr and a nonzero exit status.

### Endpoint diagnostics

By default, `doctor` checks the configured tool caller with a synthetic request.
Check the handoff too when a translator is configured. Never send project
data or run workspace tools. Identify the failing step and exit nonzero.

Use `doctor --worker` to start the worker and inspect its workspace grants.
`doctor --services` probes configured chat services with the same read-only
requests as the browser's **Check** buttons. `doctor --service NAME`
selects one service. These targeted checks work without a model.
`doctor --all` validates the effective browser switches, agent settings
and history settings. Check the workspace, configured services and model
workflow independently. Check `port.baseline` as part of the workspace
check regardless of the browser's Migration setting. Use the SSH
workspace when configured, otherwise the local workspace.
Continue independent checks after a failure. Exit nonzero if any failed.

[Model discovery](interactive.md#discover-models) uses the primary
endpoint's `GET /models` without requiring a model name or translator.
Validate the list before probing. Preserve the first occurrence of each
ID in server order. Keep advertised capabilities separate from probe
results. Listing alone sends no completions. Probe each distinct ID
natively, continue after failures and exit nonzero for a failed probe
or an empty probe list. Other commands do not require discovery.

### Debugging

- `--verbose` writes event names, model or tool labels and available timings
  to stderr. It shows the fraction of input tokens served from cache
  when the provider reports it.
  Retry and error messages also appear without this flag.
- Browser and demo `--verbose` report queue, action and independent evidence
  times. Include model roles, tool names and migration command durations.
  Omit polling, typed model IDs, arguments, file paths, headers and content.
  Keep CLI chat and review totals separate from JSON Lines traces.
- In local chat, review and Merge, `--trace PATH` requests a new JSON Lines file of model
  requests, responses, and tool activity, including delegated calls.
  Response events include `cache` statistics or `null` if unavailable.
  Require a permitted write location and refuse to overwrite an existing
  file. The application owns this output. It grants no write tool to review.

Exclude credentials and authorization headers from both outputs. Warn that
traces can contain source code and conversation text. Tracing is off by
default and provides no session resume capability.

## One conversation loop

One user message starts a turn. A standalone review uses one turn. Each
round consists of a reasoning response, any translation of that response,
and the resulting tool calls or clarification. The round counter resets
for each turn. HTTP retries stay within the current round.

1. Select the command's instructions and allowed tools. Add the user's
   request or the review inputs.
2. Check the context budget, then ask the reasoning model what to do next.
3. Return its answer or obtain tool calls using the configured mode below.
   Join text parts into one string. Allow absent or null content alongside
   calls. Reject unsupported content. Before executing the first call,
   verify that message content and tool calls can be encoded as UTF-8.
4. Process calls sequentially in the order returned. For each, check the
   allowed tools, arguments, permissions and any required approval. Record
   the result or tool error and continue with the next call. Send all
   results together on the next reasoning request. A batch counts as one
   round. A malformed call envelope or cancellation stops the turn.
   Completed writes stay on disk. Repeat until the model answers or
   enters the final round.

Reserve the last configured round of each chat turn and review for the
primary model to answer from the evidence already available. Disable tools
and skip translation in that round. Use the base instructions without
delegated tool descriptions or protocol stop strings. Ask for remaining
uncertainty or incomplete work. Reject an empty answer or another tool
request and report the turn as incomplete. Keep this instruction out of
later turns and saved sessions. A limit of one makes the entire turn
answer-only. Accept HTTP examples such as `Request: GET /health` in answers.
Reject a request for a named tool or an explicit tool call with JSON arguments.

[Port stages](PORT.md#how-a-model-finishes-a-stage) and model-generated
[Merge drafts](merge.md) require a structured submission. Reserve the last
round for the stage's submission tool (`propose_change` for Merge). Keep
translation enabled when configured.

Detect consecutive identical calls with the same arguments and unchanged
results, including errors. Warn the model on repetition. If it repeats the
same call again without progress, stop the turn and explain why. Keep the
round limit as a backstop.

Show activity on stderr before model requests, tool calls, and compaction.
Show completion or failure and make it clear when chat is ready for input.
Include the target path for file tools. Escape control characters and keep
credentials, search terms and file contents out of progress messages.

Send answers and reports to stdout and progress to stderr. Use UTF-8
for piped questions and redirected stdout. Keep streaming off by default.
Only interactive native text chat may preview partial model output. Keep
previews out of saved sessions and traces. Accept a streamed decision
only after its terminal event and validation. Never retry a broken
stream as a fresh generation after a successful HTTP response.

### Interactive layout

Follow the [terminal layout rules](interactive.md#interactive-layout).
Preserve scrollback and use plain progress on redirected stderr. Recheck
dimensions before acting on a menu key after resize. Never accept a
hidden completion. In either layout, clear pending input after displaying
the diff and before requesting approval. Skip the write if clearing fails.

In interactive chat, Ctrl+C during a turn or command returns to the prompt.
Commit changes to conversation history only when the command or answer
output finishes. Keep earlier turns intact on cancellation, even during
manual compaction, loading or clearing history.

File changes already applied stay on disk. Allow cancellation during a
preview or approval. Once a local file write starts, finish writing and
closing the file before handling Ctrl+C. Report the saved path on success.
If the write also fails, warn that the file may be incomplete and honor
cancellation before any further model request or tool call. Treat an
interrupted remote write as [uncertain](#ssh-workspaces) if its result
has not arrived.
At the idle prompt, Ctrl+C keeps a held message for review. Otherwise
it requests an exit. Keep exit status 130 for
interrupted noninteractive runs, review and doctor.

### Chat commands and sessions

Handle [slash commands](interactive.md#chat-commands) locally. Reject
unknown commands. An initial `//` sends a literal slash to the model.
Plain chat starts fresh. Explicit resume selects the newest compatible
session. Never silently switch if it is busy or damaged.
On load and resume, show the current model, translator mode, chat tool
count and effective write policy.

Show the current saving status at each interactive prompt. When terminal
input and a visible output stream are available, check for unsaved turns,
changed summaries, pending images or unsent agent selections before
exiting, clearing or loading a session. Offer save, discard and cancel. Only offer saving for changes to
the conversation. Default to cancel and clear queued keys before asking.
Keep active messages, pending images and selections on failure or cancellation.
If end of input requests an exit and input ends again during confirmation,
warn and exit. Preserve noninteractive command behavior.

Allow model selection by printable ID on the primary and translator
endpoints. List each endpoint separately. Keep the API, credentials,
timeouts, context limits, diagnostics and token budget unchanged. Allow
each role to reset to its startup selection. Keep choices when loading
a conversation into the same chat. Start additional local browser chats
with the launch settings. Clearing a chat, including **New chat** over SSH,
keeps the selected models, mode and individual tool preferences. On load or
clear, reset subagent availability to the launch default. Exclude these
choices from stored sessions.
Reject unrecognized double-dash options on `/model` and `/translator`.
After an explicit primary catalog listing, show any difference between
the selected model's advertised context window and the configured limit.
Leave the configured limit unchanged.
On a primary ID change, discard Responses API reasoning replay items
while keeping the visible text and tool calls with their results.

For Chat Completions, allow translation to be switched on and off between
turns. Use the configured translator when present. Otherwise start in
native mode and use the primary endpoint with its startup model ID as the
translator default. Remember the selection while disabled. Rebuild system
instructions and tool schemas on each switch. Convert past native calls
and results to text on entry to delegated mode and never replay them.

Support [steering and queueing](chat-steering.md) in browser chat and
supported interactive terminals. Accept only one pending text input per
live chat. During a browser turn, submission opens a choice between
queueing a follow-up and steering the current question. Block additional
submissions while either is pending. Keep Stop separate. During a direct
assignment offer only a queued question for the lead. Never redirect an
addressed draft to the lead because the chat became busy.

Interrupt an ordinary model decision or translation when steering wins
the race with completion. Discard unused calls. When the lead delegates,
interrupt the current assignment and skip waiting siblings. Keep finished
reports available to the lead. During ordinary tool execution
accept directions for after the full batch. Block steering at approval
and during the reserved final request. Preserve completed calls, the
original timestamp, attachments and round limits. Append each direction
in chronological order within the same turn. Record one final answer.
Never treat steering as permission to write.

Start the queued question as a new turn only after the preceding answer
and any required save succeed. Keep the existing workspace scheduling
order. Hold pending input on interruption or failure. Never automatically
replay it on load or interpret queued text as a CLI command.

Allow individual chat tools, a filtered selection or all chat tools to be
disabled and restored between turns. Accept only tools registered at
startup. Validate a filtered selection as a nonempty list of distinct
tool names before applying the whole change together. Keep tools outside
the selection unchanged. Use the enabled
subset for schemas, instructions and execution while retaining the same
workspace grants and approval policy. With every tool off, answer directly
without a translation request. Show enabled translation as paused and
resume it automatically when a tool is re-enabled. Keep tool selection
per open chat across conversation loads. Leave service checks, review,
Merge and Port independent.

On the first `/save`, request a short name with tools disabled and a
512-token limit. Fall back to `session` on failure. Repeated saves update
the same session. Load and delete require unambiguous names. Deletion
requires interactive confirmation and an inactive session. Rename preserves
identity and retention. Clearing context detaches the session while
preserving stored data, individual tool preferences and rate limits.

### Subagents

Support [direct assignments](interactive.md#ask-subagents) and lead
delegation in CLI and [browser chat](../mundane/browser/README.md#ask-subagents).
Use the same [defaults and persistence](configuration.md#saving-subagents).
Allow availability changes between turns. Disabling agents preserves the
roster and removes their tools from the lead's requests. Keep each agent's
working history private. Share parent dialogue only as selected per task.

Execute a group of up to four assignments in order, with one worker active.
An opinion agent uses supplied text only. An explorer can use a subset of
the original workspace readers still enabled. Publish ordered direct reports
as one answer in the parent conversation. For lead assignments, let the
lead synthesize a reply. Adopt agent updates only with the completed turn.

### Session storage and resumption

Start a fresh conversation unless the user explicitly resumes one.
Keep history search within the current session. Session branching and
cross-session search are out of scope.

Use one application-generated ID per conversation. Store its files under
`.mundane-llm-tools/sessions/<id>/` beside the last loaded, resolved config.
Names are display labels and never determine filesystem paths.

| File | Contents |
| --- | --- |
| `metadata.json` | Version, ID, name, times, turn count, workspace, read scope, retention, active context file, committed history boundary, saved agent index when present, recent browser operation receipts and any unanswered prompt |
| `context.json` or `context-2.json` | Working context with summaries and recent messages |
| `history.jsonl` | Original recorded exchanges, including evidence removed by compaction |
| `agent-<id>-<slot>.json` | Private agent checkpoint selected by the parent metadata. Slots alternate between 0 and 1. New writes pair each checkpoint with a matching generation in the index. |
| `.lock` | Operating system lock held by the active writer |

Apply the [history settings](configuration.md#interactive-history) only
to interactive chat. When enabled, create storage on the first completed
turn using a provisional name derived locally from the redacted question.
Update it on completed turns and successful manual compactions. Kept chats
also autosave these changes when recording is disabled or input is piped.
In those modes leave search disabled and existing logs untouched.

Before sending a question in an existing chat that autosaves, atomically
store the redacted question in metadata. Keep completed context and history
intact. Stop before contacting the model if the write fails. Show an
unanswered question on load without replaying it. Replace it on the next
send and clear it when committing a reply.
If recording a completed turn fails, allow a manual save before the next
turn to commit both context and history exactly once. Exclude cancelled
and unfinished turns from recorded history.

In browser Chat keep up to 128 recent file and command receipts in
session metadata. Keep a timestamp, turn association, operation name or
permitted path, outcome and turn status. Never copy a diff, command output
or private agent report into the receipts. Checkpoint receipts as they
arrive when autosave is enabled, including during the first turn. An
interrupted first turn can have a pending question and an empty context.
Leave unsaved chats in memory when history is off. Display historical
results separately from live evidence. Loading a receipt must never run
a command, send a request, or apply a change.

If publication cannot be verified, block further turns, compaction and
agent closure until a save retry or reload resolves the uncertainty.
Check for publication even if releasing the catalog lock fails. Accept
older agent checkpoints without a generation only when the index also
lacks one. Reject mismatched generations after a partial restore.

Restore the saved working context directly. Reconnect the same session's
recorded history when enabled and continue its numbering. Loading alone
never calls a model, repeats a tool, or recomputes a summary. Use current
instructions, tools, credentials, permissions and model settings. Allow
model changes. For delegated mode render native calls and matching results
as text. Native mode accepts previous text exchanges. Apply the current
context budget on the next turn.

Require the same resolved workspace and continued read access to the
recorded scope. For [SSH workspaces](#ssh-workspaces), also match
the configured SSH destination. Treat existing sessions without a
destination as local. Keep unscoped legacy imports local. Refuse a
narrower scope before exposing stored content.
Never restore write grants or approvals. Allow only one writer per session.
Lock and validate the target before switching. On failure or cancellation,
keep the current conversation and its search history. Release the old
session on a successful switch, clear or exit. Wait for brief changes to
the session list, but report a busy conversation immediately. Check the
committed metadata before both saving and renaming.

Write the next context to the inactive file, then atomically replace
metadata to commit the new context and log together. Remove the previous
context after success. Ignore any uncommitted log tail and replace it on
the next append. Manual compaction leaves the original exchanges intact.

Coordinate catalog reads with file replacement in the same process.
On Windows, another process can briefly prevent replacement of a session,
Merge plan or Port checkpoint or report. For Windows errors 5 and 32,
retry only the replacement of the prepared file after 10, 20, 40 and
80 milliseconds. Release the in-process catalog lock between attempts.
If replacement still fails, report the error. If Merge already saved the
file, tell the user to reopen the plan to reconcile it. Never repeat an
edit, command or model request to retry a save.

Keep old named JSON snapshots available for explicit `/load`. Warn that
they lack scope metadata and require a trusted selection. Validate before
loading. On the next automatic or explicit save, import the snapshot as
a kept session under its existing name. Preserve the original file and
avoid duplicate entries in the picker. Exclude legacy files from `--resume`.
Never guess which standalone log belongs to a snapshot.

Reserve `.mundane-llm-tools` throughout the workspace, even after a config
change. Exclude both the exact name and its descendants from file
operations, discovery and Git tools. Create a local `.gitignore`. Keep
session files private and warn about plaintext code and conversation
content. Reject unsafe links and invalid session data. Redact known
credentials without changing message roles or protocol labels.
Preserve header examples in saved conversation text and tool arguments.
Only mask configured credentials in those strings. An unconfigured secret
in a pasted header may therefore be stored in plaintext.
Validate UTF-8, supported versions and one result per native call,
including repeated IDs, before saving and restoring context. Support text
parts in native tool-call messages. Exclude the system prompt and configured secrets.

### Optional interactive history

Expire only inactive, unkept sessions past their retention period.
Keep unknown data and locked sessions. Move a session out of the picker
before removing its files. Warn on cleanup failures and retry unfinished
removals at the next startup with interactive history enabled.

Record each successful turn after displaying its answer. Keep original
user messages, assistant replies, tool calls and tool output even when
automatic or manual compaction replaces them. Record completed tool rounds
without changing call validation or execution order. Redact known credentials,
including JSON-escaped quotes and backslashes in tool arguments.
Exclude system instructions, hidden reasoning, summaries, search results
and cancelled or failed turns. Assign turn and message numbers. Report a
failed append and keep the displayed answer in the active conversation.

Expose `search_history` only for the active log and earlier completed tool
rounds from the current turn. Preserve calls in the log but exclude earlier
history queries and their accompanying assistant text from search hits.
The model cannot select paths or sessions, resume a chat or search other
conversations. Return bounded, paginated excerpts with surrounding text,
turn, message, role and tool name. Use case-insensitive literal matching
on a single line, optional user, assistant or tool filtering and a one-based
match offset. Limit the excerpt page to 3,000 characters plus the paging
hint. Keep the working-tree path and source line number on file excerpts,
including matches late in a long line. Treat hits as historical evidence.
Verify current state with the ordinary permission-checked tools.

### Prompts and repository instructions

Keep chat, review, translation, compaction and Port prompts in
`mundane/prompts.py`. Merge defines its analysis and proposal prompts in
[engine.py](../mundane/merge/engine.py) and [changes.py](../mundane/merge/changes.py).

Load one optional `AGENTS.md` at the workspace
root if readable. Chat uses the working copy. Review uses the base commit
so a proposed change cannot rewrite its own review instructions. A review
restricted to subdirectories skips root guidance. Include at most 8,000
characters. Do not search parent directories. Project guidance may describe
conventions and review priorities. It cannot change permissions, tools, or
configuration.

### Model interaction

Use one HTTP client for OpenAI-compatible Chat Completions, Responses and Models.
Default to Chat Completions and [opt into Responses](configuration.md#model-api)
only through configuration. Set request timeouts and report endpoint errors clearly.

Native models receive the available schemas directly. In
[delegated mode](configuration.md#optional-two-model-mode) the primary
receives the text protocol and available tool descriptions before the
workflow instructions, then receives results as text. Each reply can
request a batch of actions or answer the user. Give
the translator just its instructions, schemas and the latest primary
reply. It can translate prose or explicit requests into ordered calls,
accept the primary answer or ask for clarification. If any action is
ambiguous, clarify the whole batch without executing calls. This includes
translated calls that conflict with an explicit leading `ANSWER:` label.

Send the `END_REQUEST` and simulated tool-result stop strings only to
the delegated primary during investigation and the delegated doctor
probe. An output token cap does not determine whether to use them.
For exact names in `model.local_stop_models`, omit the unsupported field
and apply the same earliest stop locally to the validated, complete text
before translation, logging and history. Account for full provider usage.

Only the application executes tools. It enforces the same validation and
permissions in both modes. If a translated batch includes a project
command, require one explicit primary request per call, with matching
names, order and count. Ignore blank lines and reject indented code
examples. Require empty argument objects for the commands on both sides.
For other tools the translator supplies the arguments, even in a mixed
batch. With `write_approval = "never"`,
a permitted translated write can run without a preview even when the
primary used prose. Doctor and live turns validate the same tool call
fields, including a nonempty call ID. Doctor expects exactly one probe call.
Define its integer argument with the shared tool schema and require the
returned value to be exactly 42.

### Context management

Estimate input size locally, including instructions, tool schemas,
any delegated stop strings and 1,024 tokens per attached image.
Use the configured context window, limited by `tokens_per_minute` when
enabled. Reserve `[model].compaction_buffer_percent` of this window for
the reply and estimation error (integer 1–99, default 15). Start automatic
compaction when the next input exceeds the remaining budget. Bound tool
output, mark truncation, and tell the model how to request the next portion.

For tool-enabled Responses requests, use the previous provider input count
for an unchanged prefix, including cached tokens. Estimate newly appended
material locally. Check the model, system instructions, tool schemas,
messages and reasoning replay before applying a measurement. Keep only
the last measurement and a fingerprint in memory. Use local estimates for
images, shared rate limits, summaries, changed prefixes and missing or
invalid usage. Keep the history and outgoing request estimates separate.
Use the same history estimate for the meter and the compaction decision,
allowing for temporary final instructions.

Before switching to an answer-only round, verify the ordinary prefix with
its original tools and instructions. If it matches, retain the full
provider count and add the replacement instructions and all appended
evidence. Reserve the final reminder once. Use this estimate only if it
reduces the local estimate for the actual final history. Never increase
the outgoing estimate by counting removed tools or both prompts. Discard
this adjustment after compaction and retain the one-retry rejection limit.

Both `[model]` and `[translator]` accept `max_output_tokens`. Zero or
omission leaves the provider's default in effect for ordinary replies.
A positive integer caps every generation on that endpoint, including
summaries, probes and session names. Smaller task and window limits win.

For Chat Completions, resolve the output field per request using the exact
model ID in `chat_token_parameters`, then the endpoint's `chat_token_parameter`
setting (default `auto`). See [configuration](configuration.md) for the
automatic mapping. Send only one cap after rate limiting, preserve it on
context recovery and never retry to negotiate a field name. Responses
always uses `max_output_tokens`.

When space runs low, ask the primary model to update working notes for
the current task. Supply that task as context for each batch. Merge prior
notes with new evidence, retaining constraints, decisions, reasons, edits,
refusals and unresolved questions. Correct superseded information. Use
the detail the work needs, without a fixed word count. Ask for Markdown
sections appropriate to chat or review. Accept useful free-form notes too.

Keep the system prompt, current request and latest complete tool exchange
intact. During automatic compaction, keep additional recent rounds and
whole previous turns while they fit within half the history budget,
including the pinned content and tool definitions. In chat, keep up to a
further tenth of the history budget for the newest complete user requests
from the summarized portion. Reserve room for at least 128 summary tokens
or the configured output cap if smaller. Keep earlier requests in order
before the summary. Never count delegated tool results as user instructions.
On a provider rejection keep only the mandatory portion verbatim. Manual
`/compact` can summarize everything after the system prompt.

Reduce tool results only in the older transcript sent for summarization.
Reference identical long outputs only within the same summary request.
Pack the original exchanges first so a smaller retry still has its own
evidence. In both chat and review, send each distinct result in full
to the summarizer. Leave fragments intact and flag missing portions of
the original tool output as unverified. Preserve requests, result headers
and tool IDs.

Keep calls with their results when batching the transcript. If one exchange
alone is too large, label each result with its position in the batch.
Preserve native call IDs across fragments and match repeated IDs in
execution order. For delegated calls, include the individual request line
when the count and order of tool names match the results. Otherwise retain
the tool headers for a batch or the decision for a single result.

If the provider rejects a summary request for size, retry once from the same
evidence with half as many transcript bytes. Keep the retry's output limit
at or below the first attempt's limit so the total request gets smaller.
Keep that ceiling on subsequent batches of this compaction.

A long single review can compact completed tool rounds before it finishes.
Summarize the investigation across batches. Keep verified findings with
their source locations and consequences, checks already made, unresolved
questions, next checks and coverage gaps. Preserve the tool's before and
after evidence and take line numbers only from numbered reads. Use that
evidence in the final review. Distinguish repository claims
from verified evidence and tentative concerns from confirmed regressions.
A comment alone cannot establish prior behavior. Look for a patch or a
comparison of both revisions.

Allow up to one fifth of the estimated older history for summary generation,
with a 2,048-token allowance for short histories to accommodate reasoning.
The model can finish sooner. Each batch must fit the effective
window alongside the task, prior notes, summary instructions and generated
tokens. Further limit the last batch's output to the space remaining after
the summary label, message overhead, tools and preserved history. Only
replace history when the result fits and reduces the estimated input size.
If manual compaction would leave the conversation the same size or larger,
keep the original, report that outcome and continue the session, even if
the proposed summary exceeds the budget.

If the endpoint rejects an oversized request, compact further and retry once.
Keep the original request's tool settings and never increase the output
limit sent on the rejected attempt. In a delegated
investigation, preserve the primary tool instructions and both stop
strings. The intermediate summary uses neither tools nor stop strings.
If the request still cannot fit, explain the limitation and stop the turn.

### Prompt caching

Keep shared instructions stable and place changing inputs after them.
Keep tool names, descriptions, schemas, and ordering stable for a given tool
set. These conventions allow endpoints that support
[prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching)
to reuse a matching prefix.

### Shared model rate limit

Apply the [rolling token budget](configuration.md#shared-token-limit)
across all model roles and turns, including probes, summaries and retries.
Exclude service calls. Reserve input and response space per attempt,
then replace estimates with reported totals. A wait consumes no round
and never repeats completed tools. Compact or fail if a single request
cannot fit.

### Slow and interrupted connections

Keep the foreground responsive to Ctrl+C while connecting, reading a
response, backing off or waiting for the token budget. On cancellation,
shut down the connected socket, including during proxy negotiation or
the TLS handshake. DNS and TCP connection attempts can finish in the
background. Close a late connection before sending the request. Discard
late responses without retrying, running tools or updating history.
Release the current prompt estimate if cancellation precedes connection
setup completion. Retain it once transmission may have begun, and keep
all earlier charges. A server may continue processing a request after
the client disconnects. On Windows, a blocked read may last until the
peer closes its end or the socket times out. Never wait for that read
before returning to chat.

Model and service requests share one retry loop. Open a fresh connection
per attempt, enforce [connection and inactivity timeouts](troubleshooting.md#slow-or-interrupted-connections)
and apply the service response size limit to every method. Limit buffered
and streamed model completions to 32 MiB each. Reject oversized responses
without retrying.

- Retry temporary DNS failures, refused or interrupted connections,
  timeouts, incomplete responses, invalid JSON and HTTP 408, 429, 500,
  502, 503 and 504. Retry only the failed request, twice by default.
  Once a streaming request receives a successful HTTP response, report
  any broken or invalid stream without starting another generation.
  Build each attempt from the original URL, headers and body so proxy
  handling cannot change the destination or transport on a retry.
- Stop on permanent DNS errors, certificate verification failures,
  authentication failures and other HTTP errors. Route model context
  rejections to compaction as usual.
- Start at one second, double the delay per retry and add up to 25%
  random jitter. Honor a longer `Retry-After` in seconds or HTTP date form.
  For model HTTP 429, including model listings, wait 60 seconds when
  the server supplies no usable delay. Stop if the server requests more
  than an hour.
- Distinguish connection setup failures from failures after sending may
  have begun. A lost response can still incur a model charge. Report the
  reason, retry number and delay without disclosing credentials or bodies.
  Keep the estimated token charge for each failed attempt.

## Tools and commands

Register [tools](tools.md) explicitly per command. Reject duplicate names,
including across workspace and service tools. Enforce the allowlist at
execution. Keep trusted workspace and service objects separate from model
arguments. Use the same fields for schema generation and validation.
Validate nested arguments for batch edits and
[Port submissions](PORT.md#how-a-model-finishes-a-stage) before execution.

Label source excerpts and search matches with a workspace-relative path,
line numbers, and the commit ID or working-tree label. Preserve these
references when shortening results. Respect Git ignore rules during
chat discovery and directory searches. Search an explicitly named regular
file directly, even if Git ignores it. Keep search link exclusions and
check read permission before opening the file.
Review uses tracked content from the selected commits.
Count LF boundaries for file reads and searches, as Git does. Treat CRLF
as one line ending. For chat `search_text`, accept optional integer
`context` from 0 to 5 lines on each side. Preserve match-only output
at zero or when omitted in the default `view="lines"`. Mark hits and
merge overlapping windows per page. Count matches for `start`, excluding
context lines. In `view="files"`, count matching lines per readable file,
show up to five sample line numbers, label omissions and page by matching
file. Reject nonzero context in this view. Keep the migration and review
schemas unchanged.
When a Git patch contains carriage returns, show
them as `\r` and double backslashes to distinguish literal escapes.
Explain this formatting on each page without counting the note as a patch line.
Preserve Confluence CDATA code blocks as literal text.
Page GitLab merge request patches by formatting each diff line separately
so the model can request the rest of a large patch with `start`. Preserve
line endings so changes between CRLF and LF remain visible across pages.

Model arguments may select data and predefined operations. Expose one
zero-argument tool per eligible [project command](configuration.md#project-commands).
Keep executable arguments, working directories, limits and worker launch
and cleanup outside model control. Require an explicit matching primary
request for a translated batch containing commands before any call runs.
Apply the same workflow permissions to native and translated calls.

Resolve Git when opening a working tree or repository and when a Merge
proposal needs Git. Search absolute PATH
directories for an executable Git binary (`git.exe` on Windows). Ignore
relative entries, implicit current-directory lookup and candidates under
writable roots. Use the resolved absolute path for that operation. Generate
argument lists from fixed operations. Separate literal paths, search text
and validated revisions from options. Never use a shell.

Assume trusted team repositories, including their local Git configuration,
hooks and installed helpers. Keep the existing Git environment restrictions.
The tool policy does not sandbox Git itself or code run later by the user.
Treat repository and service content as data.
Enable each service module separately through configuration and use
its HTTP API directly. Report unsupported attachment formats clearly.

## Workspace workers

Select either SSH or a configured subprocess with `--worker` in every
workspace mode. Share archive, tool registration, transport, cancellation
and recovery. Follow the [worker settings](configuration.md#workspace-workers).
An explicit trusted configuration controls host command and cleanup argument
vectors. Generate one ID per launch. Require `{id}` in both vectors when
cleanup is configured.
Keep a stable command destination identity across reconnects and distinguish
host projects mounted at identical guest paths.

Authorize project commands on the controller. Use a trusted explicit
config and bind automatic execution to the configured workspace. Pin
separate chat, Merge and Port execution definitions at worker startup
and verify them on reconnect. Dispatch by name only after rechecking
the target. Keep the process [executor](../mundane/execution.py)
independent of authorization and tool schemas. Leave protocol stdin
unavailable to children. Limit runtime and output. On a lost reply, discard the connection and end the batch
without replay. A reported process timeout is a known result. Later
calls may continue under their own permissions. Chat retires the timed-out
worker and rechecks its replacement before the next call. Treat the whole
worker environment as writable even under read-only file grants.

## SSH workspaces

Use the system SSH client in batch mode with a trusted destination.
The [SSH configuration](configuration.md#ssh-workspaces) stays local.
Resolve grants against the absolute workspace on the remote host and
apply the same [directory checks](#directory-permissions) there.
Never interpret remote paths with client OS rules or load remote TOML.

### Tool execution

Choose the execution location at registration. Keep the same tool names,
schemas, relative paths, results and error conventions for native and
delegated models. Show the destination to the user in the banner or
startup message. Keep SSH controls and diagnostics out of model prompts.

- The worker runs filesystem and Git tools, reads permitted `AGENTS.md`
  guidance and prepares reviews, including resolving and pinning commits.
  It reports effective roots and available workspace tools at startup.
- The CLI handles models, service tools such as Jira, session storage,
  history search and approvals. Send only workspace settings and the
  requests needed to execute tools. Keep model and service credentials,
  session files and TOML local. Remove configured credential variables
  from the SSH client environment. Reject `--trace` with `--worker` because
  remote grants cannot authorize local trace writes.
- The worker enforces the command's tool allowlist and validates every
  call. For `always`, show the exact proposed change on the local terminal.
  Only apply the approved proposal after rechecking the remote target and
  original contents. Discard pending approvals on cancellation, terminal
  failure or disconnect. Close the connection before handling another tool.

### Temporary worker and cleanup

1. Build a small `.pyz` archive in memory from an explicit list of Mundane
   modules and a worker entry point. Reuse the existing tool code.
2. Open one SSH connection per chat, review, Merge or Port invocation without a pseudo-terminal.
   Run a fixed Python launcher in isolated mode. Send an initialization
   line with the archive length, followed by the archive bytes over stdin.
   Keep workspace paths, revisions and model inputs out of the SSH command
   line. Reject incomplete transfers before creating any temporary files.
3. The launcher owns a private [`TemporaryDirectory`](https://docs.python.org/3.11/library/tempfile.html#tempfile.TemporaryDirectory)
   outside the workspace. Write only the archive there, close it and run
   it with [`runpy.run_path`](https://docs.python.org/3.11/library/runpy.html#runpy.run_path).
   Use UTF-8 JSON Lines on the same pipes for initialization, sequential
   tool requests, approvals and replies. Reserve stdout for the protocol.
4. On exit the CLI closes input and gives SSH a bounded wait to finish.
   The worker returns on EOF. Leaving the launcher's `with` block removes
   the archive and directory on normal exit and Python exceptions.
   Close open files first, especially on Windows.

Each connection owns its worker. A replacement does not stop or clean up
the previous worker. Cleanup after a lost connection depends on the old
process noticing the disconnect and exiting normally. There is no separate
worker inactivity timeout. A forced kill, host crash or locked
file can leave temporary files. Report cleanup failures when possible.
Never cache the worker or sweep other invocations' temporary directories.

For chat, review and Merge, retry interrupted reads within the configured budget.
If a Merge evidence collection times out, stop without retrying because
the original traversal may still be running.
Exclude approval time from worker timeouts. Reconnect idle channels with
a fresh worker and recheck workspace, grants and pinned commits. Never
fall back to local execution. After an uncertain chat write, stop the batch
and require a successful read of the same path before another edit. Start
that read only after the interrupted save finishes or cleanup succeeds.
If neither can be confirmed, require manual verification that the old
worker stopped before restarting and checking the file.
Port reconciles interrupted operations through its saved checkpoint.

## Configuration

Read trusted TOML with `tomllib`. For all commands, load the home file
`~/.mundane/config.toml` and then the launch directory's
`.mundane/config.toml`. Skip missing defaults. Compare files by filesystem
identity so aliases and hard links load once, using the first location.
Fail if neither exists or a present file is unreadable or malformed.
An explicit `--config FILE` selects only that file. Never search ancestors
or use `--workspace` to select configuration.

Merge nested tables by field, including each service. Replace lists
as a unit. An empty list revokes the inherited grant. Apply CLI flags
last. Reject unknown keys in `[access]` and identify likely misspellings.
Report TOML error locations where available without quoting source lines.
Warn on local workspace commands when `[worker]` is set and `--worker` is absent.
Changing a `base_url` with inherited credentials requires setting the
corresponding `api_key_env` or `token_env` explicitly in the override.
Check this before merging, including a separate port review endpoint.

Chat and explicit service checks use service settings. Keep [the sample config](../config.example.toml)
usable for read-only chat. See [configuration](configuration.md) for
supported options and defaults.

### Credentials

Read secrets from named environment variables. Keep their values out of
TOML, URLs, CLI arguments and model-controlled tool inputs. Model clients
have independent key settings. Use Bearer authentication for keyed models
and [services](tools.md#optional-services-for-chat) except GitLab, which
uses `PRIVATE-TOKEN`.

- If a named model key is missing or empty, fail before sending a request.
  For a service with a missing token, warn and disable only its tools.
  Identify the credential setting without echoing its contents, since a
  user might paste a key in place of a variable name.
  A 401 or 403 should identify the service
  and status without printing request headers or retrying with other keys.
- Bind credentials to the configured HTTPS endpoint. Refuse HTTP redirects,
  including attachment downloads. An endpoint override must
  never silently carry a key to another origin. Allow unauthenticated
  HTTP only for local or private model endpoints.
- Keep authentication in the HTTP clients. Keep authorization headers out
  of prompts and traces. Redact configured credentials in diagnostics,
  session files and service results. Drop externally supplied JSON fields
  whose names contain a configured credential, including its JSON-escaped
  form. Preserve the fixed labels required to reload sessions.
  Files and user input can contain other
  secrets and may reach the model. Limit readable roots accordingly.
  Git receives a small allowlist of environment variables. Use the same
  authentication rules for `doctor` as for normal model requests.

### Directory permissions

For built-in file operations, enforce the same grants locally and over SSH.
Require read permission before returning file contents to the model and
write permission before editing files. Trusted tools may inspect files
internally to do their work.
Directory listings, file discovery and Git status may show names of
files that the model cannot read or change. A name grants no access.

Configured [project commands](configuration.md#project-commands) and
[Merge checks](merge.md#checks-and-limits) run with the executing account's
permissions. File grants cannot restrict what these processes read, write
or include in their output. Even a command declared `writes = false` can
run project code. Session and workflow records use separate storage.

Accept absolute directory entries. For local workspaces, resolve relative
entries in either default file against the launch directory, even when
selecting the default through another spelling or alias. A standalone
custom config uses its resolved parent directory. For
[SSH workspaces](#ssh-workspaces), resolve grants on the remote
host. Each grant covers its descendants. Model paths always start at the
workspace root. Reject absolute model paths and any `..` component before
looking up a target.
Reject malformed entries and unresolved roots. Directory errors identify
the setting or `--workspace` and the attempted path. A missing or empty
list grants no access of that kind.

- **Read** requires a path inside both the workspace and a readable directory.
  Check content in direct reads, search results, patches, repository
  instructions and errors. A denied read returns no file contents.
- **Write** requires a path inside both the workspace and a writable directory.
  Creating a file requires write permission. Changing an existing file also
  requires read permission to check the current contents. The same write
  boundary applies to local trace files. Attachments stay in memory unless
  a separate file tool saves the text.
- **Git** scopes commands to the readable directories. Check live Git
  scopes for Windows reparse points, including directory junctions.
  Refuse the operation if one is present. Windows discovery may check
  cached Git names case-insensitively to detect a stale spelling. Reject
  mismatches before opening or returning any files. Keep the live scan
  limited to the exact grants. Disable rename detection to keep
  the forbidden side of a rename out of scope.
- **Filename-only operations** check the requested scope. Keep Git's
  path restrictions and ignore rules, and exclude reserved names. List
  immediate entries without following links. Treat filenames literally
  when checking Git ignore rules, including names starting with `:`.
  Recursive discovery matches the pattern before checking for a regular
  file and skips symbolic links. Visit each granted subtree once. Include
  explicitly granted children even when their parent cannot be listed.
  Keep them within the requested search path and skip grants replaced by links.
  Return workspace-relative Git status without checking read permission
  for each changed file. Allow status and unstaged diff to name a deleted
  file explicitly even after its parent directory has been removed.
- **Unstaged diff** requests names first, then requests patches only for
  permitted literal paths. If none qualify, return an empty result.
  Check deleted paths against grants and existing ancestors, even when
  a regular file has replaced a directory that contained tracked files.
  This exception applies only to Git deletions.
- **Staged and committed reads** use the read grants independently of
  the checkout, even for a single named file. Never follow a committed
  symlink.

Activity output and opt-in traces can show a model-supplied path even
when the read or write is denied.

Reuse checked directories only within one discovery call. Check the
complete path before returning file contents, including search hits,
and recheck immediately before a write.
Resolve traversal, symlinks, junctions, and existing ancestors of new paths.
Compare exact path components before and after resolution. Distinct
directories whose names fold to the same case must stay separate, including
when calculating the roots passed to Git.
Block `.git` and `.mundane-llm-tools` components in requested and resolved
tool paths, ignoring case. Git itself still uses repository metadata.
Deny direct reads, metadata and edits for the active trace and regular
working files with multiple hard links, even when both names are in scope.
Exclude their contents from search, unstaged diffs and project guidance.
Staged and committed blobs have independent content.

The checks assume a trusted team workspace. They do not lock directories
against another process replacing a path between validation and open.
Reject escapes before requesting approval. Neither a workspace selection,
a model request, nor user confirmation can expand the configured roots.
Protect all loaded files from tool writes, including hard links. Block
creation of new `.mundane/config.toml` overrides by tools. Protect both
default targets even when missing, including through a linked parent or
when `--config` selects another file. On the worker, protect the remote
home and workspace defaults without loading them. The CLI can read its own configuration
and manage adjacent session storage on explicit commands, when autosaving
kept chats or when recording is enabled. These operations do not grant model
tools filesystem access to those paths.

## Delivery and acceptance

Run the [offline suite](development.md) in disposable workspaces. Exercise
the real CLI, temporary Git repositories, packaged workers and scripted
loopback responses with dummy credentials. Verify the evidence sent to
each model, resulting files, exit status and recovery after interruption.
Keep the [port acceptance cases](PORT.md#integration-and-acceptance)
independent of live models and external builds.

Out of scope are a database, a hosted web service, user accounts, arbitrary
shell execution, repository indexing, plugin discovery and a separate
workflow engine.

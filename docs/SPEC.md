# Mundane LLM Tools

This specification describes the CLI, the boundaries on model actions
and the behavior to verify when changing the code. See the
[quick start](../README.md#quick-start) to run it and the [plan](PLAN.md)
for known gaps. Mundane uses Python 3.11+ and the standard library.

Mundane is a terminal assistant for reviewing and changing code. A developer
can ask questions, approve edits, or run a review between two commits and
redirect the findings to a file. Chat and review share a conversation
loop and model client. Each command selects its own allowed tools.
Doctor probes the endpoint separately. Port coordinates bounded planning,
conversion, repair and review turns over a saved migration.

Keep the implementation and its specification in this repository. The earlier
projects are references. Running Mundane requires no sibling checkouts, Python
packages from those projects, or installation step.

## Using the assistant

Run these commands from the Mundane checkout after configuring a
model. Replace the example hashes with the base and head commits to review.

```sh
python -m mundane chat --workspace ../project
python -m mundane review a31bc42 f891da0 --workspace ../project > review.md
python -m mundane doctor
```

The local workspace defaults to the current directory. Git operations require the
Git executable. A local or private OpenAI-compatible endpoint supplies the model.

Keep the [examples](../examples/README.md) runnable from source. Show how
to put the checkout on the Python import path without changing the launch
directory. Explain which files load and how workspace, grants and approval
limit each example. Include one run with separate checkout, launch and
workspace directories. Demonstrate tool registration and the review mode's
restricted set of tools using the existing implementations.

### Software migration

Run [port](PORT.md#local-setup) to create or reopen a named local or SSH
migration. Prompt independently for missing source and destination paths.
Resolve the two existing directories inside the workspace and reject
overlap, including aliases. Require a readable grant in each tree. Clip
write grants to the destination. The planning workspace has only directory
listing, file discovery, metadata, reading and text search. Read live
files directly without Git filtering, snapshots or source monitoring.

Use the active configuration directory outside both trees for protected
migration storage. Key each record by host, workspace and name. Check its
version, canonical paths and previous read scope before resuming with
current permissions. Allow one writer per record and replace each JSON
checkpoint atomically. A new migration starts idle. Mark work pending
before launch, mark the outcome unknown just before a side effect and
record confirmation only after execution or reconciliation. Never
automatically repeat an operation with an unknown outcome.

With `--setup` or no configured model, report the scope and checkpoint and
exit. With a model, follow the [migration workflow](PORT.md). Keep planning,
dry runs and independent reviews read-only. Save the approved component
order, exclusions, decisions, test strategy and approvals. Refresh the
Markdown report from each durable record. In conversion and repair, permit
only planned destination files under current grants. Verify uncertain edits
against disk before proceeding. Preserve manual changes on resume.

Configured commands are opt-in. Only the port controller may run the
approved build and test baseline before editing. In conversion and repair
the model can request configured operations by name. Bind command approval
to the host, destination and definition. Run fixed argument arrays without
a shell, enforce time and output limits and retain uncertain outcomes for
explicit reconciliation. A working directory does not confine project code.
Keep source review, baseline outcomes and subsequent checks distinct.

### Chat

Start a simple prompt, accept follow-up questions, and keep the conversation
in memory by default. Support [resumable sessions](#chat-commands-and-sessions)
with optional automatic recording. A user can ask why a test fails,
inspect the relevant code, then ask for a fix. Permitted reads run
automatically. The trusted `[access].write_approval` setting controls chat
writes in both model modes.

| Setting | Behavior |
| --- | --- |
| `"always"` (default) | Require interactive stdin and stderr. Show the path and diff and require `yes` for each change. |
| `"never"` | Apply permitted writes without prompting, including in piped chat. |
| `"disabled"` | Disable both write tools regardless of directory permissions. |

Reject other settings. Omit unavailable tools and enforce the policy again
at execution. In both terminal layouts, show how to approve with `yes`
or decline with Enter. Include the target path in the prompt when it fits.
Trim surrounding whitespace and accept only `yes`, ignoring case. For
any other reply, report that the user declined and the file is unchanged.
Keep the instruction to respect a refusal in the model prompt.

All modes retain directory and file safety checks. Explicit CLI trace output
is independent of chat approvals. Review and doctor never gain write tools.

Report each confirmed local or SSH save on stderr immediately, even if
the next model request fails. If writing or closing an opened file fails,
warn the user and the model to check that file for partial changes.

For a small change, prefer `edit_file(path, old_text, new_text)`. Require
one exact match for a nonempty `old_text`. If the match is missing or
ambiguous, ask the model for more context. If the file changes while
approval is pending, reject the stale edit and tell the model to reread the
file. Require a new proposal and fresh approval. The reread is guidance,
with no separate tool-call requirement for stale proposals.

For a diff that keeps uniform Windows line endings, label the preview
CRLF once. Keep mixed endings, line-ending changes, control characters
and missing final newlines visible. Compare the original and proposed text
before escaping it for display. Distinguish literal escape sequences from
control characters. Preview formatting never changes the bytes written.

### Review

Run one noninteractive conversation with a predefined review prompt and a
read-only set of tools. Resolve both commit IDs before contacting the model.
Compare the two snapshots directly, as in `git diff <base> <head>`. Never
check out either commit or mix uncommitted changes into the evidence.
Use Git's [attribute source](https://git-scm.com/docs/git)
option to read `.gitattributes` from the head revision for comparisons
and history, and from the searched revision for `git_search`. Fail review
if Git lacks `--attr-source` support. Keep the existing trust assumption
for Git configuration and repository metadata.

Give the model the resolved IDs and access to the permitted diff, history,
and file reads and searches at those revisions. Exclude working-tree tools from
review. Let the model choose which surrounding code to inspect. Large diffs
must be available in smaller pieces by file or range.

The review prompt asks for regressions introduced by the change. Follow
changed behavior into callers, dependencies, and tests where relevant.
Order findings by impact. For each, cite a revision, path, and line,
describe a concrete failure scenario, and explain the consequence. Report
missing evidence or incomplete coverage. Say when no actionable issues
were found. An empty diff can be reported immediately without a model call.
For a restricted review, state the permitted scope and qualify any claim
about an empty diff or absence of findings accordingly.

Write the report to stdout. A completed review exits successfully even
when it finds problems. Invalid revisions and failed or incomplete runs
produce a diagnostic on stderr and a nonzero exit status.

### Endpoint diagnostics

`doctor` checks connectivity and model availability with a small test
request. Verify native tool calling with a harmless synthetic tool on the
model responsible for tool calls. In delegated mode, also test the handoff
from the reasoning model. Report which step failed and exit nonzero on
failure. Run only on request, using no repository content or real tools.

`doctor --list` and `doctor --probe-all` use the primary endpoint's
OpenAI-compatible `GET /models` relative to its base URL. Require no
model name or translator for discovery. Use the same authentication,
timeouts and retries as chat. Validate the list before probing and keep
the first occurrence of each ID in server order. Do not require listing
for ordinary commands or call provider-specific endpoints.

Report optional context length and advertised tool, thinking and vision
capabilities separately from live results. Missing information is unknown.
Listing alone sends no completions. For `--probe-all`, run the native
probe once per distinct ID with the shared token budget, without delegation.
Continue after individual failures. Exit nonzero if any probe failed or
there were no models to probe.

### Debugging

- `--verbose` writes event names, model or tool labels and available timings
  to stderr. It shows the fraction of input tokens served from cache
  when the provider reports it.
  Retry and error messages also appear without this flag.
- In local chat and review, `--trace PATH` explicitly requests a new JSON Lines file of model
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

The [port stages](PORT.md#how-a-model-finishes-a-stage) require a
structured submission instead of a final text answer. They reserve the
last round for their submission tool and keep translation enabled when
configured.

Detect consecutive identical calls with the same arguments and unchanged
results, including errors. Warn the model on repetition. If it repeats the
same call again without progress, stop the turn and explain why. Keep the
round limit as a backstop.

Show activity on stderr before model requests, tool calls, and compaction.
Show completion or failure and make it clear when chat is ready for input.
Include the target path for file tools. Escape control characters and keep
credentials, search terms and file contents out of progress messages.

In a terminal, animate one status line during HTTP requests, retry delays
and token waits. Clear it before further output, including on failure.
Retain tool activity and retry notices in normal scrollback. Separate
answers and review reports with blank lines. Keep native terminal scrollback.
The fixed prompt handles line editing. Redirected stderr gets plain progress
lines and redirected stdout gets just the answers or report. Use UTF-8
for piped questions and redirected stdout. Model requests use
non-streaming responses.

### Interactive layout

Use the fixed layout by default for chat and review when stdin, stdout
and stderr are attached to an interactive ANSI terminal at least 40
columns wide and 6 rows high. Keep `--fixed` as an explicit selection.
Use line-by-line output for `--no-fixed`, redirected streams or unsupported
terminals. Doctor always uses line-by-line output.

Show Mundane, the command and the latest tool in a top banner. Reserve space
on the right for `CTX 00%` through `CTX 100%`. Use the compaction token
estimate for the primary model's current messages and tool definitions,
divided by its full configured context window. Track the conversation
through compaction. Exclude the temporary final reminder, separate
translator requests and the rolling token budget.
Place status above the bottom prompt. Show when input is paused during requests.
On the next key after a resize, use the new dimensions for the prompt and
menu. Keep the text and selection while the menu fits. Below the minimum
size, hide the menu and disable completion immediately, even if the first
key after the resize is Enter or Tab.
Keep answers, tool activity and full diffs in normal terminal history.
Review stays read-only. In either layout, discard pending terminal input
after displaying a proposal and before asking for approval. If the input
queue cannot be cleared, skip the write.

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
At the idle prompt, Ctrl+C exits. Keep exit status 130 for interrupted
noninteractive runs, review and doctor.

### Chat commands and sessions

A session is one continuing conversation. `/save` names it and keeps it
indefinitely. `/load` continues that same session. See the
[interactive guide](interactive.md#chat-commands) for examples.

In fixed chat, typing `/` filters a menu above the prompt. Up and Down
move the selection, Tab completes it, Enter accepts it and Escape cancels.
Cancel even when ordinary typing immediately follows Escape. Show the
position and number of results. Match commands using the same whitespace
rules as execution. Keep commands out of model turns and approval prompts.
Reject unknown commands locally. Use `//` to send text starting with a slash.

- `/help` and `/tools` list commands and currently available tools.
- `/models` shows the same list as `doctor --list` without changing the
  conversation or the selected models.
- `/context` reports estimated use and limits. `/compact` summarizes
  completed history with the primary model and reports the change.
- `/save` keeps the current nonempty conversation, including its recorded
  history, until explicitly deleted. On first save ask the primary model
  for a short name with tools disabled and a 512-token limit. Keep the
  existing 19-character safe name, timestamp and collision handling.
  Fall back to `session` if naming fails. Repeating `/save` updates the
  same session without another naming request.
- `/load` lists compatible automatic and kept sessions together, newest
  activity first. Show name, last activity, turn count and a visible
  kept marker. Reuse the existing prefix completion and navigation keys.
  In line mode print the choices. `/load NAME` resumes an exact selection.
  Prefer an exact name over longer matches. Never guess between sessions.
- `/clearctx` starts a fresh conversation and detaches the old history.
  Explain in help and on confirmation that saved sessions and terminal
  scrollback are preserved. Keep current instructions, tools and rate
  limits. `/exit` and `/quit` leave retention unchanged.
- `/rename NAME` changes the current stored session's name without
  changing its identity or retention. Accept 1-64 lowercase ASCII letters,
  digits and hyphens, starting with a letter or digit. Require a unique
  name. `/delete NAME` requires an exact selection and confirmation with
  `yes` on an interactive terminal. Refuse to delete an active
  session. Both commands operate locally.

Plain `chat` starts fresh. `python -m mundane chat --resume` explicitly
selects the most recently active compatible session using the same rules
as `/load`. Report the selection. If none exists, say so. Never silently
switch to a different session when the chosen one is busy or damaged.
If metadata is unreadable or missing alongside a saved context or log, suggest
starting chat and selecting a trusted session explicitly with `/load`.

### Session storage and resumption

Use one application-generated ID per conversation. Store its files under
`.mundane-llm-tools/sessions/<id>/` beside the last loaded, resolved config.
Names are display labels and never determine filesystem paths.

| File | Contents |
| --- | --- |
| `metadata.json` | Version, ID, name, times, turn count, workspace, read scope, retention, active context file and committed history boundary |
| `context.json` or `context-2.json` | Working context with summaries and recent messages |
| `history.jsonl` | Original recorded exchanges, including evidence removed by compaction |
| `.lock` | Operating system lock held by the active writer |

With `[history].enabled = true` and terminal input, start storage on the
first completed turn. Derive a provisional name from the redacted first
question without a model call. Update the same session after each completed
turn and successful `/compact`.

With history disabled or input piped, remind users on save or load that
they must run `/save` again to keep later turns. Only `/save` persists
context in these modes. Leave existing logs untouched and disable search.
Review and doctor never create or resume chat sessions.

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

`[history]` accepts `enabled` (boolean, default false) and `retention_days`
(positive integer, default 30). Only interactive chat with terminal input
can automatically record or search. On enabled chat startup, remove only
inactive, unkept sessions past the retention period since their last
activity. Expire context and history together. Never expire kept sessions
or delete active, locked or unrecognized data. Warn and continue on a
cleanup failure. For deletion and expiration, move the complete session
out of the picker before removing individual files. Retry unfinished
removals on the next enabled interactive startup.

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

Keep built-in prompts together in `mundane/prompts.py`, including review,
translation, and compaction. Load one optional `AGENTS.md` at the workspace
root if readable. Chat uses the working copy. Review uses the base commit
so a proposed change cannot rewrite its own review instructions. A review
restricted to subdirectories skips root guidance. Include at most 8,000
characters. Do not search parent directories. Project guidance may describe
conventions and review priorities. It cannot change permissions, tools, or
configuration.

### Model interaction

Use one HTTP client for OpenAI-compatible Chat Completions and Models. Set request
timeouts and report endpoint errors clearly.

- **Native** is the default. Send the permitted tools to the reasoning
  model and use its native calls or final answer.
- **Delegated** supports a reasoning model without native tool calling.
  Describe the available tools in its prompt. Suggest one `REQUEST` line
  per action, followed by a single `END_REQUEST` for the whole batch, or
  an `ANSWER`. Accept ordinary prose and imperfect formatting. The
  primary model acts as the sole assistant with the full managed
  conversation. The second model starts fresh each investigation round with its
  own instructions, allowed tools and only the latest primary response.
  The translator interprets that response. It returns one or more ordered
  native calls, marks the primary text as the answer, or requests
  clarification. Instruct it to request clarification for the whole
  decision if any action is ambiguous or incomplete. Clarification runs
  no tools and uses the same round budget. Preserve the primary model's
  answer and return each tool result to it as text.

Send the `END_REQUEST` and simulated tool-result stop strings only to
the delegated primary during investigation and the delegated doctor
probe. An output token cap does not determine whether to use them.

Only the application executes tools. It enforces the same validation and
permissions in both modes without comparing translated tool names or
arguments with the primary response. With `write_approval = "never"`,
a permitted translated write can run without a preview even when the
primary used prose. Doctor and live turns validate the same tool call
fields, including a nonempty call ID. Doctor expects exactly one probe call.
Define its integer argument with the shared tool schema and require the
returned value to be exactly 42.

### Context management

Estimate input size locally, including instructions, tool schemas and
any delegated stop strings.
Use the configured context window, limited by `tokens_per_minute` when
enabled. Reserve `[model].compaction_buffer_percent` of this window for
the reply and estimation error (integer 1–99, default 15). Start automatic
compaction when the next input exceeds the remaining budget. Bound tool
output, mark truncation, and tell the model how to request the next portion.

Both `[model]` and `[translator]` accept `max_output_tokens`. Zero or
omission leaves the provider's default in effect for ordinary replies.
A positive integer caps every generation on that endpoint, including
summaries, probes and session names. Smaller task and window limits win.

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
evidence. In chat, keep the first and last 3,000 characters of large
complete results when an omission marker saves space. Leave fragments intact.
Flag missing portions as unverified. In review, keep unique evidence in
full. Preserve requests, result headers and tool IDs.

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
If the request still cannot fit, explain the limitation and stop. Discard
conversation state on exit.

### Prompt caching

Keep shared instructions stable and place changing inputs after them.
Keep tool names, descriptions, schemas, and ordering stable for a given tool
set. These conventions allow endpoints that support
[prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching)
to reuse a matching prefix.

### Shared model rate limit

`[model].tokens_per_minute` is a nonnegative integer. Zero or omission
disables throttling. `--tokens-per-minute` overrides this setting for
the command. All model calls in the process share one rolling 60-second
budget across endpoints, roles, and conversation turns. Count reasoning,
translation, compaction, diagnostics probes, and HTTP retries. Service
tool requests are outside this budget.

Estimate input tokens including tool descriptions and allow space for
the response. Wait only until enough previous charges expire. Report
the wait on stderr and in the optional trace. Replace estimates with
reported input and output totals when supplied. An oversized task must
compact or fail clearly instead of waiting forever. A wait consumes no
extra rounds and must never repeat completed tools.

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

Use the standard library for model and service requests. Share the retry
loop. Only model requests consume the token budget. Apply the service
response size limit to every service request, including POST. Open a fresh
connection for each attempt. Allow 10 seconds to connect, including TLS,
then 180 seconds of socket inactivity for models and 30 seconds for
services. These are per-operation timeouts. Each of `[model]` and
`[translator]` can set `connect_timeout_seconds` and `timeout_seconds`
independently (1–86400 seconds). The matching CLI flags
`--connect-timeout-seconds` and `--timeout-seconds` override the primary model.

- Retry temporary DNS failures, refused or interrupted connections,
  timeouts, incomplete responses, invalid JSON and HTTP 408, 429, 500,
  502, 503 and 504. Retry only the failed request, twice by default.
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

Follow the [llm-tools](https://github.com/sportne/llm-tools/tree/main/src/llm_tools/tools)
pattern of small tool classes. Each declares a name, description, input
dataclass, whether it writes, and an execution method. Use the input fields
to generate the model's argument schema and validate calls at runtime.
Start with the types the tools actually use. Return plain text when sufficient.

Register tools explicitly in Python. Reject duplicate names within a
command, including across optional services and workspace tools.
Pass the workspace and any service client separately from model arguments. Enforce
the command's allowlist at execution time, even if a model requests a tool
it was never shown.

| Module | Operations |
| --- | --- |
| Filesystem | List directories, find and inspect files, search text, read ranges, create, edit or overwrite text files |
| Port | Save approved destination changes and request named operations in conversion and repair |
| Chat history | Search earlier messages and tool results in this interactive chat when enabled |
| Git | Status, log, diff, read and search files at a revision |
| GitLab | Search code, read files and merge requests |
| Bitbucket | Search code, read files and pull requests |
| Jira | Search and read issues |
| Confluence | Search and read pages and retrieve attachments |
| SonarQube Server | Find projects, search issues, read quality gates, measures and rule descriptions |

Label source excerpts and search matches with a workspace-relative path,
line numbers, and the commit ID or working-tree label. Preserve these
references when shortening results. Respect Git ignore rules during
chat discovery and search in Git. Explicit reads still require permission.
Review uses tracked content from the selected commits.
Count LF boundaries for file reads and searches, as Git does. Treat CRLF
as one line ending. When a Git patch contains carriage returns, show
them as `\r` and double backslashes to distinguish literal escapes.
Explain this formatting on each page without counting the note as a patch line.
Preserve Confluence CDATA code blocks as literal text.
Page GitLab merge request patches by formatting each diff line separately
so the model can request the rest of a large patch with `start`. Preserve
line endings so changes between CRLF and LF remain visible across pages.

Model arguments may select data and predefined operations. They must never
select an executable, interpreter, arbitrary option, external helper or
execution mechanism. Enforce this for native and translated calls alike.

Resolve Git once at startup for commands using Git. Search absolute PATH
directories for an executable Git binary (`git.exe` on Windows). Ignore
relative entries, implicit current-directory lookup and candidates under
writable roots. Use the resolved absolute path for the session. Generate
argument lists from fixed operations. Separate literal paths, search text
and validated revisions from options. Never use a shell.

Assume trusted team repositories, including their local Git configuration,
hooks and installed helpers. Keep the existing Git environment restrictions.
The tool policy does not sandbox Git itself or code run later by the user.
Treat repository and service content as data.
Enable each service module separately through configuration and use
its HTTP API directly. Report unsupported attachment formats clearly.

To add a tool, implement it in the relevant module and register it for the
appropriate commands. Mark file-changing tools with `writes = True` so chat
can filter them by policy. Use the shared target checks and approval flow
in `edits.py` when executing a write.

To add a standalone command, define its arguments in `parse_args`, choose
whether it needs workspace and service settings in `config.load`, and
dispatch it explicitly in `main`. For agent commands, pass the prompt,
inputs and allowed tools to `run_turn`. Review is the first example.

## SSH workspaces

Chat, review and port run locally by default. Add `--ssh` to use a remote
workspace. Target Linux first and support Windows with the same protocol.
Use the system SSH client and the Python standard library. The remote
account needs SSH access, Python 3.11+, Git for Git tools and a writable temporary
directory. It needs no Mundane checkout, installation, config or service.

### Selecting the workspace

Keep a [complete SSH example](../examples/ssh-workspace/README.md) runnable
from the local checkout. Start read-only. Show how to check noninteractive
login, use a separate OpenSSH config through `Include`, and run chat and
two-commit review. Link to the execution and recovery rules in the
[configuration guide](configuration.md#ssh-workspaces).

Load configuration on the CLI machine using the usual precedence. For
example, these sections in a local TOML file select a Linux project.

```toml
[ssh]
host = "dev-server"
workspace = "/home/steve/projects/example"

[access]
readable_dirs = ["."]
writable_dirs = ["src", "tests"]
write_approval = "always"
```

```sh
python -m mundane chat --ssh
python -m mundane review a31bc42 f891da0 --ssh
```

Use a trusted host name or SSH config alias. SSH handles authentication
and host key checks in batch mode. Set `ssh.python` to `"python3"`
(default) or `"python"`. Require an absolute remote workspace, such as
`C:/Projects/example` on Windows. An explicit `--workspace` overrides
`ssh.workspace`. Without `--ssh`, ignore `[ssh]`. Doctor stays local.

In SSH mode, pass the merged access settings as data. Resolve absolute
grants on the remote host and relative grants against the remote workspace.
Thus `"."` covers that workspace. Apply the same [directory checks](#directory-permissions)
there, including link checks. Never interpret remote paths using the
client OS or load a remote TOML file.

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
  from the SSH client environment. Reject `--trace` with `--ssh` because
  remote grants cannot authorize local trace writes.
- The worker enforces the command's tool allowlist and validates every
  call. For `always`, show the exact proposed change on the local terminal.
  Only apply the approved proposal after rechecking the remote target and
  original contents. Discard pending approvals on cancellation, terminal
  failure or disconnect. Close the connection before handling another tool.

### Temporary worker and cleanup

1. Build a small `.pyz` archive in memory from an explicit list of Mundane
   modules and a worker entry point. Reuse the existing tool code.
2. Open one SSH connection per chat or review without a pseudo-terminal.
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

Use the primary model's `connect_timeout_seconds` for the SSH connection,
`timeout_seconds` for each exchange and `retries` for interrupted reads.
Animate the existing terminal wait indicator during remote tool calls.
Clear it before showing a proposed change. Resume it after the user
answers, including while waiting for confirmation of a save. Redirected
activity stays plain and review output stays on stdout.

Distinguish connection timeouts, reply timeouts and lost connections.
Show the reason and read retry count together. Keep actionable startup
errors and actual cleanup warnings. Avoid redundant SSH exit messages
on cancellation or an interrupted exchange.
Exclude human approval time. Never fall back to local execution.
Reconnect before sending a new request if the idle connection has closed.
On reconnect, transfer a fresh worker and recheck the destination,
workspace, grants and pinned review commits before continuing.
If a write may have started and its result is lost, stop the batch,
report the uncertain outcome and require a successful `read_file` on the
same path before another edit in that chat.
Never automatically replay a write.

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
last. Reject unknown keys in `[access]` and name them in the error.
Changing a `base_url` with inherited credentials requires setting the
corresponding `api_key_env` or `token_env` explicitly in the override.
Check this before merging, including a separate port review endpoint.
Only chat uses services. Model discovery with
`doctor --list` or `doctor --probe-all` skips the translator.
Both files must be trusted because either can grant access or configure
an endpoint. Read credentials from environment variables.

Keep [config.example.toml](../config.example.toml) complete and usable with
one local model, read-only access and optional integrations commented out.
Show both absolute and relative grants. Test the example with the
default approval policy and initialize its optional clients offline with
dummy credentials.

This example assumes Mundane starts in the parent of `project` and uses
a default config. The assistant can read the whole project and propose changes
only under `src` and `tests`.

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "your-local-model"
context_window = 32768

[access]
readable_dirs = ["./project"]
writable_dirs = ["./project/src", "./project/tests"]
write_approval = "always"
```

CLI flags override the model name, endpoint, context window, compaction
buffer, output limit and round limit.
Delegated mode adds a translator model and endpoint, which may share the
reasoning model's server. Remote services each have their own optional
settings. An unconfigured service must never block local work.

### Credentials

Put service URLs and **environment variable names** in the trusted TOML
file. Supply the actual keys and tokens in the environment of the process
launching Mundane. Each client reads only its named variable. Do not accept
secret values in TOML, CLI arguments, URLs, or model-supplied tool arguments.

For example, replace the local `[model]` section above with the following
sections for a private model and five optional integrations. Keep `[access]`
unchanged. A service is disabled if its section is absent from the merged
configuration. Omitting a service, translator or model key locally preserves
the home setting. Use a standalone `--config FILE` without those settings
to run without them.

```toml
[model]
base_url = "https://llm.example.internal/v1"
name = "review-model"
context_window = 32768
api_key_env = "MUNDANE_MODEL_API_KEY"

[services.gitlab]
base_url = "https://gitlab.example.internal"
token_env = "GITLAB_API_TOKEN"

[services.bitbucket]
base_url = "https://bitbucket.example.internal"
token_env = "BITBUCKET_API_TOKEN"

[services.jira]
base_url = "https://jira.example.internal"
token_env = "JIRA_API_TOKEN"

[services.confluence]
base_url = "https://wiki.example.internal"
token_env = "CONFLUENCE_API_TOKEN"

[services.sonarqube]
base_url = "https://sonar.example.internal"
token_env = "SONAR_TOKEN"
```

| Client | Credential and HTTP header |
| --- | --- |
| [OpenAI-compatible model](https://developers.openai.com/api/reference/overview/#authentication) | Send the key from `api_key_env` as `Authorization: Bearer <key>`. Unauthenticated endpoints require that setting to be absent from the merged configuration. |
| [GitLab](https://docs.gitlab.com/api/rest/authentication/) | Send the access token as `PRIVATE-TOKEN: <token>`. |
| [Bitbucket Data Center](https://confluence.atlassian.com/bitbucketserver/http-access-tokens-939515499.html) | Send an HTTP access token as `Authorization: Bearer <token>`. |
| [Jira and Confluence Data Center](https://confluence.atlassian.com/enterprise/using-personal-access-tokens-1026032365.html) | Send each service's personal access token as `Authorization: Bearer <token>`. |
| [SonarQube Server](https://docs.sonarsource.com/sonarqube-server/extension-guide/web-api) | Send a user token as `Authorization: Bearer <token>`. |

In delegated mode, `[translator]` has its own `base_url`, `name`, and
optional `api_key_env`. To share a key, explicitly name the same variable
in both sections. Local Git operations need no service token.

- If a named model key is missing or empty, fail before sending a request
  and identify the missing variable. For a service with a missing token,
  warn and disable only its tools. A 401 or 403 should identify the service
  and status without printing request headers or retrying with other keys.
- Bind credentials to the configured HTTPS endpoint. Refuse HTTP redirects,
  including attachment downloads. An endpoint override must
  never silently carry a key to another origin. Allow unauthenticated
  local HTTP as in the first example.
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

Two guarantees apply to both local and SSH tools. Never send file contents
to the model without read permission. Never write a file without write
permission. Trusted tools may inspect files internally to do their work.
Directory listings, file discovery and Git status may show names of
files that the model cannot read or change. A name grants no access.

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
  Refuse the operation if one is present. Disable rename detection to keep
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
and manage adjacent session storage on explicit commands or when
automatic recording is enabled. These operations do not grant model
tools filesystem access to those paths.

## Delivery and acceptance

Keep disposable test, demo and benchmark files in the checkout's ignored
`.scratch/` directory. Each invocation owns a separate run directory
and gives tools a workspace inside it. Keep subprocess temporary files
outside that workspace but inside the run. Stop Git discovery at the run
directory so a plain fixture stays independent of the enclosing checkout.
When Git is available, initialize a separate repository in the standalone
demo workspace so file discovery works from another terminal.
Clean up only that run on normal exit, exception or Ctrl+C. Leave explicit
outputs such as `--record` files at the paths chosen by the developer.
Live SSH workers keep their existing host-side cleanup rules.

Exercise example configs and scripted sessions against the loopback
provider with temporary projects and no external credentials. Check the
tool requests, file changes and committed evidence behind the answers.
For delegated chat, verify a permitted read, a denied read and the absence
of write tools. Test a local override that clears a home write grant inside
the workspace. After loading a session, check that the next model request
includes the last committed context and excludes unrelated turns. Confirm
that the resumed session can retrieve its own compacted evidence and
continues under the same ID. Test that kept sessions survive cleanup.

Run `python -m unittest discover -s tests -v` from the checkout. Scripted
model responses and temporary Git repositories keep the following checks
independent of live endpoints and credentials.

- Drive the actual CLI against a test-only loopback Chat Completions server.
  Script native and delegated turns, tool calls, usage, context limits,
  latency, failures and retries. Capture stdout, stderr, exit status and
  on-disk changes. Support manual replay with disposable data and optional
  request logging. Never log HTTP headers. Scripted answers test delivery
  and evidence flow, not a model's ability to discover a defect.
- Check terminal-only prompts, edit previews, refusals, approvals, activity
  during a wait and cancellation in an interactive session.
- Review two commits with a conflicting working-tree edit. Verify the
  model sees committed content, writes are unavailable, and redirected
  output contains only the report.
- Under the default policy exercise an approved edit, a declined edit,
  an invalid argument and an ambiguous replacement. Only the approved
  edit changes a file. Test all three policies in piped chat in both modes.
- Check that unexpected Git operations and extra options fail before launch.
  Verify the selected executable, literal option-like paths and search terms
  against a temporary repository. Changing PATH must not change the selected Git.
- Test separate read and write roots, missing lists, traversal, symlink
  escapes, and a new file under a linked parent. Check that Git history,
  renames, searches, and traces cannot bypass these limits.
- Verify ignored files stay out of discovery, excerpts retain line numbers,
  and review uses only permitted base-commit instructions.
- Simulate a repeated tool call, a failed endpoint probe, and a successful
  delegated probe. Check that traces are opt-in and omit credentials.
- Have both model modes request the same read. Check delegated batches
  from prose and structured text, ordered results, per-call errors and
  approvals. Verify that a translator clarification runs no tools.
- Force compaction during a review with a small context window. Verify
  that the commit IDs, current task, and recent tool results survive.
- Use a loopback server to delay headers and bodies, interrupt requests,
  misstate response lengths, return invalid JSON and simulate HTTP 503
  and 429. Verify recovery, bounded retries and immediate failure on 401.
- Exercise each remote module against sample HTTP responses, including
  missing credentials and service failures. With distinct dummy tokens,
  verify the exact headers for each client, no authentication for an
  unkeyed model, and no credential forwarding on a cross-origin redirect.

Out of scope are a database, a web
interface, user accounts, arbitrary shell execution, repository indexing,
plugin discovery, and a separate workflow engine.

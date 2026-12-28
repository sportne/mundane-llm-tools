# Running Mundane

Run from the checkout or [put it on the import path](../examples/README.md#run-from-another-directory).
The commands below assume a [configuration](configuration.md) with
grants covering the selected project. Replace the paths and commit IDs.
Home settings and launch-directory overrides still apply when you pass
`--workspace`. For complete setups, see [chat](../examples/interactive-chat/README.md)
and [review](../examples/code-review/README.md). Add `--ssh` to either
command for a [remote workspace](configuration.md#ssh-workspaces).

```sh
python -m mundane doctor
python -m mundane chat --workspace C:/Projects/example
python -m mundane port --source legacy --target replacement --dry-run
python -m mundane review a31bc42 f891da0 --workspace C:/Projects/example > review.md
```

- **Doctor** probes a harmless tool call without reading project files.
  With a translator configured it also checks the two-model handoff.
- **Port** creates or reopens a migration. Describe the goal, edit the
  proposed plan and choose approvals before making changes. See the
  [walkthrough](../examples/port/README.md) for repairs and resumption.
- **Chat** accepts one question per line. Try “Find the callers of
  can_fulfill” and then “Show me the tests for the exact-stock case.”
  With default settings review the diff before typing `yes`. Mundane
  ignores case and surrounding whitespace. Any other reply declines the
  edit. Use `/save` to keep the conversation before `/exit`. Send piped
  questions as UTF-8, including on Windows.
- **Review** takes a base and head commit ID or simple local ref. Replace
  the example hashes and use the repository root as the workspace. Findings
  go to stdout and progress to stderr. A completed review exits zero even
  when it finds problems.

Chat reads the working copy of a permitted root `AGENTS.md`. Review reads
the base commit's copy. Long conversations are summarized in memory.
Set `context_window` to match your endpoint. Token counts are estimates.

## Discover models

```sh
python -m mundane doctor --list
python -m mundane doctor --probe-all
```

Both commands use `GET {base_url}/models` on the primary endpoint. You can
leave `name` out of `[model]` for these commands while choosing a model.
Plain `doctor`, chat and review still work on servers without model listing.

`--list` makes no inference requests. Context, Tools, Thinking and Vision
show optional metadata advertised in the list. Standard OpenAI model
entries can leave all four columns `Unknown`.

`--probe-all` adds a Native probe column. It sends a synthetic tool request
directly to each distinct model ID, including models that may only support
embeddings. This can load models or incur charges. The probes share the
configured token limit and bypass the translator. A failure means that
specific request failed. Check stderr for details. The command continues
through the list and exits nonzero if any probe fails or the list is empty.

## Chat commands

Type `/` in the fixed prompt to browse commands. Type more letters to
filter, use ↑ and ↓ to move, Tab to complete, Enter to accept and Esc
to cancel. The counter shows your position among the matches. For example,
`6/12` means the sixth of twelve choices. Type `//` to start a question with a slash.

| Command | Action |
| --- | --- |
| `/help` | List the commands. |
| `/tools` | Show the tools available in this chat. |
| `/models` | List models as in `doctor --list`. Keep the selected model and conversation unchanged. |
| `/context` | Show estimated token use, the context window and any rate limit. |
| `/compact` | Ask the primary model to summarize the conversation. Compare estimated use before and after. |
| `/clearctx` | Start fresh. Keep stored chats, project instructions, tools and terminal scrollback. |
| `/save` | Name this conversation and keep it indefinitely. Later saves update it in place. |
| `/load` | Pick a compatible session, most recent first. `[kept]` marks sessions exempt from expiration. |
| `/rename NAME` | Change the current stored name. This leaves retention unchanged. |
| `/delete NAME` | Delete an inactive session and its history. Type `yes` to confirm at the terminal. |
| `/exit`, `/quit` | End chat. |

After `/clearctx`, earlier messages remain in terminal scrollback and
saved sessions are still available through `/load`. The new chat starts
without those messages. Its context meter can still show some usage
because project instructions and tool definitions count toward the total.

### Continue a conversation

Plain `chat` starts fresh. Add `--resume` to continue the most recently
updated compatible conversation. If it is busy, close the other chat or
start fresh and choose a different conversation with `/load`. Use the same
command to choose a readable session if damaged metadata prevents Mundane
from determining which session was most recent.

```sh
python -m mundane chat --workspace C:/Projects/example --resume
```

With line-by-line input, enter commands in full. Run `/load` to list
sessions and paste a command such as `/load stock-review-20260401-120000`.
To shorten the name, enter `/rename stock-review`. Use 1-64 lowercase
letters, digits and hyphens, starting with a letter or digit. To delete
the current conversation, first leave it with `/clearctx`.

**By default, run `/save` again to keep later turns.** The first save
asks the primary model for a short name and adds a timestamp. With
[interactive history](configuration.md#interactive-history) enabled,
Mundane automatically saves completed turns and manual compactions.
Use `/save` once to keep the conversation beyond the retention period.
Piped chat always requires explicit saves.

Sessions live in `.mundane-llm-tools/sessions/` beside the last loaded
TOML file. A local override selects local storage. With only the home file,
storage lives in `~/.mundane/.mundane-llm-tools/sessions/`. Resume from
the same workspace with read access covering the original scope. For SSH
use the same host or alias. Local and remote sessions stay separate.
Mundane uses current instructions, tools, models and permissions.
Delegated mode converts native calls and results to text without replaying
them. Verify files again before relying on an earlier result.

Older named snapshots appear as `[legacy]`. Only select trusted snapshots
with `/load` because they lack workspace and permission records. The
next save imports the conversation and leaves the original file in place.
Deleting the imported session leaves that original available for import.

**Keep sessions private.** The files contain plaintext messages,
summaries and tool results, which can include source code and sensitive
data. Mundane masks configured credentials. Pasted examples of HTTP
headers are preserved, so other tokens in them can be saved in plaintext.
On first save the CLI creates a `.gitignore` in the session directory if
one is missing. File and Git tools
exclude all `.mundane-llm-tools` directories, even after you switch configs.
Only load trusted sessions. The next question sends restored history to
the configured model.

## Searching earlier turns

With [interactive history](configuration.md#interactive-history) enabled,
you can ask “What was the exact migration ticket in the first version of
`notes.txt`?” After compaction, the assistant can call `search_history`
to find the original excerpt. Mention a distinctive identifier if a
first search misses. To check today's contents, ask it to read the file
again.

Recording starts with the first completed turn. During a long turn the
assistant can also search results from earlier tool rounds in that turn. Cancelled
turns are discarded. Any edits already applied still stand.

`/compact` keeps recorded exchanges searchable. `/load` and `--resume`
reconnect the selected session to its own log. `/clearctx` detaches that
log. The model can only search the current chat. Earlier standalone logs
and turns from periods with recording disabled are unavailable to search.

## Compaction

Use `/context` to check the estimated size of the current conversation.
When the next request would exceed the input budget, Mundane keeps your
current task and the latest tool calls with their results. It also keeps
recent rounds and complete earlier turns when they fit within half that
budget. Automatic chat compaction uses up to another tenth of the budget
to keep recent user instructions verbatim when their replies no longer fit.
The primary model summarizes the older material without tools.
The translator never receives the conversation to summarize.

Chat notes cover goals, decisions, progress and remaining work. Review
notes distinguish verified findings from open questions and preserve
the evidence for each comparison. Large histories use several requests
that update one set of notes. Repeated tool output can refer back to
its first occurrence in the same request. In chat, the summary may see
just the first and last 3,000 characters of an older result. The assistant
can use the omission markers to identify what to recheck. Reviews keep
unique results intact for summarization.

`/compact` runs between turns and can replace the entire conversation
after the system prompt with notes. If you need the exact wording later,
enable recording before those turns or keep a separate copy. A short
chat may already be smaller than its summary.
In that case Mundane keeps the original.

By default, automatic compaction starts when the next input would exceed
85% of the effective window. There is no word limit. For example, with
150,000 estimated tokens of older history, the model can use up to
30,000 tokens for the summary, including reasoning, if the request and
resulting history both fit.
An output cap of 8,192 would limit each request to that many tokens.
See [context and reply limits](configuration.md#context-and-reply-limits).
A lower `tokens_per_minute` limit can trigger compaction before the
banner approaches 100%. Summary requests share that limit. See
[context management](SPEC.md#context-management).

## Interactive layout

Chat and review use the fixed layout by default on supported terminals.
The top banner shows the command, latest tool and estimated context use.
`CTX 20%` means the current conversation uses about one fifth of the
primary model's configured context window. Instructions and tools count
from the start. The percentage can drop after compaction.

Chat places the prompt below a status line at the bottom of the terminal. Wait for
`Ready` to ask a question. While a request is running, input is paused.
Press Ctrl+C during a turn or command to cancel it and return to chat.
Earlier turns stay in context. Chat reports each confirmed save on stderr.
Edits already applied remain on disk even if a later request fails.
If writing or closing the file fails, check it for partial changes.
If you press Ctrl+C during a local file write, Mundane finishes the write
and reports the saved path before returning to chat.
Cancellation still stops the turn. If an SSH write is interrupted, the remote file may
have changed. Check it with `read_file` before requesting another edit.
At the idle prompt, Ctrl+C exits. A provider may continue processing
an interrupted request.

Both layouts show the diff and repeat the file path in the approval
prompt when space allows. Wide characters in a filename can make the
prompt wrap. Queued keystrokes are discarded. Type `yes` at the
prompt to apply an edit, or press Enter to decline. If you decline, chat
confirms that the file is unchanged. You can request the edit again later.

Use `python -m mundane chat --no-fixed` or add `--no-fixed` to a review
for line-by-line output. Mundane uses that layout automatically when
any stream is redirected, the terminal lacks ANSI support, or the window
is smaller than 40 columns by 6 rows at startup. Both layouts use native
scrollback. Fixed chat scrolls long input horizontally and supports
Left, Right, Home, End, Backspace, Delete and Ctrl+U to clear the line.
Resizing can move the banner until the next prompt. Line-by-line chat
and edit approvals use the terminal's regular input.

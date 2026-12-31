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
python -m mundane merge --branches main feature --workspace C:/Projects/example
python -m mundane port --source legacy --target replacement --dry-run
python -m mundane review a31bc42 f891da0 --workspace C:/Projects/example > review.md
```

- **Doctor** probes a harmless tool call without reading project files.
  With a translator configured it also checks the two-model handoff.
- **[Merge](merge.md)** inspects Git merges or transfers changes between
  projects. Replace `main` and `feature` with local branches to analyze
  their changes without editing the working tree.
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

Chat reads the working copy of a permitted root `AGENTS.md`. Review uses
the base commit's copy when the whole repository is readable. Both skip
binary files and files over 4 MB. Long conversations are summarized in memory.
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
`8/16` means the eighth of sixteen choices. Type `//` to start a question with a slash.

| Command | Action |
| --- | --- |
| `/help` | List the commands. |
| `/attach PATH` | Add a readable local image to the next question. |
| `/detach` | Remove all pending images. |
| `/tools` | List chat tools and their status. Use `/tools off NAME` or `/tools on NAME` to change one. |
| `/models` | List primary models as in `doctor --list`. Use `/models translator` for the translator endpoint. |
| `/model [NAME]` | Show the primary model or select a model ID. Use `/model --reset` for the startup selection. |
| `/mode` | Show the current tool calling mode. Switch with `/mode native` or `/mode translated`. |
| `/translator [NAME]` | Show or select the translator model. Use `--on` or `--off` to switch modes and `--reset` to restore the startup ID. |
| `/context` | Show estimated token use, the context window and any rate limit. |
| `/compact` | Ask the primary model to summarize the conversation. Compare estimated use before and after. |
| `/clearctx` | Start fresh. Keep stored chats, project instructions, tools and terminal scrollback. |
| `/save` | Name and keep this conversation indefinitely. Future messages save automatically. |
| `/where` | Show the local session folder, even over SSH. Before the first save, show where new sessions go. |
| `/load` | Pick a compatible session, most recent first. `[kept]` marks sessions exempt from expiration. |
| `/rename NAME` | Change the current stored name. This leaves retention unchanged. |
| `/delete NAME` | Delete an inactive session and its history. Type `yes` to confirm at the terminal. |
| `/exit`, `/quit` | End chat. |

After `/clearctx`, earlier messages remain in terminal scrollback and
saved sessions are still available through `/load`. The new chat starts
without those messages. Its context meter can still show some usage
because project instructions and tool definitions count toward the total.

Run `/tools off all` to answer without tools or translation. You can
then enable just one tool with `/tools on read_file`, or restore every
available tool with `/tools on all`. See [chat tool controls](tools.md)
for how these choices affect tool access and history.

### Ask about an image

Choose a primary model that accepts images. In local chat, enter a
workspace-relative path within a readable grant. Use forward slashes,
even on Windows. Spaces in the path need no quotes.

```text
/attach screenshots/checkout error.png
Which fields are failing validation?
```

Repeat `/attach` before the question to send up to four PNG, JPEG or
WebP files totaling 6 MiB. Mundane reads them when you attach them.
The prompt shows the pending count and receiving model. If another
attachment fails, earlier attachments stay queued. To change models,
use `/detach`, switch the primary model, then attach the files again.
Sending a question clears the attachments even on failure or cancellation.
So do `/clearctx` and loading a saved chat. The terminal disables
`/attach` for SSH workspaces.

Run `/models` to check advertised capabilities. A **No vision** warning
means the last successful primary listing explicitly reported no image
support for this model. The warning still lets you send. An unknown
capability gives no assurance that the model accepts images.

**The primary provider receives the original files, including embedded
metadata.** Remove sensitive details before attaching. Each primary
request for the turn can send them again. In delegated mode the
translator sees the primary's text, which can describe the image.
Mundane keeps the question, attachment count and any answer in the
conversation. It omits the image data and filenames from saved chats
and traces. Reattach the files to ask another visual question.

### Change models during a chat

Run `/models` to see advertised IDs, then enter `/model org/model-id`.
You can enter an ID directly if the server lacks a catalog. Check the
model supports the configured API, tools and context window. Selection
doesn't probe the model or change those settings. The next request uses
the selected ID with the existing conversation, endpoint, credentials
and rate limit.

After a successful primary `/models` listing, Mundane compares the
advertised context window with your configured limit. If they differ,
`/model` and `/context` show both. The configured limit stays in effect.
An absent or unknown listing gives no assurance that the limit fits.

Each selection lasts until you reset that role or exit. Starting a new
chat or loading a session keeps the active selections. They are never
written to the configuration or session files. Use `/model --reset`
or `/translator --reset` to return to that role's startup ID. The CLI
rejects unrecognized options beginning with `--` before making changes.

### Switch tool calling modes

Run `/mode` between turns to check how the current chat uses tools.
Use `/mode native` for direct tool calls from the primary model. For
[translated mode](configuration.md#optional-two-model-mode), choose a
tool-capable model with `/translator NAME`, then run `/mode translated`.
The translator receives the primary reply and tool definitions.
With a configured `[translator]`, this mode starts enabled and uses that
endpoint. Otherwise the translator shares the primary endpoint and starts
with the primary startup ID. The existing `/translator --on` and
`/translator --off` commands also select translated and native mode.

Switching modes keeps the selected ID and the
conversation. Earlier native tool calls and results become text when
you enable translation. They stay as text if you switch back.
Turning off all chat tools pauses an enabled translator. The primary
answers directly until you enable any chat tool, which resumes translation
automatically.
The Responses API supports native mode only.

### Continue a conversation

Plain `chat` starts fresh. Add `--resume` to continue the most recently
updated compatible conversation. If it is busy, close the other chat or
start fresh and choose a different conversation with `/load`. Use the same
command to choose a readable session if damaged metadata prevents Mundane
from determining which session was most recent.

`/load NAME` and `--resume` report the active primary model, translator
mode, tool count and write policy. These follow your current settings.
Check them before asking the model to edit files.

```sh
python -m mundane chat --workspace C:/Projects/example --resume
```

With line-by-line input, enter commands in full. Run `/load` to list
sessions and paste a command such as `/load stock-review-20260401-120000`.
To shorten the name, enter `/rename stock-review`. Use 1-64 lowercase
letters, digits and hyphens, starting with a letter or digit. To delete
the current conversation, first leave it with `/clearctx`.

**Save once to keep a chat.** The first `/save` asks the primary model
for a short name and adds a timestamp. Kept chats autosave new messages
and manual compactions, including after `/load` or `--resume` and with
piped input. With [interactive history](configuration.md#interactive-history)
enabled, recording starts after the first completed turn. Use `/save` to
keep that chat beyond the retention period.

The interactive prompt shows **Unsaved** for changes held only in
memory, including after a failed autosave. **History** means recording
with the configured retention period. **Autosave** shows the name of
a kept chat.

If autosave fails after an answer, use `/save` **before sending another
message**. With history enabled, this also retries recording the completed
turn for search. Starting a new turn drops the unrecorded search entries.

Before `/exit`, `/quit`, `/clearctx` or `/load NAME` would lose changes,
type `save` to keep the conversation or `discard` to continue without
saving those changes. Press Enter to cancel. A failed save leaves the
chat open. Leaving clears queued images even if you save the chat.
When only images are pending, choose `discard` or cancel.
These prompts require terminal input and at least one visible output
stream. Piped questions and commands never supply confirmation replies.

In a chat that autosaves, Mundane saves your next question before sending
it. If the turn stops before a reply is saved, reopening the chat shows
the unanswered question. Check for file changes before resending it.
Mundane keeps the question out of model context and search. Your next
message replaces it.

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
assistant can also search results from earlier tool rounds in that turn.
Cancelled turns stay out of the search log. Any edits already applied still stand.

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

Chat places the prompt below a status line at the bottom of the terminal.
At `Ready`, ask a question or run a command. While fixed chat displays
`Enter queues`, you can submit one text message.

- Press Enter to queue the next question. Chat sends it after displaying
  the current answer and completing any automatic save.
- When `/steer TEXT` is visible, type it with your direction and press
  Enter to interrupt the model call and ask again. This uses a round.
  During a read or remote wait, `after tools` means that all tools
  in the current batch finish first, including approved edits. Use
  Ctrl+C to stop the turn. The `answer only` label means the next
  round has no tools. Earlier results and completed edits stay in place.
- Use `/unqueue` to remove the pending message before chat acts on it.
  Use `//` to queue a literal leading slash. Other commands, including
  attachment commands, wait until the idle prompt.

For [live previews](chat-steering.md#live-output), add `stream = true`
to the existing `[model]` section. The fixed footer shows elapsed time,
recent tool outcomes, and a rolling draft when available. Only the final
answer goes to stdout. A terminal resize, scrollback or screen capture
can preserve temporary text. Use `display = "activity"` to suppress
previews. Streaming is off by default.

One slot covers both actions. Further submissions are blocked until
the message is used or removed. An unfinished line stays editable across
waits and returns at the next prompt. Ctrl+U clears that line. The limit
is 256 KiB of UTF-8 text, including the revised question for steering.
Line-by-line and piped input keep their usual sequential behavior.

If the turn stops or fails, review the held message. Use `/send` to
send a held question or `/unqueue` to remove it. If an automatic save
failed, run `/save` first. For an uncertain SSH write, remove the
question and verify the file with `read_file`. A direction that could
not be applied stays held for copying and removal. It never starts a new
turn. Held messages stay in memory only and disappear on exit.

Press Ctrl+C during a turn or command to cancel it and return to chat.
Earlier turns stay in context. Chat reports each confirmed save on stderr.
Edits already applied remain on disk even if a later request fails.
If writing or closing the file fails, check it for partial changes.
If you press Ctrl+C during a local file write, Mundane finishes the write
and reports the saved path before returning to chat.
Cancellation still stops the turn. If an SSH write is interrupted, the remote file may
have changed. Check it with `read_file` before requesting another edit.
At the idle prompt, Ctrl+C keeps a held message for review. Otherwise,
Ctrl+C or end of input requests an exit with the same unsaved-change check.
If input ends again during that check, Mundane warns
and exits without saving. A provider may continue processing an interrupted
request.

Both layouts show the diff and repeat the file path in the approval
prompt when space allows. Wide characters in a filename can make the
prompt wrap. The approval prompt clears unread keystrokes. It never
uses a queued question or an unfinished line. Type `yes` at the
prompt to apply an edit, or press Enter to decline. If you decline, chat
confirms that the file is unchanged. You can request the edit again later.
If the model groups several edits to one file in a single proposal,
your decision covers the entire diff. Separate proposals still prompt
individually.

Use `python -m mundane chat --no-fixed` or add `--no-fixed` to a review
for line-by-line output. Mundane uses that layout automatically when
any stream is redirected, the terminal lacks ANSI support, or the window
is smaller than 40 columns by 6 rows at startup. Both layouts use native
scrollback. Fixed chat scrolls long input horizontally and supports
Left, Right, Home, End, Backspace, Delete and Ctrl+U to clear the line.
Resizing can move the banner until the next prompt. Line-by-line chat
and edit approvals use the terminal's regular input.

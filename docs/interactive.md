# Running Mundane

Run from the checkout or [put it on the import path](../examples/README.md#run-from-another-directory).
The commands below assume a [configuration](configuration.md) with
grants covering the selected project. Replace the paths and commit IDs.
Home settings and launch-directory overrides still apply when you pass
`--workspace`. For complete setups, see [chat](../examples/interactive-chat/README.md)
and [review](../examples/code-review/README.md). Add `--worker` to either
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
- **Port** creates or reopens a migration. In the dry run above, describe
  the goal, edit the plan and save it. The command exits before approval.
  Run `python -m mundane port --resume NAME` with the saved name and the
  same workspace and configuration to continue. See the
  [walkthrough](../examples/port/README.md) for approvals and repairs.
- **Chat** accepts one question per line. Try “Find the callers of
  can_fulfill” and then “Show me the tests for the exact-stock case.”
  With default settings review the diff before typing `yes`. Mundane
  ignores case and surrounding whitespace. Any other reply declines the
  edit. Use `/save` to keep the conversation before `/exit`. Send piped
  questions as UTF-8, including on Windows.
- **Review** compares two commits or reviews local changes. Use the Git
  repository root as the workspace. Findings go to stdout and progress
  to stderr. A completed review exits zero even when it finds problems.

### Review local changes

```sh
python -m mundane review --staged --workspace C:/Projects/example
python -m mundane review --uncommitted --workspace C:/Projects/example
```

Use `--staged` to compare HEAD with the index: an unstaged fix won't hide
a staged regression. Use `--uncommitted` to compare HEAD with the net
changes in tracked working files, including staged additions and tracked
deletions. Neither mode includes untracked files. These flags cannot be
combined with each other or with the two-commit `review BASE HEAD` form.

Both modes are read-only and respect configured readable roots. They use
a consistent snapshot for patches, source, searches and citations;
`base` means committed HEAD and `head` means the captured index or working
tree. If capture detects a change, rerun the review. Make an initial
commit if HEAD is missing, or resolve and stage any index conflicts before
trying again.

Working-tree capture uses Git's built-in normalization (including line
endings) with HEAD attributes. It does not run external clean filters.
If HEAD names a filter for a permitted tracked path, or the index contains
an in-scope submodule, use `--staged` to review the recorded blob or gitlink
instead. If capture hits a size limit, narrow the readable roots or use
staged review. See the [specification](SPEC.md#review) for capture limits.

Chat reads the working copy of a permitted root `AGENTS.md`. Two-commit
review uses the base commit's copy; local-change review uses HEAD's copy.
Review reads this file only when the whole repository is readable. Both skip
binary files and files over 4 MB. They use only the first 8,000 characters
of eligible guidance. Long conversations are summarized in memory.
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
to cancel. The counter shows your position among the matches. Type `//`
to start a question with a slash. For commands available while waiting,
see [Interactive layout](#interactive-layout).

| Command | Action |
| --- | --- |
| `/help` | List the commands. |
| `/attach PATH` | Add a readable local image to the next question. |
| `/detach` | Remove all pending images. |
| `/tools` | List chat tools and their status. Use `/tools off NAME` or `/tools on NAME` to change one. |
| `/agents` | Check [subagent](#ask-subagents) status. Use `/agents on` or `/agents off` to change it. |
| `/models` | List primary models as in `doctor --list`. Use `/models translator` for the translator endpoint. |
| `/model [NAME]` | Show the primary model or select a model ID. Use `/model --reset` for the startup selection. |
| `/mode` | Show the current tool calling mode. Switch with `/mode native` or `/mode translated`. |
| `/translator [NAME]` | Show or select the translator model. Use `--on` or `--off` to switch modes and `--reset` to restore the startup ID. |
| `/context` | Show estimated token use, the context window and any rate limit. |
| `/compact` | Ask the primary model to summarize the conversation. Compare estimated use before and after. |
| `/clearctx` | Start fresh. Keep stored chats, project instructions, tool selections and scrollback. Agent availability returns to the launch default. |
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

### Ask subagents

Use `/agents on` between turns or start `python -m mundane chat --agents`.
Add `--worker` for the configured remote workspace. Assignments run one at a
time and use extra model requests. You can also [set the startup default](configuration.md#saving-subagents).

**Saving the chat also saves its agents.** Private conversations can
contain file excerpts that never appeared in the parent answer. See
[session storage and compatibility](configuration.md#saving-subagents)
before using automatic history or `/save`.

**Give two reviewers the same brief.** Enter `/agents new`. Name the
first reviewer Kim, accept `opinion`, and give standing instructions
such as “You are a skeptical tester. Give a concrete failure timeline.”
Accept the current model, inherited reasoning effort and no shared
dialogue. Add another recipient named Sol with instructions such as
“You are a patient designer. Explain how a user could recover their work.”
Finish setup and send one message.

> An editor overwrites a shared document every 30 seconds and keeps one
> backup. What should we change?

The CLI sends the same brief directly to each recipient and prints
labelled reports. Configured credentials are masked in assignment text.
The lead sees those reports in the conversation on
its next turn. Setup alone makes no model request. Ctrl+C cancels
setup. If a later recipient fails validation, press Enter to keep the
valid recipients or choose to add another. When the roster is full,
you can still select existing agents by ID. For a quick second opinion, enter
`/agents use opinion` and then type your question.

**Reuse a named reviewer.** If you have [configured personalities](configuration.md#named-personalities),
interactive `/agents new` lists their keys when you can create a new agent.
Enter a key to preview the display name, permission profile and standing
instructions before entering a brief. Model, effort and dialogue sharing
still use the usual prompts and defaults. Press Enter at the personality
prompt to continue with an ad hoc name or existing `#ID`. A personality
starts fresh; only `#ID` continues that agent's private conversation.
Previewing does not allocate an ID or make a model request.

Piped `/agents new` does not prompt for a personality, even when presets
are configured. Put each field on its own line. For a new
agent supply the name, profile, instructions, model, reasoning effort and
parent dialogue choice. Use a blank line to accept a default. For an
existing agent supply just the ID and dialogue choice. Use `recent N`
on one line. After **each** recipient, including the fourth, supply
`yes` to add another or `no` to finish. At the four-agent limit only
`no` or a blank line is valid. The next line is the shared brief.

**Ask the lead to manage the team.** For example, ask “Have two opinion
agents independently assess this proposal. Give one a tester's role and
the other a designer's role. Then have each critique the other's
suggestion and tell me where they disagree.” The lead decides which
tools to call and what to put in each brief. Check the CLI outcomes and
`/agents` to verify who actually ran. A shared model can reach similar
conclusions even with different instructions.

| Command | Effect |
| --- | --- |
| `/agents` | Show the roster, capacity, models, requested effort, owners and status. |
| `/agents on` or `/agents off` | Enable or disable assignments in this chat. Existing agents and their histories are preserved. |
| `/agents new` | Set up named agents or add existing IDs to a group. |
| `/agents use opinion,explorer` | Send the next message to two fresh agents. You can also mix profiles and existing IDs. |
| `/agents use #ID` | Continue that agent's own conversation. Use an unambiguous ID prefix to select it. |
| `/agents context recent 2` | Include the last two retained exchanges with the next direct assignment. Also accepts `none` and `full`. |
| `/agents show #ID` | Inspect initial access, instructions, the latest successful brief preview and up to 16 KiB of its answer. |
| `/agents retry` | Select failed recipients without parent dialogue. Restore the brief if the whole assignment was set aside. |
| `/agents cancel` | Remove the next-message selection. |
| `/agents clear #ID` or `/agents clear all` | Permanently close one agent or the entire roster. Published reports remain. |

**Context.** Fresh agents get their task and standing instructions.
Follow-ups also get the agent's own working conversation. Each assignment
defaults to no new parent context. The lead may include its current
question and applied steering (`current`), add the last N complete
exchanges (`recent` with `context_turns`) or add all retained dialogue
(`full`). For direct assignments the current message is already the task.
Shared dialogue excludes tool traffic, attachments, unfinished replies,
compaction summaries and searchable history. Older saves can contain
ambiguous summary headings. Recent sharing omits those exchanges
without replacing them with older ones. Earlier reports and text
quoted in a brief can still disclose information. A selection that cannot
fit may require fewer exchanges or a shorter task.

**Tools and models.** `opinion` uses supplied text only. `explorer`
also gets workspace guidance and a subset of enabled file, search and
Git readers. Guided setup defaults to `opinion`. A lead calling
`spawn_agent` without a profile gets `explorer`. Neither can edit, use services, search earlier chats or
create agents. The lead retains its usual tools and write policy.
Agents keep their original model and requested reasoning effort when the
lead changes models. A changed endpoint, translator, workspace, SSH
target or readable scope can pause a follow-up. Restore compatible
settings or start a fresh agent. With saved agents, restore the original
readable directories before sending, compacting or saving, or close
those agents first. Disabling a reader cannot erase facts
already seen.

**Ownership.** The lead can use `spawn_agent`, `list_agents`,
`followup_agent` and `close_agent`. It can close its own available
agents. Only you can close agents you create directly or take over
with a successful direct follow-up. When `followup_agent` is enabled,
the lead can still ask those agents questions, extend their private
histories and receive reports. A lead's changes only take effect
when its turn completes. Close unneeded agents to free slots.

Use full IDs when scripting closure. Clearing a saved agent by prefix or
clearing all saved agents requires interactive confirmation. With pending
changes in a saved chat, use `/save` to publish the removal. Clearing does
not remove earlier parent reports.

**Interruption and retry.** Direct assignments accept text only. In the
fixed layout, Enter while working queues an ordinary question to the
lead. Steering during lead delegation interrupts the active agent and
skips waiting assignments. Stop a direct group to change its brief.
In an interactive chat, total failure or Ctrl+C keeps the selection.
After you resolve any held question, the fixed layout restores the
brief on an empty input line. It survives recovery commands such as
`/save` and `/agents on`. Send the restored brief or use `/agents cancel`
before selecting different recipients.

If you started typing while the agents worked, that line stays addressed
to the lead. Send it or clear it and press Enter before selecting agents.
If the whole assignment failed, use `/agents retry` to restore the
brief and recipients or `/agents cancel` to discard them. Resolve the
set-aside assignment before changing recipients, tools, models or mode.

If any recipient succeeds, the next message goes to the lead unless
you select recipients again. In this case `/agents retry` selects only
the failed recipients. Re-enter the brief. Both kinds of retry reset
parent sharing. Use `/agents context` if you want to share dialogue.

Retry before leaving the chat. A change to tools, models or mode clears
a partial retry. Closing an agent removes only that recipient from a
retry. If all recipients close, Mundane displays any set-aside brief
for copying and leaves it unsent. Selection numbers distinguish new
agents with the same name. A failed follow-up preserves the previous
successful report.

If Mundane cannot verify a save, use `/save` before sending, compacting
or closing agents. If the session was already saved, reload the named
session. Piped chat exits with a nonzero status if an autosave failure
is still unresolved when the script ends.

Each group accepts up to four assignments, with eight per lead turn.
An assignment can use eight reader calls and up to six rounds including
the final answer, subject to the configured lower round limit. Long reports
can be shortened to fit the lead's context. Direct assignments append
reports without running the lead. Use `/compact` to summarize a long
conversation before the next lead request.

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
chat or loading a session keeps the active selections. Changing them
does not edit your configuration. Saved agents retain their model and
translator settings, including inherited values. Use `/model --reset`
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
a kept chat. **Saved** means you loaded a conversation without autosave.
Use `/save` to keep it and enable autosave.

If autosave fails after an answer, use `/save` **before sending another
message**. With history enabled, this also retries recording the completed
turn for search. If agents are enabled or the chat has an agent roster,
you must save before sending or compacting, or use `/clearctx` to discard
the unsaved turn. Otherwise, starting a new turn drops the unrecorded
search entries.

Before `/exit`, `/quit`, `/clearctx` or `/load NAME` would lose changes,
type `save` to keep the conversation or `discard` to continue without
saving those changes. Press Enter to cancel. A failed save leaves the
chat open. Leaving clears queued images, unsent recipient selections and
draft instructions even if you save the chat. When only those drafts are
pending, choose `discard` or cancel.
These prompts require terminal input and at least one visible output
stream. Piped questions and commands never supply confirmation replies.

Once a chat has a saved record and autosave is on, Mundane saves each
question before sending it. If the turn stops before a reply is saved,
reopening shows the unanswered question. This recovery is unavailable
on the first turn of a new chat. Check for file changes before resending.
If the question was a direct assignment, reselect the recipients and
sharing before entering the brief. Draft selections expire when chat exits.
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
At recording startup or first save, Mundane creates a `.gitignore` if
missing in `.mundane-llm-tools/`, the parent of `sessions/`. File and
Git tools exclude all `.mundane-llm-tools` directories, even after you
switch configs.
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
its first occurrence in the same request. Chat and review send the full
text of each distinct result to the summarizer, splitting large results
across requests when needed. The notes can still omit details. Recheck
the source before relying on exact wording or a value that may have changed.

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
The top banner shows the command, estimated context use and, during
a turn, the latest tool.
`CTX 20%` means the current conversation uses about one fifth of the
primary model's configured context window. Instructions and tools count
from the start. The percentage can drop after compaction.

At `Ready` in chat, ask a question or run a command. During a turn the footer
shows elapsed time, recent activity and any [live preview](configuration.md#streaming-in-interactive-chat).
Only the finished answer goes to stdout. The footer clears, but a resize,
scrollback or screen capture can preserve temporary text.

While chat is working, you can submit one text message at a time.

- When the prompt says `Enter queues`, press Enter to queue a separate
  question. Start with `//` for a literal slash.
- When offered, use `/steer TEXT` to redirect the current answer.
  `after tools` means the batch finishes first. `answer only` means
  the next round cannot use more tools.
- Type `/unqueue` to withdraw a pending message. After a stop or failure,
  review any held input. Use `/send` for a held question or copy and
  remove an unapplied direction. If autosave failed, run `/save` first.

See [steering and queueing](chat-steering.md) for timing and recovery.
An unfinished line stays editable across waits and returns at the next
prompt. The limit is 256 KiB of UTF-8 text, including the revised
question for steering. Wait for the idle prompt to attach images or run
other commands. Line-by-line and piped input stay sequential.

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

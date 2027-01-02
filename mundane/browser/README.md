# Desktop chat, Review, Merge and migrations

For your own workspace, [chat with a model](#chat-with-a-model).
The browser starts with **Chat** only. To try the other workflows
offline, run the scripted demo from the checkout without a model or
credentials.

```sh
python -m mundane.browser.demo
```

Select **Trace a stock issue** and press Enter. The demo reads a real
`stock.py` in a disposable inventory project. Replies are scripted for
project, stock and test questions. No prompts go to a provider.

1. Choose **Save** and name the chat `stock-trace`.
2. Open **stock-boundary**, rename it with the pencil and ask a follow-up.
   This session autosaves. Look for **Chat saved** after the answer.
3. Select **New chat** and switch back using **Open chats**.

Press Ctrl+C in the launching terminal to stop the demo. If warned about
unsaved messages, export them or press Ctrl+C again to exit. Stopping
removes the temporary project, including saved sessions. Try
`python -m mundane.browser.demo --history` for automatic recording.
The demo enables **Merge** and **Migration** alongside **Chat**.
It also enables **Review** if it can create the sample Git repository.

## Choose an illustration theme

Use the palette button in the header to preview **Animals**, **Nature**,
**Naval**, **Tech** and **The Office** (the default). Choose one to switch
the artwork across Chat, Review, Merge and Migration. The sun or moon
button controls light and dark mode separately.

Set `theme` in your existing `[browser]` table to choose the starting
artwork. Use `animals`, `nature`, `naval`, `tech` or `office`. A palette
choice overrides this default across tabs and reloads at the same
address. Restarting the server usually changes its port, so the new
address starts with the configured theme. If local storage is unavailable,
the picker still works in the current tab until you reload.

## Choose workflows for your workspace

Add or update `[browser]` in your active config. Set the workflows you
want to `true`, then restart `python -m mundane.browser` with your usual
launch options. Using the same config keeps saved chats, plans and
migrations in their original location.

```toml
[browser]
theme = "office"
review = true  # Review
merge = true   # Merge
port = true    # Migration
```

Each workflow switch defaults to `false`. The server hides disabled workflows,
rejects their API requests and skips setup for disabled Merge and
Migration workflows. The browser requires a chat model. The
[browser settings](../../docs/configuration.md#browser-workflows) leave
terminal commands, Chat tools and permissions unchanged.

## Review the chat features

- Hover over a question or reply to see when it was sent or received
  in your local time. Older messages without timestamps have no tooltip.
  Chat and Review activity show each event's local time to the
  second. Hover over a time to see the date.
- Open **formatting** for nested lists, task boxes, a table, a quote,
  a link and fenced code. Links open only when clicked. HTML and images
  stay as text. Very large or markup-heavy replies use plain text.
- Open **long-conversation** for 120 turns. **Older**, **Newer** and
  **Latest** move through pages of up to 24 entries. **Older** lands on
  the last exchange of the preceding page. **Newer** starts at the next
  exchange. **Latest** returns to the end even within a page. **Activity** shows
  up to 60 events from the current or most recent chat turn. A page reload
  keeps that activity. Clearing a chat or loading another session into it
  resets the activity. File outcomes stay with their turns in the live transcript,
  even after the corresponding activity scrolls off the list.
- Choose **Export** for Markdown, plain text or JSON. The download covers
  all pages of the current transcript, including any saved summaries,
  errors and file outcomes still visible. It excludes hidden prompts
  and raw tool records. A reopened session can have less detail after
  compaction. Exported answers may contain private data and untrusted
  Markdown. Keep downloads private. Use **Save** to resume a session.
- In **Translator**, apply an edited ID with **Use model** before changing
  modes. Translation pauses in chat when all tools are off and resumes
  when you enable one. Switching primary models keeps the configured
  context limit. **List models** can flag a different advertised limit.
- Open **Tools** beside the model name and filter by tool or service.
  Turn individual tools on or off between messages. With a filter, the
  bulk buttons affect only the matches. Clear the filter to change all
  tools. Confirm before enabling tools that can write without approval.
  Changes apply to this chat across tabs. Locally, **New chat** starts from
  launch settings. Over SSH it clears the conversation and keeps your
  model, mode and individual tool choices. Agent availability resets to the
  launch default. Review, Merge and migration have their own tools.
  Select **Check** beside **Jira · simulated**. Ask “Read Jira STOCK-42”
  in chat and reopen **Tools** to see the last request result.
  The demo uses an offline Jira fixture for both actions.
- Switch between **Unified** and **Side by side** in a file approval
  or a commit patch. The tab remembers the choice. Very large patches
  use a plain unified view to keep the interface responsive.

## Project commands

Launch with a trusted `--config` to use [project commands](../../docs/configuration.md).
In **Tools** → **Project commands**, each toggle controls one fixed command.
Check the host, directory and rewrite policy. Commands marked **Runs
immediately** can run whenever the model requests them. The composer lists
enabled automatic commands. When enabling several at once, review the
list before confirming. Unavailable commands appear separately with a reason.

For **Asks each time**, inspect the argument list, time and output limits,
then choose **Run once** or **Reject**. Rejection blocks further attempts at
that command for the turn. Even commands without declared source rewrites
can access and change files outside the file grants. Output goes to the model.
After an unknown outcome, inspect the workspace before retrying.

## Ask subagents

In a real chat, open **Agents** beside **Tools** to enable or disable
subagents between turns. All tabs viewing that chat share the change.
You can also start with `python -m mundane.browser --agents` or
[configure the default](../../docs/configuration.md#saving-subagents).
Agents use extra model requests, one at a time within each group. Saving
a chat always saves its open agents, including private messages and file
reads, in plaintext. Disabling assignments preserves this work.

**For separate assessments**, choose **New agent**. Give each reviewer a
name and standing instructions, such as “You are a skeptical tester. Find
a counterexample.” An **Opinion** agent uses supplied text. An **Explorer**
can also use permitted workspace readers. Open **Model and reasoning** to request a different model or effort.
New agents inherit the current settings unless you make a selection.
Pick up to four new or existing agents, choose **Use for next message**,
then send one text brief in the usual message box. Check the recipients above the draft before sending. You can remove
them without sending. Attachments require a message to the lead.

If you have [configured named personalities](../../docs/configuration.md#named-personalities),
select one from **Personality** in **New agent** to preview its name,
permission profile and standing instructions. Choose **Ad hoc** to enter
your own. Preview and selection are local to the tab and do not allocate
an ID or make a model request. Sending to a personality creates a fresh
agent; selecting an existing roster entry continues that agent by ID.
If a draft or retry refers to a removed personality, it is blocked until
you explicitly choose another option or remove the recipient. If the
definition changed, select it again in **Settings** to review the new role.
Saved agents retain their original instructions and normal access checks.

Returning agents remember their own work. By default each gets no extra
parent dialogue. Choose a number of recent exchanges or all retained
dialogue for each recipient if needed. If another tab changes the chat
before you send, review recipients and choose sharing again. This keeps
new exchanges out of a previously prepared brief. The agents work independently.
Their reports become the answer in the main chat and are available to the
lead on its next turn. After a partial failure, choose **Select failed
recipients**. Sharing resets to **None**. Review the recipients and
sharing, then re-enter the task. If settings have changed, review
the saved choices in **Agents** before sending. While a direct group runs,
you can queue a question for the lead or stop to change the brief.
If the group fails while you have **Agents** open or a new draft in
the composer, the tab sets the original brief and recipients aside for
recovery. If the tab loses confirmation of a submission, check the
original chat before resending to avoid assigning the same work twice.
You can keep local changes to an agent's instructions while
a held message or save issue blocks sending. **View** lets you read
and copy local instructions when disconnected or agents are disabled.

**For a combined answer**, ask the lead to consult agents in your message.
Watch progress and [steer or queue](../../docs/chat-steering.md) as usual.
Expand **Agent activity** under the lead's reply to check who ran.
Open **Agents** and inspect an agent's details for its last successful
brief and report. Reopened sessions show saved reports as text.
Only you can close agents you create directly or take over with a
successful direct follow-up. The lead can still use `followup_agent`
to continue their conversations and receive reports.
Closing an agent removes its private checkpoint after saving. Earlier
reports stay in the parent chat. See [limits, access and ownership](../../docs/interactive.md#ask-subagents).

## Ask about an image

Choose **Images** beside **Tools** or paste a screenshot into the
message box. When a clipboard contains both text and an image, pasting
inserts the text. Preview up to four PNG, JPEG or WebP images totaling
6 MiB. Use **×** to remove one. Ask a question or press Send with
just the images to request a description. The demo acknowledges the
upload. For analysis select a primary model that accepts images.

The files come from your browser device, even in an SSH workspace.
Choosing a file explicitly shares it with the primary model when you
send. The original file may contain private metadata. Images accompany
the current turn's primary requests, including tool rounds. A translator
can see the primary model's description. Saved chats, traces and exports
omit the attachments. They can still contain text about what was visible.
The composer identifies the receiving model. Confirm before sending if
it changed or if the last model listing reports no vision support.
After a failure, **Edit and retry** can restore the last upload in the
original tab for the same model and conversation. Review it before
sending. Switching chats or models, reloading or sending another message
clears this retry copy. Attach images again for follow-ups.

See [terminal image commands](../../docs/interactive.md#ask-about-an-image)
for local CLI chat.

## Review two commits

1. Choose **Review**. Leave **Base** at `release`, **Head** at
   `HEAD` and **Comparison** at **Common ancestor (PR style)**. Select
   **Compare commits** to pin the two IDs without making a model request.
   **Changes** shows the one file modified on the head branch, `stock.py`.
2. Select **Run review**. **Review activity** shows the latest event.
   Expand it for the full list. Open any file while the review runs.
   Each tab can read a different patch without interrupting the model.
   When the review finishes, an expandable comment appears under the
   changed comparison in `stock.py`. The sidebar counts findings per file.
   Use the arrows to step through findings or select **View in overview**.
3. **Overview** contains the overall assessment, individual findings and
   coverage. Select **head:stock.py:2** to return to the corresponding
   line in **Changes**. Select **head:test_stock.py:3** for evidence in an
   unchanged file. **Back to review** returns to the view you came from.
4. **Copy report** and **Download .md** include the comparison mode and
   both full commit IDs. Comparing again resolves the refs and preserves
   the report for the same commits and mode. If either changes, use
   **View previous report** to read or download the last reviewed pair.
   A rerun that produces a different report also keeps the prior one here.
   The browser server keeps one previous report until it is replaced or
   the server stops.
5. Choose **Branch tips** and compare again. The sidebar now also lists
   `release-notes.md` as deleted. The demo added that file only on
   `release` after the branches diverged. Select either file to see its patch.

For a pull request, put the target branch in **Base** and the branch
you want to review in **Head**. Neither branch needs to be checked out.

| Comparison | What the review covers |
| --- | --- |
| **Common ancestor (PR style)**, the browser default | Changes from the best shared ancestor to Head, equivalent to `git diff base...head` when there is a single merge base. This excludes changes made only on Base. |
| **Branch tips** | All differences between the two selected snapshots, equivalent to `git diff base head`. This is also how the terminal review command works. |

Git runs on the workspace host, including over SSH. If the available
history has no common ancestor or has several equally good merge bases,
the browser explains the problem. Select **Branch tips** to compare the
snapshots directly or supply a specific ancestor as Base in that mode.
Mundane never fetches missing history. These two modes use committed files
only. Compare again to pick up branch movement.

For your project use the Git repository root as the workspace. Supply
a local branch, tag or SHA in each field. Use plain refs such as `main`
and `HEAD`. Revision expressions such as `HEAD~1` are unsupported.
The Git version on the workspace host must support `--attr-source`.
The comparison is restricted to readable roots. **Changes** shows one
page of a file's diff at a time, up to 500,000 UTF-8 bytes or 5,000 lines.
**Load more** replaces that page and **Previous** goes back. An individual
line too large to display gets a placeholder. Large committed files can
still show small changes. Paging affects only the browser display. The
reviewer's Git tools retain their existing access to the pinned comparison
and their own output limits. Check the report's coverage for what the
model actually inspected.

The file summary and source previews use the Git tools’ bounded pages. The model can
request further pages. A citation is a model claim. Check it against
the pinned code. Only findings with an explicit primary location appear
as inline comments. Deletions use the base line number. Other findings
remain in the report. Citations outside the displayed patch open a
read-only source panel. If you edit either revision, switch modes or a
comparison fails, the previous results stay visible with a warning.
Restore the inputs or compare again to update the view.

Each review uses the same isolated, read-only workflow as terminal review.
No chat history goes into the review. All tabs share the latest comparison.
Download reports you want to keep beyond the current and previous
versions or after stopping the server.

## Review local changes

In **Review**, all four choices appear under **Compare revisions**.
Click a label or use Tab to reach the selected option and the arrow keys
to change it. Choose **Staged changes** to compare HEAD with the index,
or **Working-tree changes** to compare HEAD with the net changes in tracked
working files. The Base and Head fields disappear for either local choice.
Select **Compare changes** to capture the files, then **Run review** to
request feedback. Untracked files are excluded, and the report, patch and cited
source identify the selected comparison. Neither mode edits working files
or the index. Local reviews use project guidance from HEAD.

If the evidence changes before a later review or source request, select
**Compare changes** again. Findings from a different snapshot or mode
won't appear on the new patch. Make an initial commit if HEAD is missing,
or resolve and stage conflicting paths if the index is unmerged.

Working-tree capture uses built-in Git normalization with HEAD attributes.
It stops rather than running an external clean filter or guessing at a
submodule's working state. Choose **Staged changes** for recorded blobs and
gitlinks, or narrow the readable roots if capture exceeds its size limits.
See the [terminal commands](../../docs/interactive.md#review-local-changes).

## Merge

In a fresh demo with Git, select **Merge** → **Transfer changes** and
choose **Net change between revisions**. Use `HEAD` for **Before revision**
and `baseline` for **After revision**. Select **Analyze changes**. The
earlier revision accepts orders for exactly the available stock.
Compare the source evidence with the destination, ask about the boundary
case and select **Draft change**. The proposed edit replaces `>` with
`>=` in `stock.py`. Select **Review and save…** and approve the preview
to save the file in the disposable workspace.

See the [Merge guide](../../docs/merge.md) for input formats, limits
and recovery. In local and SSH workspaces Merge runs exclusively with
the primary chat's model and workspace permissions, outside chat history.

- Choose **New plan** to leave an open plan and start another. Choose
  **Help with a Git merge** or **Transfer changes**. For a transfer,
  use **Adjust destination or instructions** to remap a file or request
  a reimplementation. If the encoded request exceeds 256 KiB, the browser
  keeps your draft. Save a large patch in the workspace and choose **Patch file**.
- Each save requires approval, even with automatic chat writes. At the
  preview choose **Stop merge task** to keep drafts. Rejecting or skipping
  a change in a series discards other unsaved drafts too. Use **Resume
  analysis** to revisit dependencies. **Replan…** discards pending proposals
  and refreshes analysis. Saved files stay on disk.
- **Stop** interrupts a running job. Reopen a checkpoint under **Saved plans**.
  Plans and exported JSON can contain plaintext project code.
- **Workspace checks** lists configured Merge commands even without the
  Migration tab. Check the host and plan directory before clicking.
  **Runs immediately** starts the check on that click. **Asks first**
  requests approval for one run. Opening or saving a plan never runs a
  check. The history shows files saved at check time. Run a fresh check
  after editing.

## Workspace workers

```sh
python -m mundane.browser --worker --config your-config.toml
```

Configure [SSH or a command worker](../../docs/configuration.md#workspace-workers)
as for the CLI. Command launchers and project commands require a trusted
`--config`. The header shows the destination and worker
connection status. The interface, server, model client, session store and
approvals stay local. With `--worker`, workspace tools run on the configured
host or in the guest. With Migration enabled, the browser starts a
separate migration worker on the same host.

Merge shows the host and workspace in its sidebar. File paths, Git operations,
simulations and approved checks all use that host. Plans stay beside the
local configuration. Reopen a plan after an interrupted save to verify
the destination.
A remote review uses a separate worker pinned to the comparison's
effective base and head commits.
An idle worker may reconnect during the next tool request. If Chat loses
a save reply, wait for the save to finish and ask Chat to use `read_file`
on the reported path. Until then, edits and migration checks are blocked.
An interrupted Migration save also blocks competing writes and checks in
Chat and Merge while the worker may still be writing. Resume Migration to
verify the result. If Mundane cannot confirm the old worker stopped, verify
its shutdown before restarting and checking the file.

## Migration dashboard

Choose **Migration** in the demo or [enable it](#choose-workflows-for-your-workspace)
with `port = true` under `[browser]`. The dashboard uses the
[port workflow](../../docs/PORT.md) and always runs alongside Chat.
Switch screens during a job to read chat, inspect a comparison or
prepare a draft. A banner shows progress and pending decisions.
Choose **Return** or **Review request** to go back, or stop or pause
the job from the banner. Migration jobs run exclusively.
Migration uses the primary chat's selected model. If you configure
`[port.review_model]`, migration reviews go to that model and endpoint.
Migration tools and approvals are independent of your chat tool selections. Pause a migration before
starting another operation.

When Migration is enabled, anyone with the private browser link on this
machine can interact with migrations, including approving
configured commands. **Commands run project code with the account's
permissions and can access files outside the directory grants.** Use a
trusted project and configuration. Check each command's permission and
the migration destination before approving the plan or resuming.
After the baseline starts, the dashboard shows its saved order, even
when the configuration changes. The command list reflects approvals
for this migration and explains when a command is unavailable. A
previously approved command can run again without a prompt.

- The scripted demo opens **Inventory** with a sample goal. Select
  **Build and review plan**, then **Extend coverage**. Each choice
  explains its effect and takes effect immediately. Hover over a smaller
  control for more detail.
- Use the arrows to reorder components, or **Exclude** and **Include**
  to change scope. **Change tests** updates the test strategy. The demo
  uses a scripted inventory plan. Moving tests ahead of stock disables
  approval and explains which dependency to fix. **Skip test creation** omits the test
  component. For a dry run, start with **Plan only** and choose
  **Finish planning** after editing.
- Choose **Approve plan**, **Guided**, then **Review every file**.
  Inspect the diff and choose **Approve and save** or **Reject**.
  After component review, continue to the named component or the final
  review, or choose **Pause here**. The demo writes disposable files
  and runs no configured checks. On real projects, Port runs the checks in
  `port.baseline` in order before edits. **Approve for this migration**
  covers repeated requests for the same command on that host and destination.
  The progress area shows current verification results. Pre-edit checks and
  older results stay in the history. A completed review can have unrun checks.
- The activity list shows the latest 60 events. Expanded checks stay open
  during progress updates. Switching migrations keeps unsent instructions
  or diagnostics separate for each migration until the tab reloads.
- Use **Pause** to interrupt work. Pausing a queued creation or the initial
  directory checks leaves no new migration. Once Mundane starts creating
  the checkpoint, it finishes that step. The header shows what happens
  next. **Continue planning** stays read-only. **Return to draft** lets
  you review and resubmit unsaved instructions or diagnostics. **Continue
  repair** uses saved diagnostics. Refreshing the list keeps the same
  action. Switching migrations and coming back clears the paused action.
  **Run with saved approvals** can start work immediately. To change
  permissions first, choose **Change approvals**. To recover plan feedback
  after pausing, choose **Request changes** again. This tab restores
  unsent text only for the same migration, question and plan. Reloading
  the tab clears the draft. The saved checkpoint determines which approvals
  still apply. **Change approvals** updates those choices and retries
  deferred components. Resolve uncertain operations before continuing.
  An unattended command with an unknown outcome requires **Reconcile command**
  so you can confirm what happened before work resumes.
- If an interrupted save left unexpected contents, choose **Pause here**
  to keep the original and proposed versions in the checkpoint. Inspect
  the file before choosing **Accept inspected file**. For unattended runs,
  use **Reconcile save** to confirm a [manual repair](../../docs/PORT.md#pause-repair-and-resume).
- Paste diagnostics to **Repair from diagnostics**, or use **Assess
  instructions** for plan changes. Expand **Migration report and findings**
  to inspect the current report. Download a Markdown copy to keep it.
- Expand **Start a migration** and provide a name and two existing, separate directories
  within the workspace. The dashboard shares records with terminal port.
  For setup and inspection without a model, use
  [`python -m mundane port` in the terminal](../../docs/PORT.md#local-setup).
  Keep migration storage private. It can contain source and diagnostic data.

## Try a file edit

Start `python -m mundane.browser.demo` with a fresh workspace and open
**Chat**. If you saved the Merge example, restart the demo first. A new
chat shares the same files, so the comparison would already be fixed.

1. Select **Fix the comparison** and send the suggested prompt. Compare
   the removed and added lines in `stock.py`. Choose **Reject**.
2. Send “Please fix that comparison.” Choose **Approve and save** on
   the new preview. The green file notice confirms the tool saved it.
3. Ask “Show stock.py” to check the result. “Revert the fix” proposes
   the reverse edit. “Create inventory.md” proposes a new file.

The demo writes only in its disposable project. For your own project,
configure [writable directories and approval](../../docs/configuration.md#workspace-and-directory-permissions).
With no active project commands, the header reports **No file access**
when there are no readable roots and file editing is unavailable. It shows
**File tools read only** when there is read access but no active writer.
Project commands in chat, Merge and
Port have separate permissions. **Ask before writing** is the default with a grant.
**Automatic writes** means `write_approval = "never"` and permits the
model to change files without asking.

When chat groups several edits to one file, the preview shows them
together. Accept or reject the whole proposal in one step.

The preview compares raw text. It labels uniform Windows line endings
as CRLF and makes control characters, literal backslashes and missing
final newlines visible. A preview containing a known configured credential
is refused. Esc minimizes the preview. **Review pending change** reopens it.
Refresh preserves a pending proposal. The first decision applies to that
proposal alone. If a file changed while you reviewed it, a fresh proposal
is needed. A newly created file never overwrites an existing file.

**Reject** lets the model continue. **Stop turn** cancels further work.
With no connected tab polling for 90 seconds, a pending approval expires
and the turn stops. Writes already started finish before a stop takes
effect. Saved files stay on disk even if the model fails or you discard
the conversation. The chat's **Save** button only saves conversation state.

## Chat with a model

Use the same trusted TOML and model as terminal chat. To run against an
installed local model, replace `MODEL_ID` with its name.

```sh
python -m mundane.browser --config config.example.toml --model MODEL_ID
```

For a configured project, run from its trusted launch directory with the
checkout on the [import path](../../examples/README.md#run-from-another-directory).

```sh
python -m mundane.browser
python -m mundane.browser --workspace C:/Projects/example --no-open
```

- `--config FILE` selects one TOML file. Without it the home settings
  and launch directory overrides apply. `--workspace` changes the tool
  root. It cannot grant access. Expand **Readable roots** to check scope.
- Add `--verbose` to the browser or demo command to see timing information
  in the launching terminal. Compare queue and total action times with
  model calls, tools, file previews and migration commands. Timing lines
  omit prompts, paths, arguments, headers and response text. The launch
  link itself is private, so avoid sharing the entire terminal log.
- The browser connects to Python on IPv4 loopback. **The configured model
  receives prompts and tool results**, including project content. Use a
  local endpoint with no external services for offline work. Terminal
  slash commands are unavailable. Session storage is separate from
  workspace write permissions.
- The server prints a private, per-launch link and opens the default
  browser unless you supply `--no-open`. Keep the full link private.
  Anyone with the link on this machine can use the chat, approve edits
  within granted directories and manage compatible stored conversations.
  The tab retains the launch token in session storage for reloads. Keep
  the server local and use a trusted checkout and browser.
- Use Enter to send, Shift+Enter for a newline and **Stop** to interrupt
  work. Activity updates while the model works.
  **Stop** cancels network and retry waits. A local file or Git operation
  already running may finish before cancellation takes effect.
- Tabs opened from the same link share a list of open chats. Each tab
  can select a different one. Tabs viewing the same chat see the same
  messages and approvals. Refreshing restores the visible conversation,
  including failed or stopped turns.
  Only successful turns enter model context. A pending draft is local to
  the page. Saving a conversation excludes the unsent draft. Starter
  suggestions and **Edit and retry** ask before replacing it.
  Drafts disappear on reload or close. The page asks the browser to warn
  you before leaving a draft. Browsers can suppress that warning.
  Closing a tab leaves the server running. Save your chat before stopping
  the server. In an interactive terminal, Ctrl+C while idle with unsaved
  messages gives you a chance to save. Pressing it again without further
  work exits and discards those changes.

### Seeing work in progress

The current turn shows elapsed time, tool activity and any file outcomes.
The status counts successful saves during the turn. Multiple saves can
refer to the same file. **Summarizing earlier exchanges** means the model
is making room for more work. Activity shows the estimated sizes before
and after automatic compaction, then the next model or tool step.
With [streaming enabled](../../docs/configuration.md#streaming-in-interactive-chat),
all tabs viewing the chat can see its temporary preview. **Thinking** is
a status. Only the finished answer appears as a reply you can copy or
export. Expand **Activity** to review the last turn or check the file
operations below an answer. A failed or stopped turn keeps the error
and file outcomes visible.

### Sending a message while Chat is working

Type a message and press Enter or click Send. **Queue next** asks a
separate question. **Steer** redirects the current answer. During tools
you'll see **Steer after tools**. Cancel keeps your draft. Use **Reject**
for a proposed edit or **Stop** to interrupt work. If the stage changes,
reopen the dialog to see when your direction can take effect.

One pending text message is shared across tabs. Use **Remove** before
Mundane starts applying it. You can keep drafting while submission is
blocked. If another tab submits first or the turn changes, check the chat
before trying again. The browser keeps your unaccepted draft.

Check the message above the composer after a stop or failure. For a held
question choose **Send now** or **Remove**. Copy an unapplied direction
before removing it to reuse the text. Pending messages survive page
reloads. See [steering and queueing](../../docs/chat-steering.md) for
timing, approvals and recovery after a failed save or uncertain SSH write.

## Checking setup and service connections

Review **Setup warnings** below the header before starting work. For
example, if you configured SSH and launched without `--worker`, Mundane
uses a local workspace. Collapse the warnings to keep them within reach
as you work. Restart with the corrected settings to apply them.

Chat uses the same optional [services](../../docs/tools.md) as the CLI.
The local Python process handles service authentication and requests,
including when using an SSH workspace. The model can use the enabled
read-only tools and receives their results. Service tools are unavailable
in Review, Merge and migrations.

**Tools** shows what the model can call. A configured service without a
token appears as disabled. Set the configured environment variable and
restart to enable it. **Not checked** means no request has run yet.
**Check** sends a fixed read-only request through the configured client.
Neither launching the app nor opening the menu probes a service.
When a check or request fails, look under the service name for guidance
on the endpoint, credentials or connection. An error can have several
causes, so check the suggested settings before retrying.
The timestamp reflects the latest check or tool request. A successful
request cannot confirm access to every project or issue. Bitbucket's
project listing can be public, so its check reports only **API reachable**.

## Working in several chats

In a local workspace, select **New chat** while your first question is
running. Ask another question. The **Open chats** list shows which chat
is running, waiting for approval or queued. Select any row to return to
that conversation. Each tab keeps its own draft and attachments per
chat. Returning restores the reading position if the conversation and
turn count are unchanged. Otherwise the page goes to the end.

If another tab clears, replaces or closes a chat you're drafting in,
look for **Restore draft**. Empty the message box first. Check the
recipient before sending, especially when the draft includes images.
Selecting another open chat in one tab leaves other tabs' selections alone.

- Open up to eight local chats. Each starts from launch settings. Model
  and tool changes stay with that chat. **Review**, **Merge** and
  **Migration** use the primary chat and remain shared across tabs.
- By default jobs run in order. Use **Cancel queued job** to withdraw a
  waiting request and **Edit and retry** to revise it. A pending decision
  can hold up the queue. Return to the owning chat to answer it.
- `--parallel-chats` allows up to two read-only local chats to run at once.
  SSH workspaces keep one open chat. See the
  [two-chat walkthrough and scheduling rules](../../docs/concurrent-chats.md).

## Managing sessions

The left sidebar lists compatible local sessions, newest first. Filter
by name. Spaces and hyphens match interchangeably in this filter.
Use the refresh button to pick up changes from a separate CLI.
The chat server always starts with a fresh chat.

Hover over the chat title or a name in the sidebar to see the local
session folder. Click the copy icon beside the chat title to copy the
path. Before the first save, the tooltip and copy button use the parent
folder for new sessions. Sessions stay on the machine running Mundane even when
the workspace is on an SSH host.

- **Save** lets you name a conversation locally, without a naming request
  to the model. Use up to 64 lowercase letters, digits and hyphens, starting
  with a letter or digit. Save once and new messages and manual compactions
  save automatically, even after reopening the chat. The pencil renames
  the active saved session.
  If a name is taken, correct it in the same dialog.
- Once a chat has been saved and autosave is on, Mundane saves each
  question before sending it. If you reopen a chat with an unanswered
  question, check for file changes before using **Edit and retry**.
  For an unanswered direct assignment, reopen **Agents**, choose
  recipients and sharing again and re-enter your brief.
  The question stays out of the model context and search. Your next
  message replaces it.
- **Recent operations** in Workspace details lists up to 128 file and
  command outcomes, newest first. Reopening a saved chat shows recorded
  results beside the corresponding turns when available. An interrupted
  turn may have saved files even if it has no answer. Inspect those files
  and check for running processes before retrying an unknown operation.
  Opening a chat never replays a tool. The list records past outcomes and
  cannot tell you whether a file has changed since.
  Use **×** to dismiss an unknown remote write warning in this tab.
  Its receipt stays in the conversation. A read of the affected file is
  still required before further edits. A new uncertain save shows a fresh
  warning, even for the same file.
- With automatic history on, the first operation can create a provisional
  session before the first answer. With history off, use **Save** to keep
  an interrupted first turn before leaving. Receipts expire or are deleted
  with the session. Older sessions may have no receipts.
- If an answer appears but autosave fails, use **Save** or **Keep** before
  sending another message or leaving. If agents are enabled or the chat
  has an agent roster, save before sending or compacting. With automatic
  history on, starting another turn drops the failed turn from the
  searchable transcript. If a save cannot be verified, retry **Save**
  before sending, compacting or closing agents. If Mundane reports
  that the save already succeeded, reload the named session. An
  unverified active session can be reloaded from its sidebar entry.
- **Clear** in the primary chat or **Close** in an additional chat
  releases its session lock. In SSH mode, use **New chat**. Resolve
  any held message first.
  Selecting an already open save takes you to that chat. Otherwise,
  loading a saved session checks its scope and lock before replacing
  the current conversation. A failed switch leaves the current
  chat intact. Hover over an inactive row or tab to its trash button to
  delete that session and its history after confirmation.
- **Automatic history** follows [the TOML configuration](../../docs/configuration.md#interactive-history).
  Recording defaults to off. When enabled, completed turns and manual
  compactions save automatically. **Keep** exempts a session from expiry.
  Both interfaces store plaintext context beside the config. It may include
  source and tool results. Use a private location.
- **Compact context** asks the model to summarize the working context.
  The screen keeps the full conversation while it is open. Reopening
  restores the saved summary and recent turns unless automatic recording
  has a complete original transcript. The model receives the saved context
  in either case. Expand **Available tools** to read each tool's purpose.
- Click the model name and choose **Primary** or **Translator**. Enter an
  ID directly or select **List models** and pick an ID from that endpoint.
  **Use model** applies it to the current chat across tabs.
  **Use default** restores the startup choice for that role. These changes
  do not edit configuration files or change endpoint credentials.
- The model button shows the current tool calling mode. Between turns,
  open it and select **Native** for direct tool calls or **Translated**
  to have a translator interpret requests. Selecting a mode applies it
  immediately across tabs for this chat. The translator receives
  primary replies and tool definitions. Without `[translator]`, choose
  its ID on the primary endpoint in **Translator**. The conversation
  stays open. Earlier tool calls become text when you enable translation
  and remain text if you switch back. The Responses API supports only
  **Native**.

To move between interfaces, use the same config, workspace and sufficient
read access. Save and clear or close the chat before using `/load NAME` in
terminal chat. In the opposite direction, save and run `/clearctx` or
exit the CLI, then refresh the sidebar. Only one writer can hold a session.
Import trusted legacy standalone snapshots through the CLI first.

## Implementation and testing

Python owns the conversation, tools and credentials. The browser has no
direct workspace access. [The loopback server](server.py) validates each
request. The `X-Mundane-Chat` header selects the live chat, defaulting
to the primary. Live chat IDs are separate from saved session IDs and
grant no access without the launch token.

The [registry](registry.py) queues one action per chat and assigns each
job a launch-wide ID. Load and delete reserve their targets and recheck
saved metadata at execution. The [executor](operations.py) matches Stop
to the active turn and decisions to individual prompts. It checks for
cancellation before starting work and publishes the outcome under the
same lock used for state snapshots. On shutdown workers finish before
sessions are released.

The [input controller](inputs.py) tracks the single pending message and
records receipts by ID. The [chooser](static/chat-input.js) binds each
submission to its turn and each direction to an open model round. If the
connection drops, the page checks receipts without repeating the submission.

[Chat](chat.py) returns at most 24 completed entries per `/api/state`
poll. The tab sends the revision (`after`) and number of entries it has
seen (`seen`). Unchanged revisions need no response body. A conversation
switch resets the count. Paging and export use `/api/transcript` to read
the same [public turns](conversations.py). Both requests include the
conversation ID and count so a concurrent switch cannot mix sessions.
Each turn includes its question, retained instructions, answer, error and
file outcomes. Progress lives separately from those entries.

[Review](reviews.py) keeps the original Markdown for display and
export. The shared review prompt asks for a heading such as
``### High · Exact-stock orders fail — `head:stock.py:2` ``
followed by an explanation. Only one explicit citation in the heading
anchors the comment. Supporting references in the explanation remain links.
The diff renderer uses the revision side and hunk line numbers to place it.

[The dashboard](migrations.py) sends a checkpoint only when the tab needs
it. The [migration workflow](../port/workflow.py) supplies the question
type and any eligible component IDs. Model clarification questions always
use a text field, even if they quote an approval prompt.

Static files are served by name. The browser uses native modules, CSS,
inline icons and local SVG art. A small Markdown renderer builds DOM
nodes directly and allows only explicit HTTP and HTTPS links.
No installation, external assets, vendored files or build step are needed.

[Illustration themes](static/themes.js) share five Chat scenes, three
Review scenes, two Merge scenes and one Migration scene per set. To add
a set, follow the named SVG views in [Nature](static/nature.svg), add its
key and label in `themes.js`, allow the key in [browser_settings](../config.py)
and list the SVG in `PUBLIC_FILES` in
[server.py](server.py). The portable build uses the same list.

Run the browser suite separately from the [core suite](../../docs/development.md).

```sh
python -B -m unittest discover -s mundane/browser/tests -v
```

Set `MUNDANE_STRESS_PREVIEWS=1` to include a disposable 100 MiB file
rewrite in [the preview tests](tests/test_review_previews.py). It checks
the first page and jumps past two million patch lines to verify the final
change, its line number and its missing newline. The regular suite includes
large isolated edits, long lines, multibyte text and a scripted reviewer
reading beyond the first browser page.

Run the desktop regression checks with `python -B -m mundane.browser.tests.frontend`.
Open the printed loopback URL in a desktop browser. The page runs against
scripted state with no model, credentials or workspace. It lists checks
for steering, queueing, draft recovery, paging during a pending approval, diff views, file
outcomes, exports, retained instructions, formatting, welcome art, inline
findings, comparison errors and migration progress. Stop the fixture with Ctrl+C.

For a manual check, try each suggestion, switch themes and collapse the
workspace panel. Refresh during a turn, then stop a follow-up. Confirm
the previous answer remains and the context estimate returns to its
prior value. Check a resized desktop window and copy a response. Use the
[scripted provider](../../examples/fake-provider/README.md) with its
printed config and workspace arguments to test real HTTP model calls.

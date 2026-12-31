# Running more than one browser chat

Start a local browser, select **New chat**, and submit another question
while the first answer is pending. The **Open chats** list shows up to
eight conversations. Each tab selects its own chat. A second tab can
watch the same answer, or work in a different conversation.

For a follow-up in the same conversation, see [steering and queueing](chat-steering.md).
A pending follow-up joins the workspace queue only after its predecessor
finishes successfully. Other chats already waiting keep their places.

| Launch | How jobs run | File edits |
| --- | --- | --- |
| `python -m mundane.browser` | One job at a time in submission order | Each chat starts with the configured grants. |
| `python -m mundane.browser --parallel-chats` | Up to two read-only chat turns at once | Only the primary chat can have write tools. A turn with any writer enabled runs alone. |
| `python -m mundane.browser --ssh` | One chat per launch | The existing remote write and recovery rules apply. |

Add the usual `--config`, `--workspace` or `--with-port` options as
needed. Try the local modes offline with `python -m mundane.browser.demo`.
The standalone migration dashboard and SSH mode do not accept
`--parallel-chats`.

## A two-chat walkthrough

1. Ask a question in the primary chat, then choose **New chat**. Its
   model, translator and tools start from the launch settings. Draft a
   follow-up in each chat. Switching keeps both drafts, including unsent
   images. To retry a failed upload after switching, attach the images
   again. Reloading the tab loses drafts and restores the selected live
   chat while the server is still running.
2. Send the second question. A waiting job shows its position. Use
   **Cancel queued job** to remove it before any inference, file access
   or session write for that turn. **Edit and retry** restores the
   question for review. Stop a running job in its own chat.
3. If a job needs a decision, go back to its owner. Reading the list
   alone does not keep that approval alive. A file preview never
   transfers approval to another job.
4. Save the conversations separately. Choosing a saved session that
   is already open takes you to the owning chat. **Close** an idle
   secondary or **Clear** the primary to release its session lock.
   Closing a browser tab leaves its chats running. Stop the server
   to release all sessions. Save any messages you want to keep first.

## When can two jobs overlap?

In parallel mode a local chat can overlap another only if both have
no enabled write tools. Disable the primary chat's writers in **Tools**
to let it run alongside a secondary. The check uses the actual enabled
tools before dispatch. Asking the model to avoid edits cannot change
the scheduling decision. Secondary chats have no writable directories
or writer tools in this mode. Read-only describes workspace files.
Normal autosave and configured read-only service requests still apply.

Commit review, Merge and migration use the primary chat's selected models
and their own tool permissions. These jobs, session operations, settings
changes and write-capable turns run exclusively on the main
thread. A queued exclusive job waits for both readers and prevents
later readers from passing it. The existing bounded read path for
pinned review evidence remains available.

A configured token limit keeps the whole launch serialized, including
translator calls. All clients share one [token budget](../mundane/tokens.py).
Its settlement applies to the latest reservation. The original experiment
with overlapping reservations of 117 and 317 tokens and actual use of
110 and 340 left charges of 117 and 340. Locking just the individual
methods cannot fix this. Supporting overlapping limited requests would
require per-attempt reservations or a lock across the request lifetime.

## Isolation and lifecycle

- [Server](../mundane/browser/server.py) checks the launch token, Host
  and Origin. The `X-Mundane-Chat` header selects a live controller.
  Omitting it selects the primary. Unknown IDs fail. Live IDs are
  distinct from saved session IDs and carry no authorization.
- [Registry](../mundane/browser/registry.py) maintains one pending or
  running job per controller. A launch-wide sequence distinguishes jobs
  even when two chats have identical revisions. An accepted `/api/action`
  returns the job ID so a tab can match a result to its own submission.
  Load and delete reserve their target and recheck the saved metadata at
  execution.
- [Chat](../mundane/browser/chat.py) owns messages, history, session,
  tool selection, diagnostics and clients. All launch secrets participate
  in redaction, even in a chat without migration access. Page requests,
  exports, replies and stops stay scoped to the selected live chat.
- [The browser](../mundane/browser/static/app.js) keeps drafts in tab
  memory. Each tab separately tracks the last visible page and scroll
  offset. A peer clearing or closing a chat sets its unfinished draft
  aside for explicit recovery. A different image recipient requires
  confirmation. Polling another chat cannot authorize a stale dialog.
- Shutdown stops job admission, wakes waiting jobs and lets workers
  finish before releasing sessions. Use separate worktrees if multiple
  independent launches may edit the same files. Separate launches have
  separate token budgets and cannot coordinate writers.

## Rechecking the behavior

Run the [HTTP tests](../mundane/browser/tests/test_concurrent_chats.py)
from the repository root with
`python -B -S -m unittest discover -s mundane/browser/tests -p test_concurrent_chats.py`.
The [browser fixture](../mundane/browser/README.md#implementation-and-testing)
also exercises switching, cancellation and draft recovery.

### Local provider check

A Windows run against a private Ollama server used `gemma4:26b` via
`/v1/chat/completions`. Two disposable read-only chats received
different assigned colors. Each had to repeat its color on four
follow-up turns. All ten answers in each mode stayed with the right
conversation.

| Mode | Median time to first answer | Median time to both answers | Pairs with overlapping client requests |
| --- | ---: | ---: | ---: |
| Queue | 0.86 s | 1.78 s | 0 of 5 |
| Parallel | 0.61 s | 1.22 s | 5 of 5 |

These timings run from the start of each pair through the return of
the model calls, excluding browser rendering. The model was already
loaded. Queue mode ran first, so caching and provider load may influence
the difference. The test establishes overlapping requests from Mundane.
The server decides when to schedule inference. Measure your own prompts
and hardware before choosing a default.

A separate cancellation run stopped one request while its peer answered
and then successfully reused the stopped chat. The Chrome walkthrough
also submitted two different prompts and verified both answers on their
own screens.

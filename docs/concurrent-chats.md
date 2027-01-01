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
| `python -m mundane.browser --worker` | One chat per launch | The existing remote write and recovery rules apply. |

Add `--config` or `--workspace` as needed. Choose
[optional workflows](configuration.md#browser-workflows) in the active
config. Try the local modes offline with `python -m mundane.browser.demo`.
Worker mode does not accept `--parallel-chats`.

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
   If a held message blocks this action, remove it or send the held
   question and wait for the answer.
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
and their own tool permissions. A configured `[port.review_model]` handles
migration reviews separately. These jobs, session operations, settings
changes and write-capable turns run alone. A queued exclusive job waits
for both readers and prevents later readers from passing it. You can
still inspect evidence from a pinned commit review.

A configured token limit keeps the whole launch serialized, including
translator calls. All clients share one [token budget](../mundane/tokens.py).
Even when Mundane sends overlapping requests, the model server may
process them one at a time.

## Isolation and lifecycle

Tabs viewing the same chat share its messages, active job, approvals,
models and tools. Drafts and scroll positions belong to each tab.
See [working in several chats](../mundane/browser/README.md#working-in-several-chats)
for switching and recovery.

Use separate worktrees if multiple independent launches may edit the same
files. Separate launches have separate token budgets and cannot coordinate
writers.

## Rechecking the behavior

Run the [HTTP tests](../mundane/browser/tests/test_concurrent_chats.py)
from the repository root with
`python -B -S -m unittest discover -s mundane/browser/tests -p test_concurrent_chats.py`.
The [browser fixture](../mundane/browser/README.md#implementation-and-testing)
also exercises switching, cancellation and draft recovery.

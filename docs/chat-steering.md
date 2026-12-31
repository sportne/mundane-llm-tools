# Steering and queueing in one chat

While Mundane works on your question, you can **steer** that answer or
**queue** a separate question. Each chat has room for one pending text
message. You can keep typing a draft while that space is occupied.

| While working | Browser | Interactive CLI with fixed layout |
| --- | --- | --- |
| Add “Focus on Windows” to this question | Submit the text, then choose **Steer** | `/steer Focus on Windows` |
| Ask “Which tests would catch this?” next | Submit the text, then choose **Queue next** | Type the question and press Enter |
| Withdraw the pending text before it is used | **Remove** | `/unqueue` |
| Cancel the current turn | **Stop** | Ctrl+C |
| Send a held follow-up after recovery | **Send now** | `/send` |

See the [browser instructions](../mundane/browser/README.md#sending-a-message-while-chat-is-working)
and [terminal guide](interactive.md) for availability, drafts and recovery.
The browser server owns accepted messages across tabs. Closing a tab can
leave queued work running. Exiting the process discards pending input.

## When the direction takes effect

The [agent loop](../mundane/agent.py) receives complete model responses.
Steering cannot change a request already on the wire. Waiting for its
return lets the [client](../mundane/client.py) settle token usage and
avoids immediately starting another generation while the provider may
still be working on the first one. The tradeoff is that the user waits
for that request, including ordinary retries. Use Stop to interrupt it.

The turn owner checks for steering before translating a decision and
again before accepting the translated decision. Accepting a steer
discards the entire unused answer or proposed tool batch. Mundane then
asks again on the next budgeted round. Earlier evidence and completed
edits stay in place. The model can still miss a direction, especially
when it conflicts with the original request. Use Stop and review pending
edits if you need to prevent an action.

If only the answer-only round remains, the revised
answer must use the available evidence. With `max_rounds = 1` there is
no steering window.

Steering closes before a tool batch starts. The [snapshot format](../mundane/snapshots.py)
requires a result for every native call, and Responses API replay retains
the whole proposed batch. Trimming calls or inserting a user message among
their results could break the next request. Approve or reject a proposed
edit separately. Steering cannot undo edits or revoke write access.

The [chat turn](../mundane/chat.py) keeps the original question and labeled
updates together in a single user message. This lets [compaction](../mundane/context.py)
pin the whole request and keeps the original timestamp and image marker.
Before asking again, the owner updates any pending autosave and revises
the user entry in [staged history](../mundane/history.py) without losing
completed tool rounds. The combined question appears in retry, transcript,
search and export. The history records one turn.

## When a follow-up starts

The [browser input controller](../mundane/browser/inputs.py) reserves the
slot in memory. A submitted question waits outside the model context,
search history, export and saved session until its own turn starts.
The controller checks the live chat, conversation and job. Steering also
requires the exact model round. Progress updates do not change these IDs.
A bounded list of receipts lets a tab check an uncertain submission
without automatically repeating it. Other tabs on the same chat see the
redacted preview. The open-chat list shows only a pending indicator.

The browser publishes the answer, releases any reader slot and admits
the next question under the same lock. The follow-up receives a fresh
job ID and joins the tail of the [workspace queue](concurrent-chats.md).
One poll can show both the previous answer and the new active job.
A stale Remove or Stop cannot cancel the new job.

A stop, failure, uncertain SSH write or failed autosave holds the pending
message for review. The browser also holds it if refreshing the session
list failed, so the next job cannot clear the warning. Save if needed.
Remove held input before changing sessions or models. An unapplied
direction never becomes a separate question automatically.

## Terminal input

The [live editor](../mundane/live_input.py) reads keys during fixed-layout
chat waits. The waiting thread exits before the turn owner uses a model
response or asks for approval. A partial line remains a draft. The usual
input flush still requires a fresh approval after the diff appears.
Commands, redirected input and plain terminal mode keep their ordinary
input handling.

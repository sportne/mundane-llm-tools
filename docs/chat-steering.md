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

## Live output

Chat starts with streaming off. In the existing `[model]` section set
`stream = true` to receive incremental output for native text chat.
See [configuration](configuration.md) for the `display` settings. You
can steer, queue and follow tool activity with either transport.

The [HTTP worker](../mundane/network.py) assembles a complete response.
The turn owner samples one replaceable [preview](../mundane/streaming.py)
for that request. The browser includes it in the existing active-job poll.
The fixed terminal redraws it above the editable line. A cancelled worker
has no way to update the next request's preview.

During a request you may see a draft, a progress update, or only elapsed
time and activity. A model can call a tool without writing any public
text. Tool arguments, raw thinking and encrypted replay data are never
previewed. Only direct OpenAI Responses requests in detailed mode ask for
public summaries. Some compatible endpoints put raw thinking in fields
named “summary”, so Mundane does not display those fields on other hosts.

A draft can change or disappear. Starting tools, replacing the request,
stopping, losing the stream or receiving the answer clears it. The
transcript keeps the user instructions and one validated answer per
turn. Tool results still belong to model context and can appear in
optional history. Saved changes and failures remain reviewable.

## When the direction takes effect

- **During a model request or translation**, the turn owner claims the
  direction, closes the current transfer and discards the unused reply,
  including any proposed tools. The provider may continue computing.
  The interrupted attempt consumes a round. When usage is unknown,
  Mundane keeps the token reservation for a possibly sent request.
  Automatic history compaction and mandatory rate-limit waits can
  delay application. Stop cancels the turn.
- **During tools**, a direction waits for the entire batch, including
  any approved edits. The next model request includes it without
  discarding a round. A direction cannot undo an edit or grant permission.
  Resolve pending approval separately. Stop if the work must end.
- **During the reserved final request**, only queueing is available.
  Steering the preceding round can still change the answer but cannot
  add more tools. With `max_rounds = 1` there is no steering window.

The [agent loop](../mundane/agent.py) keeps a result beside every
completed call and retains Responses replay data in its original order.
After a batch or interrupted decision the [turn owner](../mundane/chat.py)
appends a timestamped user direction. It leaves earlier evidence, the
original question and its images intact. The model can still miss an
instruction. Review any proposed changes before accepting them.

Directions share their original turn number in [history](../mundane/history.py).
[Compaction](../mundane/context.py) keeps the request, its directions
and the most recent complete tool batch together. The combined prompt
remains available for retry and pending autosave. Existing sessions
remain readable. Older Mundane versions can reject new snapshots
containing directions.

## When a follow-up starts

The [browser input controller](../mundane/browser/inputs.py) reserves the
slot in memory. A submitted question waits outside the model context,
search history, export and saved session until its own turn starts.
The controller checks the live chat, conversation and job. Steering also
requires the exact round and stage. Progress updates do not change these IDs.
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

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
and [terminal guide](interactive.md#interactive-layout) for the controls.
Both actions work with streaming on or off. Wait until the chat is idle
to add images. Once a message is pending, you can submit another only
after Mundane uses or removes it.

## Live output

Watch tool activity and file outcomes to decide whether to intervene.
With [streaming enabled](configuration.md#streaming-in-interactive-chat)
you may also see a temporary draft or public summary. A model can call
a tool without writing any public text. **Thinking** is a status.

A draft can change or disappear when a tool starts, you steer or stop,
the stream fails or the answer arrives. Only the finished answer becomes
a reply. The model retains completed tool results within the turn and
[optional history](configuration.md#interactive-history) can record them.

## When the direction takes effect

- **During a model request or translation**, steering interrupts that
  request. Mundane discards the unused reply and any proposed calls.
  Earlier results, completed edits, the original question and its images
  stay in place. The interrupted attempt uses a round. The provider may
  keep working. Mundane keeps the token reservation if the request may
  have reached the provider and usage is unknown. Automatic compaction
  or a rate-limit wait can delay the next request.
- **When the lead delegates to agents**, steering interrupts the current
  assignment and skips waiting agents. Finished reports can still be
  used by the lead. During a direct assignment you can queue a separate
  question for the lead. To change the assignment, stop and edit the brief.
- **During ordinary tools**, choose **Steer after tools** in the browser or use
  `/steer TEXT` when the CLI shows `after tools`. The whole batch finishes
  first, including approved edits. The next request includes your direction
  without spending an extra round. Steering cannot approve or undo edits.
  Stop the turn if work must end.
- **Before a round opens, during approval and during the reserved final
  request**, steering is unavailable. Decide on an edit at its approval
  prompt. Steering the preceding round can still change the answer but
  cannot add more tools. With `max_rounds = 1` there is no steering window.

Applied directions appear in order with their original question and share
its turn number. [Automatic compaction](interactive.md#compaction) keeps
the current request, its directions and the latest complete tool batch
together. A retry can use the combined question. Older Mundane versions
can reject saved sessions containing directions.

## When a follow-up starts

A queued question waits until the answer and any required autosave
succeed. It stays outside the conversation, search, export and saved
session until its own turn starts. In the browser it joins the end of
the [workspace queue](concurrent-chats.md). Pending input is shared
across tabs viewing this chat. Closing a tab can leave work running.
Exiting the process discards pending input.

A stop, failure, uncertain SSH write or failed autosave holds the message
for review. The browser also holds it if refreshing the session list
fails. Check the last turn before continuing.

- If autosave failed, save first. If an SSH write is uncertain, remove
  the message and verify the file with `read_file`.
- Send or remove a held question using the controls above. An unapplied
  direction never starts a new turn. Copy it before removing it if you
  want to reuse it. The preview can hide credentials.
- Resolve held input before changing sessions or models.

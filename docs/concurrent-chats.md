# Running more than one browser chat

**Recommendation.** Start with a list of open conversations and a queue.
Give each conversation its own draft, model choices, tools, transcript and
Stop button. Let someone submit a question in B while A works and see
whether B is queued or running. Then allow two read-only jobs to overlap
when the provider can serve them. These are proposals. The current browser
still has one active conversation per launch.

## Options today

Opening the same link twice shares one conversation. Each tab has its own
draft and file view, but a change of conversation affects both tabs.
[The HTTP server](../mundane/browser/server.py) has one chat controller,
and [the controller](../mundane/browser/operations.py) reserves the active
job under a lock. A competing submission gets HTTP 409. Review file
previews can overlap a running review because they use a separate,
bounded, read-only path pinned to commits.

To work independently today, launch the browser twice in separate
terminals, for example with `python -m mundane.browser --no-open` in each.
Use the two different private links and different saved conversations.
Prefer read-only access on a shared tree. For edits, use separate working
trees and check that the configured directory grants point at the intended
one. Separate launches have separate rate limits. They can collectively
exceed a provider quota, and the provider may still queue requests.

### What we tested

In one Windows Python process we started two loopback servers, each
with its own chat controller, client and scripted HTTP provider. Both
used the same disposable read-only workspace and session store with
history enabled. We held replies at the provider with threading events.

- B finished a second turn while A was blocked. With both providers
  blocked, cancelling A left B running. B finished when released.
- The next model requests and searchable histories stayed separate.
  Trying either launch token on the other server returned HTTP 403.
- B could see A's save but could not load it while A held the lock.
  Starting a new chat in A released the lock and B could then load it.

This tests controller isolation. It leaves single-server routing,
simultaneous writes, remote recovery and real provider throughput open.

## Design and cost

| Step | What it enables | Main work |
| --- | --- | --- |
| 1. Separate open chats | Switch while an answer is pending. Read results later. | Medium. Route requests by chat and keep drafts, paging, approvals and progress distinct. |
| 2. Queue submissions | Ask in B immediately while A runs. B starts when A finishes or stops. | Medium. Reuse the main execution thread. Add fairness, queued cancellation, visible wait state and shutdown cleanup. |
| 3. Overlap reads | B can finish before A. | Higher. Add bounded workers, independent clients and safe shared quota accounting. Start with local, read-only work. |
| 4. Allow edits during other jobs | One chat can save edits while others run. | Highest. Defer until there is a clear need and a policy for stale reads, exclusive writes and remote recovery. |

For planning, allow roughly one to two engineer-weeks for a two-chat
prototype through step 3, including the browser and shutdown tests.
Assume one user, local reads, exclusive main-thread writes and serialized
requests when a token limit applies. Re-estimate after the routing tests.

### Keep each conversation independent

- Assign an opaque live chat ID at creation, even before the first save.
  Keep it separate from the saved session ID and the existing conversation
  revision. Scope every state poll, page fetch, export, action, approval
  and cancellation to that ID. Reject unknown IDs and stale revisions.
  Keep the launch token check. Chat IDs do not grant access.
- Keep the selected chat local to each tab. Bind draft text, attachments,
  page position and pending requests to their originating chat. Ignore
  old replies after navigation. A small workspace poll can return names,
  unread flags and job states without downloading every transcript.
- Give each chat its own [session](../mundane/sessions.py), context,
  history search, tools, client, translator, diagnostics, cancellation
  event and approval IDs. Keep one job per chat. If a saved session is
  already open, focus its owner. Preserve the existing on-disk lock for
  other processes. Release it on close, including shutdown.
- Seed each controller's redaction list before listing sessions or
  accepting jobs. Include all launch credentials, even migration and
  reviewer keys unused by a read-only chat. Keep this independent of
  granting migration or service access.
- Cap open conversations. Confirm before closing an unsaved chat.
  Refresh the other pickers after a save, rename or deletion. On exit,
  stop admissions, cancel and wake waiting jobs, join workers, then
  release sessions and close remote connections.
- Show pending approvals on the owning chat only. A badge can take the
  user back to that chat. Polling the workspace list must not keep an
  abandoned approval alive. Reject late replies, even if two controllers
  have the same numeric job ID. Never grant a queued job new permissions
  because someone switched screens or changed settings.

### Bound execution

Begin with one scheduler and one pending turn per chat. Reject excess
submissions with a visible reason. Queue in arrival order and allow Stop
before dispatch. A queued edit can be stale by the time it starts. Recheck
the file and show the current proposal before saving. Keep review and
migration workspace operations exclusive in the first version. Have
both pin the primary chat's model selections at submission while
preserving their own tool grants and any `[port.review_model]` override.

For parallel reads, cap running chats at two initially. Construct the
second controller with write grants removed before registering tools.
Update the [browser specification](SPEC.md) to allow a turn per chat.
Queue local file tools on the main thread, with the owning chat's
feedback and stop event. Never hold the registry lock while waiting.
Recheck cancellation before dispatch. Give a write-capable turn
exclusive access for its entire run, even while awaiting approval.
Give each chat fresh service tools because their callbacks refer to the
owning chat. Use
[interaction.using](../mundane/interaction.py) inside each worker to route
progress and cancellation. Keep independent service and SSH clients or
serialize access to each channel. Treat a disconnected remote write as
uncertain across the workspace. A chat must not bypass that warning by
opening a different worker. Keep writes and migration commands exclusive.
[Local saves](../mundane/tools/edits.py) temporarily install a SIGINT
handler. [Python requires the main thread for that operation](https://docs.python.org/3/library/signal.html#signals-and-threads).

There is also a concrete accounting problem. The current
[token budget](../mundane/tokens.py) assumes one outstanding request.
In a local interleaving test, two reservations of 117 and 317 tokens
settled with actual usage of 110 and 340. The ledger ended at 117 and
340 because both settlements updated the last entry. A lock around
individual methods would still give this result. Use per-attempt
reservation IDs, reserve output capacity too, and settle or release by
ID across primary and translator requests. Keep waits cancellable and
outside the lock. Give all clients one launch-wide budget for the
configured limit. Until per-attempt accounting exists, serialize the
entire request from reservation through settlement against this shared
budget. Separate ledgers would each allow spending the full limit.

## Criteria for a prototype

1. Hold A at the provider, submit B, switch back and forth and reload.
   B runs next in queue mode and can finish first in parallel mode.
   Confirm separate drafts, paged exports, model settings and histories.
2. Queue two jobs with matching local job numbers. Stop B, then send a
   stale approval for A. Neither action may affect the other chat.
3. Attempt to load the same save twice. Close and reopen it. Check
   pending prompts, completed autosaves, locks and cleanup on Ctrl+C.
4. Exercise out-of-order success, retry, token throttling and disconnects
   with the primary and translator sharing a budget. Check that a failed
   job releases its worker without losing charges for sent requests.
5. Compare time to first completed answer, total elapsed time and peak
   memory for one and two concurrent requests on the intended provider.
   Keep queue mode available when parallel inference hurts latency.
6. Use dummy migration and reviewer keys in a saved name and a message.
   Check that both chats mask them in the first picker, later polls,
   transcripts, exports, logs and saved history, including a read-only
   chat with no migration host.

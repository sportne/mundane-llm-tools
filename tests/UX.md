# Trying the CLI without a model

Start with the [scripted sessions](../examples/fake-provider/README.md)
for interactive edits, delegation and review. Restart the provider for
each replay to reset both the workspace and the scripted responses.

## Cancelling a turn

Use the [slow edit](../examples/fake-provider/README.md#cancel-a-slow-edit).
Add `--record requests.jsonl` to the provider command. The second request
records the question you cancel. The third request should include the
first exchange and the follow-up question, with no trace of the cancelled
turn in its conversation. Check that `stock.py` is unchanged.

Repeat cancellation during the [rate-limit wait](../examples/fake-provider/README.md#retry-a-rate-limit).
Use `--record retry.trace.jsonl` for this run. Confirm the prompt returns
without another request in the log.

## Custom sessions

Pass `--script PATH` to `python tests/fake_provider.py`. Use the
[retry script](../examples/fake-provider/retry.json) as a template.
The JSON array supplies model replies in request order.

Each completion attempt consumes a step, including retries. `--context-limit N`
rejects requests above N messages without advancing the script. An exhausted
script returns HTTP 409. Use `text` for a fixed reply, `message` for a raw
assistant message, `drop` for a lost connection or `malformed` for invalid
JSON. Delays are in seconds and usage is the total token count.
For two models, pass `--delegated` and script both models in request order.
See [the CLI tests](test_cli.py) for examples.

`--record PATH` creates a new JSONL file with request bodies. It omits
HTTP headers, but prompts and file contents can be sensitive. Use disposable
data and keep the recording out of Git. It survives provider shutdown.

## Fixed layout

Try these checks in an 80 × 24 interactive terminal.
Start the [edit replay](../examples/fake-provider/README.md#investigate-and-approve-an-edit)
with a longer delay so you have time to type.

```sh
python tests/fake_provider.py --delay 5
```

1. Run the printed chat command and ask the first question. Watch for
   `stock.py` during the read. At `Ready`, check that the last tool
   clears from the banner.
2. Ask for the fix. While the prompt says `Enter queues`, type `yes` and
   press Enter. Check that it appears as a queued question. The diff
   must still require a fresh approval. Press Enter there to decline.
3. After the refusal, the queued `yes` starts the next turn and consumes
   the script's second edit proposal. Decline it too. Check that
   `stock.py` is unchanged. Ask to see the file to finish the replay.
4. Restart the provider. Repeat the first two steps, but this time use
   `/unqueue` while the message is pending. After declining the first
   edit, expect the idle prompt. Ask the third question yourself,
   approve the new proposal and ask to see the file. Check for `>=`.

On another fresh run, redirect only stdout or add `--no-fixed`. This
selects line-by-line input. Type `yes` during the same wait. The approval
prompt should discard unread keystrokes and wait for a fresh reply.
Declining should return to the prompt without a queued turn.

## Commands and session picker

Start the [session replay](../examples/fake-provider/README.md#save-and-restore).
For the fixed layout, try these keyboard checks.

1. Type `/` and move down to `/models`. Check that the counter follows
   the selection. Move up, then press Esc to cancel.
2. Ask **Why does exact stock fail?** Type `/s`, Tab and Enter.
3. Ask **How would you fix it?** Continue without saving again.
4. Type `/cl`, Tab and Enter. Check that the confirmation mentions saved
   sessions and scrollback. The meter should return to its starting value.
5. Type `/l` and Tab. Filter with `stock-` and check for one kept session
   with two turns. Press Tab to complete the name and Enter to load it.
6. Ask **What was the problem?** Check that the file read is not repeated.
7. Type `/c`, Down, Tab and Enter to compact. Compare the reported estimate
   with `/context`, then exit with `/exit`.

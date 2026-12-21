# Trying the CLI without a model

Start with the [scripted sessions](../examples/fake-provider/README.md)
for interactive edits, delegation and review. The following notes explain
the test harness and record earlier Windows observations for comparison.

## Cancelling a turn

Use the [slow edit](../examples/fake-provider/README.md#cancel-a-slow-edit).
Add `--record requests.jsonl` to the provider command. Check that the
third request includes the first exchange and the follow-up question.
The cancelled request must be absent and `stock.py` unchanged.

On Windows, the prompt returned within half a second during the 60-second
delay. We also cancelled a 429 backoff, a shared token wait, `/compact`
and a line-by-line `/save`. A separate replay allowed a delayed edit
response to arrive after cancellation with automatic writes enabled.
The file stayed unchanged and the next turns succeeded.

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

## Windows baseline

We ran the real CLI in an interactive pseudoterminal on Windows with Python
3.12.10. A second pass captured the live 80 × 24 console cells and cursor
throughout chat, two-model chat and review. The images preserved wrapping
and scrolling. Font and window styling depend on the terminal. The provider
scripted the diagnosis and review report. Echo steps exposed raw tool results
for inspection.

- **Readability** suffered when progress and answers ran together. One
  two-model read took five progress lines before a two-line answer. The
  review finding started directly below the final wait message. By the
  second approval prompt, both diffs filled most of the screen and the
  original diagnosis had scrolled away. Try separating answers from
  activity and keeping only the current wait visible in interactive use.

- **Cancellation** originally waited for the delayed reply. The
  [cancellation replay](#cancelling-a-turn) covers the fix.
- **Approvals** left the file unchanged on refusal and saved the approved
  edit. Every CRLF line in the preview displayed a literal `\r`, including
  unchanged context. A single line-ending notice would be easier to read
  when all lines retain CRLF.
- **Progress** explained the HTTP 429 and two-second wait. `Running read_file...`
  gave no path. For a missing file, the tool returned
  `Expected a regular text file up to 4 MB.` without saying it was missing.
  The missing-config error also omitted the path it tried.
- **Review** read the committed comparison even with the opposite edit in
  the working copy. The request log confirmed which line the model received.
  The subprocess test also checks that only the report reaches stdout.

## After the terminal changes

We repeated the same questions and provider scripts in an 80 × 24 console.
The comparison used 12 pairs of screen captures and timed video replays
rendered from the live console cells. The capture and encoding utilities
are separate from the CLI and its tests.

- **Chat** retained the HTTP 429 notice and named `stock.py` on each read
  and edit. The spinner advanced on one row throughout the retry delay.
  It cleared before the approval prompt. The diff showed CRLF once and
  the readback reflected only the approved change.
- **Two models** left one tool line above the answer. Four temporary
  model and translation waits cleared as each request finished.
- **Review** named the file in both Git calls. Blank lines separated the
  report from activity above it and the completion notice below it.
- **Scrolling** moved older output beyond the 24 visible rows during the
  second approval. The prompt followed the output and reached the bottom
  once the screen filled. The terminal controls scrollback history.
  The recording did not test scrolling back manually.

### Fixed layout

Run the printed chat command in a fresh workspace. Repeat with `--no-fixed`
to compare the line-by-line layout. At 80 × 24, the recorded prompts
started on row 24 with status on row 23. Row 1 showed the command and latest tool. The
two-model run showed both request types in the same status row. Review
displayed its read-only state instead of a prompt.

We replayed all three sessions and compared the video with the preceding
line-oriented version. Independent reviews prompted a distinct paused
state, an exit hint only on the first turn, and the filename in the
approval prompt when it fits. The banner retains the latest tool at Ready.

To check pending input, delay an edit by two seconds. Enter `yes` during
the wait. Verify the preview still waits for approval, decline it and
check the file. Repeat with only stdout redirected. Both checks passed in
the Windows pseudoterminal. The redirected run uses the regular layout.

The fixed layout uses single-line editing with a command picker in chat.
The input row is inactive while waiting. The terminal may retain repeated
banners in history. A resize stops animation for that wait. The next
prompt or wait redraws the layout. Manual scrollback and other operating
systems were not verified by the Windows replay.

## Commands and session picker

Start the [session replay](../examples/fake-provider/README.md#save-and-restore).
For the fixed layout, try these keyboard checks.

1. Type `/` and move down five times. Check that `/models` is selected and
   the counter reads `6/12`. Move up, then press Esc to cancel.
2. Ask **Why does exact stock fail?** Type `/s`, Tab and Enter.
3. Ask **How would you fix it?** Save again. Check that the name stays the same.
4. Type `/cl`, Tab and Enter. Check that the confirmation mentions saved
   sessions and scrollback. The meter should return to its starting value.
5. Type `/l` and Tab. Filter with `stock-` and check for one kept session
   with two turns. Press Tab to complete the name and Enter to load it.
6. Ask **What was the problem?** Check that the file read is not repeated.
7. Type `/c`, Down, Tab and Enter to compact. Compare the reported estimate
   with `/context`, then exit with `/exit`.

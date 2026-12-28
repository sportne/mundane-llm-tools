# Try the CLI without a model

Run the commands below from the Mundane checkout in terminal A. Start
one script at a time. Leave it running and open terminal B in the same
checkout. Stop it with Ctrl+C in A to remove its temporary workspace
under `.scratch/`. An explicit `--record` file outside it is kept.
Restart for a fresh sequence. No model, credentials or installation needed.

For **chat**, copy the full printed `python -m mundane chat ...` command
into B. It selects a temporary config and workspace, ignoring home and
local defaults. The config grants reads and writes only inside that
workspace, including `stock.py`. The default approval policy requires a
terminal and a separate `yes` for each edit. The tools cannot edit
anything outside the disposable workspace.

## Investigate and approve an edit

```sh
python tests/fake_provider.py
```

Try `/models` to see `reason`. Then enter these questions in order. The
server follows a fixed script regardless of wording. The CLI performs the
actual file operations.

| Turn | Enter in B | Expected result |
| --- | --- | --- |
| 1 | Why does an order for the last 5 units fail? | `read_file` runs. The comparison uses `>`. |
| 2 | Please fix that comparison. | Inspect the proposed diff. Enter `no` at the prompt. The file stays unchanged. |
| 3 | Actually go ahead and fix it now. | Enter `yes` at the new prompt. The edit is saved. |
| 4 | Show me the updated file. | The numbered read shows `return available >= requested`. |

Enter `/exit`. Each example consumes exactly the scripted responses.
Extra model requests, including `/save`, can exhaust the script and return
HTTP 409. For a persistent project see [interactive chat](../interactive-chat/README.md).

## Save and restore

```sh
python tests/fake_provider.py --script examples/fake-provider/sessions.json --delay 0.55
```

Launch the printed command in B. Keep the server running while you
try these steps. The session files are plaintext under the temporary
workspace's `.mundane-llm-tools/sessions/` and disappear when the server stops.

1. Ask “Why does exact stock fail?” Enter `/save`. Expect a name beginning
   with `stock-review-`.
2. Ask “How would you fix it?” Enter `/save` again. Expect the same
   name and no second naming request.
3. Enter `/clearctx`. Use `/load` to select the **stock-review** conversation.
   In line mode, paste the full `/load` command from the list.
4. Ask “What was the problem?” The comparison should come back without
   another file read. Try `/compact`, `/context` and `/exit`.

## Two-model handoff

```sh
python tests/fake_provider.py --delegated --script examples/fake-provider/delegated.json
```

Run the new printed chat command. Ask “Why does exact stock fail?” Expect
a file read and “stock.py:2 excludes exact matches.” The four steps are
the primary request, translated tool call, primary answer and translator
confirmation. Inspect [the sequence](delegated.json).

## Retry a rate limit

```sh
python tests/fake_provider.py --script examples/fake-provider/retry.json
```

Ask “Read stock.py.” Expect an HTTP 429 retry notice, a two-second wait,
one file read and the numbered source after a short delay.

## Cancel a slow edit

```sh
python tests/fake_provider.py --script examples/fake-provider/cancellation.json
```

Ask “Remember PINE-47” and wait for the reply. Ask “Fix stock.py.”
Press Ctrl+C in B during the wait. Expect `Cancelled. Back to chat.`
Ask “What code?” Expect “PINE-47 is still here.” The cancelled edit never
reaches approval. Check the file in the temporary workspace before stopping A.

## Port a file and resume

Try a migration without a model, Java or a build system. In terminal A run

```sh
python tests/fake_provider.py --script examples/fake-provider/port.json
```

Keep A running. Ignore its chat command. In **both** commands below,
replace `URL` with the printed loopback endpoint including `/v1`.

Create a fresh `stock-demo` directory **beside** the Mundane checkout.
Copy [the port config](../port/config.toml) to `stock-demo/port.toml`.
Create an empty `stock-demo/replacement/` directory and put the following
in `stock-demo/legacy/stock.py`.

```python
def can_fulfill(available, requested):
    return available > requested
```

In terminal B, from the Mundane checkout, plan the change.

```sh
python -m mundane port --workspace ../stock-demo --config ../stock-demo/port.toml --base-url URL --source legacy --target replacement --name stock --dry-run
```

1. Enter `Port stock to Java` and choose `none` for tests.
2. Check for `legacy/stock.py -> replacement/Stock.java`. Enter `save`.
   The replacement directory should still be empty.
3. Resume the saved plan in the same terminal.

```sh
python -m mundane port --workspace ../stock-demo --config ../stock-demo/port.toml --base-url URL --resume stock
```

Enter `approve`, `guided` and `file` at the respective prompts. Inspect
the diff before typing `yes`. The Java method should keep the original
`>` comparison, so five available and five requested still returns false.
This exercise preserves the original behavior, including its bug.

Enter `yes` to continue to final review. Expect `1/1 components complete`
and `Integration review: complete`. Open the printed `report.md` path.
The [script](port.json) supplies the reviews. No build or tests ran.
Stopping A leaves your `stock-demo` files and migration record intact.

## Review a real diff

Use a checkout with at least two commits. Start the scripted server in A.

```sh
python tests/fake_provider.py --script examples/fake-provider/review.json
```

In B use the printed **endpoint** in place of `URL` below, including
`/v1`. Ignore the printed chat command for this example.

**PowerShell**

```powershell
$base = git rev-parse HEAD~1
python -m mundane review $base HEAD --config config.example.toml --base-url URL
```

**Bash**

```bash
base=$(git rev-parse HEAD~1)
python -m mundane review "$base" HEAD --config config.example.toml --base-url URL
```

Only `config.example.toml` loads. The checkout is the workspace and read
root. The model endpoint is the loopback server. Review has no edit tools.
The script requests `git_diff` and echoes the first page of the actual
committed patch. This demonstrates exactly what the model receives.
A [live review](../code-review/README.md) can assess the change.

See [provider options and terminal observations](../../tests/UX.md) for
custom scripts and recording requests.

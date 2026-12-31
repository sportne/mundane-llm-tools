# Troubleshooting

| Symptom | Check |
| --- | --- |
| `No module named mundane` | Run from the checkout or [set PYTHONPATH](../examples/README.md#run-from-another-directory) to the directory containing `mundane/`. |
| No config found | Check the home and launch directories or pass `--config FILE`. Changing `--workspace` does not change discovery. |
| Directory access denied | Check that the path is inside both the workspace and a [grant](configuration.md#workspace-and-directory-permissions). A custom config can change where relative grants start. |
| No edit tools | Check `/tools`, writable roots and approval. With `always`, stdin and stderr must be terminals. |
| No changes in the permitted scope | Check both revisions and readable roots. Review ignores uncommitted changes. |
| SSH connection timed out | Check that the host is reachable with your OpenSSH settings. For slow connections check `model.connect_timeout_seconds`. |
| SSH worker reply timed out | A worker exchange exceeded `model.timeout_seconds`. Check the remote operation and network latency. |
| SSH connection lost | Chat and review retry interrupted reads up to `model.retries` times. For port, [verify the operation before resuming](configuration.md#ssh-connection-recovery). |
| Port exited with work outstanding | Check the printed report for blocked components and pending integration review. Use the same workspace and config with [`--resume NAME`](../examples/port/README.md#approve-a-component). |
| Write outcome unknown | Read the same path before editing again. The remote edit may have succeeded. Mundane never retries it automatically. |

## Activity and traces

On a terminal, an animated line shows the current wait. Tool names,
target paths and retry notices stay in the terminal history. Scroll back
using your terminal's controls. Redirected stderr gets plain activity lines.
Redirect stdout to save just the answers or review report.

For [SSH workspaces](configuration.md#ssh-workspaces), the spinner stops
while you review the diff. After approval, `Saving remote file` means the
CLI is waiting for the worker to confirm the write.

Use `--verbose` for timings and prompt cache usage. For example,
`cached 75/100 input tokens (75.0%)` means the provider reused 75 input
tokens on that request. If the provider omits counts, the line shows no
cache percentage and the response trace has `"cache": null`.

Use `python -m mundane.browser --verbose` for browser timing summaries
on stderr. A `queue` line measures the wait before work starts. The
`action` time includes model requests, retries, tools and any wait for
your approval. Independent evidence reads have their own action timing.
Browser logs use model roles to keep typed IDs out of these lines. The
terminal CLI also reports totals for each chat turn and review.

For local chat, review or Merge, add `--trace src/session.jsonl` to create a new
trace under a writable directory.
Each event includes the turn and round. Model events identify the role.
Relative trace paths start at the workspace root. **Traces can contain
source code, prompts, and sensitive tool results.** A path requested by
the model can appear in progress output and traces even if access is
denied. Keep traces out of Git.
They cannot be used to resume a session.

## Slow or interrupted connections

For a slow model, try `--connect-timeout-seconds 10 --timeout-seconds 300`.
By default Mundane allows 10 seconds for connection setup and 180 seconds
of socket inactivity once connected. A response that keeps arriving can
take longer. Set `connect_timeout_seconds` and `timeout_seconds` separately
in `[model]` and `[translator]`. CLI overrides apply to the primary model.
Service tools use 10 seconds for connection setup and 30 seconds thereafter.

Mundane retries transient failures twice, with increasing randomized delays.
It reports the reason and wait on stderr. A model may charge for a request
even if its response was lost. Use `--retries 0` to disable primary model
retries and `retries = 0` in `[translator]` to disable translator retries.
Use `--max-rounds` to change the default 20 model rounds per turn.

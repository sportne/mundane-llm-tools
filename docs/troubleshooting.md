# Troubleshooting

## Setup checks

Run the narrowest check that covers the problem. Use the same launch
directory and `--config FILE` as your chat. If you omit that flag, Mundane
uses the [home and project settings](configuration.md#local-overrides).

| Command | What it checks |
| --- | --- |
| `python -m mundane doctor` | Requests a diagnostic tool call from the configured model, including its translator if enabled. |
| `python -m mundane doctor --worker` | Starts the configured worker, reports Python, file grants and approval policies, and checks checkout access when Git status is enabled. |
| `python -m mundane doctor --service jira` | Makes a read-only request to one configured service. Substitute `gitlab`, `bitbucket`, `confluence` or `sonarqube` as needed. |
| `python -m mundane doctor --services` | Checks each configured service. The browser offers the same probes under **Tools** → **Check**. |
| `python -m mundane doctor --all` | Checks [browser switches](configuration.md#browser-workflows), agent and history settings, the workspace, configured services and the model. Checks SSH automatically. Use `--worker` separately for a command launcher. |

Choose one check per command. You cannot combine `--all` and `--worker`.
With a command launcher, `--all` reports a failed workspace check rather
than starting the process implicitly. Other configured checks still run.
The model probe may incur charges. Separate
worker and service checks need no model. Workspace checks accept
`--workspace PATH`, read the configured grants and inspect available
tools without trying an edit. A connected workspace and a ready model do
not imply file access. Check the effective read and write roots separately.
A grant that misses the workspace names the setting, resolved directory and
active workspace; it does not widen the grant. An intentionally empty grant
still allows model-only chat. If only some grants apply, their tools remain
available for those paths. Use `/tools` or the browser **Tools** panel to
see unavailable tools and why. A write grant alone cannot guarantee that
the operating system will allow a particular change. A reachable service
may allow anonymous requests. For example, a public Bitbucket project
listing cannot verify a token.

Service checks use the same timeouts and retries as chat service requests.
They allow 10 seconds to connect, 30 seconds of response inactivity and
up to two retries for transient failures. Model flags do not change these
limits.

Checks continue after individual failures. A failed check returns exit
code 1. A configuration that cannot be read or might forward inherited
credentials to a new endpoint can stop checks before any connection.
Startup warnings are advisory. They do not change permissions or switch
workspaces. Review output before sharing it. It may identify the SSH
host, workspace or configuration paths.

## Common problems

| Symptom | Check |
| --- | --- |
| `No module named mundane` | Run from the checkout or [set PYTHONPATH](../examples/README.md#run-from-another-directory) to the directory containing `mundane/`. |
| No config found | Check the home and launch directories or pass `--config FILE`. Changing `--workspace` does not change discovery. |
| Invalid TOML | Inspect the indicated file, line and preceding lines for missing quotes, duplicate keys and misplaced table headers. Save as UTF-8. |
| Local workspace warning | Add `--worker` to your usual command to use the remote workspace. If you meant to work locally, verify the local grants before editing. |
| Cannot start command worker | Run `doctor --worker --config FILE` with the same workspace. Check the launcher exit code, executable, guest Python and temporary storage. For the [Docker example](../examples/docker-worker/README.md#build-an-image), run the image check first, then verify the mount path and permissions. |
| Directory access denied | Check that the path is inside both the workspace and a [grant](configuration.md#workspace-and-directory-permissions). A custom config can change where relative grants start. |
| Git rejects checkout ownership | Match the worker’s user ID to the owner of the mounted project. See the [Docker example](../examples/docker-worker/README.md). |
| Previous worker may still be writing | Wait for the save to finish before asking Chat to read the file again. If the reply was lost and cleanup is unconfirmed, check that the old worker has stopped, restart Mundane and inspect the file before editing. |
| No edit tools | Check `/tools` or the browser’s **Tools** panel, writable roots and approval. In CLI chat with `always`, stdin and stderr must be terminals. Additional browser chats under `--parallel-chats` are read-only. |
| Git reports an unknown `--attr-source` option | Upgrade Git on the workspace host for commit review. The SSH setup check reports Git tool availability without testing this option. See the [remote version check](../examples/ssh-workspace/README.md#check-ssh-access). |
| No changes in the permitted scope | Check both revisions and readable roots. Review ignores uncommitted changes. |
| SSH connection timed out | Check that the host is reachable with your OpenSSH settings. For slow connections check `model.connect_timeout_seconds`. |
| SSH host key verification failed | Confirm the server fingerprint with its administrator before trusting the host. Investigate unexpected key changes. |
| SSH authentication denied | Use the same SSH alias and account as Mundane. Check the selected key, agent and any required SSH certificate. [Test noninteractive access](../examples/ssh-workspace/README.md#check-ssh-access). |
| SSH worker cannot find Python or requires a newer version | Set `worker.python` to `python3`, `python` or `py -3`. Verify that command runs Python 3.11 or newer on the remote host. |
| Invalid SSH worker reply at startup | Check whether a remote shell startup script prints a greeting. Keep standard output clear for noninteractive SSH commands. |
| Missing model key | Check that `api_key_env` names a populated environment variable in the process launching Mundane. Keep the key itself out of TOML. |
| Service disabled | Set `token_env` to the environment variable name. Check that it is populated in the process launching Mundane, then restart. |
| HTTP 401 or 403 | Check token validity, account permissions and scopes. GitLab uses the PRIVATE-TOKEN header. Other services use Bearer authentication. Verify your server accepts that method. |
| HTTP 407 | The proxy requires authentication. Check the proxy settings and credentials available to the local process running Mundane. |
| HTTP 404, redirect or unexpected HTML | Use the service base URL including any deployment path. Omit route suffixes such as `/api/v4`. Check for an interactive login page or a proxy redirect. |
| TLS certificate verification failed | Check the hostname, certificate dates, local clock and server certificate chain. For an internal CA, verify that the Python installation running Mundane trusts the issuer. |
| SSH worker reply timed out | Check the remote operation and network latency. [Worker timeouts](configuration.md#ssh-connection-recovery) allow extra time for Merge evidence collection and approved checks. |
| SSH connection lost | Chat, review and Merge retry interrupted reads up to `model.retries` times, except a timed-out Merge collection. Verify interrupted commands before resuming. |
| Port exited with work outstanding | Check the report for blocked or unresolved components and pending integration review. Follow the [recovery steps](PORT.md#pause-repair-and-resume) for that status with the same workspace and config. |
| Write outcome unknown | The remote edit may have succeeded. In chat, use `read_file` on the same path. For Merge, reopen the plan. For Port, verify the destination and resume the migration. See [SSH recovery](configuration.md#ssh-connection-recovery). |

## Activity and traces

Fixed terminal chat shows up to three recent activity entries in a
temporary footer. Run `python -m mundane chat --no-fixed` to keep tool
names, target paths and retry notices in terminal scrollback. Redirected
stderr gets plain activity lines. Redirect stdout to save just the answers
or review report.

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

By default Mundane retries transient failures twice, with increasing
randomized delays. It reports the reason and wait on stderr. If a
[stream](configuration.md#streaming-in-interactive-chat) breaks after a
successful HTTP response begins, Mundane ends the turn without retrying.
A provider may charge for a request even if its response was lost.
Use `--retries 0` to disable primary model
retries and `retries = 0` in `[translator]` to disable translator retries.
Use `--max-rounds` to change the default 20 model rounds per turn.

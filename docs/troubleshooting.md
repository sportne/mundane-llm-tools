# Troubleshooting

## Setup checks

Run the narrowest check that covers the problem. Use the same launch
directory and `--config FILE` as your chat. If you omit that flag, Mundane
uses the [home and project settings](configuration.md#local-overrides).

| Command | What it checks |
| --- | --- |
| `python -m mundane doctor` | Requests a diagnostic tool call from the configured model, including its translator if enabled. |
| `python -m mundane doctor --ssh` | Starts the SSH worker, reports its Python version, effective grants and Git tool availability. |
| `python -m mundane doctor --service jira` | Makes a read-only request to one configured service. Substitute `gitlab`, `bitbucket`, `confluence` or `sonarqube` as needed. |
| `python -m mundane doctor --services` | Checks each configured service. The browser offers the same probes under **Tools** → **Check**. |
| `python -m mundane doctor --all` | Checks history settings, the workspace, configured services and the model. Uses SSH when `[ssh]` is present, otherwise the local workspace. |

The model probe sends a small request that may incur charges. Separate
SSH and service checks need no model. Workspace checks accept
`--workspace PATH`, read the configured grants and inspect available
tools without trying an edit. A write grant alone cannot guarantee that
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
| Local workspace warning | Add `--ssh` to your usual command to use the remote workspace. If you meant to work locally, verify the local grants before editing. |
| Directory access denied | Check that the path is inside both the workspace and a [grant](configuration.md#workspace-and-directory-permissions). A custom config can change where relative grants start. |
| No edit tools | Check `/tools`, writable roots and approval. With `always`, stdin and stderr must be terminals. |
| No changes in the permitted scope | Check both revisions and readable roots. Review ignores uncommitted changes. |
| SSH connection timed out | Check that the host is reachable with your OpenSSH settings. For slow connections check `model.connect_timeout_seconds`. |
| SSH host key verification failed | Confirm the server fingerprint with its administrator before trusting the host. Investigate unexpected key changes. |
| SSH authentication denied | Use the same SSH alias and account as Mundane. Check the selected key, agent and any required SSH certificate. [Test noninteractive access](../examples/ssh-workspace/README.md#check-ssh-access). |
| SSH worker cannot find Python | Set `ssh.python` to `python3`, `python` or `py -3`. Verify that command runs Python 3.11 or newer on the remote host. |
| Invalid SSH worker reply at startup | Check whether a remote shell startup script prints a greeting. Keep standard output clear for noninteractive SSH commands. |
| Missing model key | Check that `api_key_env` names a populated environment variable in the process launching Mundane. Keep the key itself out of TOML. |
| Service disabled | Set `token_env` to the environment variable name. Check that it is populated in the process launching Mundane, then restart. |
| HTTP 401 or 403 | Check token validity, account permissions and scopes. GitLab uses the PRIVATE-TOKEN header. Other services use Bearer authentication. Verify your server accepts that method. |
| HTTP 407 | The proxy requires authentication. Check the proxy settings and credentials available to the local process running Mundane. |
| HTTP 404, redirect or unexpected HTML | Use the service base URL including any deployment path. Omit route suffixes such as `/api/v4`. Check for an interactive login page or a proxy redirect. |
| TLS certificate verification failed | Check the hostname, certificate dates, local clock and server certificate chain. For an internal CA, verify that the Python installation running Mundane trusts the issuer. |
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

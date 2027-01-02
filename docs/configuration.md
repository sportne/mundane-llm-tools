# Configuration

Use an OpenAI-compatible Chat Completions or Responses endpoint. Use repositories with
trusted Git metadata and local helpers. Mundane resolves Git from
absolute PATH entries outside configured writable directories. Windows
requires `git.exe`.

Copy the [annotated TOML example](../config.example.toml)
or start with the shorter example below. Save it as `~/.mundane/config.toml`.
Change the model name and paths to match your machine. The directories
must exist.

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "gemma4:26b"
context_window = 32768
compaction_buffer_percent = 15
max_output_tokens = 0
max_rounds = 20
tokens_per_minute = 0
connect_timeout_seconds = 10
timeout_seconds = 180

[access]
readable_dirs = ["C:/Projects/example"]
writable_dirs = ["C:/Projects/example/src"]
write_approval = "always"
```

## Model API

Keep the version prefix (typically `/v1`) in `base_url`. The default
`api = "chat"` uses `/chat/completions`. Set `api = "responses"` in
`[model]` to use `/responses` with native tool calling and no `[translator]`.
Mundane sends Responses requests with `store = false`. With
`reasoning_effort` set, it requests encrypted reasoning and replays it
between tool rounds in memory. Saved sessions and diagnostic traces
omit the reasoning payloads.

For a private Ollama server, substitute the server's private IPv4 address.
Unkeyed HTTP sends source code and prompts in clear text. Use HTTPS for
keyed endpoints and set `api_key_env = "MUNDANE_MODEL_API_KEY"` in
`[model]`. Supply the actual key in that environment variable.

`doctor` checks the configured API. Model discovery never changes it,
and `doctor --probe-all` always probes Chat Completions. For the workspace
and chat services, see [setup checks](troubleshooting.md#setup-checks).

### Streaming in interactive chat

By default Mundane waits for a complete JSON response. Both complete
and streamed model responses are limited to 32 MiB. Mundane stops
without retrying if a response exceeds the limit. To opt in to
server-sent events, add these settings to `[model]`.

```toml
stream = true
display = "live"
```

Streaming applies to native chat in the browser and fixed terminal.
Image turns, delegated decisions, context summaries and other commands
still use complete responses. Choose what to show during a stream.

| `display` | What you see |
| --- | --- |
| `"activity"` | Status and elapsed time only. |
| `"live"` (default) | A temporary preview of public assistant text. |
| `"detailed"` | The live preview plus public reasoning summaries when using `api = "responses"` directly at `https://api.openai.com`. This requests `reasoning.summary = "auto"` and requires model support. |

Previews can change or disappear, including when a model follows its
text with a tool call. They can be visible in other tabs on the same chat
and in screen recordings. With tools available, `live` and `detailed`
also invite the model to share a brief progress update with a tool call.
The provider controls what it puts in the public answer. Mundane never
uses private reasoning fields or tool arguments as preview text. It waits for
a complete result before running any tool or saving an answer.

An endpoint may reply with a complete JSON response instead. If it
explicitly rejects the streaming parameter, Mundane tries once more
without streaming. Both requests count toward the token budget.
An interrupted or malformed stream fails the turn without an automatic
replay. If the endpoint uses incompatible events, set `stream = false`.
[Steering and queueing](chat-steering.md) also work with streaming disabled.

## Local overrides

Mundane reads `~/.mundane/config.toml`, then `.mundane/config.toml` in the
directory where you started it. Either file can stand alone. Local fields
override matching home fields. Omitted fields inherit their values. Lists
replace inherited lists, so this local file makes the built-in file tools
read-only.

```toml
[access]
readable_dirs = ["."]
writable_dirs = []
```

Only launch with automatic discovery in directories you trust. Local settings
can change endpoints, credential variable names, permissions and approvals.
Use `--config FILE` to load only a trusted file. CLI model flags apply last.
Changing a keyed endpoint in a local override requires explicitly specifying
the credential variable in the same table. To switch from a keyed home
model to an unkeyed local HTTP model, use `--config FILE` with a complete
standalone configuration that omits `api_key_env`.

Leaving out a service, translator or model key locally keeps the home
setting. To run without one of them, use `--config FILE` with a standalone
config that omits it. Chat and explicit service checks (`doctor --service NAME`,
`--services` or `--all`) use the configured service credentials. Model discovery
(`doctor --list` and `doctor --probe-all`) skips the translator.

## Browser workflows

`python -m mundane.browser` requires a chat model and opens **Chat** by
default. To add workflows, update your active TOML file and restart the
browser server. The following example enables all three optional tabs.
Each workflow switch is a boolean and defaults to `false`.

```toml
[browser]
theme = "nature"
review = true  # Commit review
merge = true   # Merge and change transfer
port = true    # Migration
```

Set `theme` to `animals`, `nature`, `naval`, `tech` or `office` (the default)
to choose the starting illustrations. The palette button overrides that
choice across tabs and reloads at the same server address. If local
storage is unavailable, the choice lasts until the tab reloads. The
picker leaves your config and light or dark mode unchanged.

Use `false` to override an inherited `true`. Editing the existing file
keeps sessions, Merge plans and migration records in the same location.
Creating a new local override can change the storage directory.

The **Browser** check in [`doctor --all`](troubleshooting.md#setup-checks)
validates the switches and theme after applying project overrides. The
workspace check validates `port.baseline` even when the Migration tab is
off. Migration startup checks the reviewer model and `port.correction_retries`.

Disabled workflows have no tab and the server rejects their API requests.
It skips setup for disabled Merge and Migration workflows. Enabling a tab
leaves chat tools, directory grants, [command trust](#project-commands)
and approvals unchanged. Terminal commands work independently, including
`python -m mundane port` for [setup without a model](PORT.md#local-setup).
See the [browser walkthrough](../mundane/browser/README.md) for examples.

## Workspace and directory permissions

For local work with either default file, `.` means the **launch directory**.
Relative entries such as `src` start there too. A separate custom file
passed with `--config` keeps its paths relative to that file. Use absolute
paths to keep permissions fixed, especially if an older home config
expected relative grants to start in `~/.mundane`.

`--workspace` sets the project root for tool paths and Git operations. It
defaults to the launch directory. It does not change config discovery.
Mundane's built-in file tools can read or write contents only inside
**both** the workspace and a corresponding grant. Directory listings
can show filenames even when the contents are outside the read grant.
Editing an existing file requires read and write access. Use the exact
spelling and case of directory names in tool paths, including on Windows.

Omitting `readable_dirs` or `writable_dirs` from both files grants no
access of that kind. Set a list to `[]` locally to clear an inherited grant.
Mundane rejects unknown settings in `[access]` and only prints a misspelled
name when it closely matches a valid setting and is safe to display.

For example, launch from `C:/Projects` with `readable_dirs = ["."]`,
`writable_dirs = ["app/src"]` and `--workspace C:/Projects/app`. The model
can read `app` and write only under `app/src`. It requests `src/main.py`.
It cannot use `../other` to reach a sibling project. If you launch from
an unrelated checkout, grant the target project by absolute path.

`write_approval` controls chat edits in both native and translated mode.

| `write_approval` | Chat behavior |
| --- | --- |
| `"always"` (default) | Preview every change. Use **Approve and save** in browser chat or type `yes` in the terminal. Terminal chat omits writes if stdin or stderr is redirected. |
| `"never"` | Apply permitted edits immediately, including in piped sessions. |
| `"disabled"` | Remove both write tools, even with writable directories configured. |

[Merge](merge.md) requires approval for every save, even under `"never"`.
[Session storage](#interactive-history) is independent of edit permissions.
In local chat, review and Merge, `--trace` can still create a trace file in
a writable directory.

**Only approve trusted Port and Merge commands.** Builds, tests and other
configured commands run with your account's permissions on the workspace
host. Even a command declared `writes = false` can read or change files
outside the grants and include their contents in its output.

## Port settings

Port uses the common model and access settings. It asks for migration
write approvals independently and honors disabled writes. To configure
a reviewer, correction limit or named commands, see the
[port reference](PORT.md#optional-commands-and-baseline) and
[sample TOML](../config.example.toml). Commands are disabled by default.

## Workspace workers

Use `--worker` with chat, review, Merge, Port or the browser. Start with
`python -m mundane doctor --worker --config FILE` to inspect the worker
without contacting the model. Without the flag, normal workspace commands
continue to run locally. A failed worker launch stops the operation.

Set `[worker]` to `type = "ssh"` or `type = "command"`. Both the CLI and
browser stay local and handle models, service tools, history and approvals.
The worker receives its code over stdin and runs workspace tools on the
execution host. With `--worker` and Migration enabled, the browser starts a
separate worker for Migration. Both worker types need Python 3.11+, temporary space
outside the project and Git for Git operations. The worker resolves
`[access]` relative to its workspace. Neither transport guarantees isolation.

### Command workers

Use an explicit, trusted `--config FILE` outside the directory you share.
See the [complete Docker example](../examples/docker-worker/config.toml).

- `command` is an array of host arguments. Mundane appends the selected
  Python command and its isolated bootstrap. Keep stdin and stdout attached
  without a TTY. Reserve stdout for the protocol. No host shell interprets
  the arguments.
- `workspace` is the absolute **guest** path. The **host** directory is
  `--workspace PATH`, defaulting to the launch directory. Within arguments,
  `{workspace}` expands to that absolute host path and `{id}` to a random
  identifier unique to this launch. Each expanded argument stays one argument.
- `cleanup` optionally supplies a second host argument array for forced
  cleanup. When configured, both arrays must include `{id}`. Use it to
  target this worker alone. Report success only when the worker and its
  children have stopped or are already gone. Both commands
  run from the configuration directory. Keep their executables and scripts
  outside the project. Cleanup should tolerate an already removed resource.
- On normal close Mundane closes stdin. If the worker fails, times out or
  needs forced termination, cleanup has up to ten seconds. An application
  crash can leave a worker running. Check the destination after interruptions.
- Use the same host project, config directory, launcher, interpreter and
  guest path when resuming. A fresh launch ID does not change session identity.

## Project commands

Load a single trusted file with `--config FILE`. Commands found through
automatic configuration discovery stay disabled. Port can still start
without a baseline. A configured baseline or explicit Merge check needs
the trusted file. Define each command once. Use a lowercase letter followed
by up to 63 lowercase letters, digits, underscores or hyphens. Names in
the chat and Port tool registries and `all` are reserved.

```toml
[commands.suite]
description = "Run the compiled CTest suite and show failed tests."
argv = ["ctest", "--test-dir", "build", "--output-on-failure"]
permission = "ask"
port = "allow"
timeout_seconds = 180
output_limit = 12000
writes = false
```

Only `description` and `argv` are required. Mundane starts the executable
directly without stdin. Use an executable ending in `.exe` on Windows.
Bare names use absolute PATH entries. Relative paths such as `./gradlew`
resolve from the working directory. The last three settings show the
defaults. The foreground timeout accepts 1–86400 seconds and excludes
approval time. Combined output retains the head and tail up to
`output_limit` bytes (1–1000000). Very small limits retain just the
beginning. Mundane can omit a partial line at the start of the tail to
keep a header value from appearing without its label.

Set `permission` to `deny` (default, hidden), `ask` or `allow` (runs
without prompting). Override it with `chat`, `port` or `merge` as needed.

| Workflow | Working directory | What `ask` approves |
| --- | --- | --- |
| Chat | Active workspace | One invocation |
| [Port](PORT.md#optional-commands-and-baseline) | Migration destination | This definition on this host and destination for this migration |
| [Merge](merge.md#checks-and-limits) | Plan directory | One manually requested check |

For `allow`, the workspace must match the configured project. Locally,
put the file at the project root or use its `.mundane/config.toml`.
With `[worker]`, use `--worker` and the configured `worker.workspace`.
Command workers also need `worker.host_workspace` set to the absolute
host project directory, matching the directory mounted into the worker.
If the trusted directory is missing or differs from the active directory,
automatic commands are unavailable. Use `ask` or a separate trusted
configuration for a different project.

**Project code runs with your account's permissions on the execution
host.** Even a check can modify files outside the directory grants.
Declare intentional source rewrites with `writes = true`. This excludes
the command from Merge and Port baselines. Keep scripts and configuration
trusted. Never put secrets in arguments or descriptions. Output can reach
the model and saved history. Mundane removes configured credential
variables from local commands and worker launchers. Remote commands
inherit the worker account's own environment. Keep credentials out of
that environment and command output. Redaction cannot reliably identify
arbitrary secrets or fragments split by truncation.

A reported timeout lets later calls continue. Background processes may
outlive the timeout. Chat replaces a timed-out worker, so changes outside
persistent storage may be lost. If the reply itself is lost, inspect
the workspace and running processes before retrying.

To migrate, replace `[port.commands]` and `[worker.execution]` with
individual `[commands.NAME]` tables. Replace `port.execution_approval`
with per-command permissions and list any initial checks in `port.baseline`.

### Chat commands

Use `/tools` or the browser Tools panel to inspect and toggle commands.
In this example the model sees a tool called `suite` with its description.
It sends `{}`. Only the configured arguments can run. `ask` needs an
interactive terminal or the browser. Declining skips further requests for
that command in the same turn. In delegated mode the primary model must
explicitly request commands and the translator must preserve the tool
names, order and number of calls. Other tools use the translated arguments.

A rewriting command also requires workspace-wide write access and
`write_approval = "never"` because a process cannot preview its edits.
Command approval still applies. Additional queued local chats can use
project commands. Read-only parallel chats, review and child agents cannot.

## SSH workspaces

To migrate an existing configuration, rename `[ssh]` to `[worker]`,
add `type = "ssh"` and replace `--ssh` with `--worker`. Keep the same host
alias to preserve session compatibility. The combined `doctor --all`
check contacts a configured SSH host automatically.

Start with the [SSH walkthrough](../examples/ssh-workspace/README.md)
and [read-only TOML](../examples/ssh-workspace/config.toml). Configure
`worker.host` as a trusted host name or OpenSSH alias. Keep the user, port
and keys in OpenSSH. Set `worker.workspace` to an absolute remote path or
pass `--workspace` on the command line. The remote `worker.python` command
can be `python3` (default), `python` or `py -3`. On Windows, use `py -3`
if the Python launcher selects Python 3.11 or later. These are the only
accepted commands.

With `--worker`, the worker resolves **all** grants on the host. Relative
grants start at the remote workspace, even with `--config`. Overriding
`--workspace` moves relative grants with it. Absolute grants stay fixed.
Review inherited grants and approvals before switching hosts. Model
and service probes always run locally.

### Where SSH operations run

| Operation | Location |
| --- | --- |
| Load TOML, look up credentials and launch SSH | Local Python process |
| Send requests to models and services such as Jira | Local Python process, using the configured endpoints |
| Store sessions and search chat history | Local disk beside the active config |
| Store Merge plans, diffs and check history | Local disk beside the active config |
| Read Merge inputs, inspect Git, simulate and save approved edits | Remote worker |
| Store migration progress, report and approvals | Local disk beside the active config |
| Execute authorized chat, Port and Merge commands | Remote worker in the selected project directory |
| Resolve grants, read `AGENTS.md`, search files and run Git | Remote worker |
| Prepare the proposed text, check permissions and apply the edit | Remote worker |
| Generate and display the diff and ask for approval | Local CLI or browser |
| Resolve review commits and read committed files | Remote worker |
| Redirect the report to a file | Local shell |

The model provider receives project guidance and tool results. Resume
requires the same host name or alias, workspace and sufficient read access.
`--trace` is unavailable over SSH.

### SSH connection recovery

An initial connection failure stops the command. If Mundane detects a
closed connection between calls, it reconnects before the next request. A fresh
worker must report the same workspace, grants, tools, project commands
and pinned review commits. Mundane never switches to local execution.

- **Interrupted Merge operation.** Reopen the [plan](merge.md#use-an-ssh-workspace)
  with `merge --worker --open ID` or in the browser. Mundane checks interrupted
  saves against the destination before continuing. Check the project yourself
  before rerunning an interrupted command.
- **Interrupted port operation.** Check the destination and any running
  commands before using `port --worker --resume NAME` with the same settings.
  The migration uses its saved checkpoint to reconcile uncertain operations.
- **Interrupted chat, review or Merge read.** The CLI shows the reason and retry count. It uses
  the primary model's `retries` setting (default 2). If retries run out,
  the turn ends and interactive chat accepts another question.
- **Interrupted chat command.** Inspect the project and any running processes
  before retrying. The worker never replays the command automatically.
- **Interrupted chat write.** Mundane never replays a write. If the outcome is
  unknown, ask chat to use `read_file` on the same path. Further edits
  are blocked in that chat until the read succeeds. If the file cannot be
  read, check it yourself before starting a new chat.

The primary model's `connect_timeout_seconds` (default 10) limits SSH
connection setup. `timeout_seconds` (default 180) limits each worker
exchange, excluding time spent deciding on an edit. Merge allows at
least 300 seconds to collect evidence for a plan. A timed-out collection
ends without an automatic retry. Approved checks allow time for the
configured command timeout and its result.

Each connection gets a private temporary worker. On normal exit, the
remote launcher removes its archive and directory. A replacement worker
does not remove the old one. During a network outage the old worker can
remain until it detects the disconnect and exits. There is no separate
idle timer. A crash or forced termination can leave a `mundane-worker-`
directory in the host's temporary folder.

## Optional two-model mode

By default, the primary model calls tools directly. To start with a
text-only reasoning model, add a `[translator]` section to the same config.
The translator must support native tool calling. A separately configured
`[port.review_model]` also calls tools directly.

```toml
[translator]
base_url = "http://127.0.0.1:11434/v1"
name = "gemma4:e4b"
timeout_seconds = 300
retries = 1
```

Chat Completions users can [switch modes during chat](interactive.md#switch-tool-calling-modes).
Without a `[translator]` section, the translator uses the primary endpoint,
credentials and request settings. Choose a tool-capable ID before enabling
translation if the primary model cannot call tools.

The primary model sees the conversation and tool descriptions, acts as
the sole assistant, and receives tool results as text. Each round the
translator starts fresh with its instructions, the permitted tools, and
only the primary model's latest response. It can return one or more calls,
identify the primary model's final answer, or ask for clarification.
Mundane runs calls in order and sends the results and errors back together.
For example, reading five files in one batch takes one round.

If a delegated primary rejects the Chat Completions `stop` field, add
`local_stop_models = ["gpt-6-luna"]` under `[model]`, using your exact
model ID. For those names only, Mundane omits `stop` and cuts the completed
reply at the first protocol stop string before translation. The provider
can generate and bill tokens after that marker. An incomplete reply is
still rejected. Other models continue to receive both stop strings.

Both modes enforce the same tool schemas, file permissions and per-write
approvals. Mundane trusts the translator to interpret the primary model's
words, including ordinary prose. With `write_approval = "never"`, a
translation mistake can change a file in a writable directory without
confirmation. Keep the default `always` to review each proposed edit.

Each new chat message starts a turn. A review is a single turn. A pair
of model requests counts as one round. Clarification consumes a round.
Set `max_rounds` in `[model]` or override it with `--max-rounds 30`.
The default of 20 allows up to 19 rounds of investigation. Chat and commit
review use the last round for an answer without tools or translation.
Each port stage reserves its last round for its [submission tool](PORT.md#how-a-model-finishes-a-stage)
and keeps translation enabled when configured. A limit of 1 leaves no
round for reading files or making edits.

Configure each endpoint's `api_key_env` independently. Startup model flags
apply to the primary model. During chat, [select a model ID](interactive.md#change-models-during-a-chat)
for either role without changing its endpoint. Running two large models on one Ollama server
can add substantial latency if each request must reload a model.

## Interactive history

To let the assistant look up details from before compaction, add this
section to your trusted config. Recording is off by default.

```toml
[history]
enabled = true
retention_days = 30
```

Mundane announces recording at startup. Interactive terminal chat and
[browser chat](../mundane/browser/README.md) automatically save completed
turns and manual compactions when recording is enabled.
You can continue the conversation with `/load` or `chat --resume`.
With piped input or recording disabled, use `/save` or **Save** once to
keep a chat. Kept chats autosave new messages and manual compactions,
including after you reopen them. This leaves history logs untouched and
search disabled when recording is off. Review and doctor never record sessions.

Each conversation has a private directory under
`.mundane-llm-tools/sessions/` beside the last loaded configuration file.
A launch-directory override can put it inside your project even when
the home file enabled recording. Plaintext files may contain code,
messages, tool arguments and service responses. Mundane redacts known
credentials and creates a local `.gitignore`. Keep the directory private.
Tool write permissions are independent of session storage.

On enabled interactive startup, inactive sessions expire after
`retention_days` since their last update. The default is 30 days.
Use a positive integer. `/save` keeps a conversation and its recorded
history until you explicitly delete it. Locked sessions are skipped.
Older standalone `chat-*.jsonl` logs expire by modification time.
Disabling recording stops automatic history expiration. Loading a chat
or saving for the first time can still clean up obsolete private agent
checkpoints. To remove a stored session
yourself, use `/delete NAME` after leaving it with `/clearctx`.
If file cleanup fails after a session leaves the list, its remaining
files stay on disk until cleanup succeeds on a later recording-enabled
interactive startup.

See [searching earlier turns](interactive.md#searching-earlier-turns).

### Saving subagents

Subagents start off by default in [CLI](interactive.md#ask-subagents)
and [browser chat](../mundane/browser/README.md#ask-subagents). To enable
them at startup in both, add this table to your trusted configuration.

```toml
[agents]
enabled = true
max_agents = 8
allowed_models = []
```

Pass `--agents` or `--no-agents` to override the configured default for
one launch. Between turns, use `/agents on` or `/agents off` in the CLI,
or open **Agents** in the browser. A change applies to the current chat
across its tabs. Loading or clearing a conversation restores the launch
default. The configuration file stays unchanged. Disabling
agents stops new assignments and removes the delegation tools from model
requests. It preserves existing agents, their saved data and published reports.

`doctor --all` validates this table. Use a positive integer for `max_agents`.
Idle, unloaded and paused agents
occupy slots. Lowering the limit blocks new agents until there is room.
Existing agents remain available. By default new agents use the active
model. To permit specific alternatives, add their exact model IDs to
`allowed_models`. A restored model must be the startup or current model
or an approved alternative. Effort is a request to the provider.

#### Named personalities

Define reusable reviewers in the same trusted TOML configuration:

```toml
[agents.personalities.architect]
name = "Mira"
profile = "explorer"
instructions = "Trace callers and dependencies. Cite paths and explain the trade-offs."

[agents.personalities.qa]
name = "Tomás"
profile = "opinion"
instructions = "Challenge the supplied design. Give a failure scenario and a regression test."
```

Keys are case-sensitive and use 1–64 ASCII letters, digits, underscores,
or hyphens. All three fields are required: a nonblank printable display
name of up to 48 characters, an existing profile (`opinion` or `explorer`),
and a string of up to 8 KiB of UTF-8 instructions (which may be empty).
Layered configuration merges these tables by key and field.

A personality is a recipe for a new agent, not an identity or access grant.
Defining or previewing one does not enable agents, reserve a roster slot,
or call a model. An opinion agent receives supplied text only; an explorer
gets only currently permitted readers. Neither can write or run project
commands. Use the existing agent ID to continue its history. After a config
change and relaunch, new assignments use the new definitions; restored agents
keep their original instructions and are still subject to the usual access checks.

#### Saved rosters

Saving the parent always saves its open agents, including their private
working conversations, instructions and read results, in plaintext in the
same protected session directory. There is no separate child recording
setting. Unsaved chats stay in memory. After 15 minutes of inactivity, a
saved, unchanged conversation can be released from memory at the next
interaction. Inspection or follow-up loads it again. An unsaved change
stays in memory. Earlier provider-specific reasoning data is omitted from
snapshots. Diagnostic traces can include parent assignments and reports.
Child inference records contain timing and usage metadata without the
child request and response bodies.

Open the saved chat in the browser or use `chat --resume` or `/load`
in the CLI. Enable agents to continue their work. `/clearctx` leaves saved teams on disk. Closing an
agent removes its private checkpoint after publication. It does not erase
parent history, traces or exports. Deleting or expiring a parent removes
its children. A busy file can delay cleanup. Mundane warns when private
files remain and retries on the next save or when you reopen the chat.
If a first save fails before the chat appears in the list, the next save
retries cleanup. After a restart, recovery can reclaim marked incomplete
chats once they are an hour old.

**Compatibility.** Sessions with saved agents use version 2 metadata.
Update all Mundane installations sharing that folder before saving agents.
Older clients can reject these sessions and fail to select the latest
session automatically. Sessions without saved agents retain version 1.

## Context and reply limits

Set `compaction_buffer_percent` in `[model]` to an integer from 1 to 99.
The default of 15 leaves 85% of the effective context window for input.
For example, a 250,000-token window allows about 212,500 input tokens
before automatic compaction. A smaller `tokens_per_minute` limits the
window first. Override the percentage with `--compaction-buffer-percent 20`.

Each [attached image](interactive.md#ask-about-an-image) adds 1,024
tokens to the local estimate for each primary request during its turn.
Actual usage varies by model and resolution. Check the provider's
limits if it rejects a request that appears to fit.

Set `max_output_tokens` independently in `[model]` and `[translator]` to
match each model's maximum generation size. For example, a model with
a 250,000-token context might allow 8,192 output tokens per request.
Use `--max-output-tokens 8192` to override the primary setting. Zero
(the default) disables this extra cap. A cap applies to all replies,
including summary batches and tool calls. Available space, rate limits
and smaller task limits such as the 512-token session name still apply.
Allow room for reasoning if your provider counts it toward output.

For Chat Completions, choose the field name independently in `[model]` and
`[translator]`. For example, a server with older and newer models can use

```toml
[model]
base_url = "http://localhost:8000/v1"
name = "new.v2"
max_output_tokens = 4096
chat_token_parameter = "max_tokens"
chat_token_parameters = { "new.v2" = "max_completion_tokens" }
```

An exact, case-sensitive model name in `chat_token_parameters` wins over
`chat_token_parameter`, including when you switch models. Quote names with
dots. Both settings accept `max_tokens`, `max_completion_tokens` and `auto`.
The default `auto` uses `max_completion_tokens` for GPT-5, GPT-6, o1, o3
and o4 families on OpenAI's public HTTPS endpoint. Other models and
compatible servers keep `max_tokens`. For aliases and proxies, select the
field your server accepts. Mundane sends only the selected field when a
limit applies, including limits imposed by the task or rate budget. It
never retries with another spelling. Responses uses `max_output_tokens`.

If your endpoint supports `reasoning_effort`, set it in the relevant model
table to control the requested reasoning level. For example, try
`reasoning_effort = "low"` when long reasoning consumes the reply budget.
Mundane accepts `none`, `minimal`, `low`, `medium`, `high` and `xhigh`.
Providers may only support a subset. Omit it to leave the request unchanged.
This setting does not control billing or enforce quota limits.

## Shared token limit

Set `tokens_per_minute = 30000` under `[model]` to share 30,000 tokens
per rolling minute across all model endpoints in one CLI run. Override
it with `--tokens-per-minute 30000` on any CLI command. Set zero
to disable an inherited limit. With no configured value there is no limit.
Separate CLI processes have separate budgets.

The budget covers input and output, including translator and port reviewer
calls, summaries and retries. A new chat turn keeps the same budget.
Mundane estimates each prompt and its tools, reserves room for a reply
and reports any wait on stderr. It uses the server's usage totals when
available. Failed attempts
retain their estimated input charge. Cancelling during connection setup
releases the current estimate. Once sending may have started, the
estimate stays in the budget until it expires.

When the budget is tight, Mundane can shorten the allowed response or
summarize older history. If a single request cannot fit, narrow the task
or raise the limit. HTTP 429 responses use the server's `Retry-After`
when provided. Otherwise model requests wait a minute before retrying.
Chats, translators and agents in one process share the delay for the
same model and endpoint. A different model can still be tried. If the
provider limits the whole account, that request may also receive a 429.
Other retryable errors with a retry deadline, such as HTTP 503, pause
all models at the affected endpoint.

See [tools and services](tools.md) for remote integrations and the
[examples](../examples/README.md) for complete launches.

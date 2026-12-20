# Mundane LLM Tools

Review two Git commits or chat about a local directory. Chat asks before
editing by default. Review reads committed snapshots and cannot edit files.

## Quick start

Run from this checkout with Python 3.11+ and Git. There are no Python
packages to install. To try chat without a model, follow the
[scripted demo](tests/UX.md) using a disposable project.

With Ollama running locally on port 11434, try a read-only chat about
this checkout. List the installed models first.

```sh
python -m mundane doctor --config config.example.toml --list
```

Replace `MODEL_ID` below with a listed model that supports tool calls.
The first command tests one harmless call. The second starts chat.

```sh
python -m mundane doctor --config config.example.toml --model MODEL_ID
python -m mundane chat --config config.example.toml --model MODEL_ID
```

Ask “Read mundane/tools/edits.py. When does chat ask before writing?”
Use `/tools` to see the available operations and `/exit` to leave.
The example permits reads under the checkout and grants no write access.

For another project or endpoint, [configure a workspace](#configure-a-workspace).
See [Run](#run) for commit reviews and [Development](#development) for tests.

## Configure a workspace

Use an OpenAI-compatible Chat Completions endpoint. Use repositories with
trusted Git metadata and local helpers. Mundane resolves Git once from
absolute PATH entries outside configured writable directories. Windows
requires `git.exe`.

Copy [config.example.toml](config.example.toml) for every supported field,
or start with the shorter example below. Save it as `~/.mundane/config.toml`.
Change the model name and paths to match your machine. The directories
must exist.

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "qwen3.8:27b"
context_window = 32768
max_rounds = 20
tokens_per_minute = 0
connect_timeout_seconds = 10
timeout_seconds = 180

[access]
readable_dirs = ["C:/Projects/example"]
writable_dirs = ["C:/Projects/example/src"]
write_approval = "always"
```

### Local overrides

Mundane reads `~/.mundane/config.toml`, then `.mundane/config.toml` in the
directory where you started it. Either file can stand alone. Local fields
override matching home fields. Omitted fields inherit their values. Lists
replace inherited lists, so this local file makes a project read-only.

```toml
[access]
readable_dirs = ["."]
writable_dirs = []
```

Only launch with automatic discovery in directories you trust. Local settings
can change endpoints, credential variable names, permissions and approvals.
Use `--config FILE` to load only a trusted file. CLI model flags apply last.
Changing a keyed endpoint in a local override requires explicitly specifying
the credential variable in the same table.

Leaving out a service, translator or model key locally keeps the home
setting. To run without one of them, use `--config FILE` with a standalone
config that omits it. Only chat checks service credentials. Model discovery
(`doctor --list` and `doctor --probe-all`) skips the translator.

### Workspace and directory permissions

For both default files, `.` means the **launch directory**. Relative entries
such as `src` start there too. Absolute paths stay fixed. A separate custom
file passed with `--config` keeps its paths relative to that file.

**Upgrading an existing home config?** Check any relative grants. They
previously started in `~/.mundane`. Use absolute paths to keep permissions
fixed regardless of where you launch the CLI.

`--workspace` sets the project root for tool paths and Git operations. It
defaults to the launch directory. It does not change config discovery.
Tools can access only paths inside **both** the workspace and a corresponding
grant. A list missing from both files grants nothing. Set a list to `[]`
locally to clear an inherited grant. Editing an existing file requires
read and write access. Use the exact spelling and case of directory names
in tool paths, including on Windows.

For example, launch from `C:/Projects` with `readable_dirs = ["."]`,
`writable_dirs = ["app/src"]` and `--workspace C:/Projects/app`. The model
can read `app` and write only under `app/src`. It requests `src/main.py`.
It cannot use `../other` to reach a sibling project. If you launch from
an unrelated checkout, grant the target project by absolute path.

`write_approval` answers “When must I approve an edit?” It applies to both
model modes. Use `"disabled"` to turn off writes entirely.

| `write_approval` | Chat behavior |
| --- | --- |
| `"always"` (default) | Preview every change and ask for `yes`. Write tools are unavailable if stdin or stderr is redirected. |
| `"never"` | Apply permitted edits immediately, including in piped sessions. |
| `"disabled"` | Remove both write tools, even with writable directories configured. |

The directory restrictions apply in every mode. An explicit `--trace`
can still create a trace file in a writable directory.
Mundane rejects unknown settings in `[access]` and reports their names.

For a private Ollama server, substitute the server's private IPv4 address.
Unkeyed HTTP sends source code and prompts in clear text. Use HTTPS for
keyed endpoints and set `api_key_env = "MUNDANE_MODEL_API_KEY"` in
`[model]`. Supply the actual key in that environment variable.

### Optional two-model mode

By default, the primary model calls tools directly. To use a text-only
reasoning model, add a `[translator]` section to the same config.
Only the translator needs native tool calling in this mode.

```toml
[translator]
base_url = "http://127.0.0.1:11434/v1"
name = "gemma4:26b"
timeout_seconds = 300
retries = 1
```

The primary model sees the conversation and tool descriptions, acts as
the sole assistant, and receives tool results as text. Each round the
translator starts fresh with its instructions, the permitted tools, and
only the primary model's latest response. It can return one or more calls,
identify the primary model's final answer, or ask for clarification.
Mundane runs calls in order and sends the results and errors back together.
For example, reading five files in one batch takes one round.

Both modes enforce the same tool schemas, file permissions and per-write
approvals. Mundane trusts the translator to interpret the primary model's
words, including ordinary prose. With `write_approval = "never"`, a
translation mistake can change a file in a writable directory without
confirmation. Keep the default `always` to review each proposed edit.

Each new chat message starts a turn. A review is a single turn. A pair
of model requests counts as one round. Clarification consumes a round.
Set `max_rounds` in `[model]` or override it with `--max-rounds 30`.
The last round is reserved for an answer from the primary model using the
evidence gathered so far. It has no tools and skips translation. The default
of 20 allows up to 19 rounds of investigation. A limit of 1 disables tools.

Configure each endpoint's `api_key_env` independently. CLI model overrides
apply to the primary model. Running two large models on one Ollama server
can add substantial latency if each request must reload a model.

### Optional services for chat

Add the sections you need. Use the instance URL including any deployment
subpath, without an API suffix. Supply read-only tokens through the named
environment variables. Missing tokens disable only the affected service.

```toml
[services.gitlab]
base_url = "https://gitlab.example.internal"
token_env = "GITLAB_API_TOKEN"

[services.bitbucket]
base_url = "https://bitbucket.example.internal"
token_env = "BITBUCKET_API_TOKEN"

[services.jira]
base_url = "https://jira.example.internal"
token_env = "JIRA_API_TOKEN"

[services.confluence]
base_url = "https://wiki.example.internal/confluence"
token_env = "CONFLUENCE_API_TOKEN"

[services.sonarqube]
base_url = "https://sonar.example.internal"
token_env = "SONAR_TOKEN"
```

| Service | Available operations |
| --- | --- |
| [GitLab](https://docs.gitlab.com/api/search/) | Search project code, read files and inspect merge requests |
| [Bitbucket Data Center](https://support.atlassian.com/bitbucket-data-center/kb/bitbucket-search-api-results-do-not-go-beyond-999-records/) | Search indexed code, read files and inspect pull requests |
| [Jira Data Center](https://developer.atlassian.com/server/jira/platform/jira-rest-api-examples/) | Search with JQL and read issues |
| [Confluence Data Center](https://developer.atlassian.com/server/confluence/rest/v9230/api-group-content-resource/) | Search with CQL and read pages and UTF-8 text attachments |
| [SonarQube Server](https://docs.sonarsource.com/sonarqube-server/extension-guide/web-api) | Find projects, search issues, inspect quality gates and measures, and explain rules |

For SonarQube, set `SONAR_TOKEN` to a user token with Browse access to the
projects you need. In chat, try “Check the quality gate for pull request
42 in `acme:api`. Show unresolved issues with file paths and line numbers
and explain the rules they triggered.” You can also specify a branch.
Omit both to use the main branch. Issue searches default to unresolved
findings and can be restricted to new code.

Remote results enter the conversation and can be sent to the configured
models. Use trusted endpoints. Service responses are limited to 4 MB and
redirects are refused. Attachments are read in memory. Saving text uses
the normal file tools and write policy. Review and doctor use no service tools.

## Run

```sh
python -m mundane doctor
python -m mundane chat --workspace C:/Projects/example
python -m mundane review a31bc42 f891da0 --workspace C:/Projects/example > review.md
```

- **Doctor** probes a harmless tool call without reading project files.
  With a translator configured it also checks the two-model handoff.
- **Chat** accepts one question per line. Try “Find the callers of
  can_fulfill” and then “Show me the tests for the exact-stock case.”
  With default settings review the diff before typing `yes`. Any other response
  declines it. Use `/save` to keep the conversation before `/exit`.
- **Review** takes a base and head commit ID or simple local ref. Replace
  the example hashes and use the repository root as the workspace. Findings
  go to stdout and progress to stderr. A completed review exits zero even
  when it finds problems.

Chat reads the working copy of a permitted root `AGENTS.md`. Review reads
the base commit's copy. Long conversations are summarized in memory.
Set `context_window` to match your endpoint. Token counts are estimates.

### Discover models

```sh
python -m mundane doctor --list
python -m mundane doctor --probe-all
```

Both commands use `GET {base_url}/models` on the primary endpoint. You can
leave `name` out of `[model]` for these commands while choosing a model.
Plain `doctor`, chat and review still work on servers without model listing.

`--list` makes no inference requests. Context, Tools, Thinking and Vision
show optional metadata advertised in the list. Standard OpenAI model
entries can leave all four columns `Unknown`.

`--probe-all` adds a Native probe column. It sends a synthetic tool request
directly to each distinct model ID, including models that may only support
embeddings. This can load models or incur charges. The probes share the
configured token limit and bypass the translator. A failure means that
specific request failed. Check stderr for details. The command continues
through the list and exits nonzero if any probe fails or the list is empty.

### Chat commands

Type `/` in the fixed prompt to browse commands. Type more letters to
filter, use ↑ and ↓ to move, Tab to complete, Enter to accept and Esc
to cancel. The counter shows your position among the matches. For example,
`6/10` means the sixth of ten choices. Type `//` to start a question with a slash.

| Command | Action |
| --- | --- |
| `/help` | List the commands. |
| `/tools` | Show the tools available in this chat. |
| `/models` | List models as in `doctor --list`. Keep the selected model and conversation unchanged. |
| `/context` | Show estimated token use, the context window and any rate limit. |
| `/compact` | Ask the primary model to summarize the conversation. Compare estimated use before and after. |
| `/clearctx` | Clear the conversation. Keep project instructions, tools, scrollback and saved files. |
| `/save` | Save a new snapshot. The primary model suggests a short name and the CLI adds local date and time. |
| `/load` | Choose a saved name with the same keys. Loading replaces the current conversation. |
| `/exit`, `/quit` | End chat without automatically saving. |

With line-by-line input, enter commands in full. Run `/load` to list
sessions and paste a complete command such as `/load stock-review-20260401-120000`.

Snapshots live in `.mundane-llm-tools/` beside the last loaded TOML file.
A local override selects the local session list. With only the home file,
that list lives in `~/.mundane/.mundane-llm-tools/`. Configs in the same directory
share the list. Loading uses the current workspace, instructions, tools and
permissions. Delegated mode converts saved native calls and results to text
without replaying them or changing the saved file.
Previous tool results describe the workspace at the time of
the conversation. Check the files again before relying on those results.

**Keep snapshots private.** The JSON files contain plaintext messages,
summaries and tool results, which can include source code and sensitive
data. Known credentials are redacted. On first save the CLI creates a
`.gitignore` in the session directory if one is missing. File and Git tools
exclude all `.mundane-llm-tools` directories, even after you switch configs.
Only load trusted sessions. The next question sends restored history to
the configured model.

### Interactive layout

Chat and review use the fixed layout by default on supported terminals.
The top banner shows the command, latest tool and estimated context use.
`CTX 20%` means the current conversation uses about one fifth of the
primary model's configured context window. Instructions and tools count
from the start. The percentage can drop after compaction.

Chat places the prompt below a status line at the bottom of the terminal. Wait for
`Ready` to ask a question. While a request is running, input is paused.
Press Ctrl+C during a turn or command to cancel it and return to chat.
Earlier turns stay in context. Edits already applied remain on disk.
If you press Ctrl+C during a file write, Mundane finishes the write
and reports the saved path before returning to chat.
If the write fails, check the file for partial changes. Cancellation
still stops the turn.
At the idle prompt, Ctrl+C exits. A provider may continue processing
an interrupted request.
Approvals discard queued keystrokes in both layouts. Type `yes` after
the prompt to apply an edit, or press Enter to decline.

Use `python -m mundane chat --no-fixed` or add `--no-fixed` to a review
for line-by-line output. Mundane uses that layout automatically when
any stream is redirected, the terminal lacks ANSI support, or the window
is smaller than 40 columns by 6 rows at startup. Both layouts use native
scrollback. Fixed chat scrolls long input horizontally and supports
Left, Right, Home, End, Backspace, Delete and Ctrl+U to clear the line.
Resizing can move the banner until the next prompt. Line-by-line chat
and edit approvals use the terminal's regular input.

## Shared token limit

Set `tokens_per_minute = 30000` under `[model]` to share 30,000 tokens
per rolling minute across all model endpoints in one CLI run. Override
it with `--tokens-per-minute 30000` on chat, review, or doctor. Zero or
omission disables the limit. Separate CLI processes have separate budgets.

The budget covers input and output, including translator calls, summaries,
and retries. A new chat turn keeps the same budget. Mundane estimates each
prompt and its tools, reserves room for a reply, and reports any wait on
stderr. It uses the server's usage totals when available. Failed attempts
retain their estimated input charge. Cancelling during connection setup
releases the current estimate. Once sending may have started, the
estimate stays in the budget until it expires.

When the budget is tight, Mundane can shorten the allowed response or
summarize older history. If a single request cannot fit, narrow the task
or raise the limit. HTTP 429 responses use the server's `Retry-After`
when provided. Otherwise model requests wait a minute before retrying.

## Troubleshooting

On a terminal, an animated line shows the current wait. Tool names,
target paths and retry notices stay in the terminal history. Scroll back
using your terminal's controls. Redirected stderr gets plain activity lines.
Redirect stdout to save just the answers or review report.

Use `--verbose` for model and tool timings. For chat or review, add
`--trace src/session.jsonl` to create a new trace under a writable directory.
Each event includes the turn and round. Model events identify the role.
Relative trace paths start at the workspace root. **Traces can contain
source code, prompts, and sensitive tool results.** A path requested by
the model can appear in progress output and traces even if access is
denied. Keep traces out of Git.
They cannot be used to resume a session.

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

## Development

See the [specification](SPEC.md) for behavior, the [plan](PLAN.md) for
open work and [history](HISTORY.md) for earlier decisions and results.
Run `python -m unittest discover -s tests -v`
for the offline suite. Network tests use temporary loopback servers.
To check just the tool schemas, run
`python -B -m unittest discover -s tests -p test_review.py -k test_schema -v`.

To try chat without a model or credentials, run `python tests/fake_provider.py`.
In a second terminal at the repo root, run the chat command it prints.
The [interactive walkthrough](tests/UX.md) covers edit approvals, slow
replies and how to script other sessions.

### Following a turn

Start with `test_follow_up_and_usage` in [test_cli.py](tests/test_cli.py).
[Chat](mundane/__main__.py) copies history for each turn and keeps the
copy after displaying the answer. Cancelling discards that copy. Completed
edits stay on disk. The context meter follows the active history, including
tool descriptions and compaction. It excludes temporary final instructions.

[run_turn](mundane/agent.py) handles rounds, batches and repeated calls.
[next_message](mundane/context.py) budgets the request and selects tools
and stop strings. [translate](mundane/delegated.py) sends only the latest
primary response to the translator alongside its instructions and tools.
Both modes use `execute_tool` to validate arguments and run each call.

### Adding a tool

| Kind | Example | Where to register |
| --- | --- | --- |
| Working tree | [FileInfo](mundane/tools/filesystem.py) uses `Access` for scoped paths | `chat_tools` |
| Commit review | [ReadFile](mundane/tools/review.py) uses `Repository` for committed content | `review_tools` |
| Service | [ReadGitLabFile](mundane/tools/gitlab.py) implements `read(args)` with a configured client | Module `TOOLS` list and, for a new service, [service_tools](mundane/tools/remote.py) |

Use a lowercase name with underscores. Give the input dataclass concrete
`str`, `int` or `bool` annotations. [Tool.schema](mundane/tools/__init__.py)
reads those types directly, so avoid quoted or postponed annotations.
For edits, set `writes = True` and use [write_target and apply_change](mundane/tools/edits.py)
to enforce the configured paths and approval policy.

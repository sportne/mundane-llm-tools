# Implementation history

This record preserves the original milestones, decisions and test results
so maintainers can see why the implementation changed. Instructions and
counts reflect the state at each milestone. For current behavior, see
[SPEC.md](SPEC.md). For open work, see [PLAN.md](PLAN.md).

## Milestone 1 — Review two local commits

**Complete.** Run from this checkout with Python 3.11+ and Git. Save the
following as `~/.mundane/config.toml` or pass `--config FILE` after the
command. Replace the model name, endpoint, and repository root.

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "your-tool-capable-model"
connect_timeout_seconds = 10
timeout_seconds = 180
retries = 2
max_rounds = 20

[access]
readable_dirs = ["C:/Projects/example"]
```

```sh
python -m mundane doctor
python -m mundane review BASE HEAD --workspace C:/Projects/example > review.md
```

Use two local commit IDs or simple refs in place of `BASE` and `HEAD`.
For Ollama on a trusted LAN, set `base_url` to the server's private IPv4
address, for example `http://192.168.1.5:11434/v1`. Unkeyed HTTP sends
review content in clear text. Use HTTPS and `api_key_env` for keyed
endpoints as described in the [credential rules](SPEC.md#credentials).
Connection and response timeouts apply per socket operation.
Dropped connections, timeouts, and transient HTTP errors retry
the same model request after increasing delays. A lost response can incur
another model charge. Use `--retries 0` to disable retries. Completed tool
calls stay in memory during retries.

### 1. Put the directory rules in place

Use `__main__.py` for argument parsing, `config.py` for TOML and CLI
overrides, and `access.py` for path checks. Start with the user-level
configuration, `--config`, `--workspace`, model settings, and directory
lists. Resolve configured roots relative to the config file. Keep the
workspace as a separate, additional boundary.

Give callers two functions, `check_read` and `check_write`. Return a
verified path or raise a permission error. Handle new files through their
existing ancestors. Keep the active configuration protected.

- [x] Run `python -m mundane --help`. Test missing lists, read-only
and write-only roots, a sibling with a similar name, traversal, links,
Windows junctions where available, and a change of working directory.

### 2. Read a diff without a model

In `tools/git.py`, call Git with argument lists, a timeout, and a clean
environment. Resolve both commits once. Implement a scoped changed-file
list, paged diff, revision reads, search, and history. Use literal paths
and restrict Git at the source. Disable external diff programs and text
conversion. Reject operations that cannot honor the read scope.

- [x] Make two commits, then change the same file again without
committing. Verify the tools return only committed content with revision,
path, and line references. Include an invalid commit, a large diff, a
committed symlink, and a rename across the permission boundary.

### 3. Connect one model and implement doctor

In `client.py`, use `urllib.request` and `json` for one non-streaming
Chat Completions request. Keep messages in the API's dictionary format.
Resolve named keys inside the client. Enforce the credential and redirect
rules in the spec. Give `doctor` a synthetic tool with a known argument
and verify the returned call without opening a repository.

- [x] Script a successful probe, a wrong tool call, a missing key,
an unkeyed local model, a timeout, a 401, and a cross-origin redirect.
Verify the outgoing headers and that diagnostics contain no secret.

### 4. Run review end to end

In `tools/__init__.py`, define the small tool contract and convert input
dataclass fields to schemas. Support only the field types in use. Check
required fields, types, and unknown keys before constructing the input.
Wrap the Git functions from step 2 in tool classes.

In `agent.py`, write one `run_turn` loop. Pass in messages, the model
client, and the command's tool dictionary. Ask the model, validate and
execute permitted calls in order, append their results, and repeat until
an answer or stop condition. Enforce the round limit and repeated-call
rule. Print progress to stderr. Keep prompt text in `prompts.py`.

Have `review` prepare the resolved IDs, readable base-commit `AGENTS.md`,
review prompt, and revision-only tools. Handle an empty scoped diff before
calling the model. Keep common instructions and schema order stable.

- [x] Run `python -m mundane review BASE HEAD --workspace REPO`
against the fixture with a scripted model. Have it request a diff, inspect
a caller, and report a finding. Verify stdout, stderr, exit status, and
that a fabricated write call fails. Test an incomplete run and an empty
restricted diff separately.

## Milestone 2 — Use it for daily local work

**Complete.** See the [README](../README.md) for chat, permission settings,
and diagnostics. All 29 offline tests passed. Live tests with Ollama
and `gemma4:26b` used disposable files for a confirmed edit, a follow-up
read, and a commit review. A separate 3,300-token chat retained the
project codename after compaction.

### 5. Add read-only chat

Keep a message list in a simple input loop and call the same `run_turn`.
Load the permitted working-copy `AGENTS.md`. Add filesystem listing,
inspection, discovery, text search, and ranged reads in
`tools/filesystem.py`. Use Git's ignore rules in repositories. Add Git
status and working-tree diff to chat. Bound results and explain how to
request the next portion.

- [x] Ask a follow-up about a search match. Verify the earlier
answer remains available, line numbers survive truncation, ignored files
stay out of discovery, and review still sees only committed evidence.

### 6. Fit long tasks into context

In `context.py`, estimate request size including schemas and reserve
answer space. Summarize older complete exchanges in bounded batches using
the reasoning client without tools. Keep the task, commit IDs, and recent
call/result groups intact. Retry an oversized request once after further
compaction. Stop clearly if the remaining input cannot fit.

- [x] Force compaction halfway through a single review and during
multi-turn chat. Verify that no tool call loses its result, no completed
tool runs twice, and the retry stops after a second rejection.

### 7. Add approved writes

Start with `edit_file`, then add creation and whole-file replacement.
Build the proposed contents in memory. Use `difflib.unified_diff` for
the preview. Share one confirmation function. Recheck permissions and
the original contents immediately before writing. Register these tools
only in chat.

- [x] Approve one exact edit. Test refusal, ambiguous text, stale
contents, a changed parent link, and creation in a write-only directory.
Verify forbidden writes never prompt and declined writes change nothing.

### 8. Finish diagnostics and document local use

Add `--verbose` and opt-in `--trace PATH` at the existing request and
tool call sites. Use a single redaction function and create trace files
exclusively in permitted locations. Write a short README with the minimal
TOML, CLI examples, trace warning, and test command. Link to the spec for
the full rules.

- [x] Run both commands with and without tracing. Confirm valid
JSON Lines, no leaked dummy keys, no overwrite, and clean review stdout.

## Milestone 3 — Extend the working assistant

**Implemented.** All 47 offline tests passed. The two-mode replay used
the same local commits and produced identical diff evidence and reports
with scripted model responses. The four service modules were tested with
sample responses and dummy credentials. Live service access remains unverified.

On Ollama, the delegated probe passed. A two-turn chat with Gemma as the
translator completed an approved edit and recalled the previous comparison.
The trace confirmed fresh translator inputs each round. The four rounds
took 137.5 seconds with both models sharing one server.

The native review caught the test regression. Delegated reviews exercised
the Git tools but did not produce a reliable report. A first run accepted
simulated evidence, one stopped at a five-round test limit, and another
received an empty response. Mixed decisions and empty responses now request
clarification within the turn budget. Offline tests cover those cases.

### 9. Support delegated tool calling

Add a branch at the model request in `run_turn`. Give the reasoning
model tool descriptions and ask for a structured intent. Let the translator
interpret its response using the same allowed schemas. Return the original
answer, request clarification, or pass calls to the existing execution
code. Send results back as text. Extend `doctor` and tracing to cover both
models and their separate credentials.

- [x] Replay the same review in both modes. An imperfect request
should work. An ambiguous one must cause no action. Verify clarification
uses the same round budget and neither model receives the other's key.

### 10. Add one optional service at a time

Use one file per service under `tools/`. Start with the HTTP code from
step 3. Configure and register each service independently. Keep the initial
review tool list limited to the two local revisions.

- [x] **GitLab** — Search code, read files, and inspect merge requests.
- [x] **Bitbucket** — Search code, read files, and inspect pull requests.
- [x] **Jira** — Search and read issues.
- [x] **Confluence** — Search and read pages, then retrieve UTF-8 text
  attachments in memory. Redirects are refused. Saving text requires a
  separate approved local write.
- [x] **SonarQube Server** — Find projects, search issues and inspect quality
  gates, measures and rules in chat. Check branch and pull request filters
  and parse SonarSource's sample responses for all five operations.

**Check each service** — Use sample responses for every operation.
Verify its exact authentication header, bounded output, missing token,
403 response, and isolation from other services. Run the local chat and
review tests again with every remote integration disabled.

## Shared token budget

- [x] Add a rolling tokens-per-minute budget across model calls, including
  translation, summaries, probes and retries. Support TOML and CLI overrides.
- [x] Check timing with a simulated clock, distinct endpoints, reported and
  estimated usage, oversized requests and HTTP 429 retry delays.
- [x] Run a real-time delegated probe against two local HTTP test servers.
  At 995 of 1,000 tokens used, the translator request arrived 60.0 seconds
  after the reasoning request.

## Network resilience

- [x] 1. Separate connection and response timeouts for models and services.
- [x] 2. Classify failures by cause and distinguish connection setup from
  possible delivery. Preserve token accounting and context recovery.
- [x] 3. Add jitter to exponential backoff and respect longer server delays.
- [x] 4. Evaluated connection reuse. Keep a fresh connection per attempt.
  The small savings on the Ollama LAN did not justify managing idle sockets.
- [x] 5. Exercise slow headers and bodies, dropped connections, incorrect
  lengths, malformed JSON, outages and rate limits on a loopback HTTP server.

All 69 tests passed on Python 3.12.10. Loopback tests used real HTTP
sockets with simulated retry sleeps. Unit tests simulated DNS errors,
connection timeouts, refused connections and certificate failures.

## Tool execution safety

- [x] Review tool dispatch, arguments and process launch sites. Treat team
  repository metadata as trusted. Keep the existing directory policy and
  model handoff. Add no filename blacklist or Git configuration sandbox.
- [x] Support `always`, `never` and `disabled` for chat write approval.
  Enforce the policy at registration and execution, including piped input.
- [x] Resolve a trusted Git path once per command and generate only
  predefined Git operations with fixed options.
- [x] Verify native and delegated calls, process arguments, option-like
  inputs, executable discovery, approvals and actual filesystem effects
  in isolated fixtures.

All 80 tests passed on Windows with Python 3.12.10. Tests used real Git
repositories and scripted model calls. They checked the executable and
arguments passed by Mundane, including rejection before process launch.
Git's own helpers remain inside the trusted repository boundary.

## Baseline review cleanup

Functional fixes first

- [x] Originally required an exact named request before an automatic
  delegated write. Superseded by delegated batches below.
- [x] Reject unknown access keys and name the offending setting.
- [x] Use one tool call parser for the agent and both doctor probes.
- [x] Limit final summary generation to space available in the saved history.

Readability and simplicity

- [x] Make model and service HTTP handling explicit in the shared retry loop.
- [x] Use the write flag for registration and document approval enforcement.
- [x] Move pagination to the common tool helpers.
- [x] Dispatch each CLI command explicitly and document how to add one.
- [x] Remove Git setup from independent discovery and schema tests.

All 88 offline tests passed. The two independent tests also passed with
subprocess launches blocked. Scripted model calls covered reversed and
ambiguous edits, protocol labels in file content, malformed probe calls
and the final summary limit. A simulated Bitbucket POST verified that
service response limits and HTTP errors still apply.

## Milestone 4 — CLI user experience

- [x] Add a test-only Chat Completions provider on loopback. Make scripted
  sessions reproducible from the command line and record requests on demand.
- [x] Exercise the CLI as a subprocess with temporary workspaces. Check
  output streams, exit codes, request history and filesystem effects.
- [x] Try the CLI interactively, including approvals, slow replies and Ctrl+C.
  Record observations before changing the production user experience.

Eight CLI tests bring the offline suite to 96 tests. The
[interactive walkthrough and observations](../tests/UX.md) cover the Windows
session. The highest priority finding is delayed cancellation during a
model request. The first pass only measured the existing behavior.

### Terminal readability

- [x] Separate final answers from activity and show safe file paths.
- [x] Animate waits in place and preserve plain redirected output.
- [x] Simplify uniform CRLF previews without masking line-ending changes.
- [x] Run tests and replay native chat, delegated chat and review. Compare
  the 80 × 24 captures and check animation, scrollback and prompt placement.

All 102 offline tests passed on Windows with Python 3.12.10. The three
scripted sessions passed. Compared 12 pairs of screen captures and checked
the timed replays. See [observations](../tests/UX.md) for the results and
the tradeoffs of a fixed input area. The current CLI keeps normal scrolling.

### Fixed footer prototype

- [x] Try an opt-in two-row footer for chat and read-only review, using
  native scrolling and line input. Preserve the default and piped output.
- [x] Add a top banner naming the app, command and most recent tool.
- [x] Keep approval separate from queued input. Test failure and fallback.
- [x] Replay the same three sessions, compare video with the previous CLI,
  and address independent code and UX review findings.

All 109 offline tests passed on Windows. The three sessions and two
delayed approval checks passed. The [walkthrough](../tests/UX.md) records
the behavior, independent review findings and remaining limitations.

- [x] Add the primary model's estimated context usage to the banner.
  Verify native chat, delegated chat, review and compaction. With an
  8,192-token window, the scripted compaction reduced the displayed
  estimate from 33% to 12%.

### Interactive layout default

- [x] Enable the fixed layout automatically for interactive chat and
  review. Keep `--fixed` and add `--no-fixed` to select line-by-line output.
- [x] Verify automatic selection, explicit overrides and fallback behavior.

All 112 offline tests passed. Windows pseudoterminal sessions confirmed
that two-model chat and review show the banner and context meter by
default and omit both with `--no-fixed`. Tests also checked small terminals
and redirected streams.

### Chat commands and saved sessions

- [x] Dispatch chat commands locally and reuse model limits for manual
  compaction and session naming.
- [x] Save and validate opt-in JSON snapshots beside the active config.
  Restore history without replaying tools or replacing permissions.
- [x] Add keyboard selection and completion for commands and saved names.
  Preserve simple line input for redirected and unsupported terminals.
- [x] Test error handling and session continuity. Record a scripted
  terminal walkthrough with the fake provider.

All 122 offline tests passed on Windows. The [scripted walkthrough](../tests/UX.md#commands-and-session-picker)
exercised scrolling, cancellation, two saves, filtering, loading the older
snapshot and compaction. The recorded requests confirmed the restored
tool history. Separate CLI processes verified that loading uses current
project guidance. Unix key decoding has unit coverage only.

### Follow-up from the command and session review

- [x] Validate saved and loaded messages consistently, including structured
  text, repeated tool IDs, credential redaction and UTF-8.
- [x] Fix buffered Escape and EOF on Unix, exact session name completion
  and command whitespace handling.
- [x] Separate keyboard handling from menu drawing and show the selected
  position and total results.
- [x] Run regression tests and repeat the scripted terminal session.

All 128 offline tests passed on Windows. The terminal replay showed
`6/9` on `/save` and `2/2` when selecting the older session. The next
request contained its original tool history. Simulated Unix input covered
Escape followed immediately by typing, navigation, UTF-8 and EOF.

### Session naming budget

- [x] Raise the output limit for the `/save` naming request from 128 to
  512 tokens. Keep the 19-character prefix limit and fallback name.
- [x] Stop after finding four recent excerpts and preserve their order.
- [x] Verify the naming request in native and delegated CLI tests.
- [x] Repeat the live Ollama save and reload check.

All 129 offline tests passed. With `max_tokens=512`, the model on Ollama
suggested `stock-order-bug` before compaction and `stock-operator-fix`
afterward. Loading each snapshot in a new process restored its saved
messages exactly.

### Cancel active chat work

- [x] Keep Ctrl+C responsive during a blocking HTTP attempt. Keep retries,
  tool execution, token accounting and conversation updates on the main thread.
- [x] Return to the interactive prompt with earlier turns intact. Preserve
  charges during an interrupted rate-limit wait.
- [x] Use the fake provider to check cancellation, late tool calls and a
  successful follow-up. Verify terminal behavior and run the offline suite.

All 136 offline tests passed on Windows. The [terminal replay](../tests/UX.md#cancelling-a-turn)
returned to chat within half a second during a 60-second model delay.
The recorded follow-up retained the first exchange and omitted the
cancelled one. Tests also covered interrupted connection setup, partial
response bodies, translation, saving, compaction and token waits.

### Cancellation review follow-up

- [x] Protect the final file write from Ctrl+C and report completed edits.
- [x] Commit history only after commands and answer output finish.
- [x] Disconnect during proxy and TLS setup. Release the token estimate
  when cancellation definitely precedes sending the model request.
- [x] Verify each disconnect and use a valid delegated edit in the fake
  provider tests. Exercise late interrupts and rerun the offline suite.

All 142 offline tests passed on Windows. A simulated Ctrl+C immediately
after truncation left the complete edit on disk and returned to chat.
In a separate fake-provider run, the next request arrived 47 ms after
cancellation. The provider attempted to return an edit after 1.5 seconds.
With automatic writes enabled, the file stayed unchanged and a later
request contained only the completed exchanges and the new question.

Loopback peers observed shutdown during both proxy CONNECT and the TLS
handshake. On Windows, a peer that kept its end open after shutdown
held the worker in a read until it closed. Chat remained responsive.

### Finish bounded reviews

Both live reviews of `043aa46..d6055fb` read all four patch pages and
reached the 20-round limit without a report. Native mode made 36 Git
calls in 9m 31s. Delegated mode made 18 in 27m 40s. Each produced a
report when explicitly asked to finish from its existing evidence.

- [x] Reserve the last round of chat and review for the primary model
  to answer from existing evidence. Disable tools and skip translation.
- [x] Keep findings, evidence, remaining questions and coverage gaps
  through review compaction.
- [x] Preserve Ctrl+C if an approved write fails before it finishes.
- [x] Check both modes with the loopback provider and run the offline suite.

Keep the final reminder after the evidence in the outgoing request. A
six-round native Ollama trial with the reminder in the system prompt
returned an empty answer. Keep the reminder out of stored chat history.

All 146 offline tests passed on Windows. In both modes, the fake provider
rejected the last request once for size. The retry kept the review notes,
original commit IDs and latest tool result, with no tools or translator.
An interrupted write that also raised an I/O error stopped the turn and
left the next request free of the cancelled exchange.

With the reminder after the evidence, live six-round reviews of the same
commits both returned reports. The native review took 7m 07s and the
delegated review with Gemma translating took 8m 01s. Each used a 600-second
timeout. The last request had no tools and went only to the primary model.
Both reports overstated coverage.
Native mode retrieved diffs for 12 of 14 files. Delegated mode retrieved
the whole patch but only the first page of `mundane/client.py`.

### Regression tests across features

- [x] Check answer classification and loading sessions across model modes.
- [x] Retry after a completed edit, cancel a batch and interrupt approval.
- [x] Follow every diff page and compact a round with several tool results.
- [x] Fail a snapshot write and preserve token charges across history commands.
- [x] Exercise HTTP redirects between two loopback servers.

All 157 offline tests passed on Windows. Eleven new tests cover ten
scenarios. The fake provider reproduced two issues before the fixes.
Mundane now accepts HTTP examples in final answers and renders native tool
history as text when loading it in delegated mode. The cross-mode test
also saves the converted conversation and reopens it in native mode.

### Delegated batches

- [x] Let the translator interpret the latest primary response as an
  answer, a clarification request or an ordered list of calls. Remove
  application checks that compare the calls with the primary text.
- [x] Run each batch through the shared tool loop in one round. Preserve
  per-call validation, permissions, approvals, cancellation and history.
  Keep the diagnostic probe limited to one call.
- [x] Exercise chat and review against the loopback provider, including
  mixed results and automatic writes. Run the offline suite.

All 166 offline tests passed on Windows. In a scripted two-round review,
the primary received a diff and a caller in time for the final answer.
Chat returned two successes and two errors in order. Separate approval
prompts allowed one edit to be declined and the next accepted.

Additional loopback checks preserved both results across save and load.
Cancelling the second approval in a three-call batch kept the first edit,
skipped the remaining writes and discarded the cancelled turn.

### Maintainability review follow-up

- [x] Describe edits independently of approval policy. Delegated batches
  also superseded primary-text matching in both chat and doctor.
- [x] Use the shared tool schema and validation for the diagnostic probe.
- [x] Build the last request from the base instructions. Send delegated
  stop strings only while requesting tool decisions or probing the handoff.
- [x] Extract execution of one tool call. Leave batch control, repetition
  and conversation history in the turn loop.
- [x] Make history validation consistently boolean. Document context
  tracking, tool registration and focused tests. Check registered schemas.
- [x] Exercise request shapes with the fake provider and run offline tests.
- [x] Provide a complete example TOML file. Check the read-only defaults
  and all optional fields with the configuration loader.

All 171 offline tests passed on Windows. The fake provider reproduced the
extra stop strings in final chat and review requests before the fix.
The corrected requests kept project guidance through the final round and
restored the ordinary tool prompt on the next turn. A separate offline
check initialized both model clients and 16 tools across five services
from a temporary copy of the example with dummy credentials.

### Configuration and retry review

- [x] Check approval defaults and initialize both model clients and all
  five services from the example with dummy credentials.
- [x] Keep the access tests runnable directly and through discovery.
- [x] Show how directory paths differ for user-level and project-local TOML.
- [x] Force a delegated investigation retry after compaction and check
  the prompt, stop strings and preserved task.

The example tests caught deliberate changes to the Jira URL, token
variable name and write approval default. All seven access tests passed
with `python -B -m unittest tests.test_access -v`. The fake provider
confirmed the retry kept both stop strings and the summary omitted them.
All 173 offline tests passed on Windows.

## Documentation pass

- [x] Put a read-only quick start before optional configuration and separate
  the active plan from this record.
- [x] Check the specification against the CLI. Document stale edit handling,
  review guidance, diagnostic output and the visibility of denied paths.
- [x] Explain each Python module's purpose and document the decisions
  behind write approval, conversation ownership, compaction and token charges.

All 173 offline tests passed. The loopback provider exercised model listing,
doctor and chat with the example configuration. Chat read the requested
source file without offering write tools. Comparing all 46 Python syntax
trees with docstrings removed showed no changes to executable code or prompt
constants. The example TOML parsed to the same values.

## Layered configuration and path safety

- [x] Merge home settings and launch-directory overrides by field. Replace
  lists, isolate explicit files and apply CLI model flags last.
- [x] Resolve relative grants in both defaults from the launch directory.
  Keep workspace checks independent and protect both configs from writes.
- [x] Document credential handling, path bases, approval and session locations.

All 180 offline tests passed on Windows. A separate loopback CLI run used
an override in the launch directory and a different workspace. The model
read and wrote permitted files. Two traversal attempts and a write outside
the writable subtree failed. The session was saved beside the local file.

## Configuration review fixes

- [x] Compare exact directory components for grants, workspace scope and
  traces. Protect default config targets through linked parents even when
  the files are absent.
- [x] Use file identity to load duplicate defaults once and keep relative
  grants based at launch when an explicit path aliases either default.
- [x] Exclude session directories from file and Git tools across config
  changes, including snapshots committed to a repository.
- [x] Validate credential inheritance only for clients the command uses.
  Name invalid directory settings and paths in errors. Document how to
  clear inherited grants and isolate services and credentials.

All 190 offline tests passed on Windows. The 10 new tests cover the five
functional findings, command-specific credential checks and directory errors.
The fixtures exercised NTFS junctions, hard links, distinct names that
WindowsPath compares as equal, and working-tree and committed Git data.

## Documentation and examples

- [x] Shorten the README and move detailed guides, the specification,
  plan and history into `docs/`. Keep the full TOML reference at the root.
- [x] Document source checkout launches, grants, overrides, interactive
  editing, review, delegation and session restore. Trace the existing
  file metadata tool and restricted review mode for contributors.
- [x] Share the loopback provider lifecycle across tests and run the
  sample configurations and scripts in disposable projects. Keep local
  settings and the illustrated diagnostic filenames out of Git.

The Windows offline suite passed 198 tests. The session-picker example
test added during that run passed separately. PowerShell and Git Bash
both launched chat from a separate project and reviewed a real committed
diff through the loopback provider. Local documentation links and anchors
were checked. No changes to the runtime or its dependencies were needed.

## Example review fixes

- [x] Verify the delegated sample limits reads to `src` and offers no write
  tools. Test removal of a home write grant that covers the workspace's `src`.
- [x] Check the original question and file contents in the first model
  request after restoring the earlier snapshot.
- [x] Lead the chat walkthrough with an isolated config. Explain keyed home
  models and the handling of case and whitespace in approval replies.

All 199 offline tests passed on Windows. Temporary changes confirmed the
tests fail for broader reads, broader writes, an omitted write override
and a skipped snapshot load. A temporary keyed home config confirmed that
the standalone sample loads without inheriting the home key.

## Context-aware summarization

- [x] Remove the chat and review word targets. Scale the generation
  allowance with the older history and limit each request to the available
  space. Keep the existing trigger for automatic compaction.
- [x] Include the task in automatic summary requests, retain recent complete
  exchanges, merge notes across batches and label oversized fragments.
  Retry an oversized summary input once with less transcript. Keep the
  original conversation if replacement would increase its size.
- [x] Check long inputs, repeated compaction and continuation after a
  provider rejection. No tool output masking or extra model was added.

All 204 offline tests passed on Windows. Loopback runs at 250k, 500k and
1M tokens exercised request sizing and history retention with scripted
answers. The live Ollama server reported a 65,536-token context window.
With an 8,192-token app window, a review of temporary Git
revisions went from about 12,050 to 3,573 tokens. The model identified
the exact-stock regression and left a comment-only tax claim unverified.
With a 32,768-token app window, two manual chat compactions retained the
case ID, edit scope, dependency restriction, unverified race and distinction
between an approved and an applied change.

## Compaction review fixes

- [x] Cap retry output at the first attempt's limit so halving the
  transcript reduces the combined input and output estimate.
- [x] Preserve native call IDs on fragments and distinguish results by
  position and request where possible, including in delegated sessions.
- [x] Let `/compact` keep the shorter original conversation and continue
  piped chat even when the proposed notes exceed the history budget.
- [x] Make byte and token units explicit and separate source matching
  from splitting an oversized message.

All 208 offline tests passed on Windows. Regression cases include a
combined request limit, repeated call IDs, restored text history, delegated
requests in prose and a fake provider returning oversized notes.

## Compaction and model limits

- [x] Reserve 15% of the effective window by default. Allow a configurable
  buffer and independent output caps for the primary and translator.
- [x] Request structured notes and retain earlier chat instructions alongside
  the summary. Mark omitted chat output and preserve unique review evidence.
- [x] Verify request sizes, instructions, duplicate results and evidence
  retention with the fake provider. All 212 offline tests passed on Windows.

Live Ollama checks used synthetic histories, an 8,192-token
app window and a 2,048-token reply cap. Chat went from about 9,073 to 573
estimated tokens. It retained the case ID, scope and outstanding check,
and identified the omitted ranges as unverified. In the first review the
final answer discounted the summarized patch. After clarifying how to
record and use that evidence, the review went from about 7,729 to 1,052
tokens and reported the exact-stock regression at `head:stock.py:201`.

## Compaction budget and evidence review

- [x] Keep duplicate references inside one summary request, including
  after retries. Leave fragments intact across requests.
- [x] Carry the rejected request's actual output ceiling into retries.
  Include delegated stop strings in prompt and output estimates.
- [x] Honor output caps below 128 tokens and fit earlier user instructions
  within the space available after reserving room for the summary.

All 216 offline tests passed on Windows, including the new regression cases.
With the same live Ollama setup, both examples used two summary requests.
Chat retained the read-only scope, case ID and gaps to recheck. Review
preserved the before and after comparison and cited `head:stock.py:201`.
The model's claim about order frequency had no supporting evidence.

## Searchable interactive history

- [x] Add opt-in JSON Lines recording for completed interactive turns.
  Keep the original exchanges across compaction. Default retention is
  30 days with cleanup on enabled chat startup.
- [x] Register `search_history` for the current chat only. Bound the
  excerpts, support literal search, role filters and paging, and exclude
  previous search results. Keep named snapshots independent.
- [x] Check manual and mid-turn compaction, native and delegated recall,
  cancellation, write failures, redaction, retention and session isolation.

All 227 offline tests passed on Windows. Two scripted interactive chats
used a live Ollama server with a 16,384-token app window.
Each read a synthetic file that was then replaced. The ticket on line
127 was absent from the post-compaction input. The model recovered the
exact ticket from turn 1, message 3 in both runs. When the question did
not specify a tool, it chose history search on its own and issued two
lookups in one round. These checks establish recall for those examples
only.

## Interactive history review

- [x] Record completed rounds without prevalidating later calls. Warn and
  continue when an expired log is locked. Redact JSON-escaped credentials.
- [x] Keep working-tree paths, source line numbers and matches on long
  Unicode lines. Exclude earlier lookup requests from the search results.

All 232 offline tests passed on Windows. A repeat run on Ollama
recovered `OAK-35814` after file replacement and compaction.
The model chose `search_history` without being prompted to use it. The
excerpt identified `notes.txt` line 127, turn 1, message 3.

## Unified chat sessions

- [x] Store working context and recorded exchanges under one stable ID.
  Commit them together and protect active sessions from competing writers.
- [x] Make `/save` name and keep the conversation indefinitely. Continue it
  with `/load` or `chat --resume` under current permissions. Import trusted
  legacy snapshots on the next save and preserve the originals.
- [x] Update the picker, `/rename`, `/delete`, `/clearctx`, retention,
  [interactive guide](interactive.md#continue-a-conversation) and examples.

All 244 offline tests passed on Windows. A separate fake-provider check
ran chat in two Python processes with simulated terminal input. The first
read a temporary file, compacted, saved and exited. After the file was
removed, `--resume` restored the summary. `search_history` recovered the
omitted ticket from the original tool result. The picker showed one kept
session with two turns.

## Unified chat session review

- [x] Keep the newest committed context and log when a rename follows an
  interrupted save. Wait for brief session list updates while refusing
  competing writers on the same chat.
- [x] Move a session out of the picker before deleting its files. Verify
  that an open history file on Windows leaves the original session intact
  and that interrupted cleanup resumes on the next enabled startup.
- [x] Continue turn numbering after importing a legacy snapshot. Explain
  how to select a chat if metadata damage blocks `--resume`. Show name
  prompts for `/rename` and `/delete` without completing partial deletions.

All 250 offline tests passed on Windows, including the fake-provider
restart, compaction, retrieval and isolation checks.

## Temporary SSH worker

- [x] Share workspace setup, repository guidance and pinned review
  revisions between local and SSH execution. Keep models, credentials,
  service calls, sessions, history search and approvals on the CLI machine.
- [x] Add `--ssh`, local `[ssh]` settings, [usage examples](configuration.md#ssh-workspaces)
  and a temporary Python archive sent over one system SSH connection.
  Resolve grants and enforce the command's tool list on the worker.
- [x] Check cancellation, stale approvals, disconnects, invalid paths,
  linked config targets, credential isolation and session compatibility.
  Retry interrupted reads only after checking the workspace again.
  Stop on lost write replies and require verification before editing.
- [x] Compare local and worker requests using the fake provider in native
  and delegated chat and in two-commit review. Exercise transfer failures,
  separate concurrent workers and cleanup over local pipes.

A Windows OpenSSH loopback run with disposable keys verified local
approval, a remote CRLF edit, two-commit review, read recovery after a
disconnect and cleanup.

All 270 offline tests passed on Windows, including 20 SSH tests.

## Ubuntu SSH verification

Tested `73986b1` from a Windows terminal against Ubuntu 24.04 with
Python 3.12 and Git 2.43. The temporary test harness supplied an existing
OpenSSH config via `ssh -F` because the alias was outside the default config.
The local fake model provider scripted tool calls. SSH, the worker, files
and Git were real.

- Native chat edited a CRLF file with local approval. Delegated chat
  verified the result. Review used the pinned commits and base guidance
  despite uncommitted changes. The project path included spaces and `é`.
- A local TCP relay delayed the read, edit preview and write confirmation
  by three seconds each. The approved edit preserved LF endings.
- A dropped read and a read exceeding a two-second timeout both recovered
  on retry. Two consecutive drops exhausted one retry and ended the turn.
  Chat accepted another question. Ctrl+C during a stalled read returned
  to chat and the next read succeeded.
- Losing the reply after approval left one applied edit. The CLI blocked
  another edit until the file was read back. A startup timeout ended the
  command before any model request.

The harness verified removal of the disposable repositories and found
no remaining worker directories from these runs.

## SSH activity and retry messages

- [x] Use the terminal spinner while waiting for workspace tools. Clear
  it for approval and resume it while the worker confirms the decision.
- [x] Show the reason and retry count together. Distinguish a connection
  timeout, a worker reply timeout and a lost connection. Keep startup
  diagnostics and warn if normal shutdown fails.
- [x] Repeat the [Ubuntu checks](#ubuntu-ssh-verification). The fixed
  layout animated during three-second delays and paused for approval.
  Interrupted reads showed one notice per retry. A lost save reply
  produced one warning and no duplicate edit. Ctrl+C cleared the spinner,
  returned to chat and allowed another read. The worker directories and
  test repositories were removed.

All 274 offline tests passed on Windows, including 24 SSH tests.

## SSH workspace example

The [walkthrough](../examples/ssh-workspace/README.md) starts with read-only
chat and covers optional edits and two-commit review. The configuration
guide lists [where each operation runs](configuration.md#where-ssh-operations-run)
and [how recovery works](configuration.md#ssh-connection-recovery).

Verified the published TOML with a local fake provider and a disposable
Ubuntu repository. A temporary OpenSSH config selected with `-F` included
the existing alias. The batch login checks passed. Chat saw the remote
working tree, a locally approved edit changed a file under `src`, and
`review main HEAD` excluded that uncommitted edit from the local report.
The harness confirmed cleanup. The [offline example tests](../tests/test_examples.py)
also run chat and review against the packaged worker over local pipes.

All 275 offline tests passed on Windows, including six example tests.

## Filesystem and Git permissions

- [x] Check working-tree Git scopes for Windows junctions, exclude active
  traces and compare raw text before escaping approval previews.
- [x] Apply protected names to resolved paths and exact Git entries.
- [x] Deny multiply linked working files, including project guidance.
  Keep staged and committed content available independently.
- [x] Pin review attributes to the head commit for diffs and history and
  to the searched commit for searches. Require Git with `--attr-source`.

After two independent reviews, live Git checks use the exact names Git
lists, including Unicode case differences on Windows. Discovery, status
and unstaged diff worked with 650 ignored hard links. When exclusions
exceed the system argument limit, the tool suggests a narrower path.
Staged files and directories now use the same read grants.

All 288 tests passed on Windows with Git 2.55.0. On Ubuntu with Git
2.43.0, 285 tests passed with three Windows-only skips.
Live SSH tests used disposable repositories to check grants, link targets,
scoped Git output, attribute changes and approval previews. A second
worker changed the file during approval. The first worker rejected the
stale edit and required fresh approval. The temporary repositories and
test files were removed.

## Working-tree performance

Listings and live Git operations reuse checked parent directories only
during a single call. Ordinary children still need a valid name, a trace
check and link metadata. Links and Windows index spellings that differ
from disk get full path checks. Discovery applies the glob before inspecting
individual matches. Content reads and writes keep full checks.

Compared with `492739c` on the same disposable Git repository at each
size. Each directory contained 100 small tracked text files. One file
had a staged change and another had an unstaged change. One extra file
was untracked. The table shows median seconds before and after across
three verified calls per version. SSH times include the worker round trip.
Setup and model time are excluded.

| Host | Tracked files | Status | Unstaged diff | Find one filename |
| --- | ---: | ---: | ---: | ---: |
| Windows | 1,000 | 0.487 to 0.146 | 0.515 to 0.133 | 0.346 to 0.035 |
| Windows | 10,000 | 1.869 to 0.819 | 1.759 to 0.677 | 1.825 to 0.092 |
| Windows | 100,000 | 23.412 to 4.297 | 13.304 to 5.925 | 22.421 to 0.760 |
| Ubuntu SSH | 1,000 | 0.045 to 0.023 | 0.045 to 0.020 | 0.040 to 0.006 |
| Ubuntu SSH | 10,000 | 0.374 to 0.151 | 0.365 to 0.143 | 0.345 to 0.014 |
| Ubuntu SSH | 100,000 | 3.403 to 1.134 | 3.524 to 1.083 | 3.632 to 0.106 |

Windows timings varied. At 100,000 files, status scoped to one folder
went from 0.487 to 0.574 seconds on Windows and 0.072 to 0.067 seconds
over SSH. In a separate 10,000-file directory, listing the first page
went from 2.68 to 1.52 seconds on Windows and 1.10 to 0.89 seconds over
SSH. Broad patterns still require checks on all matching files.

All 292 tests passed on Windows. On Ubuntu, 289 tests passed with three
Windows-only skips. Live SSH checks covered explicit matches, hidden
links, scoped Git output and the separation between working and staged
versions.

## Changed-file permission checks

Git can inspect files internally while discovering changes in the requested
read scope. Filter status before paging. Request unstaged patches only for
permitted literal names and skip the patch command when none qualify.
Keep the Windows junction scan, read and write grants, approval checks
and independent staged and committed reads. Discovery now stops checking
entries once the requested page fills.

Repeated the [working-tree benchmark](#working-tree-performance) against
a snapshot of the preceding directory optimizations. Both versions used
the same disposable repository at each size. Times are medians in
milliseconds over three calls, before and after. The fixture had one
staged, one unstaged and one untracked change.

| Host | Tracked files | Status | Unstaged diff |
| --- | ---: | ---: | ---: |
| Windows | 1,000 | 184 to 50 | 154 to 63 |
| Windows | 10,000 | 469 to 104 | 490 to 114 |
| Windows | 100,000 | 9,907 to 1,240 | 9,931 to 1,023 |
| Ubuntu SSH | 1,000 | 21 to 9 | 20 to 9 |
| Ubuntu SSH | 10,000 | 148 to 44 | 143 to 44 |
| Ubuntu SSH | 100,000 | 1,096 to 77 | 1,057 to 48 |

Windows timings varied across runs. Git still has to detect changes and
Windows still scans for reparse points. Large change sets require more
permission checks and may need a narrower path to fit the Git argument
limit. The measurements exclude connection setup and model inference.

### Cost of filtering names

Compared the first page with and without per-entry filtering on 10,000
permitted files in one directory. These are medians of three calls in
milliseconds on each host, excluding SSH transport. Only the benchmark
used reduced checks. Each pair returned identical results.

| Operation | Windows filtered | Windows reduced | Ubuntu filtered | Ubuntu reduced |
| --- | ---: | ---: | ---: | ---: |
| Status, one change | 1,438 | 1,262 | 9 | 8 |
| Status, 10,000 changes | 10,851 | 3,089 | 300 | 32 |
| List directory in Git | 8,033 | 6,433 | 880 | 751 |
| List directory outside Git | 2,486 | 1,390 | 281 | 149 |

Status skipped only the per-change checks in the comparison. Windows
was under load. Checking a single changed name directly took 0.73 ms,
well below the variation in total time. Both versions kept the Windows
junction scan, which took 113 ms in the one-change control. Listings
used `os.scandir` and entry types in the comparison, keeping sorting,
paging and Git ignore rules. This measures the whole listing alternative.
Both status and listings check every candidate before returning page one.

All 296 tests passed on Windows. Ubuntu passed 293 with three Windows-only
skips. Live SSH checks covered nested scopes, hard links, staged and
working-tree content, and allowed and denied writes.

## Reduced filename checks

Removed per-file authorization from directory listings, file discovery
and Git status. Directory grants, reserved names, Git exclusions and the
Windows junction scan remain in effect. Discovery checks file type after
pattern matching. Search, direct reads, patches and edits still require
their own permission checks.

Repeated the [working-tree benchmarks](#working-tree-performance) on
the same disposable fixtures with both implementations. The baseline
is the immediately preceding code with per-file name filtering. Times
are median milliseconds over three verified calls, before and after.
SSH rows include the worker round trip. Setup and model time are excluded.

| Fixture | Operation | Windows | Ubuntu SSH |
| --- | --- | ---: | ---: |
| 10,000 changed files | Status | 1,304 to 332 | 317 to 37 |
| 10,000 entries in one Git directory | List | 1,327 to 1,175 | 933 to 784 |
| 10,000 entries in one Git directory | Find `*.txt` | 71 to 58 | 29 to 20 |
| 1,000 tracked files, three changes | Status | 33 to 46 | 9 to 9 |
| 10,000 tracked files, three changes | Status | 82 to 78 | 44 to 46 |
| 100,000 tracked files, three changes | Status | 528 to 539 | 79 to 76 |
| 100,000 tracked files, three changes | Unstaged diff | 476 to 497 | 53 to 51 |

The largest gain came from many changes. With few changes the results
varied in both directions, including for unchanged operations. Windows
was faster in both versions than during the earlier measurements, so
compare pairs within this run.

Repeated the [filename comparison](#cost-of-filtering-names) directly
on each host with both implementations, alternating the order. Listing
10,000 entries outside Git went from 524 to 305 ms on Windows and 296
to 153 ms on Ubuntu. With 10,000 changes, Ubuntu status went from 305
to 33 ms before SSH transport.

Both hosts ran 296 tests. Windows skipped the newline filename test.
Ubuntu skipped three Windows-only tests. Live SSH verified that a
listed hard link disclosed no content and could not be overwritten,
that traversal and link escapes were denied, and that an ordinary
permitted write succeeded.

## Git permission review follow-up

Fixed two regressions reproduced on Ubuntu. When a regular file replaces
a directory, unstaged diffs now retain permitted deletions below it.
Directory listings pass root entries to Git with a leading `./` so names
starting with `:` cannot change how Git checks ignore rules.

Both hosts ran 298 tests. Windows skipped two POSIX filename tests and
Ubuntu skipped three Windows-only tests. All applicable tests passed.
Live SSH checks verified both fixes, including an ignored name, a visible
name, and a denied write beneath the replacement file. The worker also
rejected hard-link and traversal attempts and accepted a permitted write.

## Development workspace cleanup

Tests, the fake provider and one-off benchmarks now share
[scratch_workspace](../tests/scratch.py). Each run owns its temporary
files under the checkout's ignored `.scratch/` directory. Git discovery
stops at the boundary set by `GIT_CEILING_DIRECTORIES`. A test can still
create its own repository inside its workspace.

On Windows and Ubuntu, verified cleanup after a 100-file status check,
a simulated Ctrl+C in the fake provider and a 620-file unstaged diff.
The provider kept the explicit recording outside its workspace. The full
diff exceeded the Windows command-line limit. Scoping it to either of
two 310-file directories worked. Ubuntu handled all three scopes.

## Systematic review

Each HTTP attempt now starts with a copy of the original request so a
proxy cannot change HTTPS retries. Model listings use the same fallback
delay for HTTP 429 as completions. Service results and traces drop fields
whose names contain credentials.

Chat checks content before executing tools. It joins text parts for both
conversation and history. Missing metadata beside a log or context stops
implicit session selection. Naming happens separately from publication.
The prompt adjusts to terminal changes on the next key.

Chat setup now builds instructions and tools together. Commands share
schema generation and reject duplicate tool names. Working-tree tools
call Git status and diff directly. Both support individual deletions after
a parent directory disappears. Plain discovery skips overlapping subtrees,
and GitLab merge request patches can be paged by line.

All applicable tests passed on Windows and Ubuntu. Of 310 tests, Windows
skipped two POSIX tests and Ubuntu skipped three Windows tests.
Verified discovery from a second process against the standalone fake
provider. A live SSH worker on Ubuntu returned permitted deletions and
rejected requests outside the read grants. Both checks cleaned up their
temporary workspaces.

## Independent review follow-up

Regression tests reproduced all five findings. Traces and service results
now drop fields containing JSON-escaped credentials in their names.
Chat rejects unencodable text before running tools, including edits.
Shrinking the terminal below the menu minimum disables completion on the
same keypress. GitLab patch pages preserve the original line endings.
The schema test exercises the CLI's chat setup with history and services.

Plain directory searches visit nested grants independently. A live SSH
worker on Ubuntu found and searched a granted child once with an
execute-only parent. This worked from the workspace, parent and child
with either a workspace-wide or narrower grant. A separate regression
checks that replacing a grant with a link cannot redirect the search.

Both hosts ran 314 tests. Windows passed 312 and skipped two POSIX tests.
Ubuntu passed 311 and skipped three Windows tests. Verified cleanup of
the local and remote scratch directories and temporary Ubuntu checkout.

## Chat prompts and session feedback

Eight recorded Windows walkthroughs with scripted model replies informed
three changes. Both layouts now explain how to approve or decline an edit.
Declining confirms the file is unchanged without displaying instructions
meant for the model. The `/clearctx` help and confirmation explain that
saved sessions and scrollback remain available.

On Windows, 320 of 322 tests passed. Two filename tests were skipped
because Windows disallows colons and newlines in filenames.

## Port phase 1 — Local workspace and checkpoints

The [local port command](PORT.md#local-setup) creates and reopens named
migrations without a model or project edits. The planning workspace uses
five read tools and keeps its grants inside two separate project trees.
Each migration has a protected record and a single writer. Resume checks
the current grants and preserves uncertain outcomes for reconciliation.

Independent review found that resume could create a missing lock inside a
restored source tree and that search descriptions implied Git filtering.
Regression tests reproduced both issues before the fixes. A separate
process check verified lock contention, recovery and unchanged projects.
On Windows, 338 tests passed, including 18 port tests, and two were skipped.

## Port phases 2–9 — Plan, convert, review and repair

The [port workflow](PORT.md) now saves a proposed migration for approval,
converts selected components and reviews each component and the combined
result. Guided, automatic and unattended runs share the same checkpoints.
Developers can revise instructions, supply external diagnostics and resume
after manual edits. Optional commands use separate approval and preserve
the destination's original build and test results for comparison.

Independent review led to tighter repair scope, fresh plans after test
strategy changes and stronger checks on diagnostic paths and approvals.
The [walkthrough](../examples/port/README.md) includes two offline pilots
for C++ to Java with Gradle and BX/Motif to Qt with CMake. A separate
process check saved a dry run and resumed it without changing the source.
These checks used scripted model responses. SSH tests exercised the
packaged worker over local pipes. Live SSH connections, model quality and
compilation of the Java and Qt applications remain unverified.

On Windows, 375 of 377 tests passed. Two filename tests were skipped.

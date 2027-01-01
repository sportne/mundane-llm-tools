# Mundane LLM Tools

Chat about a working tree, approve edits, review commits,
[resolve merge conflicts or transfer changes](docs/merge.md), or port
software into an existing project. Run from source with Python 3.11+ and
Git. No installation or third-party Python packages are required. For
commit review, Git on the workspace host must support [`--attr-source`](docs/tools.md).

## Quick start

Run `python -m mundane.browser.demo` for a scripted offline
[browser walkthrough](mundane/browser/README.md). Try Chat, Merge and
Migration, plus Commit review when the demo Git repository is available.

With a local model, run
`python -m mundane.browser --config config.example.toml --model MODEL_ID`.
The example grants read-only access. **The browser starts with Chat only.**
To add workflows, set `review = true`, `merge = true` or `port = true` under
[`[browser]`](docs/configuration.md#browser-workflows) in your active config
and restart. Configured checks can run project code. The terminal commands
work independently of these settings and without `mundane/browser/`.

In the local browser, **New chat** opens an independent conversation.
Ask another question while a reply is pending. Jobs run in order by
default. Add `--parallel-chats` to allow two read-only chats to run
together. See [concurrency and permissions](docs/concurrent-chats.md).

**Without a model**, run this from the checkout.

```sh
python tests/fake_provider.py
```

Copy the printed chat command into a second terminal in the same checkout.
Ask why an order for the last five units fails. The provider scripts the
answers. Mundane reads and edits a real file in a temporary workspace.
Follow the [approval walkthrough](examples/fake-provider/README.md) to
decline one edit, approve the next and inspect the result.
You can also [port the same stock check to Java](examples/fake-provider/README.md#port-a-file-and-resume)
without a model or Java installation.

**With local Ollama**, list your models from the checkout.

```sh
python -m mundane doctor --config config.example.toml --list
```

Replace `MODEL_ID` with a tool-capable model from the list.

```sh
python -m mundane doctor --config config.example.toml --model MODEL_ID
python -m mundane chat --config config.example.toml --model MODEL_ID
```

Ask “Read mundane/tools/edits.py. When does chat ask before writing?”
Try `/tools` and `/mode`, then `/exit`. Type `discard` to leave without saving.
These commands load only the [example config](config.example.toml).
Chat can read this checkout but cannot edit it. The endpoint receives
your prompts and tool results.

## Check your setup

If you used `--config FILE` for chat, pass it to these commands too.
Check just the remote workspace with `python -m mundane doctor --worker`.
To test a single service, try
`python -m mundane doctor --service gitlab` or **Tools** → **Check** in
the browser. See [setup checks](docs/troubleshooting.md#setup-checks)
for the full list of checks and troubleshooting advice.

`python -m mundane doctor --all` checks a configured SSH destination,
contacts configured services and sends a model probe that can incur
charges. Check a command launcher separately with `doctor --worker`.
Ordinary workspace commands, including `python -m mundane.browser`,
require `--worker` to use either [worker type](docs/configuration.md#workspace-workers).

## Use your own project

Start with [running from a checkout](examples/README.md), then choose a task.

| I want to… | Walkthrough |
| --- | --- |
| Investigate a bug, edit a file and resume later | [Interactive chat](examples/interactive-chat/README.md) |
| Ask independent agents for a second opinion | [CLI](docs/interactive.md#ask-subagents) · [Browser](mundane/browser/README.md#ask-subagents) · [Saved teams](docs/configuration.md#saving-subagents) |
| Review a base and head commit and save the report | [Code review](examples/code-review/README.md) |
| Resolve a Git conflict or carry changes across divergent baselines | [Merge and transfer](docs/merge.md) |
| Plan a port, convert components and repair failures | [Port walkthrough](examples/port/README.md) · [Migration reference](docs/PORT.md) |
| Use a reasoning model with a separate tool caller | [Delegated chat](examples/delegated-chat/README.md) |
| Limit tools to part of another project | [Project overrides](examples/project-overrides/README.md) |
| Configure build, test or other project commands | [Project commands](docs/configuration.md#project-commands) |
| Run a disposable offline worker with optional project commands | [Docker walkthrough](examples/docker-worker/README.md) |
| Use Chat, Review, Merge or Port on a Linux or Windows host | [SSH walkthrough](examples/ssh-workspace/README.md) · [Remote Port](examples/port/README.md#ssh-workspaces) · [Execution and recovery](docs/configuration.md#ssh-workspaces) |

By default Mundane reads `~/.mundane/config.toml` and then the launch
directory's `.mundane/config.toml`. Start in a trusted directory. Either
file can grant access and set endpoints. `--workspace` changes the tool
root. `--config FILE` selects a single config.

## Reference

- [Configuration and permissions](docs/configuration.md) · [Annotated TOML example](config.example.toml)
- [CLI, chat commands and sessions](docs/interactive.md) · [Tools and services](docs/tools.md)
- [Troubleshooting](docs/troubleshooting.md) · [Development and tests](docs/development.md)
- [Specification](docs/SPEC.md)

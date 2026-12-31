# Mundane LLM Tools

Chat about a working tree, approve edits, review commits,
[resolve merge conflicts or transfer changes](docs/merge.md), or port
software into an existing project. Run from source with Python 3.11+ and
Git. No installation or third-party Python packages are required. For
commit review, Git on the workspace host must support [`--attr-source`](docs/tools.md).

## Quick start

For [browser chat, edit approvals, commit review, Merge and migrations](mundane/browser/README.md),
run `python -m mundane.browser.demo` for a scripted offline walkthrough
or `python -m mundane.browser --config config.example.toml --model MODEL_ID`
with a local model. The example config is read-only. The terminal commands
work without `mundane/browser/`. Choose **Commit review** to compare
two committed snapshots. Add `--ssh` for a configured remote workspace.
Try **Migration** in the demo. Add `--with-port` to the browser command
for a trusted project or use `--port` for the standalone dashboard.
Configured migration commands can run project code.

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
Try `/tools` and `/mode`, then `/exit`. These commands load only the
[example config](config.example.toml). Chat can read this checkout and
has no write access. The endpoint receives your prompts and tool results.

## Check your setup

Use the same `--config FILE` you plan to use for chat. Omit it to use
the default configuration files. Choose a check for the part you need.

| Command | What it checks |
| --- | --- |
| `python -m mundane doctor --ssh` | Connect to the configured SSH host and start the workspace worker. |
| `python -m mundane doctor --service gitlab` | Check one configured service without contacting a model. |
| `python -m mundane doctor --services` | Check all configured chat services. |
| `python -m mundane doctor --all` | Check the workspace, configured services and model workflow. This sends a model probe and can incur charges. |

For ordinary workspace commands, including `python -m mundane.browser`,
add `--ssh` to use the remote workspace. In the browser, open **Tools**
and select **Check** beside a service to test its connection.
See [troubleshooting](docs/troubleshooting.md) for common setup problems.

## Use your own project

Start with [running from a checkout](examples/README.md), then choose a task.

| I want to… | Walkthrough |
| --- | --- |
| Investigate a bug, edit a file and resume later | [Interactive chat](examples/interactive-chat/README.md) |
| Review a base and head commit and save the report | [Code review](examples/code-review/README.md) |
| Resolve a Git conflict or carry changes across divergent baselines | [Merge and transfer](docs/merge.md) |
| Plan a port, convert components and repair failures | [Port walkthrough](examples/port/README.md) · [Migration reference](docs/PORT.md) |
| Use a reasoning model with a separate tool caller | [Delegated chat](examples/delegated-chat/README.md) |
| Limit tools to part of another project | [Project overrides](examples/project-overrides/README.md) |
| Use Chat, Review, Merge or Port on a Linux or Windows host | [SSH walkthrough](examples/ssh-workspace/README.md) · [Execution and recovery](docs/configuration.md#ssh-workspaces) |

By default Mundane reads `~/.mundane/config.toml` and then the launch
directory's `.mundane/config.toml`. Start in a trusted directory. Either
file can grant access and set endpoints. `--workspace` changes the tool
root. `--config FILE` selects a single config.

## Reference

- [Configuration and permissions](docs/configuration.md) · [All TOML fields](config.example.toml)
- [CLI, chat commands and sessions](docs/interactive.md) · [Tools and services](docs/tools.md)
- [Troubleshooting](docs/troubleshooting.md) · [Development and tests](docs/development.md)
- [Specification](docs/SPEC.md) · [Plan](docs/PLAN.md)

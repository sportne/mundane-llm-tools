# Run Mundane from source

Use Python 3.11+ and Git. The [scripted examples](fake-provider/README.md)
work without an installed model. For live examples, start a local
OpenAI-compatible server at `http://127.0.0.1:11434/v1` or replace its
URL. Run `python -m mundane doctor --config config.example.toml --list`
in the checkout to list local model IDs. Replace sample model names in
your copy of each TOML file.

| Example | What to look for |
| --- | --- |
| [Interactive chat](interactive-chat/README.md) | Launch, read a file, review a proposed edit and restore a session |
| [Code review](code-review/README.md) | Select two commits and redirect findings |
| [Port a project](port/README.md) | Review a plan, approve changes, resume and repair a migration |
| [Delegated chat](delegated-chat/README.md) | Give only the latest response to a tool caller |
| [Project overrides](project-overrides/README.md) | Separate the checkout, launch directory and workspace |
| [SSH workspace](ssh-workspace/README.md) | Run chat, review and Merge against a remote project using a local configuration |
| [Docker worker](docker-worker/README.md) | Build a disposable Linux toolchain and approve project commands in chat |
| [Scripted sessions](fake-provider/README.md) | Try chat, review and [port](fake-provider/README.md#port-a-file-and-resume) without a model |
| [Add a tool](adding-a-tool/README.md) | Trace a small, permission-checked chat tool |
| [Add a mode](adding-a-mode/README.md) | Reuse the agent loop with a smaller tool list |

## Run from the checkout

From `mundane-llm-tools`, run `python -m mundane` with a command.
For a read-only chat about this checkout, substitute an installed model.

```sh
python -m mundane chat --config config.example.toml --model MODEL_ID
```

The checkout is the launch directory and the workspace. Only
`config.example.toml` loads. Its `.` grants reads under its own directory.
Changing `--workspace` to a sibling project would leave no readable files
there. The [chat example](interactive-chat/README.md) shows how to select
that project's config too.

## Run from another directory

Assume `mundane-llm-tools` and `my-app` are siblings. In a fresh terminal
set the import path for this shell. Keep any existing entries. Use only
trusted checkouts and projects because Python can import code from them.

**PowerShell**

```powershell
Set-Location C:\Projects\my-app
$checkout = (Resolve-Path ..\mundane-llm-tools).Path
$env:PYTHONPATH = (@($checkout, $env:PYTHONPATH) | Where-Object { $_ }) -join [IO.Path]::PathSeparator
python -m mundane --help
```

**Bash on Linux or macOS**

```bash
cd ~/Projects/my-app
checkout="$(cd ../mundane-llm-tools && pwd)"
export PYTHONPATH="$checkout${PYTHONPATH:+:$PYTHONPATH}"
python -m mundane --help
```

The examples below assume you keep this shell open. Closing it restores
the previous environment. Adding the checkout to `PYTHONPATH` lets Python
find `mundane` and grants no tool access.

| Directory | In this shell | Effect |
| --- | --- | --- |
| Source checkout | `mundane-llm-tools` | Provides Python code |
| Launch directory | `my-app` | Supplies the local override and the base for grants in both defaults |
| Workspace | `my-app` unless overridden | Bounds tool paths and Git operations |

`python -m mundane chat` reads `~/.mundane/config.toml` first, then
`my-app/.mundane/config.toml`. Either can be absent. With both present,
omitted fields inherit and lists replace. Grant lists missing from both
files allow nothing. Each tool path must be inside the workspace and its
corresponding grant. See [configuration](../docs/configuration.md).

For interactive chat, code review and delegated chat, use **one** sample
at a time. Copy it into a fresh project as `.mundane/config.toml` to keep
existing settings intact. Passing `--config .mundane/config.toml` isolates
that file from home settings. A custom TOML under `examples/` would resolve
relative grants in the example folder, so copy the file before running.

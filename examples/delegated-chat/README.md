# Ask a reasoning model to investigate a bug

Prepare `my-app/src/stock.py` as in [interactive chat](../interactive-chat/README.md).
Use the [source checkout setup](../README.md#run-from-another-directory).
Copy [config.toml](config.toml) to `my-app/.mundane/config.toml`. Choose
your reasoning model in `[model]` and a model with native tool calling
in `[translator]`. Both may use the same server.

```sh
python -m mundane doctor --config .mundane/config.toml
python -m mundane chat --config .mundane/config.toml
```

Doctor tests the handoff with a harmless probe. Chat loads **only** the
project file, takes `my-app` as its workspace and can read only `src`.
There are no writable directories, approval prompts or remote services.

Ask “Read src/stock.py. Why does an order for the last five items fail?”

1. The primary model gets the conversation and descriptions of permitted
   tools. It might reply `REQUEST: read_file {"path":"src/stock.py"}`.
2. The translator gets its instructions, the tool schemas and just that
   reply. It can call `read_file`. Watch for the tool name and path.
3. Mundane checks the grant and returns the file contents to the primary.
   The primary might answer “The comparison excludes equality.”
4. The translator identifies a final answer and Mundane displays the
   primary's text. The reserved last round skips translation.

From the Mundane checkout, put a copy of the same sample at
`my-app/delegated.toml` and run

```sh
python -m mundane chat --workspace ../my-app --config ../my-app/delegated.toml
```

Only that file loads. Its parent is `my-app` so the `src` grant and
workspace are unchanged. For a scripted handoff, use the
[delegated loopback example](../fake-provider/README.md#two-model-handoff).

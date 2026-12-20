# Investigate and fix an exact-stock bug

Start in a disposable `my-app` using the [source checkout setup](../README.md#run-from-another-directory).
Use a tool-capable model. For a fully scripted version, try the
[loopback demo](../fake-provider/README.md) instead.

## Prepare the project

Create `my-app/src/stock.py` with this content.

```python
def can_fulfill(available, requested):
    return available > requested
```

Copy [config.toml](config.toml) to `my-app/.mundane/config.toml` and set
your model ID. From `my-app`, select just that file for this walkthrough.

```sh
python -m mundane chat --config .mundane/config.toml
```

| Setting | Effective value |
| --- | --- |
| Config | Only `my-app/.mundane/config.toml` |
| Workspace and read grant | `my-app`, including its working files |
| Write grant | `my-app/src` only, with a preview and approval for each change |
| Outside scope | The sibling Mundane checkout and paths outside `my-app` |
| Saved conversations | `my-app/.mundane/.mundane-llm-tools/` |

**To include home settings**, run `python -m mundane chat` in a trusted
project. Mundane reads `~/.mundane/config.toml` first if present, then
`my-app/.mundane/config.toml`. The sample replaces both grant lists and
`.` still means `my-app`. Other settings, including a translator and
services, can carry over.

If the home model uses an API key, keep `--config .mundane/config.toml`
for this example. Mundane blocks inheriting a key when the endpoint
changes, and the sample's local HTTP endpoint cannot use a key.

**From the Mundane checkout** you can reach the same project without
setting `PYTHONPATH`. Copy the sample to `my-app/chat.toml`. This explicit file
loads alone. Its relative grants start beside the file, giving the same
read and write scope as above. Passing `../my-app/.mundane/config.toml`
from here would instead anchor grants in `my-app/.mundane`.

```sh
python -m mundane chat --workspace ../my-app --config ../my-app/chat.toml
```

## Try a conversation

Enter each line at the chat prompt. Actual model wording varies.

```text
/tools
Why can't we ship an order for the last five units? Read src/stock.py.
```

An expected answer is “With five available and five requested, 5 > 5 is
false. Use >= to allow an exact match.” Ask for the edit.

```text
Fix that comparison in src/stock.py and leave the rest alone.
```

Check that the preview contains only this change.

```diff
-    return available > requested
+    return available >= requested
```

Type `yes` after the approval prompt to apply it. Capitalization and
surrounding whitespace are ignored. Press Enter to decline.
If the edit tools are missing, check that stdin and stderr are terminals.
Ask “Read the updated file. What does can_fulfill(5, 5) return now?”
Expect `True`. The tool reads the source. No Python code runs from chat.

## Save and resume

Enter `/save`, note the suggested name with its timestamp, then `/exit`.
From `my-app`, continue the most recent compatible chat.

```sh
python -m mundane chat --config .mundane/config.toml --resume
```

To choose an older session, start chat without `--resume` and use `/load`.
Ask “What did we change?” The prior messages return without replaying the
edit. Check the file again if it may have changed. With the sample config,
enter `/save` again to keep the latest turns under the same name.

If you started from the checkout, repeat that launch command with
`--resume`. The standalone `chat.toml` stores plaintext conversations and
tool results in `my-app/.mundane-llm-tools/sessions/`.
[More on sessions](../../docs/interactive.md#chat-commands).

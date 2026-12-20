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
your model ID. In a trusted project with no other settings, launch chat.

```sh
python -m mundane chat
```

| Setting | Effective value |
| --- | --- |
| Lookup | `~/.mundane/config.toml` if present, then `my-app/.mundane/config.toml` |
| Workspace and read grant | `my-app`, including its working files |
| Write grant | `my-app/src` only, with a preview and approval for each change |
| Outside scope | The sibling Mundane checkout and paths outside `my-app` |
| Saved conversations | `my-app/.mundane/.mundane-llm-tools/` |

The sample replaces both grant lists. Home credentials, a translator and
services can still be inherited. Use `python -m mundane chat --config .mundane/config.toml`
to load only the sample. In both cases `.` means `my-app`.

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

Type `yes` after the approval prompt to apply it. Anything else declines.
If the edit tools are missing, check that stdin and stderr are terminals.
Ask “Read the updated file. What does can_fulfill(5, 5) return now?”
Expect `True`. The tool reads the source. No Python code runs from chat.

## Save and resume

Enter `/save`, note the suggested name with its timestamp, then `/exit`.
Relaunch with the same config. Enter `/load` and choose the saved name
or paste the full command printed in line mode. Ask “What did we change?”
The prior messages return without replaying the edit. Check the file again
if it may have changed. The standalone `chat.toml` stores snapshots in
`my-app/.mundane-llm-tools/`. Snapshots contain plaintext conversation
and tool results. [More on sessions](../../docs/interactive.md#chat-commands).

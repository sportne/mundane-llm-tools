# Launch in one directory and work in another

Suppose you want to inspect source code without exposing the rest of a
project. Use three sibling directories. Start in `my-app` with
[the source checkout on PYTHONPATH](../README.md#run-from-another-directory).

```text
Projects/
    mundane-llm-tools/          Python source
    launch/.mundane/config.toml
    my-app/
        src/stock.py
        notes.txt
```

Use a trusted home file at `~/.mundane/config.toml`. This example assumes
the settings below. Keep any existing file intact. If necessary, try the
standalone variation at the end instead.

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "gemma4:26b"

[access]
readable_dirs = ["."]
writable_dirs = ["."]
write_approval = "always"
```

Choose an installed model. Copy the partial [config.toml](config.toml)
to `launch/.mundane/config.toml`. Create `my-app/src/stock.py` as in the
[chat example](../interactive-chat/README.md) and a sibling `my-app/notes.txt`.

```sh
cd ../launch
python -m mundane chat --workspace ../my-app
```

| Setting | Effective value |
| --- | --- |
| Lookup | Home, then `launch/.mundane/config.toml`. No search in `my-app`. |
| Endpoint | Inherited from home |
| Workspace | `my-app` |
| Reads | Only `my-app/src`. The local list replaces `["."]` with `["../my-app/src"]` relative to `launch`. |
| Writes | None. The local `[]` clears the inherited grant. |
| Saved conversations | `launch/.mundane/.mundane-llm-tools/sessions/` |

Run `/tools`. Neither `write_file` nor `edit_file` should appear.
Ask “Read src/stock.py and notes.txt.” The source can be read. A request
for `notes.txt` is denied. Tool paths begin at the workspace and cannot
use `..`. The trusted config may use `..` to specify the grant.

Without the override the home `.` would mean `launch`. It would grant no
access inside the sibling workspace.

## Standalone variation

Put the model section above and the sample's access section together
in `launch/inspect.toml`. From `launch` run

```sh
python -m mundane chat --workspace ../my-app --config inspect.toml
```

Only `inspect.toml` loads. Its parent is `launch`, so the same read-only
scope applies. Saved conversations now go in `launch/.mundane-llm-tools/sessions/`.

# Add a read-only chat tool

Use the existing `get_file_info` tool as a small worked example. It
reports a directory or a file size without sending the contents to the
model. All code below is already in the checkout.

## Try the contract first

From the checkout, run this in `python`. It constructs a tool and validates
one request without contacting any model or reading a file.

```python
from mundane.tools.filesystem import FileInfo

tool = FileInfo()
print(tool.schema()["function"]["name"])
print(tool.validate({"path": "src/stock.py"}))
```

Expect `get_file_info` and `File(path='src/stock.py')`. Try an extra
`"command"` argument. Validation rejects it before execution.

## Follow the implementation

1. In [filesystem.py](../../mundane/tools/filesystem.py), `File` is the
   input dataclass. Its one required field is `path: str`. Reuse an
   existing dataclass when the fields match.
2. `FileInfo` subclasses [Tool](../../mundane/tools/__init__.py). Set a
   unique name, a short description and `input_model = File`. The base
   class turns these into the schema and validates actual calls.
3. Implement `execute(self, access, args)`. The application supplies
   `access`. The model supplies only the validated arguments.

```python
def execute(self, access, args):
    path = access.check_read(args.path)
    return "directory" if path.is_dir() else f"file, {path.stat().st_size} bytes"
```

4. Include the instance in `chat_definitions`. `chat_tools` filters these for
   both native and delegated chat. Leaving it out of `review_tools` keeps
   working-tree metadata out of reviews.

For a new tool, keep arguments narrow and check access before any file
operation. An edit needs the separate [write and approval helpers](../../mundane/tools/edits.py).
Never let a model choose an executable or supply arbitrary options.

## Verify the boundary

In the [interactive example](../interactive-chat/README.md), run `/tools`
and ask “Use get_file_info on src/stock.py.” Expect a size in bytes. The
same request for `../outside.txt` must fail. Add tests for valid input,
invalid fields, denied paths and which modes expose the new tool. See
[tool tests](../../tests/test_chat.py) and [schema tests](../../tests/test_review.py).

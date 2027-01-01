# Build a restricted mode using review as the example

Run the [two-commit example](../code-review/README.md) first. Review is
one ordinary agent turn with a specific prompt, a snapshot reader and a
small set of registered tools. The application enforces its scope.

## Trace a review from the command line

1. [parse_args and main](../../mundane/__main__.py) define `review BASE HEAD`,
   accept shared flags, and send the result to stdout. [load](../../mundane/config.py)
   builds the workspace permissions. Review receives no service settings.
2. [prepare](../../mundane/workspace.py) constructs a [Repository](../../mundane/tools/git.py)
   on the machine holding the project. It
   requires the repository root, resolves both revisions to object IDs
   and restricts paths to readable roots. The first changed-file list
   comes from Git. An empty list ends the task without a model request.
3. The CLI and browser call [review](../../mundane/review.py) with the
   prepared workspace and a function that supplies the model client. An
   empty comparison returns before requesting the client. Otherwise the
   user message includes both IDs, changed paths and accessible base
   guidance. [REVIEW](../../mundane/prompts.py) defines
   the task. `system_message` adds the delegated protocol when needed.
4. [review_tools](../../mundane/tools/review.py) is the complete registration
   list. Each instance receives the repository as its execution context.
   [tool_map](../../mundane/tools/__init__.py) rejects duplicate names
   within the command. Chat and review can each define their own `git_diff`.

```python
def review_tools():
    return tool_map([ChangedFiles(), Diff(), ReadFile(), SearchText(), History()])
```

5. [run_turn](../../mundane/agent.py) receives the messages, dictionary,
   repository and base prompt. `review=True` selects review-specific
   context handling. Both model modes use this dictionary. A request for
   `write_file` has no matching tool and cannot execute. The same applies
   to chat's working-tree `read_file`.
6. `main` displays the report and exits. A finding is a successful review.
   Runtime failures return a nonzero status.

## Adapt it for a documentation check

Suppose `docs-review BASE HEAD` should flag obsolete usage examples under
`docs/`. This design exercise covers local workspaces only. The current
CLI has no such command.

- Add the parser and dispatch branch in `__main__.py`. Include the command
  in shared flag handling and the commands accepted by `config.load`.
  Leave `--worker` unavailable until the remote worker can enforce the
  narrower scope before reading changed paths or guidance.
- Start with the existing readable grants. Narrow them to `docs/` before
  constructing the repository. Keep narrower grants and reject an empty
  intersection. Use that scope for the initial list and every later read.
  Skip root guidance when the root is outside scope.
- Give the model a prompt asking for outdated instructions with file and
  line references. Register only `Diff()` and `ReadFile()` from the review
  module. Pass that dictionary to `system_message` and `run_turn`.
- Test a permitted change, an unrelated change, a forbidden path, a
  request for an unregistered tool and an uncommitted edit. Check the
  actual evidence in the provider's requests. Start from
  [ReviewCliTests](../../tests/test_cli.py) and [GitTests](../../tests/test_git.py).

A smaller tool list controls available operations. The scoped repository
controls which data those operations can return.

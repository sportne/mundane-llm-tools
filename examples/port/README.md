# Port a component into an existing project

To try the full approval flow without a model, start with the
[scripted stock migration](../fake-provider/README.md#port-a-file-and-resume).

For a live run, choose a workspace containing your source project and
an existing destination project with its build system set up. This
walkthrough assumes the following layout beside the Mundane checkout.

```text
projects/
  port.toml
  legacy/         original source and tests
  replacement/    destination project
```

Copy [config.toml](config.toml) to `../projects/port.toml` and choose a
tool-capable model. Adjust the paths in both the config and the commands
to match your directories. Keep a clean checkpoint of the destination
and leave the source unchanged. Run the commands from the Mundane checkout.

## Inspect the plan first

Use `--setup` to create a record and check the paths and read grants
without contacting a model. It prints the readable roots and report
path. Conversion needs separate write access to the destination.

Before the dry run, check that the model may see both projects, including
Git-ignored files within the read grants. Keep the records in
`../projects/.mundane-llm-tools/ports/` private. They can contain plaintext
code and diagnostics. Resume with `--dry-run` to request a plan.

```sh
python -m mundane port --workspace ../projects --config ../projects/port.toml --source legacy --target replacement --name pilot --setup
python -m mundane port --workspace ../projects --config ../projects/port.toml --resume pilot --dry-run
```

Start with one component. Describe what to move, what behavior to
preserve and what to leave alone. For example, adapt one of these requests.

- “Port the C++ account class to Java. Preserve unsigned 32-bit limits
  and keep the Gradle setup unchanged.”
- “Move the edit dialog from BX Motif to Qt Widgets. Keep the C++ backend
  and preserve callback behavior.”

Press Enter to port tests and add missing coverage. Check that sources
point into `legacy/` and targets list only files you want changed under
`replacement/`. Use `revise` followed by instructions to correct the plan,
or `exclude` followed by a component ID to see the resulting dependency gaps.
Enter `save`. Planning leaves both projects unchanged.

## Optional verification

For a trusted CMake project with a configured build directory, add the
following table to `port.toml` **before approving the plan** to include
baseline results. A saved dry run is still early enough. Adapt the
commands to your project.

```toml
[port.commands]
build = ["cmake", "--build", "build"]
test = { argv = ["ctest", "--test-dir", "build"], timeout_seconds = 120 }
```

Approval permits project code to run with your account's permissions.
Directory grants do not sandbox that code. For an unattended run, choose
`destination` only if you trust the approved scope. Use `--reapprove` on
resume to revisit deferred components in guided mode.

## Approve a component

```sh
python -m mundane port --workspace ../projects --config ../projects/port.toml --resume pilot
```

Enter `approve`, then choose `guided` and `file` in an interactive terminal.
If you added the optional CMake commands, approve each trusted baseline
command with `yes` before conversion. Declined checks are recorded as unrun.
Examine each diff. At the file prompt, type `yes` to apply it or press
Ctrl+C to pause. Typing `/pause` here declines the edit.

Even with destination-wide approval, dependency changes require a
separate decision. Mundane prompts for common build and package files,
even for some changes that add no dependencies. It also asks the model
to declare dependencies. Check unfamiliar build systems manually.

After review, decline to proceed to pause before the next component.
Run your own build or tests. To provide a failure, run the following command,
paste the log, and finish with a single dot on its own line.

```sh
python -m mundane port --workspace ../projects --config ../projects/port.toml --resume pilot --repair -
```

Resume again without `--repair` to continue. Check the printed `report.md`
path for unresolved findings and unrun checks. A successful CLI exit can
still leave an incomplete migration. If a component is unresolved, follow
the [reopening instructions](../../docs/PORT.md#pause-repair-and-resume).
A plain resume skips it.

## SSH workspaces

For SSH, use a [trusted host](../../docs/configuration.md#ssh-workspaces)
and add `--worker` to each invocation. Omit the local `--workspace` argument
to use `worker.workspace`. Keep the configuration on the client. Read the
[port reference](../../docs/PORT.md) for the full command policy and
interruption behavior.

## Offline examples

Run `python -B -m unittest discover -s tests -p test_port_pilots.py -v`
to replay both pilots using a scripted loopback model in disposable
workspaces. They check plans, generated files, reviews and recovery.
They do not invoke Java, C++, Gradle, CMake or Qt.

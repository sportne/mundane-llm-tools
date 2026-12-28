# Port a component into an existing project

To try the full approval flow without a model, start with the
[scripted stock migration](../fake-provider/README.md#port-a-file-and-resume).

For a live run, create `projects/` beside the Mundane checkout. Use
your own two projects or copy the supplied [C++ source](benchmarks/account/legacy)
and [Gradle project](benchmarks/account/target) into this layout.

```text
projects/
  port.toml
  legacy/         account.cpp, account.h, account_test.cpp
  replacement/    build.gradle, settings.gradle, src/
```

Copy [config.toml](config.toml) to `../projects/port.toml` and set an
available tool-capable model. Keep a clean checkpoint of the destination
and leave the source unchanged throughout the migration. Run these commands
from the Mundane checkout.

## Inspect the plan first

First verify the paths and grants. `--setup` creates the migration record
and prints the readable roots and report path without contacting a model.
If the paths are correct, resume with `--dry-run` to request a plan.

```sh
python -m mundane port --workspace ../projects --config ../projects/port.toml --source legacy --target replacement --name pilot --setup
python -m mundane port --workspace ../projects --config ../projects/port.toml --resume pilot --dry-run
```

For the supplied files, ask “Port Account to Java as ledger.Account,
implement the existing Ledger interface and preserve unsigned 32-bit
limits. Keep the Gradle setup unchanged.” For a separate UI migration, try
“Move the edit dialog from BX Motif to Qt Widgets. Keep the C++ backend
and preserve callback behavior.”

Press Enter to port tests and add missing coverage. Answer any questions,
one at a time. Check the proposed source files, targets, build definitions
and dependencies. For example, `legacy/account.cpp` belongs in sources
and `replacement/src/main/java/ledger/Account.java` in targets. The existing
`Ledger.java` is useful context. If the plan replaces it, enter
`revise Keep Ledger.java unchanged and implement its interface in Account.java`.
Use `exclude` followed by a component ID to omit it and see dependency gaps.
Enter `save`. No commands or project edits run during planning.

## Approve a component

```sh
python -m mundane port --workspace ../projects --config ../projects/port.toml --resume pilot
```

Enter `approve`, then choose `guided` and `file` in an interactive terminal.
Examine each diff. Type `yes` to apply it. Destination-wide approval also
requires a separate decision for dependency changes. Mundane conservatively
prompts for common build and package files, even for some changes that add
no dependencies. It also asks the model to declare dependencies. Check
unfamiliar build systems manually.

After review, decline to proceed to pause before the next component.
Run your own build or tests. To provide a failure, run the following command,
paste the log, and finish with a single dot on its own line.

```sh
python -m mundane port --workspace ../projects --config ../projects/port.toml --resume pilot --repair -
```

Use the previous resume command again to continue. Check the printed
`report.md` path for unresolved findings and unrun checks. A successful
CLI exit can still leave an incomplete migration.

## Optional verification

For a trusted CMake project with a configured build directory, add the
following table **before starting a new migration** to include baseline
results. Use the commands appropriate for your project.

```toml
[port.commands]
build = ["cmake", "--build", "build"]
test = { argv = ["ctest", "--test-dir", "build"], timeout_seconds = 120 }
```

Approval permits project code to run with your account's permissions.
Directory grants do not sandbox that code. For an unattended run, choose
`destination` only if you trust the approved scope. Use `--reapprove` on
resume to revisit deferred components in guided mode.

For SSH, use a [trusted host](../../docs/configuration.md#ssh-workspaces)
and add `--ssh` to each invocation. Omit the local `--workspace` argument
to use `ssh.workspace`. Keep the configuration on the client. Read the
[port reference](../../docs/PORT.md) for the full command policy and
interruption behavior.

## Offline examples

Run `python -B -m unittest discover -s tests -p test_port_pilots.py -v`
to replay both pilots using a scripted loopback model in disposable
workspaces. They check plans, generated files, reviews and recovery.
They do not invoke Java, C++, Gradle, CMake or Qt.

For controlled experiments, see the [optional real-model benchmarks](benchmarks/README.md).

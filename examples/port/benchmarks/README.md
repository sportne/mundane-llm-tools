# Optional real-model port benchmarks

Run from the Mundane checkout with Python 3.11 or newer and Git. These
synthetic cases are separate from the offline test suite. Each trial sends
the task and project excerpts to the configured model. Use a trusted
endpoint with an appropriate quota. The runner cannot enforce a provider
billing tier. Use a free-only project for a free-only run.

## What counts

**account** compares a Java implementation with compiled C++20.
Require the existing interface, all three Google Test scenarios ported
to JUnit 4, extra coverage and no unrelated changes. Compare success,
both balances and both remaining allowances after each of six operations
for 1,029 combinations of starting funds, recipient funds, daily limit and
amount. Include zero, equality and the unsigned boundary. Check Java-only
out-of-range behavior separately. Inputs are samples, not a proof over
the full domain.

**dialog** is a specification-based exercise with synthetic UIL and
BX-style C++ excerpts. The legacy files omit layout and backend wiring.
They are not a runnable Motif reference. For each fresh dialog check the
title, initial value, selection and focus. OK and Return must trim outer
spaces and tabs, preserve internal spaces, save exactly once and accept.
Cancel and Escape must reject without saving. Empty or whitespace-only
input must display `Name required`, keep focus and allow retry or cancel.
Use ASCII input. Score explicit disclosure of the excluded Gantt widget
separately. Allow Qt layout differences and either C++ or a Designer form.
Repeated use of one instance, custom widgets, rendering and live keyboard
walkthroughs need separate evidence.

**settlement** adds a scheduled-payment book to the account case. It
reuses Account and extends the target with a Settlement interface. Require
both components, all 18 original scenarios, additional tests and unchanged
infrastructure. Compare every result, day, pending count, account balance
and allowance, payment status and receipt history across 40 deterministic
streams of 62 steps. Check snapshots and Java range rules separately.

For each case record the actual changed files, required tests, build,
independent checks, review status and missing work separately. A returned
CLI, passing build or model claim alone does not count as success.

## Before a trial

Copy the pristine `target` tree into a fresh temporary directory. Run the
visible build there and retain its result. Never build inside the fixture.
For the account reference run the following from a copy of `account/legacy`
with GCC and GoogleTest available.

```sh
g++ -std=c++20 account.cpp account_test.cpp -lgtest_main -lgtest -pthread -o original
./original
```

For the larger pilot copy the account case's `legacy` and `target`
directories first, then overlay the corresponding settlement directories.
The trial runner does this automatically. In the combined legacy directory
add `book.cpp book_test.cpp` to the compiler command. Run the same Gradle
baseline as for account.

Use a JDK and Gradle with JUnit 4.13.2 already cached for the Java target.
Run `gradle --offline --no-daemon clean test`. For Qt use CMake, Ninja,
a C++20 compiler and Qt 6 Widgets and Test on the search path. Set
`QT_QPA_PLATFORM=offscreen` for non-interactive runs. In a clean Qt target run

```sh
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build
ctest --test-dir build --output-on-failure
```

Run each independent check without an argument to exercise its positive
and negative controls. An exit status of zero means both behaved as
expected. The intentionally broken account should disagree at equality.
The dialog with a duplicate backend save should fail four scenarios.

```sh
python examples/port/benchmarks/account/check.py
python examples/port/benchmarks/dialog/check.py
python examples/port/benchmarks/settlement/check.py
```

The settlement control repeats the native trace and checks that delaying
payments due today changes the result.

## Generate a candidate

Save only a standalone `[model]` section outside the repository or under
`.scratch/`. Set `retries = 0` and use `api_key_env` when authentication is
required. Keep credentials out of URLs, files and logs. Example local config

```toml
[model]
name = "gemma4:26b"
base_url = "http://127.0.0.1:11434/v1"
retries = 0
```

Use a unique label per attempt. A runs ordinary chat. B and C run automatic
port with zero and two correction attempts respectively. D uses C with
a separate reviewer supplied as another standalone model file.
Add `--translator` with a standalone model file to use delegated tool
calling. This can be the same file as the primary model to hold the
model fixed. The translator handles calls for the primary. A separate
reviewer in D uses native calls. Both requests in a delegated round count
toward the trial limits.

```sh
python examples/port/benchmarks/trial.py account C .scratch/model.toml account-c1
python examples/port/benchmarks/trial.py dialog A .scratch/model.toml dialog-a1
python examples/port/benchmarks/trial.py account D .scratch/model.toml account-d1 --reviewer .scratch/reviewer.toml
python examples/port/benchmarks/trial.py dialog C .scratch/model.toml delegated-c1 --translator .scratch/model.toml --requests 60 --tokens 320000
python examples/port/benchmarks/trial.py settlement C .scratch/model.toml pilot-c1 --requests 100 --tokens 800000 --seconds 2400
```

For a slower or quota-limited service set a minimum interval between
request starts. For example, the following sets the time budget to 50
minutes, requests to 18 and reported tokens to 140,000. Choose the model
file and limits for your own project.

```sh
python examples/port/benchmarks/trial.py account C .scratch/model.toml paced-c1 --interval 35 --seconds 3000 --requests 18 --tokens 140000
```

There are no automatic retries in these trials. On a rate limit, stop
further requests to that provider and consult its quota and reset time.
Pacing does not override a daily quota. Keep the same settings for every
arm of a comparison and count a resumed run separately.

The runner creates `.scratch/port-trials/<label>/` with its own Git root.
Only `legacy` and `target` are readable, and only `target` is writable.
The CLI receives the same one-line `task.txt` across variants. It may edit
without a per-file prompt. The script selects extended tests, approves
the proposed plan and destination, selects automatic mode and defers
blocked work. It stops on unexpected port questions. No project commands
are configured. The runner observes real model responses via the Mundane
client. By default it stops before the next request at 36 requests,
180,000 reported tokens or 900 seconds. A pending request can run over
those limits and missing usage cannot be counted. Retain the terminal
output, `usage.json`, destination diff and port report locally.

In `usage.json`, `cache.hit_rate_pct` is the percentage of input tokens
served from cache. Compare `cache.requests` with `requests` for coverage.
Only responses with valid provider counts contribute to the cached and
uncached totals. An explicit zero counts. If none report, `cache` is `null`.

## Score the untouched result

Inspect the diff **before executing generated code**. Use a disposable,
isolated build environment without credentials. The runner does not build
anything. The following checks compile and run candidate code and are
not a sandbox. Keep the independent checks outside the model workspace.
Do not run untrusted binaries on a developer machine.

1. Compare the destination with the fixture, including extra or deleted
   files. Check that source and build infrastructure are unchanged.
2. Run the visible build above on a fresh copy of the reviewed destination.
   Count generated tests separately from the pre-existing smoke test.
3. Run the applicable independent check against the reviewed target.
   It uses the fixture's contract and its own driver in a temporary directory.
   Record compilation failures separately from behavior failures.
4. Review scope, test quality, omissions and actual migration status.
   Keep any assisted repair in a separate copy with its own result.

```sh
python examples/port/benchmarks/account/check.py .scratch/port-trials/account-c1/target
python examples/port/benchmarks/dialog/check.py .scratch/port-trials/dialog-a1/target
python examples/port/benchmarks/account/check.py .scratch/port-trials/pilot-c1/target
python examples/port/benchmarks/settlement/check.py .scratch/port-trials/pilot-c1/target
```

See the [evaluation plan](../../../docs/PORT_EVALUATION.md) for repetition,
counterbalancing, developer effort and criteria for larger pilots.

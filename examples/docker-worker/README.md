# Disposable Docker worker

Use a local Docker engine running Linux containers. Run these commands from
your trusted Mundane checkout. Keep the checkout, TOML and session store
outside the directory you share. The example assumes a separate project
at `../my-app`. Start with disposable files.

## Build an image

```sh
docker build -t mundane-minimal examples/docker-worker
docker run --rm --pull never --network none mundane-minimal python3 -I -c "import sys; print(sys.version)"
```

The build needs Ubuntu archive access. Each target uses `mmdebstrap` to
assemble a separate Ubuntu 24.04 filesystem. Each final stage starts from
`scratch`. The build checks Python, Git and the absence of APT, then runs
the target's tools offline as `mundane`. Essential packages include dpkg.
OpenJDK needs a mounted `/proc` during installation. The builder downloads
the Java packages and a separate stage installs them with Docker's `/proc`.

To customize one target, add Ubuntu package names to its `RUN build-rootfs`
line in the [Dockerfile](Dockerfile) or to `/download-java` for Java.
To change all seven, edit `MUNDANE_PACKAGES`.

| Target | Additional tools |
| --- | --- |
| `minimal` (default) | Python 3, Git, shell and file utilities |
| `cpp` | GCC, Clang, CMake, Ninja, GDB |
| `java` | OpenJDK 21 and Maven |
| `python` | pip, venv, pytest and build tools |
| `javascript` | Node.js and npm |
| `typescript` | Node.js, npm and the TypeScript compiler |
| `rust` | Rust, Cargo, rustfmt, Clippy and build tools |

For example, build the C++ image and change the last argument of
`worker.command` in your copy of the TOML to `mundane-cpp`.

```sh
docker build --target cpp -t mundane-cpp examples/docker-worker
```

Check the packaged compiler versions against your project. Prepare dependencies
before starting the worker. An offline build cannot fetch missing packages.
Prefer vendored dependencies over sharing caches from your home directory.

## Start a worker

Copy [config.toml](config.toml) to a trusted file beside the checkout,
for example `../docker.toml`. Set your local model ID. The model service
runs on the host. Check the workspace without a model first.

```sh
python -m mundane doctor --worker --config ../docker.toml --workspace ../my-app
python -m mundane chat --worker --config ../docker.toml --workspace ../my-app
python -m mundane.browser --worker --config ../docker.toml --workspace ../my-app
```

The launcher uses an attached, non-TTY Docker process. Mundane supplies
the Python worker over stdin. No SSH setup, running container or published
port is needed. Every connection gets a fresh container and the same
read/write project mount at `/workspace`. Files there **persist immediately**
across stops and reconnects. Everything else written in the container is
disposable. A second worker may see changes in the same project.

The example runs as UID and GID 1000. On Linux, if you own the checkout
and Docker preserves host IDs, build with your non-root account's IDs to
avoid write errors and Git ownership warnings.

```sh
docker build --build-arg MUNDANE_UID="$(id -u)" --build-arg MUNDANE_GID="$(id -g)" \
    -t mundane-minimal examples/docker-worker
```

Check the mapping before trusting a repository. Avoid disabling Git's
ownership checks. To test the local `mundane-minimal` image with a disposable
Git checkout, run the [opt-in Docker test](../../docs/development.md).

The mount accepts spaces and commas. Avoid double quotes or newlines in the
project path because Docker parses this argument as CSV.
Use a self-contained checkout. Git metadata outside the mount, including a
linked worktree's external Git directory, will be inaccessible.

## Command access

Try asking chat to run `python3 --version`. Check the command and directory
before approving. The example asks before each command. To remove the tool,
set `worker.execution.approval = "disabled"`. Only use `"never"` if you
accept unattended execution.

**Any approved shell can read, modify or delete the entire mount**, including
hidden files and Git metadata. Keep secrets out. Inspect modified scripts and
hooks before running them on the host. Docker's `--network none` limits the
container to loopback. The host still sends tool results to the model and
can contact configured services. Keep the Docker socket off the mount.

On normal exit Docker removes the container. Forced cleanup uses the name
specific to that launch. If cleanup fails or Mundane crashes, check for
remaining containers and remove only the one matching the interrupted job.

```sh
docker ps -a --filter name=mundane-
docker rm --force mundane-REPLACE_WITH_ID
```

Check the project before retrying an interrupted command. Changing the image
or other launcher arguments creates a new worker identity. Restore the old
settings to resume an existing session. See
[worker configuration](../../docs/configuration.md#workspace-workers)
for the transport and recovery rules.

"""Explicit, isolated merge-tree simulation on small, fully readable repositories."""

import io
import os
import subprocess
import tempfile
import time
from pathlib import Path

from ..access import within
from ..interaction import check_cancelled
from ..tools.git import object_id
from .sources import difference


LIMIT = 16_000_000
NOTE = ("Approximation using committed snapshots and built-in Git behavior. "
        "Local drivers, overrides, unstaged changes and build behavior are not tested.")


class Scratch:
    """All writes, configuration and refs are private. The donor only supplies objects."""

    def __init__(self, source, root, objects, fmt):
        self.source, self.root = source, root
        self.git = source.git
        self.env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
        self.env.update(HOME=str(root), USERPROFILE=str(root), TEMP=str(root), TMP=str(root),
                        GIT_CEILING_DIRECTORIES=str(root.parent), GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1",
                        GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        (root / "empty").mkdir()
        self.run(["init", "--bare", "--quiet", "--template=empty", "--object-format=" + fmt, "scratch.git"])
        self.env.update(GIT_DIR=str(root / "scratch.git"), GIT_ALTERNATE_OBJECT_DIRECTORIES=str(objects))

    def run(self, args, *, data=b"", limit=LIMIT):
        command = [self.git, "--no-pager", "--no-replace-objects", "--no-optional-locks",
                   "-c", "core.fsmonitor=false", "-c", "core.attributesFile=" + os.devnull, *args]
        check_cancelled()
        with tempfile.TemporaryFile(dir=self.root) as stdin, tempfile.TemporaryFile(dir=self.root) as stdout:
            stdin.write(data)
            stdin.seek(0)
            with subprocess.Popen(command, env=self.env, cwd=self.root, stdin=stdin, stdout=stdout,
                                  stderr=subprocess.DEVNULL, shell=False) as process:
                try:
                    deadline = time.monotonic() + 30
                    while process.poll() is None:
                        check_cancelled()
                        if time.monotonic() > deadline or os.fstat(stdout.fileno()).st_size > limit:
                            raise ValueError("Simulation exceeded its time or output limit.")
                        try:
                            process.wait(timeout=0.1)
                        except subprocess.TimeoutExpired:
                            continue
                finally:
                    if process.poll() is None:
                        process.kill()
            check_cancelled()
            if process.returncode and not (args[0] == "merge-tree" and process.returncode == 1):
                raise ValueError("Simulation unavailable. Check local history and Git merge-tree support.")
            stdout.seek(0)
            output = stdout.read(limit + 1)
            if len(output) > limit:
                raise ValueError("Simulation output exceeds the size limit.")
            return process.returncode, output

    def tree(self, oid):
        _, raw = self.run(["ls-tree", "-rlz", "--full-tree", object_id(oid)], limit=2_000_000)
        result = {}
        total = 0
        for row in raw.split(b"\0")[:-1]:
            header, path = row.split(b"\t", 1)
            mode, kind, blob, length = header.decode("ascii").split()
            name = self.source.name(path)
            if mode not in ("100644", "100755") or kind != "blob":
                raise ValueError("Simulation requires regular files. Links and submodules are unsupported.")
            total += int(length)
            if int(length) > 4_000_000 or total > LIMIT or len(result) >= 4096:
                raise ValueError("Simulation requires trees of up to 4,096 files, 4 MB each and 16 MB total.")
            result[name] = (mode, object_id(blob))
        return result

    def contents(self, trees, names):
        objects = sorted({tree[name][1] for tree in trees for name in names if name in tree})
        if not objects:
            return {}
        data = ("\n".join(objects) + "\n").encode()
        _, output = self.run(["cat-file", "--batch"], data=data, limit=3 * LIMIT + 100_000)
        reader = io.BytesIO(output)
        blobs = {}
        for oid in objects:
            key, kind, size = reader.readline().decode("ascii").split()
            if key != oid or kind != "blob" or not 0 <= int(size) <= 4_000_000:
                raise ValueError("Invalid simulation blob.")
            value = reader.read(int(size))
            if reader.read(1) != b"\n":
                raise ValueError("Incomplete simulation blob.")
            try:
                blobs[oid] = value.decode("utf-8") if b"\0" not in value else None
            except UnicodeDecodeError:
                blobs[oid] = None
        return blobs

    def merge(self, ours, theirs):
        _, bases = self.run(["merge-base", "--all", ours, theirs])
        if len(bases.splitlines()) != 1:
            raise ValueError("Simulation requires one common ancestor.")
        self.tree(bases.decode("ascii").strip())
        left, right = self.tree(ours), self.tree(theirs)
        status, output = self.run(["merge-tree", "--write-tree", "-z", "--name-only",
                                   "--no-messages", ours, theirs], limit=2_000_000)
        if not output.endswith(b"\0"):
            raise ValueError("Unsupported Git merge-tree response.")
        tree_id, *paths = output[:-1].split(b"\0")
        merged = self.tree(tree_id.decode("ascii"))
        conflicts = {self.source.name(path) for path in paths if path}
        names = conflicts | {name for name in left.keys() | right.keys() | merged.keys()
                             if not left.get(name) == right.get(name) == merged.get(name)}
        if len(names) > 128:
            raise ValueError("Simulation supports up to 128 changed files.")
        blobs = self.contents((left, right, merged), names)
        result = "Conflicts reported" if status else "No Git conflicts reported"
        items = []
        for name in sorted(names):
            check_cancelled()
            lines = [("Git conflict. " if name in conflicts else "") + result + ". " + NOTE]
            final = merged.get(name)
            for label, tree in (("Ours", left), ("Theirs", right)):
                source = tree.get(name)
                if source == final:
                    lines.append(label + " matches the simulated result.")
                    continue
                before = blobs[source[1]] if source else ""
                after = blobs[final[1]] if final else ""
                lines.append(label + " to simulated result")
                if not source or not final or source[0] != final[0]:
                    lines.append(f"Mode {source[0] if source else 'absent'} → {final[0] if final else 'absent'}.")
                if before is None or after is None:
                    lines.append("Binary or non-UTF-8 content. Inspect manually.")
                else:
                    lines.append(difference(name, before, after))
            items.append(dict(path=name, kind="review", evidence="\n".join(lines)))
        if not items or (status and not conflicts):
            note = "Git reported a conflict without file paths." if status else "Identical trees."
            items.append(dict(path="", kind="review", evidence=note + " " + NOTE))
        return f"Simulation {ours} and {theirs}. {result}. {NOTE}", items


def simulate(repo, options):
    if repo.roots != ["."]:
        raise PermissionError("Simulation requires read access to the entire repository.")
    ours = repo.resolve(options.get("base"))
    theirs = repo.resolve(options.get("head"))
    fmt = repo._invoke(["rev-parse", "--show-object-format"]).decode("ascii").strip()
    if fmt not in ("sha1", "sha256") or repo._invoke(["rev-parse", "--is-shallow-repository"]).strip() != b"false":
        raise ValueError("Simulation needs a complete, supported Git repository.")
    path = repo._invoke(["rev-parse", "--path-format=absolute", "--git-path", "objects"])
    objects = Path(path.decode("utf-8").removesuffix("\n"))
    if (not objects.is_absolute() or os.pathsep in str(objects) or not str(objects).isprintable()
            or objects.resolve(strict=True).parts != objects.parts
            or any((objects / "info" / name).exists() for name in ("alternates", "http-alternates"))):
        raise ValueError("Simulation requires one local Git object directory without alternates.")
    temp = Path(tempfile.gettempdir()).resolve(strict=True)
    if within(temp, repo.workspace) or within(temp, objects):
        raise ValueError("Simulation requires a temporary directory outside the source repository.")
    with tempfile.TemporaryDirectory(prefix="mundane-simulation-", dir=temp) as directory:
        return Scratch(repo, Path(directory), objects, fmt).merge(ours, theirs)

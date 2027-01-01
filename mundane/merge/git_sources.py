"""Read scoped commit or index snapshots, never checking out or merging files."""

import hashlib
import io
import stat
from collections import Counter
from dataclasses import replace
from pathlib import Path

from ..access import relative_path
from ..interaction import check_cancelled
from ..tools import MAX_FILE_BYTES, text_file
from ..tools.git import WorkingTree, object_id, pathspecs
from .proposals import conflict_blocks
from .sources import difference


REGULAR = ("100644", "100755")


def blob_size(header, oid):
    fields = header.decode("ascii").split()
    if len(fields) != 3 or fields[:2] != [oid, "blob"] or not fields[2].isdecimal():
        raise ValueError("Missing or invalid Git blob.")
    return int(fields[2])


def read_blobs(objects, output):
    """Decode Git's length-prefixed --batch records, including arbitrary binary data."""
    reader = io.BytesIO(output)
    blobs = {}
    for oid in objects:
        check_cancelled()
        size = blob_size(reader.readline(), oid)
        if size > MAX_FILE_BYTES:
            raise ValueError("Unexpected oversized Git blob.")
        value = reader.read(size)
        if reader.read(1) != b"\n":
            raise ValueError("Incomplete Git blob.")
        try:
            blobs[oid] = None if b"\0" in value else value.decode("utf-8")
        except UnicodeDecodeError:
            blobs[oid] = None
    if reader.read(1):
        raise ValueError("Unexpected Git batch output.")
    return blobs


class Source(WorkingTree):
    def __init__(self, access, source):
        self.source = relative_path(source or ".").as_posix()
        root = access.workspace / self.source
        if root.resolve(strict=True).parts != root.parts:
            raise PermissionError("Use the actual repository path, without links.")
        super().__init__(replace(access, workspace=root))
        if not (root / ".git").exists() or self.run("prefix").strip():
            raise ValueError("Select a Git repository root.")
        self.scope = pathspecs(self.roots)
        self.remaining = 16_000_000

    def resolve(self, ref):
        if not ref:
            raise ValueError("Supply a local branch, tag or commit ID.")
        return object_id(self.run("resolve", ref=ref).strip())

    def parents(self, commit):
        # Inspect the actual parent headers. A shallow history boundary is
        # not a root commit, even when a revision walk stops there.
        raw = self._invoke(["cat-file", "commit", object_id(commit)])
        headers = raw.partition(b"\n\n")[0].split(b"\n")
        return [object_id(line[7:].decode("ascii")) for line in headers if line.startswith(b"parent ")]

    def name(self, raw):
        name = raw.decode("utf-8")
        if self.paths(name) != [name] or name == ".":
            raise PermissionError("Unsupported Git path.")
        if self.workspace / name == self.access.trace:
            raise PermissionError("Active trace is unavailable to merge tools.")
        return name

    def changes(self, before, after):
        flags = ["--raw", "-z", "--no-abbrev", "--no-renames", "--no-ext-diff",
                 "--no-textconv", "--ignore-submodules=none"]
        if after is None:
            args = ["diff", "--cached", *flags, object_id(before)]
        else:
            trees = [object_id(before), object_id(after)] if before else ["--root", object_id(after)]
            args = ["diff-tree", "-r", "--no-commit-id", *flags, *trees]
        raw = self._invoke([*args, "--", *self.scope])
        if raw.count(b"\0") > 256:
            raise ValueError("More than 128 changed paths. Narrow the readable scope.")
        records = iter(raw.split(b"\0")[:-1])
        result = {}
        for header in records:
            old, new, left, right, status = header.decode("ascii").removeprefix(":").split()
            name = self.name(next(records))
            if status != "U":
                result[name] = ((old, left), (new, right))
        return result

    def contents(self, groups):
        """Read each regular blob once per batch, charging every use against the budget."""
        counts = Counter(object_id(oid) for entries in groups for mode, oid in entries if mode in REGULAR)
        if not counts:
            return {}
        data = ("\n".join(counts) + "\n").encode()
        headers = self._invoke(["cat-file", "--batch-check"], data)
        objects = []
        for oid, header in zip(counts, headers.splitlines(), strict=True):
            size = blob_size(header, oid)
            if size <= MAX_FILE_BYTES:
                self.consume(size * counts[oid])
                objects.append(oid)
        if not objects:
            return {}
        data = ("\n".join(objects) + "\n").encode()
        return read_blobs(objects, self._invoke(["cat-file", "--batch"], data))

    def consume(self, size):
        self.remaining -= size
        if self.remaining < 0:
            raise ValueError("Source snapshots exceed 16 MB. Narrow the readable scope.")

    def working(self, name):
        try:
            path = self.access.check_read(name)
            if path.parts != (self.workspace / name).parts:
                return None
            text = text_file(path)
        except (OSError, ValueError):
            return None
        self.consume(len(text.encode("utf-8")))
        return text

    def heads(self):
        # rev-parse MERGE_HEAD alone may silently select the first of several
        # heads. Inspect the operation metadata in this linked worktree only.
        gitdir = Path(self._invoke(["rev-parse", "--absolute-git-dir"]).decode().removesuffix("\n"))
        for marker in ("rebase-apply", "rebase-merge", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
            if (gitdir / marker).exists():
                raise ValueError("Rebase, cherry-pick and revert operations are not ordinary merges.")
        try:
            path = gitdir / "MERGE_HEAD"
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 66:
                raise ValueError("Expected one incoming merge head. Multi-head merges are unsupported.")
            with path.open("rb") as stream:
                incoming = stream.read(67).decode("ascii").rstrip("\r\n")
        except OSError:
            raise ValueError("No ordinary Git merge in progress. Check MERGE_HEAD.") from None
        return [self.resolve("HEAD"), self.resolve(object_id(incoming))]

    def stages(self, path=None):
        scope = pathspecs(self.paths(path)) if path else self.scope
        data = self._invoke(["ls-files", "-u", "-z", "--", *scope])
        result = {}
        for row in data.split(b"\0")[:-1]:
            fields, raw = row.split(b"\t", 1)
            mode, oid, stage = fields.decode("ascii").split()
            name = self.name(raw)
            result.setdefault(name, {})[stage] = [mode, object_id(oid)]
            if len(result) > 128:
                raise ValueError("More than 128 conflicts. Narrow the readable scope.")
        return result


def content(blobs, entry):
    mode, oid = entry
    if mode == "000000":
        return ""
    return blobs.get(oid) if mode in REGULAR else None


def snapshots(blobs, path, pair):
    check_cancelled()
    left, right = pair
    before, after = content(blobs, left), content(blobs, right)
    if before is None or after is None:
        return "Binary, non-UTF-8, oversized or non-regular entry. Review manually.", None, None
    diff = difference(path, before, after)
    if left[0] != right[0]:
        diff = f"Mode {left[0]} → {right[0]}. Structural change requires a decision.\n" + diff
    return diff, before, after


def transfer_item(blobs, name, pair):
    diff, before, after = snapshots(blobs, name, pair)
    item = dict(path=name, evidence=diff, kind="decision")
    if pair[0][0] == "000000" and pair[1][0] == "100644" and after is not None:
        item.update(kind="transfer", before=None, after=after, create=True,
                    evidence="New regular text file.\n" + difference(name, "", after))
    elif before is not None and after is not None and pair[0][0] == pair[1][0]:
        item.update(kind="transfer", before=before, after=after)
    return item


def transfer(repo, options):
    head = repo.resolve(options.get("head"))
    if options["mode"] == "compare":
        base = repo.resolve(options.get("base"))
        title = f"Net comparison {base} → {head}. Intermediate changes may cancel."
    else:
        parents = repo.parents(head)
        choice = options.get("parent") or ""
        if len(parents) > 1 and not choice:
            raise ValueError("Select a parent number for the merge commit.")
        if choice and choice not in {str(i + 1) for i in range(len(parents))}:
            raise ValueError("Invalid commit parent number.")
        base = parents[int(choice or 1) - 1] if parents else None
        title = f"Commit {head} from {base or 'empty tree'}"
    changes = repo.changes(base, head)
    blobs = repo.contents(changes.values())
    return title, [transfer_item(blobs, name, pair) for name, pair in changes.items()]


def series(repo, options):
    """Walk exactly one consecutive parent chain, including both selected commits."""
    first = repo.resolve(options.get("base"))
    last = repo.resolve(options.get("head"))
    commit = last
    chain = []
    while True:
        if len(chain) >= 32:
            raise ValueError("Select at most 32 consecutive commits.")
        parents = repo.parents(commit)
        if len(parents) > 1:
            raise ValueError("A consecutive series cannot include a merge commit.")
        parent = parents[0] if parents else None
        chain.append((parent, commit))
        if commit == first:
            break
        if not parent:
            raise ValueError("First commit must precede the last on the same linear history.")
        commit = parent

    paths = {}
    for number, (parent, commit) in enumerate(reversed(chain), 1):
        for name, pair in repo.changes(parent, commit).items():
            paths.setdefault(name, []).append((number, commit, pair))
            if len(paths) > 128:
                raise ValueError("More than 128 series paths. Narrow the readable scope.")
    # Charge both the net comparison and each step where we show separate evidence.
    net = {name: (steps[0][2][0], steps[-1][2][1]) for name, steps in paths.items()}
    pairs = [pair for pair in net.values() if pair[0] != pair[1]]
    for steps in paths.values():
        if len(steps) > 1:
            pairs.extend(pair for _, _, pair in steps)
    blobs = repo.contents(pairs)
    items = []
    for name, steps in paths.items():
        check_cancelled()
        left, right = net[name]
        if left == right:
            item = dict(path=name, kind="review", evidence="No net change. Later steps reverted the change.")
        else:
            item = transfer_item(blobs, name, (left, right))
        item["steps"] = [dict(number=n, commit=oid) for n, oid, pair in steps]
        parts = ["Net result\n" + item["evidence"]]
        for number, commit, pair in steps:
            delta = snapshots(blobs, name, pair)[0] if len(steps) > 1 else "Same as net result."
            parts.append(f"Step {number} of {len(chain)} {commit}\n{delta}")
        item["evidence"] = "\n".join(parts)
        items.append(item)
    return f"Series {first} → {last} ({len(chain)} consecutive commits, inclusive)", items


def review(repo, options):
    head = repo.resolve(options.get("head"))
    if options["mode"] == "branches":
        ours = repo.resolve(options.get("base"))
        bases = repo.run("merge-base", commits=(ours, head)).splitlines()
        if len(bases) != 1:
            raise ValueError("Multiple best common ancestors. Select an explicit comparison instead.")
        base = object_id(bases[0])
        title = f"Branch interactions {ours} and {head} from {base}. Mergeability unknown."
        sides = [("Base to ours", base, ours), ("Base to theirs", base, head)]
    else:
        parents = repo.parents(head)
        if len(parents) != 2:
            raise ValueError("Select a two-parent merge commit.")
        title = f"Merge {head} of {parents[0]} and {parents[1]}"
        sides = [("First parent to merge", parents[0], head), ("Second parent to merge", parents[1], head)]
    items = {}
    for label, left, right in sides:
        changes = repo.changes(left, right)
        blobs = repo.contents(changes.values())
        for name, pair in changes.items():
            item = items.setdefault(name, dict(path=name, evidence="", kind="review"))
            item["evidence"] += label + "\n" + snapshots(blobs, name, pair)[0] + "\n"
    return title, list(items.values())


def guard(repo, heads, stages, working):
    return dict(source=repo.source, heads=heads, stages=stages,
                digest=hashlib.sha256(working.encode("utf-8")).hexdigest())


def active(repo):
    heads = repo.heads()
    conflicts = repo.stages()
    blobs = repo.contents(stages.values() for stages in conflicts.values())
    items = []
    for name, stages in conflicts.items():
        check_cancelled()
        path = (Path(repo.source) / name).as_posix()
        working = repo.working(name)
        item = dict(path=path, kind="decision")
        notes = []
        for stage, label in (("1", "base"), ("2", "ours"), ("3", "theirs")):
            if stage not in stages:
                notes.append(f"Missing {label} stage.")
                continue
            value = content(blobs, stages[stage])
            if value is not None:
                item[label] = value
            else:
                notes.append(f"Unsupported {label} entry.")
        if len({mode for mode, _ in stages.values()}) != 1:
            notes.append("File modes differ.")
        if working is None:
            notes.append("Missing or unsupported working file.")
        else:
            item["working"] = working
            try:
                if not conflict_blocks(working):
                    notes.append("Conflict markers absent. Confirm any manual resolution.")
            except ValueError as error:
                notes.append(str(error))
        if not notes:
            item.update(kind="conflict", guard=guard(repo, heads, stages, working))
        item["evidence"] = (" ".join(notes) or "Unmerged base, ours, theirs and current working file.")
        items.append(item)
    # A resolution identical to HEAD is invisible in a one-sided cached diff.
    # Compare both sides, keeping all stage-zero entries read-only.
    staged_diffs = {}
    for label, head in zip(("HEAD", "Incoming"), heads):
        for name, pair in repo.changes(head, None).items():
            if name not in conflicts:
                staged_diffs.setdefault(name, []).append((label, pair))
    blobs = repo.contents(pair for changes in staged_diffs.values() for _, pair in changes)
    for name, changes in staged_diffs.items():
        parts = []
        for label, pair in changes:
            diff, _, staged = snapshots(blobs, name, pair)
            parts.append(label + " to staged result\n" + diff)
        working = repo.working(name)
        if working is None or staged is None:
            extra = "Working comparison unavailable."
        else:
            extra = difference(name, staged, working) or "Working file matches index."
        items.append(dict(path=(Path(repo.source) / name).as_posix(), kind="review",
                          evidence="\n".join(parts) + "\nStaged to working file\n" + extra))
    if repo.heads() != heads or repo.stages() != conflicts:
        raise ValueError("Merge state changed during collection. Refresh the plan.")
    if not items:
        items.append(dict(path="", kind="review", evidence="No unmerged entries or staged differences "
                          "from either parent in the readable scope. Git merge still pending."))
    return f"Active merge {heads[0]} with {heads[1]} ({len(conflicts)} readable conflicts)", items


def check_guard(access, item):
    expected = item["guard"]
    repo = Source(access, expected["source"])
    name = relative_path(item["path"]).relative_to(repo.source).as_posix()
    working = repo.working(name)
    if working is None or expected != guard(repo, repo.heads(), repo.stages(name).get(name), working):
        raise ValueError("Merge state or working file changed. Refresh the plan before saving.")


def collect_git(access, options):
    repo = Source(access, options.get("source") or ".")
    mode = options.get("mode")
    if mode == "active":
        return active(repo)
    if mode in ("commit", "compare"):
        return transfer(repo, options)
    if mode == "series":
        return series(repo, options)
    if mode == "simulate":
        from .simulation import simulate
        return simulate(repo, options)
    if mode in ("branches", "merged"):
        return review(repo, options)
    raise ValueError("Choose a supported source mode.")

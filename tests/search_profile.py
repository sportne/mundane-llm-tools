"""Profile local Chat searches without a model or a saved session.

Run from the checkout with python -B -S -m tests.search_profile.
Timings are diagnostic. Only search results are checked for correctness.
"""

import json
import math
import statistics
import subprocess
from collections import defaultdict
from time import perf_counter
from types import SimpleNamespace

from mundane import interaction
from mundane.access import Access
from mundane.agent import execute_tool
from mundane.browser.operations import Operations
from mundane.diagnostics import Diagnostics
from mundane.tools.filesystem import chat_tools
from mundane.tools.git import git_environment
from tests.scratch import scratch_workspace


def fixture(root):
    for i in range(100):
        folder = root / f"folder{i}"
        folder.mkdir()
        for j in range(10):
            (folder / f"code{j}.txt").write_text("line of code\n" * 60)
    (root / ".gitignore").write_text("build/\n")
    for args in (["init", "-q"], ["add", "-f", "folder1/code1.txt"]):
        subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=root,
                       env=git_environment(), check=True)
    for i in range(1000):
        (root / "build" / str(i)).mkdir(parents=True)
    (root / "build/1/ignored.txt").write_text("profile needle")


def timed(function, samples):
    def measure(*args, **kwargs):
        start = perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            samples.append(1000 * (perf_counter() - start))
    return measure


def profile(root):
    access = Access(root, (root,), (), None)
    tools = chat_tools(access)
    search = tools["search_text"]
    ui = Operations(SimpleNamespace(diagnostics=Diagnostics()))
    ui.enqueue(dict(action="chat", question="Search", revision=0))
    ui.schemas = [tool.schema() for tool in tools.values()]
    ui.current = [{"role": "user", "content": "x" * 180000}]
    git, checks, progress = [], [], []
    search.git._invoke = timed(search.git._invoke, git)
    search.git.check_worktree = timed(search.git.check_worktree, checks)
    ui.progress = timed(ui.progress, progress)
    paths = dict(tracked="folder1/code1.txt", untracked="folder1/code2.txt", folder="folder1", root=".")
    rows = defaultdict(list)
    with interaction.using(ui, ui.stop):
        for i in range(21):
            for label in (paths if i % 2 else reversed(paths)):
                git.clear()
                checks.clear()
                progress.clear()
                raw = json.dumps(dict(query="profile needle", path=paths[label]))
                start = perf_counter()
                _, result = execute_tool(search, access, raw, "sample", ui.diagnostics, live=True)
                total = 1000 * (perf_counter() - start)
                if result != "working tree\n(no lines)":
                    raise AssertionError(f"Unexpected {label} search result")
                if i:
                    rows[label].append((total, len(git), sum(git), sum(checks), sum(progress)))

        # A subsequent scan must see new content without refreshing the tools.
        (root / paths["tracked"]).write_text("profile needle")
        args = search.validate(dict(query="profile needle", path=paths["tracked"]))
        if search.execute(access, args) != "working tree\nfolder1/code1.txt:1: profile needle":
            raise AssertionError("Tracked file edit was missed")

    print("20 samples per scope, ms except calls. Phase columns are independent medians.")
    print("scope         median     p95   calls     Git   scope check   UI progress")
    for label, samples in rows.items():
        total, calls, git_ms, check_ms, ui_ms = map(statistics.median, zip(*samples))
        p95 = sorted(samples)[math.ceil(.95 * len(samples)) - 1][0]
        print(f"{label:12} {total:7.1f} {p95:7.1f} {calls:7.0f} {git_ms:7.1f} {check_ms:13.1f} {ui_ms:13.1f}")


if __name__ == "__main__":
    with scratch_workspace() as workspace:
        fixture(workspace)
        profile(workspace)

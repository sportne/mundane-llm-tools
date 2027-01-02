"""Prepare the workspace on the machine that holds the files.

The CLI and temporary worker use the same registrations, repository
instructions and pinned revisions. Only plain setup data crosses the pipes.
The repository and filesystem handles stay on the execution host.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from .access import Access
from .tools import text_file
from .tools.filesystem import chat_tools
from .tools.git import Repository
from .tools.review import review_tools
from .tools.snapshot import LOCAL_MODES, LocalRepository


class WorkspaceError(Exception):
    """Stop the turn when continuing a batch could use the wrong state."""


@dataclass
class Workspace:
    """Pair the tools offered to the model with the context they execute against.

    Local chat passes Access to its tools. Commit review passes a Repository
    pinned to the requested revisions. Remote workspaces keep both on the worker.
    """

    access: Access
    tools: dict
    context: object
    guidance: str = ""
    base: str = ""
    head: str = ""
    changed: str = ""
    remote: object = None
    local_mode: str = ""
    snapshot_base: str = ""


@contextmanager
def open_local_review(access, mode):
    if mode not in LOCAL_MODES:
        raise ValueError("Unknown local review comparison.")
    scratch = Path(gettempdir()).resolve()
    if scratch.is_relative_to(access.workspace):
        raise ValueError("Set the system temporary directory outside the workspace for local review.")
    with TemporaryDirectory(prefix="mundane-review-", dir=scratch) as storage:
        repo = LocalRepository(access, mode, storage)
        changed = repo.diff(names=True)
        guidance = repo.read("base", "AGENTS.md", optional=True) if changed and repo.roots == ["."] else ""
        yield Workspace(access, review_tools(local=True), repo, guidance, repo.base, repo.head, changed,
                        local_mode=mode, snapshot_base=repo.base_tree)


def prepare(access, base=None, head=None, *, merge_base=False):
    if base is not None:
        repo = Repository(access, base, head, merge_base=merge_base)
        changed = repo.diff(names=True)
        guidance = ""
        if changed and repo.roots == ["."]:
            guidance = repo.read("base", "AGENTS.md", optional=True)
        return Workspace(access, review_tools(), repo, guidance, repo.base, repo.head, changed)

    try:
        guidance = text_file(access.check_read("AGENTS.md"))[:8000]
    except (OSError, ValueError):
        guidance = ""
    return Workspace(access, chat_tools(access), access, guidance)

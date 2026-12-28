"""Select the project trees and the operations available in a port stage."""

from dataclasses import replace
from pathlib import Path

from ..access import directory, protected, within
from ..tools import tool_map
from ..tools.filesystem import FileInfo, FindFiles, ListDirectory, ReadFile, SearchText
from ..workspace import Workspace


def project_root(access, name, option):
    path = Path(name)
    if path.anchor and not path.is_absolute():
        raise ValueError(f"Use an absolute or workspace-relative path for {option}.")
    root = directory(access.workspace / path, option)
    if not within(root, access.workspace) or protected(path) or protected(root):
        raise PermissionError(f"{option} must be inside the workspace and outside protected directories.")
    return root


def resolve_roots(access, source, target):
    """Compare the actual directories, including after following links."""
    source = project_root(access, source, "--source")
    target = project_root(access, target, "--target")
    if within(source, target) or within(target, source):
        raise ValueError("The source and target directories must not overlap.")
    return source, target


def intersect(grants, root):
    """Clip broad grants to this tree and retain explicit grants beneath it."""
    paths = {}
    for grant in grants:
        if within(root, grant):
            paths[root.parts] = root
        elif within(grant, root) and not protected(grant):
            paths[grant.parts] = grant
    return tuple(paths.values())


def prepare(access, source, target, *, stage):
    source, target = resolve_roots(access, source, target)
    source_reads = intersect(access.readable, source)
    target_reads = intersect(access.readable, target)
    if not source_reads or not target_reads:
        raise PermissionError("Port requires read access in both the source and target directories.")
    scoped = replace(access, readable=source_reads + target_reads,
                     writable=intersect(access.writable, target))
    return Workspace(scoped, read_tools(stage), scoped)


def read_tools(stage):
    """Both sides of an SSH connection use this same read-only registry.

    Only the trusted migration controller requests approved writes and
    commands. Neither operation is exposed as an ordinary workspace read.
    """
    if stage not in ("planning", "conversion", "review", "repair", "baseline"):
        raise ValueError(f"Unknown port stage: {stage}")
    find = FindFiles(None)
    find.description = "Find files by glob, including Git-ignored files. Start at result 1."
    search = SearchText(None)
    search.description = "Find literal text in UTF-8 files up to 4 MB, including Git-ignored files. Start at match 1."
    return tool_map([ListDirectory(None), find, FileInfo(), ReadFile(), search])

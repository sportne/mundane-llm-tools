"""Checkpoint each completed step. Scope and lock saved plans like chat sessions."""

import json
import re
import time
import uuid
from contextlib import contextmanager

from .. import session_store as storage
from ..access import SESSION_DIR


def folder(access):
    if access.ssh_host and not access.config:
        raise ValueError("Remote Merge requires a local configuration.")
    parent = access.session_dir if access.config else access.workspace / SESSION_DIR
    return parent / "merges"


def scope(access):
    identity = [str(access.workspace), sorted(str(p) for p in access.readable)]
    if access.ssh_host:
        identity.extend([access.ssh_host, type(access.workspace).__name__])
    return identity


SUMMARY = ("version", "id", "scope", "title", "updated")


def encode(record):
    # One atomic JSON document. Keep its small catalog fields on the first
    # line so opening a browser never loads the patches of every saved plan.
    header = {name: record[name] for name in SUMMARY}
    header["receipts"] = [item["target"] for item in record["items"] if item.get("receipt")]
    body = {k: v for k, v in record.items() if k not in header}
    return json.dumps(header, ensure_ascii=False).encode()[:-1] + b",\n" + json.dumps(
        body, ensure_ascii=False).encode()[1:]


def validate(record):
    """Reject incomplete checkpoints before displaying advice or resuming a save."""
    def fields(obj, *keys):
        return isinstance(obj, dict) and all(isinstance(obj.get(key), str) for key in keys)

    def paths(value):
        return isinstance(value, list) and all(isinstance(path, str) for path in value)

    items = record.get("items")
    checks = record.get("checks", [])
    if (not fields(record, "mode", "instructions", "directory")
            or not isinstance(items, list) or not items or not isinstance(checks, list)):
        raise ValueError("Invalid merge plan. Check the saved data.")
    if not paths(record.get("donors")) or not paths(record.get("inputs")):
        raise ValueError("Invalid merge input paths.")
    for check in checks:
        if not fields(check, "name", "status", "output") or not paths(check.get("files", [])):
            raise ValueError("Invalid check in saved merge plan.")
    for item in items:
        if (not fields(item, "kind", "status", "path", "target", "evidence")
                or any(not isinstance(item.get(k, ""), str) for k in ("analysis", "answer", "diff", "proposed"))
                or "receipt_method" in item and not fields(item, "receipt_method", "previous")
                or any(item.get(k) is not None and not isinstance(item[k], str)
                       for k in ("before", "after", "original", "snapshot", "receipt", "interrupted"))
                or "custom_draft" in item and not isinstance(item["custom_draft"], bool)
                or item["target"] and "snapshot" not in item
                or item["kind"] == "conflict" and not fields(item.get("guard"), "source", "digest")
                or item["status"] in ("proposed", "saving") and (
                    not fields(item, "proposed", "diff") or "original" not in item)):
            raise ValueError("Invalid change in saved merge plan.")


def load(access, key, *, summary=False):
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("Invalid merge plan ID.")
    path = folder(access) / key / "plan.json"
    storage.check_file(path)
    if path.stat().st_size > 32_000_000:
        raise ValueError("Oversize merge plan.")
    with path.open("rb") as stream:
        first = stream.readline(128_000) if summary else b""
        if first.endswith(b",\n"):
            record = json.loads(first[:-2] + b"}")
        else:
            record = json.loads(first + stream.read())
    if (not isinstance(record, dict) or type(record.get("version")) is not int or record["version"] != 1
            or record.get("id") != key or record.get("scope") != scope(access)
            or not isinstance(record.get("title"), str) or not isinstance(record.get("receipts", []), list)
            or type(record.get("updated")) not in (float, int) or not 0 < record["updated"] < 1e15):
        raise ValueError("Merge plan requires its original workspace and read permissions.")
    if not summary:
        validate(record)
    return record


def saved(access, *, targets=None):
    root = folder(access)
    if not root.exists():
        return []
    storage.check_directory(root.parent)
    storage.check_directory(root)
    plans = []
    for path in root.iterdir():
        try:
            record = load(access, path.name, summary=True)
            if targets and "receipts" in record and not any(p in record["receipts"] for p in targets):
                continue
            plans.append(dict(id=record["id"], title=record["title"], updated=record["updated"]))
        except (OSError, ValueError, KeyError):
            continue
    return sorted(plans, key=lambda p: p["updated"], reverse=True)


@contextmanager
def locked(access, key=None):
    root = folder(access)
    if key is None:
        storage.prepare_directory(root.parent)
        storage.prepare_directory(root)
        key = uuid.uuid4().hex
        (root / key).mkdir(mode=0o700)
        record = dict(version=1, id=key, scope=scope(access))
    else:
        storage.check_directory(root.parent)
        storage.check_directory(root)
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
            raise ValueError("Invalid merge plan ID.")
        record = None
    directory = root / key
    with storage.acquire(directory):
        if record is None:
            record = load(access, key)

        def save():
            record["updated"] = max(time.time(), record.get("updated", 0) + 0.000001)
            data = encode(record)
            if len(data) > 32_000_000:
                raise ValueError("Plan exceeds 32 MB. Select fewer files or a smaller change.")
            storage.atomic_write(directory / "plan.json", data)

        yield record, save

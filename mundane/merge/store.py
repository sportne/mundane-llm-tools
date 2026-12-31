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
    if (not isinstance(record, dict) or record.get("version") != 1 or record.get("id") != key
            or record.get("scope") != scope(access) or (not summary and not isinstance(record.get("items"), list))
            or not isinstance(record.get("title"), str) or not isinstance(record.get("updated"), (int, float))):
        raise ValueError("Merge plan requires its original workspace and read permissions.")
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

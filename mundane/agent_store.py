"""Encode one private conversation. Only its parent publishes it."""

import json
import re
import secrets

from .config import EFFORTS
from .diagnostics import redact
from .snapshots import snapshot_message, valid_history
from .tools.filesystem import READER_FIELDS


KEY = re.compile(r"#[0-9a-f]{32}")
GENERATION = re.compile(r"[0-9a-f]{32}")
FILE = re.compile(r"agent-([0-9a-f]{32})-([01])\.(json|tmp)")
SUMMARY = ("name", "profile", "owner", "model", "reasoning_effort")


def valid_index(index):
    if not isinstance(index, dict):
        return False
    for key, item in index.items():
        if (not KEY.fullmatch(key) or not isinstance(item, dict)
                or item.keys() - {"generation"} != {*SUMMARY, "slot"}
                or type(item["slot"]) is not int or item["slot"] not in (0, 1)
                or item["owner"] not in ("lead", "user") or item["profile"] not in ("opinion", "explorer")
                or item["reasoning_effort"] not in ("", *EFFORTS)):
            return False
        if "generation" in item and (not isinstance(item["generation"], str)
                                     or not GENERATION.fullmatch(item["generation"])):
            return False
        for label in ("name", "model"):
            text = item[label]
            if not isinstance(text, str) or not text.strip() or not text.isprintable():
                return False
    return True


def filename(key, slot):
    if not KEY.fullmatch(key) or type(slot) is not int or slot not in (0, 1):
        raise ValueError("Invalid agent checkpoint.")
    return f"agent-{key[1:]}-{slot}.json"


def encode(parent, key, slot, data, credentials):
    """Redact before saving, rebuilding calls without private provider replay data."""
    child = data.copy()
    messages = [snapshot_message(m, credentials, reader_fields=READER_FIELDS) for m in child.pop("history")]
    # Match credentials in free text, never protocol labels such as "user" or "high".
    for field in ("name", "instructions", "report"):
        child[field] = redact(child[field], credentials, session=True)
    generation = secrets.token_hex(16)
    ref = dict(slot=slot, generation=generation, **{name: child[name] for name in SUMMARY})
    if not valid_index({key: ref}) or not valid_history(messages):
        raise ValueError("Invalid agent checkpoint.")
    record = dict(version=2, parent=parent, id=key, slot=slot, generation=generation,
                  agent=child, messages=messages)
    return ref, json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")


def decode(info, key, record):
    """Reject crossed slots or identities, independent of route and grant validation."""
    ref = info.agents[key]
    try:
        data = record["agent"]
        messages = record["messages"]
        # Legacy checkpoints have no generation on either side. Never accept
        # one in place of a newer checkpoint that reused the same slot.
        version = 2 if "generation" in ref else 1
        if (type(record["version"]) is int and record["version"] == version
                and record.get("generation") == ref.get("generation")
                and record["parent"] == info.id and record["id"] == key
                and type(record["slot"]) is int and record["slot"] == ref["slot"]
                and all(data[name] == ref[name] for name in SUMMARY) and valid_history(messages)):
            # Check escaped Unicode and strip any unexpected provider fields on replay.
            json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")
            return dict(data, history=[snapshot_message(m, []) for m in messages])
    except (KeyError, TypeError, RuntimeError, ValueError):
        pass
    raise ValueError("Invalid agent checkpoint.")

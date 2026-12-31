"""The saved-plan list should never decode an entire large plan."""

import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from mundane.access import Access
from mundane.merge import store
from scratch import scratch_workspace


class PlanCatalogTests(unittest.TestCase):
    def test_bounded_summary_and_single_document(self):
        root = self.enterContext(scratch_workspace())
        access = Access(root, (root,), (), root / "config.toml")
        with store.locked(access) as (record, save):
            record.update(title="A → B\nC", items=[dict(target="client.py", evidence="a\n" * 100000)])
            save()
            self.assertEqual(store.saved(access, targets={"client.py"}), [])
            record["items"][0]["receipt"] = "saved"
            save()

        key = record["id"]
        path = store.folder(access) / key / "plan.json"
        self.assertEqual(json.loads(path.read_bytes())["items"], record["items"])
        with patch.object(store.json, "loads", wraps=json.loads) as decode:
            plan, = store.saved(access, targets={"client.py"})
            self.assertEqual(plan["title"], record["title"])
            self.assertEqual(plan["id"], key)
            self.assertLess(len(decode.call_args.args[0]), 2048)
        self.assertEqual(store.saved(replace(access, readable=())), [])
        self.assertEqual(store.saved(access, targets={"other.py"}), [])
        self.assertEqual(store.load(access, key)["items"], record["items"])
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(store.saved(access), [plan])

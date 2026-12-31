"""The saved-plan list should never decode an entire large plan."""

import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from mundane.access import Access
from mundane.merge import store
from scratch import scratch_workspace


class PlanCatalogTests(unittest.TestCase):
    def test_catalog_guards_validation_and_releases_before_decoding(self):
        root = self.enterContext(scratch_workspace())
        access = Access(root, (root,), (), root / "config.toml")
        check_file, decode = store.storage.check_file, json.loads

        def validate(path):
            self.assertTrue(store.storage.catalog_lock.locked())
            check_file(path)

        def decode_during_save(data):
            self.assertFalse(store.storage.catalog_lock.locked())
            save()  # The stream must already be closed for replacement on Windows.
            return decode(data)

        with store.locked(access) as (record, save):
            record.update(title="Original", items=[])
            save()
            record["title"] = "Updated"
            with (patch.object(store.storage, "check_file", side_effect=validate) as checked,
                  patch.object(json, "loads", decode_during_save)):
                self.assertEqual(store.saved(access)[0]["title"], "Original")
                checked.assert_called_once()
            self.assertEqual(store.saved(access)[0]["title"], "Updated")

    def test_bounded_summary_and_single_document(self):
        root = self.enterContext(scratch_workspace())
        access = Access(root, (root,), (), root / "config.toml")
        with store.locked(access) as (record, save):
            record.update(title="A → B\nC", mode="text", directory=".", instructions="", donors=[], inputs=[],
                          items=[dict(kind="transfer", path="client.py", status="planned", target="client.py",
                                      snapshot=None, evidence="a\n" * 100000)])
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

    def test_new_file_draft_requires_explicit_absence(self):
        draft = dict(kind="transfer", status="proposed", path="new", target="new", evidence="add",
                     snapshot=None, original=None, proposed="text", diff="+text")
        plan = dict(mode="text", directory=".", instructions="", donors=[], inputs=[])
        store.validate(dict(plan, items=[draft]))
        for key in ("snapshot", "original", "proposed", "diff"):
            incomplete = draft.copy()
            del incomplete[key]
            with self.subTest(missing=key), self.assertRaisesRegex(ValueError, "Invalid change"):
                store.validate(dict(plan, items=[incomplete]))

    def test_invalid_checkpoints_cannot_resume(self):
        root = self.enterContext(scratch_workspace())
        access = Access(root, (root,), (), root / "config.toml")
        item = dict(kind="transfer", status="planned", target="file", snapshot=None, path="", evidence="change")
        with store.locked(access) as (record, save):
            record.update(title="Change", mode="text", directory=".", instructions="", donors=[], inputs=[],
                          items=[item])
            save()
        key = record["id"]
        path = store.folder(access) / key / "plan.json"
        for fields in (dict(items=[]), dict(items=[None]), dict(items=[{}]), dict(items=[dict(item, status="saving")]),
                       dict(items=[dict(item, kind="conflict")]), dict(checks=[{}]), dict(receipts=1),
                       dict(items=[dict(item, before=1)]), dict(items=[dict(item, custom_draft="false")]),
                       dict(items=[dict(item, receipt_method="exact")]), dict(items=[dict(item, analysis=[])]),
                       dict(checks=[dict(name="test", status="passed", output="", files="wrong")]),
                       dict(directory=None), dict(updated=float("nan")), dict(inputs=None)):
            with self.subTest(fields=fields):
                path.write_text(json.dumps(record | fields), encoding="utf-8")
                with self.assertRaises(ValueError):
                    store.load(access, key)

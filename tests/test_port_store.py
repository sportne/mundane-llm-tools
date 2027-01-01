"""Check migration identity, grants, locks and recovery across opens."""

import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from mundane import session_store
from mundane.access import Access
from mundane.port import changes, checks, store
from mundane.port.host import LocalHost
from scratch import scratch_workspace
from test_access import link_directory


class PortStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.source = self.root / "legacy"
        self.target = self.root / "new"
        self.source.mkdir()
        self.target.mkdir()
        self.access = Access(self.root, (self.root,), (self.root,), self.root / "config.toml")

    def create(self):
        return store.create(LocalHost(self.access, {}), "java", self.source, self.target)

    def resume(self):
        return store.resume(LocalHost(self.access, {}), "java")

    def test_catalog_protects_the_initial_read_of_a_busy_migration(self):
        host = LocalHost(self.access, {})
        check_file, decode = session_store.check_file, json.loads

        def validate(path):
            if path.name == "migration.json":
                self.assertTrue(session_store.catalog_lock.locked())
            check_file(path)

        def parse(text):
            self.assertFalse(session_store.catalog_lock.locked())
            return decode(text)

        with (self.create() as item, patch.object(session_store, "check_file", side_effect=validate) as checked,
              patch.object(json, "loads", parse)):
            self.assertEqual(store.choices(host), [])
            checked.assert_any_call(item._path)
        self.assertEqual(store.choices(host)[0][1], "java")

    def test_named_migrations_have_independent_state_and_locks(self):
        other = self.root / "qt"
        other.mkdir()
        with self.create() as first:
            first.begin("Convert account")
            with self.assertRaisesRegex(ValueError, "busy"), self.resume():
                self.fail()
            with store.create(LocalHost(self.access, {}), "gui", self.source, other) as second:
                self.assertEqual(second.status, "idle")
                second.begin("Convert dialog")
        with self.assertRaisesRegex(ValueError, "already exists"), self.create():
            self.fail()
        with self.resume() as first, store.resume(LocalHost(self.access, {}), "gui") as second:
            self.assertEqual((first.target, first.operation), (self.target, "Convert account"))
            self.assertEqual((second.target, second.operation), (other, "Convert dialog"))
        with self.assertRaisesRegex(ValueError, "Resume"):
            first.launch()

    def test_unfinished_launch_and_confirmed_result(self):
        with self.create() as item:
            item.begin("Save Account.java")
        with self.resume() as item:
            self.assertEqual(item.status, "pending")
            item.launch()
        with self.resume() as item:
            self.assertEqual(item.status, "unknown")
            with self.assertRaises(ValueError):
                item.launch()
            with self.assertRaises(ValueError):
                item.begin("Save Account.java")
            item.confirm("Verified on disk")
        with self.resume() as item:
            self.assertEqual((item.status, item.outcome), ("confirmed", "Verified on disk"))
            item.begin("Next component")
            self.assertEqual(item.outcome, "")

    def test_interruption_on_either_side_of_atomic_replacement(self):
        with self.create() as item:
            item.begin("edit")
        with patch("mundane.session_store.os.replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt), self.resume() as item:
                item.launch()

        publish = session_store.atomic_write

        def interrupted(path, data):
            publish(path, data)
            raise KeyboardInterrupt

        with self.resume() as item:
            self.assertEqual(item.status, "pending")
            with patch.object(session_store, "atomic_write", interrupted), self.assertRaises(KeyboardInterrupt):
                item.launch()
            with self.assertRaisesRegex(ValueError, "Resume"):
                item.launch()
        with self.resume() as item:
            self.assertEqual((item.status, item.operation), ("unknown", "edit"))

    def test_interrupted_recovery_of_pending_operations_remains_resumable(self):
        host = LocalHost(self.access, {})
        for key, details in (("pending_edit", {"path": "new/file", "content": "new"}),
                             ("command_pending", {"name": "test"})):
            with store.create(host, key, "legacy", "new") as item:
                item.state.update(files={"new/file": None}, **{key: details})
                item.begin("Waiting to dispatch")
            with store.resume(host, key) as item:
                with patch.object(item, "refresh", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    checks.reconcile(item, self.fail)
                    changes.recover(item, host)
            with store.resume(host, key) as item:
                checks.reconcile(item, self.fail)
                changes.recover(item, host)
                self.assertEqual(item.status, "confirmed")
                self.assertNotIn(key, item.state)
                self.assertFalse((self.target / "file").exists())

    def test_older_interrupted_edit_marks_only_the_active_target(self):
        host = LocalHost(self.access, {})
        path = "new/file"
        (self.target / "file").write_text("original")
        for status in ("pending", "unknown"):
            with store.create(host, status, "legacy", "new") as item:
                item.state.update(files={path: "original"}, current="@repair",
                                  repair=dict(id="@repair", targets=[path]),
                                  final=dict(id="@final", status="review", targets=[path]),
                                  pending_edit=dict(path=path, content="replacement"))
                item.begin("Save new/file")
                if status == "unknown":
                    item.launch()
            with store.resume(host, status) as item:
                changes.recover(item, host)
            with store.resume(host, status) as item:
                self.assertIn(path, item.state["repair"]["failed_edits"])
                self.assertNotIn("failed_edits", item.state["final"])
                self.assertNotIn("pending_edit", item.state)
                self.assertEqual(item.status, "confirmed")

    def test_resume_rechecks_read_scope_and_never_restores_write_grants(self):
        child = self.source / "sub"
        child.mkdir()
        with self.create() as item:
            item.begin("sensitive details")
        restricted = replace(self.access, readable=(child, self.target))
        with self.assertRaisesRegex(ValueError, "read access"), store.resume(LocalHost(restricted, {}), "java"):
            self.fail()
        readonly = replace(self.access, writable=(), write_approval="disabled")
        with store.resume(LocalHost(readonly, {}), "java") as item:
            self.assertFalse(item.workspace.access.writable)
            self.assertEqual(item.workspace.access.write_approval, "disabled")

    def test_identity_bound_to_workspace_host_and_canonical_trees(self):
        with self.create():
            pass
        for other in (replace(self.access, workspace=self.root.parent), replace(self.access, worker_identity="other")):
            with self.assertRaisesRegex(ValueError, "No migration"), store.resume(LocalHost(other, {}), "java"):
                self.fail()
        moved = self.root / "moved"
        self.source.rename(moved)
        link_directory(moved, self.source)
        with self.assertRaisesRegex(ValueError, "Cannot resume"), self.resume():
            self.fail()

    def test_invalid_metadata_does_not_yield_a_record(self):
        with self.create():
            pass
        path = store.location(self.access, "java") / "migration.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        for changes in ({"version": True}, {"version": 99}, {"workspace": "other"}, {"name": "other"},
                        {"readable": []}, {"status": "unknown"}, {"operation": 42}, {"source": ".."}):
            with self.subTest(changes=changes):
                path.write_text(json.dumps(saved | changes), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Cannot resume"), self.resume():
                    self.fail()

    def test_storage_never_writes_inside_either_project(self):
        for path in (self.source, self.target):
            access = replace(self.access, config=path / "config.toml")
            host = LocalHost(access, {})
            with self.assertRaisesRegex(ValueError, "outside both"), store.create(host, "x", "legacy", "new"):
                self.fail()
            self.assertFalse(access.session_dir.exists())
        link_directory(self.target, self.access.session_dir)
        with self.assertRaises(ValueError), self.create():
            self.fail()
        self.assertEqual(list(self.target.iterdir()), [])

    def test_resume_does_not_create_a_lock_in_a_restored_source_tree(self):
        with self.create():
            pass
        saved = store.location(self.access, "java") / "migration.json"
        moved = replace(self.access, config=self.source / "config.toml")
        folder = store.location(moved, "java")
        folder.mkdir(parents=True)
        (folder / saved.name).write_bytes(saved.read_bytes())
        with self.assertRaises(ValueError), store.resume(LocalHost(moved, {}), "java"):
            self.fail()
        self.assertFalse((folder / ".lock").exists())

    def test_name_cannot_redirect_storage(self):
        for invalid in ("", " ", "sent\n", " name", "x" * 65):
            with self.assertRaisesRegex(ValueError, "migration name"):
                store.location(self.access, invalid)
        with store.create(LocalHost(self.access, {}), "../outside", "legacy", "new"):
            pass
        directory = store.location(self.access, "../outside")
        self.assertEqual(directory.parent, self.access.session_dir / "ports")
        self.assertTrue((directory / "migration.json").is_file())

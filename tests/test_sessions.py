"""Exercise the persistence and permission boundaries between chat processes.

Hold multiple sessions against a temporary configuration directory and
interrupt saves at the commit point. Check that the picker, context and
search log agree before and after a restart.
"""

import io
import os
import threading
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import DEFAULT, Mock, patch

from mundane import commands, session_store
from mundane.access import Access
from mundane.sessions import Session
from mundane.session_store import acquire, metadata, publish
from scratch import scratch_workspace


class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        self.path = self.enterContext(scratch_workspace()) / "metadata.json"
        self.temp = self.path.with_suffix(".tmp")
        self.path.write_bytes(b"old")
        # Simulate the Windows errors on any platform without changing pathlib.
        self.os = self.enterContext(patch.object(session_store, "os", wraps=os))
        self.os.name = "nt"
        self.sleep = self.enterContext(patch.object(session_store, "time")).sleep

    def denied(self, code):
        error = PermissionError("replace denied")
        error.winerror = code
        return error

    def test_only_retries_replacement_with_the_original_temp(self):
        def waiting(delay):
            self.assertFalse(session_store.catalog_lock.locked())
            self.assertEqual(self.path.read_bytes(), b"old")
            self.assertEqual(self.temp.read_bytes(), b"new")

        self.os.replace.side_effect = [self.denied(5), self.denied(32), DEFAULT]
        self.sleep.side_effect = waiting
        session_store.atomic_write(self.path, b"new")
        self.assertEqual(self.os.open.call_count, 1)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(self.path.read_bytes(), b"new")
        self.assertFalse(self.temp.exists())

    def test_persistent_denial_is_bounded_and_other_errors_fail_immediately(self):
        for platform, error, delays in (("nt", self.denied(5), [0.01, 0.02, 0.04, 0.08]),
                                        ("nt", self.denied(19), []), ("nt", PermissionError(), []),
                                        ("posix", self.denied(5), []), ("nt", OSError("disk full"), [])):
            with self.subTest(platform=platform, error=error):
                self.os.name = platform
                self.os.replace.reset_mock()
                self.sleep.reset_mock()
                self.os.replace.side_effect = [error] * (len(delays) + 1)
                with self.assertRaises(OSError) as caught:
                    session_store.atomic_write(self.path, b"new")
                self.assertIs(caught.exception, error)
                self.assertEqual(self.os.replace.call_count, len(delays) + 1)
                self.assertEqual([c.args[0] for c in self.sleep.call_args_list], delays)
                self.assertEqual(self.path.read_bytes(), b"old")
                self.assertFalse(self.temp.exists())

    def test_blocked_cleanup_preserves_replace_error_and_next_save_recovers(self):
        error = self.denied(32)
        self.os.replace.side_effect = [error] * 5
        with (patch.object(Path, "unlink", side_effect=PermissionError("temp busy")),
              self.assertRaises(OSError) as caught):
            session_store.atomic_write(self.path, b"failed")
        self.assertIs(caught.exception, error)
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(self.temp.read_bytes(), b"failed")
        self.os.replace.side_effect = None
        session_store.atomic_write(self.path, b"latest")
        self.assertEqual(self.path.read_bytes(), b"latest")
        self.assertFalse(self.temp.exists())


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.access = Access(self.root, (self.root,), (), self.root / "config.toml", history_days=30)
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.client = Mock()
        self.client.model.translator = None
        self.client.diagnostics.secrets = ["secret-key"]
        self.client.complete.return_value = {"content": "Example"}
        self.messages = [{"role": "system", "content": "current"}]
        self.session = self.open()

    def open(self, access=None):
        session = Session(access or self.access, ["secret-key"], automatic=True)
        self.addCleanup(session.reset)
        return session

    def turn(self, question="Request", answer="Answer"):
        if not self.session.turns:
            del self.messages[1:]
        self.messages += [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
        self.session.history.begin(question, self.session.turns + 1)
        self.session.completed(question, answer, self.messages)

    def test_keep_interrupted_browser_turn_without_requesting_a_name(self):
        self.session.track_work = True
        self.session.sent("Change file", 1000)
        self.session.record_work("saved", "stock.py", 1001, self.messages)
        self.session.finish_work("failed")
        self.session.publish_work()
        name = self.session.info.name
        self.session.reset()
        self.session = self.open()
        self.session.load(self.client, name)
        commands.run("/save", self.client, self.messages, {}, self.session)
        self.client.complete.assert_not_called()
        saved = metadata(self.session.root / self.session.info.id)
        self.assertTrue(saved.kept)
        self.assertEqual(saved.pending, "Change file")
        self.assertEqual(saved.work[0]["name"], "stock.py")
        self.assertEqual(saved.turns, 0)

    def test_interrupted_prompt_adopts_all_published_fields(self):
        self.turn()

        def interrupted(directory, info):
            publish(directory, info)
            raise KeyboardInterrupt

        with patch.object(session_store, "publish", interrupted), self.assertRaises(KeyboardInterrupt):
            self.session.sent("New request", 1000, image_count=2)
        self.session.save(self.messages)
        saved = metadata(self.session.root / self.session.info.id)
        self.assertEqual((saved.pending, saved.pending_at, saved.pending_images), ("New request", 1000, 2))

    def test_competing_writer_and_failed_switch(self):
        self.turn()
        name = self.session.info.name
        other = self.open()
        with self.assertRaisesRegex(ValueError, "busy"):
            other.load(self.client)
        self.session.reset()
        other.load(self.client, name)
        self.turn("Current", "Preserve")
        current = self.session.info
        with self.assertRaisesRegex(ValueError, "busy"):
            self.session.load(self.client, name)
        self.assertEqual(self.session.info, current)
        self.assertEqual(list(self.session.history.searchable())[-1]["content"], "Preserve")
        other.reset()
        with patch("mundane.commands.progress", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            commands.restore(self.session, self.client, self.messages, name)
        self.assertEqual(self.session.info, current)
        self.assertEqual(list(self.session.history.searchable())[-1]["content"], "Preserve")
        self.session.load(self.client, name)
        other.load(self.client, current.name)
        self.assertEqual(other.info.name, current.name)

    def test_first_turn_waits_for_a_brief_catalog_update(self):
        with acquire(self.session.root) as lock:
            release = threading.Timer(0.1, lock.close)
            release.start()
            try:
                self.turn()
            finally:
                release.join()
        self.assertEqual([m["content"] for m in self.session.history.searchable()], ["Request", "Answer"])

    def test_rename_cannot_undo_a_completed_save_after_interruption(self):
        self.turn()

        def interrupted(directory, info):
            publish(directory, info)
            raise KeyboardInterrupt

        with patch("mundane.session_store.publish", interrupted):
            self.turn("Second", "Committed")
        self.assertTrue(self.session.save_interrupted)
        self.assertIsNone(self.session.unverified)
        self.assertEqual(self.session.info.count, 4)
        self.session.rename("renamed")
        restored = self.session.load(self.client, "renamed")
        self.assertEqual(restored[-1]["content"], "Committed")
        self.assertEqual(list(self.session.history.searchable())[-1]["turn"], 2)

    def test_failed_initial_publish_leaves_no_private_data(self):
        def fail_publish(directory, info):
            (directory / "metadata.tmp").write_bytes(b"unpublished")
            raise OSError("Disk full")

        with patch.object(session_store, "publish", fail_publish), self.assertRaises(OSError):
            self.turn()
        self.assertFalse(list(self.session.root.glob("*/*")))
        self.assertEqual(self.session.choices(), [])

    def test_restart_after_interrupted_publish_ignores_log_tail(self):
        self.turn()
        info = self.session.info
        with patch("mundane.session_store.publish", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.turn("Interrupted", "Discard")
        self.session.reset()
        self.session = self.open()
        restored = self.session.load(self.client)
        self.assertEqual(self.session.info.name, info.name)
        self.assertEqual(restored, self.messages[1:3])
        self.assertEqual([m["content"] for m in self.session.history.searchable()], ["Request", "Answer"])
        self.messages[1:] = restored
        self.turn("Retry", "Done")
        self.assertNotIn("Discard", self.session.history.path.read_text(encoding="utf-8"))
        self.assertEqual(self.session.info.count, 4)

    def test_manual_save_recovers_completed_log_once_and_ignores_cancelled_round(self):
        self.turn()
        with patch("mundane.session_store.publish", side_effect=OSError("Disk full")), self.assertRaises(OSError):
            self.turn("Second", "Recovered")
        self.session.save(self.messages, client=self.client)
        self.session.history.begin("Interrupted", 3)
        self.session.history.record_round("Looking", [("id", "read_file", "{}", "incomplete")])
        self.session.save(self.messages)
        self.session.reset()
        self.session.load(self.client)
        self.assertEqual([m["content"] for m in self.session.history.searchable()],
                         ["Request", "Answer", "Second", "Recovered"])

    def test_workspace_and_scope_checked_before_exposing_names_or_context(self):
        src = self.root / "src"
        src.mkdir()
        self.turn("secret-key inspect")
        name = self.session.info.name
        self.assertNotIn("secret-key", name)
        self.session.reset()
        for access in (replace(self.access, readable=(src,)), replace(self.access, workspace=src)):
            other = self.open(access)
            self.assertEqual(other.choices(), [])
            with self.assertRaises(ValueError):
                other.load(self.client, name)
            with self.assertRaises(ValueError):
                other.load(self.client)
        other = self.open(replace(self.access, writable=(src,)))
        other.load(self.client)
        self.assertEqual(other.info.name, name)

    def test_resume_picks_latest_compatible_and_skips_legacy(self):
        with self.assertRaisesRegex(ValueError, "No compatible"):
            self.session.load(self.client)
        self.turn("Original")
        first = self.session.info
        self.session.reset()
        self.turn("Later")
        latest = self.session.info
        self.session.reset()
        # Give both sessions fixed timestamps to avoid a clock-resolution tie.
        publish(self.session.root / first.id, replace(first, updated=1))
        publish(self.session.root / latest.id, replace(latest, updated=2))
        (self.access.session_dir / "legacy-20261201-010101.json").write_text("invalid")
        self.assertEqual([name for name, _ in self.session.choices()][:2], [latest.name, first.name])
        self.session.load(self.client)
        self.assertEqual(self.session.info.id, latest.id)

    def test_damaged_metadata_blocks_implicit_selection_but_not_explicit_load(self):
        self.turn()
        name = self.session.info.name
        self.session.reset()
        damaged = self.session.root / ("b" * 32)
        damaged.mkdir()
        (damaged / "metadata.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "/load"):
            self.session.load(self.client)
        (damaged / "metadata.json").unlink()
        (damaged / "context.json").touch()
        with self.assertRaisesRegex(ValueError, "/load"):
            self.session.load(self.client)
        self.assertEqual(self.session.load(self.client, name), self.messages[1:])

    def test_corrupt_context_and_truncated_log_never_fall_back_to_older_session(self):
        self.turn()
        publish(self.session.history.path.parent, replace(self.session.info, updated=1))
        self.session.reset()
        self.turn("Later")
        path = self.session.history.path
        info = self.session.info
        self.session.reset()
        before = path.read_bytes()
        path.write_bytes(before[:-2])
        with self.assertRaisesRegex(ValueError, "Truncated"):
            self.session.load(self.client)
        path.write_bytes(before)
        (path.parent / info.context).write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid"):
            self.session.load(self.client)
        self.assertIsNone(self.session.info)

    def test_history_hard_link_cannot_be_loaded_or_written(self):
        self.turn()
        path = self.session.history.path
        alias = self.root / "alias"
        os.link(path, alias)
        original = alias.read_bytes()
        with self.assertRaises(ValueError):
            self.turn("Next")
        self.session.reset()
        with self.assertRaises(ValueError):
            self.session.load(self.client)
        self.assertEqual(alias.read_bytes(), original)

    def test_expiry_skips_active_kept_and_unrecognized_data(self):
        folders = []
        for kind in ("expired", "kept", "unknown", "active"):
            self.session.reset()
            self.turn(kind)
            if kind == "kept":
                self.session.save(self.messages, client=self.client)
            folder = self.session.history.path.parent
            folders.append(folder)
            publish(folder, replace(self.session.info, updated=1))
            if kind == "unknown":
                (folder / "personal.txt").touch()
        self.open()
        self.assertEqual([p.exists() for p in folders], [False, True, True, True])
        self.session.reset()
        self.open()
        self.assertFalse(folders[-1].exists())

    @unittest.skipUnless(os.name == "nt", "Windows prevents renaming a directory containing open files")
    def test_delete_with_open_history_preserves_the_entire_session(self):
        self.turn()
        name = self.session.info.name
        path = self.session.history.path
        self.session.reset()
        with path.open("rb"), self.assertRaises(OSError):
            self.session.delete(name, lambda _: True)
        self.assertEqual(self.session.load(self.client, name), self.messages[1:])
        self.assertEqual(list(self.session.history.searchable())[-1]["content"], "Answer")

    def test_unfinished_deletion_is_hidden_and_retried(self):
        self.turn()
        name = self.session.info.name
        self.session.reset()
        unlink = Path.unlink

        def fail_on_log(path, *args, **kwargs):
            if path.name == "history.jsonl":
                raise PermissionError("locked")
            unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_on_log), self.assertRaisesRegex(OSError, "cleanup pending"):
            self.session.delete(name, lambda _: True)
        self.assertEqual(self.session.choices(), [])
        pending, = self.session.root.glob("deleting-*")
        self.assertTrue((pending / "history.jsonl").exists())
        self.open()
        self.assertFalse(pending.exists())

    def test_rename_delete_confirmation_and_safety(self):
        self.turn()
        self.session.save(self.messages, client=self.client)
        folder = self.session.history.path.parent

        def run(command):
            commands.run(command, self.client, self.messages, {}, self.session)

        for bad in ("../bad", "two names", "", "a" * 65, "secret-key"):
            with self.assertRaises(ValueError):
                run("/rename " + bad)
        run("/rename review")
        self.assertTrue(metadata(folder).kept)
        self.assertIn("[kept]", self.session.choices()[0][1])
        with self.assertRaises(ValueError):
            run("/delete review")
        run("/clearctx")
        with self.assertRaises(ValueError):
            run("/delete rev")
        with patch("sys.stdin.isatty", return_value=False), self.assertRaises(ValueError):
            run("/delete review")
        with (patch("sys.stdin.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True),
              patch("mundane.terminal.discard_pending_input"), patch("builtins.input", side_effect=["no", "yes"])):
            run("/delete review")
            self.assertTrue(folder.exists())
            run("/delete review")
        self.assertFalse(folder.exists())

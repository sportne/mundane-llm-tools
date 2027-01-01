"""Exercise parent/child publication boundaries on real disposable session files."""

import io
import json
import os
import unittest
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from mundane import agent_store, session_store as store
from mundane.access import Access
from mundane.agents import Agent, Roster
from mundane.chat import chat_turn
from mundane.sessions import Session
from scratch import scratch_workspace


KIM, SOL = "#" + "a" * 32, "#" + "b" * 32


def child(answer="Private result"):
    return dict(name="Kim", model="model", owner="lead", profile="opinion", reasoning_effort="high",
                instructions="Check token-123", report=answer, allowed=[], route={},
                history=[{"role": "user", "content": "Private task token-123"},
                         {"role": "assistant", "content": answer}])


class AgentStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.access = Access(self.root, (self.root,), (), self.root / "config.toml", history_days=30)
        self.client = Mock()
        self.client.model.translator = None
        self.session = Session(self.access, ["token-123"], automatic=True)
        self.addCleanup(self.session.reset)
        self.roster = self.session.roster = Mock()
        self.roster.resolve.side_effect = lambda key: key
        self.messages = [{"role": "system", "content": "private instructions"}]

    def turn(self, changes, question="Parent"):
        self.roster.changes.return_value = changes
        self.messages.extend([{"role": "user", "content": question}, {"role": "assistant", "content": "Public"}])
        self.session.history.begin(question, self.session.turns + 1)
        self.session.completed(question, "Public", self.messages)

    @property
    def folder(self):
        return self.session.root / self.session.info.id

    def checkpoint(self, key=KIM):
        return self.folder / agent_store.filename(key, self.session.info.agents[key]["slot"])

    def test_save_policy_distinguishes_fresh_input_from_queue_and_toggle(self):
        roster = self.session.roster = Roster(Mock(), [])

        def check(required, blocked, *, dirty=True, enabled=False):
            policy = self.session.save_policy(dirty, enabled)
            self.assertIs(policy.required, required)
            self.assertIs(policy.blocked, blocked)

        check(False, False, dirty=False)
        check(True, False)  # Ordinary chat may recover on the next typed turn.
        check(True, True, enabled=True)
        roster.entries[KIM] = Mock()
        check(True, True)
        roster.entries.clear()
        roster.index[KIM] = Mock()  # Staged removal with agents disabled.
        check(True, True)
        self.session.history = None
        check(False, False, enabled=True)
        self.session.unverified = self.root
        check(True, True, dirty=False)

    def test_dirty_close_preserves_pending_sibling_until_full_save(self):
        self.check_sibling_after_close(dirty=True)

    def test_index_only_close_cannot_mark_a_sibling_saved(self):
        self.check_sibling_after_close(dirty=False)

    def check_sibling_after_close(self, *, dirty):
        self.turn({KIM: child(), SOL: child("Old")})
        prior = self.session.info
        roster = self.session.roster = Roster(Mock(), [])
        roster.restore(prior.agents)
        roster.entries[SOL] = replace(roster.entries[SOL], saved=False, report="New",
                                      history=child("New")["history"])
        path = self.checkpoint(KIM)
        self.assertIs(self.session.close_agents(KIM, dirty=dirty), dirty)
        self.assertEqual(store.metadata(self.folder) == prior, dirty)
        self.assertFalse(roster.entries[SOL].saved)
        self.assertEqual(path.exists(), dirty)
        self.session.save(self.messages)
        self.assertNotIn(KIM, self.session.info.agents)
        self.assertTrue(roster.entries[SOL].saved)
        self.assertEqual(self.session.read_agent(SOL)["report"], "New")

    def open_second_chat(self):
        self.turn({KIM: child("First result")}, "First question")
        first = self.session.info
        self.session.reset(into=self.messages)
        self.turn({SOL: child("Second result")}, "Second question")
        self.session.roster = Roster(Mock(), [])
        self.session.load(self.client, self.session.info.name, into=self.messages)
        return first

    def test_interrupted_agent_restore_keeps_previous_writer_and_context_together(self):
        first = self.open_second_chat()
        second = self.session.info
        with patch.object(Agent, "unloaded", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.session.load(self.client, first.name, into=self.messages)
        self.assertEqual(self.session.info, second)
        self.assertEqual(list(self.session.roster.entries), [SOL])
        self.assertEqual(self.messages[1]["content"], "Second question")
        self.assertEqual(next(self.session.history.searchable())["content"], "Second question")
        self.session.save(self.messages)
        self.assertEqual(store.metadata(self.session.root / first.id), first)
        self.session.load(self.client, first.name, into=self.messages)
        self.assertEqual(self.messages[1]["content"], "First question")
        self.assertEqual(self.session.read_agent(KIM)["report"], "First result")

    def test_interrupt_after_replacing_caller_context_rolls_back_entire_load(self):
        first = self.open_second_chat()
        second, lock = self.session.info, self.session.lock

        class Interrupted(list):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                if self[1]["content"] == "First question":
                    raise KeyboardInterrupt

        messages = Interrupted(self.messages)
        with self.assertRaises(KeyboardInterrupt):
            self.session.load(self.client, first.name, into=messages)
        self.assertEqual(messages, self.messages)
        self.assertEqual(self.session.info, second)
        self.assertIs(self.session.lock, lock)
        self.assertFalse(lock.closed)
        self.assertEqual(self.session.roster.index, second.agents)
        self.assertEqual(list(self.session.roster.entries), [SOL])
        self.assertEqual(next(self.session.history.searchable())["content"], "Second question")
        self.session.load(self.client, first.name, into=self.messages)
        self.assertTrue(lock.closed)
        self.assertEqual(self.messages[1]["content"], "First question")

    def test_redaction_preserves_structural_values(self):
        self.session.credentials.extend(["user", "opinion", "high"])
        self.turn({KIM: dict(child("high priority"), owner="user")})
        saved = self.session.read_agent(KIM)
        self.assertEqual(saved["owner"], "user")
        self.assertEqual(saved["profile"], "opinion")
        self.assertEqual(saved["reasoning_effort"], "high")
        self.assertEqual(saved["report"], "[redacted] priority")

    def manual_turn(self):
        self.session.history = None
        self.roster.changes.return_value = {KIM: child()}
        self.messages.extend([{"role": "user", "content": "Parent"}, {"role": "assistant", "content": "Public"}])
        self.session.completed("Parent", "Public", self.messages)
        self.assertIsNone(self.session.info)

    def test_manual_save_keeps_private_data_out_of_parent_context_and_log(self):
        self.manual_turn()
        self.session.save(self.messages, name="example")
        self.assertEqual(self.session.info.version, 2)
        self.assertEqual(self.session.read_agent(KIM)["history"][0]["content"], "Private task [redacted]")
        for path in self.folder.glob("*.json"):
            text = path.read_text("utf-8")
            self.assertNotIn("token-123", text)
            self.assertNotIn("private instructions", text)
            self.assertEqual("Private result" in text, path == self.checkpoint())
        self.assertFalse((self.folder / "history.jsonl").exists())

    def test_independent_slots_and_opaque_save_without_agents(self):
        self.turn({KIM: child(), SOL: child("Second")})
        first, other = self.checkpoint(), self.checkpoint(SOL)
        self.session.reset()
        self.session.roster = None
        with patch("mundane.agent_store.decode", side_effect=AssertionError):
            self.session.load(self.client)
            self.session.sent("Pending")
            self.session.rename("new")
            self.session.save(self.messages)
        self.session.roster = self.roster
        self.session.load(self.client)
        self.roster.restore.assert_called_with(self.session.info.agents)
        self.turn({KIM: child("New")})
        self.assertFalse(first.exists())
        self.assertEqual(other, self.checkpoint(SOL))
        self.assertEqual(self.session.read_agent(SOL)["report"], "Second")
        self.assertEqual(self.session.read_agent(KIM)["report"], "New")
        self.assertNotIn("Private", self.session.history.path.read_text("utf-8"))

    def test_saved_agents_pin_parent_scope_until_explicit_close(self):
        sub = self.root / "sub"
        sub.mkdir()
        self.session.access = replace(self.access, readable=(sub,))
        self.turn({KIM: child()})
        before = self.session.info
        self.session.reset()
        self.session.access = self.access
        self.session.load(self.client, before.name)
        with self.assertRaisesRegex(ValueError, "Nothing was sent.*readable directories"):
            self.session.sent("New pending question")
        with self.assertRaisesRegex(ValueError, "readable directories"):
            self.turn({})
        with self.assertRaisesRegex(ValueError, "readable directories"):
            self.session.save(self.messages, client=self.client)
        self.client.complete.assert_not_called()
        self.assertEqual(store.metadata(self.folder), before)
        self.session.reset()
        manual = Session(self.access, [], automatic=False)
        self.addCleanup(manual.reset)
        manual.load(self.client)
        self.assertFalse(manual.autosave)
        with self.assertRaisesRegex(ValueError, "Nothing was sent.*readable directories"):
            manual.sent("Unsaved question")
        manual.reset()
        self.session.load(self.client)
        self.session.close_agents()
        self.session.sent("Broader question")
        self.assertEqual(store.metadata(self.folder).readable, [str(self.root)])

    def test_failure_at_each_phase_preserves_whole_old_generation(self):
        self.turn({KIM: child(), SOL: child()})
        previous = self.session.info
        write = store.atomic_write
        # Interrupted child, parent context and index writes each leave old references live.
        for step in range(4):
            with self.subTest(step=step):
                calls = iter(range(4))

                def fail(path, data):
                    if next(calls) == step:
                        raise OSError("stopped")
                    write(path, data)

                with patch.object(store, "atomic_write", fail), self.assertRaisesRegex(OSError, "stopped") as caught:
                    self.turn({KIM: child("lost"), SOL: child("lost")}, "Interrupted")
                if step < 2:
                    self.assertIn((KIM, SOL)[step], str(caught.exception))
                self.assertEqual(store.metadata(self.folder), previous)
                self.messages[1:] = self.session.load(self.client)
                self.assertEqual(self.session.read_agent(KIM)["report"], "Private result")
                self.assertEqual(self.session.read_agent(SOL)["report"], "Private result")
                self.assertEqual(len(list(self.folder.glob("agent-*.json"))), 2)
                self.assertEqual(self.session.history.count, 2)

    def test_interruption_after_replacement_adopts_new_generation_once(self):
        publish = store.publish

        def interrupt(directory, info):
            publish(directory, info)
            raise KeyboardInterrupt

        with patch.object(store, "publish", interrupt):
            self.turn({KIM: child()})
            self.turn({KIM: child("New")})
        self.assertEqual(self.session.info, store.metadata(self.folder))
        self.assertEqual(self.session.read_agent(KIM)["report"], "New")
        self.assertEqual(self.session.history.count, 4)
        self.assertEqual(len(list(self.folder.glob("agent-*.json"))), 1)

    def test_interrupted_history_attachment_cannot_duplicate_committed_agent_turn(self):
        self.turn({KIM: child("First")}, "[Agents Kim]\nFirst")
        history = self.session.history

        def partial(path, boundary, count):
            history.path = path
            history.boundary = boundary
            raise KeyboardInterrupt

        with patch.object(history, "attach", partial), self.assertRaises(KeyboardInterrupt):
            self.turn({KIM: child("Second")}, "[Agents Kim]\nSecond")
        self.assertEqual(self.session.unverified, self.folder)
        committed = history.path.read_bytes()
        self.assertEqual(history.count, 2)
        self.assertEqual(store.metadata(self.folder).count, 4)
        with patch.object(history, "append", side_effect=AssertionError):
            self.session.save(self.messages)
        self.assertIsNone(self.session.unverified)
        self.assertEqual(history.path.read_bytes(), committed)
        self.assertEqual(self.session.load(self.client), self.messages[1:])
        self.assertEqual([entry["id"] for entry in history.searchable()], [1, 2, 3, 4])
        self.assertEqual(self.session.read_agent(KIM)["report"], "Second")

    def fail_catalog_release(self, error):
        acquire = store.acquire

        @contextmanager
        def catalog(lock):
            with lock:
                yield
            raise error

        def injected(directory, **options):
            lock = acquire(directory, **options)
            return catalog(lock) if directory == self.session.root else lock

        return patch.object(store, "acquire", injected)

    def test_interrupted_catalog_release_adopts_history_and_holds_queue(self):
        with self.fail_catalog_release(KeyboardInterrupt()):
            self.turn({KIM: child()})
        self.assertTrue(self.session.save_interrupted)
        self.assertIsNone(self.session.unverified)
        self.assertEqual(store.metadata(self.folder), self.session.info)
        self.assertEqual(self.session.history.count, 2)
        self.roster.saved.assert_called_once_with(self.session.info.agents)
        self.session.save(self.messages, name="kept")
        self.assertEqual(self.session.history.count, 2)
        self.assertEqual(self.session.available(), [self.session.info])

    def test_manual_save_catalog_release_error_keeps_one_identity_through_close(self):
        self.manual_turn()
        with self.fail_catalog_release(OSError("unlock failed")):
            self.session.save(self.messages, name="first")
        first = self.folder
        self.assertEqual(store.metadata(first), self.session.info)
        self.assertTrue(self.session.autosave)
        self.session.save(self.messages, name="second")
        self.assertEqual(self.folder, first)
        self.assertEqual(self.session.available(), [self.session.info])
        self.session.close_agents()
        self.assertFalse(list(self.session.root.glob("*/agent-*")))

    def test_interrupt_between_catalog_release_and_adoption_keeps_recovery_path(self):
        self.manual_turn()

        def interrupt(session, field, value):
            if field == "info" and value is not None:
                raise KeyboardInterrupt
            object.__setattr__(session, field, value)

        with patch.object(Session, "__setattr__", interrupt), self.assertRaises(KeyboardInterrupt):
            self.session.save(self.messages, name="first")
        self.assertIsNone(self.session.lock)
        self.assertEqual(self.session.unverified, self.session.root / self.session.find("first").id)
        with self.assertRaisesRegex(ValueError, "Reload first"):
            self.session.save(self.messages, name="second")
        self.assertIsNone(self.session.find("second"))
        self.session.load(self.client, "first")
        self.session.close_agents()
        self.assertFalse(list(self.session.root.glob("*/agent-*")))

    def test_interrupted_pending_publication_adopts_prompt_without_sending(self):
        self.turn({KIM: child()})
        publish = store.publish

        def interrupt(directory, info):
            publish(directory, info)
            raise KeyboardInterrupt

        with (patch.object(store, "publish", interrupt), patch("mundane.chat.run_turn") as run,
              self.assertRaises(KeyboardInterrupt)):
            chat_turn(self.client, self.messages, Mock(), None, "Next", session=self.session)
        run.assert_not_called()
        self.assertEqual(self.session.info, store.metadata(self.folder))
        self.assertEqual(self.session.pending, "Next")
        self.session.sent("Retry")
        self.assertEqual(self.session.pending, "Retry")

    def test_unverifiable_publication_requires_reload_without_cleanup(self):
        self.turn({KIM: child()}, "[Agents opinion]\nRetest")
        self.assertTrue(self.session.info.name.startswith("retest-"))
        publish = store.publish

        def interrupt(directory, info):
            publish(directory, info)
            publish(directory, replace(info, updated=1))
            raise KeyboardInterrupt

        with patch.object(store, "publish", interrupt), self.assertRaisesRegex(ValueError, "Reload"):
            self.turn({KIM: child("New")})
        self.assertEqual(len(list(self.folder.glob("agent-*.json"))), 2)
        with self.assertRaisesRegex(ValueError, "Reload"):
            self.session.save(self.messages)
        self.session.load(self.client)
        self.assertEqual(self.session.read_agent(KIM)["report"], "New")
        self.assertEqual(len(list(self.folder.glob("agent-*.json"))), 1)

    def test_first_save_retry_after_failed_publication_and_verification(self):
        with (patch.object(store, "publish", side_effect=PermissionError("locked")),
              patch.object(store, "metadata", side_effect=PermissionError("locked")),
              self.assertRaisesRegex(ValueError, "Retry")):
            self.turn({KIM: child()})
        folder = self.session.unverified
        self.assertTrue(folder.exists())
        with patch.object(store, "metadata", side_effect=PermissionError("locked")), self.assertRaises(PermissionError):
            self.session.save(self.messages)
        self.assertTrue(folder.exists())
        self.session.save(self.messages, name="recovered")
        self.assertFalse(folder.exists())
        self.assertEqual(self.session.load(self.client), self.messages[1:])
        self.assertEqual(self.session.history.count, 2)
        self.assertEqual(self.session.read_agent(KIM)["report"], "Private result")

    def test_unverified_first_save_stays_pending_across_reset(self):
        with (patch.object(store, "publish", side_effect=PermissionError("locked")),
              patch.object(store, "metadata", side_effect=PermissionError("locked")),
              self.assertRaisesRegex(ValueError, "Retry")):
            self.turn({KIM: child()})
        failed = self.session.unverified
        self.assertTrue(self.session.cleanup_pending)
        self.session.reset()
        self.assertTrue(self.session.cleanup_pending)
        self.messages = self.messages[:1]
        self.turn({})
        self.assertFalse(failed.exists())
        self.assertFalse(self.session.cleanup_pending)
        self.assertEqual(self.session.load(self.client), self.messages[1:])

    def test_first_save_retry_after_abandoned_directory_was_reclaimed(self):
        with (patch.object(store, "publish", side_effect=PermissionError("locked")),
              patch.object(store, "metadata", side_effect=PermissionError("locked")),
              self.assertRaisesRegex(ValueError, "Retry")):
            self.turn({KIM: child()})
        folder = self.session.unverified
        os.utime(folder / store.INITIALIZING, (0, 0))
        store.recover_agents(self.session.root)
        self.assertFalse(folder.exists())
        self.session.save(self.messages)
        self.assertEqual(self.session.load(self.client), self.messages[1:])
        self.assertEqual(self.session.read_agent(KIM)["report"], "Private result")

    def test_first_save_retry_refuses_to_replace_already_published_session(self):
        publish = store.publish

        def interrupted(directory, info):
            publish(directory, info)
            raise PermissionError("locked")

        with (patch.object(store, "publish", interrupted),
              patch.object(store, "metadata", side_effect=PermissionError("locked")),
              self.assertRaisesRegex(ValueError, "Retry")):
            self.turn({KIM: child()})
        with self.assertRaisesRegex(ValueError, "Reload"):
            self.session.save(self.messages)
        self.assertEqual(self.session.load(self.client), self.messages[1:])
        self.assertEqual(self.session.read_agent(KIM)["report"], "Private result")

    def test_uncertain_manual_save_blocks_turns_and_close_until_published_chat_is_loaded(self):
        self.manual_turn()
        with (self.fail_catalog_release(PermissionError("unlock failed")),
              patch.object(store, "metadata", side_effect=PermissionError("locked")),
              self.assertRaisesRegex(ValueError, "Retry")):
            self.session.save(self.messages, name="first")
        folder = self.session.unverified
        self.assertIsNone(self.session.info)
        self.assertFalse(self.session.autosave)
        with patch("mundane.chat.run_turn") as run, self.assertRaisesRegex(ValueError, "Reload first"):
            chat_turn(self.client, self.messages, Mock(), None, "Next", session=self.session)
        run.assert_not_called()
        for key in (KIM, ""):
            with self.assertRaisesRegex(ValueError, "Reload first"):
                self.session.close_agents(key)
        self.roster.clear.assert_not_called()
        self.assertEqual(self.session.unverified, folder)
        self.assertTrue((folder / agent_store.filename(KIM, 0)).exists())
        self.session.load(self.client, "first")
        self.assertIsNone(self.session.unverified)
        self.session.close_agents()
        self.assertFalse(list(folder.glob("agent-*")))
        self.assertFalse(store.metadata(folder).agents)

    def test_manual_close_reclaims_confirmed_unpublished_save_before_clearing(self):
        self.manual_turn()
        with (patch.object(store, "publish", side_effect=PermissionError("locked")),
              patch.object(store, "metadata", side_effect=PermissionError("locked"))):
            with self.assertRaisesRegex(ValueError, "Retry"):
                self.session.save(self.messages, name="first")
            with self.assertRaises(PermissionError):
                self.session.close_agents()
        self.roster.clear.assert_not_called()
        folder = self.session.unverified
        self.session.close_agents()
        self.roster.clear.assert_called_once_with("")
        self.assertFalse(folder.exists())
        self.assertFalse(self.session.cleanup_pending)
        self.assertIsNone(self.session.unverified)

    def test_missing_read_does_not_prove_publication_absent_if_metadata_is_listed(self):
        self.manual_turn()
        with (self.fail_catalog_release(OSError("unlock failed")),
              patch.object(store, "metadata", side_effect=FileNotFoundError)):
            with self.assertRaisesRegex(ValueError, "Retry"):
                self.session.save(self.messages, name="first")
            with self.assertRaises(FileNotFoundError):
                self.session.close_agents()
        self.roster.clear.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Reload first"):
            self.session.save(self.messages, name="second")
        self.assertIsNone(self.session.find("second"))

    def test_transient_metadata_lock_allows_retry_of_staged_answer_and_agent(self):
        self.turn({KIM: child()})
        previous = self.session.info
        # The pre-write check succeeds, then both replacement and verification fail.
        with (patch.object(store, "publish", side_effect=PermissionError("locked")),
              patch.object(store, "metadata", side_effect=[previous, PermissionError("locked")]),
              self.assertRaisesRegex(ValueError, "Retry")):
            self.turn({KIM: child("New")}, "Second")
        self.assertEqual(store.metadata(self.folder), previous)
        with (patch.object(store, "metadata", side_effect=PermissionError("locked")),
              patch.object(store, "atomic_write") as write, self.assertRaises(PermissionError)):
            self.session.save(self.messages)
        write.assert_not_called()
        self.session.save(self.messages)
        restored = self.session.load(self.client)
        self.assertEqual(restored, self.messages[1:])
        self.assertEqual(self.session.history.count, 4)
        self.assertEqual(self.session.read_agent(KIM)["report"], "New")
        self.assertEqual(len(list(self.folder.glob("agent-*.json"))), 1)

    def test_transient_lock_does_not_permanently_block_pending_prompts(self):
        self.turn({})
        with (patch.object(store, "publish", side_effect=PermissionError("locked")),
              patch.object(store, "metadata", side_effect=[self.session.info, PermissionError("locked")]),
              self.assertRaisesRegex(ValueError, "Nothing was sent")):
            self.session.sent("Next")
        self.assertEqual(store.metadata(self.folder).pending, "")
        self.session.sent("Retry")
        self.assertEqual(store.metadata(self.folder).pending, "Retry")

    def test_failed_upgrade_preserves_v1_parent_without_orphaned_child_files(self):
        self.turn({})
        before = self.session.info
        with patch.object(store, "publish", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.turn({KIM: child()})
        self.assertEqual(before, store.metadata(self.folder))
        self.assertFalse(list(self.folder.glob("agent-*")))
        self.session.save(self.messages)
        self.assertEqual(self.session.history.count, 4)
        self.assertEqual(self.session.read_agent(KIM)["report"], "Private result")

    def test_interrupt_during_close_cannot_resurrect_released_agent_on_retry(self):
        self.turn({KIM: child("Closed"), SOL: child("Keep")})
        first = self.checkpoint()
        roster = self.session.roster = Roster(Mock(), [])
        self.session.load(self.client)

        def interrupt(owner, field, value):
            if field == "entries":
                raise KeyboardInterrupt
            object.__setattr__(owner, field, value)

        with patch.object(Roster, "__setattr__", interrupt), self.assertRaises(KeyboardInterrupt):
            self.session.close_agents(KIM)
        self.assertEqual(self.session.unverified, self.folder)
        self.assertNotIn(KIM, store.metadata(self.folder).agents)
        with self.assertRaisesRegex(ValueError, "Retry the save"):
            self.session.sent("Next")
        self.session.save(self.messages)
        self.assertIsNone(self.session.unverified)
        self.assertEqual(list(roster.entries), [SOL])
        self.assertFalse(first.exists())
        self.session.load(self.client)
        self.assertNotIn(KIM, self.session.info.agents)
        self.assertEqual(self.session.read_agent(SOL)["report"], "Keep")

    def test_close_is_durable_only_after_publication(self):
        self.turn({KIM: child()})
        first = self.checkpoint()
        prior = self.session.info
        with patch.object(store, "publish", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.session.close_agents(KIM)
        self.roster.clear.assert_not_called()
        self.assertTrue(first.exists())
        self.assertEqual(self.session.info, prior)
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            self.session.close_agents(KIM)
        self.assertEqual(self.session.info.context, prior.context)
        self.assertEqual(self.session.info.version, 1)
        self.assertNotIn("agents", json.loads((self.folder / "metadata.json").read_text()))
        self.assertIn("cleanup pending", self.err.getvalue())
        self.assertTrue(self.session.cleanup_pending)
        self.session.reset()
        self.assertFalse(self.session.cleanup_pending)
        store.cleanup(self.session.root, 30)
        self.assertFalse(first.exists())
        self.session.load(self.client)
        self.assertEqual(self.session.info.agents, {})

    def test_close_retries_deferred_unlink_on_ordinary_saves(self):
        self.turn({KIM: child(), SOL: child("Keep")})
        path = self.checkpoint()
        unlink = Path.unlink

        def block(path_to_remove, *args, **kwargs):
            if path_to_remove == path:
                raise PermissionError("locked")
            unlink(path_to_remove, *args, **kwargs)

        with patch.object(Path, "unlink", block):
            self.session.close_agents(KIM)
            self.assertTrue(self.session.cleanup_pending)
            self.turn({})
            self.assertTrue(path.exists())
            self.assertTrue(self.session.cleanup_pending)
        self.session.save(self.messages)
        self.assertFalse(path.exists())
        self.assertFalse(self.session.cleanup_pending)
        self.assertEqual(self.session.read_agent(SOL)["report"], "Keep")
        with patch.object(store, "sweep_agents") as sweep:
            self.turn({})
        sweep.assert_not_called()

    def test_one_locked_file_is_retried_on_manual_save_without_expiring_parents(self):
        self.turn({KIM: child(), SOL: child()})
        folder = self.folder
        unlink = Path.unlink
        locked = []

        def block_first(path, *args, **kwargs):
            if not locked and path.name.startswith("agent-"):
                locked.append(path)
                raise PermissionError("locked")
            unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", block_first):
            self.session.close_agents()
        self.assertEqual(len(locked), 1)
        self.assertEqual(list(folder.glob("agent-*.json")), locked)
        store.publish(folder, replace(self.session.info, updated=1))
        self.session.reset()
        manual = Session(self.access, [], automatic=False)
        self.addCleanup(manual.reset)
        with patch.object(store, "recover_agents", wraps=store.recover_agents) as sweep:
            manual.save(self.messages, name="independent")
            manual.save(self.messages)
            sweep.assert_called_once_with(manual.root)
        self.assertFalse(locked[0].exists())
        self.assertTrue((folder / "metadata.json").exists())

    def test_mismatched_files_and_unexpected_links_do_not_break_parent(self):
        self.turn({KIM: child(), SOL: child("Good")})
        self.checkpoint().write_bytes(self.checkpoint(SOL).read_bytes())
        alien = self.root / "other"
        alien.write_text("Hold")
        alias = self.folder / agent_store.filename(KIM, 1)
        os.link(alien, alias)
        self.session.load(self.client)
        self.assertEqual(self.session.read_agent(SOL)["report"], "Good")
        with self.assertRaisesRegex(ValueError, "Invalid agent"):
            self.session.read_agent(KIM)
        with self.assertRaisesRegex(ValueError, KIM):
            self.turn({KIM: child()})
        self.assertTrue(alias.exists())
        self.assertEqual(alien.read_text(), "Hold")

    def test_same_slot_restore_cannot_silently_replay_an_old_conversation(self):
        self.turn({KIM: child("First"), SOL: child("Good")})
        original = self.checkpoint()
        backup = original.read_bytes()
        self.turn({KIM: child("Second")})
        self.turn({KIM: child("Third")})
        self.assertEqual(original, self.checkpoint())
        self.session.reset()
        original.write_bytes(backup)
        self.session.load(self.client)
        with self.assertRaisesRegex(ValueError, "Invalid agent"):
            self.session.read_agent(KIM)
        self.assertEqual(self.session.read_agent(SOL)["report"], "Good")
        self.session.close_agents(KIM)
        self.assertFalse(original.exists())

    def test_legacy_checkpoint_remains_readable_until_replaced(self):
        self.turn({KIM: child("Old")})
        folder, path = self.folder, self.checkpoint()
        self.session.reset()
        metadata = folder / "metadata.json"
        index, record = json.loads(metadata.read_text()), json.loads(path.read_text())
        del index["agents"][KIM]["generation"]
        del record["generation"]
        record["version"] = 1
        metadata.write_text(json.dumps(index))
        path.write_text(json.dumps(record))
        self.session.load(self.client)
        self.turn({SOL: child("New")})
        self.session.load(self.client)
        self.assertEqual(self.session.read_agent(KIM)["report"], "Old")
        self.assertEqual(self.session.read_agent(SOL)["report"], "New")
        self.turn({KIM: child("Updated")})
        self.assertIn("generation", self.session.info.agents[KIM])
        self.assertEqual(self.session.read_agent(KIM)["report"], "Updated")

    def test_invalid_index_blocks_cleanup(self):
        self.turn({KIM: child()})
        folder = self.folder
        path = folder / "metadata.json"
        self.session.reset()
        index = json.loads(path.read_text())
        index["agents"][KIM]["slot"] = True
        path.write_text(json.dumps(index))
        store.cleanup(self.session.root, 30)
        with self.assertRaisesRegex(ValueError, "Invalid session"):
            store.metadata(folder)
        self.assertEqual(len(list(folder.glob("agent-*.json"))), 1)

    def test_missing_indexed_slot_preserves_only_that_agents_alternate_without_replaying_it(self):
        self.turn({KIM: child(), SOL: child("Good")})
        folder, remaining = self.folder, self.checkpoint()
        stale = folder / agent_store.filename(SOL, 1)
        stale.write_bytes(b"stale")
        before = self.session.info
        self.session.reset()
        index = before.agents | {KIM: dict(before.agents[KIM], slot=1)}
        damaged = replace(before, agents=index)
        store.publish(folder, damaged)
        store.recover_agents(self.session.root)
        self.assertIn("Missing checkpoint", self.err.getvalue())
        self.assertTrue(remaining.exists())
        self.assertFalse(stale.exists())
        self.session.load(self.client)
        self.assertTrue(self.session.cleanup_pending)
        self.turn({})
        self.assertEqual(store.metadata(folder).agents, index)
        self.assertEqual(self.session.read_agent(SOL)["report"], "Good")
        with self.assertRaises(FileNotFoundError):
            self.session.read_agent(KIM)
        with self.assertRaisesRegex(OSError, KIM):
            self.turn({KIM: child("Overwrite")})
        self.assertIn("Private result", remaining.read_text("utf-8"))
        self.session.close_agents(KIM)
        self.assertFalse(remaining.exists())
        self.assertFalse(self.session.cleanup_pending)

    def fail_first_save(self):
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path.name.startswith("agent-"):
                raise PermissionError("locked")
            unlink(path, *args, **kwargs)

        with (patch.object(store, "publish", side_effect=OSError("disk full")),
              patch.object(Path, "unlink", locked), self.assertRaisesRegex(OSError, "disk full")):
            self.turn({KIM: child()})
        self.assertTrue(self.session.cleanup_pending)
        self.assertIn("cleanup pending", self.err.getvalue())
        path, = self.session.root.glob("*/agent-*.json")
        self.assertIn("Private result", path.read_text("utf-8"))
        return path.parent

    def test_first_save_cleanup_survives_publication_under_a_new_id(self):
        failed = self.fail_first_save()
        with store.acquire(failed, create=False):
            name = self.session.save(self.messages)
            self.assertNotEqual(self.folder, failed)
            self.assertTrue(self.session.cleanup_pending)
        self.session.reset()
        self.session.load(self.client)
        self.assertFalse(self.session.cleanup_pending)
        self.assertFalse(failed.exists())
        self.assertEqual(self.session.read_agent(KIM)["report"], "Private result")
        self.session.reset()
        self.session.delete(name, lambda _: True)
        self.assertFalse(list(self.session.root.glob("*/agent-*")))

    def test_first_save_cleanup_requires_its_marker_and_never_removes_a_publication(self):
        failed = self.fail_first_save()
        marker = failed / store.INITIALIZING
        marker.write_text("other", encoding="ascii")
        self.session.save(self.messages)
        self.assertTrue(self.session.cleanup_pending)
        marker.write_text(failed.name, encoding="ascii")
        published = replace(self.session.info, id=failed.name, name="other")
        store.publish(failed, published)
        self.roster.changes.return_value = {}
        self.session.save(self.messages)
        self.assertEqual(store.metadata(failed), published)
        self.assertTrue((failed / agent_store.filename(KIM, 0)).exists())
        self.assertFalse(self.session.cleanup_pending)

    def test_first_save_can_finish_after_only_the_marker_remains(self):
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path.name == store.INITIALIZING:
                raise PermissionError("locked")
            unlink(path, *args, **kwargs)

        with (patch.object(store, "publish", side_effect=OSError("disk full")),
              patch.object(Path, "unlink", locked), self.assertRaises(OSError)):
            self.turn({KIM: child()})
        failed, = self.session.unpublished
        self.assertEqual(list(failed.iterdir()), [failed / store.INITIALIZING])
        self.session.save(self.messages)
        self.assertFalse(failed.exists())
        self.assertFalse(self.session.cleanup_pending)

        failed.mkdir()
        marker = failed / store.INITIALIZING
        marker.write_text(failed.name, encoding="ascii")
        os.utime(marker, (0, 0))
        store.recover_agents(self.session.root)
        self.assertFalse(failed.exists())

    def test_first_save_rollback_and_orphan_recovery(self):
        with patch.object(store, "publish", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.turn({KIM: child()})
        self.assertFalse(list(self.session.root.glob("*/*")))
        folder = self.session.root / ("c" * 32)
        folder.mkdir()
        marker = folder / store.INITIALIZING
        marker.write_text(folder.name, encoding="ascii")
        (folder / agent_store.filename(KIM, 0)).touch()
        with store.acquire(folder):
            os.utime(marker, (1, 1))
            store.cleanup(self.session.root, 30)
            self.assertTrue(folder.exists())
        unrelated = folder / "notes.txt"
        unrelated.touch()
        store.cleanup(self.session.root, 30)
        self.assertTrue(unrelated.exists())
        unrelated.unlink()
        store.cleanup(self.session.root, 30)
        self.assertFalse(folder.exists())

    def test_expiry_and_explicit_deletion_remove_private_files(self):
        self.turn({KIM: child()})
        folder = self.folder
        store.publish(folder, replace(self.session.info, updated=1))
        self.session.reset()
        store.cleanup(self.session.root, 30)
        self.assertFalse(folder.exists())
        self.turn({KIM: child()})
        folder, name = self.folder, self.session.info.name
        self.session.reset()
        self.session.delete(name, lambda _: True)
        self.assertFalse(folder.exists())

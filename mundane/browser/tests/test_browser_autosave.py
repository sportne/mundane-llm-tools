"""Check manual save, automatic updates and interrupted turns over loopback."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mundane.session_store import metadata, publish
from test_browser import BrowserCase, Chat, EDIT, STOCK


class BrowserAutosaveTests(BrowserCase):
    def writable(self, days=0):
        access = replace(self.chat.context, write_approval="never", history_days=days)
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)

    def test_interruption_receipts_survive_first_manual_save_and_never_replay(self):
        self.writable()
        self.provider.steps.extend([EDIT, {"status": 401}])
        self.submit("Fix it")
        self.chat.run_next()
        state = self.request()
        self.assertTrue(state["dirty"])
        self.assertTrue(state["pendingSave"])
        self.assertFalse(self.chat.context.session_dir.exists())
        self.assertEqual(self.file.read_text(), STOCK.replace(" > ", " >= "))
        selected = self.action("save", name="partial")["selected"]
        folder = self.chat.session.root / selected
        saved = metadata(folder)
        self.assertEqual(saved.turns, 0)
        self.assertNotIn("Fix it", (folder / saved.context).read_text())
        self.assertNotIn("requested", str(saved.work))
        self.file.write_text("changed by a person")
        self.action("new")
        restored = self.action("load", id=selected)
        turn, = restored["turns"]
        self.assertEqual(turn["question"], "Fix it")
        self.assertIn("before retrying", turn["error"])
        receipt, = turn["writes"]
        self.assertEqual((receipt["write"], receipt["text"], receipt["historical"]), ("saved", "stock.py", True))
        self.assertEqual(len(self.provider.requests), 2)
        self.turn("Next", "Reply")
        self.assertNotIn("Fix it", str(self.provider.requests[-1]))
        self.assertEqual(self.file.read_text(), "changed by a person")
        self.action("new")
        resumed = self.action("load", id=selected)
        self.assertEqual([t["question"] for t in resumed["turns"]], ["Next"])
        self.assertEqual(resumed["recentWork"][0]["state"], "failed")
        self.action("new")
        self.action("delete", id=selected, confirm="partial")
        self.assertFalse(folder.exists())

    def test_repeated_clock_does_not_attach_saved_edit_to_next_failure(self):
        self.writable(7)
        self.provider.steps.extend([EDIT, {"status": 401}, {"status": 401}])
        with patch("mundane.browser.operations.now_ms", return_value=1000):
            for question in ("Save this", "Unrelated"):
                self.submit(question)
                self.chat.run_next()
        selected = self.request()["selected"]
        self.action("new")
        state = self.action("load", id=selected)
        self.assertEqual(state["turns"][-1]["question"], "Unrelated")
        self.assertEqual(state["turns"][-1]["writes"], [])
        self.assertEqual([row["outcome"] for row in state["recentWork"]], ["saved"])

    def test_repeated_clock_after_compaction_keeps_old_receipts_separate(self):
        self.writable()
        with patch("mundane.browser.operations.now_ms", return_value=100000):
            self.provider.steps.append(EDIT)
            self.turn("First edit", "Changes made. " * 100)
            selected = self.action("save", name="clock")["selected"]
            self.provider.steps.append({"text": "Brief recap"})
            self.assertNotIn("error", self.action("compact")["result"])
            self.turn("Just ask", "OK")
        self.action("new")
        state = self.action("load", id=selected)
        self.assertEqual(state["turns"][-1]["writes"], [])
        self.assertEqual([row["outcome"] for row in state["recentWork"]], ["saved"])

    def test_provisional_name_masks_headers_before_first_reply(self):
        self.writable(7)
        self.provider.steps.append({"status": 401})
        self.submit("X-API-Key: synthetic")
        self.chat.run_next()
        self.assertTrue(self.chat.session.info.name.startswith("redacted-"))

    def test_manual_failure_before_first_operation_requires_discard(self):
        self.writable()
        self.provider.steps.append({"status": 401})
        self.submit("Unanswered")
        self.chat.run_next()
        self.assertTrue(self.request()["dirty"])
        self.action("new", status=409)

    def test_recent_operations_are_bounded_redacted_and_separate_from_context(self):
        self.writable()
        session = self.chat.session
        self.chat.credentials.append("secret-marker")
        session.sent("Recover", 1000)
        for index in range(130):
            session.record_work("saved", f"secret-marker-{index}.txt", 1000 + index, self.chat.messages)
        session.finish_work("failed")
        selected = self.action("save", name="receipts")["selected"]
        folder = session.root / selected
        info = metadata(folder)
        self.assertEqual(len(info.work), 128)
        self.assertEqual(info.work[0]["name"], "[redacted]-2.txt")
        self.assertNotIn("secret-marker", (folder / "metadata.json").read_text())
        self.assertNotIn(".txt", (folder / info.context).read_text())
        self.chat.credentials.append("2.txt")
        session.save(self.chat.messages)
        self.assertEqual(metadata(folder).work[0]["name"], "[redacted]-[redacted]")
        publish(folder, replace(info, work=[dict(info.work[0], outcome="made-up")]))
        with self.assertRaisesRegex(ValueError, "Invalid session metadata"):
            metadata(folder)

    def test_automatic_first_edit_is_checkpointed_before_answer_and_keeps_history(self):
        self.writable(7)
        complete = self.chat.client.complete
        observed = []

        def inspect(*args, **kwargs):
            if self.chat.session.info:
                info = metadata(self.chat.session.root / self.chat.session.info.id)
                observed.append((info.pending, info.work[-1]["outcome"], info.work[-1]["state"]))
            return complete(*args, **kwargs)

        self.provider.steps.append(EDIT)
        with patch.object(self.chat.client, "complete", side_effect=inspect):
            self.turn("Apply once", "Done")
        self.assertEqual(observed, [("Apply once", "saved", "interrupted")])
        selected = self.request()["selected"]
        folder = self.chat.session.root / selected
        info = metadata(folder)
        self.assertTrue(info.boundary)
        self.assertTrue(info.name.startswith("apply-once-"))
        self.assertIn("Apply once", (folder / "history.jsonl").read_text())
        self.assertEqual(info.work[0]["state"], "answered")
        self.assertFalse(info.pending)
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertEqual(restored["turns"][0]["writes"][0]["text"], "stock.py")
        self.assertFalse(info.compatible(replace(self.chat.context, readable=())))

    def test_pre_edit_failure_has_no_receipt_and_failed_prompt_stays_out_of_history(self):
        self.writable(7)
        self.provider.steps.append({"status": 401})
        self.submit("No action")
        self.chat.run_next()
        selected = self.request()["selected"]
        self.action("new")
        state = self.action("load", id=selected)
        self.assertEqual(state["turns"][0]["writes"], [])
        self.assertEqual(state["recentWork"], [])
        self.turn("Follow up", "OK")
        self.assertNotIn("No action", str(self.provider.requests[-1]))
        self.assertNotIn("No action", (self.chat.session.root / selected / "history.jsonl").read_text())

    def test_work_checkpoint_failure_does_not_repeat_or_misreport_successful_edit(self):
        self.writable()
        self.turn("First", "Reply")
        selected = self.action("save", name="once")["selected"]
        self.provider.steps.extend([EDIT, {"status": 401}])
        self.submit("Change")
        with patch.object(self.chat.session, "publish_work", side_effect=OSError("Disk full")):
            self.chat.run_next()
        state = self.request()
        self.assertIn("Disk full", state["result"]["error"])
        self.assertTrue(state["dirty"])
        self.assertEqual(state["turns"][-1]["writes"][0]["write"], "saved")
        self.assertEqual(len(self.provider.requests), 3)
        self.action("save", name="once")
        self.action("new")
        loaded = self.action("load", id=selected)
        self.assertEqual(loaded["turns"][-1]["writes"][0]["write"], "saved")

    def test_compaction_switches_live_context_at_publication(self):
        self.turn("First", "Long answer. " * 100)
        before = self.action("save", name="notes")
        folder = self.chat.session.root / before["selected"]
        original = metadata(folder)
        self.provider.steps.append({"text": "Discarded recap"})
        with patch("mundane.session_store.publish", side_effect=OSError("Disk full")):
            failed = self.action("compact")
        self.assertIn("Disk full", failed["result"]["error"])
        self.assertEqual(metadata(folder), original)
        self.assertEqual(failed["used"], before["used"])

        unlink = Path.unlink

        def cleanup(path, *args, **kwargs):
            if path == folder / original.context:
                self.assertIn("Brief recap", self.chat.messages[1]["content"])
                raise OSError("Context file busy")
            return unlink(path, *args, **kwargs)

        self.provider.steps.append({"text": "Brief recap"})
        with patch.object(Path, "unlink", cleanup):
            saved = self.action("compact")
        self.assertNotIn("error", saved["result"])
        self.assertFalse(saved["dirty"])
        self.assertEqual(saved["turns"], before["turns"])
        self.assertLess(saved["used"], before["used"])
        self.turn("Next", "Done")
        self.assertIn("Brief recap", self.provider.requests[-1]["messages"][1]["content"])

    def test_unsaved_turn_and_compaction_leave_catalog_to_explicit_refresh(self):
        self.turn("Saved", "One")
        selected = self.action("save", name="notes")["selected"]
        self.action("new")
        folder = self.chat.session.root / selected
        publish(folder, replace(metadata(folder), name="renamed"))
        with patch.object(self.chat.session, "available", wraps=self.chat.session.available) as scan:
            self.turn("Unsaved", "Detailed answer. " * 100)
            self.provider.steps.append({"text": "Brief recap"})
            state = self.action("compact")
            self.assertNotIn("error", state["result"])
            self.assertEqual(state["sessions"][0]["name"], "notes")
            scan.assert_not_called()
        self.assertEqual(self.action("refresh")["sessions"][0]["name"], "renamed")

    def test_save_once_then_switch_and_compact(self):
        self.turn("First", "One")
        root = self.request()["sessionRoot"]
        self.assertEqual(Path(root), self.chat.session.root)
        self.assertFalse(self.chat.context.session_dir.exists())
        selected = self.action("save", name="notes")["selected"]
        self.assertTrue((Path(root + selected) / "metadata.json").is_file())
        self.turn("Second", "Long answer. " * 100)
        state = self.request()
        self.assertFalse(state["dirty"])
        self.assertNotIn("search_history", state["tools"])
        self.assertEqual(state["sessions"][0]["turns"], 2)
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertEqual(restored["turns"], state["turns"])

        self.provider.steps.append({"text": "Brief recap"})
        self.assertFalse(self.action("compact")["dirty"])
        self.action("new")
        restored = self.action("load", id=selected)
        summary, = restored["turns"]
        self.assertIn("Brief recap", summary["answer"])
        self.assertEqual(restored["completed"], 2)
        self.assertFalse(list(self.chat.context.session_dir.rglob("*.jsonl")))

    def test_pending_input_is_redacted_before_generation_and_never_replayed(self):
        self.turn("First", "One")
        selected = self.action("save", name="notes")["selected"]
        folder = self.chat.session.root / selected
        original = metadata(folder)
        self.chat.credentials.append("private-key")
        self.submit("Explain private-key")
        sent = self.request()["active"]["sentAt"]

        def interrupt(*args, **kwargs):
            saved = metadata(folder)
            self.assertEqual(saved.pending, "Explain [redacted]")
            self.assertEqual((saved.turns, saved.context), (1, original.context))
            self.assertNotIn("Explain", (folder / saved.context).read_text(encoding="utf-8"))
            self.request("/api/cancel", {"id": self.request()["active"]["id"]}, status=202)
            return {"role": "assistant", "content": "Late reply"}

        with patch.object(self.chat.client, "complete", side_effect=interrupt) as generate:
            self.chat.run_next()
        generate.assert_called_once()
        stopped = self.request()["turns"][-1]
        self.assertIn("Stopped", stopped["error"])
        self.assertEqual(stopped["sentAt"], sent)
        self.assertIsNone(stopped["receivedAt"])
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertEqual(restored["completed"], 1)
        pending = restored["turns"][-1]
        self.assertEqual(pending["question"], "Explain [redacted]")
        self.assertTrue(pending["error"])
        self.assertIsNone(pending["answer"])
        self.assertEqual(pending["sentAt"], sent)
        self.assertIsNone(pending["receivedAt"])
        self.turn("Next", "Two")
        messages = self.provider.requests[-1]["messages"]
        self.assertEqual([m["content"] for m in messages[1:]], ["First", "One", "Next"])
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertEqual([t["question"] for t in restored["turns"]], ["First", "Next"])

    def test_failed_pending_write_blocks_request_and_keeps_previous_save(self):
        self.turn("First", "One")
        selected = self.action("save", name="notes")["selected"]
        folder = self.chat.session.root / selected
        original = metadata(folder)
        self.submit("Second")
        with patch("mundane.session_store.publish", side_effect=OSError("Disk full")):
            self.chat.run_next()
        self.assertIn("Disk full", self.request()["turns"][-1]["error"])
        self.assertEqual(len(self.provider.requests), 1)
        self.assertEqual(metadata(folder), original)

    def test_retry_failed_autosave_retains_original_history_after_compaction(self):
        self.chat = self.server.chat = Chat(self.chat.client, replace(self.chat.context, history_days=14))
        self.turn("First", "One")
        selected = self.action("save", name="notes")["selected"]

        def save_only_pending(folder, info):
            if not info.pending:
                raise OSError("Disk full")
            publish(folder, info)

        with (patch("mundane.session_store.publish", save_only_pending),
              patch("mundane.browser.chat.catalog", side_effect=OSError("Unavailable"))):
            self.turn("Second", "Detailed answer. " * 100)
        failed = self.request()
        self.assertTrue(failed["dirty"])
        self.assertIn("Disk full", failed["result"]["error"])
        self.assertIn("before sending another message", failed["result"]["error"])
        self.action("new", status=409)
        self.assertFalse(self.action("save", name="notes")["dirty"])
        self.provider.steps.append({"text": "Recap"})
        self.assertLess(self.action("compact")["used"], failed["used"])
        self.action("new")
        self.assertEqual(self.action("load", id=selected)["turns"], failed["turns"])

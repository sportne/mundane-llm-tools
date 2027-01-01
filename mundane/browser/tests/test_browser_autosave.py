"""Check manual save, automatic updates and interrupted turns over loopback."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mundane.session_store import metadata, publish
from test_browser import BrowserCase, Chat


class BrowserAutosaveTests(BrowserCase):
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

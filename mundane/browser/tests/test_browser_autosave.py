"""Check manual save, automatic updates and interrupted turns over loopback."""

from unittest.mock import patch

from mundane.session_store import metadata
from test_browser import BrowserCase


class BrowserAutosaveTests(BrowserCase):
    def test_save_once_then_switch_and_compact(self):
        self.turn("First", "One")
        self.assertFalse(self.chat.context.session_dir.exists())
        selected = self.action("save", name="notes")["selected"]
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

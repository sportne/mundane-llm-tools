"""Resume kept CLI chats across processes with history disabled."""

import unittest

from mundane.access import Access
from mundane.session_store import metadata
from mundane.sessions import Session
from scratch import scratch_workspace
from test_cli import session


class AutosaveTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.sessions = self.root / ".mundane-llm-tools" / "sessions"

    def test_save_once_then_resume_and_compact(self):
        steps = [{"text": "First answer"}, {"text": "Notes"}, {"text": "Second answer"}]
        result, requests = session(self.root, steps, questions="First\n/save\nSecond\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(requests), 3)
        path, = self.sessions.glob("*/metadata.json")
        saved = metadata(path.parent)
        self.assertTrue(saved.kept)
        self.assertEqual(saved.turns, 2)

        result, requests = session(self.root, [{"text": "Recap"}], flags=("--resume",), questions="/compact\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Second answer", requests[0]["messages"][-1]["content"])
        result, requests = session(self.root, [{"text": "Third answer"}, {"text": "Temporary"}],
                                   questions=f"/load {saved.name}\nThird\n/clearctx\nUnrelated\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([m["content"] for m in requests[0]["messages"][1:]],
                         ["Earlier conversation summary:\nRecap", "Third"])
        self.assertNotIn("search_history", str(requests))
        self.assertEqual(metadata(path.parent).turns, 3)
        self.assertEqual(list(self.sessions.glob("*/metadata.json")), [path])
        self.assertFalse(list(self.sessions.rglob("*.jsonl")))

    def test_failed_request_recovered_without_replay(self):
        steps = [{"text": "Done"}, {"text": "Notes"}, {"status": 400}]
        result, _ = session(self.root, steps, questions="First\n/save\nInterrupted question\n")
        self.assertEqual(result.returncode, 1, result.stderr)
        result, requests = session(self.root, [{"text": "Next answer"}], flags=("--resume",), questions="Next\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Interrupted question", result.stderr)
        request, = requests
        self.assertEqual([m["content"] for m in request["messages"][1:]], ["First", "Done", "Next"])
        result, requests = session(self.root, [], flags=("--resume",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Interrupted question", result.stderr)
        self.assertFalse(requests)

    def test_invalid_prompt_cannot_corrupt_saved_metadata(self):
        access = Access(self.root, (self.root,), (), self.root / "config.toml")
        chat = Session(access, [], automatic=False)
        self.addCleanup(chat.reset)
        messages = [{"role": "system", "content": "Rules"}, {"role": "user", "content": "First"},
                    {"role": "assistant", "content": "Done"}]
        chat.completed("First", "Done", messages)
        chat.save(messages, name="notes")
        original = chat.info
        with self.assertRaises(ValueError):
            chat.sent("Invalid \udc80")
        self.assertEqual(metadata(chat.root / original.id), original)

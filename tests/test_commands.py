import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from mundane import commands, sessions
from mundane.access import Access
from mundane.config import Model


class SessionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.access = Access(root, (root,), (root,), root / "config.toml")
        self.directory = self.access.session_dir
        self.client = Mock(model=Model("url", "test", context_window=8192))
        self.client.diagnostics.secrets = ["hidden-key"]
        self.messages = [{"role": "system", "content": "private prompt"},
                         {"role": "user", "content": "hello"},
                         {"role": "assistant", "content": "hidden-key"}]

    def test_failed_naming_redaction_collisions_and_permissions(self):
        self.client.complete.side_effect = OSError("offline")
        with patch("mundane.sessions.datetime") as clock:
            clock.now.return_value = datetime(2026, 4, 1, 12)
            first = sessions.save(self.directory, self.client, self.messages)
            second = sessions.save(self.directory, self.client, self.messages)
        self.assertEqual(first, "session-20260401-120000")
        self.assertEqual(second, first + "-1")
        self.assertNotIn("hidden-key", str(self.client.complete.call_args))
        self.assertEqual(sessions.load(self.directory, first)[-1]["content"], "[redacted]")
        self.assertEqual(self.messages[-1]["content"], "hidden-key")
        for check in (self.access.check_read, self.access.check_write):
            with self.assertRaises(PermissionError):
                check(f".mundane-llm-tools/{first}.json")

    def test_invalid_session_or_failed_compaction_keeps_history(self):
        self.directory.mkdir()
        name = "example-20260401-120000"
        path = self.directory / (name + ".json")
        before = list(self.messages)
        for history in (self.messages, [], [{"role": "assistant", "tool_calls": [1]}],
                        [{"role": "tool", "content": "x"}, self.messages[-1]]):
            path.write_text(json.dumps({"version": 1, "messages": history}), encoding="utf-8")
            with self.assertRaises(ValueError):
                commands.run("/load " + name, self.client, self.messages, {}, self.directory)
            self.assertEqual(self.messages, before)
        with self.assertRaises(ValueError):
            sessions.load(self.directory, "../" + name)
        self.client.complete.return_value = {"content": ""}
        with self.assertRaises(RuntimeError):
            commands.run("/compact", self.client, self.messages, {}, self.directory)
        self.assertEqual(self.messages, before)

    def test_no_save_or_load_through_directory_link(self):
        other = self.directory.parent / "other"
        other.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(other), str(self.directory))
        else:
            self.directory.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            sessions.save(self.directory, self.client, self.messages)
        with self.assertRaises(ValueError):
            sessions.load(self.directory, "stock-20260401-120000")
        self.client.complete.assert_not_called()
        self.assertEqual(list(other.iterdir()), [])

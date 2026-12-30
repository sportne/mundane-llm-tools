"""Exercise /tools against a provider that can ignore the offered schemas."""

import unittest

from fake_provider import READ, STOCK
from scratch import scratch_workspace
from test_cli import session


class ToolSelectionTests(unittest.TestCase):
    def test_disable_all_then_enable_one_without_losing_context(self):
        root = self.enterContext(scratch_workspace())
        (root / "stock.py").write_text(STOCK, encoding="utf-8")
        steps = [READ, {"echo": True}, {"text": "Direct reply"}, READ, {"echo": True}]
        questions = ("/tools off read_file\n/tools\nRead\n/tools off all\nHello\n"
                     "/tools on read_file\nTry again\n")
        result, requests = session(root, steps, questions=questions)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stderr, r"read_file\s+off\b")
        first, denied, plain, retry, accepted = requests
        self.assertNotIn("read_file", [tool["function"]["name"] for tool in first["tools"]])
        self.assertIn("Tool unavailable", denied["messages"][-1]["content"])
        self.assertNotIn("available > requested", str(plain))
        self.assertNotIn("tools", plain)
        self.assertEqual([tool["function"]["name"] for tool in retry["tools"]], ["read_file"])
        self.assertEqual(retry["messages"][-2]["content"], "Direct reply")
        self.assertIn("available > requested", accepted["messages"][-1]["content"])

    def test_tools_on_cannot_add_ungranted_writes(self):
        root = self.enterContext(scratch_workspace())
        result, requests = session(root, [], questions="/tools on edit_file\n")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("unavailable chat tool", result.stderr)
        self.assertFalse(requests)

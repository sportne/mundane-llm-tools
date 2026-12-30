"""Verify opt-in timing labels without writing chat or provider data to stderr."""

import io
import sys
from contextlib import redirect_stderr
from unittest.mock import patch

from test_browser import BrowserCase, READ
from mundane.browser import demo
from mundane.browser.__main__ import main


class BrowserTimingTests(BrowserCase):
    def test_verbose_reports_queue_roles_tool_and_total_without_payloads(self):
        config = self.provider.write_config(self.root, delegated=True)
        args = ["--workspace", str(self.root), "--config", str(config), "--no-open", "--model", "private-model"]
        for flags in ([], ["--verbose"]):
            self.provider.steps.extend([{"text": 'REQUEST: read_file {"path":"stock.py"}'}, READ,
                                        {"text": "ANSWER: Private answer"}, {"text": "ANSWER"}])
            with redirect_stderr(io.StringIO()) as log, patch("mundane.browser.__main__.serve") as serve:
                self.assertEqual(main(args + flags), 0)
                self.chat = self.server.chat = serve.call_args.args[0]
                self.addCleanup(self.chat.session.reset)
                self.chat.credentials.append("test-credential")
                self.submit("Private question test-credential")
                self.chat.run_next()
            self.assertEqual(self.request()["turns"][0]["answer"], "Private answer")
            if not flags:
                self.assertEqual(log.getvalue(), "")
                continue
            for label in ("queue chat", "response reasoning", "response translator", "tool read_file", "action chat"):
                self.assertRegex(log.getvalue(), label + r" \(\d+\.\d+s\)")
            for private in ("Private question", "Private answer", "test-credential", "private-model",
                            "stock.py", "available > requested", self.provider.url):
                self.assertNotIn(private, log.getvalue())

    def test_demo_verbose_runs_the_same_timed_queue(self):
        def exercise(chat, *, launch, parallel):
            self.assertFalse(parallel)
            self.assertFalse(launch)
            self.chat = self.server.chat = chat
            self.submit("Explain stock")
            self.chat.run_next()
            self.assertIn("available > requested", self.request()["turns"][0]["answer"])

        with (patch.object(sys, "argv", ["demo", "--verbose", "--no-open"]), patch.object(sys, "path", sys.path.copy()),
              patch.object(demo, "serve", exercise), patch.object(demo, "pause"), patch.object(demo, "seed"),
              patch.object(demo, "repository", return_value=False), redirect_stderr(io.StringIO()) as log):
            demo.main()
        self.assertIn("queue chat", log.getvalue())
        self.assertIn("action chat", log.getvalue())
        self.assertNotIn("Explain stock", log.getvalue())

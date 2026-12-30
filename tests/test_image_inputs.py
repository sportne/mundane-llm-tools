"""Exercise one-turn local image attachments through the CLI."""

import base64
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import READ, STOCK, running_provider
from mundane.__main__ import main
from scratch import scratch_workspace
from test_cli import session


# A 2x2 PNG. Keeping the fixture inline avoids requiring an image library.
PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAACXBIWXMAAAABAAAA"
       "AQBPJcTWAAAAE0lEQVR4nGP8+/cvAwMDCwMYAAAjzAL962fXNwAAAABJRU5ErkJggg==")


class ImageInputTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.png = base64.b64decode(PNG.split(",")[1])

    def interactive(self, questions, steps, *, models=None):
        (self.root / "sample.png").write_bytes(self.png)
        provider = self.enterContext(running_provider(steps, models=models))
        config = provider.write_config(self.root)
        stream = io.StringIO(questions)
        stream.isatty = lambda: True
        with patch("sys.stdin", stream), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
        self.assertEqual(code, 0, err.getvalue())
        return err.getvalue(), provider.requests

    def test_queued_image_keeps_its_destination_until_sent_or_detached(self):
        questions = ("/models\n/model text-only\n/attach sample.png\n/model\n/model text-only\n"
                     "/model --reset\n/model other\nInspect\n/attach sample.png\n/detach\n/model other\nNext\n")
        err, requests = self.interactive(questions, [{"text": "First"}, {"text": "Second"}],
                                         models=[{"id": "text-only", "capabilities": {"vision": False}}])
        listing, first, second = requests
        self.assertEqual(listing["method"], "GET")
        self.assertIn("including metadata", err)
        self.assertIn("No vision", err)
        self.assertIn("1 image -> text-only", err)
        errors = [line for line in err.splitlines() if "Command failed" in line]
        self.assertEqual(len(errors), 2, err)
        for error in errors:
            self.assertIn("/detach", error)
        self.assertEqual(first["model"], "text-only")
        self.assertIn(PNG, str(first))
        self.assertEqual(second["model"], "other")
        self.assertNotIn(PNG, str(second) + err)

    def test_failed_attach_reports_remaining_images_and_failed_send_requires_reattachment(self):
        questions = "/attach missing.png\n/attach sample.png\n/attach missing.png\nInspect\nNext\n"
        err, requests = self.interactive(questions, [{"status": 400}, {"text": "Plain"}])
        self.assertIn("No images pending.", err)
        self.assertIn("1 image still pending.", err)
        self.assertIn("Reattach", err)
        failed, next_request = requests
        self.assertIn(PNG, str(failed))
        self.assertNotIn(PNG, str(next_request) + err)
        self.assertEqual(next_request["messages"][-1]["content"], "Next")

    def test_resume_unanswered_image_turn_reminds_without_replaying(self):
        (self.root / "sample.png").write_bytes(self.png)
        steps = [{"text": "Started"}, {"text": "Notes"}, {"status": 400}]
        result, _ = session(self.root, steps, questions="Start\n/save\n/attach sample.png\nInspect\n")
        self.assertEqual(result.returncode, 1, result.stderr)
        resumed, requests = session(self.root, [{"text": "Plain"}], flags=("--resume",), questions="Next\n")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertIn("Inspect", resumed.stderr)
        self.assertIn("Reattach", resumed.stderr)
        self.assertNotIn(PNG, resumed.stderr + str(requests))
        request, = requests
        self.assertEqual([m["content"] for m in request["messages"][1:]], ["Start", "Started", "Next"])

    def test_attach_for_one_turn_only_and_omit_image_from_trace_and_saved_chat(self):
        (self.root / "stock.py").write_text(STOCK, encoding="utf-8")
        (self.root / "sample file.png").write_bytes(self.png)
        steps = [{"text": "Plain"}, READ, {"text": "Compared"}, {"text": "Notes"}, {"text": "Next"}]
        questions = ("/attach sample file.png\n/detach\nHello\n/attach sample file.png\nCompare\n"
                     "/save\nFollow up\n")
        result, requests = session(self.root, steps, questions=questions, access='writable_dirs=["."]\n',
                                   flags=("--verbose", "--trace", "trace.jsonl"))
        self.assertEqual(result.returncode, 0, result.stderr)
        plain, first, second, naming, later = requests
        self.assertEqual(plain["messages"][-1]["content"], "Hello")
        for request in (first, second):
            self.assertEqual(request["messages"][3]["content"], [
                dict(type="text", text="Compare"), dict(type="image_url", image_url=dict(url=PNG))])
        marker = "Compare\n\n[1 image attached, omitted from saved chat]"
        self.assertEqual(later["messages"][3]["content"], marker)
        trace = (self.root / "trace.jsonl").read_text(encoding="utf-8")
        self.assertIn("1 image attached", trace)
        saved = self.root / ".mundane-llm-tools"
        stored = "".join(p.read_text(encoding="utf-8") for p in saved.rglob("*.json*"))
        self.assertIn("1 image attached", stored)
        outside = str([plain, naming, later]) + trace + stored + result.stderr + result.stdout
        self.assertNotIn(PNG.split(",")[1], outside)

    def test_clear_context_drops_queued_images(self):
        (self.root / "sample.png").write_bytes(self.png)
        result, requests = session(self.root, [{"text": "Plain"}],
                                   questions="/attach sample.png\n/clearctx\nHello\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests[0]["messages"][-1]["content"], "Hello")

    def test_attach_requires_workspace_read_access(self):
        (self.root.parent / "outside.png").write_bytes(self.png)
        result, requests = session(self.root, [], questions="/attach ../outside.png\nInspect\n")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("readable", result.stderr.lower())
        self.assertFalse(requests)

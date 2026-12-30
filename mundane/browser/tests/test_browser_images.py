"""Exercise inline images at the browser and model request boundaries."""

import base64
import io
import json
import struct
import zlib
from dataclasses import replace
from unittest.mock import patch

from test_browser import BrowserCase, Chat, Client, Model, READ
from test_client import responses_reply
from test_image_inputs import PNG
from mundane.diagnostics import Diagnostics


# Small, valid JPEG and WebP files for the other accepted MIME types.
JPEG = ("data:image/jpeg;base64,/9j/4AAQSkZJRgABAgAAAQABAAD/2wBDAAgEBAQEBAUFBQUFBQYGBgYGBgYGBgYG"
        "BgYHBwcICAgHBwcGBgcHCAgICAkJCQgICAgJCQoKCgwMCwsODg4RERT/xABLAAEBAAAAAAAAAAAAAAAAAAAABwEBA"
        "AAAAAAAAAAAAAAAAAAAABABAAAAAAAAAAAAAAAAAAAAABEBAAAAAAAAAAAAAAAAAAAAAP/AABEIAAIAAgMBIgACEQA"
        "DEQD/2gAMAwEAAhEDEQA/AL+AD//Z")
WEBP = "data:image/webp;base64,UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoCAAIAAgA0JaQAA3AA/vuUAAA="


class BrowserImageTests(BrowserCase):
    def images(self, images, *, question="Compare", status=202):
        data = dict(question=question, revision=self.request()["revision"], images=images)
        self.request("/api/chat", data, status=status, timeout=10)

    def test_only_current_primary_rounds_receive_images(self):
        access = replace(self.chat.context, history_days=14)
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)
        self.action("delegation", enabled=True)
        urls = [PNG, JPEG, WEBP]
        self.provider.steps.extend([{"text": 'REQUEST: read_file {"path":"stock.py"}'}, READ,
                                    {"text": "ANSWER: Done."}, {"text": "ANSWER"}])
        self.images(urls)
        marker = "Compare\n\n[3 images attached, omitted from saved chat]"
        active = self.request()
        self.assertEqual(active["active"]["question"], marker)
        self.chat.run_next()
        state = self.request()
        self.assertEqual(state["turns"][0]["question"], marker)
        self.assertEqual(state["turns"][0]["answer"], "Done.")
        first, translator, second, final = self.provider.requests
        for request in (first, second):
            text, *parts = request["messages"][1]["content"]
            self.assertEqual(text, dict(type="text", text="Compare"))
            self.assertEqual(parts, [dict(type="image_url", image_url=dict(url=url)) for url in urls])
        selected = state["selected"]
        self.action("new")
        self.action("load", id=selected)
        self.action("delegation", enabled=False)
        self.turn("Next", "Reply")
        later = self.provider.requests[-1]
        self.assertEqual(later["messages"][1]["content"], marker)
        folder = self.chat.session.root / selected
        stored = "".join(p.read_text(encoding="utf-8") for p in folder.glob("*.json*"))
        self.assertIn("3 images attached", (folder / "history.jsonl").read_text(encoding="utf-8"))
        for url in urls:
            self.assertNotIn(url.split(",")[1], stored + str([active, state, translator, final, later]))

    def test_responses_tool_rounds_keep_image_out_of_trace_and_followup(self):
        trace = io.StringIO()
        model = Model(self.provider.url, "test", api="responses")
        self.chat = self.server.chat = Chat(Client(model, Diagnostics(trace=trace)), self.chat.context)
        self.addCleanup(self.chat.session.reset)
        call = dict(type="function_call", name="read_file", arguments='{"path":"stock.py"}', call_id="read")
        replies = [responses_reply(call), responses_reply(dict(type="output_text", text="Done")),
                   responses_reply(dict(type="output_text", text="Next"))]
        with patch.object(self.chat.client.opener, "open", side_effect=replies) as send:
            self.images([PNG])
            self.chat.run_next()
            self.submit("Follow up")
            self.chat.run_next()
        first, second, later = [json.loads(c.args[0].data) for c in send.call_args_list]
        for request in (first, second):
            self.assertEqual(request["input"][0]["content"], [
                dict(type="input_text", text="Compare"), dict(type="input_image", image_url=PNG)])
        self.assertEqual(second["input"][-1]["type"], "function_call_output")
        self.assertIn("1 image attached", trace.getvalue())
        self.assertNotIn(PNG.split(",")[1], trace.getvalue() + str(later))

    def test_provider_echo_is_rejected_before_trace_and_saved_pending_recovery(self):
        trace = self.chat.client.diagnostics.trace = io.StringIO()
        self.turn("Original", "Reply")
        selected = self.action("save", name="private")["selected"]
        parts = [dict(type="text", text=PNG[:67]), dict(type="text", text=PNG[67:])]
        for reply in ({"echo": True}, {"text": parts}):
            self.provider.steps.append(reply)
            self.images([PNG])
            self.chat.run_next()
            failed = self.request()
            self.assertIn("echoed an image", failed["turns"][-1]["error"] or "")
            self.assertEqual(failed["turns"][-1]["imageCount"], 1)
            self.assertEqual(failed["completed"], 1)
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertIn("1 image attached", restored["turns"][-1]["question"])
        self.assertEqual(restored["turns"][-1]["imageCount"], 1)
        self.turn("Continue", "Next")
        later = self.provider.requests[-1]
        self.assertEqual([m["content"] for m in later["messages"][1:]], ["Original", "Reply", "Continue"])
        self.assertNotIn(PNG.split(",")[1], trace.getvalue() + str([failed, restored, later]))

    def test_invalid_images_never_start_a_turn(self):
        initial = self.request()
        for images in (None, PNG, [True], [{"url": PNG}], [PNG] * 5, ["https://other.invalid/a.png"],
                       ["data:image/svg+xml;base64,PHN2Zy8+"], [PNG.replace("png", "jpeg")],
                       ["data:image/png;base64,AAAA"], [PNG + "!"], [PNG.rstrip("=")]):
            self.images(images, status=400)
        self.images([PNG], question="  ", status=400)
        self.assertEqual(self.request(), initial)
        self.assertFalse(self.provider.requests)

    def test_decoded_size_limit_applies_to_the_whole_request(self):
        # Pad a valid PNG with an ancillary text chunk. Exercise both sides of the limit.
        prefix, data = PNG.split(",")
        raw = base64.b64decode(data)

        def padded(size):
            chunk = b"tEXtNote\0" + b"x" * (size - len(raw) - 17)
            block = struct.pack(">I", len(chunk) - 4) + chunk + struct.pack(">I", zlib.crc32(chunk))
            return prefix + "," + base64.b64encode(raw[:-12] + block + raw[-12:]).decode()

        quarter = 6 * 1024 * 1024 // 4
        image = padded(quarter)
        self.images([image] * 3 + [padded(quarter + 1)], status=413)
        self.assertIsNone(self.request()["active"])
        self.images([image] * 4)
        active = self.request()["active"]
        self.assertIn("4 images attached", active["question"])
        self.request("/api/cancel", {"id": active["id"]}, status=202)
        self.chat.run_next()
        self.assertFalse(self.provider.requests)

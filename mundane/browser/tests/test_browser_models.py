"""Exercise chat model actions over loopback, with keyed HTTPS providers mocked."""

import io
import json
import os
from unittest.mock import patch

from test_browser import BrowserCase, Chat, Client, Model
from test_client import response, responses_reply
from fake_provider import READ
from mundane.browser.demo import DemoClient


class BrowserModelTests(BrowserCase):
    def test_vision_and_context_follow_explicit_primary_discovery_and_selected_id(self):
        initial = self.request()
        self.assertIsNone(initial["primaryVision"])
        self.assertIsNone(initial["primaryContext"])
        self.assertEqual(initial["primaryRevision"], 0)
        self.assertFalse(self.provider.requests)
        self.provider.models = [{"id": "test", "context_length": 4096, "capabilities": {"vision": False}},
                                {"id": "other", "max_model_len": 65536, "capabilities": ["vision"]}]
        translator = self.action("models", role="translator")
        self.assertIsNone(translator["primaryVision"])
        self.assertIsNone(translator["primaryContext"])
        listed = self.action("models")
        self.assertEqual((listed["primaryVision"], listed["primaryContext"]), ("No", 4096))
        self.action("model", role="translator", name="other")
        same = self.action("model", role="primary", name="test")
        self.assertEqual((same["primaryRevision"], same["primaryVision"]), (0, "No"))
        other = self.action("model", role="primary", name="other")
        self.assertEqual((other["primaryRevision"], other["primaryVision"]), (1, "Yes"))
        self.assertEqual((other["primaryContext"], other["window"]), (65536, initial["window"]))
        self.provider.models = None
        failed = self.action("models")
        self.assertIn("error", failed["result"])
        self.assertEqual(failed["primaryVision"], "Yes")
        self.assertEqual(failed["primaryContext"], 65536)
        self.provider.models = [{"id": "other", "context_length": True, "context_window": -1,
                                 "max_model_len": "1024", "capabilities": ["tools"]}]
        refreshed = self.action("models")
        self.assertIsNone(refreshed["primaryVision"])
        self.assertIsNone(refreshed["primaryContext"])
        reset = self.action("model", role="primary", name=None)
        self.assertEqual((reset["primaryRevision"], reset["primaryVision"]), (2, None))
        self.assertIsNone(reset["primaryContext"])
        self.assertEqual(self.provider.requests, [{"method": "GET", "path": "/v1/models"}] * 4)

    def responses_chat(self):
        model = Model(self.provider.url, "original", api="responses", reasoning_effort="low")
        self.chat = self.server.chat = Chat(Client(model), self.chat.context)
        self.addCleanup(self.chat.session.reset)

    def test_switch_responses_model_keeps_tools_without_private_reasoning(self):
        self.responses_chat()
        reasoning = dict(type="reasoning", id="rs1", summary=[], encrypted_content="opaque" * 200)
        call = dict(type="function_call", call_id="read", name="read_file", arguments='{"path":"stock.py"}')
        replies = [responses_reply(reasoning, call), responses_reply(dict(type="output_text", text="Read.")),
                   responses_reply(dict(type="output_text", text="Second reply"))]
        with patch.object(self.chat.client.opener, "open", side_effect=replies) as send:
            self.submit("Read stock.py")
            self.chat.run_next()
            used = self.request()["used"]
            self.assertEqual(self.action("model", role="primary", name="original")["used"], used)
            switched = self.action("model", role="primary", name="next")
            self.submit("Which line?")
            self.chat.run_next()
        _, earlier, later = [json.loads(c.args[0].data) for c in send.call_args_list]
        self.assertIn(reasoning, earlier["input"])
        self.assertEqual(later["model"], "next")
        self.assertNotIn("opaque", str(later))
        self.assertIn(call, later["input"])
        result, = [item for item in later["input"] if item["type"] == "function_call_output"]
        self.assertEqual(result["call_id"], "read")
        self.assertIn("available > requested", result["output"])
        self.assertLess(switched["used"], used)

    def test_switch_and_reset_while_discovery_and_auth_stay_with_each_role(self):
        self.enterContext(patch.dict(os.environ, REASON_KEY="primary-secret", TRANSLATE_KEY="helper-secret"))
        send = self.enterContext(patch("mundane.client.make_opener")).return_value.open
        send.side_effect = [
            io.BytesIO(b'{"data":[{"id":"reason-v2"}]}'), io.BytesIO(b'{"data":[{"id":"helper-v2"}]}'),
            response("ANSWER: First reply"), response("ANSWER"),
            response("ANSWER: Second reply"), response("ANSWER"),
        ]
        primary = "https://reason.invalid/v1"
        translator = "https://translate.invalid/api"
        model = Model(primary, "reason", "REASON_KEY", translator=Model(translator, "helper", "TRANSLATE_KEY"))
        self.chat = self.server.chat = Chat(Client(model), self.chat.context)
        self.addCleanup(self.chat.session.reset)
        initial = self.request()
        self.assertTrue(initial["delegated"])
        self.assertTrue(initial["translatorConfigured"])
        self.assertEqual((initial["defaultModel"], initial["defaultTranslator"]), ("reason", "helper"))
        self.assertFalse(self.action("delegation", enabled=False)["delegated"])
        for role, name in [("primary", "reason-v2"), ("translator", "helper-v2")]:
            result = self.action("models", role=role)["result"]
            self.assertEqual(result["role"], role)
            self.assertEqual(result["models"][0][0], name)
            state = self.action("model", role=role, name=name)
        self.assertEqual((state["model"], state["translator"]), ("reason-v2", "helper-v2"))
        self.assertTrue(self.action("delegation", enabled=True)["delegated"])
        self.submit("First")
        self.chat.run_next()
        reset = self.action("model", role="primary", name=None)
        self.assertEqual((reset["model"], reset["translator"]), ("reason", "helper-v2"))
        reset = self.action("model", role="translator", name=None)
        self.assertEqual((reset["model"], reset["translator"]), ("reason", "helper"))
        self.submit("Second")
        self.chat.run_next()
        self.assertEqual([t["answer"] for t in self.request()["turns"]], ["First reply", "Second reply"])
        requests = [call.args[0] for call in send.call_args_list]
        self.assertEqual([r.get_method() for r in requests], ["GET", "GET"] + ["POST"] * 4)
        self.assertEqual([r.full_url for r in requests], [primary + "/models", translator + "/models"] +
                         [primary + "/chat/completions", translator + "/chat/completions"] * 2)
        self.assertEqual([r.get_header("Authorization") for r in requests],
                         ["Bearer primary-secret", "Bearer helper-secret"] * 3)
        self.assertEqual([json.loads(r.data)["model"] for r in requests[2:]],
                         ["reason-v2", "helper-v2", "reason", "helper"])

    def test_model_actions_cannot_introduce_endpoints_or_credentials(self):
        self.action("models", role="other", status=400)
        self.action("model", role="primary", name="changed", base_url="https://other.invalid", status=400)
        self.action("model", role="primary", name="bad\nname", status=400)
        self.chat.credentials.append("private-key")
        for role in ("primary", "translator"):
            state = self.action("model", role=role, name="private-key")
            self.assertIn("error", state["result"])
            self.assertNotIn("private-key", str(state))
            self.assertEqual(state["model"], "test")
            self.assertEqual(state["translator"], "test")
        self.assertFalse(self.provider.requests)

    def test_delegation_only_changes_between_turns_and_preserves_tool_history(self):
        initial = self.request()
        self.assertTrue(initial["canDelegate"])
        self.assertFalse(initial["delegated"])
        self.assertFalse(initial["translatorConfigured"])
        self.assertEqual(initial["defaultTranslator"], "test")
        self.action("delegation", enabled=1, status=400)
        self.provider.models = [{"id": "helper"}]
        listing = self.action("models", role="translator")
        self.assertEqual(listing["result"]["models"][0][0], "helper")
        self.assertFalse(self.action("model", role="translator", name="helper")["delegated"])
        self.assertTrue(self.action("delegation", enabled=True)["delegated"])
        self.provider.steps.extend([{"text": 'REQUEST: read_file {"path":"stock.py"}'}, READ,
                                    {"text": "ANSWER: Found."}, {"text": "ANSWER"}])
        self.submit("Read stock.py")
        self.action("delegation", enabled=False, status=409)
        self.chat.run_next()
        self.assertEqual([r["model"] for r in self.provider.requests[1:]], ["test", "helper"] * 2)
        selected = self.action("save", name="shared")["selected"]
        native = self.action("delegation", enabled=False)
        self.assertFalse(native["delegated"])
        self.assertEqual(native["translator"], "helper")
        self.assertEqual(native["selected"], selected)
        self.turn("Continue", "Done.")
        request = self.provider.requests[-1]
        self.assertIn("tools", request)
        self.assertNotIn("stop", request)
        self.assertIn("available > requested", str(request["messages"]))
        self.assertEqual(request["messages"][-2]["content"], "Found.")
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertEqual([t["answer"] for t in restored["turns"]], ["Found.", "Done."])

    def test_responses_cannot_enable_delegation(self):
        self.responses_chat()
        self.assertFalse(self.request()["canDelegate"])
        state = self.action("delegation", enabled=True)
        self.assertIn("error", state["result"])
        self.assertFalse(state["delegated"])
        self.assertIsNone(state["translator"])
        self.assertFalse(self.provider.requests)

    def test_demo_reads_current_file_in_both_modes_without_a_provider(self):
        self.chat = self.server.chat = Chat(DemoClient(self.chat.client.model), self.chat.context)
        self.addCleanup(self.chat.session.reset)
        self.enterContext(patch("mundane.browser.demo.pause"))
        for enabled, comparison in [(True, ">"), (False, ">=")]:
            line = f"return available {comparison} requested"
            self.file.write_text(line, encoding="utf-8")
            self.assertEqual(self.action("delegation", enabled=enabled)["delegated"], enabled)
            self.submit("Show stock.py")
            self.chat.run_next()
            self.assertIn(line, self.request()["turns"][-1]["answer"])
        self.assertFalse(self.provider.requests)

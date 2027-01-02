"""Exercise the browser transcript and remote service boundary offline."""

import os
import time
from dataclasses import replace
from unittest.mock import patch
from urllib.error import HTTPError

from test_browser import BrowserCase, Chat
from mundane.context import compact
from mundane.message_times import CompactionSummary
from mundane.browser.conversations import public_turn, transcript
from test_services import SETTINGS, TOKENS, payload


class TranscriptTests(BrowserCase):
    def test_message_times_and_models_survive_reload_without_reaching_provider(self):
        before = time.time_ns() // 1_000_000
        self.provider.steps.append({"text": "One"})
        self.submit("First")
        sent = self.request()["active"]["sentAt"]
        self.assertIs(type(sent), int)
        generation = time.time_ns() // 1_000_000
        self.assertLessEqual(before, sent)
        self.assertLessEqual(sent, generation)
        self.chat.run_next()
        first, = self.request()["turns"]
        self.assertEqual(first["model"], "test")
        self.assertEqual(first["sentAt"], sent)
        self.assertIs(type(first["receivedAt"]), int)
        self.assertLessEqual(generation, first["receivedAt"])
        self.assertLessEqual(first["receivedAt"], time.time_ns() // 1_000_000)

        selected = self.action("save", name="timed")["selected"]
        self.action("model", role="primary", name="other")
        self.turn("Second", "Two")
        second = self.request()["turns"][-1]
        self.assertEqual(second["model"], "other")
        self.assertLessEqual(first["receivedAt"], second["sentAt"])
        self.assertLessEqual(second["sentAt"], second["receivedAt"])
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertEqual(restored["turns"], [first, second])
        exported = self.request(f"/api/transcript?conversation={restored['conversation']}&count=2")
        self.assertEqual(exported, [first, second])
        self.turn("Third", "Three")
        self.assertEqual(self.provider.requests[-1]["messages"][1:], [
            dict(role="user", content="First"), dict(role="assistant", content="One"),
            dict(role="user", content="Second"), dict(role="assistant", content="Two"),
            dict(role="user", content="Third")])

    def test_history_preserves_original_message_times_after_compaction(self):
        access = replace(self.chat.context, history_days=14)
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)
        self.turn("Repeat", "Long answer. " * 100)
        self.turn("Repeat", "Another answer")
        original = self.request()
        for turn in original["turns"]:
            self.assertEqual(turn["model"], "test")
            self.assertIs(type(turn["sentAt"]), int)
            self.assertIs(type(turn["receivedAt"]), int)
        self.provider.steps.append({"text": "Short recap"})
        self.assertLess(self.action("compact")["used"], original["used"])
        self.action("new")
        restored = self.action("load", id=original["selected"])
        self.assertEqual(restored["turns"], original["turns"])

    def test_reopen_automatic_compaction_without_history(self):
        self.turn("First instruction", "long " * 3000)
        self.turn("Second instruction", "long " * 3000)
        sent = [turn["sentAt"] for turn in self.request()["turns"]]
        messages = self.chat.messages
        messages.append(dict(role="user", content="Next question"))
        with patch("mundane.context.summarize", return_value="A recap"):
            compact(self.chat.client, messages, [], 1500)
        messages.append(dict(role="assistant", content="Next answer"))
        self.chat.session.completed("Next question", "Next answer", messages)
        saved = self.action("save", name="shortened")
        self.action("new")
        state = self.action("load", id=saved["selected"])
        exported = self.request(f"/api/transcript?conversation={state['conversation']}&count=2")
        for summary, latest in (state["turns"], exported):
            self.assertIsNone(summary["question"])
            self.assertEqual(summary["retained"], ["First instruction", "Second instruction"])
            self.assertEqual(summary["retainedAt"], sent)
            self.assertEqual(summary["answer"], "Earlier conversation summary:\nA recap")
            self.assertEqual((latest["question"], latest["answer"]), ("Next question", "Next answer"))

    def test_repeated_compaction_keeps_nested_summaries(self):
        messages = [CompactionSummary(dict(role="assistant", content=CompactionSummary.heading + "First recap"), None),
                    dict(role="user", content="Keep this"),
                    dict(role="user", content="And this"),
                    CompactionSummary(dict(role="assistant", content=CompactionSummary.heading + "Second recap"), None),
                    dict(role="user", content="Next"),
                    dict(role="assistant", content="Earlier conversation summary:\nQuoted example")]
        first, second, latest = transcript(messages, self.chat.session)
        self.assertIsNone(first["question"])
        self.assertIsNone(second["question"])
        self.assertEqual(second["retained"], ["Keep this", "And this"])
        self.assertEqual(second["retainedAt"], [None, None])
        self.assertEqual(latest["question"], "Next")
        self.assertIsNone(latest["sentAt"])
        self.assertIsNone(latest["receivedAt"])
        for turn in (first, second, latest):
            self.assertNotIn("model", turn)

    # The screen and the download read the same public turns. Use more than two pages so the
    # test can catch a missing first or last entry.
    def test_page_and_export(self):
        self.chat.turns = [public_turn(str(i), "answer") for i in range(57)]
        state = self.request()
        self.assertEqual((state["count"], state["start"], len(state["turns"])), (57, 33, 24))
        route = "/api/transcript?conversation=0&count=57"
        first = self.request(route + "&start=0")
        self.assertEqual([t["question"] for t in first], list(map(str, range(24))))
        self.assertEqual(self.request(route + "&start=56")[0]["question"], "56")
        exported = self.request(route)
        self.assertEqual(len(exported), 57)
        self.assertEqual(first, exported[:24])
        self.assertEqual(state["turns"], exported[33:])
        self.request(route, status=403, Authorization="")
        self.request(route + "&start=-1", status=400)
        self.request(route + "&start=0&start=5", status=400)
        self.request("/api/transcript?conversation=0&count=56", status=409)
        self.action("new")
        self.request(route, status=409)

    def test_receipts_outlast_activity_and_follow_their_turn(self):
        self.provider.steps.append({"text": "Done"})
        self.submit("Save f")
        self.chat.write_result("Saved f.", failed=False)
        receipt_time = self.request()["active"]["events"][-1]["at"]
        for i in range(90):
            self.chat.progress(f"Step {i}")
        active = self.request()["active"]
        self.assertEqual(active["startedAt"], active["sentAt"])
        self.assertLessEqual(active["startedAt"], receipt_time)
        self.assertEqual(len(active["events"]), 60)
        self.assertEqual(active["events"][0]["text"], "Step 30")
        self.assertEqual(active["writes"], [dict(write="saved", text="Saved f.", change=None, at=receipt_time)])
        self.chat.run_next()
        state = self.request()
        turn, = state["turns"]
        self.assertEqual(set(turn), {"question", "retained", "answer", "model", "error", "writes",
                                     "sentAt", "receivedAt", "retainedAt"})
        self.assertEqual(turn["writes"], active["writes"])
        self.assertEqual(len(state["activity"]["events"]), 60)
        self.assert_activity_times(active, state, "activity")
        self.assertLessEqual(turn["receivedAt"], state["activity"]["finishedAt"])
        saved = self.action("save", name="receipt")
        self.assertEqual(saved["activity"], state["activity"])
        self.turn("Next", "Answer")
        self.assertNotIn("Step 89", str(self.request()))
        route = "/api/transcript?conversation=0&count=2"
        self.assertEqual(self.request(route)[0], turn)
        self.assertEqual(self.request(route + "&start=0")[0], turn)
        self.assertIsNone(self.action("new", discard=True)["activity"])
        self.assertIsNone(self.action("load", id=saved["selected"])["activity"])

    def test_export_redacts_and_rejects_stale_session_even_at_same_count(self):
        self.chat.credentials.append("private-key-value")
        self.turn("private-key-value", "Message")
        path = "/api/transcript?conversation=0&count=1"
        self.assertNotIn("private-key-value", str(self.request(path)))
        self.action("new", discard=True)
        self.turn("Other session", "Different answer")
        self.request(path, status=409)


# The Tools menu can ask Python to check a service by name. These tests keep the destination
# on the server and check the status that comes back to the page.
class ServiceTestsInBrowser(BrowserCase):
    def configure(self, tokens=TOKENS):
        with patch.dict(os.environ, tokens):
            self.chat = self.server.chat = Chat(self.chat.client, self.chat.context, SETTINGS)
        self.addCleanup(self.chat.session.reset)

    def test_only_configured_services_and_fixed_routes(self):
        self.configure()
        state = self.request()
        self.assertIn("read_jira_issue", state["services"]["jira"]["tools"])
        self.assertEqual(state["services"]["jira"]["status"], "unchecked")
        self.action("check", service="other", status=400)
        self.action("check", service="jira", url="https://other.invalid", status=400)
        cases = [
            ("jira", "rest/api/2/myself", {"key": "private-person"}, "verified"),
            ("confluence", "rest/api/user/current", {"type": "anonymous"}, "denied"),
            ("bitbucket", "rest/api/1.0/projects?limit=1", {"values": []}, "reachable"),
            ("gitlab", "api/v4/user", {"id": 27}, "verified"),
            ("sonarqube", "api/authentication/validate", {"valid": False}, "denied"),
            ("jira", "rest/api/2/myself", {}, "unexpected"),
        ]
        for name, route, value, status in cases:
            opener = self.chat.services[name].client.opener
            with patch.object(opener, "open", return_value=payload(value)) as send:
                state = self.action("check", service=name)
            req = send.call_args.args[0]
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.full_url, SETTINGS[name]["base_url"] + "/" + route)
            self.assertEqual(state["services"][name]["status"], status)
            self.assertTrue(state["services"][name]["checked"])
            self.assertEqual(state["turns"], [])
            self.assertNotIn(TOKENS[name.upper()], str(state))
            self.assertNotIn("private-person", str(state))
            self.assertNotIn(SETTINGS[name]["base_url"], str(state))
        self.assertFalse(self.provider.requests)

    def test_access_denied_then_successful_chat_tool(self):
        self.configure()
        opener = self.chat.services["jira"].client.opener
        denied = HTTPError("https://jira.invalid", 401, "private detail", {}, payload({}))
        with patch.object(opener, "open", side_effect=denied):
            state = self.action("check", service="jira")
        self.assertEqual(state["services"]["jira"]["status"], "denied")
        self.assertIn("Bearer authentication", state["services"]["jira"]["hint"])
        self.assertIn("401", state["services"]["jira"]["hint"])
        self.assertNotIn("private detail", str(state))
        self.provider.steps.extend([{"call": "read_jira_issue", "args": {"issue_key": "PROJ-3"}},
                                    {"text": "Done"}])
        with patch.object(opener, "open", return_value=payload({"key": "PROJ-3", "fields": {}})):
            self.submit()
            self.chat.run_next()
        state = self.request()
        self.assertEqual(state["services"]["jira"]["status"], "success")
        self.assertEqual(state["services"]["jira"]["hint"], "")
        self.assertEqual(state["turns"][0]["answer"], "Done")

    def test_real_tool_failure_explains_access_without_changing_model_feedback(self):
        self.configure()
        self.provider.steps.extend([{"call": "read_jira_issue", "args": {"issue_key": "PROJ-3"}},
                                    {"text": "Issue not found."}])
        problem = HTTPError("https://jira.invalid", 404, "private response", {}, payload({}))
        with patch.object(self.chat.services["jira"].client.opener, "open", side_effect=problem):
            self.submit()
            self.chat.run_next()
        state = self.request()
        self.assertIn("deployment subpath", state["services"]["jira"]["hint"])
        self.assertNotIn("private response", str(state))
        self.assertNotIn("jira.invalid", str(state))
        feedback = self.provider.requests[-1]["messages"][-1]["content"]
        self.assertIn("HTTP 404", feedback)
        self.assertNotIn("deployment", feedback)

    def test_missing_credentials(self):
        self.configure(dict(TOKENS, JIRA=""))
        state = self.request()
        self.assertEqual(state["services"]["jira"], {"status": "missing", "tools": []})
        self.assertNotIn("read_jira_issue", state["tools"])
        self.action("check", service="jira", status=400)

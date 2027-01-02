"""Browser agent requests through real loopback HTTP with an isolated model."""

import io
import os
import threading
from contextlib import redirect_stderr
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_browser import BrowserCase, Chat, Client, READ, main
from test_client import call
from mundane import session_store


KIM = dict(name="Kim", profile="opinion", instructions="Look for counterexamples.")
SOL = dict(name="Sol", profile="explorer")
MIRA = dict(personality="architect")
QA = dict(personality="qa")
ARCHITECT = ('[agents.personalities.architect]\nname="Mira"\nprofile="explorer"\n'
             'instructions="Trace the original callers."\n')
REVIEWER = ('[agents.personalities.qa]\nname="Tomás"\nprofile="opinion"\n'
            'instructions="Find a concrete counterexample."\n')


class AgentTests(BrowserCase):
    def post(self, path, *, status=202, **data):
        state = self.request()
        body = dict(revision=state["revision"], conversation=state["conversation"]) | data
        return self.request("/api/" + path, body, status=status, **{"X-Mundane-Chat": state["chatId"]})

    def change(self, enabled=True):
        self.post("action", action="agents", enabled=enabled)
        self.chat.run_next()
        return self.request()

    def assign(self, *targets, question="Inspect", **fields):
        job = self.post("chat", question=question, targets=targets, **fields)
        self.chat.run_next()
        state = self.request()
        self.assertEqual(state["agentReceipts"][-1]["id"], job["id"])
        return state

    def launch_personalities(self, config_text):
        config = self.provider.write_config(self.root, access=config_text)
        with patch("mundane.browser.__main__.serve") as serve:
            self.assertEqual(main(["--config", str(config), "--workspace", str(self.root)]), 0)
        self.chat = self.server.chat = serve.call_args.args[0]

    def target_tool_names(self, request):
        return [item["function"]["name"] for item in request.get("tools", [])]

    def test_personality_is_fresh_per_chat_and_followup_keeps_private_history(self):
        self.launch_personalities(ARCHITECT + REVIEWER)
        preview = self.request()["agents"]
        self.assertFalse(preview["enabled"])
        self.assertEqual(preview["entries"], [])
        self.assertIn(dict(key="architect", name="Mira", profile="explorer",
                           instructions="Trace the original callers."), preview["personalities"])
        self.post("chat", question="Inspect", targets=[MIRA], status=409)
        self.assertFalse(self.provider.requests)
        self.change()
        self.post("chat", question="Inspect", targets=[dict(MIRA, profile="opinion")], status=400)
        self.assertFalse(self.request()["agents"]["entries"])
        self.assertFalse(self.provider.requests)
        self.file.write_text("Private first-chat excerpt", encoding="utf-8")
        self.provider.steps.extend([READ, dict(text="First private report")])
        first = self.assign(MIRA, question="First private brief")
        original = first["agents"]["entries"][0]["id"]
        first_request, first_read = self.provider.requests
        self.assertIn("Private first-chat excerpt", str(first_read))
        self.assertIn("read_file", self.target_tool_names(first_request))

        other = self.request("/api/chats", {"action": "open"})["id"]
        headers = {"X-Mundane-Chat": other}

        def post(path, **fields):
            state = self.request(**headers)
            body = dict(revision=state["revision"], **fields)
            if path == "chat" or fields.get("action") in ("agents", "agentClose"):
                body["conversation"] = state["conversation"]
            self.request("/api/" + path, body, status=202, **headers)
            self.chat.run_next()
            return self.request(**headers)

        self.assertFalse(self.request(**headers)["agents"]["entries"])
        post("action", action="agents", enabled=True)
        post("action", action="tool", name="all", enabled=False)
        state = post("action", action="tool", names=["spawn_agent", "list_directory"], enabled=True)
        self.assertEqual(state["agents"]["readers"], ["list_directory"])
        self.provider.steps.extend([dict(text="Fresh assessment"), dict(text="Fresh counterexample")])
        second = post("chat", question="Shared new brief", targets=[MIRA, QA])
        fresh, opinion = self.provider.requests[2:]
        self.assertNotEqual(second["agents"]["entries"][0]["id"], original)
        self.assertEqual(self.target_tool_names(fresh), ["list_directory"])
        self.assertEqual(self.target_tool_names(opinion), [])
        self.assertEqual([r["messages"][-1]["content"] for r in (fresh, opinion)], ["Shared new brief"] * 2)
        for request in (first_request, fresh):
            self.assertIn("Trace the original callers.", request["messages"][0]["content"])
        self.assertNotIn("First private", str(fresh))
        self.assertNotIn("Private first-chat excerpt", str(fresh))
        self.assertNotIn("Fresh assessment", str(opinion))
        self.assertEqual([r["report"] for r in second["turns"][-1]["agentReports"]],
                         ["Fresh assessment", "Fresh counterexample"])

        self.provider.steps.append(dict(text="Continued"))
        self.assign(dict(id=original), question="Continue the original task")
        follow = self.provider.requests[-1]
        for text in ("First private brief", "First private report", "Continue the original task"):
            self.assertIn(text, str(follow["messages"]))
        self.assertNotIn("Shared new brief", str(follow))

    def test_restore_keeps_original_role_and_reader_checks_after_config_change(self):
        self.launch_personalities(ARCHITECT + REVIEWER)
        self.change()
        self.action("tool", name="all", enabled=False)
        self.action("tool", names=["spawn_agent", "read_file"], enabled=True)
        self.provider.steps.append(dict(text="Saved assessment"))
        key = self.assign(MIRA)["agents"]["entries"][0]["id"]
        saved = self.action("save", name="preset-team")["selected"]

        self.launch_personalities(ARCHITECT.replace("Trace the original callers.", "Review the new design."))
        self.action("load", id=saved)
        self.change()
        self.assertTrue(self.request()["agents"]["entries"][0]["unloaded"])
        self.action("tool", name="read_file", enabled=False)
        detail = self.post("agent-detail", id=key, status=200)
        self.assertEqual(detail["instructions"], "Trace the original callers.")
        self.assertEqual(detail["allowed"], ["read_file"])
        self.assertIn("original selection", detail["paused"])
        refused = self.assign(dict(id=key))
        self.assertFalse(refused["agentReceipts"][-1]["success"])
        self.assertEqual(len(self.provider.requests), 1)
        self.post("chat", question="Retry removed preset", targets=[QA], status=400)
        self.action("tool", name="read_file", enabled=True)
        self.provider.steps.extend([dict(text="Continued assessment"), dict(text="New assessment")])
        self.assign(dict(id=key))
        self.assign(MIRA)
        restored, fresh = self.provider.requests[1:]
        self.assertEqual(self.target_tool_names(restored), ["read_file"])
        self.assertIn("Trace the original callers.", restored["messages"][0]["content"])
        self.assertIn("Saved assessment", str(restored["messages"]))
        self.assertIn("Review the new design.", fresh["messages"][0]["content"])
        self.assertNotIn("Saved assessment", str(fresh))

    def test_legacy_ad_hoc_optional_fields_still_send(self):
        self.launch_personalities(REVIEWER)
        self.change()
        self.provider.steps.append(dict(text="Ad hoc report"))
        state = self.assign(dict(KIM, context="none", context_turns=0, model="", reasoning_effort=""))
        self.assertEqual(state["turns"][-1]["agentReports"][0]["report"], "Ad hoc report")
        request, = self.provider.requests
        self.assertEqual(self.target_tool_names(request), [])
        self.assertIn(KIM["instructions"], request["messages"][0]["content"])

    def test_personality_preview_matches_header_examples_in_prompt(self):
        instruction = "Authorization: Check the example headers."
        self.launch_personalities(REVIEWER.replace("Find a concrete counterexample.", instruction))
        self.assertEqual(self.request()["agents"]["personalities"][0]["instructions"], instruction)
        self.change()
        self.provider.steps.append(dict(text="Assessment"))
        self.assign(QA, question="Review")
        self.assertIn(instruction, self.provider.requests[0]["messages"][0]["content"])

    def test_invalid_personality_masks_key_but_identifies_field(self):
        marker = "synthetic-review-value"
        config = self.provider.write_config(self.root)
        with config.open("a", encoding="utf-8") as stream:
            stream.write('[port.review_model]\nname="review"\nbase_url="https://example.invalid"\n'
                         'api_key_env="MUNDANE_TEST_REVIEW_KEY"\n' +
                         REVIEWER.replace("personalities.qa", f"personalities.hidden-{marker}").replace("opinion", "bad"))
        with patch.dict(os.environ, MUNDANE_TEST_REVIEW_KEY=marker), redirect_stderr(io.StringIO()) as errors:
            self.assertNotEqual(main(["--config", str(config), "--workspace", str(self.root)]), 0)
        self.assertNotIn(marker, errors.getvalue())
        self.assertIn("hidden-[redacted].profile", errors.getvalue())

    def test_chat_masks_configured_reviewer_even_without_migration_dashboard(self):
        marker = "synthetic-review-value"
        config = self.provider.write_config(self.root)
        with config.open("a", encoding="utf-8") as stream:
            stream.write('[port.review_model]\nname="review"\nbase_url="https://example.invalid"\n'
                         'api_key_env="MUNDANE_TEST_REVIEW_KEY"\n' + REVIEWER +
                         REVIEWER.replace("personalities.qa", f"personalities.hidden-{marker}"))
        with (patch.dict(os.environ, MUNDANE_TEST_REVIEW_KEY=marker),
              patch("mundane.browser.__main__.serve") as serve):
            self.assertEqual(main(["--agents", "--config", str(config), "--workspace", str(self.root)]), 0)
            self.chat = self.server.chat = serve.call_args.args[0]
            self.addCleanup(self.chat.session.reset)
            preview = self.request()
            self.assertEqual([p["key"] for p in preview["agents"]["personalities"]], ["qa"])
            self.assertNotIn(marker, str(preview))
            self.provider.steps.append(dict(text="Assessment"))
            state = self.assign(KIM, question=f"Review {marker}")
        self.assertIn("Review [redacted]", str(self.provider.requests))
        self.assertNotIn(marker, str(state))
        self.assertNotIn(marker, str(self.provider.requests))

    def test_config_launch_overrides_toggles_and_new_chat(self):
        config = self.provider.write_config(self.root)
        with config.open("a", encoding="utf-8") as stream:
            stream.write("[agents]\nenabled=true\nmax_agents=3\nallowed_models=['other']\n")
        for args in ([], ["--agents"], ["--no-agents"]):
            with patch("mundane.browser.__main__.serve") as serve:
                self.assertEqual(main(["--config", str(config), "--workspace", str(self.root), *args]), 0)
            chat, = serve.call_args.args
            self.assertEqual(chat.info["agents"]["enabled"], "--no-agents" not in args)
            self.assertEqual(chat.info["agents"]["max"], 3)
            self.assertEqual(chat.info["agents"]["models"], ["reason", "other"])
            chat.session.reset()
        self.assertNotIn("spawn_agent", self.request()["availableTools"])
        self.assertIn("spawn_agent", self.change()["tools"])
        self.action("tool", name="spawn_agent", enabled=False)
        disabled = self.change(False)
        self.assertNotIn("followup_agent", disabled["tools"])
        self.assertNotIn("spawn_agent", self.action("tool", name="all", enabled=True)["tools"])
        self.assertNotIn("spawn_agent", self.change()["tools"])
        other = self.request("/api/chats", {"action": "open"})
        self.assertFalse(self.request(**{"X-Mundane-Chat": other["id"]})["agents"]["enabled"])
        self.assertFalse(self.action("new")["agents"]["enabled"])
        self.assertFalse(self.provider.requests)

    def test_strict_http_shapes_and_stale_or_disabled_requests(self):
        self.post("chat", targets=[KIM], question="Inspect", status=409)
        for path, data in (("chat", dict(question="Inspect", targets=[KIM])),
                           ("action", dict(action="agents", enabled=True)),
                           ("agent-detail", dict(id="#" + "2" * 32))):
            self.request("/api/" + path, dict(data, revision=0, conversation=0), status=400)
        state = self.change()
        self.post("action", action="agents", enabled=1, status=400)
        self.post("action", action="agentClose", id="all", confirm=False, status=400)
        self.post("action", action="agentClose", id="#123", confirm=True, status=400)
        body = dict(question="Inspect", targets=[KIM])
        for name, value in (("conversation", True), ("images", []), ("requestId", [1]), ("foo", None)):
            self.post("chat", status=400, **body, **{name: value})
        target = dict(id="#" + "b" * 32)
        quick = dict(profile="opinion", name="opinion")
        for items in ([], None, [KIM] * 5, [dict(id="#a")], [target, target], [dict(target, name="Fake")],
                      [dict(KIM, name="Kim\u00a0Morris")], [quick, dict(quick, instructions="Review")],
                      [dict(KIM, context="current")], [dict(KIM, instructions="x" * 8193)],
                      [dict(KIM, name="")], [dict(KIM, instructions="\ud800")], [dict(KIM, tools=[])],
                      [dict(KIM, context="recent", context_turns=True)], [dict(KIM, task="Other")],
                      [dict(personality="missing")], [dict(personality=[])], [dict(KIM, personality="missing")]):
            self.post("chat", targets=items, question="Inspect", status=400)
        self.post("chat", conversation=10, status=409, **body)
        self.post("chat", revision=state["revision"] - 1, status=409, **body)
        self.post("chat", question="Inspect", targets=[target], status=409)
        self.assertFalse(self.request()["active"])
        self.assertFalse(self.provider.requests)

    def test_scripted_demo_cannot_start_real_children(self):
        self.chat.info["demo"] = True
        self.post("action", action="agents", enabled=True, status=409)
        self.post("chat", targets=[KIM], question="Review", status=409)
        self.assertFalse(self.request()["agents"]["enabled"])
        self.assertFalse(self.provider.requests)

    def test_group_context_privacy_and_next_lead_message(self):
        self.change()
        self.turn("Original issue", "Original answer")
        self.file.write_text("private file contents", encoding="utf-8")
        self.provider.steps.extend([{"text": "Independent assessment"}, READ, {"text": "Second view"}])
        state = self.assign(dict(KIM, context="recent", context_turns=1), SOL)
        first, second, read = self.provider.requests[1:]
        self.assertIn("Original answer", str(first))
        self.assertNotIn("Original answer", str(second))
        self.assertNotIn("Independent assessment", str(second))
        self.assertIn("private file contents", str(read))
        self.assertNotIn("private file contents", str(state))
        self.assertNotIn(KIM["instructions"], str(state))
        turn = state["turns"][-1]
        self.assertEqual(turn["question"], "[Agents Kim, Sol]\nInspect")
        self.assertTrue(turn["direct"])
        self.assertEqual([r["report"] for r in turn["agentReports"]], ["Independent assessment", "Second view"])
        self.turn("Compare", "Agreed")
        lead = str(self.provider.requests[-1])
        self.assertIn("Independent assessment", lead)
        self.assertIn("Second view", lead)
        self.assertNotIn("private file contents", lead)
        self.assertNotIn(KIM["instructions"], lead)

    def test_failed_lead_turn_keeps_activity_without_report_or_agent_id(self):
        self.change()
        self.provider.steps.extend([dict(call="spawn_agent", args=dict(KIM, task="Private assignment")),
                                    dict(text="Private assessment"), dict(status=400)])
        self.submit("Ask an agent")
        self.chat.run_next()
        state = self.request()
        turn, = state["turns"]
        self.assertTrue(turn["error"])
        self.assertEqual(turn["agentReports"], [dict(name="Kim", profile="opinion", status="completed")])
        self.assertFalse(state["agents"]["entries"])
        self.assertNotIn("Private assessment", str(state))

    def test_lead_reports_are_not_broadcast_and_followup_changes_owner(self):
        self.change()
        self.provider.steps.extend([dict(call="spawn_agent", args=dict(KIM, task="Private assignment")),
                                    dict(text="Private assessment"), dict(text="Summary")])
        self.submit("Ask an agent")
        self.chat.run_next()
        state = self.request()
        entry, = state["agents"]["entries"]
        self.assertEqual(entry["owner"], "lead")
        report, = state["turns"][0]["agentReports"]
        self.assertEqual(report["status"], "completed")
        self.assertNotIn("report", report)
        self.assertNotIn("Private assessment", str(state))
        key = entry["id"]
        detail = self.post("agent-detail", id=key, status=200)
        self.assertEqual(detail["instructions"], KIM["instructions"])
        self.assertIn("Private assessment", detail["report"])
        self.assertNotIn("endpoint", str(detail))
        self.assertNotIn("Private assessment", str(self.request()))
        self.provider.steps.append(dict(text="How about this?"))
        state = self.assign(dict(id=key))
        self.assertEqual(state["agents"]["entries"][0]["owner"], "user")
        self.assertEqual(state["turns"][-1]["question"], f"[Agents Kim {key[:9]}]\nInspect")
        self.assertIn("Private assessment", str(self.provider.requests[-1]))

    def test_partial_success_receipt_survives_followup_and_prevents_replay(self):
        self.change()
        self.provider.steps.extend([dict(text="First"), dict(status=403), dict(text="Third")])
        job = self.post("chat", targets=[KIM, SOL], question="Task", requestId="job-1")
        state = self.request()
        self.assertTrue(state["active"]["direct"])
        self.assertEqual(state["active"]["requestId"], "job-1")
        self.post("action", action="agents", enabled=False, status=409)
        self.request("/api/input", dict(action="queue", id="input", text="Next", turn=job["id"], conversation=0),
                     status=202, **{"X-Mundane-Chat": state["chatId"]})
        self.chat.run_next()
        self.chat.run_next()
        state = self.request()
        self.assertEqual(state["turns"][-1]["answer"], "Third")
        self.assertEqual(state["agentReceipts"], [dict(id=job["id"], requestId="job-1", failed=[1], success=True)])
        self.assertEqual([e["name"] for e in state["agents"]["entries"]], ["Kim"])
        self.post("chat", targets=[KIM], question="Task", requestId="job-1", status=409)

    def test_cancel_and_total_failure_publish_no_child(self):
        self.change()
        job = self.post("chat", targets=[KIM], question="Task")
        self.request("/api/cancel", job, status=202)
        self.chat.run_next()
        self.assertFalse(self.provider.requests)
        self.provider.steps.append(dict(status=400))
        state = self.assign(KIM)
        self.assertEqual([item["success"] for item in state["agentReceipts"]], [False, False])
        self.assertFalse(state["agents"]["entries"])
        self.assertTrue(all(t["direct"] and t["error"] for t in state["turns"]))

    def test_failed_followup_updates_only_status_and_keeps_the_previous_report(self):
        self.change()
        self.provider.steps.extend([dict(text="First result"), dict(status=400)])
        state = self.assign(KIM, question="Find edge cases")
        self.assertEqual(state["first"], "Find edge cases")
        key = state["agents"]["entries"][0]["id"]
        state = self.assign(dict(id=key))
        self.assertEqual(state["agents"]["entries"][0]["lastFailure"], "failed")
        self.assertIn("First result", self.post("agent-detail", id=key, status=200)["report"])

    def test_verbose_does_not_log_agent_model_or_task(self):
        self.change()
        self.chat.diagnostics.verbose = True
        self.provider.steps.append(dict(text="Private assessment"))
        with redirect_stderr(io.StringIO()) as log:
            self.assign(KIM, question="Private task")
        self.assertIn("agent subagent", log.getvalue())
        self.assertNotIn("agent " + self.chat.client.model.name, log.getvalue())
        self.assertNotIn("Private", log.getvalue())

    def test_rejected_group_does_not_log_unregistered_tool_names(self):
        self.change()
        self.chat.diagnostics.verbose = True
        calls = [call("list_agents", {}), call("private_workspace_label", {}, id="two")]
        self.provider.steps.append(dict(message=dict(role="assistant", content=None, tool_calls=calls)))
        with redirect_stderr(io.StringIO()) as log:
            self.turn("Ask the team", "No calls ran.")
        self.assertIn("tool unavailable", log.getvalue())
        self.assertNotIn("private_workspace_label", log.getvalue())
        self.assertEqual(len(self.provider.requests), 2)

    def test_cleanup_warning_clears_after_ordinary_save(self):
        self.change()
        self.provider.steps.append(dict(text="Assessment"))
        key = self.assign(KIM)["agents"]["entries"][0]["id"]
        self.action("save", name="team")
        session = self.chat.session
        checkpoint, = (session.root / session.info.id).glob("agent-*.json")
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path == checkpoint:
                raise PermissionError("Busy")
            unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", locked):
            self.post("action", action="agentClose", id=key, confirm=True)
            self.chat.run_next()
        self.assertTrue(self.request()["agents"]["cleanupPending"])
        self.assertTrue(checkpoint.exists())
        self.turn("Ordinary question", "Answer")
        self.assertFalse(self.request()["agents"]["cleanupPending"])
        self.assertFalse(checkpoint.exists())

    def test_cleanup_warning_survives_failed_first_publication_until_retry(self):
        self.change()
        self.provider.steps.append(dict(text="Assessment"))
        self.assign(KIM)
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path.name.startswith("agent-"):
                raise PermissionError("Busy")
            unlink(path, *args, **kwargs)

        with (patch("mundane.session_store.publish", side_effect=OSError("Disk full")),
              patch.object(Path, "unlink", locked)):
            state = self.action("save", name="team")
        self.assertIn("Disk full", state["result"]["error"])
        self.assertTrue(state["agents"]["cleanupPending"])
        old, = self.chat.session.root.glob("*/agent-*.json")
        self.assertFalse(self.action("save", name="team")["agents"]["cleanupPending"])
        self.assertFalse(old.exists())

    def test_unverified_manual_save_blocks_changes_until_reload(self):
        self.change()
        self.provider.steps.append(dict(text="Assessment"))
        self.assign(KIM)
        publish = session_store.publish

        def interrupted(directory, info):
            publish(directory, info)
            raise PermissionError("busy")

        with (patch.object(session_store, "publish", interrupted),
              patch.object(session_store, "metadata", side_effect=PermissionError("busy"))):
            state = self.action("save", name="team")
        self.assertTrue(state["agents"]["unverified"])
        self.assertTrue(state["agents"]["saveBlocked"])
        self.assertFalse(self.chat.session.autosave)
        self.post("chat", question="Next", targets=[KIM], status=409)
        self.submit(status=409)
        self.action("compact", status=409)
        self.post("action", action="agentClose", id="all", confirm=True, status=409)
        state = self.action("save", name="second")
        self.assertIn("Reload", state["result"]["error"])
        saved, = state["sessions"]
        self.action("load", id=saved["id"], status=409)
        loaded = self.action("load", id=saved["id"], discard=True)
        self.assertFalse(loaded["agents"]["saveBlocked"])
        self.assertEqual(len(loaded["agents"]["entries"]), 1)
        self.assertEqual(len(self.provider.requests), 1)

    def test_kept_session_can_reload_itself_after_uncertain_publication(self):
        self.turn("Start", "Ready")
        saved = self.action("save", name="team")
        publish = session_store.publish

        def interrupted(directory, info):
            publish(directory, info)
            raise PermissionError("busy")

        info = self.chat.session.info
        with (patch.object(session_store, "publish", interrupted),
              patch.object(session_store, "metadata", side_effect=[info, PermissionError("busy"), info])):
            self.submit("Next")
            self.chat.run_next()
        state = self.action("refresh")
        self.assertFalse(state["dirty"])
        self.assertTrue(state["agents"]["unverified"])
        self.assertEqual(len(self.provider.requests), 1)
        state = self.action("load", id=saved["selected"])
        self.assertFalse(state["agents"]["unverified"])
        self.assertEqual(state["turns"][-1]["question"], "Next")

    def test_queued_second_chat_waits_for_first_agent_quota(self):
        self.change()
        other = self.request("/api/chats", {"action": "open"})["id"]
        headers = {"X-Mundane-Chat": other}
        self.provider.steps.extend([dict(status=429, retry_after=90), dict(text="Second reply")])
        self.post("chat", targets=[KIM], question="Review")
        self.request("/api/chat", dict(question="Next", revision=self.request(**headers)["revision"]),
                     status=202, **headers)
        with patch("mundane.client.time") as clock, patch("mundane.client.pause") as pause:
            clock.monotonic.return_value = 100
            self.chat.run_next()
            clock.monotonic.return_value = 115
            self.chat.run_next()
        pause.assert_called_once_with(75)
        self.assertEqual(self.request(**headers)["turns"][-1]["answer"], "Second reply")

    def test_ordinary_chat_can_continue_after_autosave_failure_without_agents(self):
        self.turn("First", "Saved")
        self.action("save", name="team")
        with patch.object(self.chat.session, "save", side_effect=OSError("Busy")):
            self.turn("Second", "Reply")
        state = self.request()
        self.assertFalse(state["agents"]["saveBlocked"])
        self.assertTrue(state["agents"]["toggleBlocked"])
        self.post("action", action="agents", enabled=True, status=409)
        self.turn("Third", "Recovered")
        self.assertFalse(self.request()["dirty"])
        self.assertTrue(self.change()["agents"]["enabled"])

    def test_disabled_agents_with_saved_histories_still_block_on_autosave_failure(self):
        self.change()
        self.provider.steps.append(dict(text="Assessment"))
        self.assign(KIM)
        self.action("save", name="team")
        self.change(False)
        with patch.object(self.chat.session, "save", side_effect=OSError("Busy")):
            self.turn("Next", "Answer")
        self.assertTrue(self.request()["agents"]["saveBlocked"])
        self.submit(status=409)
        self.action("compact", status=409)
        self.assertFalse(self.action("save", name="team")["agents"]["saveBlocked"])

    def test_details_preserve_grant_names_when_cleaning_report_text(self):
        self.change()
        self.action("tool", name="all", enabled=False)
        self.action("tool", names=["spawn_agent", "read_file"], enabled=True)
        self.chat.diagnostics.add_secret("read_file")
        self.provider.steps.append(dict(text="Report containing read_file"))
        state = self.assign(SOL)
        key = state["agents"]["entries"][0]["id"]
        detail = self.post("agent-detail", id=key, status=200)
        self.assertEqual(detail["allowed"], ["read_file"])
        self.assertNotIn("read_file", detail["report"])
        text = self.chat.session.roster.show(key, self.chat.tools, self.chat.client)
        self.assertIn("Initial access: read_file", text)
        self.assertNotIn("Report containing read_file", text)

    def test_details_mask_headers_and_saved_chats_can_unload_while_disabled(self):
        self.change()
        self.provider.steps.append(dict(text="A report"))
        state = self.assign(dict(KIM, instructions="X-API-Key: synthetic-token"))
        key = state["agents"]["entries"][0]["id"]
        detail = self.post("agent-detail", id=key, status=200)
        self.assertNotIn("synthetic-token", str(detail))
        self.action("save", name="saved")
        self.change(False)
        with patch("mundane.agents.monotonic", return_value=float("inf")):
            self.assertFalse(self.request()["agents"]["entries"][0]["unloaded"])
            self.turn("Next", "Done")
            self.assertTrue(self.request()["agents"]["entries"][0]["unloaded"])
        self.change()
        self.assertIn("A report", self.post("agent-detail", id=key, status=200)["report"])

    def test_inspection_unloads_only_other_idle_saved_agents(self):
        self.change()
        self.provider.steps.extend([dict(text="First"), dict(text="Second"), dict(text="Third")])
        self.assign(KIM, SOL)
        self.action("save", name="team")
        with patch.object(self.chat.session, "save", side_effect=OSError("busy")):
            state = self.assign(dict(KIM, name="New"))
        rows = state["agents"]["entries"]
        key = rows[0]["id"]
        with patch("mundane.agents.monotonic", return_value=10**12), \
                patch("mundane.browser.agents.monotonic", return_value=10**12):
            self.post("agent-detail", id=key, status=200)
        new = self.request()
        self.assertEqual(new["revision"], state["revision"])
        self.assertEqual([row["unloaded"] for row in new["agents"]["entries"]], [False, True, False])
        self.assertIsNone(self.chat.session.roster.entries[rows[1]["id"]].history)

    def test_save_restore_detail_reservation_and_close(self):
        self.change()
        self.provider.steps.append(dict(text="Assessment"))
        state = self.assign(KIM)
        key = state["agents"]["entries"][0]["id"]
        saved = self.action("save", name="team")
        self.assertTrue(saved["agents"]["entries"][0]["saved"])
        self.action("new")
        state = self.action("load", id=saved["selected"])
        self.assertFalse(state["agents"]["enabled"])
        self.assertTrue(state["agents"]["entries"][0]["unloaded"])
        self.post("agent-detail", id=key, status=409)
        self.change()
        started, resume = threading.Event(), threading.Event()
        read = self.chat.session.read_agent

        def pause(key):
            started.set()
            self.assertTrue(resume.wait(5))
            return read(key)

        revision = self.request()["revision"]
        with patch.object(self.chat.session, "read_agent", pause), ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.post, "agent-detail", id=key, status=200)
            try:
                self.assertTrue(started.wait(5))
                self.post("agent-detail", id=key, status=409)
                self.post("action", action="agentClose", id=key, confirm=True, status=409)
                self.submit(status=409)
            finally:
                resume.set()
            self.assertIn("Assessment", result.result()["report"])
        self.assertFalse(self.request()["agents"]["entries"][0]["unloaded"])
        self.post("action", action="agentClose", id=key, confirm=True, revision=revision)
        self.chat.run_next()
        self.assertFalse(self.request()["agents"]["entries"])
        self.assertFalse(self.chat.session.info.agents)
        self.assertIn("Assessment", self.request()["turns"][0]["answer"])

    def test_save_failure_keeps_held_input_during_child_recovery(self):
        self.chat = self.server.chat = Chat(Client(self.chat.client.model), replace(self.chat.context, history_days=14))
        state = self.change()
        self.turn("First", "Saved")
        self.provider.steps.append(dict(text="Assessment"))
        job = self.post("chat", targets=[KIM], question="Task")
        self.request("/api/input", dict(action="queue", id="input", text="Next", turn=job["id"], conversation=0),
                     status=202, **{"X-Mundane-Chat": state["chatId"]})
        with patch.object(self.chat.session, "stage_agents", side_effect=OSError("Disk full")):
            self.chat.run_next()
        blocked = self.request()
        self.assertTrue(blocked["agents"]["saveBlocked"])
        self.assertTrue(blocked["pendingInput"]["held"])
        self.submit(status=409)
        self.action("compact", status=409)
        self.post("action", action="agentClose", id="all", confirm=True, status=409)
        key = blocked["agents"]["entries"][0]["id"]
        self.post("action", action="agentClose", id=key, confirm=True)
        self.chat.run_next()
        saved = self.action("save", name="team")
        self.assertFalse(saved["agents"]["saveBlocked"])
        self.assertTrue(saved["pendingInput"]["sendable"])
        self.assertFalse(saved["agents"]["entries"])
        self.assertEqual(len(self.provider.requests), 2)

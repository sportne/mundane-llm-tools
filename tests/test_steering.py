"""Check the turn boundary with real model encoders and a disposable session."""

import io
import json
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import Mock, patch

from mundane.access import Access
from mundane.agent import system_message
from mundane.chat import amend_question, chat_turn, prepare_chat, turn_question
from mundane.client import Client
from mundane.config import Model
from mundane.history import entries
from mundane.images import marker
from mundane.message_times import timestamp
from mundane.session_store import publish
from mundane.sessions import Session
from mundane.snapshots import read_snapshot
from mundane.workspace import prepare
from scratch import scratch_workspace
from test_client import call, response, responses_reply
from test_context import rejection
from test_image_inputs import PNG


class SteeringTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stderr(io.StringIO()))
        self.root = self.enterContext(scratch_workspace())
        self.access = Access(self.root, (self.root,), (self.root,), self.root / "config.toml",
                             write_approval="never", history_days=7)
        self.session = Session(self.access, ["private-value"], automatic=True)
        self.addCleanup(self.session.reset)
        self.model = Model("http://localhost", "primary")
        self.control = Mock()
        self.write = call("write_file", {"path": "stale.txt", "content": "Old plan"})

    def ask(self, replies, directions, *, images=()):
        client = Client(self.model)
        tools, prompt = prepare_chat(prepare(self.access), client.diagnostics, {}, self.session.history)
        messages = [system_message(self.model, prompt, tools)]
        self.control.take_steer.side_effect = directions
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send:
            turn, answer = chat_turn(client, messages, tools, self.access, "Find it" + marker(images),
                                     session=self.session, images=images, sent_at=42, steering=self.control)
        self.assertEqual(len(messages), 1)
        self.assertEqual(answer, "Done")
        self.assertFalse((self.root / "stale.txt").exists())
        self.session.completed(turn_question(turn), answer, turn)
        return [json.loads(c.args[0].data) for c in send.call_args_list]

    def test_discard_whole_batch_keep_prior_results_and_record_one_revised_question(self):
        (self.root / "source").write_text("clue")
        direction = "Read only. Check private-value."
        read = call("read_file", {"path": "source"})
        requests = self.ask([response(calls=[read]), response(calls=[self.write, self.write]), response("Done")],
                            [None, direction, None], images=[PNG])
        self.assertNotIn("stale.txt", str(requests[-1]))
        messages = requests[-1]["messages"]
        self.assertIn("clue", messages[-1]["content"])
        self.assertEqual(messages[1]["content"], [
            dict(type="text", text=amend_question("Find it", direction)), dict(type="image_url", image_url=dict(url=PNG))])
        self.assertNotIn(direction, str(requests[:-1]))
        info = self.session.info
        self.assertEqual(info.turns, 1)
        folder = self.session.root / info.id
        saved = read_snapshot(folder / info.context)
        log = list(entries(folder / "history.jsonl", info.boundary))
        self.assertEqual([entry["role"] for entry in log], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(saved[0]["content"], log[0]["content"])
        self.assertEqual(timestamp(saved[0]), 42)
        self.assertEqual(log[0]["timestamp"], 42)
        self.assertIn("[redacted]", log[0]["content"])
        self.assertTrue(log[0]["content"].endswith(marker([PNG])))
        self.assertNotIn(PNG, str([saved, log]))

    def test_superseded_primary_skips_translation_and_superseded_translation_skips_calls(self):
        self.model = replace(self.model, translator=Model("http://localhost", "translator"))
        requests = self.ask([response("Old plan"), response("New plan"), response(calls=[self.write]),
                             response("ANSWER: Done"), response("ANSWER")],
                            ["More detail", None, "No edits", None, None])
        self.assertEqual([r["model"] for r in requests],
                         ["primary", "primary", "translator", "primary", "translator"])
        self.assertEqual(requests[2]["messages"][-1]["content"], "New plan")
        revised = requests[3]["messages"][-1]["content"]
        self.assertEqual(revised, amend_question(amend_question("Find it", "More detail"), "No edits"))
        self.control.steered.assert_called_with(revised)

    def test_responses_replay_excludes_discarded_decision_and_preserves_reserved_round(self):
        self.model = replace(self.model, api="responses", max_rounds=2)
        stale = dict(type="function_call", call_id="old", **self.write["function"])
        first, final = self.ask([responses_reply(dict(type="reasoning", id="hidden"), stale),
                                 responses_reply(dict(type="output_text", text="Done"))], ["Summarize"])
        self.control.open_round.assert_called_once_with(1, True)
        self.assertIn("tools", first)
        self.assertNotIn("tools", final)
        self.assertEqual([item["type"] for item in final["input"]], ["message", "message"])
        self.assertIn("Summarize", final["input"][0]["content"])

    def test_single_round_never_offers_steering(self):
        self.model = replace(self.model, max_rounds=1)
        self.ask([response("Done")], [])
        self.control.open_round.assert_not_called()
        self.control.take_steer.assert_not_called()

    def test_steer_after_compaction_keeps_summary_and_latest_result(self):
        (self.root / "source").write_text("important evidence\n" * 50)
        read = call("read_file", {"path": "source"})
        requests = self.ask([response(calls=[read]), response(calls=[read]), rejection(),
                             response("Earlier evidence"), response("Stale answer"), response("Done")],
                            [None, None, "Focus on the last result", None])
        _, summary, question, assistant, result = requests[-1]["messages"]
        self.assertIn("Earlier evidence", summary["content"])
        self.assertEqual(question["content"], amend_question("Find it", "Focus on the last result"))
        self.assertEqual(assistant["tool_calls"][0]["id"], result["tool_call_id"])
        self.assertIn("important evidence", result["content"])

    def test_failed_amendment_does_not_send_or_acknowledge_new_direction(self):
        self.ask([response("Done")], [None])
        self.control.reset_mock()
        def fail_revision(directory, info):
            if "Explain" in info.pending:
                raise OSError("disk full")
            publish(directory, info)

        with patch("mundane.session_store.publish", side_effect=fail_revision):
            with self.assertRaisesRegex(ValueError, "revised question.*discarded.*disk full"):
                self.ask([response("Superseded")], ["Explain"])
        self.control.steered.assert_not_called()
        self.assertEqual(self.session.turns, 1)
        self.assertEqual(self.session.pending, "Find it")

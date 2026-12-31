"""Check the turn boundary with real model encoders and a disposable session."""

import io
import json
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import ANY, Mock, patch

from mundane.access import Access
from mundane.agent import system_message
from mundane.browser.conversations import transcript
from mundane.chat import amend_question, chat_turn, prepare_chat, turn_question
from mundane.client import Client
from mundane.config import Model
from mundane.context import recent_requests, split_history
from mundane.history import entries
from mundane.images import marker
from mundane.message_times import timestamp
from mundane.session_store import publish
from mundane.sessions import Session
from mundane.snapshots import read_snapshot, text_history, valid_history
from mundane.tokens import estimate
from mundane.tools.history import Search, SearchHistory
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
        self.control.claim_steer.return_value = False
        self.write = call("write_file", {"path": "stale.txt", "content": "Old plan"})

    def ask(self, replies, directions, *, images=()):
        client = Client(self.model)
        tools = prepare_chat(prepare(self.access), client.diagnostics, {}, self.session.history)
        messages = [system_message(self.model, tools.instructions, tools)]
        self.control.take_steer.side_effect = directions
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send:
            turn, answer = chat_turn(client, messages, tools, self.access, "Find it" + marker(images),
                                     session=self.session, images=images, sent_at=42, steering=self.control)
        self.assertEqual(len(messages), 1)
        self.assertEqual(answer, "Done")
        self.assertFalse((self.root / "stale.txt").exists())
        self.session.completed(turn_question(turn), answer, turn)
        return [json.loads(c.args[0].data) for c in send.call_args_list]

    def test_discard_obsolete_batch_and_record_direction_after_prior_results(self):
        (self.root / "source").write_text("clue")
        direction = "Read only. Check private-value."
        read = call("read_file", {"path": "source"})
        requests = self.ask([response(calls=[read]), response(calls=[self.write, self.write]), response("Done")],
                            [None, None, direction, None], images=[PNG])
        self.assertNotIn("stale.txt", str(requests[-1]))
        messages = requests[-1]["messages"]
        self.assertIn("clue", messages[-2]["content"])
        self.assertEqual(messages[-1], dict(role="user", content=direction))
        self.assertEqual(messages[1]["content"], [
            dict(type="text", text="Find it"), dict(type="image_url", image_url=dict(url=PNG))])
        self.assertNotIn(direction, str(requests[:-1]))
        info = self.session.info
        self.assertEqual(info.turns, 1)
        folder = self.session.root / info.id
        saved = read_snapshot(folder / info.context)
        log = list(entries(folder / "history.jsonl", info.boundary))
        self.assertEqual([entry["role"] for entry in log], ["user", "assistant", "tool", "user", "assistant"])
        self.assertEqual({entry["turn"] for entry in log}, {1})
        self.assertEqual(saved[0]["content"], log[0]["content"])
        self.assertEqual(timestamp(saved[0]), 42)
        self.assertEqual(log[0]["timestamp"], 42)
        self.assertEqual(saved[3], dict(role="user", name="steer", content="Read only. Check [redacted]."))
        self.assertEqual(timestamp(saved[3]), log[3]["timestamp"])
        self.assertEqual(self.control.steered.call_args.args[1], timestamp(saved[3]))
        self.assertTrue(log[0]["content"].endswith(marker([PNG])))
        self.assertNotIn(PNG, str([saved, log]))
        loaded = self.session.load(Client(self.model), info.name)
        displayed = transcript(loaded, self.session)
        self.assertEqual(len(displayed), 1)
        self.assertEqual(displayed[0]["question"], amend_question(saved[0]["content"], saved[3]["content"], 1))
        self.assertEqual(displayed[0]["originalQuestion"], saved[0]["content"])
        self.assertEqual(displayed[0]["directions"], [dict(text=saved[3]["content"], sentAt=timestamp(saved[3]))])
        with patch.object(self.session, "history", None):
            self.assertEqual(transcript(loaded, self.session), displayed)
            self.assertEqual(transcript(text_history(loaded), self.session), displayed)
        hits = SearchHistory(self.session.history).execute(self.access, Search("Read only", role="user"))
        self.assertIn("Turn 1, message 4 (user) steer", hits)
        self.assertNotIn("private-value", hits)

    def test_superseded_primary_skips_translation_and_superseded_translation_skips_calls(self):
        self.model = replace(self.model, translator=Model("http://localhost", "translator"))
        requests = self.ask([response("Old plan"), response("New plan"), response(calls=[self.write]),
                             response("ANSWER: Done"), response("ANSWER")],
                            ["More detail", None, "No edits", None, None])
        self.assertEqual([r["model"] for r in requests],
                         ["primary", "primary", "translator", "primary", "translator"])
        self.assertEqual(requests[2]["messages"][-1]["content"], "New plan")
        self.assertEqual([m["content"] for m in requests[3]["messages"][1:]], ["Find it", "More detail", "No edits"])
        revised = amend_question(amend_question("Find it", "More detail"), "No edits")
        self.control.steered.assert_called_with(revised, ANY)

    def test_responses_replay_excludes_discarded_decision_and_preserves_reserved_round(self):
        self.model = replace(self.model, api="responses", max_rounds=2)
        stale = dict(type="function_call", call_id="old", **self.write["function"])
        first, final = self.ask([responses_reply(dict(type="reasoning", id="hidden"), stale),
                                 responses_reply(dict(type="output_text", text="Done"))], ["Summarize"])
        self.control.open_round.assert_called_once_with(1, True)
        self.assertIn("tools", first)
        self.assertNotIn("tools", final)
        self.assertEqual([item["type"] for item in final["input"]], ["message"] * 3)
        self.assertEqual([item["content"] for item in final["input"][:2]], ["Find it", "Summarize"])

    def test_responses_keeps_reasoning_and_entire_duplicate_id_batch_before_direction(self):
        self.model = replace(self.model, api="responses")
        (self.root / "source").write_text("clue")
        read = dict(type="function_call", call_id="same", **call("read_file", {"path": "source"})["function"])
        reasoning = dict(type="reasoning", id="prior", encrypted_content="private replay")
        _, revised = self.ask([responses_reply(reasoning, read, read),
                               responses_reply(dict(type="output_text", text="Done"))],
                              [None, "Explain these results", None])
        items = revised["input"]
        self.assertEqual(items[1:4], [reasoning, read, read])
        self.assertEqual([item["type"] for item in items[4:]], ["function_call_output"] * 2 + ["message"])
        self.assertEqual(items[-1], dict(type="message", role="user", content="Explain these results"))
        loaded = self.session.load(Client(self.model))
        self.assertNotIn("private replay", str(loaded))
        self.assertEqual(loaded[-2]["name"], "steer")
        self.assertFalse(valid_history([*loaded[:3], loaded[-2], loaded[3], loaded[-1]]))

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
                            [None, "No edits", None, None, "Focus on the last result", None])
        _, summary, question, first, assistant, result, second = requests[-1]["messages"]
        self.assertIn("Earlier evidence", summary["content"])
        self.assertEqual(question["content"], "Find it")
        self.assertEqual(first["content"], "No edits")
        self.assertIn(amend_question("Find it", "No edits"), requests[3]["messages"][-1]["content"])
        self.assertEqual(second["content"], "Focus on the last result")
        self.assertEqual(assistant["tool_calls"][0]["id"], result["tool_call_id"])
        self.assertIn("important evidence", result["content"])

    def test_compaction_pins_task_updates_and_latest_complete_delegated_batch(self):
        root = dict(role="user", content="Check this")
        update = dict(role="user", name="steer", content="Without editing")
        latest = dict(role="user", name="steer", content="Show only the line number")
        batch = [dict(role="assistant", content="Look"),
                 dict(role="user", name="tool_result", content="Result")]
        messages = [dict(role="system", content="Rules"), root, *batch, update, *batch, latest]
        older, recent = split_history(messages, [], 0)
        self.assertEqual(older, batch)
        self.assertEqual(recent, [root, update, *batch, latest])
        self.assertEqual(recent_requests(messages[1:], estimate([latest], [])), [])
        self.assertEqual(recent_requests(messages[1:], 1000), [root, update, latest])
        answer = dict(role="assistant", content="Done")
        self.assertTrue(valid_history([*messages[1:], answer]))
        self.assertFalse(valid_history([update, answer]))
        self.assertFalse(valid_history([root, answer, update, answer]))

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

    def test_interrupted_retry_restores_one_combined_prompt_outside_history(self):
        self.ask([response("Done")], [None])
        original = self.session.info
        with self.assertRaisesRegex(RuntimeError, "Interrupted"):
            self.ask([response("Superseded"), RuntimeError("Interrupted")], ["Read only private-value"], images=[PNG])
        self.session.reset()
        loaded = self.session.load(Client(self.model), original.name)
        info = self.session.info
        self.assertEqual(info.boundary, original.boundary)
        self.assertEqual(info.turns, 1)
        self.assertEqual(info.pending_at, 42)
        self.assertEqual(info.pending_images, 1)
        self.assertEqual(info.pending, amend_question("Find it" + marker([PNG]), "Read only [redacted]", 1))
        self.assertNotIn("Read only", str(loaded))
        self.assertNotIn(PNG, str(info))

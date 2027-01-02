"""A child receives a fixed selection of visible dialogue and a trusted model route."""

import json
import unittest
from dataclasses import replace

from mundane.access import Access
from mundane.agent_context import available, background, validate_context
from mundane.agent_runner import make_route, validate_route, validate_scope
from mundane.client import Client
from mundane.config import Model, agent_settings
from mundane.message_times import CompactionSummary
from mundane.snapshots import encode_snapshot, read_snapshot, text_history
from mundane.workspace import prepare
from scratch import scratch_workspace


class SharingTests(unittest.TestCase):
    def setUp(self):
        self.history = [
            dict(role="system", content="private system"),
            dict(role="user", content="old pinned question"),
            CompactionSummary(dict(role="assistant", content="Earlier conversation summary:\nprivate material"), None),
            dict(role="user", content="One"),
            dict(role="assistant", content=None, tool_calls=[{"id": "a"}]),
            dict(role="tool", content="private file", tool_call_id="a"),
            dict(role="assistant", content="First answer"),
            dict(role="user", content="Two"),
            dict(role="assistant", content="REQUEST: secret"),
            dict(role="user", name="tool_result", content="private result"),
            dict(role="user", name="steer", content="Also check Windows"),
            dict(role="assistant", content="Second answer abc123"),
        ]
        self.messages = self.history + [
            dict(role="user", content="Three"),
            dict(role="user", name="steer", content="Narrow to one file"),
            dict(role="assistant", content="REQUEST: spawn_agent sibling"),
        ]

    def test_only_finished_pairs_and_current_request(self):
        self.assertEqual(available(self.history), (2, True))
        self.assertEqual(background(self.messages, "none", 0, []), "")
        current = json.loads(background(self.messages, "current", 0, []))
        self.assertEqual(len(current), 1)
        self.assertIn("Three", current[0]["user"])
        self.assertIn("Narrow to one file", current[0]["user"])
        shared = background(self.messages, "full", 0, ["abc123"])
        for excluded in ("private", "pinned", "sibling", "REQUEST", "abc123"):
            self.assertNotIn(excluded, shared)
        pairs = json.loads(shared)
        notice = pairs.pop(0)
        self.assertIn("omitted", notice["notice"])
        self.assertEqual(pairs[0], {"user": "One", "answer": "First answer"})
        self.assertIn("Also check Windows", pairs[1]["user"])
        self.assertEqual(pairs[1]["answer"], "Second answer [redacted]")
        self.assertEqual(pairs[2:], current)
        self.assertEqual(json.loads(background(self.messages, "recent", 1, ["abc123"])), [notice, *pairs[1:]])
        direct = background(self.messages, "recent", 1, ["abc123"], direct=True)
        self.assertEqual(json.loads(direct), [notice, pairs[1]])
        self.assertEqual(background(self.messages, "current", 0, [], direct=True), "")

    def test_credential_collisions_preserve_dialogue_labels(self):
        pairs = json.loads(background(self.messages, "full", 0, ["notice", "user", "answer"]))
        self.assertIn("notice", pairs[0])
        self.assertEqual(pairs[1], {"user": "One", "answer": "First [redacted]"})
        self.assertIn("user", pairs[-1])

    def test_reject_ambiguous_context_choices(self):
        for mode, turns in (("recent", 0), ("recent", True), ("none", 1), ("all", 0), ("full", -1)):
            with self.subTest(mode=mode, turns=turns), self.assertRaises(ValueError):
                validate_context(mode, turns)

    def test_legacy_ambiguous_reply_uses_one_recent_slot_even_after_resaving(self):
        path = self.enterContext(scratch_workspace()) / "legacy.json"
        for heading in ("Earlier conversation summary:", "Earlier conversation [redacted]:", "[redacted]"):
            history = [dict(role="user", content="Private"), dict(role="assistant", content="Older reply"),
                       dict(role="user", content="Pinned?"), dict(role="assistant", content=heading + "\nDetails")]
            path.write_text(json.dumps(dict(version=1, messages=history)))
            loaded = read_snapshot(path)
            path.write_bytes(encode_snapshot(loaded))
            for restored in (loaded, text_history(read_snapshot(path))):
                current = [*restored, dict(role="user", content="Brief")]
                shared = background(current, "recent", 1, [], direct=True)
                self.assertEqual(json.loads(shared), [{"notice": "Earlier dialogue was compacted and is omitted."}])

    def test_snapshot_summary_indices_must_identify_unique_final_answers(self):
        path = self.enterContext(scratch_workspace()) / "bad.json"
        for indices in (None, "3", [True], [0], [1], [-1], [4], [3, 3]):
            history = [dict(role="user", content="Task"), dict(role="assistant", content="REQUEST: tool"),
                       dict(role="user", name="tool_result", content="Output"), dict(role="assistant", content="OK")]
            path.write_text(json.dumps(dict(version=1, messages=history, summaries=indices)))
            with self.subTest(indices=indices), self.assertRaises(ValueError):
                read_snapshot(path)


class RouteTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(scratch_workspace())
        self.workspace = prepare(Access(root, (root,), (), root / "config.toml"))
        self.model = Model("http://localhost/v1", "main", reasoning_effort="high")
        self.client = Client(self.model)

    def test_restrict_model_selection_and_restoration(self):
        for invalid in ({"enabled": "yes"}, {"enabled": 1}, {"max_agents": True}, {"max_agents": 0}, {"allowed_models": [""]},
                        {"allowed_models": "alt"}, {"save_with_parent": False}):
            with self.assertRaises(ValueError):
                agent_settings(invalid)
        settings = agent_settings({"max_agents": 31, "allowed_models": ["alt"]})
        self.assertEqual(settings.max_agents, 31)
        with self.assertRaises(ValueError):
            make_route(self.client, self.workspace, "opinion", "alt")
        route = make_route(self.client, self.workspace, "opinion", "alt", "none", settings.allowed_models)
        self.assertEqual(route["reasoning_effort"], "none")
        self.assertNotIn("localhost", str(route))
        validate_route(route, self.client, self.workspace, "opinion")
        with self.assertRaisesRegex(ValueError, "saved model"):
            validate_route(route, self.client, self.workspace, "opinion", restored=True)
        validate_route(route, self.client, self.workspace, "opinion", settings.allowed_models, restored=True)
        self.client.model = replace(self.model, base_url="http://localhost/other")
        with self.assertRaisesRegex(ValueError, "endpoint"):
            validate_route(route, self.client, self.workspace, "opinion")

    def test_personality_fields_report_the_offending_config_key(self):
        role = dict(name="Tomás", profile="opinion", instructions="")
        for table, key in (
            ([], "personalities"),
            ({"bad key": role}, "personalities.bad key"),
            ({"qa": []}, "personalities.qa"),
            ({"qa": dict(role, profile="writer")}, "personalities.qa.profile"),
            ({"qa": dict(role, name="\n")}, "personalities.qa.name"),
            ({"qa": dict(role, instructions=False)}, "personalities.qa.instructions"),
            ({"qa": dict(role, instructions="é" * 4097)}, "personalities.qa.instructions"),
            ({"qa": dict(role, tools=[])}, "personalities.qa.tools"),
            ({"qa": dict(name="Tomás", profile="opinion")}, "personalities.qa.instructions"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError) as error:
                agent_settings({"personalities": table})
            self.assertIn("agents." + key, str(error.exception))
        settings = agent_settings({"personalities": {"QA": role}})
        self.assertFalse(settings.enabled)
        self.assertFalse(agent_settings({}).personalities)
        self.assertEqual(settings.personality("QA").instructions, "")
        with self.assertRaises(ValueError):
            settings.personality("qa")

    def test_revalidate_scope_translator_and_shape(self):
        self.client.model = replace(self.model, translator=replace(self.model, name="router"))
        route = make_route(self.client, self.workspace, "explorer")
        self.assertEqual((route["mode"], route["translator_effort"]), ("translated", "high"))
        validate_route(route, self.client, self.workspace, "explorer")
        self.client.model = self.model
        with self.assertRaisesRegex(ValueError, "translator"):
            validate_route(route, self.client, self.workspace, "explorer")
        for modified in (dict(route, readable=[]), dict(route, ssh="other"), dict(route, model=12),
                         dict(route, profile="opinion"), dict(route, api_key_env="unsafe"), None):
            with self.assertRaises(ValueError):
                validate_scope(modified, self.workspace)

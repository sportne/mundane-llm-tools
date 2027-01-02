"""Exercise opt-in subagents through the real chat command and loopback model."""

import _thread
import io
import json
import os
import re
import threading
import unittest
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from fake_provider import Handler, READ, STOCK, running_provider
from mundane import session_store
from mundane.__main__ import main
from mundane.agent_ui import recipient_hint
from mundane.agents import Assignments, Followup
from mundane.live_input import LiveInput
from mundane.sessions import Session
from scratch import scratch_workspace
from test_cli import session


class AgentCliTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        (self.root / "stock.py").write_text(STOCK, encoding="utf-8")

    def test_status_available_while_off_and_tools_on_all_cannot_enable(self):
        result, requests = session(self.root, [{"text": "Ready"}],
                                   questions="/tools on all\nHello\n/agents\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Subagents disabled", result.stderr)
        self.assertIn("/agents on", result.stderr)
        self.assertNotIn("spawn_agent", str(requests))

    def test_flags_override_toml_then_runtime_toggle_resets_for_a_new_chat(self):
        for configured, flags, startup in (("true", (), True), ("true", ("--no-agents",), False),
                                            ("false", ("--agents",), True)):
            with self.subTest(configured=configured, flags=flags):
                toggle = "/agents off" if startup else "/agents on"
                result, requests = session(
                    self.root, [{"text": "Ready"}] * 3, flags=flags,
                    access=f"[agents]\nenabled={configured}\nmax_agents=3\n",
                    questions=f"First\n{toggle}\n/agents\nSecond\n/clearctx\nThird\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("0/3", result.stderr)
                self.assertEqual(["spawn_agent" in str(r.get("tools")) for r in requests],
                                 [startup, not startup, startup])

    def test_disabled_rejects_assignments_and_retains_limits_when_enabled(self):
        for questions, expected in (("/agents use opinion\n", "Subagents disabled"),
                                    ("/agents on\n/agents use opinion,explorer\n", "roster full")):
            with self.subTest(questions=questions):
                result, requests = session(self.root, [], access="[agents]\nmax_agents=1\n",
                                           questions=questions)
                self.assertEqual(result.returncode, 1)
                self.assertIn(expected, result.stderr)
                self.assertFalse(requests)

    def test_allowed_models_reject_surrounding_whitespace(self):
        for name in (" reviewer", "reviewer "):
            with self.subTest(name=name):
                result, requests = session(self.root, [], access=f"[agents]\nallowed_models=['{name}']\n")
                self.assertEqual(result.returncode, 1)
                self.assertIn("agents.allowed_models", result.stderr)
                self.assertIn("whitespace", result.stderr)
                self.assertFalse(requests)

    def test_toggle_removes_translated_schemas_and_preserves_tool_restrictions(self):
        steps = [{"text": "ANSWER: Ready"}, {"text": "ANSWER"}] * 2
        result, requests = session(
            self.root, steps, delegated=True,
            questions=("/agents on\n/tools off spawn_agent\n/agents off\nFirst\n"
                       "/agents on\nSecond\n"))
        self.assertEqual(result.returncode, 0, result.stderr)
        off, _, on, _ = requests
        self.assertNotIn("followup_agent", str(off))
        self.assertNotIn("Delegate only", str(off))
        self.assertIn("followup_agent", str(on))
        self.assertNotIn("spawn_agent", str(on))
        self.assertIn("Delegate only", str(on))

    def test_disabled_draft_never_falls_back_to_lead_and_reenabling_resumes_it(self):
        requests, err = self.interactive(
            [{"text": "Independent"}, {"text": "Lead"}],
            ["/agents use opinion", "/agents off", "Never send", "/agents on", "Review",
             "/agents use opinion", "/agents off", "/agents cancel", "Ordinary"])
        self.assertIn("Recipients paused", err)
        self.assertNotIn("Never send", str(requests))
        child, lead = requests
        self.assertFalse(child.get("tools"))
        self.assertEqual(child["messages"][-1]["content"], "Review")
        self.assertIn("Independent", str(lead["messages"]))
        self.assertNotIn("spawn_agent", str(lead["tools"]))

    def test_off_preserves_saved_agent_and_load_restores_launch_default(self):
        requests, err = self.interactive(
            [{"text": "Original"}, {"text": "Notes"}, {"text": "Unrelated"}, {"text": "Follow-up"}],
            ["/agents use opinion", "Question", "/agents off", "/save", "/rename kept", "Other",
             "/clearctx", "/agents off", "/load kept", "/agents use {id}", "Again"])
        self.assertNotIn("Command failed", err)
        self.assertNotIn("spawn_agent", str(requests[2]["tools"]))
        self.assertEqual([item["content"] for item in requests[-1]["messages"][1:]],
                         ["Question", "Original", "Again"])

    def test_independent_briefs_and_one_shot_selection(self):
        result, requests = session(
            self.root, [{"text": "First opinion"}, READ, {"text": "Second opinion"}, {"text": "Summary"}],
            questions="/agents use opinion, explorer\nReview stock.py\nCompare\n",
            flags=("--agents",), access='writable_dirs=["."]\nwrite_approval="never"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Agents are read-only", result.stderr)
        opinion, explorer, read, lead = requests
        self.assertFalse(opinion.get("tools"))
        self.assertEqual(opinion["messages"][-1]["content"], "Review stock.py")
        self.assertEqual(opinion["messages"][-1], explorer["messages"][-1])
        self.assertNotIn("First opinion", str(explorer))
        self.assertNotIn("spawn_agent", str(explorer))
        self.assertNotIn("edit_file", str(explorer))
        self.assertIn("return available > requested", read["messages"][-1]["content"])
        self.assertEqual(lead["messages"][-1]["content"], "Compare")
        self.assertIn("First opinion", lead["messages"][-2]["content"])
        self.assertIn("Second opinion", lead["messages"][-2]["content"])
        self.assertIn("spawn_agent", str(lead["tools"]))
        self.assertLess(result.stdout.index("First opinion"), result.stdout.index("Second opinion"))

    def test_text_only_bypasses_translator_and_cancel_restores_lead(self):
        steps = [{"text": "Independent"}, {"text": "ANSWER: Lead"}, {"text": "ANSWER"}]
        result, requests = session(self.root, steps, flags=("--agents",), delegated=True,
                                   questions="/agents use opinion\nIdea\n/agents use explorer\n/agents cancel\nNext\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r["model"] for r in requests], ["reason", "reason", "translator"])
        self.assertFalse(requests[0].get("tools"))
        self.assertIn("Lead", result.stdout)

    def interactive(self, steps, questions, *, access="", lines=None):
        """Substitute only the idle input to look up freshly allocated IDs."""
        provider = self.enterContext(running_provider(steps))
        config = provider.write_config(self.root, access=access)
        out = self.enterContext(redirect_stdout(io.StringIO()))
        err = self.enterContext(redirect_stderr(io.StringIO()))
        stream = io.StringIO()
        stream.isatty = lambda: True
        prompts = iter(questions)

        def ask(*args, **kwargs):
            if lines is not None and "editor" in kwargs:
                lines.append(kwargs["editor"].line)
            question = next(prompts, None)
            if question is None:
                self.assertIsNotNone(args[0], "Missing answer to guided agent prompt")
                return "/exit"
            if isinstance(question, BaseException):
                raise question
            if "{id}" in question:
                agent_id = re.search(r"#[\w-]+", out.getvalue())
                self.assertIsNotNone(agent_id, out.getvalue() + err.getvalue())
                return question.format(id=agent_id[0])
            return question

        with (patch("sys.stdin", stream), patch("mundane.__main__.read_question", ask),
              patch("mundane.agent_ui.read_question", ask)):
            result = main(["chat", "--agents", "--no-fixed", "--config", str(config),
                           "--workspace", str(self.root)])
        self.assertEqual(result, 0, err.getvalue())
        return provider.requests, err.getvalue()

    def test_followup_reuses_only_worker_history_and_clear_releases_id(self):
        requests, err = self.interactive(
            [{"text": "ALPHA"}, {"text": "Other"}, {"text": "Recall ALPHA"}],
            ["/agents use opinion", "Remember", "Unrelated", "/agents", "/agents show {id}",
             "/model reason", "/translator dormant", "/agents use {id}", "Recall",
             "/agents clear {id}", "/agents use {id}"])
        self.assertEqual(len(requests), 3)
        self.assertIn("ALPHA", err)
        self.assertIn("Command failed", err)
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["Remember", "ALPHA", "Recall"])

    def test_mode_switch_leaves_opinion_on_original_model_without_translation(self):
        requests, err = self.interactive([{"text": "ALPHA"}, {"text": "BETA"}],
                                         ["/agents use opinion", "Question", "/model other", "/mode translated",
                                          "/agents show {id}", "/agents use {id}", "Follow up"])
        self.assertIn("ALPHA", err)
        self.assertNotIn("Command failed", err)
        self.assertEqual([r["model"] for r in requests], ["reason", "reason"])
        self.assertEqual(requests[1]["messages"][-2]["content"], "ALPHA")

    def test_clearing_context_detaches_agents_and_failed_load_keeps_new_selection(self):
        requests, err = self.interactive(
            [{"text": "ALPHA"}, {"text": "report"}, {"text": "BETA"}],
            ["/agents use opinion", "Original", "/save", "/clearctx", "/agents use {id}",
             "/agents use opinion", "/load missing", "New assignment"])
        self.assertEqual(err.count("Command failed"), 2)
        self.assertFalse(requests[-1].get("tools"))
        self.assertNotIn("ALPHA", str(requests[-1]))
        result, requests = session(self.root, [], flags=("--agents", "--resume"), questions="/agents\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Saved agents: 1", result.stderr)
        self.assertFalse(requests)

    def test_reload_recovers_first_task_and_clear_permanently_closes(self):
        requests, err = self.interactive(
            [{"text": "Answer"}, {"text": "Saved"}, {"text": "More"}],
            ["/agents use opinion", "First task", "/save", "/rename kept", "/clearctx",
             "/load kept", "/agents use {id}", "Follow up", "/agents clear {id}",
             "/clearctx", "/load kept", "/agents", "/agents use {id}"])
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First task", "Answer", "Follow up"])
        self.assertIn("Saved agents: 1", err)
        self.assertEqual(err.count("Agent changes saved with this chat."), 1)
        self.assertIn("No agents in this chat", err)
        self.assertEqual(err.count("Command failed"), 1)

    def test_interactive_personality_preview_and_ordered_group(self):
        config = ('[agents.personalities.qa]\nname="explorer"\nprofile="explorer"\n'
                  'instructions="Authorization: Check call sites."\n')
        setup = ["/agents new", "qa", "", "", "", "yes",
                 "qa", "", "", "", "no"]
        marker = "synthetic-personality-credential"
        hidden = config.replace("personalities.qa", f"personalities.hidden-{marker}")
        reviewer = ('[port.review_model]\nname="review"\nbase_url="https://example.invalid"\n'
                    'api_key_env="MUNDANE_TEST_REVIEW_KEY"\n')
        with patch.dict(os.environ, MUNDANE_TEST_REVIEW_KEY=marker):
            requests, err = self.interactive(
                [READ, {"text": "First report"}, {"text": "Second report"}],
                [*setup, "/agents", "Review stock.py"], access=config + hidden + reviewer)
        self.assertIn("qa: explorer (explorer)", err)
        self.assertNotIn(marker, err)
        self.assertNotIn("hidden-", err)
        self.assertNotIn("Command failed", err)
        self.assertIn("explorer | explorer", err)
        self.assertEqual(err.count("Standing instructions: Authorization: Check call sites."), 2)
        self.assertIn("No agents in this chat.", err)
        first, reading, second = requests
        for request in (first, second):
            self.assertIn("Authorization: Check call sites.", request["messages"][0]["content"])
            self.assertEqual(request["messages"][-1]["content"], "Review stock.py")
        self.assertIn("return available > requested", reading["messages"][-1]["content"])
        self.assertNotIn("return available > requested", str(second))
        self.assertNotIn("First report", str(second))

    def test_named_recipients_independent_with_different_sharing_and_effort(self):
        questions = ["Prior task", "/agents new",
                     "Kim", "", "Question assumptions, always.", "reviewer", "high", "recent", "3", "y",
                     "Sol", "", "Prefer simplicity", "", "", "", "",
                     "/agents", "Assess the plan", "/agents"]
        requests, err = self.interactive(
            [{"text": "Background"}, {"text": "Independent A"}, {"text": "Independent B"}], questions,
            access='[agents]\nallowed_models=["reviewer"]\n')
        self.assertNotIn("Command failed", err)
        self.assertIn("Next message to 2 agents: Kim (+1 exchange), Sol", err)
        _, kim, sol = requests
        self.assertEqual(kim["model"], "reviewer")
        self.assertEqual(kim["reasoning_effort"], "high")
        self.assertIn("Question assumptions, always.", kim["messages"][0]["content"])
        self.assertIn("Prior task", str(kim))
        self.assertIn("Background", str(kim))
        self.assertEqual(sol["model"], "reason")
        self.assertNotIn("reasoning_effort", sol)
        self.assertIn("Prefer simplicity", sol["messages"][0]["content"])
        self.assertEqual(sol["messages"][-1]["content"], "Assess the plan")
        self.assertNotIn("Background", str(sol))
        self.assertNotIn("Independent A", str(sol))

    def test_context_override_applies_only_to_next_direct_message(self):
        requests, err = self.interactive(
            [{"text": "Background"}, {"text": "Saw it"}, {"text": "Isolated"}],
            ["Prior task", "/agents use opinion", "/agents context full",
             "Assess the plan", "/agents use opinion", "Assess the plan"])
        self.assertIn("Background", str(requests[1]))
        self.assertNotIn("Background", str(requests[2]))
        self.assertEqual(str(requests[1]).count("Assess the plan"), 1)
        self.assertNotIn("Command failed", err)

    def test_legacy_summary_hint_gives_an_upper_bound_on_recent_sharing(self):
        folder = self.root / ".mundane-llm-tools"
        folder.mkdir()
        name = "old-20261201-010101"
        history = [dict(role="user", content="Private"), dict(role="assistant", content="Private reply"),
                   dict(role="user", content="Pinned"), dict(role="assistant", content="Earlier conversation summary:\nOld"),
                   dict(role="user", content="Last"), dict(role="assistant", content="Public reply")]
        (folder / (name + ".json")).write_text(json.dumps(dict(version=1, messages=history)))
        result, requests = session(self.root, [{"text": "OK"}], flags=("--agents",),
                                   questions=f"/load {name}\n/agents use opinion\n/agents context recent 2\nReview\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Next message to opinion (+up to 2 exchanges)", result.stderr)
        self.assertIn("Public reply", str(requests))
        self.assertNotIn("Private reply", str(requests))

    def test_followup_hint_keeps_redacted_name_and_distinguishing_id(self):
        key = "#" + "a" * 32
        peer = "#" + "a" * 8 + "b" * 24
        roster = SimpleNamespace(entries={key: SimpleNamespace(name="Lead reviewer token-123"), peer: None},
                                 secrets=["token-123"])
        hint = recipient_hint([Followup(key, "")], [], roster)
        self.assertEqual(hint, "Next message to Lead reviewer [redacted] #aaaaaaaaa   /agents cancel")

    def test_cancel_guided_setup_consumes_no_slot_or_request(self):
        requests, err = self.interactive(
            [{"text": "Lead"}], ["/agents new", "Kim", "opinion", KeyboardInterrupt(),
                                "/agents", "Assess the plan"])
        self.assertIn("Cancelled", err)
        self.assertIn("No agents in this chat", err)
        self.assertEqual(len(requests), 1)
        self.assertIn("spawn_agent", str(requests[0]["tools"]))

    def test_guided_setup_finishes_when_only_slot_is_taken(self):
        requests, err = self.interactive(
            [{"text": "Independent"}], ["/agents new", "Kim", "", "Check edge cases", "", "", "",
                                       "Assess", KeyboardInterrupt()], access="[agents]\nmax_agents=1\n")
        child, = requests
        self.assertIn("Check edge cases", child["messages"][0]["content"])
        self.assertEqual(child["messages"][-1]["content"], "Assess")
        self.assertNotIn("Unknown choice", err)

    def test_guided_setup_still_offers_unselected_followup_at_capacity(self):
        requests, err = self.interactive(
            [{"text": "Initial"}, {"text": "Fresh"}, {"text": "Remembered"}],
            ["/agents use opinion", "Start", "/agents new", "Kim", "", "Check edge cases", "", "", "",
             "yes", "{id}", "", "Assess", KeyboardInterrupt()], access="[agents]\nmax_agents=2\n")
        _, fresh, returning = requests
        self.assertIn("Check edge cases", fresh["messages"][0]["content"])
        self.assertEqual([m["content"] for m in returning["messages"][1:]], ["Start", "Initial", "Assess"])
        self.assertNotIn("Unknown choice", err)

    def test_guided_setup_can_finish_or_retry_after_a_bad_recipient(self):
        requests, err = self.interactive(
            [{"text": "First"}, {"text": "Second"}, {"text": "Third"}],
            ["/agents new", "Kim", "", "Find risks", "", "", "", "yes", "#missing", "", "First brief",
             "/agents new", "Lee", "", "Test UX", "", "", "", "yes", "x" * 49, "", "", "", "", "",
             "yes", "Sam", "", "Test speed", "", "", "", "no", "Second brief"])
        self.assertEqual(err.count("Previous recipients kept."), 2)
        for request, instructions in zip(requests, ("Find risks", "Test UX", "Test speed"), strict=True):
            self.assertIn(instructions, request["messages"][0]["content"])
            self.assertFalse(request.get("tools"))
        self.assertEqual([r["messages"][-1]["content"] for r in requests],
                         ["First brief", "Second brief", "Second brief"])

    def test_guided_pipe_still_consumes_final_choice_and_rejects_invalid_group(self):
        first = "/agents new\nKim\n\nFind risks\n\n\n\n"
        config = ('[agents]\nenabled=true\nmax_agents=1\n'
                  '[agents.personalities.qa]\nname="Tomás"\nprofile="opinion"\ninstructions="Not used in pipes."\n')
        result, requests = session(self.root, [{"text": "OK"}], access=config, questions=first + "no\nAssess\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests[0]["messages"][-1]["content"], "Assess")
        self.assertIn("Find risks", requests[0]["messages"][0]["content"])
        self.assertNotIn("Not used in pipes.", str(requests[0]))
        result, requests = session(self.root, [], access=config, questions=first + "yes\nSam\n")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(requests)

    def test_piped_groups_consume_the_last_choice_even_at_four(self):
        setup = "/agents new\n"
        for n in range(1, 5):
            setup += ("yes\n" if n > 1 else "") + f"Person {n}\n\n\n\n\n\n"
            result, requests = session(self.root, [{"text": "OK"}] * n, flags=("--agents",),
                                       questions=setup + "no\nActual brief\n")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([r["messages"][-1]["content"] for r in requests], ["Actual brief"] * n)
            self.assertTrue(all(not r.get("tools") for r in requests))
        for suffix in ("yes\nExtra\n", "", "no\n"):
            result, requests = session(self.root, [], flags=("--agents",), questions=setup + suffix)
            self.assertFalse(requests)
            self.assertEqual(result.returncode, 1)

    def test_piped_agent_setup_and_selection_require_a_brief(self):
        for script, message in (("/agents new\nKim\n", "during agent setup"),
                                ("/agents new\nKim\n\n\n\n\n\nno\n", "before a brief"),
                                ("/agents use opinion\n", "before a brief")):
            with self.subTest(script=script):
                result, requests = session(self.root, [], flags=("--agents",), questions=script)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Input ended " + message, result.stderr)
                self.assertFalse(requests)

    def test_interactive_setup_cancellation_keeps_the_original_recipients(self):
        requests, err = self.interactive(
            [{"text": "OK"}], ["/agents use opinion", "/agents new", "Kim", EOFError(),
                               "/agents new", "Sol", KeyboardInterrupt(), "Review"])
        self.assertEqual(err.count("Cancelled. Back to chat."), 2)
        child, = requests
        self.assertFalse(child.get("tools"))
        self.assertEqual(child["messages"][-1]["content"], "Review")

    def test_direct_groups_advance_diagnostic_turns_and_clear_rounds(self):
        result, _ = session(self.root, [{"text": "OK"}] * 5, flags=("--agents", "--trace", "run.jsonl"),
                            access='writable_dirs=["."]\n',
                            questions="/agents use opinion,explorer\nFirst\n/agents use opinion\nSecond\n"
                                      "Lead\n/agents use explorer\nLast\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        records = map(json.loads, (self.root / "run.jsonl").read_text(encoding="utf-8").splitlines())
        self.assertEqual([(r["turn"], r["round"]) for r in records if r["event"] == "agent"],
                         [(1, 0), (1, 0), (2, 0), (4, 0)])

    def test_direct_reports_warn_without_running_lead_compaction(self):
        result, requests = session(self.root, [{"text": "A" * 7000}] * 5,
                                   flags=("--agents", "--context-window", "8192"),
                                   questions="/agents use opinion\nBrief\n" * 5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(requests), 5)
        self.assertIn("Use /compact", result.stderr)

    def test_guided_setup_corrects_typos_without_losing_other_fields(self):
        requests, err = self.interactive(
            [{"text": "OK"}], ["/agents new", "Kim", "opino", "Opinion", "Be skeptical",
                               "unknown", "reason", "hgh", "high", "recent 0", "none", "maybe", "no", "Review"])
        self.assertEqual(err.count("Unknown choice"), 4)
        self.assertIn("positive number", err)
        request, = requests
        self.assertEqual(request["reasoning_effort"], "high")
        self.assertIn("Be skeptical", request["messages"][0]["content"])

    def test_guided_setup_in_fixed_editor_accepts_literal_slash_instruction(self):
        provider = self.enterContext(running_provider([{"text": "Assessed"}]))
        config = provider.write_config(self.root)
        prompts = ["/agents new", "Kim", "", "/mod", "", "low", "", "", "Review", "/exit"]
        scripts = [nullcontext(iter(s + "\r")) for s in prompts]
        for mod in ("menu", "terminal", "live_input"):
            self.enterContext(patch(f"mundane.{mod}.terminal_size", return_value=os.terminal_size((80, 24))))
        self.enterContext(patch.multiple("mundane.terminal", _fixed="chat", _tool=None, _context=None))
        self.enterContext(patch("mundane.menu.keyboard", side_effect=scripts))
        self.enterContext(patch.object(LiveInput, "wait", return_value=nullcontext()))
        self.enterContext(redirect_stdout(io.StringIO()))
        err = self.enterContext(redirect_stderr(io.StringIO()))
        code = main(["chat", "--agents", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
        self.assertEqual(code, 0, err.getvalue())
        request, = provider.requests
        self.assertIn("\n/mod\n", request["messages"][0]["content"])
        self.assertEqual(request["reasoning_effort"], "low")
        self.assertIn("Next message to Kim", err.getvalue())

    def test_saved_bulk_clear_requires_confirmation_and_survives_reload(self):
        with patch("mundane.agent_ui.confirm_delete", side_effect=[False, True]) as confirm:
            requests, err = self.interactive(
                [{"text": "ALPHA"}, {"text": "BETA"}, {"text": "Notes"}],
                ["/agents use opinion,explorer", "Check", "/save", "/rename kept", "/agents clear all",
                 "/agents show {id}", "/agents clear all", "/clearctx", "/load kept", "/agents"])
        self.assertEqual(len(requests), 3)
        self.assertEqual(confirm.call_count, 2)
        self.assertIn("Clearing 2 saved agent histories", err)
        self.assertIn("ALPHA", err)
        self.assertIn("No agents in this chat", err)
        self.assertNotIn("Command failed", err)

    def test_saved_short_id_clear_confirms_resolved_name_and_id(self):
        identifier = "ab" * 16
        with (patch("mundane.agents.token_hex", return_value=identifier),
              patch("mundane.agent_ui.confirm_delete", return_value=False) as confirm):
            _, err = self.interactive(
                [{"text": "ALPHA"}, {"text": "Notes"}],
                ["/agents use opinion", "Assess", "/save", "/agents clear #ab", "/agents show {id}",
                 "/agents clear {id}", "/agents"])
        confirm.assert_called_once_with(f"agent opinion (#{identifier})")
        self.assertIn("ALPHA", err)
        self.assertIn("No agents in this chat", err)
        self.assertNotIn("Command failed", err)

    def test_staged_bulk_close_recovers_from_unwritable_child_checkpoint(self):
        stage = Session.stage_agents

        def fail_new_child_data(chat, directory, info, changes):
            if chat.info and any(changes.values()):
                raise OSError("Child data unavailable")
            return stage(chat, directory, info, changes)

        with (patch.object(Session, "stage_agents", fail_new_child_data),
              patch("mundane.agent_ui.confirm_delete", side_effect=[False, True]) as confirm):
            requests, err = self.interactive(
                [{"text": "ALPHA"}, {"text": "Notes"}, {"text": "Updated"}, {"text": "Lead"}],
                ["/agents use opinion", "First", "/save", "/rename kept", "/agents use {id}", "Follow up",
                 "/agents clear all", "/agents show {id}", "/agents clear all", "/save",
                 "/clearctx", "/load kept", "/agents", "Recovered"])
        self.assertEqual(confirm.call_count, 2)
        self.assertIn("Child data unavailable", err)
        self.assertIn("Updated", err)
        self.assertIn("Use /save to publish", err)
        self.assertIn("No agents in this chat", err)
        self.assertIn("Updated", str(requests[-1]))
        self.assertNotIn("Command failed", err)

    def test_bad_context_override_preserves_selected_recipients(self):
        requests, err = self.interactive(
            [{"text": "Answer"}],
            ["/agents use opinion", "/agents context recent 0", "/agents context abc", "Brief"])
        self.assertEqual(err.count("Command failed"), 2)
        self.assertFalse(requests[0].get("tools"))
        self.assertEqual(requests[0]["messages"][-1]["content"], "Brief")

    def test_partial_success_retry_targets_only_failed_recipient(self):
        requests, err = self.interactive(
            [{"text": "First"}, {"status": 400}, {"text": "Second"}, {"text": "Lead"}],
            ["/agents use opinion,explorer", "Inspect", "/agents retry", "Retry", "Continue"])
        self.assertIn("Next message goes to the lead", err)
        self.assertIn("/agents retry", err)
        self.assertEqual(len(requests), 4)
        self.assertIn("read_file", str(requests[2]["tools"]))
        self.assertNotIn("spawn_agent", str(requests[2]))
        self.assertEqual(requests[2]["messages"][-1]["content"], "Retry")
        self.assertIn("spawn_agent", str(requests[3]["tools"]))

    def test_autosaved_partial_retry_survives_leave_cancel_and_unrelated_close(self):
        questions = ["/agents new", "Ada", "", "", "", "", "", "yes",
                     "Finn", "", "Check the missing link", "", "", "", "no", "Review",
                     "/clearctx", "/agents clear {id}", "/agents retry", "Again"]
        with patch("mundane.commands.leave_choice", side_effect=[""]) as leave:
            requests, err = self.interactive(
                [{"text": "Good"}, {"status": 400}, {"text": "Done"}],
                questions, access="[history]\nenabled=true\n")
        leave.assert_called_once_with("/clearctx", False, False, True)
        self.assertNotIn("Command failed", err)
        self.assertIn("Check the missing link", requests[2]["messages"][0]["content"])

    def test_lead_closing_a_failed_followup_preserves_other_retries(self):
        identifier = "ab" * 16
        with patch("mundane.agents.token_hex", side_effect=[identifier, "cd" * 16, "ef" * 16, "12" * 16]):
            requests, err = self.interactive(
                [{"call": "spawn_agent", "args": {"name": "Ada", "profile": "opinion", "task": "First"}},
                 {"text": "Report"}, {"text": "Ready"}, {"status": 400}, {"text": "Peer"}, {"status": 400},
                 {"call": "close_agent", "args": {"id": "#" + identifier}}, {"text": "Closed"}, {"text": "Done"}],
                ["Start", "/agents use #ab,opinion,explorer", "Inspect", "Close Ada", "/agents retry", "Again"])
        self.assertIn("Removed closed agents from retry", err)
        self.assertNotIn("Command failed", err)
        self.assertIn("read_file", str(requests[-1]["tools"]))
        self.assertNotIn("spawn_agent", str(requests[-1]))

    def test_show_explains_paused_explorer(self):
        _, err = self.interactive([{"text": "Report"}],
                                  ["/agents use explorer", "Inspect", "/tools off all",
                                   "/tools on followup_agent", "/agents show {id}"])
        self.assertIn("paused (No workspace readers", err)
        self.assertIn("Initial access:", err)

    def test_retry_does_not_share_successful_peer_or_prior_dialogue(self):
        requests, err = self.interactive(
            [{"text": "PRIOR_MARKER"}, {"text": "PEER_MARKER"}, {"status": 400}, {"text": "Second"}],
            ["Start", "/agents use opinion,explorer", "/agents context full", "Review", "/agents retry", "Retry"])
        self.assertIn("PRIOR_MARKER", str(requests[2]))
        self.assertNotIn("PRIOR_MARKER", str(requests[3]))
        self.assertNotIn("PEER_MARKER", str(requests[3]))
        self.assertIn("Retry shares no parent dialogue", err)

    def test_noop_settings_keep_duplicate_retry_identifiable(self):
        questions = ["/agents new", "Peer", "", "First view", "", "", "", "yes",
                     "Peer", "", "Second view", "", "", "", "no", "/agents", "Review",
                     "/tools on read_file", "/model reason", "/mode native", "/translator reason",
                     "/agents retry", "/agents", "Again"]
        requests, err = self.interactive([{"text": "First"}, {"status": 400}, {"text": "Done"}], questions)
        self.assertIn("Peer (selection 1), Peer (selection 2)", err)
        self.assertIn("Next message to Peer (selection 2)", err)
        self.assertNotIn("Agent retry cleared", err)
        self.assertIn("Second view", requests[-1]["messages"][0]["content"])

    def test_settings_changes_clear_retry(self):
        for command in ("/mode translated", "/model other", "/tools off read_file", "/translator other"):
            with self.subTest(command=command):
                requests, err = self.interactive(
                    [{"text": "First"}, {"status": 400}],
                    ["/agents use opinion,explorer", "Review", command, "/agents retry"])
                self.assertEqual(len(requests), 2)
                self.assertIn("Agent retry cleared", err)
                self.assertIn("No failed recipients to retry", err)

    def test_interrupt_at_partial_success_notice_cannot_drop_published_history(self):
        def interrupt(message):
            if "Next message goes to the lead" in message:
                raise KeyboardInterrupt

        with patch("mundane.__main__.progress", side_effect=interrupt):
            self.interactive([{"text": "First"}, {"status": 400}],
                             ["/agents use opinion,explorer", "Review"], access="[history]\nenabled=true\n")
        log, = (self.root / ".mundane-llm-tools" / "sessions").glob("*/history.jsonl")
        self.assertIn("First", log.read_text(encoding="utf-8"))

    def test_direct_validation_failure_restores_the_escaped_brief(self):
        lines = []
        with patch.object(Session, "sent", side_effect=ValueError("Scope changed")):
            requests, err = self.interactive(
                [], ["/agents use opinion", "//example", "/agents use explorer", "/agents new", "/agents cancel"],
                lines=lines)
        self.assertFalse(requests)
        self.assertIn("Scope changed", err)
        self.assertEqual(lines[2:5], [("//example", 9)] * 3)
        self.assertEqual(err.count("before selecting other recipients"), 2)

    def test_failed_auto_record_blocks_new_typed_turn_until_saved(self):
        save = Session.save

        def fail_first(chat, messages, **kwargs):
            if not chat.info and not kwargs.get("client"):
                raise OSError("Disk full")
            return save(chat, messages, **kwargs)

        lines = []
        with patch.object(Session, "save", fail_first):
            requests, err = self.interactive(
                [{"text": "ALPHA"}, {"text": "Notes"}, {"text": "BETA"}],
                ["/agents use opinion", "Question", "Blocked", "/save", "/agents use {id}", "",
                 "/agents use {id}", "Resume"],
                access="[history]\nenabled=true\n", lines=lines)
        self.assertEqual(lines[3:6], [("Blocked", 7)] * 3)
        self.assertIn("Send the lead message", err)
        self.assertIn("Disk full", err)
        self.assertIn("Use /save before sending", err)
        self.assertNotIn("Agent changes saved", err.partition("Use /save before sending")[0])
        self.assertNotIn("Blocked", str(requests))
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["Question", "ALPHA", "Resume"])

    def test_failed_autosave_with_agents_off_only_blocks_typing_for_saved_agents(self):
        save = Session.save

        def fail_second(chat, messages, **kwargs):
            if chat.turns == 2:
                raise OSError("Disk full")
            return save(chat, messages, **kwargs)

        for saved in (False, True):
            with self.subTest(saved=saved), patch.object(Session, "save", fail_second):
                setup = ["/agents use opinion"] if saved else []
                requests, err = self.interactive(
                    [{"text": "Reply"}] * 3,
                    [*setup, "First", "/agents off", "Second", "/agents on", "Third"],
                    access="[history]\nenabled=true\n")
                self.assertIn("Disk full", err)
                self.assertIn("Use /save before changing agent availability", err)
                self.assertEqual("before sending another message or compacting" in err, saved)
                self.assertEqual(len(requests), 2 if saved else 3)

    def test_paused_brief_survives_reenable_until_explicitly_cancelled(self):
        lines = []
        _, err = self.interactive([], ["/agents use opinion", "/agents off", "Revise", "/agents on",
                                      "/agents use explorer", "/agents cancel", "/agents use explorer",
                                      "/agents cancel"], lines=lines)
        self.assertEqual(lines[3:6], [("Revise", 6)] * 3)
        self.assertEqual(lines[6:8], [("", 0)] * 2)
        self.assertEqual(err.count("before selecting other recipients"), 1)

    def test_inactive_reviewer_credential_masked_on_assignment_save_and_naming(self):
        marker = "synthetic-reviewer-value"
        extra = ('[port.review_model]\nname="review"\nbase_url="https://example.invalid"\n'
                 'api_key_env="MUNDANE_TEST_REVIEW_KEY"\n')
        with patch.dict(os.environ, MUNDANE_TEST_REVIEW_KEY=marker):
            result, requests = session(self.root, [{"text": "Answer"}, {"text": "Team"}], flags=("--agents",),
                                       access=extra, questions=f"/agents use opinion\nReview {marker}\n/save\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(requests), 2)
        self.assertIn("Review [redacted]", str(requests[0]))
        self.assertNotIn(marker, str(requests))
        for path in (self.root / ".mundane-llm-tools/sessions").glob("*/*.json"):
            self.assertNotIn(marker, path.read_text("utf-8"))

    def test_inspector_does_not_emit_terminal_control_sequences(self):
        _, err = self.interactive([{"text": "ALPHA\x1b[2J"}],
                                  ["/agents use opinion", "Idea", "/agents show {id}"])
        self.assertIn("ALPHA", err)
        self.assertNotIn("\x1b", err)

    def test_recipient_validation_does_not_silently_retarget(self):
        requests, err = self.interactive(
            [{"text": "ALPHA"}],
            ["/agents use opinion", "/agents use unknown", "/mode translated", "/attach photo.png",
             "/tools off all", "Question", "/agents clear", "/agents show {id}", "/agents clear all",
             "/agents show {id}"])
        self.assertEqual(len(requests), 1)
        self.assertFalse(requests[0].get("tools"))
        self.assertEqual(err.count("Command failed"), 5)
        self.assertIn("ALPHA", err)

    @contextmanager
    def typing_during_waits(self, *edits):
        busy = iter(edits)

        @contextmanager
        def wait(editor, label):
            try:
                yield
            finally:
                editor.poll(iter(next(busy, "")))

        with patch("mundane.terminal._fixed", "chat"), patch.object(LiveInput, "wait", wait):
            yield

    def queue_during_first_wait(self, steps, questions, *, access="", sharing="none", lines=None):
        with self.typing_during_waits("Later\r"):
            return self.interactive(steps, ["/agents use opinion", "/agents context " + sharing, "Idea", *questions],
                                    access=access, lines=lines)

    def test_unsubmitted_line_stays_with_lead_and_failed_brief_waits_for_retry(self):
        lines = []
        with self.typing_during_waits("Later"):
            requests, err = self.interactive(
                [{"status": 400}, {"text": "Private reply"}, {"text": "Done"}],
                ["/agents use opinion", "/agents context full", "//Idea", "/save", "Later",
                 "/agents retry", "/agents", "//Idea"], lines=lines)
        self.assertEqual(lines[3:5], [("Later", 5)] * 2)
        self.assertEqual(lines[6:8], [("//Idea", 6)] * 2)
        self.assertIn("/agents retry", err)
        failed, lead, retry = requests
        self.assertIn("spawn_agent", str(lead["tools"]))
        self.assertEqual(lead["messages"][-1]["content"], "Later")
        self.assertEqual(retry["messages"], failed["messages"])

    def test_unsubmitted_line_keeps_partial_retry_recipient_only(self):
        lines = []
        with self.typing_during_waits("Later"):
            requests, err = self.interactive(
                [{"text": "Peer"}, {"status": 400}, {"text": "Private reply"}, {"text": "Done"}],
                ["/agents use opinion,explorer", "/agents context full", "Idea", "/agents", "Later",
                 "/agents retry", "Again"], lines=lines)
        self.assertEqual(lines[3:5], [("Later", 5)] * 2)
        self.assertEqual(lines[6], ("", 0))
        self.assertIn("/agents retry", err)
        self.assertIn("spawn_agent", str(requests[2]["tools"]))
        self.assertIn("read_file", str(requests[3]["tools"]))
        self.assertNotIn("Private reply", str(requests[3]))
        self.assertNotIn("Peer", str(requests[3]))

    def test_unsubmitted_line_during_held_send_does_not_consume_failed_brief(self):
        lines = []
        with self.typing_during_waits("Later\r", "Next"):
            requests, err = self.interactive(
                [{"status": 400}, {"text": "Lead"}, {"text": "Lead again"}, {"text": "Done"}],
                ["/agents use opinion", "Idea", "/send", "/agents retry", "Next", "/agents retry", "Idea"],
                lines=lines)
        self.assertEqual(lines[2:7], [("", 0), ("Next", 4), ("Next", 4), ("", 0), ("Idea", 4)])
        self.assertIn("Send the lead message", err)
        self.assertEqual([bool(r.get("tools")) for r in requests], [False, True, True, False])

    def test_held_lead_can_close_a_failed_recipient_without_retargeting_the_brief(self):
        for other in ("", ",opinion"):
            lines = []
            identifier = "ab" * 16
            with (self.subTest(other=other), self.typing_during_waits("", "", "", "Close Ada\r"),
                  patch("mundane.agents.token_hex", side_effect=[identifier, "cd" * 16, "ef" * 16])):
                requests, err = self.interactive(
                    [{"call": "spawn_agent", "args": {"name": "Ada", "profile": "opinion", "task": "First"}},
                     {"text": "Report"}, {"text": "Ready"}, {"status": 400},
                     *([{"status": 400}] if other else []),
                     {"call": "close_agent", "args": {"id": "#" + identifier}}, {"text": "Closed"}, {"text": "Done"}],
                    ["Start", "/agents use #ab" + other, "Inspect", "/send",
                     *(["/agents retry", "Inspect"] if other else [])], lines=lines)
                self.assertEqual(lines[4], ("", 0))
                if other:
                    self.assertEqual(lines[5], ("Inspect", 7))
                    self.assertEqual(len(requests), 8)
                    self.assertNotIn("spawn_agent", str(requests[-1]))
                else:
                    self.assertIn("Unsent brief: Inspect", err)
                    self.assertEqual(len(requests), 6)

    def test_interrupt_before_or_after_roster_commit_discards_the_whole_turn(self):
        commit = Assignments.commit
        for after in (False, True):
            def interrupted(workers):
                if after or not workers.changed:
                    commit(workers)
                if workers.changed:
                    raise KeyboardInterrupt

            lines = []
            with self.subTest(after=after), patch.object(Assignments, "commit", interrupted):
                requests, err = self.interactive(
                    [{"text": "Cancelled report"}, {"text": "Lead"}],
                    ["/agents use opinion", "Inspect", "/agents cancel", "/agents", "Next"],
                    access="[history]\nenabled=true\n", lines=lines)
                self.assertIn("Agent selection kept for retry", err)
                self.assertEqual(lines[2], ("Inspect", 7))
                self.assertIn("Open agents: 0/", err)
                self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["Next"])
                root = self.root / ".mundane-llm-tools/sessions"
                saved = list(session_store.stored(root))
                self.assertTrue(saved)
                for info in saved:
                    self.assertEqual((info.turns, info.count, info.agents), (1, 2, {}))
                    self.assertNotIn("Cancelled report", (root / info.id / "history.jsonl").read_text("utf-8"))

    def test_interrupted_ordinary_autosave_warns_before_history_can_be_replaced(self):
        publish = session_store.publish

        def interrupt_first(directory, info):
            if info.turns == 1 and not info.kept:
                raise KeyboardInterrupt
            publish(directory, info)

        with patch.object(session_store, "publish", interrupt_first):
            requests, err = self.interactive(
                [{"text": "First answer"}, {"text": "Recovered"}, {"text": "Next answer"}],
                ["/agents off", "First", "/save", "Next"], access="[history]\nenabled=true\n")
        self.assertIn("Use /save before the next message", err)
        self.assertIn("First answer", str(requests[-1]["messages"]))
        log, = (self.root / ".mundane-llm-tools/sessions").glob("*/history.jsonl")
        self.assertEqual([json.loads(line)["content"] for line in log.read_text("utf-8").splitlines()],
                         ["First", "First answer", "Next", "Next answer"])

    def test_interrupted_autosave_after_publication_holds_queue(self):
        publish = session_store.publish

        def interrupt(directory, info):
            publish(directory, info)
            raise KeyboardInterrupt

        with patch.object(session_store, "publish", interrupt):
            requests, err = self.queue_during_first_wait(
                [{"text": "ALPHA"}], ["/unqueue", "/agents show {id}"], access="[history]\nenabled=true\n")
        self.assertEqual(len(requests), 1)
        self.assertIn("Held for review", err)
        self.assertIn("ALPHA", err)
        self.assertNotIn("Save failed", err)

    def test_queue_runs_on_lead_after_direct_assignment(self):
        requests, _ = self.queue_during_first_wait([{"text": "ALPHA"}, {"text": "BETA"}], [])
        first, second = requests
        self.assertFalse(first.get("tools"))
        self.assertIn("spawn_agent", str(second["tools"]))
        self.assertEqual(second["messages"][-1]["content"], "Later")

    def test_held_lead_reply_cannot_be_shared_with_a_retry_without_consent(self):
        requests, err = self.queue_during_first_wait(
            [{"status": 400}, {"text": "Private lead reply"}, {"text": "Retry succeeded"}],
            ["/send", "Retry"], sharing="recent 1")
        self.assertIn("Kept agent recipients without parent dialogue", err)
        self.assertNotIn("Private lead reply", str(requests[-1]))
        self.assertNotIn("Later", str(requests[-1]))
        self.assertFalse(requests[-1].get("tools"))

    def test_autosave_failure_keeps_live_worker(self):
        with patch.object(Session, "completed", side_effect=OSError("disk full")):
            requests, err = self.interactive([{"text": "ALPHA"}, {"text": "BETA"}],
                                              ["/agents use opinion", "Idea", "/agents use {id}", "Continue"])
        self.assertIn("disk full", err)
        self.assertEqual(requests[1]["messages"][-2]["content"], "ALPHA")

    def test_failed_direct_assignment_preserves_selection_until_success(self):
        lines = []
        requests, err = self.interactive(
            [{"status": 400}, {"text": "ALPHA"}, {"text": "BETA"}],
            ["/agents use opinion", "First", "Try again", "Back to lead"], lines=lines)
        self.assertEqual(lines[2], ("First", 5))
        self.assertIn("Agent selection kept", err)
        first, retry, lead = requests
        self.assertFalse(first.get("tools"))
        self.assertFalse(retry.get("tools"))
        self.assertEqual(retry["messages"][-1]["content"], "Try again")
        self.assertIn("spawn_agent", str(lead["tools"]))

    def test_unverified_manual_save_blocks_turn_compaction_and_close(self):
        publish = session_store.publish

        def interrupted(directory, info):
            publish(directory, info)
            raise PermissionError("busy")

        with (patch.object(session_store, "publish", interrupted),
              patch.object(session_store, "metadata", side_effect=PermissionError("busy"))):
            requests, err = self.interactive(
                [{"text": "Ready"}, {"text": "team"}],
                ["/agents use opinion", "Review", "/save", "Next", "/compact", "/agents clear all", "/exit"])
        self.assertEqual(len(requests), 2)
        self.assertIn("Cannot verify", err)
        self.assertEqual(err.count("before sending another message or compacting"), 2)
        self.assertIn("verify the previous save before clearing agents", err)
        self.assertNotIn("Cleared all agents", err)

    def test_piped_unsaved_agent_update_fails_on_exit_unless_recovered(self):
        for ending, expected in (("", 1), ("/exit\n", 1), ("/save\n", 0)):
            with self.subTest(ending=ending), scratch_workspace() as root:
                steps = [{"text": "Original"}, {"text": "Saved"}, {"text": "Updated"}]
                provider = self.enterContext(running_provider(steps))
                config = provider.write_config(root)
                script = "/agents use opinion\nFirst\n/save\n/agents use opinion\nNext\n" + ending
                stage = Session.stage_agents

                def fail_once(chat, directory, info, changes):
                    if chat.info and not getattr(chat, "injected", False):
                        chat.injected = True
                        raise OSError("disk full")
                    return stage(chat, directory, info, changes)

                with (patch.object(Session, "stage_agents", fail_once), patch("sys.stdin", io.StringIO(script)),
                      redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO())):
                    code = main(["chat", "--agents", "--config", str(config), "--workspace", str(root)])
                self.assertEqual(code, expected, err.getvalue())
                self.assertIn("disk full", err.getvalue())
                path, = (root / ".mundane-llm-tools/sessions").glob("*/metadata.json")
                self.assertEqual(len(session_store.metadata(path.parent).agents), 2 if ending == "/save\n" else 1)

    def test_failed_piped_assignment_requires_reselection_on_resume(self):
        failed, requests = session(
            self.root, [{"text": "Hello"}, {"text": "Notes"}, {"status": 400}], flags=("--agents",),
            questions="Start\n/save\n/agents new\nKim\n\n\n\n\nrecent 1\nno\nReview\n")
        self.assertEqual(failed.returncode, 1)
        self.assertNotIn("Agent selection kept", failed.stderr)
        self.assertIn("Review", requests[-1]["messages"][-1]["content"])
        resumed, requests = session(self.root, [], flags=("--agents", "--resume"))
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertFalse(requests)
        self.assertIn("No saved reply to '[Agents Kim]", resumed.stderr)
        self.assertIn("next message goes to the lead", resumed.stderr)
        self.assertIn("Reselect recipients and sharing", resumed.stderr)

    def test_held_queue_cannot_consume_or_block_retry_selection(self):
        for command in ("/send", "/unqueue"):
            with self.subTest(command=command):
                steps = [{"status": 400}]
                if command == "/send":
                    steps.append({"text": "Lead"})
                steps.append({"text": "ALPHA"})
                lines = []
                requests, err = self.queue_during_first_wait(steps, [command, "Retry"], lines=lines)
                self.assertEqual(lines[3:5], [("", 0), ("Idea", 4)])
                self.assertIn("Held for review", err)
                self.assertEqual(len(requests), len(steps))
                if command == "/send":
                    self.assertIn("spawn_agent", str(requests[1]["tools"]))
                    self.assertEqual(requests[1]["messages"][-1]["content"], "Later")
                self.assertFalse(requests[-1].get("tools"))
                self.assertEqual(requests[-1]["messages"][-1]["content"], "Retry")

    def test_ctrl_c_disconnects_active_agent_and_discards_sibling_history(self):
        disconnected = threading.Event()
        reply = Handler.reply

        def interrupt(handler, *args):
            if len(handler.server.requests) == 2:
                _thread.interrupt_main()
                handler.connection.settimeout(3)
                try:
                    if not handler.connection.recv(1):
                        disconnected.set()
                except ConnectionError:
                    disconnected.set()
            reply(handler, *args)

        lines = []
        with patch.object(Handler, "reply", interrupt):
            requests, err = self.interactive(
                [{"text": "ALPHA"}, {"text": "BETA"}, {"text": "Recovered"}],
                ["/agents use opinion,explorer", "Inspect", "/agents", "/agents cancel", "Resume"], lines=lines)
        self.assertEqual(lines[2], ("Inspect", 7))
        self.assertTrue(disconnected.wait(1), (len(requests), err))
        self.assertIn("No agents in this chat", err)
        self.assertIn("Cancelled", err)
        self.assertIn("Agent selection kept", err)
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["Resume"])

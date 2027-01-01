"""Run the CLI as a separate process against the loopback provider.

Script native and delegated conversations, including retries, compaction
and session restore. Compare the request sequence, output streams, exit
status and files so a plausible scripted reply alone cannot pass a test.
"""

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fake_provider import EDIT, READ, STOCK, demo_workspace, example_steps, running_provider
from mundane.session_store import metadata
from scratch import scratch_workspace
from test_client import call
from test_git import GitFixture


ROOT = Path(__file__).resolve().parents[1]


def session(root, steps, *, command=("chat",), questions="", delegated=False, access="",
            flags=(), context_limit=None, record=None, models=None):
    """Run the installed Python interpreter against this checkout and one local script."""
    with running_provider(steps, context_limit=context_limit, record=record, models=models) as provider:
        config = provider.write_config(root, delegated=delegated, access=access)
        argv = [sys.executable, "-B", "-m", "mundane", *command, "--config", str(config), *flags]
        if command[0] != "doctor":
            argv.extend(["--workspace", str(root)])
        result = subprocess.run(argv, cwd=ROOT, input=questions, text=True, encoding="utf-8",
                                capture_output=True, timeout=20)
        return result, provider.requests


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.file = self.root / "stock.py"
        self.file.write_text(STOCK, encoding="utf-8")

    def saved(self):
        path, = (self.root / ".mundane-llm-tools/sessions").glob("*/metadata.json")
        info = metadata(path.parent)
        return info.name, path.parent / info.context

    def test_demo_rejects_invalid_limits_before_starting(self):
        for option, value in (("--port", "65536"), ("--delay", "nan"), ("--context-limit", "-1")):
            result = subprocess.run([sys.executable, "-B", "-S", "tests/fake_provider.py", option, value],
                                    cwd=ROOT, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("error: " + option, result.stderr)

    def test_demo_discovery_from_another_terminal(self):
        demo_workspace(self.root)
        steps = [{"call": "find_files", "args": {"pattern": "*.py"}}, {"echo": True}]
        with patch.dict(os.environ):
            os.environ.pop("GIT_CEILING_DIRECTORIES", None)
            result, _ = session(self.root, steps, questions="Find Python files\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("stock.py", result.stdout)

    def test_scripted_session_picker_example(self):
        steps = example_steps("sessions")
        questions = "Why does exact stock fail?\n/save\nHow would you fix it?\n/save\n/clearctx\n/load\n"
        first, _ = session(self.root, steps[:4], questions=questions)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("/load stock-review-", first.stderr)
        name, _ = self.saved()
        questions = f"/load {name}\nWhat was the problem?\n/compact\n/context\n/exit\n"
        second, requests = session(self.root, steps[4:], questions=questions)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("stock.py:2", second.stdout)
        self.assertNotIn("Running read_file", second.stderr)
        self.assertEqual(len(requests), 2)
        messages = requests[0]["messages"]
        self.assertEqual([m["content"] for m in messages if m["role"] == "user"],
                         ["Why does exact stock fail?", "How would you fix it?", "What was the problem?"])
        result, = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertIn("return available > requested", result)

    def test_where_reports_the_local_folder_without_sending_a_turn(self):
        result, requests = session(self.root, [{"text": "Hi"}, {"text": "greeting"}],
                                   questions="/where\nHello\n/save\n/where\n/clearctx\n/where\n/exit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        _, context = self.saved()
        self.assertEqual(result.stderr.count(f"Not saved yet. Local sessions folder\n{context.parent.parent}"), 2)
        self.assertIn(f"Local session folder\n{context.parent}", result.stderr)
        self.assertEqual(len(requests), 2)
        self.assertNotIn("/where", str(requests))

    def test_scripted_rate_limit_example(self):
        result, requests = session(self.root, example_steps("retry"), questions="Read stock.py\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("HTTP 429", result.stderr)
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(result.stderr.count("Running read_file"), 1)
        self.assertIn("return available > requested", result.stdout)

    def test_scripted_two_model_example(self):
        result, requests = session(self.root, example_steps("delegated"), delegated=True,
                                   questions="Why does exact stock fail?\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r["model"] for r in requests], ["reason", "translator"] * 2)
        self.assertIn("return available > requested", requests[2]["messages"][-1]["content"])
        self.assertEqual(result.stdout.strip(), "stock.py:2 excludes exact matches.")

    def test_first_launch_and_doctor(self):
        result = subprocess.run([sys.executable, "-B", "-m", "mundane", "doctor",
                                 "--config", str(self.root / "missing.toml")],
                                cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--config", result.stderr)
        self.assertEqual(result.stdout, "")
        result, requests = session(self.root, [{"call": "probe", "args": {"number": 42}}],
                                   command=("doctor",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("passed", result.stdout)
        self.assertEqual(requests[0]["tools"][0]["function"]["name"], "probe")

    def test_model_listing_and_chat_use_only_models_api(self):
        models = [{"id": "basic"}, {"id": "rich", "context_length": 8192,
                  "capabilities": {"tools": True, "thinking": False, "vision": True}}]
        result, requests = session(self.root, [], command=("doctor", "--list"), models=models)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests, [{"method": "GET", "path": "/v1/models"}])
        self.assertIn("basic Unknown Unknown Unknown Unknown", " ".join(result.stdout.split()))
        self.assertIn("rich 8192 Yes No Yes", " ".join(result.stdout.split()))
        self.assertNotIn("probe", result.stdout)

        chat, turns = session(self.root, [{"text": "one"}, {"text": "two"}], models=models,
                              questions="/help\nFirst\n/models\nSecond\n")
        self.assertEqual(chat.returncode, 0, chat.stderr)
        self.assertIn("/models", chat.stderr)
        self.assertIn(result.stdout, chat.stderr)
        self.assertEqual(turns[1:2], requests)
        self.assertEqual(turns[2]["model"], "reason")
        self.assertEqual([m["content"] for m in turns[2]["messages"][1:]], ["First", "one", "Second"])

    def test_delegated_probe_uses_protocol_only_on_primary(self):
        steps = [{"text": "Please call probe with forty-two."},
                 {"call": "probe", "args": {"number": 42}}]
        result, requests = session(self.root, steps, command=("doctor",), delegated=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        primary, translator = requests
        self.assertIn("END_REQUEST", primary["stop"])
        self.assertNotIn("tools", primary)
        self.assertNotIn("stop", translator)
        probe, = translator["tools"]
        self.assertEqual(probe["function"]["parameters"]["properties"], {"number": {"type": "integer"}})

    def test_probe_all_uses_native_calls_and_continues_after_failure(self):
        models = [{"id": "first", "capabilities": ["tools"]}, {"id": "first"},
                  {"id": "second"}, {"id": "third"}]
        steps = [{"status": 400}, {"call": "probe", "args": {"number": 41}},
                 {"call": "probe", "args": {"number": 42}}]
        result, requests = session(self.root, steps, command=("doctor", "--probe-all"),
                                   delegated=True, models=models)
        self.assertEqual(result.returncode, 1)
        self.assertIn("2 of 3", result.stderr)
        self.assertIn("HTTP 400", result.stderr)
        self.assertIn("first Unknown Yes Unknown Unknown FAIL", " ".join(result.stdout.split()))
        self.assertEqual(result.stdout.count("FAIL"), 2)
        self.assertIn("PASS", result.stdout)
        self.assertEqual(requests[0], {"method": "GET", "path": "/v1/models"})
        self.assertEqual([r["model"] for r in requests[1:]], ["first", "second", "third"])
        for req in requests[1:]:
            self.assertEqual(req["tools"][0]["function"]["name"], "probe")
            self.assertEqual(len(req["messages"]), 1)

    def test_empty_model_list(self):
        for flag, status in (("--list", 0), ("--probe-all", 1)):
            result, requests = session(self.root, [], command=("doctor", flag), models=[])
            self.assertEqual(result.returncode, status)
            self.assertIn("No models", result.stdout + result.stderr)
            self.assertEqual(len(requests), 1)

    def test_chat_commands_are_local(self):
        steps = [{"text": "Answer"}, {"text": "Second"}]
        questions = "/help\n/tools\n/context\n/save\n/load\n/compact\nOne\n/clearctx\n//example\n/quit\n"
        result, requests = session(self.root, steps, questions=questions)
        self.assertEqual(result.returncode, 0, result.stderr)
        for label in ("/compact", "read_file", "Estimated context", "Nothing to save",
                      "No saved sessions", "Nothing to compact", "Start a new chat",
                      "Started a new chat. Saved sessions and scrollback are unchanged."):
            self.assertIn(label, result.stderr)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[1]["messages"], [requests[0]["messages"][0],
                         {"role": "user", "content": "/example"}])
        self.assertFalse((self.root / ".mundane-llm-tools").exists())
        result, requests = session(self.root, [], questions="/unknown\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown command", result.stderr)
        self.assertEqual(requests, [])

    def test_resume_in_a_new_process_without_replaying_tools(self):
        steps = [READ, {"text": "Stock fails."}, {"text": "../../Stock review with a long title"}]
        result, requests = session(self.root, steps, questions="Read stock\n/save\n/load\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        naming = requests[-1]
        self.assertEqual(naming["max_tokens"], 512)
        self.assertNotIn("tools", naming)
        self.assertEqual(naming["messages"][-1]["content"], "Read stock\nStock fails.")
        name, path = self.saved()
        self.assertEqual((self.root / ".mundane-llm-tools/.gitignore").read_text(encoding="utf-8").strip(), "*")
        self.assertRegex(name, r"^stock-review-with-a-\d{8}-\d{6}$")
        self.assertIn("/load " + name, result.stderr)
        history = json.loads(path.read_text(encoding="utf-8"))["messages"]
        self.assertEqual(history, requests[1]["messages"][1:] +
                         [{"role": "assistant", "content": "Stock fails."}])
        (self.root / "AGENTS.md").write_text("New instructions.", encoding="utf-8")
        result, requests = session(self.root, [{"text": "Line 2."}],
                                   questions=f"/load {name}\nWhere?\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(requests), 1)
        self.assertIn("New instructions.", requests[0]["messages"][0]["content"])
        self.assertEqual(requests[0]["messages"][1:-1], history)
        self.assertNotIn("Running read_file", result.stderr)

    def test_restore_native_tools_in_text_mode_and_save_again(self):
        batch = {"role": "assistant", "content": "Inspecting stock.",
                 "tool_calls": [call("read_file", {"path": "stock.py"}, "read"),
                                call("get_file_info", {"path": "stock.py"}, "info")]}
        result, _ = session(self.root, [{"message": batch}, {"text": "Inspected."}, {"text": "native"}],
                            questions="Check stock\n/save\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        name, original = self.saved()
        steps = [{"text": "ANSWER: Line 2."}, {"text": "ANSWER"}]
        result, requests = session(self.root, steps, delegated=True,
                                   questions=f"/load {name}\nWhich line?\n/save\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r["model"] for r in requests], ["reason", "translator"])
        history = requests[0]["messages"][1:-1]
        self.assertTrue(all(m["role"] in ("user", "assistant") and isinstance(m["content"], str)
                            and "tool_calls" not in m and "tool_call_id" not in m for m in history))
        self.assertIn("Inspecting stock.", history[1]["content"])
        self.assertIn("stock.py", history[1]["content"])
        self.assertIn("read_file", history[2]["content"])
        self.assertIn("available > requested", history[2]["content"])
        self.assertIn("get_file_info", history[3]["content"])
        self.assertIn("bytes", history[3]["content"])
        self.assertNotIn("Running ", result.stderr)
        saved, path = self.saved()
        self.assertEqual((saved, path.parent), (name, original.parent))
        result, requests = session(self.root, [{"text": "Yes."}], questions=f"/load {saved}\nStill here?\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests[0]["messages"][1:1 + len(history)], history)
        self.assertNotIn("Running ", result.stderr)

    def test_delegated_save_and_compact_use_primary_only(self):
        steps = [{"text": "ANSWER: Hello"}, {"text": "ANSWER"}, {"text": "greetings"},
                 {"text": "We said hello."}, {"text": "ANSWER: Bye"}, {"text": "ANSWER"}]
        result, requests = session(self.root, steps, delegated=True,
                                   questions="Hi\n/save\n/compact\nGoodbye\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Compacted from", result.stderr)
        self.assertEqual([r["model"] for r in requests],
                         ["reason", "translator", "reason", "reason", "reason", "translator"])
        naming, summary = requests[2:4]
        self.assertEqual(naming["max_tokens"], 512)
        for request in (naming, summary):
            self.assertNotIn("tools", request)
            self.assertNotIn("stop", request)
        self.assertIn("Hello", summary["messages"][-1]["content"])
        self.assertIn("We said hello.", requests[4]["messages"][1]["content"])
        self.assertEqual(len(requests[4]["messages"]), 3)

    def test_manual_compaction_keeps_shorter_original(self):
        # Piped chat must continue even if the model exceeds its output budget.
        for size in (40, 500):
            with self.subTest(size=size):
                steps = [{"text": "OK."}, {"text": "Long notes " * size}, {"text": "Done."}]
                result, requests = session(self.root, steps, questions="First\n/compact\nNext\n",
                                           flags=("--context-window", "1800"))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Kept the original conversation", result.stderr)
                self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                                 ["First", "OK.", "Next"])

    def test_follow_up_and_usage(self):
        record = io.StringIO()
        steps = [{"call": "find_files", "args": {"pattern": "*.py"}, "usage": 2500},
                 READ, {"text": "Exact stock fails."}, {"text": "Line 2."}]
        result, requests = session(self.root, steps, questions="What fails?\nWhich line?\n/exit\n",
                                   flags=("--tokens-per-minute", "12000"), record=record)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([json.loads(line) for line in record.getvalue().splitlines()], requests)
        self.assertEqual(result.stdout, "Exact stock fails.\nLine 2.\n")
        self.assertNotIn("\x1b", result.stderr)
        self.assertIn("Running find_files", result.stderr)
        self.assertIn("Running read_file 'stock.py'", result.stderr)
        self.assertIn("Waiting for model (round 1/20)...\n", result.stderr)
        self.assertIn("stock.py", requests[1]["messages"][-1]["content"])
        self.assertLess(requests[1]["max_tokens"], 9500)
        self.assertIn("2:     return available > requested", requests[2]["messages"][-1]["content"])
        self.assertEqual(requests[-1]["messages"][-2]["content"], "Exact stock fails.")

    def test_piped_chat_uses_utf8_even_with_a_legacy_stream_encoding(self):
        question = "Find café in 東京"
        with patch.dict(os.environ, PYTHONIOENCODING="cp1252"):
            result, requests = session(self.root, [{"echo": True}], questions=question + "\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests[0]["messages"][-1]["content"], question)
        self.assertEqual(result.stdout, question + "\n")

    def test_save_reported_before_failed_request(self):
        access = 'writable_dirs=["."]\nwrite_approval="never"\n'
        result, _ = session(self.root, [EDIT, {"status": 401}], questions="Edit\n", access=access)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("available >= requested", self.file.read_text(encoding="utf-8"))
        self.assertLess(result.stderr.index("Saved stock.py"), result.stderr.index("HTTP 401"))

    def test_invalid_unicode_in_later_call_stops_before_first_edit(self):
        access = 'writable_dirs=["."]\nwrite_approval="never"\n'
        batch = {"role": "assistant", "tool_calls": [
            call("edit_file", EDIT["args"]), call("read_file", READ["args"], "\ud800")]}
        for delegated in (False, True):
            steps = [{"text": "Edit and read stock.py"}] if delegated else []
            steps.append({"message": batch})
            result, _ = session(self.root, steps, questions="Edit\n", access=access, delegated=delegated)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Invalid UTF-8", result.stderr)
            self.assertNotIn("Running edit_file", result.stderr)
            self.assertEqual(self.file.read_text(encoding="utf-8"), STOCK)

    def test_invalid_unicode_stops_before_edit(self):
        access = 'writable_dirs=["."]\nwrite_approval="never"\n'
        for content in ("\ud800", [{"type": "text", "text": "\ud800"}]):
            with self.subTest(content=content):
                result, _ = session(self.root, [dict(EDIT, text=content)], questions="Fix it\n", access=access)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Invalid UTF-8", result.stderr)
                self.assertNotIn("Running edit_file", result.stderr)
                self.assertEqual(self.file.read_text(encoding="utf-8"), STOCK)

    def test_delegated_clarification_and_read(self):
        steps = [{"text": "Read something."}, {"text": "CLARIFY"},
                 {"text": "Please read stock.py."}, READ,
                 {"text": "ANSWER: See stock.py:2."}, {"text": "ANSWER"}]
        result, requests = session(self.root, steps, questions="Inspect stock\n", delegated=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "See stock.py:2.\n")
        self.assertIn("Requesting clarification", result.stderr)
        self.assertEqual([r["model"] for r in requests], ["reason", "translator"] * 3)
        for primary, translator in zip(requests[::2], requests[1::2]):
            self.assertNotIn("tools", primary)
            self.assertEqual(len(translator["messages"]), 2)
        self.assertEqual(requests[3]["messages"][-1]["content"], "Please read stock.py.")
        self.assertIn("available > requested", requests[4]["messages"][-1]["content"])

    def test_delegated_final_request_and_follow_up(self):
        (self.root / "AGENTS.md").write_text("Keep the project guidance.")
        steps = [{"text": "Read stock.py."}, READ, {"text": "The marker is END_REQUEST."},
                 {"text": "ANSWER: Done."}, {"text": "ANSWER"}]
        result, requests = session(self.root, steps, delegated=True, questions="Read it\nNext\n",
                                   flags=("--max-rounds", "2", "--tokens-per-minute", "30000"))
        self.assertEqual(result.returncode, 0, result.stderr)
        first, translation, final, follow_up, answer = requests
        self.assertIn("max_tokens", first)
        self.assertEqual(first["stop"], ["END_REQUEST", "\nTool result for "])
        self.assertIn("Available tools:", first["messages"][0]["content"])
        for request in (translation, final, answer):
            self.assertNotIn("stop", request)
        self.assertNotIn("tools", final)
        self.assertNotIn("Available tools:", final["messages"][0]["content"])
        self.assertIn("Keep the project guidance.", final["messages"][0]["content"])
        self.assertEqual(follow_up["messages"][0], first["messages"][0])
        self.assertEqual(follow_up["stop"], first["stop"])
        self.assertEqual(follow_up["messages"][-2]["content"], "The marker is END_REQUEST.")
        self.assertNotIn("final round", str(follow_up["messages"]))

    def test_delegated_prose_batch_checks_each_call_and_returns_results_in_order(self):
        (self.root / "notes").mkdir()
        text = "Fix stock.py, create notes/check.txt with OK, and read it back."
        calls = [call("edit_file", EDIT["args"], "denied"),
                 call("write_file", {"path": "notes/check.txt", "content": "OK"}, "write"),
                 call("read_file", {"path": "notes/check.txt", "options": []}, "invalid"),
                 call("read_file", {"path": "notes/check.txt"}, "read")]
        steps = [{"text": text}, {"message": {"role": "assistant", "tool_calls": calls}},
                 {"text": "ANSWER: Only the note changed."}, {"text": "ANSWER"}]
        result, requests = session(self.root, steps, questions="Fix and check\n", delegated=True,
                                   access='writable_dirs=["notes"]\nwrite_approval="never"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Only the note changed.\n")
        self.assertEqual([r["model"] for r in requests], ["reason", "translator"] * 2)
        self.assertEqual(requests[1]["messages"][1:], [{"role": "user", "content": text}])
        history = requests[2]["messages"]
        self.assertEqual(history[2], {"role": "assistant", "content": text})
        denied, written, invalid, read = history[3:]
        self.assertTrue(all(m["name"] == "tool_result" for m in history[3:]))
        self.assertIn("Directory access denied", denied["content"])
        self.assertIn("Saved notes/check.txt", written["content"])
        self.assertIn("Unknown tool argument", invalid["content"])
        self.assertIn("1: OK", read["content"])
        self.assertEqual(self.file.read_text(), STOCK)
        self.assertEqual((self.root / "notes/check.txt").read_text(), "OK")

    def test_piped_edit_policy(self):
        access = 'writable_dirs=["."]\n'
        denied, requests = session(self.root, [EDIT, {"echo": True}], questions="Fix it\n/exit\n",
                                   access=access)
        self.assertEqual(denied.returncode, 0, denied.stderr)
        self.assertIn("Write tools unavailable", denied.stderr)
        self.assertNotIn("edit_file", [t["function"]["name"] for t in requests[0]["tools"]])
        self.assertIn("Tool unavailable", denied.stdout)
        self.assertIn("available > requested", self.file.read_text())
        result, _ = session(self.root, [EDIT, {"echo": True}], questions="Fix it\n",
                            access=access + 'write_approval="never"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Saved stock.py", result.stdout)
        self.assertIn("available >= requested", self.file.read_text())

    def test_http_example_is_a_final_answer(self):
        example = "Request: GET /health\nResponse: 200 OK"
        for delegated in (False, True):
            with self.subTest(delegated=delegated):
                reply = "ANSWER: " + example if delegated else example
                result, requests = session(self.root, [{"text": reply}], questions="Show the API exchange\n",
                                           delegated=delegated, flags=("--max-rounds", "1"))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, example + "\n")
                self.assertEqual(len(requests), 1)

    def test_answer_only_round_cannot_write(self):
        access = 'writable_dirs=["."]\nwrite_approval="never"\n'
        for delegated, step in [(False, EDIT), (True, {"text": "ANSWER: Wait.\nREQUEST: edit_file {}"}),
                                (True, {"text": "ANSWER: "})]:
            with self.subTest(delegated=delegated, step=step):
                result, requests = session(self.root, [step], questions="Fix it\n", access=access,
                                           delegated=delegated, flags=("--max-rounds", "1"))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("round limit", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(len(requests), 1)
                self.assertNotIn("tools", requests[0])
                self.assertEqual(self.file.read_text(), STOCK)

    def test_provider_context_rejection(self):
        steps = [{"text": "First"}, {"text": "Second"}, {"text": "Earlier notes"}, {"text": "Third"}]
        result, requests = session(self.root, steps, questions="One\nTwo\nThree\n", context_limit=4)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "First\nSecond\nThird\n")
        self.assertEqual(result.stderr.count("Summarizing"), 1)
        self.assertEqual(len(requests[2]["messages"]), 6)
        self.assertIn("Earlier notes", requests[-1]["messages"][1]["content"])
        self.assertEqual(requests[-1]["messages"][-1]["content"], "Three")

    def test_delegated_investigation_retry_preserves_tool_protocol(self):
        # The second turn has four messages. Only its compacted retry fits.
        steps = [{"text": "ANSWER: First"}, {"text": "ANSWER"}, {"text": "Earlier notes"},
                 {"text": "ANSWER: Second"}, {"text": "ANSWER"}]
        result, requests = session(self.root, steps, questions="One\nTwo\n",
                                   delegated=True, context_limit=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "First\nSecond\n")
        first, _, rejected, summary, retry, _ = requests
        self.assertEqual(summary["model"], "reason")
        self.assertNotIn("stop", summary)
        self.assertNotIn("tools", summary)
        self.assertIn("Available tools:", first["messages"][0]["content"])
        for request in (rejected, retry):
            self.assertEqual(request["model"], "reason")
            self.assertNotIn("tools", request)
            self.assertEqual(request["stop"], ["END_REQUEST", "\nTool result for "])
            self.assertEqual(request["messages"][0], first["messages"][0])
            self.assertEqual(request["messages"][-1]["content"], "Two")
        self.assertIn("Earlier notes", retry["messages"][1]["content"])

    def test_compaction_keeps_each_batch_with_all_its_results(self):
        earlier = [call("get_file_info", {"path": "stock.py"}, "size"),
                   call("list_directory", {}, "listing")]
        recent = [call("read_file", {"path": "stock.py"}, "read"),
                  call("read_file", {"path": "absent.py"}, "missing")]
        steps = [{"message": {"role": "assistant", "content": None, "tool_calls": batch}}
                 for batch in (earlier, recent)]
        steps.extend([{"text": "Earlier inspection."}, {"text": "Done"}])
        result, requests = session(self.root, steps, questions="Inspect stock\n", context_limit=7,
                                   flags=("--max-rounds", "3"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(requests), 5)
        rejected, summary, retry = [r["messages"] for r in requests[-3:]]
        transcript = json.loads(summary[-1]["content"].partition("Transcript:\n")[2])
        self.assertEqual(transcript, rejected[2:5])
        self.assertEqual(transcript[0]["tool_calls"], earlier)
        self.assertEqual([m["tool_call_id"] for m in transcript[1:]], ["size", "listing"])
        self.assertEqual(retry[-4:], rejected[-4:])
        self.assertEqual(retry[-4]["tool_calls"], recent)
        self.assertEqual([m["tool_call_id"] for m in retry[-3:-1]], ["read", "missing"])
        self.assertIn("available > requested", retry[-3]["content"])
        self.assertIn("Tool error", retry[-2]["content"])
        self.assertEqual(result.stderr.count("Running read_file"), 2)

    def test_retries_do_not_replay_tools(self):
        steps = [READ, {"drop": True}, {"status": 429, "retry_after": 1},
                 {"text": "Recovered", "delay": 0.1}]
        result, requests = session(self.root, steps, questions="Read stock.py\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Recovered\n")
        self.assertEqual(result.stderr.count("Retrying"), 2)
        self.assertEqual(result.stderr.count("Running read_file"), 1)
        self.assertIn("HTTP 429", result.stderr)
        self.assertEqual(requests[1:], [requests[1]] * 3)

    def test_retry_after_edit_changes_file_exactly_once(self):
        # Replaying this edit would add yet another space and still succeed.
        args = {"path": "stock.py", "old_text": "return ", "new_text": "return  "}
        for delegated in (False, True):
            with self.subTest(delegated=delegated):
                self.file.write_text(STOCK, encoding="utf-8")
                steps = [{"call": "edit_file", "args": args}, {"drop": True}, {"text": "Done"}]
                if delegated:
                    steps.insert(0, {"text": "REQUEST: edit_file " + json.dumps(args)})
                result, requests = session(self.root, steps, questions="Edit stock\n", delegated=delegated,
                                           access='writable_dirs=["."]\nwrite_approval="never"\n',
                                           flags=("--max-rounds", "2"))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr.count("Running edit_file"), 1)
                self.assertEqual(self.file.read_text(), STOCK.replace("return ", "return  "))
                self.assertEqual(requests[-2], requests[-1])
                self.assertIn("Saved stock.py", requests[-1]["messages"][-2]["content"])

    def test_bad_replies_fail_cleanly(self):
        broken = {"message": {"role": "assistant", "tool_calls": [{"type": "function"}]}}
        for steps, reason in (([broken], "Malformed tool call"), ([READ] * 3, "without progress"),
                              ([{"malformed": True}], "invalid JSON")):
            with self.subTest(reason=reason):
                result, _ = session(self.root, steps, questions="Inspect\n", flags=("--retries", "0"))
                self.assertEqual(result.returncode, 1)
                self.assertIn(reason, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(result.stdout, "")


class ReviewCliTests(GitFixture):
    def test_migration_tools_and_storage_are_isolated(self):
        for command in (("chat",), ("review", self.base, self.head)):
            result, requests = session(self.root, [{"text": "ok"}], command=command,
                                       questions="inspect\n", access='[commands.verify_port]\ndescription="Check port"\nport="ask"\nargv=["unused"]\n')
            self.assertEqual(result.returncode, 0, result.stderr)
            names = {t["function"]["name"] for t in requests[0]["tools"]}
            self.assertTrue({"save_target", "verify_port"}.isdisjoint(names))
            self.assertFalse((self.root / ".mundane-llm-tools/ports").exists())

    def test_delegated_review_can_gather_two_results_in_one_round(self):
        text = ('REQUEST: git_diff {"path":"src/file.txt"}\n'
                'REQUEST: git_read_file {"path":"src/caller.py","revision":"head"}\nEND_REQUEST')
        calls = [call("git_diff", {"path": "src/file.txt"}, "diff"),
                 call("git_read_file", {"path": "src/caller.py", "revision": "head"}, "caller")]
        steps = [{"text": text}, {"message": {"role": "assistant", "tool_calls": calls}},
                 {"text": "The caller expects old."}]
        result, requests = session(self.root, steps, command=("review", self.base, self.head),
                                   delegated=True, flags=("--max-rounds", "2"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "The caller expects old.\n")
        self.assertEqual([r["model"] for r in requests], ["reason", "translator", "reason"])
        self.assertEqual(requests[1]["messages"][1:], [{"role": "user", "content": text}])
        diff, caller, reminder = requests[-1]["messages"][-3:]
        self.assertIn("+new", diff["content"])
        self.assertIn("1: assert", caller["content"])
        self.assertIn("final round", reminder["content"])

    def test_final_round_uses_compacted_review_evidence_without_tools(self):
        notes = "Verified head:src/file.txt:1 changed. Open question: check the caller."
        report = "head:src/file.txt:1 breaks the caller's assertion."
        for delegated in (False, True):
            with self.subTest(delegated=delegated):
                steps = []
                for name, args in [("git_diff", {"path": "src/file.txt"}),
                                   ("git_read_file", {"path": "src/caller.py", "revision": "head"})]:
                    if delegated:
                        steps.append({"text": f"REQUEST: {name} {json.dumps(args)}"})
                    steps.append({"call": name, "args": args})
                steps.extend([{"text": notes}, {"text": report}])
                # Reject the seven-message final request once, forcing compaction.
                result, requests = session(self.root, steps, command=("review", self.base, self.head),
                                           delegated=delegated, flags=("--max-rounds", "3"), context_limit=6)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, report + "\n")
                self.assertEqual(len(requests), 7 if delegated else 5)
                rejected, summary, final = requests[-3:]
                for request in (rejected, summary, final):
                    self.assertEqual(request["model"], "reason")
                    self.assertNotIn("tools", request)
                    self.assertNotIn("stop", request)
                    self.assertNotIn("Available tools:", request["messages"][0]["content"])
                self.assertIn("open questions", summary["messages"][0]["content"])
                self.assertIn("+new", summary["messages"][1]["content"])
                self.assertIn("final round", final["messages"][-1]["content"])
                self.assertIn(notes, final["messages"][1]["content"])
                self.assertIn(self.head, final["messages"][2]["content"])
                self.assertIn("1: assert", final["messages"][-2]["content"])

    def test_report_and_commit_evidence(self):
        report = "head:src/file.txt:1 changed the value expected by src/caller.py:1."
        steps = [{"call": "git_diff", "args": {"path": "src/file.txt"}},
                 {"call": "git_read_file", "args": {"path": "src/file.txt", "revision": "head", "start": 1}},
                 {"call": "git_read_file", "args": {"path": "src/caller.py", "revision": "head"}},
                 {"text": report}]
        result, requests = session(self.root, steps, command=("review", self.base, self.head))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, report + "\n")
        self.assertIn("Review complete.", result.stderr)
        self.assertIn("Running git_diff 'src/file.txt'", result.stderr)
        self.assertIn("Running git_read_file 'src/caller.py'", result.stderr)
        tools = {t["function"]["name"] for t in requests[0]["tools"]}
        self.assertTrue(tools.isdisjoint({"write_file", "edit_file"}))
        self.assertIn("+new", requests[1]["messages"][-1]["content"])
        self.assertIn("1: new", requests[2]["messages"][-1]["content"])
        self.assertIn("1: assert", requests[3]["messages"][-1]["content"])
        self.assertNotIn("uncommitted", json.dumps(requests))

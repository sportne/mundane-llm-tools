"""Switch role-specific models in a running CLI chat against two local providers."""

import io
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import READ, STOCK, running_provider
from mundane.__main__ import main
from scratch import scratch_workspace
from test_cli import ROOT, session


def run_chat(config, questions):
    return subprocess.run([sys.executable, "-B", "-S", "-m", "mundane", "chat",
                           "--workspace", str(config.parent), "--config", str(config)], cwd=ROOT,
                          input=questions, text=True, capture_output=True, timeout=15)


class ModelSelectionTests(unittest.TestCase):
    def test_interactive_listing_keeps_long_ids_and_aligns_capabilities(self):
        root = self.enterContext(scratch_workspace())
        name = "provider/organization/long-model-id-with-reasoning-and-vision"
        models = [dict(id=model, context_length=8192, capabilities=["vision"]) for model in ("short", name)]
        provider = self.enterContext(running_provider([], models=models))
        config = provider.write_config(root)
        stream = io.StringIO("/models\n/exit\n")
        stream.isatty = lambda: True
        with patch("sys.stdin", stream), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            err.isatty = lambda: True
            code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        lines = err.getvalue().splitlines()
        short = next(line for line in lines if line.startswith("short "))
        details = lines[lines.index(name) + 1]
        self.assertEqual(details, " " * len("short") + short[len("short"):])
        self.assertIn("8192", details)
        self.assertLess(len(details), 80)
        piped = run_chat(config, "/models\n")
        self.assertEqual(piped.returncode, 0, piped.stderr)
        self.assertRegex(piped.stderr, name + " +8192")

    def test_advertised_context_warns_without_changing_configured_window(self):
        root = self.enterContext(scratch_workspace())
        models = [{"id": "reason", "context_length": 4096}, {"id": "large", "context_window": 65536},
                  {"id": "matched", "max_model_len": 16384}]
        questions = ("/models translator\n/context\n/models\n/model large\n/context\n"
                     "/model matched\n/context\n/model unknown\n/context\n")
        result, requests = session(root, [], questions=questions, models=models, flags=("--context-window", "16384"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests, [{"method": "GET", "path": "/v1/models"}] * 2)
        log = result.stderr.replace(",", "")
        warnings = [line for line in log.splitlines() if "Configured context" in line]
        self.assertEqual(len(warnings), 3, log)
        for warning, advertised in zip(warnings, (4096, 65536, 65536)):
            self.assertRegex(warning, f"16384.*advertised.*{advertised}")
        self.assertEqual(log.count("/ 16384 tokens"), 4)

    def test_bad_model_options_leave_both_active_ids_and_delegation_unchanged(self):
        root = self.enterContext(scratch_workspace())
        provider = self.enterContext(running_provider([{"text": "ANSWER: Done."}, {"text": "ANSWER"}]))
        config = provider.write_config(root, delegated=True)
        stream = io.StringIO("/model --on\n/model --rest\n/translator --offf\n/translator --reset extra\nHi\n")
        stream.isatty = lambda: True
        with patch("sys.stdin", stream), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(err.getvalue().count("Command failed"), 4, err.getvalue())
        self.assertEqual([r["model"] for r in provider.requests], ["reason", "translator"])

    def test_translator_pause_reports_on_load_and_resumes_only_with_tools(self):
        root = self.enterContext(scratch_workspace())
        questions = ("/tools off all\n/translator\nPlain\n/save\n/rename kept\n/clearctx\n/model next\n/load kept\n"
                     "/tools on read_file\n/tools on search_text\nWith tools\n")
        steps = [{"text": "Plain reply"}, {"text": "Notes"}, {"text": "ANSWER: Back."}, {"text": "ANSWER"}]
        result, requests = session(root, steps, questions=questions, delegated=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        before, loaded, after = result.stderr.partition("Loaded kept.")
        self.assertTrue(loaded, result.stderr)
        self.assertEqual(before.count("Translator paused"), 2, before)
        self.assertIn("Primary model: next", after)
        self.assertIn("Translator paused", after)
        self.assertEqual(after.count("Translator resumed"), 1, after)
        plain, naming, delegated, translated = requests
        self.assertNotIn("stop", plain)
        self.assertEqual(naming["model"], "reason")
        self.assertEqual(delegated["model"], "next")
        self.assertIn("END_REQUEST", delegated["stop"])
        self.assertEqual(translated["model"], "translator")
        resumed, requests = session(root, [], flags=("--resume",), delegated=True)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertIn("Primary model: reason", resumed.stderr)
        self.assertIn("Translator on: translator", resumed.stderr)
        self.assertNotIn("Translator paused", resumed.stderr)
        self.assertFalse(requests)

    def test_delegate_on_primary_endpoint_and_return_to_native_tools(self):
        root = self.enterContext(scratch_workspace())
        (root / "stock.py").write_text(STOCK, encoding="utf-8")
        steps = [READ, {"text": "Read."}, {"text": "ANSWER: Delegated."}, {"text": "ANSWER"},
                 {"text": "Native again."}]
        questions = ("/models translator\nRead stock.py\n/model next\n/translator --on\nExplain\n"
                     "/translator --off\nContinue\n")
        result, requests = session(root, steps, questions=questions)
        self.assertEqual(result.returncode, 0, result.stderr)
        listing, first, native, delegated, translated, resumed = requests
        self.assertEqual(listing, {"method": "GET", "path": "/v1/models"})
        self.assertEqual(native["messages"][-1]["role"], "tool")
        self.assertEqual([r["model"] for r in [delegated, translated, resumed]], ["next", "reason", "next"])
        self.assertNotIn("tools", delegated)
        self.assertIn("END_REQUEST", delegated["stop"])
        self.assertNotIn("tool_calls", str(delegated["messages"][1:]))
        self.assertIn("Tool result for read_file", str(delegated["messages"]))
        self.assertIn("available > requested", str(delegated["messages"]))
        self.assertEqual(translated["messages"][1:], [dict(role="user", content="ANSWER: Delegated.")])
        self.assertEqual(resumed["tools"], first["tools"])
        self.assertEqual(resumed["messages"][0], first["messages"][0])
        self.assertEqual(resumed["messages"][-2]["content"], "Delegated.")
        self.assertNotIn("stop", resumed)

    def test_mode_switches_between_turns_without_changing_the_translator(self):
        root = self.enterContext(scratch_workspace())
        questions = ("/mode\n/translator helper\n/mode translated\nExplain\n"
                     "/tools off all\n/mode\n/tools on read_file\n/mode native\nContinue\n/translator\n")
        result, requests = session(root, [{"text": "ANSWER: First."}, {"text": "ANSWER"}, {"text": "Second."}],
                                   questions=questions)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Native mode", result.stderr)
        self.assertIn("Translated mode", result.stderr)
        self.assertIn("Translator paused: helper", result.stderr)
        self.assertIn("Translator off: helper", result.stderr)
        self.assertEqual([r["model"] for r in requests], ["reason", "helper", "reason"])
        self.assertNotIn("tools", requests[0])
        self.assertTrue(requests[2]["tools"])
        self.assertEqual(requests[2]["messages"][-2]["content"], "First.")

    def test_invalid_mode_does_not_send_a_message(self):
        root = self.enterContext(scratch_workspace())
        result, requests = session(root, [], questions="/mode translated extra\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("/mode native or /mode translated", result.stderr)
        self.assertFalse(requests)

    def test_responses_rejects_delegation_before_contacting_provider(self):
        root = self.enterContext(scratch_workspace())
        provider = self.enterContext(running_provider([]))
        config = root / "config.toml"
        config.write_text(f'[model]\nname="reason"\nbase_url="{provider.url}"\napi="responses"\n', encoding="utf-8")
        result = run_chat(config, "/mode\n/mode native\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Responses API supports native mode only", result.stderr)
        for command in ("/translator --on", "/mode translated"):
            result = run_chat(config, command + "\n")
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("Chat Completions", result.stderr)
        self.assertFalse(provider.requests)

    def test_list_switch_and_reset_each_role_without_changing_config(self):
        root = self.enterContext(scratch_workspace())
        primary = self.enterContext(running_provider(
            [{"text": "ANSWER: First reply"}, {"text": "ANSWER: Second reply"}],
            models=[{"id": "primary-catalog"}]))
        translator = self.enterContext(running_provider(
            [{"text": "ANSWER"}, {"text": "ANSWER"}], models=[{"id": "translator-catalog"}]))
        config = root / "config.toml"
        # The translator is only used when the workspace offers tools.
        config.write_text('[access]\nreadable_dirs=["."]\n'
                          f'[model]\nname="original"\nbase_url="{primary.url}"\n'
                          f'[translator]\nname="helper"\nbase_url="{translator.url}"\n', encoding="utf-8")
        original = config.read_bytes()
        questions = ("/models\n/models translator\n/model\n/translator\n"
                     "/model team/reason:v2\n/translator helper-v2\nFirst\n"
                     "/model --reset\n/translator --reset\nSecond\n")
        result = run_chat(config, questions)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_bytes(), original)
        self.assertIn("primary-catalog", result.stderr)
        self.assertIn("translator-catalog", result.stderr)
        status = result.stderr.partition("team/reason:v2")[0]
        self.assertIn("original", status)
        self.assertIn("helper", status)
        for provider, names in [(primary, ["team/reason:v2", "original"]), (translator, ["helper-v2", "helper"])]:
            self.assertEqual(provider.requests[0], {"method": "GET", "path": "/v1/models"})
            self.assertEqual([r["model"] for r in provider.requests[1:]], names)
        self.assertEqual([m["content"] for m in primary.requests[-1]["messages"][1:]],
                         ["First", "First reply", "Second"])

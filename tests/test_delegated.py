import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import main
from mundane.client import Client, doctor
from mundane.config import Model
from mundane.context import compact
from mundane.delegated import translate
from mundane.tools.edits import EditFile
from test_client import call, response
from test_git import GitFixture


ENDPOINTS = """
[model]
base_url = "https://reason.invalid/v1"
name = "reason"
api_key_env = "REASON_KEY"
[translator]
base_url = "https://translate.invalid/v1"
name = "translate"
api_key_env = "TRANSLATE_KEY"
[access]
readable_dirs = ["."]
writable_dirs = ["."]
"""


def invoke(root, argv, replies, config_text=ENDPOINTS, *, interactive=False):
    config = root / "config.toml"
    config.write_text(config_text)
    out, err = io.StringIO(), io.StringIO()
    err.isatty = lambda: interactive
    with patch.dict(os.environ, REASON_KEY="private-one", TRANSLATE_KEY="private-two"):
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send:
            with redirect_stdout(out), redirect_stderr(err):
                code = main([*argv, "--workspace", str(root), "--config", str(config)])
    return code, out.getvalue(), err.getvalue(), [c.args[0] for c in send.call_args_list]


class DelegatedReview(GitFixture):
    def test_extra_options_from_translator_do_not_reach_git(self):
        request = call("git_status", {"path": "src", "options": ["--extra"]})
        replies = [response("Check the status of src"), response(calls=[request]),
                   response("ANSWER: Unable to run."), response("ANSWER")]
        with patch("sys.stdin", io.StringIO("status\n/exit\n")), patch("subprocess.run") as launch:
            code, out, err, sent = invoke(self.root, ["chat"], replies)
        self.assertEqual(code, 0, err)
        self.assertIn(b"Unknown tool argument", sent[2].data)
        launch.assert_not_called()

    def test_same_diff_and_final_report_in_both_modes(self):
        native = ENDPOINTS.partition("[translator]")[0] + '[access]\nreadable_dirs=["."]'
        command = ["review", self.base, self.head]
        report = "head:src/file.txt:1 changed the expected text."
        diff = call("git_diff", {"path": "src/file.txt"})
        code, out, err, sent = invoke(self.root, command, [
            response(calls=[diff]), response(report)], native)
        self.assertEqual(code, 0, err)
        expected = json.loads(sent[-1].data)["messages"][-1]["content"]
        code, delegated, err, sent = invoke(self.root, command, [
            response('REQUEST: git_diff {"path":"src/file.txt"}'), response(calls=[diff]),
            response("ANSWER: " + report), response("ANSWER")])
        self.assertEqual(code, 0, err)
        self.assertEqual(delegated, out)
        self.assertEqual(json.loads(sent[2].data)["messages"][-1]["content"],
                         "Tool result for git_diff:\n" + expected)

    def test_imperfect_request_and_isolated_clients(self):
        intent = "Could you read src/caller.py at head please?"
        report = "The caller expects old."
        replies = [
            response(intent),
            response(calls=[call("git_read_file", {"path": "src/caller.py", "revision": "head"})]),
            response("ANSWER: " + report),
            response("ANSWER"),
        ]
        code, out, err, requests = invoke(
            self.root, ["review", self.base, self.head, "--trace", "session.jsonl"], replies)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), report)
        self.assertEqual(len(requests), 4)
        for i, req in enumerate(requests):
            body = json.loads(req.data)
            self.assertNotIn(b"private-one", req.data)
            self.assertNotIn(b"private-two", req.data)
            if i % 2 == 0:
                self.assertEqual(req.host, "reason.invalid")
                self.assertEqual(req.get_header("Authorization"), "Bearer private-one")
                self.assertNotIn("tools", body)
                self.assertNotIn("translat", str(body["messages"]).lower())
                self.assertIn("git_read_file", body["messages"][0]["content"])
                self.assertNotIn('"role": "tool"', req.data.decode())
            else:
                self.assertEqual(req.host, "translate.invalid")
                self.assertEqual(req.get_header("Authorization"), "Bearer private-two")
                self.assertEqual(len(body["messages"]), 2)
                names = [s["function"]["name"] for s in body["tools"]]
                self.assertIn("git_read_file", names)
                self.assertNotIn("edit_file", names)
                self.assertNotIn("base guidance", str(body))
        self.assertEqual(json.loads(requests[1].data)["messages"][-1]["content"], intent)
        self.assertIn("assert read_text", json.loads(requests[2].data)["messages"][-1]["content"])
        trace = (self.root / "session.jsonl").read_text()
        self.assertNotIn("private-one", trace)
        self.assertNotIn("private-two", trace)
        self.assertIn('"role": "translator"', trace)
        self.assertIn('"role": "reasoning"', trace)


class DelegationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "a.txt"
        self.file.write_text("before")
        self.change = call("edit_file", {"path": "a.txt", "old_text": "before", "new_text": "after"})

    def test_clarify_within_round_budget(self):
        replies = [response("Please edit something."), response("CLARIFY"),
                   response('REQUEST: edit_file {"path":"a.txt"}')]
        with patch("builtins.input", return_value="fix"), patch.object(EditFile, "execute") as edit:
            with patch("sys.stdin.isatty", return_value=False):
                code, out, err, requests = invoke(self.root, ["chat", "--max-rounds", "2"], replies)
        self.assertEqual(code, 1)
        self.assertIn("round limit", err)
        self.assertIn("unambiguous", str(requests[2].data))
        self.assertEqual(len(requests), 3)
        edit.assert_not_called()

    def test_turns_keep_primary_history_and_reset_translator(self):
        replies = [response("ANSWER: First reply."), response("ANSWER"),
                   response("Please read a.txt."), response(calls=[call("read_file", {"path": "a.txt"})]),
                   response("ANSWER: Here is the original answer."),
                   response("ANSWER: Third reply."), response("ANSWER")]
        with patch("builtins.input", side_effect=["First question", "Second question", "Third", "/exit"]):
            code, out, err, sent = invoke(self.root, ["chat", "--max-rounds", "2",
                                                      "--trace", "turns.jsonl"], replies)
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "First reply.\nHere is the original answer.\nThird reply.\n")
        messages = [json.loads(req.data)["messages"] for req in sent]
        self.assertEqual([msg["content"] for msg in messages[4][1:5]],
                         ["First question", "First reply.", "Second question", "Please read a.txt."])
        self.assertIn("1: before", messages[4][-2]["content"])
        self.assertIn("final round", messages[4][-1]["content"])
        self.assertNotIn("translat", str(messages[4]).lower())
        self.assertNotIn("Available tools:", messages[4][0]["content"])
        self.assertEqual(messages[5][0], messages[0][0])
        self.assertNotIn("final round", str(messages[5]))
        self.assertEqual(messages[5][-2]["content"], "Here is the original answer.")
        events = [json.loads(row) for row in (self.root / "turns.jsonl").read_text().splitlines()]
        self.assertEqual([(e["turn"], e["round"]) for e in events if e["event"] == "request"],
                         [(1, 1), (1, 1), (2, 1), (2, 1), (2, 2), (3, 1), (3, 1)])
        for i, intent in [(1, "ANSWER: First reply."), (3, "Please read a.txt."),
                          (6, "ANSWER: Third reply.")]:
            self.assertEqual(messages[i][1:], [{"role": "user", "content": intent}])

    def test_approval_is_still_required(self):
        self.enterContext(patch("mundane.terminal.discard_pending_input"))
        self.enterContext(patch("sys.stdin.isatty", return_value=True))
        proposal = 'REQUEST: edit_file {"path":"a.txt","old_text":"before","new_text":"after"}'
        for approval, expected in [("no", "before"), ("yes", "after")]:
            replies = [response(proposal), response(calls=[self.change]),
                       response("ANSWER: Done"), response("ANSWER")]
            with patch("builtins.input", side_effect=["fix", approval, "/exit"]):
                code, out, err, requests = invoke(self.root, ["chat"], replies, interactive=True)
            self.assertEqual(code, 0, err)
            self.assertIn("Type yes", err)
            self.assertEqual(self.file.read_text(), expected)
            self.assertIn(b"declined" if approval == "no" else b"Saved", requests[2].data)

    def test_piped_write_policy_in_both_modes(self):
        proposal = 'REQUEST: edit_file {"path":"a.txt","old_text":"before","new_text":"after"}'
        for delegated in (False, True):
            for mode in ("always", "never", "disabled"):
                self.file.write_text("before")
                config = ENDPOINTS
                replies = [response(calls=[self.change]), response("Done")]
                if delegated:
                    replies = [response(proposal), response(calls=[self.change]),
                               response("ANSWER: Done"), response("ANSWER")]
                else:
                    config = (ENDPOINTS.partition("[translator]")[0]
                              + '[access]\nreadable_dirs=["."]\nwritable_dirs=["."]\n')
                config += f'write_approval="{mode}"\n'
                with self.subTest(delegated=delegated, mode=mode), \
                        patch("sys.stdin", io.StringIO("fix\n/exit\n")):
                    code, out, err, sent = invoke(self.root, ["chat"], replies, config)
                    self.assertEqual(code, 0, err)
                    self.assertNotIn("Type yes", err)
                    allowed = mode == "never"
                    request = sent[1] if delegated else sent[0]
                    result = sent[2] if delegated else sent[1]
                    schemas = json.loads(request.data)["tools"]
                    names = [s["function"]["name"] for s in schemas]
                    self.assertEqual("edit_file" in names, allowed)
                    self.assertEqual("write_file" in names, allowed)
                    self.assertEqual(self.file.read_text(), "after" if allowed else "before")
                    self.assertIn(b"Saved" if allowed else b"Tool unavailable", result.data)

    def test_simulated_results_are_discarded(self):
        mixed = 'REQUEST: read_file {"path":"a.txt"}\nTool result for read_file: invented data'
        replies = [response(mixed), response("ANSWER: Need more information."), response("ANSWER")]
        with patch("builtins.input", side_effect=["check", "/exit"]):
            code, out, err, requests = invoke(self.root, ["chat"], replies)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "Need more information.")
        self.assertIn("stop", json.loads(requests[0].data))
        self.assertNotIn(b"invented data", requests[1].data)
        self.assertNotIn("Running read_file", err)

    def test_automatic_edit_requires_one_exact_request(self):
        config = ENDPOINTS + 'write_approval="never"\n'
        args = '{"path":"a.txt","old_text":"before","new_text":"after"}'
        for intent in ("In a.txt replace after with before.",
                       'REQUEST: edit_file {"path":"a.txt","old_text":"after","new_text":"before"}',
                       "REQUEST: edit_file " + args[:-1],
                       "REQUEST: edit_file " + args + " then do something else",
                       'REQUEST: edit_file {"old_text":"after",' + args[1:],
                       "REQUEST: write_file " + args):
            replies = [response(intent), response(calls=[self.change]),
                       response("ANSWER: Stopped"), response("ANSWER")]
            with self.subTest(intent=intent), patch("sys.stdin", io.StringIO("edit\n/exit\n")):
                code, out, err, sent = invoke(self.root, ["chat"], replies, config)
                self.assertEqual(code, 0, err)
                self.assertIn(b"Tool error", sent[2].data)
                self.assertNotIn("Running edit_file", err)
                self.assertEqual(self.file.read_text(), "before")

    def test_automatic_write_can_copy_protocol_labels_as_data(self):
        config = ENDPOINTS + 'write_approval="never"\n'
        args = {"path": "new.txt", "content": "Answer: 42\nRequest: test"}
        proposal = "REQUEST: write_file " + json.dumps(args) + "\nEND_REQUEST"
        replies = [response(proposal), response(calls=[call("write_file", dict(args, overwrite=False))]),
                   response("ANSWER: Done"), response("ANSWER")]
        with patch("sys.stdin", io.StringIO("write\n/exit\n")):
            code, out, err, sent = invoke(self.root, ["chat"], replies, config)
        self.assertEqual(code, 0, err)
        self.assertEqual((self.root / "new.txt").read_text(), args["content"])

    def test_interactive_edit_still_accepts_prose(self):
        self.enterContext(patch("mundane.terminal.discard_pending_input"))
        replies = [response("In a.txt replace before with after."), response(calls=[self.change]),
                   response("ANSWER: Done"), response("ANSWER")]
        with patch("sys.stdin.isatty", return_value=True), \
                patch("builtins.input", side_effect=["edit", "yes", "/exit"]):
            code, out, err, sent = invoke(self.root, ["chat"], replies, interactive=True)
        self.assertEqual(code, 0, err)
        self.assertIn("Type yes", err)
        self.assertEqual(self.file.read_text(), "after")

    def test_empty_decision_after_tool_does_not_repeat_action(self):
        replies = [response("Read a.txt"), response(calls=[call("read_file", {"path": "a.txt"})]),
                   response(""), response("ANSWER: before")]
        with patch("builtins.input", side_effect=["check", "/exit"]):
            code, out, err, requests = invoke(self.root, ["chat", "--max-rounds", "3"], replies)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "before")
        self.assertEqual(err.count("Running read_file"), 1)
        self.assertEqual(len(requests), 4)
        self.assertIn(b"unambiguous", requests[-1].data)
        self.assertIn(b"1: before", requests[-1].data)

    def test_translator_may_not_reinterpret_explicit_intent(self):
        self.enterContext(patch("sys.stdin.isatty", return_value=True))
        intent = 'REQUEST: edit_file {"path":"a.txt","old_text":"after","new_text":"before"}'
        replies = [response(intent), response(calls=[self.change]),
                   response("ANSWER: I cannot make this edit."), response("ANSWER")]
        with patch("builtins.input", side_effect=["fix", "/exit"]):
            code, out, err, requests = invoke(self.root, ["chat"], replies, interactive=True)
        self.assertEqual(code, 0, err)
        self.assertIn(b"Arguments were inconsistent", requests[-2].data)
        self.assertNotIn("Type yes", err)

    def test_translator_cannot_turn_a_request_into_a_final_report(self):
        client = Client(Model("http://localhost", "two"))
        with patch.object(client, "complete", return_value={"content": "ANSWER"}):
            decision, _ = translate(client, {"content": "Inspecting.\nREQUEST: git_diff {}"}, [])
        self.assertEqual(decision, "clarify")

    def test_http_example_and_ambiguous_requests_are_distinct(self):
        client = Client(Model("http://localhost", "two"))
        tools = [EditFile().schema()]
        example = "Request: GET /health\nResponse: 200 OK"
        with patch.object(client, "complete", return_value={"content": "ANSWER"}) as send:
            self.assertEqual(translate(client, {"content": "ANSWER: " + example}, tools), ("answer", example))
            for text in ("ANSWER: Done\nREQUEST: edit_file", "REQUEST: inspect first\nREQUEST: edit_file {}"):
                decision, _ = translate(client, {"content": text}, tools)
                self.assertEqual(decision, "clarify")
            send.assert_called_once()

    def test_doctor(self):
        model = Model("http://localhost", "one", translator=Model("http://localhost", "two"))
        client = Client(model)
        with patch.object(client, "complete", return_value={"content": "Please probe with 42"}):
            with patch.object(client.translator, "complete",
                              return_value={"tool_calls": [call("probe", {"number": 42})]}):
                self.assertIn("Delegated", doctor(client))
            with patch.object(client.translator, "complete", return_value={"content": "ANSWER"}):
                with self.assertRaises(RuntimeError):
                    doctor(client)
            bad = call("probe", {"number": 42}, id="")
            with patch.object(client.translator, "complete", return_value={"tool_calls": [bad]}):
                with self.assertRaisesRegex(RuntimeError, "probe"):
                    doctor(client)

    def test_compaction_preserves_text_result_and_task(self):
        client = Client(Model("http://localhost", "first"))
        messages = [{"role": "system", "content": "rules"},
                    {"role": "user", "content": "task"},
                    {"role": "assistant", "content": "request 1"},
                    {"role": "user", "name": "tool_result", "content": "one"},
                    {"role": "assistant", "content": "request 2"},
                    {"role": "user", "name": "tool_result", "content": "two"}]
        with patch.object(client, "complete", return_value={"content": "summary"}):
            compact(client, messages, [], 2000)
        self.assertEqual([m["content"] for m in messages[-3:]], ["task", "request 2", "two"])

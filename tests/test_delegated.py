"""Exercise the boundary between the primary model and its translator.

Script both endpoints and inspect their individual requests. Verify that
the primary retains history, the translator sees one decision and the
usual tool and permission checks apply to the calls it returns.
"""

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from mundane.__main__ import main
from mundane.client import Client, doctor
from mundane.config import Model
from mundane.context import compact
from mundane.delegated import translate
from mundane.prompts import CHAT, DELEGATED, REVIEW, TRANSLATE
from mundane.tools.edits import EditFile
from scratch import scratch_workspace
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
    def test_local_stops_cut_simulated_output_before_translation(self):
        config = ENDPOINTS.replace('[model]', '[model]\nlocal_stop_models=["reason"]')
        request = 'REQUEST: git_diff {"path":"src/file.txt"}'
        report = "head:src/file.txt:1 changed."
        code, out, err, sent = invoke(self.root, ["review", self.base, self.head], [
            response(request + '\nEND_REQUEST\nREQUEST: unexpected {}'),
            response(calls=[call("git_diff", {"path":"src/file.txt"})]),
            response("ANSWER: " + report + "\nTool result for git_diff: invented\nEND_REQUEST"),
            response("ANSWER")], config)
        self.assertEqual(code, 0, err)
        self.assertIn(report, out)
        self.assertNotIn("invented", out)
        self.assertEqual(len(sent), 4)
        for req in sent:
            self.assertNotIn("stop", json.loads(req.data))
            self.assertNotIn(b"unexpected", req.data)
            self.assertNotIn(b"invented", req.data)
        self.assertEqual(json.loads(sent[1].data)["messages"][-1]["content"].strip(), request)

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
                system = body["messages"][0]["content"]
                self.assertTrue(system.startswith(DELEGATED))
                self.assertTrue(system.endswith(REVIEW))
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
        self.root = self.enterContext(scratch_workspace())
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
        self.assertTrue(messages[0][0]["content"].startswith(DELEGATED))
        self.assertIn(CHAT, messages[0][0]["content"])
        self.assertEqual(messages[1][0]["content"], TRANSLATE)
        self.assertNotIn(DELEGATED, messages[4][0]["content"])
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
            with patch("builtins.input", side_effect=["fix", approval, "/exit", "discard"]):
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

    def test_translator_can_request_clarification_for_simulated_results(self):
        mixed = 'REQUEST: read_file {"path":"a.txt"}\nTool result for read_file: invented data'
        replies = [response(mixed), response("CLARIFY"),
                   response("ANSWER: Need more information."), response("ANSWER")]
        with patch("builtins.input", side_effect=["check", "/exit"]):
            code, out, err, requests = invoke(self.root, ["chat"], replies)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "Need more information.")
        self.assertIn("stop", json.loads(requests[0].data))
        self.assertEqual(json.loads(requests[1].data)["messages"][-1]["content"], mixed)
        self.assertNotIn(b"invented data", requests[2].data)
        self.assertNotIn("Running read_file", err)

    def test_automatic_edit_uses_translated_arguments(self):
        config = ENDPOINTS + 'write_approval="never"\n'
        # Even an explicit primary request is input to the translator, not a second schema.
        text = 'REQUEST: edit_file {"path":"a.txt","old_text":"before","new_text":"AFTER"}'
        replies = [response(text), response(calls=[self.change]),
                   response("ANSWER: Done"), response("ANSWER")]
        with patch("sys.stdin", io.StringIO("edit\n/exit\n")):
            code, out, err, sent = invoke(self.root, ["chat"], replies, config)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.file.read_text(), "after")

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
                patch("builtins.input", side_effect=["edit", "yes", "/exit", "discard"]):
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

    def test_explicit_request_mislabeled_answer_needs_clarification(self):
        client = Client(Model("http://localhost", "two"))
        schemas = [{"function": {"name": "read_file"}}]
        with patch.object(client, "complete", return_value={"content": "ANSWER"}):
            message = {"content": 'REQUEST: read_file {"path": "release.txt"}'}
            self.assertEqual(translate(client, message, schemas)[0], "clarify")
            preamble = {"content": "I will inspect the file.\n  " + message["content"]}
            self.assertEqual(translate(client, preamble, schemas)[0], "clarify")
            self.assertEqual(translate(client, {"content": "ANSWER: " + preamble["content"]}, schemas),
                             ("answer", preamble["content"]))
            for split in ('REQUEST:\nread_file {"path":"a.txt"}', 'Try this.\nREQUEST: missing {\n "file":"a"}'):
                self.assertEqual(translate(client, {"content": split}, schemas)[0], "clarify")
            for example in ("Request: GET /health", "Request: GET {base}/health"):
                self.assertEqual(translate(client, {"content": example}, schemas), ("answer", example))

    def test_final_round_rejects_malformed_requests_even_for_unavailable_tools(self):
        text = "REQUEST: spawn_agent {name:'Sam', task:'review'}"
        for config in (ENDPOINTS, ENDPOINTS.partition("[translator]")[0]):
            with patch("sys.stdin", io.StringIO("Review\n")):
                code, out, err, sent = invoke(self.root, ["chat", "--max-rounds", "1"], [response(text)], config)
            self.assertEqual(code, 1, err)
            self.assertIn("round limit", err)
            self.assertEqual(out, "")
            self.assertEqual(len(sent), 1)
            self.assertNotIn("tools", json.loads(sent[0].data))

    def test_translator_identifies_an_answer_containing_request_examples(self):
        client = Client(Model("http://localhost", "two"))
        example = 'Examples:\nREQUEST: edit_file {}\nREQUEST: read_file {}'
        text = "ANSWER: " + example
        with patch.object(client, "complete", return_value={"content": "ANSWER"}) as send:
            self.assertEqual(translate(client, {"content": text}, []), ("answer", example))
        self.assertEqual(send.call_args.args[0][-1]["content"], text)
        with patch.object(client, "complete", return_value={"tool_calls": [self.change]}):
            self.assertEqual(translate(client, {"content": text}, [])[0], "clarify")

    def test_project_commands_allow_blank_lines_but_reject_indented_examples(self):
        client = Client(Model("http://localhost", "two"))
        names = ("run-tests", "lint")
        reply = {"tool_calls": [call(name, {}, name) for name in names]}
        with patch.object(client, "complete", return_value=reply):
            for indent, expected in (("", "calls"), ("   ", "calls"), ("    ", "clarify"), ("\t", "clarify")):
                for index in (0, 1):
                    with self.subTest(indent=indent, index=index):
                        lines = ["REQUEST: run-tests {}", "REQUEST: lint {}"]
                        lines[index] = indent + lines[index]
                        text = "\n" + "\n \t\n".join(lines) + "\n\nEND_REQUEST\n"
                        result = translate(client, {"content": text}, [], commands=names)
                        self.assertEqual(result[0], expected)

    def test_conflicting_translator_replies_request_clarification(self):
        client = Client(Model("http://localhost", "two"))
        for label in ("ANSWER", "CLARIFY"):
            reply = {"content": label, "tool_calls": [self.change, self.change]}
            with patch.object(client, "complete", return_value=reply):
                decision, _ = translate(client, {"content": "Please edit a.txt."}, [])
            self.assertEqual(decision, "clarify")

    def test_doctor(self):
        model = Model("http://localhost", "one", translator=Model("http://localhost", "two"))
        client = Client(model)
        with patch.object(client, "complete", return_value={"content": "Please probe with forty-two"}):
            with patch.object(client.translator, "complete",
                              return_value={"tool_calls": [call("probe", {"number": 42})]}):
                self.assertIn("Delegated", doctor(client))
            with patch.object(client.translator, "complete", return_value={"content": "ANSWER"}):
                with self.assertRaises(RuntimeError):
                    doctor(client)
            bad = call("probe", {"number": 42}, id="")
            good = call("probe", {"number": 42})
            for calls in ([bad], [good, good], [call("probe", {"number": 41})],
                          [call("other", {"number": 42})], [call("probe", {"number": 42.0})],
                          [call("probe", {"number": 42, "extra": 1})]):
                with patch.object(client.translator, "complete", return_value={"tool_calls": calls}):
                    with self.assertRaisesRegex(RuntimeError, "probe"):
                        doctor(client)

    def test_compaction_preserves_latest_text_batch_and_task(self):
        client = Client(Model("http://localhost", "first"))
        messages = [{"role": "system", "content": "rules"},
                    {"role": "user", "content": "task"},
                    {"role": "assistant", "content": "request 1"},
                    {"role": "user", "name": "tool_result", "content": "one"},
                    {"role": "assistant", "content": "request 2"},
                    {"role": "user", "name": "tool_result", "content": "two"},
                    {"role": "user", "name": "tool_result", "content": "three"}]
        with patch.object(client, "complete", return_value={"content": "summary"}):
            compact(client, messages, [], 2000)
        self.assertEqual([m["content"] for m in messages[-4:]], ["task", "request 2", "two", "three"])

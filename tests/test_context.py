"""Check what survives when a conversation must be shortened.

Constrain the local budget or simulate a provider rejecting the request.
Inspect the summary inputs, preserved task and retry count to catch lost
review evidence and avoid replacing history with an unusable summary.
"""

import io
import json
import unittest
from collections import deque
from unittest.mock import patch
from urllib.error import HTTPError

from mundane.client import Client, ContextTooLarge
from mundane.config import Model
from mundane.context import compact, history_budget, next_message, take_batch
from mundane.delegated import STOP
from mundane.diagnostics import Diagnostics
from mundane.snapshots import text_history
from mundane.tokens import estimate
from fake_provider import running_provider
from test_client import call, response


def history():
    return [{"role": "system", "content": "Rules"},
            {"role": "user", "content": "Earlier request"},
            {"role": "assistant", "content": "Earlier answer " * 300},
            {"role": "user", "content": "Current question"}]


def rejection():
    return HTTPError("https://example.invalid", 400, "bad", {},
                     io.BytesIO(b'{"error":{"code":"context_length_exceeded"}}'))


class ContextTests(unittest.TestCase):
    def test_failed_compaction_reports_trigger_without_mutating_history(self):
        trace = io.StringIO()
        client = Client(Model("http://localhost", "model", context_window=1200), Diagnostics(trace=trace))
        messages = [dict(role="system", content="Rules"), dict(role="user", content="private " * 500)]
        original = messages.copy()
        with self.assertRaises(ContextTooLarge):
            next_message(client, messages, [])
        self.assertEqual(messages, original)
        entry = json.loads(trace.getvalue())
        self.assertEqual((entry["name"], entry["status"]), ("budget", "failed"))
        self.assertIsNone(entry["after"])
        self.assertGreater(entry["parts"]["user"], entry["budget"])
        self.assertNotIn("private", trace.getvalue())

    def test_narrow_read_fixture_retains_changed_evidence(self):
        from context_replay import workload
        broad, focused = workload(75), workload(5)
        self.assertGreater(broad["summaries"], focused["summaries"])
        self.assertGreater(broad["repeated_after_removal"], 0)
        self.assertTrue(focused["edited_value_verified"])

    def test_trace_distinguishes_provider_rejection_summary_and_retry(self):
        trace = io.StringIO()
        client = Client(Model("http://localhost", "model"), Diagnostics(trace=trace))
        messages = history()
        with (patch.object(client.opener, "open", side_effect=[rejection(), response("notes"), response("done")]),
              patch("mundane.client.waiting") as wait):
            next_message(client, messages, [])
        self.assertEqual([call.args[0] for call in wait.call_args_list],
                         ["Waiting for model", "Summarizing earlier exchanges", "Waiting for model"])
        rows = list(map(json.loads, trace.getvalue().splitlines()))
        self.assertEqual([r["phase"] for r in rows if r["event"] == "response"], ["summary", "chat"])
        event, = [r for r in rows if r["event"] == "compaction"]
        self.assertEqual((event["name"], event["status"]), ("rejection", "applied"))
        self.assertEqual(event["budget"], history_budget(client.model))
        self.assertEqual(event["after"], estimate(messages, []))
        self.assertGreater(event["before"], event["after"])
        self.assertIn("seconds", event)

    def test_buffer_triggers_early_and_keeps_previous_user_instructions(self):
        messages = history()
        messages[1:3] = [
            {"role": "user", "content": "Inspect only stock.py"},
            {"role": "assistant", "content": "OK"},
            {"role": "user", "content": "No changes"},
            {"role": "assistant", "content": "Read stock.py"},
            {"role": "user", "name": "tool_result", "content": "Tool result for read_file:\n" + "x" * 9000},
            {"role": "assistant", "content": "Inspected"},
        ]
        with running_provider([{"text": "Notes"}, {"text": "Done"}]) as server:
            model = Model(server.url, "m", context_window=3680, max_output_tokens=256)
            self.assertEqual(history_budget(model), 3128)
            self.assertGreater(estimate(messages, []), history_budget(model))
            self.assertLess(estimate(messages, []), model.context_window)
            next_message(Client(model), messages, [])
            summary, reply = server.requests
            self.assertEqual(summary["max_tokens"], 256)
            self.assertEqual(reply["max_tokens"], 256)
            self.assertIn("## Goal and constraints", summary["messages"][0]["content"])
            self.assertEqual([m["content"] for m in reply["messages"] if m["role"] == "user"],
                             ["Inspect only stock.py", "No changes", "Current question"])
            self.assertIn("x" * 9000, summary["messages"][-1]["content"])

    def test_buffer_and_output_limit_are_independent(self):
        with running_provider([{"text": "Answer"}, {"text": "Decision"}, {"text": "Short"}]) as server:
            translator = Model(server.url, "translator", max_output_tokens=80)
            model = Model(server.url, "primary", context_window=1800, translator=translator,
                          compaction_buffer_percent=5, max_output_tokens=1024)
            client = Client(model)
            messages = history()
            available = model.context_window - estimate(messages, [], stop=STOP)
            self.assertEqual(history_budget(model), 1710)
            next_message(client, messages, [])
            client.translator.complete(messages[-1:], [])
            client.complete(messages[-1:], [], max_tokens=64)
            self.assertEqual([r["max_tokens"] for r in server.requests], [available, 80, 64])

    def test_context_retry_keeps_rejected_output_limit(self):
        for final in (False, True):
            with self.subTest(final=final), running_provider(
                [{"status": 413}, {"text": "Notes"}, {"text": "Done"}]
            ) as server:
                client = Client(Model(server.url, "m", context_window=4096, max_output_tokens=4096))
                next_message(client, history(), [], final=final)
                original, _, retry = server.requests
                self.assertEqual(estimate(original["messages"], []) + original["max_tokens"], 4096)
                self.assertEqual(retry["max_tokens"], original["max_tokens"])
                self.assertLess(estimate(retry["messages"], []) + retry["max_tokens"], 4000)

    def test_small_output_cap_fits_beside_pinned_messages(self):
        messages = history()
        label = {"role": "assistant", "content": "Earlier conversation summary:\n"}
        budget = estimate([messages[0], label, messages[-1]], []) + 112
        with running_provider([{"text": "Notes"}]) as server:
            client = Client(Model(server.url, "m", max_output_tokens=96))
            compact(client, messages, [], budget)
            self.assertEqual(server.requests[0]["max_tokens"], 96)
            self.assertLessEqual(estimate(messages, []), budget)

    def test_repeated_results_are_self_contained_in_each_batch(self):
        messages = history()[:2]
        for i, marker in enumerate("ABA"):
            messages.extend([
                {"role": "assistant", "content": f'REQUEST: read_file {{"path":"{i}.py"}}'},
                {"role": "user", "name": "tool_result",
                 "content": "Tool result for read_file:\n" + marker * 1900},
            ])
        messages.append({"role": "assistant", "content": "Checked."})
        with running_provider([{"text": "Notes"}] * 5) as server:
            client = Client(Model(server.url, "m", context_window=1600, max_output_tokens=256))
            compact(client, messages, [], history_budget(client.model), manual=True)
            self.assertGreater(len(server.requests), 1)
            last = server.requests[-1]["messages"][-1]["content"]
            self.assertIn("A" * 1900, last)
            self.assertNotIn("Same output as", last)

    def test_summary_keeps_complete_distinct_results_in_chat_and_review(self):
        for review in (False, True):
            with self.subTest(review=review), running_provider([{"text": "Notes"}]) as server:
                client = Client(Model(server.url, "m"))
                output = "head:a.py\n" + "a" * 4000 + "important line" + "b" * 4000 + "\nend"
                messages = history()[:2]
                changed = output.replace("important line", "revised finding")
                for name in ("first", "repeat", "changed", "latest"):
                    request = call("read_file", {"path": "a.py"}, name)
                    messages.extend([{"role": "assistant", "tool_calls": [request]},
                                     {"role": "tool", "tool_call_id": name,
                                      "content": changed if name == "changed" else output}])
                original = messages.copy()
                compact(client, messages, [], 8000, review=review)
                prompt = server.requests[0]["messages"][-1]["content"]
                transcript = json.loads(prompt.partition("Transcript:\n")[2])
                first, repeat = transcript[1], transcript[3]
                self.assertEqual(first["content"], output)
                self.assertEqual(transcript[5]["content"], changed)
                self.assertIn(f"Same output as result {first['result_id']}", repeat["content"])
                self.assertEqual(repeat["tool_call_id"], "repeat")
                self.assertEqual(messages[-1]["content"], output)
                for result in original[3::2]:
                    self.assertEqual(result["content"], changed if result["tool_call_id"] == "changed" else output)
                    self.assertNotIn("result_id", result)

    def test_review_notes_carry_findings_and_open_questions_across_batches(self):
        client = Client(Model("http://localhost", "m", context_window=1400))
        messages = history()
        notes = "Confirmed head:a.py:7 fails on empty input. Open question: does b.py call it?"
        with patch.object(client, "complete", return_value={"content": notes}) as send:
            compact(client, messages, [], 1000, review=True)
        self.assertGreater(send.call_count, 1)
        for request in send.call_args_list[1:]:
            batch, tools = request.args
            self.assertFalse(tools)
            self.assertIn("verified regression", batch[0]["content"])
            self.assertIn("## Verified findings", batch[0]["content"])
            self.assertIn("open questions", batch[0]["content"])
            self.assertIn(notes, batch[1]["content"])
        self.assertIn(notes, messages[1]["content"])
        self.assertEqual(messages[-1]["content"], "Current question")

    def test_final_summary_budget_includes_label_and_tools(self):
        client = Client(Model("http://localhost", "m", context_window=1200))
        messages = history()
        messages[-1]["content"] *= 95
        tools = [{"name": "demo", "description": "test" * 30}]
        label = {"role": "assistant", "content": "Earlier conversation summary:\n"}
        budget = estimate([messages[0], messages[1], label, messages[-1]], tools) + 150
        with patch.object(client, "complete", return_value={"content": "short notes"}) as send:
            compact(client, messages, tools, budget)
        self.assertGreater(send.call_count, 1)
        self.assertGreater(send.call_args_list[0].kwargs["max_tokens"], 150)
        self.assertEqual(send.call_args.kwargs["max_tokens"], 150)
        self.assertLessEqual(estimate(messages, tools), budget)

    def test_unexpectedly_large_summary_preserves_history(self):
        client = Client(Model("http://localhost", "m"))
        messages = history()
        messages[2]["content"] = "brief"
        original = list(messages)
        with patch.object(client, "complete", return_value={"content": "x" * 3000}):
            with self.assertRaisesRegex(ContextTooLarge, "Summary and task"):
                compact(client, messages, [], 800)
        self.assertEqual(messages, original)

    def test_multiturn_bounded(self):
        messages = history()
        original = messages[2]
        client = Client(Model("http://localhost", "m", context_window=1200))
        with patch.object(client.opener, "open", side_effect=lambda *a, **kw: response("notes")) as send:
            next_message(client, messages, [])
        self.assertGreater(send.call_count, 2)
        fragments = []
        for request in send.call_args_list[:-1]:
            body = json.loads(request.args[0].data)
            self.assertNotIn("tools", body)
            self.assertLessEqual(estimate(body["messages"], []) + body["max_tokens"], 1200)
            prompt = body["messages"][-1]["content"]
            self.assertIn("Current question", prompt)
            for part in json.loads(prompt.partition("Transcript:\n")[2]):
                if "fragment" in part:
                    fragments.append(part["fragment"])
        self.assertEqual(json.loads("".join(fragments)), original)
        self.assertEqual(messages[1]["content"], "Earlier request")
        self.assertIn("notes", messages[2]["content"])
        self.assertEqual(messages[-1]["content"], "Current question")

    def test_large_windows_preserve_recent_turns_and_scale_summary_allowance(self):
        previous_limit = 2048
        for window in (250_000, 500_000, 1_000_000):
            steps = [{"text": "Older notes"}, {"text": "Done"}]
            with self.subTest(window=window), running_provider(steps) as server:
                model = Model(server.url, "primary", context_window=window)
                messages = [{"role": "system", "content": "Rules"}]
                for i, size in enumerate((window, window, window // 2, window // 2)):
                    messages.extend([{"role": "user", "content": f"Question {i}"},
                                     {"role": "assistant", "content": "x" * size}])
                messages.append({"role": "user", "content": "Continue the review"})
                recent = messages[-5:]
                self.assertGreater(estimate(messages, []), history_budget(model))
                next_message(Client(model), messages, [], review=True)
                summary, retry = server.requests
                self.assertGreater(summary["max_tokens"], previous_limit)
                previous_limit = summary["max_tokens"]
                self.assertLessEqual(estimate(summary["messages"], []) + previous_limit, window)
                self.assertIn("Continue the review", summary["messages"][-1]["content"])
                self.assertEqual(retry["messages"][2:], recent)
                self.assertLessEqual(estimate(messages, []), history_budget(model))

    def test_summary_retry_reduces_combined_input_and_output(self):
        client = Client(Model("http://localhost", "m", context_window=1200))
        attempts = []

        def complete(messages, tools, *, max_tokens):
            total = estimate(messages, tools) + max_tokens
            attempts.append((total, max_tokens))
            if total > 1150:
                raise ContextTooLarge("Combined request too large")
            return {"content": "Short notes"}

        with patch.object(client, "complete", side_effect=complete):
            compact(client, history(), [], history_budget(client.model))
        self.assertGreater(attempts[0][0], 1150)
        self.assertLessEqual(attempts[1][0], 1150)
        self.assertLessEqual(attempts[1][1], attempts[0][1])
        self.assertTrue(all(limit <= attempts[0][1] for _, limit in attempts[1:]))

    def test_split_delegated_results_keep_distinct_sources(self):
        paths = ["first.py", "second.py"]
        lines = [f'REQUEST: read_file {{"path":"{path}"}}' for path in paths]
        for decision in ("\n".join(lines), "Read both files."):
            with self.subTest(decision=decision):
                group = [{"role": "assistant", "content": decision}]
                for marker in ("A", "B"):
                    group.append({"role": "user", "name": "tool_result",
                                  "content": "Tool result for read_file:\n" + marker * 3000})
                pending = deque([group])
                sources = {}
                while pending:
                    for part in json.loads(take_batch(pending, 1200)):
                        if "fragment" not in part:
                            continue
                        for i, marker in enumerate(("A", "B")):
                            if marker * 20 in part["fragment"]:
                                sources.setdefault(i, set()).add(part["source"])
                for i, path in enumerate(paths):
                    source, = sources[i]
                    self.assertIn(f"{i + 1}/2", source)
                    if decision.startswith("REQUEST:"):
                        self.assertIn(path, source)
                        self.assertNotIn(paths[1 - i], source)

    def test_tool_metadata_stays_out_of_summary_requests_even_when_split(self):
        client = Client(Model("http://localhost", "m", context_window=1800))
        for manual, size in ((True, 1), (False, 9000)):
            request = call("read_file", {"path": "example.py" + "x" * size})
            request["extra_content"] = {"private": "PROVIDER_ONLY"}
            request["function"]["private"] = "FUNCTION_ONLY"
            original = {"role": "assistant", "content": None, "tool_calls": [request]}
            messages = history()
            messages[2:3] = [original, {"role": "tool", "tool_call_id": "one", "content": "result"}]
            with (self.subTest(manual=manual),
                  patch.object(client, "complete", return_value={"content": "Notes"}) as complete):
                compact(client, messages, [], history_budget(client.model), manual=manual)
                prompts = "".join(c.args[0][-1]["content"] for c in complete.call_args_list)
                self.assertEqual(complete.call_count > 1, not manual)
                self.assertIn("read_file", prompts)
                self.assertIn("example.py", prompts)
                self.assertNotIn("PROVIDER_ONLY", prompts)
                self.assertNotIn("FUNCTION_ONLY", prompts)
                self.assertEqual(original["tool_calls"][0]["extra_content"]["private"], "PROVIDER_ONLY")
                self.assertEqual(original["tool_calls"][0]["function"]["private"], "FUNCTION_ONLY")

    def test_split_native_call_keeps_id_on_every_fragment(self):
        calls = [call("read_file", {"path": marker * 3000}, marker) for marker in ("A", "B")]
        pending = deque([[{"role": "assistant", "tool_calls": calls}]])
        fragments = {}
        while pending:
            for part in json.loads(take_batch(pending, 1000)):
                fragments.setdefault(part["source"], []).append(part["fragment"])
        for request in calls:
            source = f"Call {request['id']} read_file"
            self.assertEqual(json.loads("".join(fragments[source]))["tool_calls"], [request])

    def test_repeated_ids_keep_result_order_in_native_and_restored_text_history(self):
        paths = ["first.py", "second.py"]
        calls = [call("read_file", {"path": path}, "same") for path in paths]
        group = [{"role": "assistant", "content": None, "tool_calls": calls}]
        for path in paths:
            group.append({"role": "tool", "tool_call_id": "same", "content": path * 50})
        for messages in (group, text_history(group)):
            pending = deque([messages])
            sources = []
            while pending:
                for part in json.loads(take_batch(pending, 900)):
                    if part["role"] != "assistant":
                        sources.append(part["source"])
            self.assertEqual(len(sources), 2)
            self.assertIn("first.py", sources[0])
            self.assertIn("second.py", sources[1])

    def test_oversized_tool_result_keeps_its_source_through_a_smaller_retry(self):
        messages = history()[:2]
        request = call("read_file", {"path": "some/file.py"}, "first")
        result = {"role": "tool", "tool_call_id": "first", "content": "evidence " * 1100}
        messages.extend([{"role": "assistant", "tool_calls": [request]}, result,
                         {"role": "assistant", "content": "Investigated."},
                         {"role": "user", "content": "Continue"}])
        with running_provider([{"status": 413}] + [{"text": "Progress"}] * 12) as server:
            client = Client(Model(server.url, "m", context_window=2500))
            compact(client, messages, [], history_budget(client.model), review=True)
            rejected, *accepted = server.requests
        self.assertLess(estimate(accepted[0]["messages"], []), estimate(rejected["messages"], []))
        fragments = []
        for body in accepted:
            text = body["messages"][-1]["content"]
            for part in json.loads(text.partition("Transcript:\n")[2]):
                if part["role"] == "tool":
                    self.assertIn("some/file.py", part["source"])
                    fragments.append(part["fragment"])
        reconstructed = json.loads("".join(fragments))
        self.assertEqual(reconstructed["content"], result["content"])
        self.assertEqual(reconstructed["tool_call_id"], "first")

    def test_no_growth_keeps_original_messages(self):
        messages = history()
        messages[2]["content"] = "Brief."
        before = list(messages)
        client = Client(Model("http://localhost", "m"))
        with patch.object(client, "complete", return_value={"content": "extra " * 80}):
            self.assertFalse(compact(client, messages, [], 1200, manual=True))
            with self.assertRaisesRegex(ContextTooLarge, "did not reduce"):
                compact(client, messages, [], 1200)
        self.assertEqual(messages, before)

    def test_repeated_compaction_keeps_recent_rounds_and_merges_prior_notes(self):
        messages = [{"role": "system", "content": "Rules"}, {"role": "user", "content": "Review stock"}]
        with running_provider([{"text": "Finding one"}, {"text": "Both findings"}]) as server:
            client = Client(Model(server.url, "m", context_window=5000))
            for i, size in enumerate((9000, 6000)):
                older = [{"role": "assistant", "content": f"Read file {i}"},
                         {"role": "user", "name": "tool_result", "content": "x" * size}]
                recent = [{"role": "assistant", "content": f"Read related files {i}"},
                          {"role": "user", "name": "tool_result", "content": "a" * 1200},
                          {"role": "user", "name": "tool_result", "content": "b" * 1200},
                          {"role": "assistant", "content": "Check caller"},
                          {"role": "user", "name": "tool_result", "content": "c" * 1200}]
                messages.extend(older + recent)
                compact(client, messages, [], history_budget(client.model), review=True)
                self.assertEqual(messages[2]["content"], "Review stock")
                self.assertEqual(messages[3:], recent)
            self.assertIn("Finding one", server.requests[1]["messages"][-1]["content"])
            self.assertIn("Both findings", messages[1]["content"])

    def test_rejected_twice(self):
        client = Client(Model("http://localhost", "m"))
        with patch.object(client.opener, "open", side_effect=[
            rejection(), response("shorter"), rejection()
        ]) as send:
            with self.assertRaisesRegex(ContextTooLarge, "still rejected"):
                next_message(client, history(), [])
            self.assertEqual(send.call_count, 3)

    def test_task_alone_too_large(self):
        client = Client(Model("http://localhost", "m", context_window=100))
        messages = history()[:2]
        messages[-1]["content"] *= 100
        with patch.object(client.opener, "open") as send:
            with self.assertRaisesRegex(ContextTooLarge, "cannot fit"):
                next_message(client, messages, [])
            send.assert_not_called()

"""Exercise one shared follow-up slot through authenticated browser requests."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from test_browser import BrowserCase, Chat, Client, EDIT, MAX_BODY, STOCK
from fake_provider import Handler, READ
from test_image_inputs import PNG
from test_client import call
from mundane.chat import amend_question
from mundane.interaction import pause
from mundane.session_store import metadata
from mundane.tools.filesystem import ReadFile


class ChatInputTests(BrowserCase):
    def configure(self, *, history=False, writes="disabled", **settings):
        client = Client(replace(self.chat.client.model, **settings))
        access = replace(self.chat.context, history_days=14 if history else 0, write_approval=writes)
        self.chat = self.server.chat = Chat(client, access)

    def post(self, action, key=None, *, status=202, **fields):
        state = self.request()
        body = dict(action=action, id=key, conversation=state["conversation"]) | fields
        self.request("/api/input", body, status=status, **{"X-Mundane-Chat": state["chatId"]})

    def during_reply(self, callback, number=1):
        # Run a tab action while the HTTP request is still in flight. Surface
        # assertion failures on the test thread, not inside the fake provider.
        reply = Handler.reply
        errors = []

        def intercept(handler, *args):
            if len(handler.server.requests) == number:
                try:
                    callback(self.request()["active"])
                except BaseException as error:
                    errors.append(error)
            reply(handler, *args)

        # Force the completion-wins path. Otherwise the transfer poll can
        # legitimately claim the direction and start a new round halfway
        # through the callback. check_interruption covers that path separately.
        with patch.object(Handler, "reply", intercept), patch.object(self.chat.inputs, "claim_steer", return_value=False):
            self.chat.run_next()
        if errors:
            raise errors[0]

    def test_input_requires_the_exact_live_chat_job_and_fields(self):
        self.submit()
        state = self.request()
        turn = state["active"]["id"]
        request = dict(action="queue", id="input", turn=turn, conversation=0, text="Next")
        self.request("/api/input", request, status=400)
        for invalid in (dict(turn=True), dict(conversation=False), dict(images=[PNG]), dict(text="  "),
                        dict(id="not an id"), dict(round=1), dict(text="\ud800"), dict(text=[])):
            with self.subTest(invalid=invalid):
                self.post(status=400, **(request | invalid))
        self.post(**dict(request, turn=turn + 1), status=409)
        self.post(**dict(request, conversation=7), status=409)
        self.post(**dict(request, action="steer", round=1), status=409)
        self.assertIsNone(self.request()["pendingInput"])

    def test_one_slot_wins_across_tabs_and_receipt_survives_both_turns(self):
        self.configure(history=True)
        self.chat.credentials.append("credential-value")
        self.submit("First")
        job = self.request()["active"]["id"]
        barrier = threading.Barrier(2)

        def compete(key):
            barrier.wait(5)
            data = dict(action="queue", id=key, conversation=0, turn=job, text="Second credential-value")
            return self.chat.inputs.request(data, MAX_BODY)

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(compete, ("a", "b"))), [202, 409])
        item = self.request()["pendingInput"]
        self.assertEqual(item["text"], "Second [redacted]")
        listing = self.request("/api/chats")
        self.assertTrue(listing["chats"][0]["pendingInput"])
        self.assertNotIn("Second", str(listing))
        self.submit("Competing turn", status=409)
        self.provider.steps.extend([{"text": "One"}, {"text": "Two"}])
        self.chat.run_next()
        state = self.request()
        next_job = state["active"]["id"]
        self.assertNotEqual(next_job, job)
        self.assertEqual(state["turns"][0]["answer"], "One")
        self.assertNotIn("Second", str(self.provider.requests))
        for file in self.chat.session.root.glob("*/*.json*"):
            self.assertNotIn(b"Second", file.read_bytes())
        self.post("remove", item["id"], status=409)
        self.post("queue", item["id"], turn=next_job, text="Duplicate", status=409)
        self.request("/api/cancel", {"id": job}, status=409)
        self.chat.run_next()
        state = self.request()
        self.assertEqual(state["inputReceipts"], [dict(id=item["id"], status="sent", job=next_job)])
        self.assertNotIn("credential-value", str(state))
        sent = self.provider.requests[-1]["messages"]
        self.assertEqual([m["content"] for m in sent[1:]], ["First", "One", "Second credential-value"])

    def test_remove_wins_before_commit_and_old_id_cannot_remove_replacement(self):
        self.submit()
        job = self.request()["active"]["id"]
        for key in ("first", "second"):
            self.post("queue", key, turn=job, text="Never run")
            self.post("remove", "first", status=202 if key == "first" else 409)
        self.provider.steps.append({"text": "Done"})
        completed = self.chat.session.completed

        def before_save(*args):
            self.post("remove", "second")
            self.post("queue", "late", turn=job, text="Too late", status=409)
            completed(*args)

        with patch.object(self.chat.session, "completed", before_save):
            self.chat.run_next()
        state = self.request()
        self.assertIsNone(state["active"])
        self.assertIsNone(state["pendingInput"])
        self.assertEqual([r["status"] for r in state["inputReceipts"]], ["removed", "removed"])

    def test_receipts_expire_without_retaining_removed_text(self):
        self.submit()
        turn = self.request()["active"]["id"]
        for number in range(33):
            data = dict(id=str(number), conversation=0)
            queue = dict(data, action="queue", turn=turn, text="Private discarded question")
            self.assertEqual(self.chat.inputs.request(queue, MAX_BODY), 202)
            self.assertEqual(self.chat.inputs.request(dict(data, action="remove"), MAX_BODY), 202)
        state = self.request()
        self.assertNotIn("Private discarded question", str(state))
        self.assertEqual([item["id"] for item in state["inputReceipts"]], list(map(str, range(1, 33))))

    def test_steering_discards_unexecuted_write_and_preserves_image_history_and_timing(self):
        self.configure(history=True, writes="never")
        self.chat.credentials.append("sensitive-value")
        self.request("/api/chat", dict(question="Inspect", revision=0, images=[PNG]), status=202)
        original = self.request()["active"]
        self.provider.steps.extend([EDIT, {"text": "No changes"}])

        def steer(active):
            fields = dict(turn=active["id"], round=active["steerRound"], text="Keep sensitive-value")
            self.post("steer", "edit", **fields)
            self.post("queue", "another", turn=active["id"], text="Extra", status=409)
            self.post("steer", "another", status=409, **fields)
            self.assertNotIn("sensitive-value", str(self.request()))

        self.during_reply(steer)
        state = self.request()
        turn, = state["turns"]
        self.assertEqual(turn["question"], amend_question(original["question"], "Keep [redacted]", 1))
        self.assertEqual(turn["sentAt"], original["sentAt"])
        self.assertEqual(turn["answer"], "No changes")
        self.assertEqual(self.file.read_text(), STOCK)
        self.assertEqual(state["inputReceipts"][0]["status"], "included")
        initial, direction = self.provider.requests[-1]["messages"][-2:]
        self.assertEqual(initial["content"][0]["text"], "Inspect")
        self.assertEqual(initial["content"][1]["image_url"]["url"], PNG)
        self.assertEqual(direction, {"role": "user", "content": "Keep sensitive-value"})
        self.assertEqual(turn["originalQuestion"], original["question"])
        self.assertEqual(turn["directions"][0]["text"], "Keep [redacted]")
        self.action("new")
        self.assertEqual(self.action("load", id=state["selected"])["turns"], [turn])

    def test_direction_during_tool_batch_keeps_result_before_new_instruction(self):
        self.configure(history=True)
        self.submit("Inspect")
        self.provider.steps.extend([{"call": "read_file", "args": {"path": "stock.py"}}, {"text": "Done"}])
        tool = self.chat.tools["read_file"]
        run = tool.execute

        def reading(*args):
            active = self.request()["active"]
            self.assertTrue(active["steerAfterTools"])
            fields = dict(turn=active["id"], round=active["steerRound"], text="Focus on line 2")
            self.post("steer", "stale", status=409, **fields)
            self.post("steer", "bad", afterTools=1, status=400, **fields)
            self.post("steer", "after", afterTools=True, **fields)
            self.post("queue", "extra", turn=active["id"], text="Unexpected", status=409)
            return run(*args)

        with patch.object(tool, "execute", reading):
            self.chat.run_next()
        state = self.request()
        self.assertIsNone(state["pendingInput"])
        self.assertEqual(len(self.provider.requests), 2)
        messages = self.provider.requests[-1]["messages"][1:]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "tool", "user"])
        self.assertEqual(messages[-1]["content"], "Focus on line 2")
        self.assertIn("Read 'stock.py' (lines 1-2)", str(state["activity"]))

    def start_reviewers(self, profile, *names):
        access = self.chat.context
        self.chat = self.server.chat = Chat(self.chat.client, replace(
            access, agents=replace(access.agents, enabled=True)))
        self.addCleanup(self.chat.session.reset)
        self.submit("Ask reviewers")
        calls = [call("spawn_agent", dict(name=name, task="Assess", profile=profile), id=name) for name in names]
        self.provider.steps.append({"message": dict(role="assistant", content=None, tool_calls=calls)})

    def test_stop_at_child_reply_prevents_requested_read_and_next_dispatch(self):
        self.start_reviewers("explorer", "first", "second")
        self.provider.steps.append(READ)
        with patch.object(ReadFile, "execute", return_value="Late read") as read:
            self.during_reply(lambda active: self.assertTrue(self.chat.cancel(active["id"])), 2)
        read.assert_not_called()
        self.assertEqual(len(self.provider.requests), 2)
        state = self.request()
        self.assertIn("Stopped", state["turns"][-1]["error"])
        self.assertEqual(state["agents"]["entries"], [])

    def test_steer_at_child_reply_reserves_direction_and_rejects_late_answer(self):
        self.start_reviewers("opinion", "first", "second", "third")
        self.provider.steps.extend([{"text": "Finished"}, {"text": "Too late"}, {"text": "Revised"}])

        def redirect(active):
            with self.chat.lock:
                request = dict(id="redirect", conversation=self.chat.switched)
                steer = dict(request, action="steer", turn=active["id"], round=active["steerRound"],
                             duringAgents=True, text="Finish now")
                self.assertEqual(self.chat.inputs.request(steer, MAX_BODY), 202)
                self.assertFalse(self.chat.inputs.preview()["removable"])
                self.assertEqual(self.chat.inputs.request(dict(request, action="remove"), MAX_BODY), 409)

        self.during_reply(redirect, 3)
        state = self.request()
        self.assertEqual([entry["name"] for entry in state["agents"]["entries"]], ["first"])
        turn = state["turns"][-1]
        self.assertEqual([r["status"] for r in turn["agentReports"]], ["completed", "interrupted", "skipped"])
        self.assertEqual(turn["answer"], "Revised")
        self.assertEqual(len(self.provider.requests), 4)
        lead = self.provider.requests[-1]["messages"]
        self.assertNotIn("Too late", str(lead))
        self.assertEqual(lead[-1], dict(role="user", content="Finish now"))

    def test_steering_agent_batch_interrupts_child_and_skips_waiting_sibling(self):
        self.start_reviewers("opinion", "first", "second")
        self.provider.steps.extend([{"text": "Discard"}, {"text": "Revised"}])
        entered, release = threading.Event(), threading.Event()
        reply = Handler.reply

        def block(handler, *args):
            if len(handler.server.requests) == 2:
                entered.set()
                release.wait(8)
            reply(handler, *args)

        with patch.object(Handler, "reply", block), ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.chat.run_next)
            try:
                self.assertTrue(entered.wait(4), self.request().get("result"))
                active = self.request()["active"]
                self.assertTrue(active["steerAgents"])
                self.assertNotIn("steerAfterTools", active)
                fields = dict(turn=active["id"], round=active["steerRound"], text="Redirect")
                self.post("steer", "model", status=409, **fields)
                self.post("steer", "tools", status=409, afterTools=True, **fields)
                self.post("steer", "both", status=400, duringAgents=True, afterTools=True, **fields)
                self.post("steer", "redirect", duringAgents=True, **fields)
                job.result(timeout=5)
            finally:
                release.set()
        state = self.request()
        self.assertIsNone(state["pendingInput"])
        self.assertEqual(state["turns"][0]["answer"], "Revised")
        self.assertEqual(len(self.provider.requests), 3)
        first, second, direction = self.provider.requests[-1]["messages"][-3:]
        self.assertIn("interrupted", first["content"])
        self.assertIn("skipped", second["content"])
        self.assertEqual(direction, {"role": "user", "content": "Redirect"})

    def test_stop_during_agent_rate_limit_discards_siblings_and_holds_queue(self):
        state = self.interrupt_agent_retry(429, stop=True)
        self.assertTrue(state["pendingInput"]["held"])
        self.assertEqual(state["agents"]["entries"], [])
        self.assertIn("Stopped", state["turns"][-1]["error"])
        self.assertEqual(len(self.provider.requests), 3)

    def test_steer_during_agent_retry_preserves_completed_sibling(self):
        state = self.interrupt_agent_retry(503)
        self.assertIsNone(state["pendingInput"])
        self.assertEqual([entry["name"] for entry in state["agents"]["entries"]], ["first"])
        turn = state["turns"][-1]
        self.assertEqual(turn["answer"], "Revised")
        self.assertEqual([row["status"] for row in turn["agentReports"]], ["completed", "interrupted", "skipped"])
        self.assertEqual(len(self.provider.requests), 4)

    def test_steer_respects_remaining_endpoint_retry_delay(self):
        for status, after, delay in ((429, 12, 12), (429, None, 60), (503, 12, 12)):
            with self.subTest(status=status, after=after):
                self.provider.requests.clear()
                state = self.interrupt_agent_retry(status, after=after, delay=delay)
                self.assertEqual(state["turns"][-1]["answer"], "Revised")
                self.assertEqual(len(self.provider.requests), 4)

    def interrupt_agent_retry(self, status, *, after=None, delay=None, stop=False):
        access = self.chat.context
        client = Client(replace(self.chat.client.model, retries=1))
        self.chat = self.server.chat = Chat(client, replace(access, agents=replace(access.agents, enabled=True)))
        self.addCleanup(self.chat.session.reset)
        calls = [call("spawn_agent", dict(name=name, task="Assess", profile="opinion"), id=name)
                 for name in ("first", "second", "third")]
        self.provider.steps.extend([{"message": dict(role="assistant", content=None, tool_calls=calls)},
                                    {"text": "Done"}, {"status": status, "retry_after": after}, {"text": "Revised"}])
        self.submit("Ask three reviewers")
        waiting = threading.Event()

        waits = []

        def observe(seconds):
            waits.append(seconds)
            if waiting.is_set():
                self.assertEqual(len(self.provider.requests), 3)
                return
            waiting.set()
            pause(seconds)

        with (patch("mundane.client.pause", observe), patch("mundane.client.time", wraps=time) as clock,
              ThreadPoolExecutor(1) as pool):
            clock.monotonic.return_value = 100
            job = pool.submit(self.chat.run_next)
            self.assertTrue(waiting.wait(5))
            active = self.request()["active"]
            clock.monotonic.return_value = 103
            if stop:
                self.post("queue", "later", turn=active["id"], text="Next")
                self.request("/api/cancel", {"id": active["id"]}, status=202)
            else:
                self.post("steer", "redirect", turn=active["id"], round=active["steerRound"],
                          duringAgents=True, text="Finish now")
            job.result(timeout=5)
        if delay:
            self.assertEqual(waits, [delay, delay - 3])
        else:
            self.assertEqual(len(waits), 1)
        return self.request()

    def test_steer_interrupts_stream_without_waiting_or_committing_draft(self):
        self.check_interruption(stream=True)

    def test_steer_interrupts_buffered_request_without_waiting(self):
        self.check_interruption(stream=False)

    def check_interruption(self, *, stream):
        self.configure(history=True, stream=stream)
        self.submit("Inspect")
        self.provider.steps.extend([EDIT, {"text": "Done"}])
        release = threading.Event()
        entered = threading.Event()
        original = Handler.reply

        def block(handler, *args):
            if len(handler.server.requests) == 1:
                if stream:
                    handler.send_response(200)
                    handler.send_header("Content-Type", "text/event-stream")
                    handler.end_headers()
                    handler.wfile.write(b'data: {"choices":[{"index":0,"delta":{"content":"Old draft "}}]}\n\n')
                    handler.wfile.flush()
                entered.set()
                release.wait(8)
                if stream:
                    handler.wfile.write(b'data: [DONE]\n\n')
                    return
            original(handler, *args)

        with patch.object(Handler, "reply", block), ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.chat.run_next)
            try:
                self.assertTrue(entered.wait(3))
                deadline = time.monotonic() + 3
                active = self.request()["active"]
                while stream and not active.get("preview") and time.monotonic() < deadline:
                    time.sleep(.02)
                    active = self.request()["active"]
                if stream:
                    self.assertEqual(active["preview"]["text"].strip(), "Old draft")
                self.post("steer", "change", turn=active["id"], round=1, text="Leave files alone")
                task.result(timeout=3)  # The old server is still blocked.
            finally:
                release.set()
        self.assertEqual([r["stream"] for r in self.provider.requests], [stream, stream])
        self.assertEqual("public update" in self.provider.requests[0]["messages"][0]["content"], stream)
        self.assertNotIn("public update", self.chat.messages[0]["content"])
        state = self.request()
        self.assertEqual(state["turns"][-1]["answer"], "Done")
        self.assertNotIn("Old draft", str(state))
        self.assertNotIn("Old draft", str(self.chat.messages))
        self.assertEqual(self.file.read_text(), STOCK)
        self.assertEqual(self.provider.requests[-1]["messages"][-1]["content"], "Leave files alone")

    def test_steer_closed_at_approval_and_queue_held_on_stop(self):
        self.configure(writes="always")
        self.provider.steps.append(EDIT)
        self.submit()

        def pause(state, ids):
            self.assertNotIn("steerRound", state["active"])
            self.post("steer", "late", turn=ids["turn"], round=1, text="No", status=409)
            self.post("queue", "next", turn=ids["turn"], text="yes")
            self.assertEqual(self.request()["approval"], state["approval"])
            self.request("/api/cancel", dict(id=ids["turn"]), status=202)

        state = self.respond([pause])
        self.assertTrue(state["pendingInput"]["held"])
        self.assertTrue(state["pendingInput"]["sendable"])
        self.assertEqual(self.file.read_text(), STOCK)
        self.action("new", discard=True, status=409)
        self.action("model", role="primary", name="other", status=409)
        self.post("send", "next", revision=state["revision"] - 1, status=409)
        self.post("remove", "next")
        self.assertIsNone(self.request()["pendingInput"])

    def test_steering_remains_open_during_translation(self):
        self.configure(writes="never")
        self.action("delegation", enabled=True)
        self.submit("Change stock.py")
        self.provider.steps.extend([{"text": "REQUEST: Edit stock.py"}, EDIT,
                                    {"text": "ANSWER: No changes"}, {"text": "ANSWER"}])
        self.during_reply(lambda active: self.post("steer", "direction", text="Just explain",
                                                   turn=active["id"], round=1), 2)
        turn, = self.request()["turns"]
        self.assertEqual(turn["question"], amend_question("Change stock.py", "Just explain"))
        self.assertEqual(turn["answer"], "No changes")
        self.assertEqual(self.file.read_text(), STOCK)

    def test_failed_steer_autosave_holds_direction_without_applying_or_replaying(self):
        self.configure(history=True)
        self.turn("First", "One")
        self.submit("Second")
        self.provider.steps.append({"text": "Superseded"})
        sent = self.chat.session.sent

        def fail_amendment(question, *args, **kwargs):
            if "Revised" in question:
                self.assertFalse(self.request()["pendingInput"]["removable"])
                self.post("remove", "direction", status=409)
                raise OSError("Disk full")
            return sent(question, *args, **kwargs)

        with patch.object(self.chat.session, "sent", fail_amendment):
            self.during_reply(lambda active: self.post("steer", "direction", text="Revised",
                                                       turn=active["id"], round=active["steerRound"]), 2)
        state = self.request()
        self.assertEqual(metadata(self.chat.session.root / state["selected"]).pending, "Second")
        self.assertEqual(state["turns"][-1]["question"], "Second")
        self.assertTrue(state["pendingInput"]["held"])
        self.assertFalse(state["pendingInput"]["sendable"])
        self.post("send", "direction", revision=state["revision"], status=409)
        self.post("remove", "direction")
        self.assertEqual(len(self.provider.requests), 2)

    def test_save_failure_requires_save_then_explicit_send(self):
        self.configure(history=True)
        self.submit()
        self.post("queue", "next", turn=self.request()["active"]["id"], text="Follow up")
        self.provider.steps.extend([{"text": "First answer"}, {"text": "Second answer"}])
        with patch.object(self.chat.session, "save", side_effect=OSError("Disk full")):
            self.chat.run_next()
        held = self.request()
        self.assertFalse(held["pendingInput"]["sendable"])
        self.post("send", "next", revision=held["revision"], status=409)
        saved = self.action("save", name="retry")
        self.assertTrue(saved["pendingInput"]["sendable"])
        self.assertEqual(len(self.provider.requests), 1)
        self.post("send", "next", revision=saved["revision"])
        self.post("send", "next", revision=saved["revision"], status=409)
        self.chat.run_next()
        self.assertEqual(self.request()["turns"][-1]["answer"], "Second answer")

    def test_catalog_failure_after_save_keeps_answer_and_notice_until_explicit_send(self):
        self.configure(history=True)
        self.submit()
        self.post("queue", "next", turn=self.request()["active"]["id"], text="Follow up")
        self.provider.steps.extend([{"text": "First answer"}, {"text": "Second answer"}])
        with patch("mundane.browser.chat.catalog", side_effect=OSError("Directory unavailable")):
            self.chat.run_next()
        held = self.request()
        self.assertIsNone(held["active"])
        self.assertFalse(held["dirty"])
        self.assertEqual(held["turns"][-1]["answer"], "First answer")
        self.assertIn("Unable to refresh sessions", held["result"]["error"])
        self.assertTrue(held["pendingInput"]["sendable"])
        self.post("send", "next", revision=held["revision"])
        self.chat.run_next()
        self.assertEqual(self.request()["turns"][-1]["answer"], "Second answer")

    def test_steer_must_match_the_round_and_fit_the_combined_question(self):
        self.configure(max_rounds=3)
        self.submit("Inspect" * 20)
        self.provider.steps.extend([{"call": "read_file", "args": {"path": "stock.py"}}, {"text": "Done"}])

        def stale(active):
            self.assertEqual(active["steerRound"], 2)
            self.assertTrue(active["lastToolRound"])
            self.post("steer", "old", turn=active["id"], round=1, text="Stale", status=409)
            with patch("mundane.browser.server.MAX_BODY", 180):
                # The input request fits, the earlier question plus direction does not.
                self.post("steer", "large", turn=active["id"], round=2, text="x" * 30, status=413)
            with patch("mundane.browser.server.MAX_BODY", 260):
                # A retry of the combined question must fit even with JSON escaping.
                self.post("steer", "escaped", turn=active["id"], round=2, text='"' * 40, status=413)

        self.during_reply(stale, 2)
        self.assertEqual(self.request()["turns"][-1]["answer"], "Done")

    def test_answer_only_round_accepts_only_queue_and_uncertain_write_holds_it(self):
        self.configure(max_rounds=1)
        self.chat.remote = SimpleNamespace(channel=None, uncertain="stock.py", uncertain_id=1)
        self.submit("First")
        self.provider.steps.append({"text": "Answer"})

        def queue(active):
            self.assertNotIn("steerRound", active)
            self.post("steer", "late", turn=active["id"], round=1, text="Late", status=409)
            self.post("queue", "next", turn=active["id"], text="Next")

        self.during_reply(queue)
        state = self.request()
        self.assertTrue(state["pendingInput"]["held"])
        self.assertFalse(state["pendingInput"]["sendable"])
        self.post("send", "next", revision=state["revision"], status=409)
        self.assertEqual(len(self.provider.requests), 1)

    def test_provider_error_keeps_accepted_steer_out_of_history(self):
        self.configure(history=True)
        self.submit("First")
        self.provider.steps.append({"status": 400})
        self.during_reply(lambda active: self.post("steer", "direction", text="Never included",
                                                   turn=active["id"], round=active["steerRound"]))
        state = self.request()
        self.assertTrue(state["pendingInput"]["held"])
        self.assertNotIn("Never included", str(state["turns"]))
        self.assertNotIn("Never included", str(self.chat.session.history.pending))
        self.assertEqual(state["inputReceipts"][0]["status"], "held")

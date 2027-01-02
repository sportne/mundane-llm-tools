"""Change an active chat's tools without expanding its workspace grants."""

from dataclasses import replace

from test_browser import BrowserCase, Chat, EDIT, READ, STOCK


class BrowserToolTests(BrowserCase):
    def test_disjoint_and_partial_read_grants(self):
        outside = self.file.parent.parent / "outside"
        outside.mkdir(exist_ok=True)
        partial = self.file.parent / "part"
        partial.mkdir()
        (partial / "stock.py").write_text(STOCK, encoding="utf-8")
        base = self.chat.context
        for roots in ((), (outside,), (outside, partial)):
            self.chat = self.server.chat = Chat(self.chat.client, replace(base, readable=roots, writable=()))
            self.addCleanup(self.chat.session.reset)
            state = self.request()
            if partial in roots:
                self.assertEqual(state["roots"], ["part"])
                self.assertIn("read_file", state["availableTools"])
                self.assertIn(outside.name, " ".join(state["readGrantNotes"]))
                self.provider.steps.append(dict(READ, args={"path": "part/stock.py"}))
                self.turn("Read the granted directory", "Done")
                self.assertIn("available > requested", self.provider.requests[-1]["messages"][-1]["content"])
            else:
                reason = state["unavailableWorkspace"]["read_file"]
                self.assertIn(str(outside) if roots else "No directories configured", reason)
                self.assertNotIn("read_file", state["availableTools"])
                self.turn("Answer directly", "Done")
                self.assertNotIn("tools", self.provider.requests[-1])

    def test_disjoint_writes_keep_creation_without_offering_replacement(self):
        inputs, outputs = self.root / "inputs", self.root / "outputs"
        inputs.mkdir()
        outputs.mkdir()
        access = replace(self.chat.context, readable=(inputs,), writable=(outputs,), write_approval="never")
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)
        state = self.request()
        self.assertNotIn("edit_file", state["availableTools"])
        self.assertIn("overlapping", state["unavailableWorkspace"]["edit_file"])
        self.assertIn("write_file", state["availableTools"])
        self.provider.steps.append(dict(call="write_file", args=dict(path="outputs/example", content="new")))
        self.turn("Create the output", "Done")
        self.assertEqual((outputs / "example").read_text(), "new")

    def test_filtered_updates_leave_hidden_tools_and_write_permissions_alone(self):
        access = replace(self.chat.context, write_approval="never")
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)
        initial = self.action("tool", name="all", enabled=False)
        self.action("tool", name="list_directory", enabled=True)
        selected = ["search_text", "read_file"]
        updated = self.action("tool", names=selected, enabled=True)
        expected = [name for name in initial["availableTools"] if name in selected + ["list_directory"]]
        self.assertEqual(updated["tools"], expected)
        self.assertEqual(updated["availableTools"], initial["availableTools"])
        self.assertEqual((updated["writable"], updated["policy"]), ([], "disabled"))
        self.turn("Native", "First")
        self.action("delegation", enabled=True)
        self.provider.steps.extend([{"text": "ANSWER: Second"}, {"text": "ANSWER"}])
        self.submit("Delegated")
        self.chat.run_next()
        native, primary, translator = self.provider.requests
        for request in (native, translator):
            self.assertEqual([t["function"]["name"] for t in request["tools"]], expected)
        self.assertNotIn('"name": "edit_file"', primary["messages"][0]["content"])
        filtered = self.action("tool", names=selected, enabled=False)
        self.assertEqual(filtered["tools"], ["list_directory"])

    def test_malformed_or_stale_tool_batches_cannot_partially_apply(self):
        old = self.request()
        disabled = self.action("tool", name="all", enabled=False)
        valid = ["read_file", "search_text"]
        for names in ([], None, "read_file", ["read_file", "read_file"], ["read_file", "all"],
                      ["read_file", "edit_file"], ["read_file", "unknown"], ["read_file", {}]):
            with self.subTest(names=names):
                self.assertEqual(self.action("tool", names=names, enabled=True, status=400), disabled)
        self.action("tool", name="read_file", names=valid, enabled=True, status=400)
        self.action("tool", names=valid, enabled=1, status=400)
        self.request("/api/action", dict(action="tool", names=valid, enabled=True, revision=old["revision"]),
                     status=409)
        self.assertEqual(self.request(), disabled)
        self.turn("Hello", "Done")
        self.assertNotIn("tools", self.provider.requests[-1])

    def test_invalid_and_inflight_changes_leave_selection_alone(self):
        disabled = self.action("tool", name="read_file", enabled=False)
        self.assertNotIn("read_file", disabled["tools"])
        self.assertIn("read_file", disabled["availableTools"])
        for name in ("edit_file", "search_history", "git_read_file", "unknown"):
            self.assertEqual(self.action("tool", name=name, enabled=True, status=400), disabled)
        self.action("tool", name="read_file", enabled=1, status=400)
        self.provider.steps.append({"text": "Done"})
        self.submit("Hello")
        self.action("tool", name="all", enabled=True, status=409)
        self.action("tool", names=["read_file", "search_text"], enabled=True, status=409)
        self.chat.run_next()
        self.assertEqual(self.request()["tools"], disabled["tools"])
        enabled = self.action("tool", name="all", enabled=True)
        self.assertEqual(enabled["tools"], disabled["availableTools"])
        self.assertEqual(enabled["writable"], [])
        self.assertEqual(enabled["policy"], "disabled")

    def test_disabled_writer_cannot_edit_even_when_approval_is_not_required(self):
        access = replace(self.chat.context, write_approval="never")
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)
        self.action("tool", name="edit_file", enabled=False)
        disabled = self.action("tool", name="write_file", enabled=False)
        self.assertEqual(set(disabled["writeTools"]), {"edit_file", "write_file"})
        self.assertEqual((disabled["configuredWritable"], disabled["configuredPolicy"]), (["."], "never"))
        self.assertEqual((disabled["writable"], disabled["policy"]), ([], "disabled"))
        self.provider.steps.extend([EDIT, {"echo": True}])
        self.submit("Change the comparison")
        self.chat.run_next()
        self.assertIn("Tool unavailable", self.request()["turns"][-1]["answer"])
        self.assertEqual(self.file.read_text(encoding="utf-8"), STOCK)
        first = self.provider.requests[0]
        self.assertIn("Writable roots: []", first["messages"][0]["content"])
        self.assertNotIn("edit_file", [tool["function"]["name"] for tool in first["tools"]])
        enabled = self.action("tool", name="edit_file", enabled=True)
        self.assertEqual((enabled["writable"], enabled["policy"]), (["."], "never"))
        self.assertNotIn("write_file", enabled["tools"])
        self.provider.steps.extend([EDIT, {"echo": True}])
        self.submit("Try again")
        self.chat.run_next()
        self.assertIn("available >= requested", self.file.read_text(encoding="utf-8"))

    def test_delegated_tool_filter_and_plain_answer_with_none_enabled(self):
        self.action("delegation", enabled=True)
        state = self.action("tool", name="read_file", enabled=False)
        self.provider.steps.extend([{"text": 'REQUEST: read_file {"path":"stock.py"}'}, READ,
                                    {"text": "ANSWER: Denied."}, {"text": "ANSWER"}])
        self.submit("Read stock.py")
        self.chat.run_next()
        primary, translator, followup, _ = self.provider.requests
        self.assertNotIn('"name": "read_file"', primary["messages"][0]["content"])
        self.assertEqual([tool["function"]["name"] for tool in translator["tools"]], state["tools"])
        self.assertIn("Tool unavailable", followup["messages"][-1]["content"])
        self.assertNotIn("available > requested", str(followup))
        self.assertEqual(self.action("tool", name="all", enabled=False)["tools"], [])
        self.turn("Answer directly", "Direct answer")
        self.assertEqual(self.request()["turns"][-1]["answer"], "Direct answer")
        self.assertEqual(len(self.provider.requests), 5)
        plain = self.provider.requests[-1]
        self.assertNotIn("tools", plain)
        self.assertNotIn("stop", plain)
        self.assertNotIn("END_REQUEST", plain["messages"][0]["content"])
        self.action("tool", name="read_file", enabled=True)
        self.provider.steps.extend([{"text": "ANSWER: Back."}, {"text": "ANSWER"}])
        self.submit("Continue")
        self.chat.run_next()
        self.assertEqual(self.request()["turns"][-1]["answer"], "Back.")
        self.assertEqual([t["function"]["name"] for t in self.provider.requests[-1]["tools"]], ["read_file"])

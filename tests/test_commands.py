"""Check slash-command input and the history changes it can trigger.

Simulate editing and completing commands, including ambiguous saved names
and buffered Escape sequences. Exercise snapshot validation and failures
in temporary directories so recovery can be checked against the prior
conversation and any files already saved.
"""

import io
import json
import os
import unittest
from contextlib import nullcontext
from datetime import datetime
from unittest.mock import Mock, patch

from mundane import commands, keyboard, menu, sessions, snapshots
from mundane.access import Access
from mundane.config import Model
from mundane.tokens import estimate
from scratch import scratch_workspace


class MenuTests(unittest.TestCase):
    def submit(self, keys, names=(), *, sizes=None, image_hint=""):
        screen = io.StringIO()
        with (patch("mundane.menu.keyboard", return_value=nullcontext(iter(keys))),
              patch("mundane.menu.terminal_size", return_value=(80, 24), side_effect=sizes),
              patch("sys.stderr", screen)):
            result = menu.read_line(lambda: [(n, n) for n in names], image_hint=image_hint)
        return result, screen.getvalue()

    def test_image_destination_stays_visible_while_typing(self):
        hint = "1 image -> primary"
        result, screen = self.submit("Look\r", image_hint=hint)
        self.assertEqual(result, "Look")
        self.assertIn(hint, screen[:screen.index("> Look")].split("\x1b[J")[-1])

    def test_attachment_help_fits_an_80_column_menu(self):
        _, screen = self.submit("/attach sample.png\r")
        hint = commands.COMMANDS["/attach"]
        self.assertIn("PNG, JPEG or WebP", hint)
        self.assertIn(f"{'/attach':11} {hint}", screen)

    def test_navigation_filters_completion_and_escape(self):
        result, screen = self.submit(["/", "c", "down", "\t", "\r"])
        self.assertEqual(result, "/compact")
        self.assertIn("> /compact", screen)
        self.assertEqual(self.submit(["/", "up", "\r"])[0], "/quit")
        self.assertEqual(self.submit(["/", "m", "\t", "\r"])[0], "/models")
        self.assertEqual(self.submit("/mode\t\r")[0], "/mode")
        self.assertIn("/mode translated", self.submit("/mode native\r")[1])
        self.assertEqual(self.submit("/model\r")[0], "/model")
        self.assertEqual(self.submit("/model org/name\r")[0], "/model org/name")
        self.assertEqual(self.submit("/attach sample file.png\r")[0], "/attach sample file.png")
        self.assertEqual(self.submit(["/", "up", "\x1b", "a", "c", "left", "b", "\r"])[0], "abc")
        self.assertEqual(self.submit(["/", "/", "a", "\r"])[0], "//a")

    def test_resize_preserves_selection_and_submits_at_new_height(self):
        sizes = [(80, 24), (80, 24), (80, 24), (50, 6), (60, 12)]
        result, screen = self.submit(["/", "c", "down", "\r"], sizes=sizes)
        self.assertEqual(result, "/compact")
        self.assertIn("\x1b[3;1H\x1b[J", screen)
        self.assertTrue(screen.endswith("\x1b[11;1H\x1b[JReady\r\n> /compact\r\n"))

    def test_shrinking_on_enter_or_tab_disables_hidden_completion(self):
        for keys in ("/cl\r", "/cl\t\r"):
            with self.subTest(keys=keys):
                sizes = [(80, 24)] * 4 + [(32, 4)] * (len(keys) - 3)
                result, _ = self.submit(keys, sizes=sizes)
                self.assertEqual(result, "/cl")

    def test_small_terminal_keeps_input_without_a_menu(self):
        sizes = [(80, 24), (80, 24), (30, 3), (30, 3), (30, 3)]
        result, screen = self.submit("/cx\r", sizes=sizes)
        self.assertEqual(result, "/cx")
        resized = screen.split("\x1b[999B")[-1]
        self.assertIn("> /cx", resized)
        self.assertNotIn("Up/Down", resized)
        self.assertNotIn("\x1b[0;", resized)

    def test_session_picker(self):
        names = ["stock-1", "unrelated", "stock-2"]
        keys = ["/", "l", "\t", "s", "down", "\t", "\r"]
        result, screen = self.submit(keys, names)
        self.assertEqual(result, "/load stock-2")
        self.assertIn("> stock-2", screen)
        self.assertIn("2/2   Up/Down", screen)
        self.assertEqual(self.submit(["/", "l", "\r", "\r"], names)[0], "/load stock-1")
        self.assertIn("No matching sessions", self.submit(["/", "l", "\r", "\r"])[1])

    def test_session_name_prompts_never_complete_a_partial_delete(self):
        for command, hint in (("/rename", "New name"), ("/delete", "Exact name")):
            submitted, screen = self.submit(command + "\t  top\t\r", ["topic"])
            self.assertEqual(commands.normalize(submitted), command + " top")
            self.assertIn(hint, screen)
            self.assertNotIn("No matching commands", screen)

    def test_position_and_hints_fit_when_scrolling(self):
        options = menu.choices("/", [])
        for rows, width in ((5, 80), (2, 40)):
            lines = menu.menu_lines("/", options, 7, rows, width)
            self.assertEqual(len(lines), rows + 1)
            self.assertTrue(lines[-2].startswith("> /models"))
            self.assertIn(f"8/{len(commands.COMMANDS)}", lines[-1])
            self.assertIn("Esc", lines[-1])
            self.assertLess(len(lines[-1]), width)

    def test_exact_session_name_wins_after_tab_or_typing(self):
        name = "stock-20260401-120000"
        names = [name + "-1", name]
        for keys in ("/load " + name + "\r", ["/", "l", "\t", "down", "\t", "\r"]):
            self.assertEqual(self.submit(keys, names)[0], "/load " + name)
        self.assertEqual(self.submit(list("/load " + name) + ["down", "\r"], names)[0],
                         "/load " + name + "-1")

    def test_picker_and_dispatch_agree_on_spaces(self):
        for command in ("/exit", "/clearctx", "/save", "/where"):
            text = "  " + command + " "
            submitted, screen = self.submit(text + "\r")
            self.assertEqual(submitted, commands.normalize(text))
            self.assertNotIn("No matching commands", screen)
        submitted, screen = self.submit(" /load   stock \r", ["stock"])
        self.assertEqual(submitted, "/load stock")
        self.assertNotIn("No matching", screen)
        self.assertEqual(self.submit(" //clearctx \r")[0].strip(), "//clearctx")

    def test_long_input(self):
        self.assertEqual(menu.visible_input("1234界56", 5, 5), ("234界", 5))
        self.assertEqual(menu.visible_input("abcd", 1, 3), ("abc", 1))

    def test_paste_redraws_in_batches_and_leaves_input_after_enter(self):
        paste = "text界😀" * 800
        keys = iter([*paste, "left", *"left", "\r", "x"])
        result, screen = self.submit(keyboard.idle_keys(keys, lambda: True))
        self.assertEqual(result, paste[:-1] + "left" + paste[-1])
        self.assertLess(screen.count("\x1b[J"), 20)
        self.assertEqual(next(keys), "x")

    def test_buffered_input_preserves_completion_and_interrupts(self):
        keys = iter([*"/load st", "down", "\r"])
        result, _ = self.submit(keyboard.idle_keys(keys, lambda: True), ["stock-1", "stock-2"])
        self.assertEqual(result, "/load stock-2")
        keys = iter("pasted\x03x")
        with self.assertRaises(KeyboardInterrupt):
            self.submit(keyboard.idle_keys(keys, lambda: True))
        self.assertEqual(next(keys), "x")
        # A single typed character must display without waiting for another key.
        _, screen = self.submit(keyboard.idle_keys(iter("xy\r"), lambda: False))
        self.assertIn("> x\x1b[", screen)

    def test_idle_windows_input_does_not_rescan_the_console_queue(self):
        console = Mock()
        console.getwch.side_effect = "paste\r"
        with (patch("os.name", "nt"), patch.dict("sys.modules", msvcrt=console),
              keyboard.keyboard() as keys):
            self.assertEqual(self.submit(keys)[0], "paste")
        console.kbhit.assert_not_called()

    def test_unix_keys(self):
        with (patch("sys.stdin", encoding="utf-8"),
              patch("select.select", side_effect=[([1], [], []), ([1], [], []), ([], [], [])]),
              patch("os.read", side_effect=[b"\x1b", b"[", b"B", b"\x1b", b"\xc3", b"\xa9"])):
            keys = keyboard.unix_keys()
            self.assertEqual(next(keys), "down")
            self.assertEqual(next(keys), "\x1b")
            self.assertEqual(next(keys), "é")

    def test_unix_escape_preserves_buffered_typing_and_handles_eof(self):
        with (patch("sys.stdin", encoding="utf-8"),
              patch("select.select", return_value=([1], [], [])),
              patch("os.read", side_effect=[bytes([c]) for c in b"/cl\x1bhi\r\x1b["] + [b""])):
            keys = keyboard.unix_keys()
            self.assertEqual(self.submit(keys)[0], "hi")
            with self.assertRaises(EOFError):
                next(keys)


class SessionTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(scratch_workspace())
        self.access = Access(root, (root,), (root,), root / "config.toml")
        self.directory = self.access.session_dir
        self.client = Mock(model=Model("url", "test", context_window=8192), history_tokens=estimate)
        self.client.diagnostics.secrets = ["hidden-key"]
        self.session = sessions.Session(self.access, self.client.diagnostics.secrets, automatic=False)
        self.addCleanup(self.session.reset)
        self.messages = [{"role": "system", "content": "private prompt"},
                         {"role": "user", "content": "hello"},
                         {"role": "assistant", "content": "hidden-key"}]

    def test_naming_uses_last_four_excerpts_in_order(self):
        history = [
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old reply"},
            {"role": "user", "content": "check stock"},
            {"role": "assistant", "content": "x" * 400},
            {"role": "user", "content": "which line?"},
            {"role": "user", "name": "tool_result", "content": "file contents"},
            {"role": "assistant", "content": "line 2"},
        ]
        self.client.complete.return_value = {"content": "stock"}
        self.assertEqual(sessions.suggest_name(self.client, history), "stock")
        prompt = self.client.complete.call_args.args[0]
        self.assertEqual(prompt[-1]["content"].splitlines(),
                         ["check stock", "x" * 300, "which line?", "line 2"])

    def test_failed_naming_redaction_collisions_and_permissions(self):
        self.client.complete.side_effect = OSError("offline")
        with patch("mundane.sessions.datetime") as clock:
            clock.now.return_value = datetime(2026, 4, 1, 12)
            first = self.session.save(self.messages, client=self.client)
            self.session.reset()
            second = self.session.save(self.messages, client=self.client)
        self.assertEqual(first, "session-20260401-120000")
        self.assertEqual(second, first + "-1")
        self.assertNotIn("hidden-key", str(self.client.complete.call_args))
        self.assertEqual(self.session.load(self.client, first)[-1]["content"], "[redacted]")
        self.assertEqual(self.messages[-1]["content"], "hidden-key")
        for check in (self.access.check_read, self.access.check_write):
            with self.assertRaises(PermissionError):
                check(f".mundane-llm-tools/{first}.json")

    def test_text_parts_repeated_calls_and_structural_labels_round_trip(self):
        self.client.diagnostics.secrets += ["user", "function", "tool"]
        self.client.complete.return_value = {"content": "stock"}
        call = {"id": "same", "type": "function",
                "function": {"name": "read_file", "arguments": '{"path":"hidden-key"}'}}
        parts = [{"type": "text", "text": "Checking "}, {"type": "text", "text": "hidden-key"}]
        self.messages[2:2] = [
            {"role": "assistant", "content": parts, "tool_calls": [call, call]},
            {"role": "tool", "tool_call_id": "same", "content": "first"},
            {"role": "tool", "tool_call_id": "same", "content": "second"},
            {"role": "user", "name": "tool_result", "content": "hidden-key"},
        ]
        name = self.session.save(self.messages, client=self.client)
        history = self.session.load(self.client, name)
        self.assertNotIn("hidden-key", str(history))
        self.assertNotIn("hidden-key", str(self.client.complete.call_args))
        self.assertEqual(history[0]["role"], "user")
        self.assertEqual(history[1]["content"], "Checking [redacted]")
        self.assertEqual(history[1]["tool_calls"][0]["type"], "function")
        self.assertEqual([m["content"] for m in history[2:4]], ["first", "second"])
        self.assertEqual(history[4]["name"], "tool_result")
        self.assertIs(self.messages[2]["content"], parts)
        self.assertFalse(snapshots.valid_history(history[:2] + history[3:]))
        del self.messages[3]
        with self.assertRaises(ValueError):
            self.session.save(self.messages, client=self.client)
        self.client.complete.assert_called_once()
        self.assertEqual(list(dict(self.session.choices())), [name])

    def test_legacy_and_current_snapshots_follow_the_active_model_protocol(self):
        call = dict(id="read", type="function", function=dict(name="read_file", arguments="{}"))
        self.messages[2:2] = [dict(role="assistant", content=None, tool_calls=[call]),
                              dict(role="tool", tool_call_id="read", content="evidence")]
        name = self.session.save(self.messages, name="current")
        info = self.session.info
        legacy = self.directory / "legacy-20260101-000000.json"
        legacy.write_bytes((self.session.root / info.id / info.context).read_bytes())
        delegated = Mock()
        delegated.model.translator = self.client.model
        for source in (legacy.stem, name):
            with self.subTest(source=source):
                rendered = self.session.load(delegated, source)
                self.assertEqual(rendered[1]["content"], "Called read_file {}")
                self.assertEqual(rendered[2]["content"], "Tool result for read_file:\nevidence")
                native = self.session.load(self.client, source)
                self.assertEqual(native[1]["tool_calls"], [call])

    def test_out_of_order_results_match_one_call_each(self):
        calls = [dict(id=key, type="function", function=dict(name=name, arguments="{}"))
                 for key, name in (("a", "first"), ("b", "second"), ("a", "third"))]
        history = [dict(role="assistant", content=None, tool_calls=calls),
                   *(dict(role="tool", tool_call_id=key, content="ok") for key in "baa"),
                   dict(role="assistant", content="done")]
        self.assertTrue(snapshots.valid_history(history))
        rendered = snapshots.text_history(history)
        self.assertEqual([m["content"] for m in rendered[1:4]],
                         [f"Tool result for {name}:\nok" for name in ("second", "first", "third")])
        for invalid in ("b", [], None):
            history[3]["tool_call_id"] = invalid
            self.assertFalse(snapshots.valid_history(history))

    def test_unencodable_or_unsupported_history_fails_before_naming(self):
        for content in ("\ud800", [{"type": "text", "text": 42}]):
            self.messages[-1]["content"] = content
            with self.assertRaises(ValueError):
                self.session.save(self.messages, client=self.client)
        self.client.complete.assert_not_called()
        self.assertFalse(self.directory.exists())

    def test_partial_save_removes_only_the_new_snapshot(self):
        self.client.complete.return_value = {"content": "stock"}
        clock = self.enterContext(patch("mundane.sessions.datetime"))
        clock.now.return_value = datetime(2026, 4, 1, 12)
        first = self.session.save(self.messages, client=self.client)
        folder = self.session.root / self.session.info.id
        original = folder / self.session.info.context
        before = original.read_bytes()

        def failing_open(*args, **kwargs):
            stream = open(*args, **kwargs)
            write = stream.write

            def partial(data):
                write(data[:10])
                raise failure

            stream.write = partial
            return stream

        for failure in (OSError("disk full"), KeyboardInterrupt()):
            with self.subTest(failure=failure), patch("mundane.session_store.open", failing_open):
                with self.assertRaises(type(failure)):
                    self.session.save(self.messages, client=self.client)
                self.assertEqual(list(folder.glob("context*.json")), [original])
                self.assertEqual(self.session.info.name, first)
                self.assertEqual(original.read_bytes(), before)

    def test_invalid_session_or_failed_compaction_keeps_history(self):
        self.directory.mkdir()
        name = "example-20260401-120000"
        path = self.directory / (name + ".json")
        before = list(self.messages)
        malformed = [{"role": "assistant", "content": None, "tool_calls": [{}]}]
        self.assertFalse(snapshots.valid_history(malformed))
        for history in (self.messages, [], malformed, [{"role": "assistant", "tool_calls": [1]}],
                        [{"role": "assistant", "content": "\ud800"}],
                        [{"role": "tool", "content": "x"}, self.messages[-1]]):
            path.write_text(json.dumps({"version": 1, "messages": history}), encoding="utf-8")
            with self.assertRaises(ValueError):
                commands.run("/load " + name, self.client, self.messages, {}, self.session)
            self.assertEqual(self.messages, before)
        with self.assertRaises(ValueError):
            self.session.load(self.client, "../" + name)
        self.client.complete.return_value = {"content": ""}
        with self.assertRaises(RuntimeError):
            commands.run("/compact", self.client, self.messages, {}, self.session)
        self.assertEqual(self.messages, before)

    def test_retry_after_interrupted_compaction_adopts_summary_before_saving(self):
        self.messages[-1]["content"] = "Long answer. " * 100
        self.session.save(self.messages, name="notes")
        self.client.complete.return_value = {"content": "Brief recap with hidden-key"}
        with (patch.object(self.session, "finish_publication", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            commands.run("/compact", self.client, self.messages, {}, self.session)
        with self.assertRaisesRegex(ValueError, "Retry the save"):
            self.session.sent("Next")
        self.messages[0] = {"role": "system", "content": "Updated tools"}
        self.session.save(self.messages)
        self.assertEqual(self.messages[0]["content"], "Updated tools")
        self.assertIn("Brief recap with hidden-key", self.messages[1]["content"])
        stored, = self.session.load(self.client, "notes")
        self.assertIn("Brief recap with [redacted]", stored["content"])

    def test_no_save_or_load_through_directory_link(self):
        other = self.directory.parent / "other"
        other.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(other), str(self.directory))
        else:
            self.directory.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.session.save(self.messages, client=self.client)
        with self.assertRaises(ValueError):
            self.session.load(self.client, "stock-20260401-120000")
        self.client.complete.assert_not_called()
        self.assertEqual(list(other.iterdir()), [])

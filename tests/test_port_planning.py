"""Exercise planning decisions with scripted developer and model turns."""

import unittest
from pathlib import PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock

from mundane.access import Access
from mundane.port.planning import plan, proposal
from mundane.port.submissions import SubmitPlan


CORE = dict(id="core", description="Port records", sources=["src/r.h", "src/r.cpp"],
            targets=["dst/Record.java"])
APP = dict(id="app", description="Use records", sources=["src/main.cpp"],
           targets=["dst/Main.java", "dst/build.gradle"], depends=["core"])


class PortPlanningTests(unittest.TestCase):
    def setUp(self):
        self.record = SimpleNamespace(state={}, commands={}, save=Mock())
        self.scope(PurePosixPath("/projects"))
        self.output = []
        self.turn = Mock()

    def scope(self, root):
        self.record.source = root / "src"
        self.record.target = root / "dst"
        grants = (self.record.source, self.record.target)
        self.record.workspace = SimpleNamespace(access=Access(root, grants, (), None))

    def dialogue(self, *replies, dry_run=False):
        ask = Mock(side_effect=replies)

        def turn(prompt, task):
            return proposal(self.record, self.turn(prompt, task))

        return plan(self.record, turn, ask, self.output.append, dry_run=dry_run)

    def test_interrupted_clarification_dry_run_and_resume(self):
        self.turn.side_effect = [{"question": "Keep IDs?"},
                                 {"components": [APP, CORE], "gaps": ["Check locale."],
                                  "decisions": ["Use records."]}]
        with self.assertRaises(KeyboardInterrupt):
            self.dialogue("Port to Java", "", KeyboardInterrupt)
        state = self.record.state
        self.assertEqual(state["question"], "Keep IDs?")
        self.assertEqual(state["tests"], "extend")
        self.assertFalse(self.dialogue("Yes", "order core app", "exclude core", "approve", dry_run=True))
        self.assertEqual(self.turn.call_count, 2)
        self.assertIn("Keep IDs? Yes", self.turn.call_args.args[1])
        self.assertIn("Move core before app", self.output[0])
        self.assertIn("src/r.h, src/r.cpp", self.output[-1])
        self.assertIn("dst/build.gradle", self.output[-1])
        self.assertIn("requires excluded", self.output[-1])
        self.assertIn("Check locale.", state["gaps"])
        self.assertEqual([c["id"] for c in state["components"]], ["core", "app"])
        self.assertTrue(state["components"][0]["excluded"])
        self.assertTrue(self.dialogue("include core", "yes"))
        self.assertEqual(state["gaps"], ["Check locale."])
        self.assertIn("Use records.", state["decisions"])
        self.assertEqual(self.turn.call_count, 2)

    def test_invalid_graph_and_order_block_approval_until_revision(self):
        broken = CORE | {"depends": ["app", "unknown"]}
        self.turn.side_effect = [{"components": [broken, APP]},
                                 {"components": [CORE, APP]}]
        self.assertTrue(self.dialogue("Port", "port", "order app app", "approve",
                                      "revise Group both record files into core", "approve"))
        self.assertIn("Dependency cycle", self.output[0])
        self.assertIn("missing component unknown", self.output[0])
        self.assertIn("every ID", self.output[1])
        self.assertIn("Resolve the plan errors", "\n".join(self.output))
        self.assertIn("Group both record files", self.turn.call_args.args[1])
        self.assertEqual(self.record.state["tests"], "port")
        self.assertEqual(self.record.state["gaps"], [])

    def test_exclusion_shows_indirectly_affected_components(self):
        window = APP | {"id": "window", "depends": ["app"]}
        self.turn.return_value = {"components": [CORE, APP, window]}
        self.assertFalse(self.dialogue("Port", "", "exclude core", "save", dry_run=True))
        self.assertIn("app requires excluded component core", self.output[-1])
        self.assertIn("window requires app", self.output[-1])
        self.assertTrue(self.dialogue("include core", "approve"))
        self.assertEqual(self.record.state["gaps"], [])

    def test_untrusted_proposal_cannot_set_progress_or_approval(self):
        item = CORE | {"status": "done", "excluded": True}
        tool = SubmitPlan(self.record)
        for args in ({"question": "One? Two?"}, {"question": "Keep IDs?\x1b[2J"}, {"components": [item]},
                     {"components": [CORE], "approved": True, "mode": "unattended"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                tool.execute(None, tool.validate(args))
            self.assertIsNone(tool.result)
        self.turn.return_value = {"components": [CORE]}
        with self.assertRaises(EOFError):
            self.dialogue("Port", "none", EOFError)
        state = self.record.state
        self.assertEqual(state["tests"], "none")
        self.assertNotIn("approved", state)
        self.assertNotIn("mode", state)
        self.assertFalse(state["components"][0]["excluded"])
        self.assertEqual(state["components"][0]["status"], "pending")

    def test_invalid_replacement_leaves_saved_plan_intact(self):
        self.turn.side_effect = [{"components": [CORE]},
                                 {"components": [CORE, CORE]}]
        with self.assertRaisesRegex(ValueError, "unique short ID"):
            self.dialogue("Port", "", "revise Regroup")
        self.assertEqual(len(self.record.state["components"]), 1)
        self.assertEqual(self.record.state["revision_request"], "Regroup")
        self.assertTrue(self.record.save.called)

    def test_changing_test_strategy_updates_the_approved_file_list(self):
        with_tests = CORE | {"targets": [*CORE["targets"], "dst/Test.java"]}
        self.turn.side_effect = [{"components": [with_tests]},
                                 {"components": [CORE]}]
        self.assertTrue(self.dialogue("Port", "", "tests none", "approve"))
        self.assertEqual(self.record.state["components"][0]["targets"], CORE["targets"])
        self.assertIn("leave test creation", self.turn.call_args.args[1])

    def test_plan_and_validation_distinguish_readable_trees(self):
        root = PureWindowsPath("D:/checkout")
        self.scope(root)
        src, dst = root / "old tree/ui", root / "new tree/qt"
        self.record.source, self.record.target = src, dst
        self.record.workspace.access = Access(root, (src, dst), (), None)
        item = CORE | dict(sources=["old tree/ui/edit.cpp"], targets=["new tree/qt/test.cpp"])
        wrong = item | dict(sources=item["sources"] + item["targets"])
        with self.assertRaisesRegex(ValueError, "Invalid sources path 'new tree/qt/test.cpp' in core"):
            proposal(self.record, {"components": [wrong]})
        self.turn.return_value = {"components": [item]}
        self.assertFalse(self.dialogue("Port the dialog", "", "save", dry_run=True))
        self.assertIn("only old tree/ui/ paths in sources", self.turn.call_args.args[1])
        self.assertIn("only new tree/qt/ paths in targets", self.turn.call_args.args[1])
        self.assertEqual(self.record.state["components"][0]["sources"], item["sources"])
        self.assertNotIn("approved", self.record.state)

    def test_wrap_only_description_whitespace(self):
        def parse(**fields):
            return proposal(self.record, {"components": [CORE | fields]})

        plan = parse(description="Port the\r\n\tdialog")
        self.assertEqual(plan["components"][0]["description"], "Port the dialog")
        for value in (None, {}, "\t\n", "bad\x00text"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "description"):
                parse(description=value)
        with self.assertRaisesRegex(ValueError, "sources"):
            parse(sources=["src/wrapped\nname"])

    def test_missing_paths_name_the_required_field_and_root(self):
        for field, root in (("sources", "src"), ("targets", "dst")):
            item = CORE | {field: []}
            with self.subTest(field=field), self.assertRaisesRegex(
                    ValueError, f"core needs a nonempty '{field}' array .*'{root}/'"):
                proposal(self.record, {"components": [item]})

    def test_wrong_tree_never_switches_direction_or_approves(self):
        wrong = CORE | dict(targets=["src/r.h"])
        self.turn.return_value = {"components": [wrong]}
        with self.assertRaisesRegex(ValueError, "Invalid targets path .*must start with 'dst/'"):
            self.dialogue("Port", "", "approve")
        self.assertEqual(self.turn.call_count, 1)
        self.assertNotIn("components", self.record.state)
        self.assertNotIn("approved", self.record.state)

    def test_project_and_scope_checks_with_both_host_path_flavors(self):
        for root in (PureWindowsPath("C:/work"), PurePosixPath("/work")):
            self.scope(root)
            for name in ("src/direct", "dst/../src/secrets", "dst/.git/config", "dst/",
                         "dst/.mundane-llm-tools/data", "/dst/root", "dst\\file", "C:/dst/file", "dst"):
                with self.subTest(root=root, path=name), self.assertRaises(ValueError):
                    proposal(self.record, {"components": [CORE | {"targets": [name]}]})
            proposal(self.record, {"components": [CORE]})
            grants = (root / "src/sub", root / "dst")
            self.record.workspace.access = Access(root, grants, (), None)
            with self.assertRaises(ValueError):
                proposal(self.record, {"components": [CORE]})

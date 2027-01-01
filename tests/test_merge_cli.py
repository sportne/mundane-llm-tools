"""Exercise the same Merge command on local and isolated SSH workspaces."""

import io
import json
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import running_provider
from mundane.__main__ import main
from scratch import scratch_workspace
from test_ssh import LOCAL


class MergeCliTests(unittest.TestCase):
    def test_blank_target_rejected_before_setup(self):
        for args in (["--text", "Update units", "--target", ""],
                     ["--worker", "--open", "a" * 32, "--item", "1", "--draft", "--target", "   "]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()) as err, patch("mundane.__main__.load") as load:
                self.assertEqual(main(["merge", *args]), 1)
                self.assertIn("--target cannot be blank", err.getvalue())
                load.assert_not_called()

    def test_incompatible_fields_are_named_before_connecting(self):
        for mode, field in (("--active", "--destination"), ("--active", "--target"), ("--text", "--source")):
            args = ["merge", "--worker", mode, *(["change"] if mode == "--text" else []), field, "work"]
            with self.subTest(args=args), redirect_stderr(io.StringIO()) as err, patch("mundane.__main__.load") as load:
                self.assertEqual(main(args), 1)
                self.assertIn(f"{field} cannot be used with {mode}", err.getvalue())
                load.assert_not_called()

    def test_empty_stdin_names_the_missing_patch(self):
        root = self.enterContext(scratch_workspace())
        provider = self.enterContext(running_provider([]))
        config = provider.write_config(root)
        with patch("sys.stdin", io.StringIO("\n")), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["merge", "--config", str(config), "--workspace", str(root), "--patch", "-"]), 1)
        self.assertIn("No patch received on stdin", err.getvalue())

    def test_check_reports_only_requested_result_and_exit_status(self):
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=LOCAL))
        self.enterContext(patch("mundane.merge.cli.approve_check", return_value=True))
        root = self.enterContext(scratch_workspace())
        provider = self.enterContext(running_provider([{"text": "Plan details"}] * 2))
        commands = {"verify": "print('verified')", "fail": "print('failure'); raise SystemExit(2)"}
        config = provider.write_config(root, access='[worker]\ntype="ssh"\nhost="fixture"\n' + "".join(
            f"[commands.{name}]\ndescription=\"Run check\"\nmerge=\"ask\"\nargv={json.dumps([sys.executable, '-I', '-c', script])}\n" for name, script in commands.items()))

        def run(*args, expected=0):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main([*base, *args]), expected, err.getvalue())
            self.assertNotIn("--resume", err.getvalue())
            return out.getvalue()

        for remote in (False, True):
            with self.subTest(ssh=remote):
                base = ["merge", "--config", str(config), "--workspace", str(root)]
                if remote:
                    base.append("--worker")
                plan = run("--text", "Review this behavior.", "--instructions", "Preserve local units.")
                key = re.search(r"\[([a-f0-9]{32})\]", plan)[1]
                self.assertIn("verified", run("--open", key, "--check", "verify"))
                failure = run("--open", key, "--check", "fail", expected=1)
                self.assertIn("failed (exit 2)", failure)
                self.assertIn("failure", failure)
                self.assertNotIn("verified", failure)
                self.assertNotIn("Plan details", failure)
                self.assertNotIn("Preserve local units.", failure)
                history = run("--open", key)
                self.assertIn("verified", history)
                self.assertIn("failure", history)
                self.assertIn("Plan details", history)
                self.assertIn("Preserve local units.", history)

    def test_noninteractive_checks_require_manual_request_and_allow(self):
        root = self.enterContext(scratch_workspace())
        provider = self.enterContext(running_provider([{"text": "Plan details"}]))
        argv = [sys.executable, "-I", "-c", "open('runs','a').write('x')"]
        config = provider.write_config(root, access="".join(
            f'[commands.{policy}_suite]\ndescription="Record run"\nmerge="{policy}"\nargv={json.dumps(argv)}\n'
            for policy in ("ask", "allow", "deny")))
        base = ["merge", "--config", str(config), "--workspace", str(root)]
        self.enterContext(patch("sys.stdin", io.StringIO()))

        def run(*options, expected=0):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main([*base, *options]), expected, err.getvalue())
            return out.getvalue()

        plan = run("--text", "Review this behavior.")
        base.extend(["--open", re.search(r"\[([a-f0-9]{32})\]", plan)[1]])
        run()
        run("--check", "ask_suite", expected=1)
        run("--check", "deny_suite", expected=1)
        self.assertFalse((root / "runs").exists())
        run("--check", "allow_suite")
        self.assertIn("allow_suite", run())
        self.assertEqual((root / "runs").read_text(), "x")

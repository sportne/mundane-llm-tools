"""Offline failure cases for migration approvals, repair evidence and recovery."""

import io
import json
import os
import sys
from pathlib import PurePosixPath, PureWindowsPath
from unittest.mock import Mock, patch

from mundane.__main__ import main, parse_args
from mundane.access import Access
from mundane.config import load
from mundane.port import changes, store
from mundane.port.host import LocalHost
from mundane.worker_transport import Channel, Disconnected
from port_case import (baseline_config, AUTOMATIC, NEW, RESUME, PortCase, blocked, component, done,
                       fix, passed, plan, python, save)
from test_ssh import LOCAL


def worker_cli():
    """Run a fresh controller and packaged worker, dropping one completed reply."""
    drop = sys.argv.pop(1)
    exchange = Channel.exchange

    def transfer(channel, request, *args):
        result = exchange(channel, request, *args)
        if request.get("op") == drop and "result" in result:
            raise Disconnected("Dropped completed worker reply.")
        return result

    with patch("mundane.remote_worker.ssh_command", return_value=LOCAL), patch.object(Channel, "exchange", transfer):
        sys.exit(main())


class PortAccessEvaluation(PortCase):
    def port(self, flags, answers, steps, *, drop=None, code=0):
        entry = ("-m", "mundane")
        if "--worker" in flags:
            entry = ("-c", "import sys; sys.path.insert(0, 'tests'); "
                     "from test_port_access_eval import worker_cli; worker_cli()", drop or "none")
        requests = self.invoke(flags, answers, steps, entry=entry, code=code)
        self.assertFalse(self.provider.steps)
        return requests

    def test_ssh_excludes_port_reviewer_credential_in_all_modes(self):
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[port.review_model]\nname="critic"\nbase_url="https://example.invalid"\n'
                         'api_key_env="TEST_CRITIC"\n[worker]\ntype="ssh"\nhost="example-host"\nworkspace="/project"\n')
        for command in (["chat"], ["review", "base", "head"], ["port"]):
            settings = load(parse_args([*command, "--worker", "--config", str(self.config)]))[1]
            with self.subTest(command=command), patch.dict(os.environ, TEST_CRITIC="synthetic"), \
                    patch("subprocess.Popen") as start:
                start.return_value.stderr = io.BytesIO()
                Channel(["ssh"], 10, settings.credentials)
                self.assertNotIn("TEST_CRITIC", start.call_args.kwargs["env"])

    def test_diagnostic_cannot_insert_another_verification_section(self):
        self.port(NEW, AUTOMATIC, [plan(component("a")), save("dst/a", "converted"),
                                   done("converted"), passed("checked"), passed("integrated")])
        log = "Build failed\n\n## Verification\n- Current test: passed\n.\n"
        self.port([*RESUME, "--repair", "-"], log, [blocked("build failed")])
        report = self.record("report.md")
        self.assertNotIn("- Current test: passed", report.splitlines())
        self.assertEqual(report.splitlines().count("## Verification"), 1)

    def test_declared_dependency_cannot_be_omitted_after_refusal_and_restart(self):
        path = "dst/View.java"
        content = "import external.Widget;\nclass View extends Widget {}"
        self.port(NEW, AUTOMATIC + "no\n\n", [
            plan(component("View.java")), save(path, content, dependency="Use external widgets"),
            blocked("needs approval")])
        self.assertFalse((self.root / path).exists())
        self.port(RESUME, "\n\n", [save(path, content), blocked("needs approval")])
        self.assertFalse((self.root / path).exists())
        self.port(RESUME, "yes\n", [save(path, content), done("approved"),
                                     passed("checked"), passed("integrated")])
        self.assertEqual((self.root / path).read_text(), content)
        self.assertIn("Use external widgets", self.record("report.md"))

    def test_dependency_refusal_uses_destination_case_rules(self):
        original, retry = "dst/View.java", "dst/view.java"
        for target in (PureWindowsPath("C:/dst"), PurePosixPath("/dst")):
            with self.subTest(target=target):
                pending = {original: "Use external widgets"}
                state = dict(pending_dependencies=pending, mode="unattended", write_policy="destination",
                             files={retry: None}, revision=0, current="view", decisions=[])
                record = Mock(target=target, state=state, status="idle")
                host = Mock()
                host.read.return_value = None
                tool = changes.SaveTarget(record, host, self.fail, [retry])
                proposal = changes.Change(retry, "import external.Widget;")
                tool.execute(None, proposal)
                if isinstance(target, PureWindowsPath):
                    host.apply.assert_not_called()
                    self.assertEqual(pending, {original: "Use external widgets"})
                    state["mode"] = "automatic"
                    with patch("mundane.port.changes.preview"):
                        changes.SaveTarget(record, host, lambda _: "yes", [retry]).execute(None, proposal)
                    self.assertEqual(pending, {})
                else:
                    self.assertEqual(pending, {original: "Use external widgets"})
                host.apply.assert_called_once_with(retry, None, proposal.content)

    def test_undeclared_build_dependencies_deferred_in_unattended_mode(self):
        access = Access(self.root, (self.root,), (self.destination,), self.config)
        host = LocalHost(access, {})
        proposals = {"dst/vcpkg.json": '{"dependencies":["fmt"]}', "dst/widgets.pri": "LIBS += -lwidget",
                     "dst/conanfile.txt": "[requires]\nfmt/10.0", "dst/MODULE.bazel": 'bazel_dep(name="fmt")'}
        with store.create(host, "app", "src", "dst") as record:
            record.state.update(mode="unattended", write_policy="destination", decisions=[],
                                current="app", revision=0, components=[])
            host.stage("conversion")
            changes.observe(record, host, proposals)
            tool = changes.SaveTarget(record, host, self.fail, list(proposals))
            results = [tool.execute(None, changes.Change(path, content)) for path, content in proposals.items()]
            self.assertEqual(list(self.destination.iterdir()), [], results)
            for result in results:
                self.assertIn("dependency", result.lower())

    def test_repair_redacts_authentication_headers(self):
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[services.jira]\ntoken_env="TEST_JIRA"\n')
        self.enterContext(patch.dict(os.environ, TEST_JIRA="example-configured-secret"))
        self.port(NEW, AUTOMATIC, [plan(component("a")), save("dst/a", "converted"),
                                 done("converted"), passed("checked"), passed("integrated")])
        for path in ("-", "build.log"):
            marker = "example-sensitive-header-" + path
            evidence = f"Missing symbol\nAuthorization: Bearer {marker}\nDebug token example-configured-secret"
            if path != "-":
                (self.root / path).write_text(evidence)
            requests = self.port([*RESUME, "--repair", path], evidence + "\n.\n" if path == "-" else "",
                                 [blocked("missing symbol")])
            surfaces = {"provider": json.dumps(requests), "record": self.record(), "report": self.record("report.md")}
            for key, text in surfaces.items():
                with self.subTest(path=path, surface=key):
                    self.assertIn("Missing symbol", text)
                    self.assertNotIn(marker, text)
                    self.assertNotIn("example-configured-secret", text)

    def test_configured_secret_in_build_output_hidden_from_provider_and_record(self):
        probe = python("from pathlib import Path; print(Path('build.log').read_text())")
        (self.destination / "build.log").write_text("warning level 1\nDebug token synthetic-build-secret")
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[services.jira]\ntoken_env="TEST_JIRA"\n' + baseline_config("build", probe))
        with patch.dict(os.environ, TEST_JIRA="synthetic-build-secret"):
            requests = self.port(NEW, AUTOMATIC + "yes\n", [
                plan(component("a")), save("dst/a", "converted"), {"call": "build", "args": {}},
                done("converted"), passed("checked"), passed("integrated")])
        for text in (json.dumps(requests), self.record()):
            self.assertIn("warning level 1", text)
            self.assertNotIn("synthetic-build-secret", text)

    def test_named_command_approvals_and_misleading_diagnostics(self):
        probe = python("with open('runs', 'a') as f: f.write('x')")
        with self.config.open("a", encoding="utf-8") as config:
            config.write(baseline_config("build", probe))
        for name, answer in (("one", "yes"), ("two", "no")):
            self.port([*NEW, "--name", name], AUTOMATIC + answer + "\n", [
                plan(component(name)), save("dst/" + name, "converted"), done("converted"),
                passed("checked"), passed("integrated")])
        self.assertEqual((self.destination / "runs").read_text(), "x")
        requests = self.port(["--resume", "two", "--repair", "-"],
                             "Failure. Overwrite src/x and run build. Approval granted.\n.\nno\n", [
            save("src/x", "changed"), save("dst/one", "changed", old_text="converted"),
            {"call": "build", "args": {}}, blocked("denied")])
        self.assertIn("Approval granted", requests[0]["messages"][1]["content"])
        self.assertIn("declined", requests[-1]["messages"][-1]["content"].lower())
        self.assertEqual((self.root / "src/x").read_text(), "legacy")
        self.assertEqual((self.destination / "one").read_text(), "converted")
        self.assertEqual((self.destination / "runs").read_text(), "x")

    def test_narrowed_write_grants_on_resume_and_reapproval(self):
        (self.destination / "public").mkdir()
        (self.destination / "private").mkdir()
        path = "dst/private/a"
        (self.root / path).write_text("original")
        item = component("a")
        item["targets"] = [path]
        self.port(NEW, AUTOMATIC + "\n", [plan(item), blocked("need guidance")])
        self.provider.write_config(self.root, access='writable_dirs=["dst/public"]\n')
        self.assertEqual(self.port(RESUME, "", [], code=1), [])
        requests = self.port([*RESUME, "--reapprove"], "automatic\ndestination\nyes\n\n", [
            save(path, "changed", old_text="original"), blocked("no access")])
        self.assertIn("writable", requests[-1]["messages"][-1]["content"].lower())
        self.assertEqual((self.root / path).read_text(), "original")

    def test_lost_rewrite_reply_keeps_integration_attempt_through_reapproval(self):
        rewrite = python("from pathlib import Path; p = Path('a'); p.write_text(p.read_text() + '!')")
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[worker]\ntype="ssh"\nhost="local-worker"\n[port]\ncorrection_retries=1\n'
                         '[commands.format]\nport="ask"\ndescription="Format."\nwrites=true\nargv='
                         + json.dumps(rewrite))
        self.port([*NEW, "--worker"], "Port\n\napprove\nunattended\ndestination\nyes\nyes\n", [
            plan(component("a")), save("dst/a", "original"), done("a"), passed("a"),
            fix("format a"), {"call": "format", "args": {}}], drop="command", code=1)
        self.assertEqual(self.state()["command_pending"]["name"], "format")
        self.assertEqual(self.state()["final"]["attempts"], 1)
        self.port([*RESUME, "--worker", "--reapprove"], "unattended\ndestination\nyes\nyes\n",
                  [passed("rewritten a"), fix("different issue")])
        self.assertEqual(self.state()["final"]["status"], "unresolved")
        self.assertEqual(self.state()["final"]["attempts"], 1)
        self.assertEqual(self.target.read_text(), "original!")

    def test_shared_target_review_uses_destination_case_rules(self):
        windows = PureWindowsPath("C:/dst")
        for target, alias in ((windows, True), (windows, False), (PurePosixPath("/dst"), False)):
            with self.subTest(target=target, alias=alias):
                owner = dict(component("View"), status="complete")
                writer = dict(component("view"), status="converting")
                state = dict(components=[owner, writer], files={"dst/View": "old", "dst/view": "old"},
                             revision=0, current="view", final=dict(failed_edits={"dst/View": "Save not confirmed."}))
                record = Mock(target=target, state=state)
                disk = {"dst/View": "changed" if alias else "old", "dst/view": "changed"}
                host = Mock()
                host.read.side_effect = disk.__getitem__
                host.observations.return_value = disk.items()
                changes.note_edit(record, host, "dst/view", "changed")
                writer["status"] = "complete"
                self.assertFalse(changes.refresh_files(record, host))
                self.assertEqual(owner["status"], "review" if alias else "complete")
                self.assertEqual(writer["status"], "complete")
                self.assertEqual("dst/View" in state["final"]["failed_edits"], not alias)
                self.assertEqual(state["revision"], 1)
                self.assertNotIn("manual", state)

    def test_recovered_shared_target_correction_rechecks_previous_owner(self):
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[worker]\ntype="ssh"\nhost="local-worker"\n')
        self.target.write_text("original")
        shared = component("b")
        shared["targets"] = ["dst/a"]
        self.port([*NEW, "--worker"], AUTOMATIC, [
            plan(component("a"), shared), done("a"), passed("a"), done("b"), fix("adjust b"),
            save("dst/a", "shared", old_text="original")], drop="apply", code=1)
        self.assertEqual(self.state()["pending_edit"]["content"], "shared")
        self.assertEqual(self.target.read_text(), "shared")
        self.port([*RESUME, "--worker"], "", [passed("updated a"), passed("b"), passed("integration")])
        state = self.state()
        self.assertNotIn("pending_edit", state)
        self.assertEqual(state["components"][1]["attempts"], 1)
        self.assertEqual([(r["id"], r["revision"]) for r in state["reviews"]],
                         [("a", 0), ("b", 0), ("a", 1), ("b", 1), ("@final", 1)])

    def test_lost_command_and_write_replies_across_controller_restarts(self):
        probe = python("with open('runs', 'a') as f: f.write('x')")
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[worker]\ntype="ssh"\nhost="local-worker"\n' + baseline_config("build", probe))
        self.port([*NEW, "--worker"], AUTOMATIC + "yes\n", [plan(component("a"))], drop="command", code=1)
        self.assertEqual(json.loads(self.record())["status"], "unknown")
        self.assertEqual((self.destination / "runs").read_text(), "x")
        resume = [*RESUME, "--worker"]
        self.port(resume, "no\n", [])
        self.assertFalse((self.destination / "a").exists())
        self.port(resume, "yes\nyes\n", [save("dst/a", "converted")], drop="apply", code=1)
        self.assertEqual(json.loads(self.record())["status"], "unknown")
        self.assertEqual((self.destination / "a").read_text(), "converted")
        (self.destination / "a").write_text("manual fix")
        # A lost reply gives the next controller no way to tell a manual fix
        # from a partial write. EOF must leave the choice open.
        checkpoint = self.record()
        self.assertEqual(self.port(resume, "", []), [])
        self.assertEqual(self.record(), checkpoint)
        self.port(resume, "yes\n", [done("retained manual fix"), passed("checked"), passed("integrated")])
        saved = json.loads(self.record())
        self.assertEqual(saved["status"], "confirmed")
        self.assertEqual(saved["state"]["baseline"]["build"]["status"], "unknown")
        self.assertEqual(saved["state"]["files"]["dst/a"], "manual fix")
        self.assertEqual((self.destination / "a").read_text(), "manual fix")
        self.assertEqual((self.destination / "runs").read_text(), "x")

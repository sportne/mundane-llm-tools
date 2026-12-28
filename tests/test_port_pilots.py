"""Replay two saved plans through the CLI using scripted model replies.

These pilots check migration behavior and actual files. No C++, Java or Qt
toolchain is invoked, so the report must keep verification marked unrun.
"""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import running_provider
from mundane.__main__ import main
from scratch import scratch_workspace


def read(path):
    return {"call": "read_file", "args": {"path": path}}


def save(path, content, **args):
    return {"call": "save_target", "args": dict(path=path, content=content, **args)}


def done(summary):
    return {"call": "submit_conversion", "args": dict(status="done", summary=summary)}


def blocked(summary):
    return {"call": "submit_conversion", "args": dict(status="blocked", summary=summary)}


def passed(evidence):
    return {"call": "submit_review", "args": dict(evidence=evidence, findings=[])}


def fix(issue):
    return {"call": "submit_review", "args": dict(evidence="Inspected files", findings=[dict(issue=issue)])}


def tools(request):
    return {tool["function"]["name"] for tool in request.get("tools", [])}


class PortPilots(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.provider = self.enterContext(running_provider([]))
        config = self.provider.write_config(self.root, access='writable_dirs=["dst"]\n')
        self.command = ["port", "--config", str(config), "--workspace", str(self.root)]

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="")

    def snapshot(self, project):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in (self.root / project).rglob("*") if p.is_file()}

    def report(self):
        path, = (self.root / ".mundane-llm-tools/ports").glob("*/report.md")
        return path.read_text(encoding="utf-8")

    def invoke(self, steps, answers, *args):
        before = len(self.provider.requests)
        self.provider.steps.extend(steps)
        output, errors = io.StringIO(), io.StringIO()
        with (patch("sys.stdin", io.StringIO(answers)), redirect_stdout(output), redirect_stderr(errors)):
            code = main([*self.command, *args])
        self.assertEqual(code, 0, errors.getvalue())
        self.assertFalse(self.provider.steps, output.getvalue() + errors.getvalue())
        return self.provider.requests[before:]

    def dry_run(self, objective, components, edits=""):
        self.source = self.snapshot("src")
        target = self.snapshot("dst")
        steps = [read(path) for path in (*self.source, *target)]
        steps.append({"call": "submit_plan", "args": {"components": components}})
        requests = self.invoke(steps, f"{objective}\nextend\n{edits}save\n",
                               "--name", "pilot", "--source", "src", "--target", "dst", "--dry-run")
        for request in requests:
            self.assertTrue({"save_target", "run_check"}.isdisjoint(tools(request)))
        self.assertEqual(self.snapshot("src"), self.source)
        self.assertEqual(self.snapshot("dst"), target)
        self.assertIn(objective, self.report())

    def convert(self, steps):
        requests = self.invoke(steps, "approve\nautomatic\ndestination\nyes\nyes\n", "--resume", "pilot")
        self.assertIn("save_target", tools(requests[0]))
        for review in requests[-2:]:
            self.assertNotIn("save_target", tools(review))
            self.assertEqual([m["role"] for m in review["messages"]], ["system", "user"])
        self.assertEqual(self.snapshot("src"), self.source)
        self.assertIn("Current build: unrun", self.report())
        self.assertIn("Current test: unrun", self.report())

    def test_cpp_to_gradle_then_preserve_manual_edit_during_repair(self):
        self.write("src/account.h", "bool covers(unsigned balance, unsigned amount);\n")
        self.write("src/account.cpp", '#include "account.h"\n'
                   'bool covers(unsigned balance, unsigned amount) { return balance >= amount; }\n')
        self.write("src/account_test.cpp", '#include <gtest/gtest.h>\n#include "account.h"\n'
                   'TEST(Account, Exact) { EXPECT_TRUE(covers(50, 50)); }\n')
        build = "dst/build.gradle"
        original = "plugins { id 'java' }\nrepositories { mavenCentral() }\n"
        self.write(build, original)
        java = "dst/src/main/java/Account.java"
        test = "dst/src/test/java/AccountTest.java"
        component = dict(id="account", description="Port unsigned coverage and its Google Test",
                         sources=["src/account.h", "src/account.cpp", "src/account_test.cpp"],
                         targets=[java, test, build])
        self.dry_run("Port the C++20 account module into the Gradle project.", [component])
        gradle = original + "dependencies { testImplementation 'org.junit.jupiter:junit-jupiter:5.10.2' }\n" \
                            "test { useJUnitPlatform() }\n"
        code = "class Account { static boolean covers(long b, long n) { return b > n; } }\n"
        tests = ("import org.junit.jupiter.api.Test;\nimport static org.junit.jupiter.api.Assertions.*;\n"
                 "class AccountTest { @Test void exact() { assertTrue(Account.covers(50, 50)); } "
                 "@Test void over() { assertFalse(Account.covers(50, 51)); } }\n")
        self.convert([read("src/account.cpp"), save(java, code), save(test, tests),
                      save(build, gradle, old_text=original, dependency="Use JUnit Jupiter for existing tests"),
                      done("Created the account implementation and tests."),
                      passed("Account methods and tests present."),
                      passed("Account integrated with Gradle.")])
        self.assertEqual((self.root / build).read_text(), gradle)
        self.assertEqual((self.root / test).read_text(), tests)
        self.assertEqual((self.root / java).read_text(), code)
        self.assertIn("JUnit Jupiter", self.report())

        # Simulate an independent edit and an external test finding the missed equality case.
        manual = "// Input amounts are in cents.\n" + code
        self.write(java, manual)
        diagnostic = "AccountTest.exact FAILED: expected true but got false for 50, 50"
        self.write("test.log", diagnostic)
        repair = self.invoke([read(java), save(java, "b >= n", old_text="b > n"),
                              done("Reinstated the equality case."),
                              passed("Exact balance matches the C++ comparison.")],
                             "", "--resume", "pilot", "--repair", "test.log")
        self.assertIn(diagnostic, repair[0]["messages"][-1]["content"])
        self.assertIn("Input amounts are in cents", repair[1]["messages"][-1]["content"])
        self.assertEqual((self.root / java).read_text(), manual.replace("b > n", "b >= n"))
        self.assertEqual(self.snapshot("src"), self.source)
        self.assertIn("External change", self.report())
        self.assertIn("## Repairs", self.report())
        self.assertIn("Current test: unrun", self.report())

    def test_bx_dialog_to_qt_with_excluded_gantt_and_preserved_backend(self):
        self.write("src/dialog.uil", "object save : XmPushButton { callbacks { XmNactivateCallback = "
                   "procedure saveCallback(); }; };\n")
        self.write("src/dialog.cpp", "XtAddCallback(saveButton, XmNactivateCallback, saveCallback, backend);\n")
        self.write("src/callbacks.cpp", "void saveCallback(Widget, XtPointer data, XtPointer) "
                   "{ static_cast<Backend*>(data)->save(); }\n")
        self.write("src/gantt.cpp", "void selectTask(int id);\n")
        self.write("src/schedule.cpp", "void focusTask(int id) { selectTask(id); }\n")
        backend = "struct Backend { void save(); };\n"
        self.write("dst/backend.h", backend)
        cmake = "dst/CMakeLists.txt"
        original = "project(Schedule)\nfind_package(Qt6 REQUIRED COMPONENTS Widgets)\n"
        self.write(cmake, original)
        dialog = "dst/dialog.cpp"
        components = [
            dict(id="dialog", description="Connect the Save action to the existing backend",
                 sources=["src/dialog.uil", "src/dialog.cpp", "src/callbacks.cpp"], targets=[dialog, cmake]),
            dict(id="gantt", description="Migrate the custom chart", sources=["src/gantt.cpp"],
                 targets=["dst/gantt.cpp"]),
            dict(id="schedule", description="Preserve chart selection", sources=["src/schedule.cpp"],
                 targets=["dst/schedule.cpp"], depends=["gantt"]),
        ]
        self.dry_run("Move the BX dialog to Qt Widgets and retain the backend.", components, "exclude gantt\n")
        self.assertIn("schedule requires excluded component gantt", self.report())
        qt = ('#include "backend.h"\n#include <QPushButton>\n#include <QDialog>\n'
              'void addSave(QDialog *dialog, Backend *backend) {\n'
              '    auto save = new QPushButton("Save", dialog);\n'
              '    QObject::connect(save, &QPushButton::clicked, dialog, [backend]{ backend->save(); });\n}\n')
        project = original + "add_library(dialog STATIC dialog.cpp)\ntarget_link_libraries(dialog Qt6::Widgets)\n"
        self.convert([read("src/callbacks.cpp"), save(dialog, qt), save(cmake, project, old_text=original),
                      done("Wired Save and registered the dialog target."),
                      passed("Save calls the original backend."),
                      passed("Dialog ported. Chart selection remains unavailable.")])
        self.assertEqual(self.snapshot("dst"), {"dst/backend.h": backend.encode(), dialog: qt.encode(),
                                                cmake: project.encode()})
        self.assertIn("schedule requires excluded component gantt", self.report())
        self.assertIn("Chart selection remains unavailable", self.report())

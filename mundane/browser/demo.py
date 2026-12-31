"""Run a browser walkthrough with disposable files and scripted replies."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from ..access import Access
from ..client import Client
from ..config import Model
from ..interaction import pause, waiting
from ..prompts import CHAT, REVIEW, SUMMARY, PORT_PLAN, PORT_REVIEW, PORT_CHANGE
from ..sessions import Session
from .chat import Chat
from .server import serve


# Stand in for the service that normally answers network requests. This lets the Tools menu
# exercise its connection check without a Jira account.
class DemoJira:
    """Provide two real Jira tool definitions with an offline transport."""
    name = "jira"

    def fetch(self, route, params=None):
        with waiting("Checking simulated Jira"):
            pause(0.35)
        if route == "rest/api/2/myself":
            return {"key": "demo"}
        issue = {"key": "STOCK-42", "fields": {"summary": "Allow orders for the last item"}}
        if route == "rest/api/2/search":
            return {"total": 1, "issues": [issue]}
        return issue

    # The offline fixture has no private fields to redact.
    _request = fetch


# Choose a scripted reply from the conversation so the normal chat loop, tool calls and
# browser approvals still run. The demo needs no model server.
class DemoClient(Client):
    def list_models(self):
        return [{"id": self.model.name, "context_window": self.model.context_window, "capabilities": ["tools"]}]

    def _send(self, body, *, chat=False):
        messages = body["messages"]
        for message in messages:
            count = len(getattr(message, "images", ()))
            if count:
                noun = "image" if count == 1 else "images"
                return dict(role="assistant", content=f"Received {count} {noun}. "
                            "The scripted demo does not analyze images."), {}
        if self.role == "translator":
            text = messages[-1]["content"]
            if text.startswith("REQUEST: "):
                name, _, arguments = text.removeprefix("REQUEST: ").partition(" ")
                return call(messages, name, **json.loads(arguments))
            return dict(role="assistant", content="ANSWER"), {}

        if not body.get("tools") and not self.translator and messages[0]["content"].startswith(CHAT):
            return dict(role="assistant", content="I can discuss this example without reading or changing files."), {}

        # Let the same script exercise the real delegated chat loop. The
        # primary describes its request in text and receives named results.
        if self.translator and "stop" in body:
            messages = [dict(role="tool", content=m["content"].partition("\n")[2])
                        if m.get("name") == "tool_result" else m for m in messages]
            reply, usage = self.scripted(messages)
            if reply.get("tool_calls"):
                fn = reply["tool_calls"][0]["function"]
                text = f"REQUEST: {fn['name']} {fn['arguments']}"
            else:
                text = "ANSWER: " + reply["content"]
            return dict(role="assistant", content=text), usage
        return self.scripted(messages)

    def scripted(self, messages):
        prompt = messages[0]["content"]
        if prompt.startswith("Mundane Merge proposal."):
            request = json.loads(messages[-1]["content"])
            item = request["change"]
            if item.get("target") == "stock.py" and "available > requested" in item.get("current", ""):
                if item["kind"] == "conflict":
                    return call(messages, "propose_change", reason="Keep the inclusive comparison.",
                                resolutions=["    return available >= requested"])
                if "Reimplement equivalent behavior" in prompt:
                    return call(messages, "propose_change", reason="Use the local inventory comparison.",
                                behavior="Accept an order for all remaining units.", dependencies="No additional imports.",
                                preserve="Reject an order exceeding stock.", test="can_fulfill(5, 5) returns True.",
                                edits=[dict(old_text="available > requested", new_text="available >= requested")])
                return call(messages, "propose_change", reason="Allow ordering the last available unit.",
                            edits=[dict(old_text="available > requested", new_text="available >= requested")])
            return call(messages, "propose_change", reason="The demo only adapts the sample stock comparison.")
        if prompt.startswith("Mundane Merge analysis."):
            with waiting("Inspecting the sample inventory change"):
                pause(0.5)
            request = json.loads(messages[-1]["content"])
            if request["task"] == "ask":
                answer = "Try an order for all five available units. The inclusive comparison should accept it."
            elif "stock.py" in str(request["change"]):
                answer = "Check the exact-stock boundary in `test_stock.py`. An exclusive comparison can refuse the last unit."
            else:
                answer = "This scripted demo cannot assess this change. Compare the supplied evidence with the destination."
            return dict(role="assistant", content=answer), {}
        if prompt.startswith(REVIEW):
            return demo_review(messages)
        for stage in (PORT_PLAN, PORT_CHANGE, PORT_REVIEW):
            if prompt.startswith(stage):
                return demo_migration(stage, messages)
        if prompt == SUMMARY:
            with waiting("Summarizing the demo"):
                pause(0.7)
            return dict(role="assistant", content="Inventory check in stock.py compares stock to demand. "
                        "The test expects five units to fulfill an order for five."), {}
        question = next(m["content"] for m in reversed(messages) if m["role"] == "user").lower()
        if "jira" in question or "stock-42" in question:
            if messages[-1]["role"] == "user":
                return call(messages, "read_jira_issue", issue_key="STOCK-42")
            return dict(role="assistant", content="**Simulated Jira issue**\n\n" + messages[-1]["content"]), {}
        testing = "test" in question
        revert = "revert" in question or "undo" in question
        edit = revert or question.startswith(("fix", "edit", "apply", "please fix", "actually go ahead", "try again"))
        create = question.startswith(("create", "add a file", "write a file"))
        stock = any(word in question for word in ("stock", "fail", "five", "fix", "order", "bug", "updated file"))
        with waiting("Reading the question" if messages[-1]["role"] == "user" else "Preparing response"):
            pause(1.1)
        if messages[-1]["role"] == "user":
            name, args = "list_directory", {}
            if create:
                name = "write_file"
                args = {"path": "inventory.md", "content": "# Inventory\n\n"
                        "An order can use the last available unit.\n"
                        "Check this boundary in `test_stock.py`.\n"}
            elif edit:
                name = "edit_file"
                old, new = "available > requested", "available >= requested"
                args = {"path": "stock.py", "old_text": new if revert else old, "new_text": old if revert else new}
            elif testing or stock:
                name = "read_file"
                args = {"path": "inventory.md" if "inventory.md" in question else "test_stock.py" if testing else "stock.py"}
            elif "inventory.md" in question:
                name, args = "read_file", {"path": "inventory.md"}
            return call(messages, name, **args)
        result = messages[-1]["content"]
        if create or edit:
            if result.startswith("User declined"):
                answer = "The file is unchanged. Repeat the request to review a fresh proposal."
            elif result.startswith("Saved "):
                if create:
                    answer = "Created `inventory.md`. Ask **Show inventory.md** to read the new file."
                elif revert:
                    answer = "Restored the original comparison in `stock.py`."
                else:
                    answer = "The comparison now allows an exact match. Ask **Show stock.py** to check it or **Revert the fix** to review the reverse change."
            else:
                answer = result
        elif "inventory.md" in question or result.startswith("Tool error:"):
            answer = result
        elif testing:
            answer = """The test in `test_stock.py` covers the **exact-stock boundary**.

```python
assert can_fulfill(5, 5)
```

It expects an order to succeed when all five units are available. I'd also check one unit below and one unit above the requested amount."""
        elif stock and "available >= requested" in result:
            answer = "The comparison in `stock.py` allows exact matches.\n\n```python\nreturn available >= requested\n```"
        elif stock:
            answer = """The comparison in `stock.py:2` is **too strict**. It requires more units than the customer requested.

```python
return available > requested
```

| Available | Requested | Current result |
| --- | --- | --- |
| 4 | 5 | False |
| 5 | 5 | False |
| 6 | 5 | True |

Using `available >= requested` would allow an exact match."""
        else:
            answer = """This sample project checks whether a store can fulfill an order.

- `stock.py` defines the inventory check, `can_fulfill`.
- `test_stock.py` tests an order for the last five units.

Try asking **Why does the order fail?** or **What does the test cover?**

> This offline demo uses scripted responses. The workspace tool calls are real."""
        return dict(role="assistant", content=answer), {}


def call(messages, name, **args):
    request = dict(type="function", id=f"call_{len(messages)}",
                   function=dict(name=name, arguments=json.dumps(args)))
    return dict(role="assistant", content=None, tool_calls=[request]), {}


# Each tool result comes back as another message. Use that history to step through the diff,
# the implementation and the test before returning a report.
def demo_review(messages):
    with waiting("Reviewing the committed stock check"):
        pause(0.65)
    results = [m["content"] for m in messages if m["role"] == "tool"]
    if not results:
        return call(messages, "git_diff")
    if len(results) == 1:
        return call(messages, "git_read_file", revision="head", path="stock.py")
    if len(results) == 2:
        return call(messages, "git_read_file", revision="head", path="test_stock.py")
    answer = "No actionable findings in the stock comparison."
    if "return available > requested" in results[1]:
        answer = """The stock check now requires a spare unit. Customers can no longer buy the last item, so I recommend fixing this before merging.

### High · Exact-stock orders are rejected — `head:stock.py:2`

With five units in stock, `5 > 5` is false. The boundary test in `head:test_stock.py:3` expects that order to succeed.

**Suggested fix** — Restore the inclusive comparison.

```python
return available >= requested
```"""
    coverage = "\n\n## Coverage\n\nI read the committed patch, stock check and boundary test. I did not run the tests."
    return dict(role="assistant", content=answer + coverage), {}


def demo_migration(prompt, messages):
    pause(0.35)
    if prompt == PORT_PLAN:
        from ..port.planning import STRATEGIES
        requirements = json.loads(messages[-1]["content"].partition("\nRequirements: ")[2])
        parts = [dict(id="stock", description="Port the stock check", sources=["legacy/stock.py"],
                      targets=["target/stock.js"])]
        if requirements["tests"] != STRATEGIES["none"]:
            parts.append(dict(id="tests", description="Verify the exact-stock boundary", sources=["legacy/test_stock.py"],
                              targets=["target/test.js"], depends=["stock"]))
        return call(messages, "submit_plan", components=parts)
    if prompt == PORT_REVIEW:
        return call(messages, "submit_review", evidence="Scripted inventory review. No tests executed.", findings=[])
    if messages[-1]["role"] == "user":
        if '"id": "tests"' in messages[-1]["content"]:
            return call(messages, "save_target", path="target/test.js",
                        content="import { canFulfill } from './stock.js';\nconsole.assert(canFulfill(5, 5));\n")
        return call(messages, "save_target", path="target/stock.js",
                    content="export const canFulfill = (available, requested) => available >= requested;\n")
    return call(messages, "submit_conversion", status="done", summary=messages[-1]["content"])


def repository(project):
    """Divergent branches in a private repository, independent of the user's checkout."""
    from ..tools.git import find_git
    try:
        executable = find_git([project])
    except RuntimeError:
        return False
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        subprocess.run([executable, "-c", "user.name=Mundane Demo", "-c", "user.email=demo@example.invalid",
                        "-c", "core.hooksPath=" + str(project / ".git" / "no-hooks"), *args],
                       cwd=project, env=env, check=True, capture_output=True)

    git("init", "-q", "-b", "main", "--template=")
    stock = project / "stock.py"
    original = stock.read_text(encoding="utf-8")
    stock.write_text(original.replace(" > ", " >= "), encoding="utf-8")
    git("add", "stock.py", "test_stock.py")
    git("commit", "-qm", "Accept exact stock orders")
    git("branch", "baseline")
    # This file appears as a deletion only when comparing the two tips.
    git("switch", "-qc", "release")
    (project / "release-notes.md").write_text("Inventory release notes\n", encoding="utf-8")
    git("add", "release-notes.md")
    git("commit", "-qm", "Document the inventory release")
    git("switch", "-q", "main")
    stock.write_text(original, encoding="utf-8")
    git("add", "stock.py")
    git("commit", "-qm", "Tighten stock comparison")
    return True


def seed(access):
    """Give the sidebar real, disposable sessions that can be renamed or removed."""
    session = Session(access, [], automatic=False)
    messages = [{"role": "system", "content": ""}]
    try:
        for n in range(1, 121):
            question = f"Can we ship {n} units if exactly {n} are available?"
            answer = (f"For order **{n}**, the current comparison rejects an exact match. "
                      f"The expected result is `True` for `can_fulfill({n}, {n})`.")
            messages.extend([{"role": "user", "content": question}, {"role": "assistant", "content": answer}])
            session.completed(question, answer, messages)
        session.save(messages, name="long-conversation")
    finally:
        session.reset()

    for name, question, answer in [
        ("formatting", "Show me the stock review checklist.", """## Order processing

1. **Check the boundary**
   - [x] Inspect `stock.py`
   - [ ] Replace ~~strict~~ *exclusive* comparison with an inclusive one
2. **Verify the results**

| Available | Requested | Expected |
| ---: | ---: | :--- |
| 4 | 5 | Reject |
| 5 | 5 | Accept |

> Use the committed test to verify the expected behavior.
>
> See [Python comparisons](https://docs.python.org/3/library/stdtypes.html#comparisons).

---

```python
assert can_fulfill(5, 5)
```"""),
        ("inventory-overview", "What is in the inventory project?",
         "The inventory project has two files.\n\n- `stock.py` checks availability.\n"
         "- `test_stock.py` covers an order for the last five units."),
        ("stock-boundary", "Why does ordering the last five units fail?",
         "The comparison in `stock.py` rejects an exact match.\n\n```python\nreturn available > requested\n```\n\n"
         "An order for five with five available should pass. Check the boundary test in `test_stock.py`."),
    ]:
        messages = [{"role": "system", "content": ""}, {"role": "user", "content": question},
                    {"role": "assistant", "content": answer}]
        try:
            session.completed(question, answer, messages)
            session.save(messages, name=name)
        finally:
            session.reset()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--parallel-chats", action="store_true",
                        help="Allow two local read-only chats at once. Additional chats cannot edit files.")
    parser.add_argument("--port", action="store_true", help="Open only the disposable migration dashboard")
    parser.add_argument("--history", action="store_true", help="Demonstrate automatic recording")
    parser.add_argument("--verbose", action="store_true", help="Print queue, action, model and tool timings to stderr")
    args = parser.parse_args()
    if args.parallel_chats and args.port:
        parser.error("--parallel-chats requires chat without standalone --port")
    # Only this walkthrough needs the checkout's disposable workspace helper.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
    from scratch import scratch_workspace

    # The browser uses the regular server. Changes made during the walkthrough live in this
    # temporary workspace, which is removed on exit.
    with scratch_workspace() as root:
        from ..port.host import LocalHost
        from ..port import store
        from .migrations import Dashboard, details
        project = root if args.port else root / "inventory"
        source = project / "legacy"
        source.mkdir(parents=True)
        target = project / "target"
        target.mkdir()
        (source / "stock.py").write_text(
            "def can_fulfill(available, requested):\n    return available > requested\n", encoding="utf-8")
        (source / "test_stock.py").write_text(
            "from stock import can_fulfill\n\nassert can_fulfill(5, 5)\n", encoding="utf-8")
        client = DemoClient(Model("http://127.0.0.1", "Scripted demo"))
        access = Access(project, (project,), (target if args.port else project,), root / "demo.toml",
                        history_days=30 if args.history and not args.port else 0)
        host = LocalHost(access, {})
        with store.create(host, "Inventory", "legacy", "target") as record:
            record.state["objective"] = "Port the inventory check from Python to JavaScript."
            record.save()
            sample = details(record)
        if args.port:
            chat = Dashboard(client, host, {})
        else:
            # Chat edits a separate copy so it cannot change the scripted migration's source.
            for name in ("stock.py", "test_stock.py"):
                (project / name).write_bytes((source / name).read_bytes())
            has_git = repository(project)
            seed(access)
            from ..tools.jira import TOOLS
            jira = DemoJira()
            chat = Chat(client, access, extra_tools=[tool(jira) for tool in TOOLS], migrations=(host, {}))
            chat.info.update(simulated=True, demoGit=has_git)
        chat.info.update(demo=True, migration=sample)
        chat.diagnostics.verbose = args.verbose
        try:
            serve(chat, launch=not args.no_open, parallel=args.parallel_chats)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

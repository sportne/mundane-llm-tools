"""Run a fixed read workload offline, optionally compare saved pilot usage records.

Pass one events.jsonl per attempt. An adjacent estimate can simulate a common
prefix, but the old size-only journal cannot prove its contents were unchanged.
No path, file text, query or model output is included in the report.
"""

import json
import re
import statistics
import sys
from collections import deque
from pathlib import Path

from scratch import scratch_workspace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mundane.access import Access
from mundane.client import Client
from mundane.config import Model
from mundane.context import next_message, take_batch, transcript_bytes
from mundane.interaction import request_context
from mundane.tokens import calibrated_tokens, estimate
from mundane.tools.filesystem import Read, ReadFile


def replay(paths):
    rows = []
    for path in paths:
        events = [json.loads(line) for line in Path(path).read_text(encoding="utf8").splitlines()]
        previous = None
        sends = {e["n"]: e for e in events if e["kind"] == "send"}
        for event in events:
            if event["kind"] != "usage":
                continue
            sent = sends[event["n"]]
            raw, actual = sent["estimated_input"], event["inputs"]
            if sent["summary"]:
                previous = None
                continue
            same = previous and previous[0] + 1 == sent["n"] and raw >= previous[1]
            adjusted = calibrated_tokens(raw, previous[1], previous[2]) if same else raw
            rows.append((raw, adjusted, actual))
            previous = sent["n"], raw, actual
    for i, label in enumerate(("local", "simulated")):
        errors = [row[i] - row[2] for row in rows]
        print(label, dict(requests=len(rows), median_absolute_error=statistics.median(map(abs, errors)),
                          below_reported=sum(error < 0 for error in errors),
                          above_51000=sum(row[i] > 51000 for row in rows)))


class Scripted(Client):
    """Use ordinary history management. Always answer locally, including summaries."""

    summaries = 0

    def _send(self, body, *, chat=False):
        if request_context.get()["phase"] == "summary":
            self.summaries += 1
            return dict(role="assistant", content="Check the selected price and quantity."), {}
        return dict(role="assistant", content="Checked."), {}


def evidence_probe(batch_bytes):
    """Measure what reaches the summarizer, independent of what a model remembers."""
    groups = deque()
    for index, price in enumerate((80, 80, 95)):
        call = dict(id=str(index), type="function",
                    function=dict(name="read_file", arguments='{"path":"prices.py"}'))
        result = "x" * 4500 + f"\nprice = {price}\n" + "y" * 4500
        groups.append([dict(role="assistant", tool_calls=[call]),
                       dict(role="tool", tool_call_id=str(index), content=result)])
    batches = []
    while groups:
        batches.append(take_batch(groups, batch_bytes))
    return dict(batches=len(batches), escaped_bytes=sum(map(transcript_bytes, batches)),
                original=sum(b.count("price = 80") for b in batches),
                revised=sum(b.count("price = 95") for b in batches),
                references=sum(b.count("Same output as result") for b in batches))


def workload(radius):
    with scratch_workspace() as root:
        target = root / "sample.py"
        lines = [f"item_{n} = {n}  # unit price in cents" for n in range(1, 251)]
        target.write_text("\n".join(lines), encoding="utf8")
        access = Access(root, (root,), (), None)
        client = Scripted(Model("http://localhost", "offline", context_window=6000))
        tool = ReadFile()
        schemas = [tool.schema()]
        question = dict(role="user", content="Verify the price after my edit. Leave the file alone.")
        messages = [dict(role="system", content="Check the current file."), question]
        seen, retained = set(), set()
        repeated = lost = total = peak = 0
        # The second revision changes one line. The same range must be read again.
        for index, center in enumerate((80, 140, 170, 80, 80)):
            revision = int(index == 4)
            if revision:
                lines[79] = "item_80 = 555"
                target.write_text("\n".join(lines), encoding="utf8")
            args = Read(target.name, center - radius, center + radius)
            result = tool.execute(access, args)
            observed = {(revision, int(n)) for n in re.findall(r"^(\d+):", result, re.M)}
            assert (revision, center) in observed
            if revision:
                assert "80: item_80 = 555" in result and "80: item_80 = 80 " not in result
            total += len(observed)
            repeated += len(seen & observed)
            lost += len((seen - retained) & observed)
            seen.update(observed)
            call = dict(id=str(index), type="function",
                        function=dict(name=tool.name, arguments=json.dumps(vars(args))))
            messages.extend([dict(role="assistant", content=None, tool_calls=[call]),
                             dict(role="tool", tool_call_id=str(index), content=result)])
            peak = max(peak, estimate(messages, schemas))
            next_message(client, messages, schemas)
            assert question in messages and messages[-1]["content"] == result
            retained = set()
            for m in messages:
                if m["role"] == "tool":
                    version = int(m["tool_call_id"] == "4")
                    retained.update((version, int(n)) for n in re.findall(r"^(\d+):", m["content"], re.M))
        return dict(lines=total, repeated=repeated, repeated_after_removal=lost,
                    peak_estimate=peak, summaries=client.summaries, edited_value_verified=True)


if __name__ == "__main__":
    for size in (12000, 36000):
        print("summary transcript", size, evidence_probe(size))
    for name, radius in (("broad", 75), ("focused", 5)):
        print(name, workload(radius))
    if sys.argv[1:]:
        replay(sys.argv[1:])

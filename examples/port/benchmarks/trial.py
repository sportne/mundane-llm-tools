"""Run one synthetic case with a live model in .scratch/port-trials/<label>.

A uses chat. B uses port without corrections. C allows two corrections
and D adds a separate reviewer. The runner approves writes in the copied
target and records usage. Review the diff before running any checks.
"""

import argparse
import io
import json
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from mundane import client
from mundane.__main__ import main
from mundane.tokens import cache_stats


def model_table(config, name):
    with config.open("rb") as stream:
        sections = tomllib.load(stream)
    allowed = {"name", "base_url", "api_key_env", "retries", "timeout_seconds",
               "max_output_tokens", "context_window", "reasoning_effort"}
    if set(sections) != {"model"} or not sections["model"].keys() <= allowed:
        raise ValueError("Supply only [model], using api_key_env for credentials.")
    if sections["model"].get("retries") != 0:
        raise ValueError("Set retries=0 for measured requests.")
    lines = [f"[{name}]"]
    for key, value in sections["model"].items():
        lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def copy_fixture(source, out):
    for tree in ("legacy", "target"):
        for path in (source / tree).rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                if b"\r\n" in data and b"\n" in data.replace(b"\r\n", b""):
                    raise ValueError(f"Mixed line endings in fixture: {path}")
        shutil.copytree(source / tree, out / tree, dirs_exist_ok=True)


def run(case, variant, config, label, reviewer=None, *, translator=None, interval=0, seconds=900,
        requests=36, tokens=180000):
    if not label.isascii() or not label.replace("-", "").isalnum():
        raise ValueError("Use a new letters/digits/hyphens label.")
    if (variant == "D") != bool(reviewer):
        raise ValueError("Supply --reviewer only for D, where it is required.")
    settings = model_table(config, "model")
    settings += """
[access]
readable_dirs = ["legacy", "target"]
writable_dirs = ["target"]
write_approval = "never"
"""
    settings += f'\n[port]\ncorrection_retries={0 if variant == "B" else 2}\n'
    if reviewer:
        settings += model_table(reviewer, "port.review_model")
    if translator:
        settings += model_table(translator, "translator")
    sections = tomllib.loads(settings)
    out = ROOT / ".scratch" / "port-trials" / label
    out.mkdir(parents=True)
    # Chat respects Git ignores. Without a separate repo the parent's .scratch
    # rule makes both fixture directories appear empty to discovery tools.
    subprocess.run(["git", "init", "--quiet"], cwd=out, check=True)
    source = HERE / case
    if case == "settlement":
        copy_fixture(HERE / "account", out)
    copy_fixture(source, out)
    objective = (source / "task.txt").read_text(encoding="utf-8").strip()
    path = out / "trial.toml"
    path.write_text(settings, encoding="utf-8")
    args = ["--config", str(path), "--workspace", str(out)]
    if variant == "A":
        args = ["chat", *args]
    else:
        args = ["port", *args, "--source", "legacy", "--target", "target", "--name", "trial"]
    start = time.monotonic()
    stats = dict(case=case, variant=variant, model=sections["model"]["name"], requests=0,
                 tokens=0, approvals=0, status="interrupted")
    if reviewer:
        stats["reviewer"] = sections["port"]["review_model"]["name"]
    if translator:
        stats["translator"] = sections["translator"]["name"]
    send = client.send
    usages = []
    next_request = start
    stats["limits"] = dict(interval=interval, seconds=seconds, requests=requests, tokens=tokens)

    def measured(*args, **kwargs):
        """Count primary, translator and reviewer requests at the shared HTTP boundary.

        Limits apply before each request. The last response can exceed the
        token or time budget, and missing provider counts remain unknown.
        """
        nonlocal next_request
        if (stats["requests"] >= requests or stats["tokens"] >= tokens
                or max(next_request, time.monotonic()) - start >= seconds):
            raise RuntimeError("Trial budget reached.")
        time.sleep(max(0, next_request - time.monotonic()))
        next_request = time.monotonic() + interval
        stats["requests"] += 1
        try:
            result = send(*args, **kwargs)
        except Exception:
            stats["usage_incomplete"] = True
            raise
        if result.get("choices") and isinstance(result["choices"][0], dict):
            reason = result["choices"][0].get("finish_reason")
            if reason not in (None, "stop", "tool_calls"):
                stats["stop_reason"] = reason if reason in ("length", "content_filter") else "other"
        usage = result.get("usage")
        usages.append(usage)
        count = usage.get("total_tokens") if isinstance(usage, dict) else None
        if type(count) is int:
            stats["tokens"] += count
        else:
            stats["usage_incomplete"] = True
        return result

    def answer(prompt):
        for prefix, reply in (("Describe the migration", objective), ("Tests [", "extend"),
                              ("Plan (approve", "approve"), ("Mode [", "automatic"),
                              ("Write approval [", "destination"), ("Approve writes across", "yes"),
                              ("Give instructions to retry", "defer")):
            if prompt.startswith(prefix):
                if reply in ("approve", "yes"):
                    stats["approvals"] += 1
                if stats["approvals"] > 2:
                    break
                return reply
        print("Stopped at unplanned question:", prompt, file=sys.stderr)
        stats["status"] = "paused"
        raise EOFError

    print(out, flush=True)
    try:
        with (patch.object(client, "send", measured), patch("mundane.port.cli.ask", answer),
              patch("sys.stdin", io.StringIO(objective + "\n/exit\n"))):
            code = main(args)
        if stats["status"] != "paused":
            stats["status"] = "error" if code else "returned"
        return code
    finally:
        stats["cache"] = cache_stats(usages)
        stats["seconds"] = round(time.monotonic() - start, 2)
        (out / "usage.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
        print(stats, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["account", "dialog", "settlement"])
    parser.add_argument("variant", choices=["A", "B", "C", "D"])
    parser.add_argument("config", type=Path)
    parser.add_argument("label")
    parser.add_argument("--reviewer", type=Path)
    parser.add_argument("--translator", type=Path, help="Standalone model file for delegated calls")
    parser.add_argument("--interval", type=int, default=0, help="Minimum seconds between requests")
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--requests", type=int, default=36)
    parser.add_argument("--tokens", type=int, default=180000)
    sys.exit(run(**vars(parser.parse_args())))

"""Record optional timing information and JSON Lines traces for a CLI run.

Turn and round numbers connect model attempts to the tools they triggered.
Trace files are created exclusively at permitted paths. Redaction handles
known credentials and common authentication headers, but prompts, requested
paths and tool results can still contain private information.
"""

import json
import re
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from .access import within


def open_trace(access, name):
    path = Path(name)
    if path.is_absolute():
        if not within(path, access.workspace):
            raise PermissionError("Trace must be inside the workspace.")
        path = path.relative_to(access.workspace)
    target = access.check_write(path.as_posix())
    print("Warning: trace can contain source code and conversation text.", file=sys.stderr)
    if target.exists():
        raise FileExistsError("Trace file already exists.")
    return target.open("x", encoding="utf-8")


def redact(value, secrets, *, session=False):
    """Keep session labels and header examples. Mask configured credentials everywhere."""
    if isinstance(value, dict):
        return {k: redact(v, secrets, session=session) for k, v in value.items()
                if session or (k.lower() not in ("authorization", "private-token", "x-api-key")
                               and redact(k, secrets) == k)}
    if isinstance(value, list):
        return [redact(v, secrets, session=session) for v in value]
    if not isinstance(value, str):
        return value
    for secret in secrets:
        # Tool arguments and delegated requests can contain JSON inside text.
        if '"' in secret or "\\" in secret:
            value = value.replace(json.dumps(secret)[1:-1], "[redacted]")
        value = value.replace(secret, "[redacted]")
    if session:
        # A header match could consume the closing syntax of serialized arguments.
        return value
    return re.sub(r"(?i)\b(authorization|private-token|x-api-key)\s*:\s*[^\r\n]*",
                  "[redacted]", value)


class Diagnostics:
    def __init__(self, verbose=False, trace=None):
        self.verbose = verbose
        self.role_labels = False
        self.trace = trace
        self.secrets = []
        self.turn = 0
        self.round = 0

    def add_secret(self, value):
        # Sessions share this list. Mask a full credential before any shorter prefix.
        if value not in self.secrets:
            self.secrets.append(value)
            self.secrets.sort(key=len, reverse=True)

    def report(self, event, label, seconds=None, cache=None):
        """Timing summaries go only to stderr, never into a conversation or trace."""
        if self.verbose:
            duration = "" if seconds is None else f" ({seconds:.3f}s)"
            line = f"{event} {label}{duration}"
            if cache:
                line += (f" cached {cache['cached_tokens']}/{cache['input_tokens']} input tokens"
                         f" ({cache['hit_rate_pct']}%)")
            # A closed console must not interrupt a queued action or leave a
            # completed migration command waiting for reconciliation.
            if sys.stderr is not None:
                with suppress(OSError, ValueError):
                    sys.stderr.write(redact(line, self.secrets) + "\n")
                    sys.stderr.flush()

    @contextmanager
    def timed(self, event, label):
        if not self.verbose:
            yield
            return
        started = time.monotonic()
        try:
            yield
        finally:
            self.report(event, label, time.monotonic() - started)

    def record(self, event, label, *, seconds=None, **data):
        # A browser user can type arbitrary model IDs. Log the role instead.
        display = data.get("role", label) if self.role_labels else label
        self.report(event, display, seconds, data.get("cache"))
        if self.trace:
            entry = {"event": event, "name": label, "turn": self.turn, "round": self.round, **data}
            if seconds is not None:
                entry["seconds"] = round(seconds, 3)
            print(json.dumps(redact(entry, self.secrets)), file=self.trace, flush=True)

"""Give each test, demo or benchmark a disposable workspace in the checkout.

The enclosing directory holds temporary files from subprocesses, including
the local SSH worker. Keep it outside the workspace the tools can access.
"""

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


SCRATCH = Path(__file__).resolve().parents[1] / ".scratch"


@contextmanager
def scratch_workspace():
    """Remove only this run's directory, including on failure or Ctrl+C."""
    SCRATCH.mkdir(exist_ok=True)
    if SCRATCH.resolve(strict=True).parts != SCRATCH.parts:
        raise RuntimeError(f"Expected a local scratch directory at {SCRATCH}")

    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix="run-") as run:
        workspace = Path(run) / "work"
        workspace.mkdir()
        # Plain fixtures must not inherit the checkout's Git repository.
        with (
            patch.dict(os.environ, TMPDIR=run, TEMP=run, TMP=run, GIT_CEILING_DIRECTORIES=run),
            patch.object(tempfile, "tempdir", run),
        ):
            yield workspace

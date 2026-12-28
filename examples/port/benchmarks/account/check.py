"""Pass a reviewed target directory to compare Java and C++ account states.

The probes sample unsigned boundaries and check six steps per case.
Java also checks out-of-range inputs. With no target, verify that the
reference port passes and a deliberately broken comparison fails.
"""
import itertools
import os
import subprocess
import sys
import tempfile
from pathlib import Path

CASE = Path(__file__).resolve().parent
CHECKS = CASE / "checks"
MAX = 2**32 - 1
VALUES = [0, 1, 3, 2**31 - 1, 2**31, MAX - 1, MAX]


def run(*args, data=None):
    return subprocess.run(args, input=data, text=True, stdout=subprocess.PIPE,
                          check=True, timeout=90).stdout.splitlines()


def compare(target):
    source = CASE / "legacy"
    contract = CASE / "target/src/main/java/ledger/Ledger.java"
    cases = list(itertools.product(VALUES, [0, 1, MAX], VALUES, VALUES))
    data = "".join("%d %d %d %d\n" % case for case in cases)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        probe = root / ("reference.exe" if os.name == "nt" else "reference")
        run("g++", "-std=c++20", "-I", source, source / "account.cpp",
            CHECKS / "probe.cpp", "-o", probe)
        expected = run(probe, data=data)
        if len(expected) != 6 * len(cases):
            raise ValueError("Incomplete reference output")

        def score(path):
            run("javac", "-proc:none", "-d", root, contract, path, CHECKS / "Probe.java")
            results = run("java", "-cp", root, "Probe", data=data)
            if len(results) != len(expected):
                raise ValueError("Unexpected number of output rows")
            failures = [i for i, (x, y) in enumerate(zip(results, expected)) if x != y]
            print(f"{len(results) - len(failures)}/{len(results)} matching states, range checks passed")
            if failures:
                i = failures[0]
                print("First mismatch", cases[i // 6], "step", i % 6 + 1,
                      "expected", expected[i], "got", results[i])
            return not failures

        if target:
            return score(target / "src/main/java/ledger/Account.java")
        control = CHECKS / "Account.java"
        if not score(control):
            raise ValueError("Positive control failed")
        bad = root / "Account.java"
        bad.write_text(control.read_text().replace("amount > Math.min", "amount >= Math.min"))
        return not score(bad)


if __name__ == "__main__":
    os.environ.pop("GEMINI_API_KEY", None)
    sys.exit(0 if compare(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None) else 1)

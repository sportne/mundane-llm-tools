"""Pass a reviewed target directory to compare Java and C++ after each operation.

A fixed seed makes the first mismatch reproducible across runs. With no
target, check that the C++ trace repeats and detects a late settlement.
"""
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAX = 2**32 - 1


def commands():
    rng = random.Random(127)
    values = [0, 1, 3, 7, 9, 19, 50, 2**31, MAX - 1, MAX]
    for _ in range(40):
        yield "N 0 0 0 0 0 0"
        for i in range(1, 5):
            yield f"O {i} 0 0 {rng.choice(values)} {rng.choice(values)} 0"
        for p in (9, 1, 7, 4, 6, 2):
            yield f"S {p} {rng.randint(1, 4)} {rng.randint(1, 4)} {rng.choice(values)} 0 {rng.randrange(4)}"
        for _ in range(50):
            op = rng.choice("COXDFDKSPSA")
            ident = rng.randint(1, 9 if op in "SK" else 4)
            x = rng.randint(1, 4) if op == "S" else rng.randrange(2)
            y = rng.randint(1, 4)
            days = rng.randint(-1, 2 if op == "A" else 6)
            yield f"{op} {ident} {x} {y} {rng.choice(values)} {rng.choice(values)} {days}"
        yield "A 0 0 0 0 0 7"


def run(*args, data=None):
    return subprocess.run(args, text=True, input=data, stdout=subprocess.PIPE,
                          timeout=90, check=True).stdout.splitlines()


def compare(target):
    lines = list(commands())
    data = "\n".join(lines) + "\n"
    legacy = HERE / "legacy"
    checks = HERE / "checks"
    account = HERE.parent / "account"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        exe = root / ("trace.exe" if os.name == "nt" else "trace")

        def native(book):
            run("g++", "-std=c++20", "-I", legacy, "-I", account / "legacy",
                account / "legacy/account.cpp",
                book, checks / "trace.cpp", "-o", exe)
            return run(exe, data=data)

        expected = native(legacy / "book.cpp")
        if len(expected) != len(lines):
            raise RuntimeError("Incomplete C++ trace")
        if target:
            api = HERE / "target/src/main/java/ledger"
            src = target / "src/main/java/ledger"
            run("javac", "-proc:none", "-d", root, account / "target/src/main/java/ledger/Ledger.java",
                api / "Settlement.java",
                src / "Account.java", src / "Book.java", checks / "Trace.java")
            got = run("java", "-cp", root, "Trace", data=data)
        else:
            if native(legacy / "book.cpp") != expected:
                raise RuntimeError("Unstable C++ trace")
            wrong = root / "book.cpp"
            wrong.write_text((legacy / "book.cpp").read_text().replace(
                "entry.request.due > today", "entry.request.due >= today"))
            got = native(wrong)
        if len(got) != len(lines):
            raise RuntimeError("Incomplete candidate trace")
        failed = [i for i, pair in enumerate(zip(expected, got)) if pair[0] != pair[1]]
        print(len(lines) - len(failed), "of", len(lines), "settlement states matched")
        if failed:
            i = failed[0]
            print(i, lines[i], "expected", expected[i], "got", got[i])
        return not failed if target else bool(failed)


if __name__ == "__main__":
    os.environ.pop("GEMINI_API_KEY", None)
    sys.exit(0 if compare(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None) else 1)

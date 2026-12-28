"""Pass a reviewed target directory to test eight Qt interactions offscreen.

The fixture supplies the interface and tests. Visual fidelity needs a
separate review. With no target, verify that duplicate saves are caught.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CASE = Path(__file__).resolve().parent


def score(target, duplicate=False):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name in ("backend.h", "editdialog.h", "CMakeLists.txt"):
            shutil.copy(CASE / "target" / name, root)
        shutil.copy(CASE / "checks/test.cpp", root)
        implementation = root / "editdialog.cpp"
        shutil.copy(target / implementation.name, implementation)
        if (target / "editdialog.ui").exists():
            shutil.copy(target / "editdialog.ui", root)
        if duplicate:
            save = "backend.save(value);"
            implementation.write_text(implementation.read_text().replace(save, save + save))
        for command in (["cmake", "-S", ".", "-B", "build", "-G", "Ninja"],
                        ["cmake", "--build", "build"]):
            subprocess.run(command, cwd=root, check=True, timeout=180)
        exe = root / "build" / ("editor_tests.exe" if os.name == "nt" else "editor_tests")
        return subprocess.run([exe], cwd=root, timeout=30).returncode


if __name__ == "__main__":
    os.environ.pop("GEMINI_API_KEY", None)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    if len(sys.argv) > 1:
        sys.exit(score(Path(sys.argv[1]).resolve()))
    if score(CASE / "checks") != 0 or score(CASE / "checks", duplicate=True) != 4:
        sys.exit("Expected a clean control and four duplicate-save failures.")

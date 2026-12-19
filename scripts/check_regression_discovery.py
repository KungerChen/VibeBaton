"""Exercise direct discovery in a two-module fixture. Never run the project's full suite."""
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def check(root: Path) -> None:
    source = Path(__file__).resolve().parents[1]
    for rel in ("pyproject.toml", "conftest.py", "tests/__init__.py", "tests/_regression/__init__.py",
                "scripts/regression_discovery.py", "src/vibebaton/regression_commands.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / rel, root / rel)
    (root / "scripts/run_wsl_regression.py").write_text(
        "import sys\nif sys.argv[1:] == ['--standalone']: sys.exit(7)\nsys.exit(8)\n")
    marker = root / "ran"
    for name in ("a", "b"):
        (root / f"tests/test_{name}.py").write_text(
            "import unittest\nfrom pathlib import Path\nclass Local(unittest.TestCase):\n"
            "    def test_ok(self):\n        (Path(__file__).parents[1] / 'ran').touch()\n")

    def verify(args, code, *, cwd=root, collect=False):
        marker.unlink(missing_ok=True)
        proc = subprocess.run([sys.executable, "-B", "-m", *args.split()], cwd=cwd, capture_output=True,
                              env=dict(os.environ, PYTEST_ADDOPTS="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"))
        if proc.returncode != code or marker.exists() != (code == 0 and not collect):
            raise AssertionError((args, proc.returncode, proc.stdout[-500:], proc.stderr[-500:]))

    for args in ("unittest", "unittest tests", "unittest discover -s tests", "unittest discover -s tests -t .",
                 "unittest discover -s tests -p test_*.py", "unittest tests.test_a tests.test_b"):
        verify(args, 7)
    verify("unittest discover", 7, cwd=root / "tests")
    verify(f"unittest discover -s {root.name}/tests", 7, cwd=root.parent)
    verify("unittest discover -s tests -p test_a.py", 0)
    verify("unittest discover -s tests -k ok", 0)
    verify("unittest tests.test_a.Local.test_ok", 0)
    print("unittest discovery and targeted cases passed")
    if not find_spec("pytest"):
        print("pytest not installed, skipped pytest CLI checks")
        return
    for args in ("pytest", "pytest tests -q", "pytest tests/test_a.py tests/test_b.py"):
        verify(args, 7)
    verify("pytest", 7, cwd=root / "tests")
    verify(f"pytest {root.name}/tests", 7, cwd=root.parent)
    verify("pytest -x", 2)
    verify("pytest tests/test_a.py::Local::test_ok", 0)
    verify("pytest --import-mode=importlib test_a.py", 0, cwd=root / "tests")
    verify("pytest -k ok", 0)
    verify("pytest --collect-only", 0, collect=True)
    print("pytest discovery, unsupported options, collection and targeted cases passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory) / "repo")

"""scripts/run_tests_parallel.py: summary lines, exit code, rechecks of failed modules and the early stop."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_tests_parallel.py"

PASS = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n"
SKIP = "import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('x')\n    def test_s(self): pass\n    def test_a(self): pass\n"
FAIL = "import unittest\nclass T(unittest.TestCase):\n    def test_f(self): self.fail('boom')\n"
# Fails the first time it runs in this tree, passes afterwards.
FLAKY = (
    "import unittest\nfrom pathlib import Path\n"
    "MARK = Path(__file__).with_name('flaky.mark')\n"
    "class T(unittest.TestCase):\n"
    "    def test_once(self):\n"
    "        if not MARK.exists():\n"
    "            MARK.touch()\n"
    "            self.fail('first run')\n"
)
# Fails its first two runs in this tree: in the pool and on the recheck that follows at once.
FAILS_TWICE = (
    "import unittest\nfrom pathlib import Path\n"
    "RUNS = Path(__file__).with_name('twice.runs')\n"
    "class T(unittest.TestCase):\n"
    "    def test_third_time(self):\n"
    "        runs = len(RUNS.read_text()) if RUNS.exists() else 0\n"
    "        RUNS.write_text('x' * (runs + 1))\n"
    "        if runs < 2:\n"
    "            self.fail(f'run {runs + 1}')\n"
)
# Leaves a file behind when it runs.
RECORD = (
    "import unittest\nfrom pathlib import Path\n"
    "class T(unittest.TestCase):\n"
    "    def test_a(self):\n"
    "        Path(__file__).with_name('later.ran').touch()\n"
)
# The script starts the largest files first.
PADDING = "#" + "x" * 2000 + "\n"


class RunTestsParallelTests(unittest.TestCase):
    def run_script(self, modules: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "tests").mkdir()
        for name, source in modules.items():
            (root / "tests" / f"{name}.py").write_text(source, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root), "-j", "2", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows deletes restored empty environment variables")
    def test_inherited_empty_git_config_does_not_break_later_git_commands(self) -> None:
        module = """import os, subprocess, unittest
from unittest.mock import patch

class TestGit(unittest.TestCase):
    def test_probe(self):
        with patch.dict(os.environ):
            pass
        subprocess.run(["git", "init", "-q"], check=True)
"""
        inherited = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "audit.empty", "GIT_CONFIG_VALUE_0": ""}
        with patch.dict(os.environ, inherited):
            result = self.run_script({"test_git": module})
            self.assertEqual(os.environ["GIT_CONFIG_COUNT"], "1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_suite_cannot_pass_a_gate(self) -> None:
        result = self.run_script({})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No test_*.py modules found", result.stderr)

    def test_all_passing_prints_unittest_style_totals(self) -> None:
        result = self.run_script({"test_one": PASS, "test_two": SKIP})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertRegex(result.stdout, r"(?m)^Ran 4 tests in [\d.]+s$")
        self.assertRegex(result.stdout, r"(?m)^OK \(skipped=1\)$")

    def test_a_module_that_fails_again_alone_fails_the_run(self) -> None:
        result = self.run_script({"test_one": PASS, "test_bad": FAIL})
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED: test_bad.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^FAILED \(modules=1\)$")
        self.assertIn("boom", result.stdout)

    def test_a_module_that_passes_on_its_solo_retry_is_reported_as_flaky(self) -> None:
        result = self.run_script({"test_one": PASS, "test_flaky": FLAKY})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("FLAKY: test_flaky.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^OK \(flaky=1\)$")
        self.assertRegex(result.stdout, r"(?m)^Ran 3 tests in [\d.]+s$")

    def test_no_retry_keeps_the_first_failure(self) -> None:
        result = self.run_script({"test_flaky": FLAKY}, "--no-retry")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED: test_flaky.py", result.stdout)

    def test_a_confirmed_failure_stops_modules_that_have_not_started(self) -> None:
        # One job at a time, largest file first: the failing module runs before the other one starts.
        result = self.run_script({"test_first": FAIL + PADDING, "test_later": RECORD}, "-j", "1")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED: test_first.py", result.stdout)
        self.assertIn("NOT RUN: test_later.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^FAILED \(modules=1, not_run=1\)$")
        self.assertFalse(self.ran_marker(result).exists(), result.stdout)

    def test_keep_going_runs_every_module_after_a_failure(self) -> None:
        result = self.run_script({"test_first": FAIL + PADDING, "test_later": RECORD}, "-j", "1", "--keep-going")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertRegex(result.stdout, r"(?m)^FAILED \(modules=1\)$")
        self.assertTrue(self.ran_marker(result).exists(), result.stdout)

    def test_a_module_that_only_passes_alone_is_flaky_and_the_rest_still_runs(self) -> None:
        result = self.run_script({"test_first": FAILS_TWICE + PADDING, "test_later": RECORD}, "-j", "1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("FLAKY: test_first.py", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^OK \(flaky=1\)$")
        self.assertTrue(self.ran_marker(result).exists(), result.stdout)

    def ran_marker(self, result: subprocess.CompletedProcess[str]) -> Path:
        root = Path(result.args[result.args.index("--root") + 1])
        return root / "tests" / "later.ran"


if __name__ == "__main__":
    unittest.main()

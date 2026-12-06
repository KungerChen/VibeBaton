"""scripts/run_tests_parallel.py: summary lines, exit code, and one solo retry of failed modules."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()

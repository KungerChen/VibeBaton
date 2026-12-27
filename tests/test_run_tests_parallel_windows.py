"""Windows-only tests for scripts/run_tests_parallel.py."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.test_run_tests_parallel import SCRIPT, module_tree


@unittest.skipUnless(sys.platform == "win32", "Windows deletes restored empty environment variables")
class RunTestsParallelWindowsTests(unittest.TestCase):
    def test_inherited_empty_git_config_does_not_break_later_git_commands(self) -> None:
        module = """import os, subprocess, unittest
from unittest.mock import patch

class TestGit(unittest.TestCase):
    def test_probe(self):
        with patch.dict(os.environ):
            pass
        subprocess.run(["git", "init", "-q"], check=True)
"""
        root = module_tree(self, {"test_git": module})
        inherited = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "audit.empty", "GIT_CONFIG_VALUE_0": ""}
        with patch.dict(os.environ, inherited):
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--root", str(root), "-j", "2"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(os.environ["GIT_CONFIG_COUNT"], "1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()

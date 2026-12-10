from __future__ import annotations

import sys
import unittest
from unittest.mock import patch

from tests import process_tree_probe


class ProcessTreeProbeTests(unittest.TestCase):
    def test_blocked_termination_skips_with_the_reason(self) -> None:
        with patch.object(process_tree_probe, "process_tree_kill_blocked", return_value="Access denied"):
            with self.assertRaises(unittest.SkipTest) as raised:
                process_tree_probe.require_process_tree_kill(self)
        self.assertIn("host gate", str(raised.exception))
        self.assertIn("Access denied", str(raised.exception))

    def test_termination_that_works_does_not_skip(self) -> None:
        with patch.object(process_tree_probe, "process_tree_kill_blocked", return_value=None):
            process_tree_probe.require_process_tree_kill(self)

    @unittest.skipUnless(sys.platform == "win32", "the probe only runs taskkill on Windows")
    def test_probe_stops_its_child_or_names_why(self) -> None:
        process_tree_probe.process_tree_kill_blocked.cache_clear()
        reason = process_tree_probe.process_tree_kill_blocked()
        self.assertTrue(reason is None or "taskkill" in reason, reason)


if __name__ == "__main__":
    unittest.main()

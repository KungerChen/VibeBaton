"""Briefing counts for advisory plan-lint reports."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from vibebaton.db import StateStore
from vibebaton.report import derive_briefing


class TestBriefingPlanLintCounts(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = StateStore(self.repo / "state.sqlite")
        self.run_id = self.store.create_run(self.repo, self.repo / "rfc.md", run_id="run-plan-lint")

    def _cursor(self) -> dict[str, int | float]:
        last = self.store.get_events(self.run_id, limit=1)[-1]
        return {"event_id": last["id"], "at": last["created_at"]}

    def _log_report(self, payload: dict[str, Any]) -> None:
        self.store.log_event(self.run_id, "plan_lint_reported", actor="engine", payload=payload)

    def test_latest_report_sets_warning_count_and_lint_events_are_not_other(self) -> None:
        cursor = self._cursor()
        self._log_report({"counts": {"warning": 3, "info": 1, "undetermined": 0}})
        self._log_report({"counts": {"warning": 1, "info": 0, "undetermined": 0}})
        self.store.log_event(self.run_id, "plan_lint_failed", actor="engine", message="lint failed")

        digest, = derive_briefing(self.store, cursor)["runs"]

        self.assertEqual(digest["counts"]["plan_lint_warnings"], 1)
        self.assertEqual(digest["counts"]["other"], 0)

    def test_run_without_lint_events_keeps_warnings_zero_and_other_count(self) -> None:
        cursor = self._cursor()
        self.store.log_event(self.run_id, "role_completed", actor="engine", message="telemetry")

        digest, = derive_briefing(self.store, cursor)["runs"]

        self.assertEqual(digest["counts"]["plan_lint_warnings"], 0)
        self.assertEqual(digest["counts"]["other"], 1)

    def test_warning_count_falls_back_to_warning_findings(self) -> None:
        cursor = self._cursor()
        self._log_report({"findings": [
            {"severity": "warning", "code": "first"},
            {"severity": "info", "code": "second"},
            {"severity": "warning", "code": "third"},
        ]})

        digest, = derive_briefing(self.store, cursor)["runs"]

        self.assertEqual(digest["counts"]["plan_lint_warnings"], 2)
        self.assertEqual(digest["counts"]["other"], 0)


if __name__ == "__main__":
    unittest.main()

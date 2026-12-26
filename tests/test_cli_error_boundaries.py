"""CLI error boundary tests for `baton resolve` and `baton status`."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli, mcp_server
from vibebaton.db import ActiveRunError, StateStore
from vibebaton.schemas import RunStatus


class TestCliErrorBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.rfc = self.repo / "00_RFC.md"
        self.rfc.write_text("# RFC\n", encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")

    def _run_cli(self, *argv: str) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([*argv])
        return code, out.getvalue(), err.getvalue()

    def _create_run(self, status: RunStatus) -> str:
        run_id = self.store.create_run(self.repo, self.rfc)
        self.store.update_run_status(run_id, status)
        return run_id

    def test_resolve_resume_on_archived_paused_run_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.PAUSED)
        self.store.archive_run(run_id, reason="Archived before resume")

        code, out, err = self._run_cli(
            "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve", "--resume",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)
        self.assertIn("ARCHIVED", err)

    def test_resolve_resume_on_paused_run_with_active_executor_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.PAUSED)
        token = self.store.claim_run_execution(run_id)
        self.addCleanup(self.store.release_run_execution, run_id, token)

        with patch.object(mcp_server, "_EXECUTOR_EXIT_WAIT_SEC", 0.05):
            code, out, err = self._run_cli(
                "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve", "--resume",
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

    def test_resolve_record_human_decision_on_archived_run_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.WAITING_HUMAN)
        self.store.archive_run(run_id, reason="Archived before decision")

        code, out, err = self._run_cli(
            "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)
        self.assertIn("ARCHIVED", err)

    def test_resolve_record_human_decision_on_active_run_error_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.WAITING_HUMAN)

        with patch.object(StateStore, "record_human_decision", side_effect=ActiveRunError("Run is locked")):
            code, out, err = self._run_cli(
                "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "reject",
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)
        self.assertIn("Run is locked", err)

    def test_status_missing_explicit_run_id_returns_error_exit_1(self) -> None:
        for extra in ((), ("--json",)):
            with self.subTest(extra=extra):
                code, out, err = self._run_cli(
                    "status", "--repo", str(self.repo), "--run-id", "run-does-not-exist", *extra,
                )
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("[error] Run not found: run-does-not-exist", err)

    def test_status_without_runs_keeps_text_and_outputs_valid_json(self) -> None:
        code, out, err = self._run_cli("status", "--repo", str(self.repo))
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "No runs recorded yet.")
        self.assertEqual(err, "")

        code_json, out_json, err_json = self._run_cli("status", "--repo", str(self.repo), "--json")
        self.assertEqual(code_json, 0)
        self.assertEqual(err_json, "")
        payload = json.loads(out_json)
        self.assertIsNone(payload["run"])
        self.assertEqual(payload["milestones"], [])
        self.assertEqual(payload["tasks"], [])
        self.assertIsInstance(payload["quotas"], list)


if __name__ == "__main__":
    unittest.main()

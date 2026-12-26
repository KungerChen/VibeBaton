"""Check that synchronous final approval finishes before sending its response."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton import web_server
from vibebaton.schemas import RunStatus


class TestSyncApprovalLifecycle(GuidedApiTestCase):
    def test_sync_lineage_approval_releases_executor_before_sending_success(self) -> None:
        with all_ready_host():
            status, body = self._post("/api/runs/start", {
                "rfc_markdown": "# RFC\n\nImplement the requested change.\n",
                "launch_request_id": "sync-approval-lifecycle",
            })
        self.assertEqual(status, 201, body)
        run_id = fx.legacy_sample(self.store, body["run_id"])
        _git(self.repo, "checkout", "-q", f"baton/runs/{run_id}")
        (self.repo / "feature.txt").write_text("Approved feature\n", encoding="utf-8")
        _git(self.repo, "add", "--", "feature.txt")
        _git(self.repo, "commit", "-q", "-m", "Complete the requested change")
        result_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "main")
        self.store.set_run_result_sha(run_id, result_sha)
        self.store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE)

        executor_present_at_success: list[bool] = []
        send_json = web_server._CanvasRequestHandler._send_json

        def observe_response(
            handler: web_server._CanvasRequestHandler, status: int, payload: Mapping[str, Any],
        ) -> None:
            if status == 200:
                with self.store._connect() as conn:
                    row = conn.execute(
                        "SELECT 1 FROM run_execution_locks WHERE run_id = ?", (run_id,),
                    ).fetchone()
                executor_present_at_success.append(row is not None)
            send_json(handler, status, payload)

        with patch.object(web_server._CanvasRequestHandler, "_send_json", new=observe_response):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})

        self.assertEqual((status, body["status"]), (200, "COMPLETED"), body)
        self.assertEqual(body["merged_commit"], result_sha)
        self.assertEqual(executor_present_at_success, [False])

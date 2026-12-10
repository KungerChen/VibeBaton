"""Exercise RUN_BUSY protection while a background final approval owns its run."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from http.client import HTTPMessage
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton import web_server
from vibebaton.db import ActiveRunError
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


class TestFinalGateBackgroundBusy(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())
        script_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sentinel = script_dir / "release"
        script = script_dir / "wait_sentinel.py"
        script.write_text(
            """import sys
import time
from pathlib import Path

sentinel = Path(sys.argv[0]).with_name("release")
deadline = time.monotonic() + 120
print("Waiting for release", flush=True)
while not sentinel.exists():
    if time.monotonic() >= deadline:
        sys.exit(1)
    time.sleep(0.05)
""",
            encoding="utf-8",
        )
        self.sentinel_command = f'"{sys.executable}" "{script}"'

    def tearDown(self) -> None:
        try:
            self.sentinel.touch()
            self.server.join_background_approvals(timeout=60)
        finally:
            super().tearDown()

    def _request(self, request: Request, timeout: float = 30) -> tuple[int, HTTPMessage, Any]:
        try:
            response = urlopen(request, timeout=timeout)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, json.loads(response.read())

    def launch(self, key: str = "launch-1") -> str:
        status, body = self._post("/api/runs/start", {
            "rfc_markdown": "# RFC\n\nImplement the requested change.\n",
            "launch_request_id": key,
        })
        self.assertEqual(status, 201, body)
        return body["run_id"]

    def commit_run(self, run_id: str, filename: str, content: str) -> str:
        _git(self.repo, "checkout", "-q", f"baton/runs/{run_id}")
        (self.repo / filename).write_text(content, encoding="utf-8")
        _git(self.repo, "add", "-f", "--", filename)
        _git(self.repo, "commit", "-q", "-m", filename)
        sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "main")
        self.store.set_run_result_sha(run_id, sha)
        self.store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE)
        return sha

    def register_gates(self, run_id: str, task_command: str, milestone_command: str) -> None:
        self.store.register_plan(run_id, PlanDAG(
            rfc_version="v1", complexity_tier="S", milestones=[MilestoneSpec(
                id="M1", title="Tests", gate_commands=[milestone_command], tasks=[
                    TaskSpec(id="M1-T1", title="Check result", description="Check result",
                             verify_cmd=task_command)
                ],
            )],
        ))

    def external_commit(self, filename: str = "external.txt", text: str = "external\n") -> str:
        (self.repo / filename).write_text(text, encoding="utf-8")
        _git(self.repo, "add", "--", filename)
        _git(self.repo, "commit", "-q", "-m", "external")
        return _git(self.repo, "rev-parse", "main")

    def wait_for_approval(
        self, run_id: str, predicate: Callable[[dict[str, Any]], bool], timeout: float = 60,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            status, body = self._get(f"/api/runs/{run_id}/approval")
            self.assertEqual(status, 200, body)
            approval = body["approval"]
            if approval is not None and predicate(approval):
                return approval
            if time.monotonic() >= deadline:
                self.fail(f"Approval condition not reached for {run_id}: {body}")
            time.sleep(0.05)

    def wait_for_blocked_gate(self, run_id: str) -> dict[str, Any]:
        def blocked_by_sentinel(approval: dict[str, Any]) -> bool:
            if approval.get("phase") != "gating":
                return False
            gate = approval["gate"]
            status, log = self._get(f"/api/runs/{run_id}/gate-logs/{gate['log_key']}")
            self.assertEqual(status, 200, log)
            return "Waiting for release" in log["text"]

        return self.wait_for_approval(run_id, blocked_by_sentinel)

    def start_blocked_approval(self) -> tuple[str, str]:
        """Approve with a dirty worktree, then wait until the first gate blocks on the sentinel."""
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        self.register_gates(run_id, self.sentinel_command, "")
        (self.repo / "local.txt").write_text("local work", encoding="utf-8")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {
            "action": "approve", "background": True, "stash_dirty": True,
            "note": "Approve in the background",
        })
        self.assertEqual(status, 202, body)
        self.wait_for_blocked_gate(run_id)
        events = self.store.get_events(run_id, limit=-1)
        started, = [event for event in events if event["kind"] == "final_gate_started"]
        stashed = json.loads(started["payload_json"])["stashed"]
        return run_id, stashed["stash_sha"]

    def test_blocked_background_approval_rejects_conflicting_actions(self) -> None:
        run_id, stash_sha = self.start_blocked_approval()
        other_workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

        rejections = (
            ("pause", f"/api/runs/{run_id}/control", {"action": "pause"}),
            ("resume", f"/api/runs/{run_id}/control", {"action": "resume"}),
            ("re-approve sync", f"/api/runs/{run_id}/finalize", {"action": "approve"}),
            ("re-approve background", f"/api/runs/{run_id}/finalize",
             {"action": "approve", "background": True}),
            ("revise", f"/api/runs/{run_id}/finalize",
             {"action": "revise", "note": "Adjust the result"}),
            ("rollback", f"/api/runs/{run_id}/rollback", {"mode": "abandon_all"}),
            ("stop and replan", f"/api/runs/{run_id}/stop-and-replan", {"timeout_sec": 0}),
            ("restore the held stash", "/api/workspace/stash/restore", {"stash_sha": stash_sha}),
            ("switch workspace", "/api/workspace/select", {"path": str(other_workspace)}),
        )
        for label, path, payload in rejections:
            status, body = self._post(path, payload)
            self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), (label, body))

        self.assertEqual(self.server.repo_path, self.repo)
        self.assertFalse((self.repo / "local.txt").exists())
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.READY_FOR_FINAL_GATE.value)
        with self.assertRaises(ActiveRunError):
            web_server._switch_workspace_locked(self.server, other_workspace)
        self.assertEqual(self.server.repo_path, self.repo)

    def test_running_run_with_executor_lock_still_pauses(self) -> None:
        run_id = self.seed_run(RunStatus.RUNNING)
        token = self.store.claim_run_execution(run_id)
        try:
            status, body = self._post(f"/api/runs/{run_id}/control", {"action": "pause"})
            self.assertEqual(status, 200, body)
            self.assertEqual(body, {"run_id": run_id, "status": "PAUSED"})
            self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED.value)
        finally:
            self.store.release_run_execution(run_id, token)

    def test_launch_during_blocked_gate_returns_busy_before_release(self) -> None:
        run_id, _ = self.start_blocked_approval()
        self.assertFalse(self.sentinel.exists())
        request = Request(
            self.base + "/api/runs/start",
            data=json.dumps({
                "rfc_markdown": "# RFC\n\nImplement the requested change.\n",
                "launch_request_id": "launch-during-gate",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": self.DEV_ORIGIN},
            method="POST",
        )
        started = time.monotonic()
        try:
            status, _, body = self._request(request, timeout=10)
        except (TimeoutError, OSError) as exc:
            self.fail(f"Launch waited for the blocked gate instead of returning RUN_BUSY: {exc}")
        finally:
            self.sentinel.touch()
        self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), body)
        self.assertLess(time.monotonic() - started, 10)
        approved = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual(approved["state"], "succeeded", approved)

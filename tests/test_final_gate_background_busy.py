"""Exercise RUN_BUSY protection while a background final approval owns its run."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPMessage
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from tests.test_web_server import WebServerTestCase
from vibebaton import web_server
from vibebaton.db import ActiveRunError
from vibebaton.evidence import gate_receipts
from vibebaton.git_ops import stash_uncommitted_changes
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
        # The delivery is committed by hand rather than by the engine, so this is a legacy-contract run.
        fx.legacy_sample(self.store, run_id)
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

    def test_revision_endpoints_report_busy_before_readiness_scan(self) -> None:
        run_id, _ = self.start_blocked_approval()
        with patch.object(web_server, "_scan_launch_host", side_effect=OSError("scan unavailable")) as scan:
            for endpoint, payload in (
                ("finalize", {"action": "revise", "note": "Improve the result"}),
                ("request-changes", {"note": "Improve the result"}),
            ):
                with self.subTest(endpoint=endpoint):
                    status, body = self._post(f"/api/runs/{run_id}/{endpoint}", payload)
                    self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), body)
            scan.assert_not_called()

    def test_failed_approval_preserves_stash_when_checkout_changes(self) -> None:
        run_id, stash_sha = self.start_blocked_approval()
        base_head = _git(self.repo, "rev-parse", "main")
        # A different branch at the same commit must be protected too.
        _git(self.repo, "checkout", "-q", "-b", "other")
        other_file = self.repo / "other.txt"
        other_file.write_text("other branch work", encoding="utf-8")
        self.sentinel.touch()

        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed["code"]), ("failed", "DIRTY_WORKTREE"), failed)
        self.assertEqual(_git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/other")
        self.assertEqual(other_file.read_text(encoding="utf-8"), "other branch work")
        self.assertFalse((self.repo / "local.txt").exists())
        self.assertIn(stash_sha, _git(self.repo, "stash", "list", "--format=%H").splitlines())
        details = failed["details"]
        self.assertEqual(details["stashed"]["stash_sha"], stash_sha)
        self.assertEqual(details["stashed"]["source_ref"], "refs/heads/main")
        self.assertEqual(details["stashed"]["source_head"], base_head)
        self.assertIn("checkout changed", details["stash_restore_error"])
        self.assertIn(stash_sha, details["stash_restore_guidance"])
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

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

    def peer_request(self, base: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, Any]:
        request = Request(
            base + path,
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            headers={"Content-Type": "application/json", "Origin": self.DEV_ORIGIN},
        )
        status, _, body = self._request(request)
        return status, body

    def assert_approval_wins_control_race(self, endpoint: str, payload: dict[str, Any], method: str) -> None:
        peer = self._create_server()
        base = self.start_server(peer)
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        self.register_gates(run_id, self.sentinel_command, "")
        entered, proceed = threading.Event(), threading.Event()
        write_control = getattr(peer.store, method)

        def delayed_write(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            if not proceed.wait(20):
                raise TimeoutError("Control request was not released")
            return write_control(*args, **kwargs)

        with patch.object(peer.store, method, side_effect=delayed_write), ThreadPoolExecutor(1) as pool:
            control = pool.submit(self.peer_request, base, f"/api/runs/{run_id}/{endpoint}", payload)
            try:
                self.assertTrue(entered.wait(15))
                status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
                self.assertEqual(status, 202, body)
                self.wait_for_blocked_gate(run_id)
            finally:
                proceed.set()
            status, body = control.result(timeout=15)
            self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), body)
        self.assertFalse(self.store.is_stop_requested(run_id))
        self.sentinel.touch()
        approved = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual(approved["state"], "succeeded", approved)

    def test_background_approval_wins_race_with_pause(self) -> None:
        self.assert_approval_wins_control_race("control", {"action": "pause"}, "pause_run")

    def test_background_approval_wins_race_with_stop(self) -> None:
        self.assert_approval_wins_control_race("stop-and-replan", {"timeout_sec": 0}, "request_run_stop")

    def test_pause_wins_race_before_approval_start_is_recorded(self) -> None:
        base = self.start_server(self._create_server())
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        self.register_gates(run_id, self.sentinel_command, "")
        entered, proceed = threading.Event(), threading.Event()
        read_gates = web_server._lineage_gate_commands

        def delayed_read(*args: Any) -> list[str]:
            entered.set()
            if not proceed.wait(20):
                raise TimeoutError("Approval preparation was not released")
            return read_gates(*args)

        with patch.object(web_server, "_lineage_gate_commands", side_effect=delayed_read), ThreadPoolExecutor(1) as pool:
            approve = pool.submit(self._post, f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
            try:
                self.assertTrue(entered.wait(15))
                status, body = self.peer_request(base, f"/api/runs/{run_id}/control", {"action": "pause"})
                self.assertEqual((status, body.get("status")), (200, "PAUSED"), body)
            finally:
                proceed.set()
            status, body = approve.result(timeout=15)
            self.assertEqual((status, body.get("code")), (409, "RUN_STALE"), body)
        self.assertEqual(self._get(f"/api/runs/{run_id}/approval"), (200, {"run_id": run_id, "approval": None}))
        self.assertFalse(self.store.has_run_executor(run_id))

    def test_peer_cannot_undo_or_revise_until_worker_releases_execution_lock(self) -> None:
        base = self.start_server(self._create_server())
        run_id, _ = self.start_blocked_approval()
        commit_done, proceed = threading.Event(), threading.Event()
        actions = (
            (f"/api/runs/{run_id}/finalize", {"action": "rollback"}),
            (f"/api/runs/{run_id}/rollback", {"mode": "undo"}),
        )
        revisions = (
            (f"/api/runs/{run_id}/finalize", {"action": "revise", "note": "Improve the result"}),
            (f"/api/runs/{run_id}/request-changes", {"note": "Improve the result"}),
        )

        def check_actions_are_busy() -> None:
            head = _git(self.repo, "rev-parse", "main")
            for path, payload in (*actions, *revisions):
                with self.subTest(path=path, head=head):
                    status, body = self.peer_request(base, path, payload)
                    self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), body)
            self.assertEqual(_git(self.repo, "rev-parse", "main"), head)

        def hold_session_update(*args: Any, **kwargs: Any) -> None:
            commit_done.set()
            if not proceed.wait(20):
                raise TimeoutError("Approval cleanup was not released")

        check_actions_are_busy()
        path = f"/api/runs/{run_id}/approval"
        self.assertEqual(self.peer_request(base, path)[1]["approval"]["state"], "running")
        with patch.object(web_server, "_set_session_stage_in", side_effect=hold_session_update):
            try:
                self.sentinel.touch()
                self.assertTrue(commit_done.wait(20))
                self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")
                self.assertEqual(self._get(path)[1]["approval"]["state"], "running")
                status, peer = self.peer_request(base, path)
                self.assertEqual((status, peer["approval"]["state"]), (200, "succeeded"), peer)
                self.assertEqual(peer["approval"]["result"]["merged_commit"], _git(self.repo, "rev-parse", "main"))
                with self.assertRaises(ActiveRunError):
                    self.store.claim_run_execution(run_id)
                check_actions_are_busy()
            finally:
                proceed.set()
                self.server.join_background_approvals(timeout=30)
        for path, payload in revisions:
            with self.subTest(path=path):
                status, body = self.peer_request(base, path, payload)
                self.assertEqual((status, body.get("code")), (409, "RUN_STALE"), body)
        status, body = self.peer_request(base, *actions[1])
        self.assertEqual((status, body.get("status")), (200, "PAUSED"), body)

    def test_peer_protects_held_stash_and_old_run_when_switching_workspace(self) -> None:
        base = self.start_server(self._create_server())
        (self.repo / "other.txt").write_text("unrelated stash", encoding="utf-8")
        other_stash = stash_uncommitted_changes(self.repo, "unrelated")
        self.assertIsNotNone(other_stash)
        run_id, held_stash = self.start_blocked_approval()
        with self.store._connect() as conn:
            conn.executemany(
                "INSERT INTO runs (id, repo_path, rfc_path, status, created_at, updated_at) "
                "SELECT ?, repo_path, rfc_path, 'COMPLETED', created_at + 1, updated_at FROM runs WHERE id = ?",
                [(f"newer-completed-{index}", run_id) for index in range(20)],
            )
        self.assertNotIn(run_id, [run["id"] for run in self.store.list_runs(limit=20)])
        other_workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

        for path, payload in (
            ("/api/workspace/select", {"path": str(other_workspace)}),
            ("/api/workspace/stash/restore", {"stash_sha": held_stash[:9]}),
        ):
            with self.subTest(path=path):
                status, body = self.peer_request(base, path, payload)
                self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), body)
        self.assertFalse((self.repo / "local.txt").exists())
        status, body = self.peer_request(base, "/api/workspace/stash/restore", {"stash_sha": other_stash["stash_sha"]})
        self.assertEqual(status, 200, body)
        self.assertEqual((self.repo / "other.txt").read_text(encoding="utf-8"), "unrelated stash")
        (self.repo / "other.txt").unlink()
        self.sentinel.touch()
        approved = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual(approved["state"], "succeeded", approved)

    def test_local_registration_protects_run_and_stash_after_execution_lock_release(self) -> None:
        base = self.start_server(self._create_server())
        run_id, stash_sha = self.start_blocked_approval()
        lock_released, proceed = threading.Event(), threading.Event()
        release = self.server.store.release_run_execution
        other_workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

        def release_then_wait(*args):
            release(*args)
            lock_released.set()
            if not proceed.wait(30):
                raise TimeoutError("Approval cleanup was not released")

        with patch.object(self.server.store, "release_run_execution", side_effect=release_then_wait):
            try:
                self.sentinel.touch()
                self.assertTrue(lock_released.wait(20))
                self.assertFalse(self.store.has_run_executor(run_id))
                self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")
                path = f"/api/runs/{run_id}/approval"
                self.assertEqual(self.peer_request(base, path)[1]["approval"]["state"], "succeeded")
                approval = self._get(path)[1]["approval"]
                self.assertEqual((approval["state"], approval["approval_id"]), ("running", "a1"), approval)
                for path, payload in (
                    (f"/api/runs/{run_id}/control", {"action": "pause"}),
                    (f"/api/runs/{run_id}/control", {"action": "resume"}),
                    (f"/api/runs/{run_id}/stop-and-replan", {"timeout_sec": 0}),
                    (f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True}),
                    (f"/api/runs/{run_id}/rollback", {"mode": "undo"}),
                    (f"/api/runs/{run_id}/request-changes", {"note": "Revise"}),
                    ("/api/workspace/stash/restore", {"stash_sha": stash_sha[:9]}),
                    ("/api/workspace/select", {"path": str(other_workspace)}),
                ):
                    with self.subTest(path=path, payload=payload):
                        status, body = self._post(path, payload)
                        self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), body)
            finally:
                proceed.set()
                self.server.join_background_approvals(timeout=30)

        status, body = self._get(f"/api/runs/{run_id}/approval")
        self.assertEqual((status, body["approval"]["state"]), (200, "succeeded"), body)
        status, body = self._post("/api/workspace/stash/restore", {"stash_sha": stash_sha})
        self.assertEqual(status, 200, body)
        self.assertEqual((self.repo / "local.txt").read_text(encoding="utf-8"), "local work")
        status, body = self._post(f"/api/runs/{run_id}/rollback", {"mode": "undo"})
        self.assertEqual((status, body.get("code")), (409, "DIRTY_WORKTREE"), body)
        (self.repo / "local.txt").unlink()
        status, body = self._post(f"/api/runs/{run_id}/rollback", {"mode": "undo"})
        self.assertEqual((status, body.get("status")), (200, "PAUSED"), body)

    def test_peer_snapshot_spanning_commit_and_release_still_reports_running(self) -> None:
        peer = self._create_server()
        base = self.start_server(peer)
        run_id, _ = self.start_blocked_approval()
        read_run = peer.store._find_run_row

        def finish_approval_after_select(*args: Any) -> Any:
            row = read_run(*args)
            self.sentinel.touch()
            self.server.join_background_approvals(timeout=30)
            self.assertFalse(self.store.has_run_executor(run_id))
            return row

        path = f"/api/runs/{run_id}/approval"
        with patch.object(peer.store, "_find_run_row", side_effect=finish_approval_after_select):
            status, body = self.peer_request(base, path)
        self.assertEqual((status, body["approval"]["state"]), (200, "running"), body)
        status, body = self.peer_request(base, path)
        self.assertEqual((status, body["approval"]["state"]), (200, "succeeded"), body)

    def test_dirty_worktree_after_gate_pass_preserves_receipt_and_error_details(self) -> None:
        run_id, stash_sha = self.start_blocked_approval()
        base_head = _git(self.repo, "rev-parse", "main")
        (self.repo / "during-gate.txt").write_text("another edit", encoding="utf-8")
        self.sentinel.touch()

        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed.get("code")), ("failed", "DIRTY_WORKTREE"), failed)
        self.assertIn("during-gate.txt", failed["details"]["dirty_files"])
        self.assertEqual(failed["details"]["stashed"]["stash_sha"], stash_sha)
        self.assertNotIn("gates", failed["details"])
        receipts = gate_receipts(self.store.get_events(run_id, limit=-1))
        gate, = [receipt for receipt in receipts if receipt["scope"] == "final"]
        self.assertTrue(gate["passed"])
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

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

    def test_background_approval_blocks_disconnect_auto_exit_and_studio_restart(self) -> None:
        run_id, _ = self.start_blocked_approval()
        self.server.exit_on_disconnect_sec = 0.0
        self.server._note_stream_connected()
        self.server._note_stream_disconnected()
        spawned: list[tuple[Path, int]] = []
        self.server.restart_spawner = lambda repo, port: spawned.append((repo, port))

        self.assertFalse(self.server._should_auto_exit_on_disconnect())
        status, body = self._post("/api/studio/restart", {})
        self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"), body)
        self.assertEqual(spawned, [])
        self.assertFalse(self.server._restart_requested)

        self.sentinel.touch()
        approved = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual(approved["state"], "succeeded", approved)
        self.server.join_background_approvals(timeout=30)

        self.assertTrue(self.server._should_auto_exit_on_disconnect())
        status, body = self._post("/api/studio/restart", {})
        self.assertEqual(status, 202, body)
        self.assertTrue(body.get("restarting"))
        self.assertEqual(len(spawned), 1)
        self.assertTrue(self.server.shutdown_event.wait(timeout=2.0))

    def test_web_server_shutdown_waits_for_background_approval_cleanup(self) -> None:
        run_id, _ = self.start_blocked_approval()
        release_timer = threading.Timer(0.25, self.sentinel.touch)
        release_timer.daemon = True
        release_timer.start()
        try:
            wrapper = web_server.VibeBatonWebServer.__new__(web_server.VibeBatonWebServer)
            wrapper.server = self.server
            wrapper.shutdown()
        finally:
            release_timer.cancel()
        self.assertEqual(self.server._background_approvals, {})
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.COMPLETED.value)


class TestStudioRestartGuard(WebServerTestCase):
    def test_single_studio_restart_returns_202_and_invokes_spawner_once(self) -> None:
        spawned: list[tuple[Path, int]] = []
        self.server.restart_spawner = lambda repo, port: spawned.append((repo, port))

        status, _, body = self.send_json("/api/studio/restart", {})

        self.assertEqual(status, 202, body)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["restarting"], True)
        self.assertEqual(len(spawned), 1)
        self.assertTrue(self.server.shutdown_event.wait(timeout=2.0))

    def test_concurrent_studio_restart_invokes_spawner_once(self) -> None:
        spawned: list[tuple[Path, int]] = []
        entered = threading.Event()
        release = threading.Event()
        spawn_lock = threading.Lock()

        def _spawner(repo: Path, port: int) -> None:
            with spawn_lock:
                spawned.append((repo, port))
                first = len(spawned) == 1
            if first:
                entered.set()
                release.wait(timeout=2.0)

        self.server.restart_spawner = _spawner
        with ThreadPoolExecutor(max_workers=1) as pool:
            first_call = pool.submit(self.send_json, "/api/studio/restart", {})
            self.assertTrue(entered.wait(timeout=2.0))
            try:
                second_status, _, second_body = self.send_json("/api/studio/restart", {})
            finally:
                release.set()
            first_status, _, first_body = first_call.result(timeout=5.0)

        self.assertEqual(first_status, 202, first_body)
        self.assertEqual(second_status, 202, second_body)
        self.assertTrue(first_body.get("restarting"))
        self.assertTrue(second_body.get("restarting"))
        self.assertEqual(len(spawned), 1)
        self.assertTrue(self.server.shutdown_event.wait(timeout=2.0))

    def test_studio_restart_spawn_failure_rolls_back_flag_for_auto_exit(self) -> None:
        self.server.exit_on_disconnect_sec = 0.0
        self.server._note_stream_connected()
        self.server._note_stream_disconnected()
        self.assertTrue(self.server._should_auto_exit_on_disconnect())

        def _failing_spawner(_repo: Path, _port: int) -> None:
            raise OSError("spawn failed")

        self.server.restart_spawner = _failing_spawner

        status, _, _body = self.send_json("/api/studio/restart", {})

        self.assertEqual(status, 500)
        self.assertFalse(self.server._restart_requested)
        self.assertTrue(self.server._should_auto_exit_on_disconnect())
        self.assertFalse(self.server.shutdown_event.is_set())


"""Exercise background and synchronous final approval over HTTP with real Git."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.client import HTTPMessage
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.loopback_http import open_loopback_request
from tests.process_tree_probe import process_tree_kill_blocked
from tests.readiness_fixtures import all_ready_host
from tests.timing_diagnostics import Timeline
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton import cli_runner, gates, web_server
from vibebaton.evidence import gate_receipts
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


class TestFinalGateBackground(GuidedApiTestCase):
    def setUp(self) -> None:
        self.timing = Timeline()
        super().setUp()
        self.timing.mark("repository created")
        self.enterContext(all_ready_host())
        self._observe_approval_resources()
        script_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sentinel = script_dir / "release"
        script = script_dir / "wait_sentinel.py"
        script.write_text(
            """import sys
import time
import unittest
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

    def _observe_approval_resources(self) -> None:
        # A timed-out synchronous approval can still be using SQLite in its HTTP handler.
        self.handlers: list[threading.Thread] = []
        self.connections: set[sqlite3.Connection] = set()
        request = self.server.process_request_thread
        connect = type(self.store)._connect

        def tracked_request(*args):
            self.handlers.append(threading.current_thread())
            self.timing.mark("HTTP handler start")
            try:
                request(*args)
            finally:
                self.timing.mark("HTTP handler end")

        @contextmanager
        def tracked_connect(store):
            opened = None
            try:
                with connect(store) as conn:
                    self.connections.add(conn)
                    self.timing.mark(f"SQLite opened, open={len(self.connections)}")
                    opened = conn
                    yield conn
            finally:
                if opened is not None:
                    self.connections.remove(opened)
                    self.timing.mark(f"SQLite closed, open={len(self.connections)}")

        self.enterContext(patch.object(self.server, "process_request_thread", tracked_request))
        self.enterContext(patch.object(type(self.store), "_connect", tracked_connect))
        self.enterContext(self.timing.watch(self.server, "_run_background_approval"))
        self.enterContext(self.timing.watch(web_server, "_continue_lineage_approval"))

    def tearDown(self) -> None:
        try:
            self.sentinel.touch()
            with self.timing.diagnose(self.store):
                deadline = time.monotonic() + 60
                for thread in self.handlers:
                    thread.join(max(0, deadline - time.monotonic()))
                self.server.join_background_approvals(timeout=max(0, deadline - time.monotonic()))
                active = [thread.ident for thread in self.handlers if thread.is_alive()]
                with self.server._background_approvals_lock:
                    active.extend(item.thread.ident for item in self.server._background_approvals.values()
                                  if item.thread.is_alive())
                self.assertEqual(active, [], "HTTP or approval threads still running")
                self.assertEqual(len(self.connections), 0, "SQLite still in use before temporary repo cleanup")
        finally:
            super().tearDown()

    def _request(self, request: Request) -> tuple[int, HTTPMessage, Any]:
        with self.timing.diagnose(self.store):
            self.timing.mark(f"HTTP {request.get_method()}")
            try:
                response = open_loopback_request(request, timeout=30)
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
        # This fixture delivers one or more hand-written commits on the same legacy run.
        return fx.legacy_sample(self.store, body["run_id"])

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

    def failing_gate(self) -> tuple[str, Path]:
        script_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        marker = script_dir / "fail-gate"
        script = script_dir / "fail_once.py"
        script.write_text(
            """import sys
from pathlib import Path

sys.exit(1 if Path(__file__).with_name("fail-gate").exists() else 0)
""",
            encoding="utf-8",
        )
        return f'"{sys.executable}" "{script}"', marker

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
            time.sleep(0.01)

    def test_an_ordinary_run_merges_only_the_commit_that_was_reviewed(self) -> None:
        run_id = self.launch()
        reviewed = self.commit_run(run_id, "first.txt", "first\n")
        result = self.commit_run(run_id, "second.txt", "second\n")
        before = _git(self.repo, "rev-parse", "main")
        path = f"/api/runs/{run_id}/finalize"

        status, refused = self._post(path, {"action": "approve", "reviewed_merge_sha": reviewed})
        self.assertEqual((status, refused.get("code")), (409, "BASE_MOVED"), refused)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), before)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.READY_FOR_FINAL_GATE)

        status, merged = self._post(path, {"action": "approve", "reviewed_merge_sha": result})
        self.assertEqual(status, 200, merged)
        self.assertNotEqual(_git(self.repo, "rev-parse", "main"), before)

    def test_background_approval_reports_integration_live_gates_and_success(self) -> None:
        run_id = self.launch()
        result_sha = self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        second_command = f'"{sys.executable}" -V'
        self.register_gates(run_id, self.sentinel_command, second_command)
        release_integration = threading.Event()
        integrate = web_server.integrate_in_isolated_worktree

        def wait_then_integrate(*args: Any, **kwargs: Any) -> Any:
            if not release_integration.wait(timeout=60):
                raise TimeoutError("Test did not release integration")
            return integrate(*args, **kwargs)

        def has_live_gate_output(approval: dict[str, Any]) -> bool:
            if approval.get("phase") != "gating":
                return False
            gate = approval["gate"]
            self.assertEqual(gate["log_key"], "final-a1-1")
            status, log = self._get(f"/api/runs/{run_id}/gate-logs/{gate['log_key']}")
            self.assertEqual(status, 200, log)
            self.assertFalse(log["finished"], log)
            return "Waiting for release" in log["text"]

        with patch.object(web_server, "integrate_in_isolated_worktree", side_effect=wait_then_integrate):
            try:
                status, body = self._post(f"/api/runs/{run_id}/finalize", {
                    "action": "approve", "background": True, "note": "Approve in the background",
                })
                self.assertEqual(status, 202, body)
                self.assertEqual(body["status"], "READY_FOR_FINAL_GATE")
                self.assertFalse(self.sentinel.exists())
                integrating = self.wait_for_approval(run_id, lambda approval: approval["state"] == "running")
                self.assertEqual(integrating, body["approval"])
                self.assertEqual(integrating["phase"], "integrating")
                self.assertEqual(integrating["approval_id"], "a1")
                self.assertEqual(integrating["result_sha"], result_sha)

                release_integration.set()
                gating = self.wait_for_approval(run_id, has_live_gate_output)
                self.assertEqual(gating["state"], "running")
                self.assertEqual(
                    (gating["gate"]["index"], gating["gate"]["total"], gating["gate"]["command"]),
                    (1, 2, self.sentinel_command),
                )
                self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
                self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
            finally:
                release_integration.set()
                self.sentinel.touch()

        approved = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual(approved["state"], "succeeded", approved)
        result = approved["result"]
        merged = _git(self.repo, "rev-parse", "main")
        self.assertEqual((result["merged_commit"], result["base_head"]), (merged, merged))
        self.assertIs(result["reintegrated"], True)
        changed_files = _git(self.repo, "diff", "--name-only", base_head, merged).splitlines()
        self.assertEqual(result["changed_files"], changed_files)
        self.assertEqual([(gate["command"], gate["exit_code"]) for gate in result["gates"]],
                         [(self.sentinel_command, 0), (second_command, 0)])
        self.assertEqual(set(result["gates"][0]), {"command", "exit_code", "passed", "duration_sec", "output_tail"})
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")
        events = self.store.get_events(run_id, limit=-1)
        started, = [event for event in events if event["kind"] == "final_gate_started"]
        self.assertEqual((started["actor"], started["message"]), ("human", "Approve in the background"))
        approved_event, = [event for event in events if event["kind"] == "final_gate_approved"]
        payload = json.loads(approved_event["payload_json"])
        self.assertEqual(payload["approval_id"], "a1")
        self.assertEqual(payload["changed_files"], changed_files)

        self.store.log_event(run_id, "gate_receipt", payload={
            "scope": "final", "target_id": run_id, "command": "later check",
            "exit_code": 0, "passed": True, "duration_sec": 0.1, "output_tail": "",
        })
        self.assertEqual(self._get(f"/api/runs/{run_id}/approval"), (200, {"run_id": run_id, "approval": approved}))

    def test_sync_lineage_approve_runs_drift_gates_without_start_events(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        command = f'"{sys.executable}" -V'
        self.register_gates(run_id, command, "")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "COMPLETED")
        self.assertEqual([gate["command"] for gate in body["gates"]], [command])
        events = self.store.get_events(run_id, limit=-1)
        self.assertTrue({"gate_started", "final_gate_started"}.isdisjoint(event["kind"] for event in events))
        approved, = [event for event in events if event["kind"] == "final_gate_approved"]
        self.assertEqual(set(json.loads(approved["payload_json"])), {
            "backup_tag", "base_branch", "dev_branch", "merged_commit", "pre_merge_head", "drifted",
        })
        self.assertEqual(self._get(f"/api/runs/{run_id}/approval"), (200, {"run_id": run_id, "approval": None}))

    def test_legacy_approve_accepts_background_flag_and_returns_200(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        _git(self.repo, "checkout", "-q", "-b", "dev")
        self.external_commit("legacy.txt", "legacy feature\n")
        _git(self.repo, "checkout", "-q", "main")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "COMPLETED")
        self.assertEqual(body["changed_files"], ["legacy.txt"])
        self.assertEqual(self._get(f"/api/runs/{run_id}/approval"), (200, {"run_id": run_id, "approval": None}))

    def test_failed_background_gate_restores_stash_and_releases_executor(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        command = f'"{sys.executable}" -c "raise SystemExit(7)"'
        self.register_gates(run_id, command, "")
        local = self.repo / "local.txt"
        local.write_text("local work", encoding="utf-8")

        status, body = self._post(f"/api/runs/{run_id}/finalize", {
            "action": "approve", "background": True, "stash_dirty": True,
        })
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed.get("code")), ("failed", "GATE_FAILED"), failed)
        self.assertEqual(local.read_text(encoding="utf-8"), "local work")
        self.assertTrue(failed["details"]["stashed"]["stash_sha"])
        gate, = failed["details"]["gates"]
        self.assertEqual((gate["command"], gate["exit_code"], gate["passed"]), (command, 7, False))
        self.assertEqual(set(gate), {"command", "exit_code", "passed", "duration_sec", "output_tail"})
        events = self.store.get_events(run_id, limit=-1)
        self.assertEqual([receipt["exit_code"] for receipt in gate_receipts(events) if receipt["scope"] == "final"], [7])
        failed_event, = [event for event in events if event["kind"] == "final_gate_failed"]
        self.assertEqual(failed_event["actor"], "engine")
        self.assertEqual(json.loads(failed_event["payload_json"]), {
            key: failed[key] for key in ("approval_id", "code", "error", "details")
        })
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

    def test_thread_start_failure_records_terminal_failure_before_returning_500(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        start_thread = threading.Thread.start

        def start(thread: threading.Thread) -> None:
            if thread.name == f"final-gate-{run_id}":
                raise RuntimeError("Simulated thread startup failure")
            start_thread(thread)

        with patch.object(threading.Thread, "start", start):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual((status, body), (500, {"error": "Internal server error"}))
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed["code"], failed["approval_id"]), ("failed", "INTERNAL_ERROR", "a1"))
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

    def test_approval_transaction_failure_restores_base_with_auditing_ref_hook(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        base_tree = _git(self.repo, "write-tree")
        hook = self.repo / ".git" / "hooks" / "reference-transaction"
        hook.write_text(
            "#!/bin/sh\n"
            '[ "$1" = prepared ] || exit 0\n'
            "printf 'reference transaction audit\\n' >&2\n"
            "exit 0\n",
            encoding="utf-8", newline="\n",
        )
        hook.chmod(0o755)
        with self.store._connect() as conn:
            conn.execute(
                "CREATE TRIGGER reject_approval BEFORE INSERT ON events WHEN NEW.kind = 'final_gate_approved' "
                "BEGIN SELECT RAISE(ABORT, 'Simulated approval write failure'); END"
            )

        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed["code"]), ("failed", "INTERNAL_ERROR"), failed)
        self.assertNotIn("base_recovery", failed["details"], failed)
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertEqual(_git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(_git(self.repo, "write-tree"), base_tree)
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "")
        self.assertFalse((self.repo / "feature.txt").exists())

    def test_base_moved_by_post_checkout_hook_is_not_reported_as_success(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        marker = self.repo / ".git" / "moved-once"
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text(
            "#!/bin/sh\n"
            '[ "$(git symbolic-ref -q HEAD)" = refs/heads/main ] || exit 0\n'
            f'[ -e "{marker.as_posix()}" ] && exit 0\n'
            f'touch "{marker.as_posix()}"\n'
            f"git update-ref refs/heads/main {base_head}\n",
            encoding="utf-8", newline="\n",
        )
        hook.chmod(0o755)

        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertTrue(marker.exists())
        self.assertEqual((failed["state"], failed.get("code")), ("failed", "BASE_MOVED"), failed)
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        kinds = [event["kind"] for event in self.store.get_events(run_id, limit=-1)]
        self.assertNotIn("final_gate_approved", kinds)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertFalse(self.store.has_run_executor(run_id))

    def test_verified_base_hold_locks_the_ref_until_released(self) -> None:
        ref = "refs/heads/main"
        head = _git(self.repo, "rev-parse", ref)
        other = self.external_commit("other.txt")
        _git(self.repo, "update-ref", ref, head)
        with web_server._hold_verified_ref(self.repo, ref, head):
            blocked = subprocess.run(["git", "-C", str(self.repo), "update-ref", ref, other],
                                     capture_output=True, check=False)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertEqual(_git(self.repo, "rev-parse", ref), head)
        _git(self.repo, "update-ref", ref, other)
        with self.assertRaises(web_server._LineageError) as caught:
            with web_server._hold_verified_ref(self.repo, ref, head):
                self.fail("A moved ref must not be held")
        self.assertEqual(caught.exception.code, "BASE_MOVED")

    def test_verified_base_hold_waits_for_a_short_lock_and_never_calls_it_moved(self) -> None:
        ref = "refs/heads/main"
        head = _git(self.repo, "rev-parse", ref)
        lock = self.repo / ".git" / "refs" / "heads" / "main.lock"
        lock.write_text("held by another process\n", encoding="utf-8")
        timer = threading.Timer(0.08, lock.unlink)
        timer.start()
        try:
            with web_server._hold_verified_ref(self.repo, ref, head, lock_timeout_ms=300):
                pass
        finally:
            timer.join()

        lock.write_text("held by another process\n", encoding="utf-8")
        try:
            with self.assertRaises(web_server.GitError):
                with web_server._hold_verified_ref(self.repo, ref, head, lock_timeout_ms=300):
                    self.fail("A locked ref must not be held")
        finally:
            lock.unlink()

    def test_ref_rollback_reports_hook_rejection_and_releases_ref_lock(self) -> None:
        run_id = self.launch()
        published = self.commit_run(run_id, "feature.txt", "approved feature\n")
        ref = "refs/heads/main"
        expected = _git(self.repo, "rev-parse", ref)
        message = "VibeBaton approval test"
        _git(self.repo, "update-ref", "-m", message, ref, published, expected)
        hook = self.repo / ".git" / "hooks" / "reference-transaction"
        hook.write_text(
            "#!/bin/sh\n"
            '[ "$1" = prepared ] || exit 0\n'
            "printf 'reference transaction veto\\n' >&2\n"
            "exit 1\n",
            encoding="utf-8", newline="\n",
        )
        hook.chmod(0o755)
        with self.assertRaisesRegex(web_server.GitError, "reference transaction veto"):
            asyncio.run(web_server._rollback_owned_base_ref(self.repo, ref, expected, published, message))
        self.assertEqual(_git(self.repo, "rev-parse", ref), published)

        hook.unlink()
        asyncio.run(web_server._rollback_owned_base_ref(self.repo, ref, expected, published, message))
        self.assertEqual(_git(self.repo, "rev-parse", ref), expected)

    def assert_publish_timeout_recovers(self, *, after_commit: bool) -> None:
        run_id = self.launch()
        target = self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        original_run = subprocess.run
        observed_heads = []

        def run(argv, *args, **kwargs):
            if "update-ref" not in argv or "--stdin" not in argv:
                return original_run(argv, *args, **kwargs)
            if after_commit:
                original_run(argv, *args, **{**kwargs, "check": True})
            observed_heads.append(_git(self.repo, "rev-parse", "main"))
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        with patch.object(web_server.subprocess, "run", side_effect=run):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
            self.assertEqual(status, 202, body)
            failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual(failed["state"], "failed", failed)
        self.assertEqual(observed_heads, [target if after_commit else base_head])
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertEqual(_git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "")
        self.assertFalse((self.repo / "feature.txt").exists())
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.assertFalse(self.store.has_run_executor(run_id))

    def test_publish_timeout_after_ref_commit_rolls_back(self) -> None:
        self.assert_publish_timeout_recovers(after_commit=True)

    def test_publish_timeout_before_ref_commit_restores_checkout(self) -> None:
        self.assert_publish_timeout_recovers(after_commit=False)

    def assert_external_publish_survives(self, *, timeout: bool) -> None:
        run_id = self.launch()
        target = self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        original_run = subprocess.run
        rejections: list[int] = []

        def run(argv, *args, **kwargs):
            if "update-ref" not in argv or "--stdin" not in argv:
                return original_run(argv, *args, **kwargs)
            _git(self.repo, "update-ref", "-m", "External publication", "refs/heads/main", target, base_head)
            if timeout:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            result = original_run(argv, *args, **kwargs)
            rejections.append(result.returncode)
            return result

        with patch.object(web_server.subprocess, "run", side_effect=run):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
            self.assertEqual(status, 202, body)
            failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")

        self.assertEqual(failed["state"], "failed", failed)
        if timeout:
            recovery = failed["details"]["base_recovery"]
            self.assertEqual(recovery["actual_head"], target)
            self.assertIn("ownership", recovery["ref_rollback_error"])
        else:
            self.assertEqual(failed["code"], "BASE_MOVED", failed)
            self.assertEqual(rejections, [128])
        self.assertEqual(_git(self.repo, "rev-parse", "main"), target)
        self.assertEqual(_git(self.repo, "reflog", "-1", "--format=%gs", "refs/heads/main"), "External publication")
        self.assertEqual(_git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.assertFalse(self.store.has_run_executor(run_id))

    def test_publish_rejection_keeps_external_publication_of_same_commit(self) -> None:
        self.assert_external_publish_survives(timeout=False)

    def test_publish_timeout_keeps_external_publication_of_same_commit(self) -> None:
        self.assert_external_publish_survives(timeout=True)

    def test_ref_rollback_checks_ownership_while_the_ref_is_locked(self) -> None:
        run_id = self.launch()
        published = self.commit_run(run_id, "feature.txt", "approved feature\n")
        expected = _git(self.repo, "rev-parse", "main")
        ref = "refs/heads/main"
        update = web_server._ApprovalRefUpdate("backup", "VibeBaton approval test", publication="published")
        git_stdout = web_server._git_stdout
        for external_first in (True, False):
            with self.subTest(external_first=external_first):
                _git(self.repo, "update-ref", "-m", update.reflog_message, ref, published, expected)
                writes = []

                def git(repo, *args):
                    result = git_stdout(repo, *args)
                    trigger = ("rev-parse", "--verify", ref) if external_first else (
                        "reflog", "show", "-1", "--format=%gs", ref,
                    )
                    if args == trigger and not writes:
                        revert = subprocess.run(
                            ["git", "-C", str(repo), "-c", "core.filesRefLockTimeout=0", "update-ref",
                             "-m", "External revert", ref, expected, published],
                            capture_output=True, timeout=10,
                        )
                        writes.append(revert)
                        if revert.returncode == 0:
                            _git(repo, "update-ref", "-m", "External republication", ref, published, expected)
                    return result

                with patch.object(web_server, "_git_stdout", side_effect=git):
                    recovery = web_server._restore_approval_base(self.repo, "main", expected, published, update)

                revert, = writes
                if external_first:
                    self.assertEqual(revert.returncode, 0, revert.stderr)
                    self.assertIn("ownership", recovery["ref_rollback_error"])
                    self.assertEqual(recovery["actual_head"], published)
                    self.assertEqual(_git(self.repo, "reflog", "-1", "--format=%gs", ref), "External republication")
                    _git(self.repo, "update-ref", ref, expected, published)
                else:
                    self.assertNotEqual(revert.returncode, 0)
                    self.assertIn(b".lock", revert.stderr)
                    self.assertEqual(recovery, {})
                self.assertEqual(_git(self.repo, "rev-parse", ref), expected)

    def test_compare_and_swap_transactions_use_the_selected_repository(self) -> None:
        run_id = self.launch()
        target = self.commit_run(run_id, "feature.txt", "approved feature\n")
        expected = _git(self.repo, "rev-parse", "main")
        other = Path(self.enterContext(tempfile.TemporaryDirectory())) / "other.git"
        _git(self.repo, "init", "--bare", str(other))
        update = web_server._ApprovalRefUpdate("backup", "VibeBaton approval test")

        with patch.dict(os.environ, {"GIT_DIR": str(other)}):
            web_server._move_base_ref(
                self.repo, "main", expected, target, verify_run=(f"baton/runs/{run_id}", target),
                approval_update=update,
            )
            self.assertEqual(web_server.resolve_ref_sha(self.repo, "refs/heads/main"), target)
            self.assertEqual(web_server._restore_approval_base(self.repo, "main", expected, target, update), {})

        self.assertEqual(_git(self.repo, "rev-parse", "main"), expected)
        self.assertEqual(_git(other, "for-each-ref"), "")
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "")

    def install_failing_checkout_hook(self, *, advance_base: bool = False) -> None:
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        advance = "git commit --allow-empty -qm 'External commit' || exit 2\n" if advance_base else ""
        hook.write_text(
            "#!/bin/sh\n"
            '[ "$(git symbolic-ref -q HEAD)" = refs/heads/main ] || exit 0\n'
            "printf 'keep local work' > hook-note.txt\n"
            + advance
            + "exit 1\n",
            encoding="utf-8", newline="\n",
        )
        hook.chmod(0o755)

    def test_failed_reattach_rolls_back_ref_and_preserves_hook_file(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        self.install_failing_checkout_hook()

        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed["code"]), ("failed", "GIT_ERROR"), failed)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertEqual(_git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "?? hook-note.txt")
        self.assertEqual((self.repo / "hook-note.txt").read_text(encoding="utf-8"), "keep local work")
        self.assertFalse((self.repo / "feature.txt").exists())
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")

    def test_failed_reattach_preserves_external_commit_and_records_recovery(self) -> None:
        run_id = self.launch()
        target = self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        self.install_failing_checkout_hook(advance_base=True)

        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed["code"]), ("failed", "GIT_ERROR"), failed)
        actual = _git(self.repo, "rev-parse", "main")
        self.assertNotEqual(actual, target)
        self.assertEqual(_git(self.repo, "rev-parse", "main^"), target)
        self.assertEqual(_git(self.repo, "show", "-s", "--format=%s", actual), "External commit")
        recovery = failed["details"]["base_recovery"]
        self.assertEqual(recovery["base_branch"], "main")
        self.assertEqual((recovery["expected_head"], recovery["published_head"], recovery["actual_head"]),
                         (base_head, target, actual))
        self.assertEqual(_git(self.repo, "rev-parse", recovery["backup_tag"]), base_head)
        self.assertTrue(recovery["ref_rollback_error"])
        self.assertTrue(recovery["guidance"])
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")

    def test_background_gate_failure_reports_details_receipts_and_allows_retry(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        command, marker = self.failing_gate()
        marker.touch()
        self.register_gates(run_id, command, "")

        status, body = self._post(f"/api/runs/{run_id}/finalize", {
            "action": "approve", "background": True, "note": "Approve the failing gate",
        })
        self.assertEqual(status, 202, body)
        self.assertEqual(body["approval"]["approval_id"], "a1")
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.server.join_background_approvals(timeout=60)
        self.assertEqual((failed["state"], failed["code"], failed["approval_id"]),
                         ("failed", "GATE_FAILED", "a1"), failed)
        gate, = failed["details"]["gates"]
        self.assertEqual((gate["command"], gate["exit_code"], gate["passed"]), (command, 1, False))
        self.assertEqual(set(gate), {"command", "exit_code", "passed", "duration_sec", "output_tail"})
        events = self.store.get_events(run_id, limit=-1)
        final_receipts = [receipt for receipt in gate_receipts(events) if receipt["scope"] == "final"]
        self.assertEqual(
            [(receipt["target_id"], receipt["command"], receipt["exit_code"]) for receipt in final_receipts],
            [(run_id, command, 1)],
        )
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

        marker.unlink()
        status, body = self._post(f"/api/runs/{run_id}/finalize", {
            "action": "approve", "background": True, "note": "Retry after the failed gate",
        })
        self.assertEqual(status, 202, body)
        self.assertNotEqual(body.get("code"), "RUN_BUSY")
        self.assertEqual(body["approval"]["approval_id"], "a2")
        retried = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.server.join_background_approvals(timeout=60)
        self.assertEqual((retried["state"], retried["approval_id"]), ("succeeded", "a2"), retried)
        self.assertEqual(retried["result"]["merged_commit"], _git(self.repo, "rev-parse", "main"))
        self.assertNotEqual(retried["result"]["merged_commit"], base_head)
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")

    def test_second_gate_receipt_retries_the_batch_and_preserves_failure_output(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        first = f'"{sys.executable}" -c "print(\'gate passed\')"'
        second = f'"{sys.executable}" -c "import sys; print(\'gate failed\'); sys.exit(1)"'
        self.register_gates(run_id, first, second)
        store = self.server.store
        original_log_event = store._log_event_in_conn
        attempted_commands: list[str] = []
        retry_codes = [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED_SHAREDCACHE]

        def log_event(conn, rid, kind, **kwargs):
            if kind == "gate_receipt":
                command = kwargs["payload"]["command"]
                attempted_commands.append(command)
                if command == second and retry_codes:
                    exc = sqlite3.OperationalError("Simulated contention writing the second receipt")
                    exc.sqlite_errorcode = retry_codes.pop(0)
                    raise exc
            return original_log_event(conn, rid, kind, **kwargs)

        with patch.object(store, "_log_event_in_conn", side_effect=log_event):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
            self.assertEqual(status, 202, body)
            failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")

        self.assertEqual((failed["state"], failed["code"]), ("failed", "GATE_FAILED"), failed)
        self.assertEqual(attempted_commands, [first, second] * 3)
        receipts = [receipt for receipt in gate_receipts(store.get_events(run_id, limit=-1))
                    if receipt["scope"] == "final"]
        self.assertEqual([(r["command"], r["exit_code"], r["passed"]) for r in receipts],
                         [(first, 0, True), (second, 1, False)])
        self.assertEqual([gate["command"] for gate in failed["details"]["gates"]], [first, second])
        self.assertIn("gate failed", receipts[1]["output_tail"])
        self.assertEqual(failed["details"]["gates"][1]["output_tail"], receipts[1]["output_tail"])

    def test_second_gate_log_open_failure_preserves_receipts_and_details(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        first = f'"{sys.executable}" -c "print(123)"'
        self.register_gates(run_id, first, self.sentinel_command)
        open_log = gates.open_gate_log

        def open_second_log_fails(path: Path, mode: str):
            if path.name == "final-a1-2.log" and mode == "ab":
                raise PermissionError("second live log denied")
            return open_log(path, mode)

        with patch.object(gates, "open_gate_log", side_effect=open_second_log_fails):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
            self.assertEqual(status, 202, body)
            failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")

        self.assertEqual((failed["state"], failed["code"]), ("failed", "GATE_EXECUTION_FAILED"), failed)
        completed, denied = failed["details"]["gates"]
        self.assertEqual((completed["command"], completed["passed"], completed["exit_code"]), (first, True, 0))
        self.assertIn("123", completed["output_tail"])
        self.assertEqual((denied["command"], denied["passed"]), (self.sentinel_command, False))
        self.assertIn("second live log denied", denied["environment_error"])
        events = self.store.get_events(run_id, limit=-1)
        receipts = [json.loads(event["payload_json"]) for event in events if event["kind"] == "gate_receipt"]
        self.assertEqual(
            receipts, [dict(gate, scope="final", target_id=run_id) for gate in (completed, denied)],
        )
        failed_event, = (event for event in events if event["kind"] == "final_gate_failed")
        self.assertEqual(json.loads(failed_event["payload_json"])["details"]["gates"], [completed, denied])
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

    def test_sync_gate_io_exception_keeps_legacy_response_and_no_receipts(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        first = f'"{sys.executable}" -c "print(123)"'
        self.register_gates(run_id, first, self.sentinel_command)
        run_gate = gates.run_gate_command

        async def run(command, **kwargs):
            if command == self.sentinel_command:
                raise PermissionError("second command denied")
            return await run_gate(command, **kwargs)

        with patch.object(gates, "run_gate_command", side_effect=run):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})

        self.assertEqual((status, body), (409, {
            "code": "GATE_EXECUTION_FAILED", "error": "Could not run configured gates: second command denied",
        }))
        events = self.store.get_events(run_id, limit=-1)
        self.assertFalse(gate_receipts(events))
        self.assertFalse(any(event["kind"] == "gate_started" for event in events))
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

    def assert_gate_results_survive_cleanup_failure(self, *, execution_error: bool) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        first, second = (f'"{sys.executable}" -c "print(123)"', f'"{sys.executable}" -c "raise SystemExit(7)"')
        self.register_gates(run_id, first, second)
        git_stdout, run_gate = web_server._git_stdout, gates.run_gate_command
        worktrees = []

        def git(repo, *args):
            if args[:2] == ("worktree", "remove") and Path(args[-1]).parent.name.startswith("baton-gates-"):
                worktrees.append(args[-1])
                raise web_server.GitError("gate worktree remove denied")
            return git_stdout(repo, *args)

        async def run(command, **kwargs):
            if execution_error and command == second:
                raise PermissionError("second command denied")
            return await run_gate(command, **kwargs)

        with (patch.object(web_server, "_git_stdout", side_effect=git),
              patch.object(gates, "run_gate_command", side_effect=run)):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
            self.assertEqual(status, 202, body)
            failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")

        self.assertEqual((failed["state"], failed["code"]),
                         ("failed", "GATE_EXECUTION_FAILED" if execution_error else "GATE_FAILED"), failed)
        completed, rejected = failed["details"]["gates"]
        self.assertEqual((completed["command"], completed["exit_code"]), (first, 0))
        self.assertEqual(rejected["command"], second)
        if execution_error:
            self.assertIn("second command denied", rejected["environment_error"])
        else:
            self.assertEqual(rejected["exit_code"], 7)
        worktree, = worktrees
        self.assertEqual(failed["details"]["worktree_cleanup_error"], {
            "worktree": worktree, "errors": ["gate worktree remove denied"],
        })
        events = self.store.get_events(run_id, limit=-1)
        self.assertEqual(len([event for event in events if event["kind"] == "gate_started"]), 2)
        self.assertEqual(
            [json.loads(event["payload_json"]) for event in events if event["kind"] == "gate_receipt"],
            [dict(result, scope="final", target_id=run_id) for result in (completed, rejected)],
        )
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")

    def test_background_gate_failure_preserves_receipts_when_worktree_removal_fails(self) -> None:
        self.assert_gate_results_survive_cleanup_failure(execution_error=False)

    def test_background_gate_execution_error_survives_worktree_removal_failure(self) -> None:
        self.assert_gate_results_survive_cleanup_failure(execution_error=True)

    def test_successful_gate_receipt_survives_detach_and_temp_cleanup_errors(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        command = f'"{sys.executable}" -c "print(123)"'
        self.register_gates(run_id, command, "")
        cleanup, detach = tempfile.TemporaryDirectory.cleanup, web_server._detach_shared_node_modules
        worktrees = []

        def failing_detach(worktree: Path) -> None:
            if worktree.parent.name.startswith("baton-gates-"):
                worktrees.append(str(worktree))
                raise PermissionError("detach denied")
            detach(worktree)

        def failing_cleanup(temp_dir: tempfile.TemporaryDirectory) -> None:
            cleanup(temp_dir)
            if Path(temp_dir.name).name.startswith("baton-gates-"):
                raise PermissionError("temporary directory cleanup denied")

        with (patch.object(web_server, "_detach_shared_node_modules", side_effect=failing_detach),
              patch.object(tempfile.TemporaryDirectory, "cleanup", new=failing_cleanup)):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
            self.assertEqual(status, 202, body)
            failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")

        self.assertEqual((failed["state"], failed["code"]), ("failed", "GIT_ERROR"), failed)
        worktree, = worktrees
        self.assertEqual(failed["details"]["worktree_cleanup_error"], {
            "worktree": worktree, "errors": ["detach denied", "temporary directory cleanup denied"],
        })
        result, = failed["details"]["gates"]
        self.assertEqual((result["command"], result["exit_code"], result["passed"]), (command, 0, True))
        events = self.store.get_events(run_id, limit=-1)
        self.assertEqual([json.loads(event["payload_json"]) for event in events if event["kind"] == "gate_receipt"],
                         [dict(result, scope="final", target_id=run_id)])
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

    def test_gate_log_write_failure_reaps_process_before_failure_and_lock_release(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        command = self.sentinel_command
        script = self.sentinel.with_name("wait_sentinel.py")
        self.register_gates(run_id, command, "")
        reaped, proceed = threading.Event(), threading.Event()
        processes: list[asyncio.subprocess.Process] = []
        create_shell = asyncio.create_subprocess_shell
        kill_tree = cli_runner.kill_process_tree
        direct_child = process_tree_kill_blocked() is not None

        async def spawn(command, **kwargs):
            # Sandboxed Windows can terminate a directly owned child, but denies taskkill.
            proc = await (asyncio.create_subprocess_exec(sys.executable, str(script), **kwargs)
                          if direct_child else create_shell(command, **kwargs))
            self.timing.mark(f"gate pid={proc.pid}")
            processes.append(proc)
            return proc

        def kill(pid: int) -> None:
            if direct_child:
                processes[0].kill()
            else:
                kill_tree(pid)

        terminate_and_reap = gates.terminate_and_reap_process

        async def hold_after_reap(*args):
            self.timing.mark("process cleanup started")
            await terminate_and_reap(*args)
            self.timing.mark("process cleanup completed")
            reaped.set()
            await asyncio.to_thread(proceed.wait, 20)

        close_log = gates._LiveLog.close

        def close_and_fail(log, exit_code: int, duration_sec: float) -> None:
            close_log(log, exit_code, duration_sec)
            raise OSError("secondary close error")

        with (
            patch.object(asyncio, "create_subprocess_shell", side_effect=spawn),
            patch.object(cli_runner, "kill_process_tree", side_effect=kill),
            patch.object(gates, "terminate_and_reap_process", side_effect=hold_after_reap),
            patch.object(gates._LiveLog, "write", side_effect=OSError("gate log write failed")),
            patch.object(gates._LiveLog, "close", new=close_and_fail),
        ):
            try:
                status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
                self.assertEqual(status, 202, body)
                with self.timing.diagnose(self.store, run_id):
                    self.assertTrue(reaped.wait(10), "Gate process not reaped in 10s")
                proc, = processes
                self.assertIsNotNone(proc.returncode)
                self.assertTrue(self.store.has_run_executor(run_id))
                self.assertEqual(self._get(f"/api/runs/{run_id}/approval")[1]["approval"]["state"], "running")
                proceed.set()
                failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
                self.assertEqual((failed["state"], failed["code"]), ("failed", "GATE_EXECUTION_FAILED"), failed)
                result, = failed["details"]["gates"]
                self.assertIn("gate log write failed", result["environment_error"])
                self.assertFalse(self.store.has_run_executor(run_id))
            finally:
                proceed.set()
                self.sentinel.touch()
                self.server.join_background_approvals(timeout=20)

    def test_background_integration_conflict_reports_conflicts_and_base_head(self) -> None:
        self.external_commit("shared.txt", "base version\n")
        run_id = self.launch()
        self.commit_run(run_id, "shared.txt", "run version\n")
        base_head = self.external_commit("shared.txt", "main version\n")

        status, body = self._post(f"/api/runs/{run_id}/finalize", {
            "action": "approve", "background": True,
        })
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.server.join_background_approvals(timeout=60)
        self.assertEqual((failed["state"], failed["code"]), ("failed", "INTEGRATION_CONFLICT"), failed)
        self.assertEqual(failed["details"]["conflicts"], ["shared.txt"])
        self.assertEqual(failed["details"]["base_head"], base_head)
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)

    def test_failure_event_survives_sqlite_contention_without_restoring_stash_twice(self) -> None:
        self.external_commit("shared.txt", "base version\n")
        run_id = self.launch()
        self.commit_run(run_id, "shared.txt", "run version\n")
        base_head = self.external_commit("shared.txt", "main version\n")
        local_file = self.repo / "local.txt"
        local_file.write_text("my work", encoding="utf-8")
        store = self.server.store
        original_log_event = store.log_event
        original_connect = store._connect
        failure_started, database_busy = threading.Event(), threading.Event()
        write_blocked, allow_retry = threading.Event(), threading.Event()
        contention_codes: list[int] = []

        @contextmanager
        def short_busy_connect():
            with original_connect() as conn:
                conn.execute("PRAGMA busy_timeout = 100")
                yield conn

        def log_event(rid: str, kind: str, **kwargs: Any) -> None:
            if kind != "final_gate_failed":
                original_log_event(rid, kind, **kwargs)
                return
            if not contention_codes:
                failure_started.set()
                if not database_busy.wait(20):
                    raise TimeoutError("Test did not lock the approval database")
                try:
                    original_log_event(rid, kind, **kwargs)
                except sqlite3.OperationalError as exc:
                    contention_codes.append(exc.sqlite_errorcode)
                    write_blocked.set()
                    raise
            else:
                if not allow_retry.wait(20):
                    raise TimeoutError("Test did not release the approval database")
                original_log_event(rid, kind, **kwargs)

        path = f"/api/runs/{run_id}"
        with (
            patch.object(store, "_connect", short_busy_connect),
            patch.object(store, "log_event", side_effect=log_event),
            patch.object(web_server, "_restore_approval_stash", wraps=web_server._restore_approval_stash) as restore,
        ):
            try:
                status, body = self._post(f"{path}/finalize", {
                    "action": "approve", "background": True, "stash_dirty": True,
                })
                self.assertEqual(status, 202, body)
                self.assertTrue(failure_started.wait(20))
                with self.store._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    database_busy.set()
                    self.assertTrue(write_blocked.wait(20))
                    self.assertEqual([code & 0xFF for code in contention_codes], [sqlite3.SQLITE_BUSY])
                    self.assertEqual(self._get(f"{path}/approval")[1]["approval"]["state"], "running")
            finally:
                database_busy.set()
                allow_retry.set()
                self.server.join_background_approvals(timeout=30)
            self.assertEqual(restore.call_count, 1)

        status, snapshot = self._get(f"{path}/approval")
        self.assertEqual(status, 200, snapshot)
        failed = snapshot["approval"]
        self.assertEqual((failed["state"], failed["code"]), ("failed", "INTEGRATION_CONFLICT"), failed)
        self.assertEqual(failed["details"]["conflicts"], ["shared.txt"])
        self.assertEqual(failed["details"]["base_head"], base_head)
        self.assertEqual(local_file.read_text(encoding="utf-8"), "my work")
        failures = [event for event in self.store.get_events(run_id, limit=-1)
                    if event["kind"] == "final_gate_failed"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(json.loads(failures[0]["payload_json"])["details"], failed["details"])

    def test_sync_integration_conflict_precedes_invalid_gate_configuration(self) -> None:
        self.external_commit("shared.txt", "base version\n")
        run_id = self.launch()
        self.commit_run(run_id, "shared.txt", "run version\n")
        base_head = self.external_commit("shared.txt", "main version\n")
        self.register_gates(run_id, "unused", "")
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET gate_commands_json = 'null' WHERE run_id = ?", (run_id,))

        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual((status, body.get("code")), (409, "INTEGRATION_CONFLICT"), body)
        self.assertEqual(body["conflicts"], ["shared.txt"])
        self.assertEqual(body["base_head"], base_head)
        self.assertFalse(self.store.has_run_executor(run_id))

        self.external_commit("shared.txt", "base version\n")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual((status, body.get("code")), (409, "INVALID_GATES"), body)

    def test_failed_worker_retries_a_busy_execution_lock_release(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        command, marker = self.failing_gate()
        marker.touch()
        self.register_gates(run_id, command, "")
        release = self.server.store.release_run_execution
        busy = sqlite3.OperationalError("database is locked")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY

        def release_after_busy(run_id: str, token: str) -> None:
            if release_attempt.call_count == 1:
                raise busy
            release(run_id, token)

        path = f"/api/runs/{run_id}/finalize"
        approve = {"action": "approve", "background": True}
        with patch.object(self.server.store, "release_run_execution", side_effect=release_after_busy) as release_attempt:
            status, body = self._post(path, approve)
            self.assertEqual(status, 202, body)
            failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
            self.assertEqual((failed["state"], failed.get("code")), ("failed", "GATE_FAILED"), failed)
            self.assertEqual(release_attempt.call_count, 2)

        marker.unlink()
        status, body = self._post(path, approve)
        self.assertEqual(status, 202, body)
        succeeded = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((succeeded["state"], succeeded["approval_id"]), ("succeeded", "a2"), succeeded)

    def test_approve_rejects_dirty_worktree_without_start_event(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        local = self.repo / "local.txt"
        local.write_text("local work", encoding="utf-8")

        for payload in ({"action": "approve", "background": True}, {"action": "approve"}):
            status, body = self._post(f"/api/runs/{run_id}/finalize", payload)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["code"], "DIRTY_WORKTREE")
            self.assertEqual(body["dirty_files"], ["local.txt"])
            self.assertEqual(body["dirty_entries"], [{"path": "local.txt", "status": "untracked"}])
            events = self.store.get_events(run_id, limit=-1)
            self.assertTrue({"final_gate_started"}.isdisjoint(event["kind"] for event in events))
            self.assertEqual(self._get(f"/api/runs/{run_id}/approval"),
                             (200, {"run_id": run_id, "approval": None}))
            self.assertEqual(local.read_text(encoding="utf-8"), "local work")
            self.assertEqual(_git(self.repo, "stash", "list"), "")
            self.assertFalse(self.store.has_run_executor(run_id))
            self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
            self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")
        self.server.join_background_approvals(timeout=60)

    def assert_dirty_after_stash_preserves_draft(self, *, background: bool) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        draft = self.repo / "draft.txt"
        draft.write_text("draft to keep", encoding="utf-8")
        remaining = self.repo / "concurrent.txt"
        original_stash = web_server.stash_uncommitted_changes

        def stash(repo, message):
            stashed = original_stash(repo, message)
            remaining.write_text("concurrent edit", encoding="utf-8")
            return stashed

        payload = {"action": "approve", "stash_dirty": True}
        if background:
            payload["background"] = True
        with patch.object(web_server, "stash_uncommitted_changes", side_effect=stash):
            status, body = self._post(f"/api/runs/{run_id}/finalize", payload)

        self.assertEqual(status, 409, body)
        self.assertEqual((body["code"], body["dirty_files"]), ("DIRTY_WORKTREE", ["concurrent.txt"]))
        self.assertFalse(draft.exists())
        self.assertEqual(remaining.read_text(encoding="utf-8"), "concurrent edit")
        self.assertEqual(len(_git(self.repo, "stash", "list").splitlines()), 1)
        self.assertEqual(_git(self.repo, "show", "stash@{0}^3:draft.txt"), "draft to keep")
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertNotIn("final_gate_started", {event["kind"] for event in self.store.get_events(run_id, limit=-1)})

    def test_sync_approval_preserves_stash_when_worktree_is_still_dirty(self) -> None:
        self.assert_dirty_after_stash_preserves_draft(background=False)

    def test_background_approval_preserves_stash_when_worktree_is_still_dirty(self) -> None:
        self.assert_dirty_after_stash_preserves_draft(background=True)

    def test_background_success_reports_stashed_result(self) -> None:
        run_id = self.launch()
        result_sha = self.commit_run(run_id, "feature.txt", "approved feature\n")
        local = self.repo / "local.txt"
        local.write_text("local work", encoding="utf-8")

        status, body = self._post(f"/api/runs/{run_id}/finalize", {
            "action": "approve", "background": True, "stash_dirty": True,
        })
        self.assertEqual(status, 202, body)
        self.assertEqual(body["approval"]["approval_id"], "a1")
        approved = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.server.join_background_approvals(timeout=60)
        self.assertEqual(approved["state"], "succeeded", approved)
        stashed = approved["result"]["stashed"]
        self.assertTrue(stashed)
        self.assertTrue(stashed["stash_sha"])
        self.assertEqual(stashed["files"], ["local.txt"])
        self.assertFalse(local.exists())
        self.assertTrue(_git(self.repo, "stash", "list"))
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(_git(self.repo, "rev-parse", "main"), result_sha)
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")

        _git(self.repo, "switch", "-c", "other")
        approval_url = f"/api/runs/{run_id}/approval"
        pending = self._get(approval_url)[1]["approval"]["result"]["stashed"]
        self.assertFalse(pending["restore_allowed"])
        self.assertIn("refs/heads/main", pending["restore_guidance"])
        restore = "/api/workspace/stash/restore"
        payload = {"stash_sha": stashed["stash_sha"]}
        status, body = self._post(restore, payload)
        self.assertEqual((status, body.get("code")), (409, "STASH_CHECKOUT_CHANGED"))
        self.assertFalse(local.exists())
        _git(self.repo, "switch", "main")
        self.assertEqual(self._post(restore, payload)[0], 200)
        self.assertEqual(local.read_text(encoding="utf-8"), "local work")
        self.assertIsNone(self._get(approval_url)[1]["approval"]["result"]["stashed"])

    def test_interrupted_approval_and_dead_executor_lock_allow_reapproval(self) -> None:
        run_id = self.launch()
        result_sha = self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = _git(self.repo, "rev-parse", "main")
        self.store.log_event(run_id, "final_gate_started", actor="human", message="Approve before restart", payload={
            "approval_id": "a1", "stashed": None, "result_sha": result_sha, "base_head": base_head,
        })

        status, body = self._get(f"/api/runs/{run_id}/approval")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["approval"]["approval_id"], "a1")
        self.assertEqual(body["approval"]["state"], "interrupted")
        self.assertIsNone(body["approval"]["stashed"])
        self.assertFalse(self.store.has_run_executor(run_id))

        unrelated_token = self.store.claim_run_execution(run_id)
        try:
            status, body = self._get(f"/api/runs/{run_id}/approval")
            self.assertEqual((status, body["approval"]["state"]), (200, "interrupted"), body)
        finally:
            self.store.release_run_execution(run_id, unrelated_token)

        process = subprocess.Popen([sys.executable, "-c", "pass"])
        self.assertEqual(process.wait(timeout=30), 0)
        token = f"pid:{process.pid}:0:x"
        with self.store._connect() as conn:
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)", (run_id, token))
            conn.execute(
                "INSERT INTO run_background_approvals (run_id, started_event_id) "
                "SELECT run_id, id FROM events WHERE run_id = ? AND kind = 'final_gate_started'",
                (run_id,),
            )
        status, body = self._get(f"/api/runs/{run_id}/approval")
        self.assertEqual((status, body["approval"]["state"]), (200, "interrupted"), body)

        status, body = self._post(f"/api/runs/{run_id}/finalize", {
            "action": "approve", "background": True, "note": "Approve again after the restart",
        })
        self.assertEqual(status, 202, body)
        self.assertEqual(body["approval"]["approval_id"], "a2")
        approved = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.server.join_background_approvals(timeout=60)
        self.assertEqual((approved["state"], approved["approval_id"]), ("succeeded", "a2"), approved)
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(_git(self.repo, "rev-parse", "main"), result_sha)
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")

    def test_result_sha_change_hides_failed_and_interrupted_approvals(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        self.external_commit()
        command, marker = self.failing_gate()
        marker.touch()
        self.register_gates(run_id, command, "")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.server.join_background_approvals(timeout=60)
        self.assertEqual((failed["state"], failed["code"]), ("failed", "GATE_FAILED"), failed)

        second_sha = self.commit_run(run_id, "follow-up.txt", "follow-up\n")
        self.assertEqual(self._get(f"/api/runs/{run_id}/approval"),
                         (200, {"run_id": run_id, "approval": None}))
        self.store.log_event(run_id, "final_gate_started", actor="human", message="Interrupted after a restart",
                             payload={
                                 "approval_id": "a2", "stashed": None, "result_sha": second_sha,
                                 "base_head": _git(self.repo, "rev-parse", "main"),
                             })
        status, body = self._get(f"/api/runs/{run_id}/approval")
        self.assertEqual(status, 200, body)
        self.assertEqual((body["approval"]["state"], body["approval"]["approval_id"]),
                         ("interrupted", "a2"))
        self.commit_run(run_id, "follow-up-2.txt", "follow-up 2\n")
        self.assertEqual(self._get(f"/api/runs/{run_id}/approval"),
                         (200, {"run_id": run_id, "approval": None}))

    def test_sync_success_after_background_failure_hides_failed_approval(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        command, marker = self.failing_gate()
        marker.touch()
        self.register_gates(run_id, command, "")

        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.server.join_background_approvals(timeout=60)
        self.assertEqual((failed["state"], failed["code"], failed["approval_id"]),
                         ("failed", "GATE_FAILED", "a1"), failed)

        marker.unlink()
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "COMPLETED")
        self.assertEqual(body["merged_commit"], _git(self.repo, "rev-parse", "main"))
        self.assertNotEqual(body["merged_commit"], base_head)
        self.assertEqual(self._get(f"/api/runs/{run_id}/approval"),
                         (200, {"run_id": run_id, "approval": None}))
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")

    def test_sync_reapproval_after_background_undo_does_not_reuse_old_approval(self) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "first result\n")
        self.external_commit()
        command, _ = self.failing_gate()
        self.register_gates(run_id, command, "")
        path = f"/api/runs/{run_id}"

        status, body = self._post(f"{path}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        succeeded = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual(succeeded["state"], "succeeded", succeeded)
        self.assertEqual(len(succeeded["result"]["gates"]), 1)
        status, body = self._post(f"{path}/rollback", {"mode": "undo"})
        self.assertEqual((status, body.get("status")), (200, "PAUSED"), body)
        self.assertEqual(self._get(f"{path}/approval"), (200, {"run_id": run_id, "approval": None}))

        self.commit_run(run_id, "feature.txt", "second result\n")
        status, body = self._post(f"{path}/finalize", {"action": "approve"})
        self.assertEqual((status, body.get("status")), (200, "COMPLETED"), body)
        self.assertNotEqual(body["merged_commit"], succeeded["result"]["merged_commit"])
        self.assertEqual(len(body["gates"]), 1)
        self.assertEqual(self._get(f"{path}/approval"), (200, {"run_id": run_id, "approval": None}))

    def check_redirected_gate_log(self, redirect: Callable[[Path, Path], None], *, directory: bool) -> None:
        run_id = self.launch()
        self.commit_run(run_id, "feature.txt", "approved feature\n")
        base_head = self.external_commit()
        command, _ = self.failing_gate()
        self.register_gates(run_id, command, "")
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = "final-a1-1"
        external_log = outside / f"{key}.log"
        external_log.write_bytes(b"outside the run")
        gates = self.repo / ".baton" / "runs" / run_id / "gates"
        if directory:
            redirect(gates, outside)
        else:
            gates.mkdir(parents=True, exist_ok=True)
            redirect(gates / external_log.name, external_log)

        path = f"/api/runs/{run_id}"
        status, body = self._post(f"{path}/finalize", {"action": "approve", "background": True})
        self.assertEqual(status, 202, body)
        failed = self.wait_for_approval(run_id, lambda approval: approval["state"] != "running")
        self.assertEqual((failed["state"], failed.get("code")), ("failed", "GATE_EXECUTION_FAILED"), failed)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertEqual(external_log.read_bytes(), b"outside the run")
        self.assert_error(self._get(f"{path}/gate-logs/{key}"), 404)

    def test_final_log_rejects_redirected_directory(self) -> None:
        def redirect(path: Path, target: Path) -> None:
            if sys.platform == "win32":
                result = subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", str(path), str(target)],
                    check=False, capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            else:
                path.symlink_to(target, target_is_directory=True)

        self.check_redirected_gate_log(redirect, directory=True)

    def test_final_log_rejects_linked_file(self) -> None:
        self.check_redirected_gate_log(Path.hardlink_to, directory=False)


class TestGateSuiteCallbackErrors(unittest.TestCase):
    """A failing progress callback is a gate result only where command errors are captured."""

    def test_callback_error_propagates_unless_command_errors_are_captured(self) -> None:
        def broken_callback(index: int, total: int, command: str) -> Path | None:
            raise sqlite3.OperationalError("database is locked")

        command = f'"{sys.executable}" -c "pass"'
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(sqlite3.OperationalError):
                asyncio.run(gates.run_gate_suite([command], Path(tmp), on_command_start=broken_callback))
            suite = asyncio.run(gates.run_gate_suite(
                [command], Path(tmp), on_command_start=broken_callback, capture_command_errors=True,
            ))
        self.assertFalse(suite.passed)
        self.assertEqual(len(suite.results), 1)
        self.assertIsNotNone(suite.results[0].environment_error)

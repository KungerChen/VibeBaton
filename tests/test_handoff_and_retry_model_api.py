"""Phase 23 HTTP contract for handoff, return, and one-time model retries.

GET /api/runs/{id}/handoff reads the takeover and model options.
POST /api/runs/{id}/handoff prepares a takeover or returns a manual commit.
POST /api/runs/{id}/retry accepts an optional retry_model.

Work record 20261211-053800-p23-m2-t1-handoff-api (PST).
Scope covers the two HTTP modules and this test suite in baton/822ee3/m2-t1.
The specified gate passed 122 tests on its first run. The final parallel
gate passed 227 tests across this module, test_failure_diagnosis_web,
test_web_server, test_guided_api, and test_scene_mode_api. The tests use real
isolated Git repositories and SQLite with simulated readiness and daemon
launch. The diff base is 0b115b6. Self-tested, pending user acceptance.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.readiness_fixtures import make_readiness_snapshot
from tests.test_failure_diagnosis import FailedRun
from tests.test_failure_diagnosis_web import CONFIG_TOML, _ServerCase
from vibebaton import cli_registry, diagnosis, web_server
from vibebaton.db import StateStore
from vibebaton.schemas import RunStatus, TaskStatus

MODEL = "agy_sub:gemini-4-carbon@medium"
HTTP_MODEL = "dsh_deepseek:deepseek-v4-pro@high"
DAEMON_PID = 4242


class HandoffAndRetryModelApiTests(_ServerCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "0",
        }))
        self.enterContext(patch.object(cli_registry, "_SCAN_CACHE", {}))
        self.enterContext(patch.object(cli_registry, "resolve_cli_binary", side_effect=lambda name: f"/fake/bin/{name}"))
        self.cli_probe = self.enterContext(patch.object(cli_registry, "_probe", return_value=(0, "test version")))
        self.failed = FailedRun(self)
        self.store = self.failed.store
        self.run_id = self.failed.run_id
        self.start_server(self.failed.repo)
        self.server.store = self.store
        os.environ["DEEPSEEK_API_KEY"] = "fixture-key"
        self.spawner = self.enterContext(patch.object(self.server, "daemon_spawner", return_value=DAEMON_PID))
        self.config_path.write_text(CONFIG_TOML + """
[providers.dsh_deepseek]
type = "http"
base_url = "https://example.invalid/v1"
api_key_env = "DEEPSEEK_API_KEY"
""", encoding="utf-8")
        self.cfg = self.server.loader.reload(force=True)

    @property
    def path(self) -> str:
        return f"/api/runs/{self.run_id}"

    def git(self, *args: str) -> str:
        return self.failed.fixture.git(*args)

    def prepare(self) -> dict[str, Any]:
        status, body = self.request("POST", self.path + "/handoff", {"action": "prepare"})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"run_id", "handoff"})
        self.assertEqual(body["run_id"], self.run_id)
        self.assertTrue(body["handoff"]["worktree_exists"])
        return body["handoff"]

    def commit(self, worktree: Path) -> str:
        (worktree / "repair.txt").write_text("manual repair\n", encoding="utf-8")
        self.git("-C", str(worktree), "add", "repair.txt")
        self.git("-C", str(worktree), "commit", "-m", "Repair the milestone")
        return self.git("-C", str(worktree), "rev-parse", "HEAD")

    def post_return(self, **fields: Any) -> tuple[int, dict[str, Any]]:
        return self.request("POST", self.path + "/handoff", {"action": "return", **fields})

    def assert_conflict(self, result: tuple[int, dict[str, Any]], code: str) -> dict[str, Any]:
        status, body = result
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], code)
        self.spawner.assert_not_called()
        return body

    def events(self) -> list[dict[str, Any]]:
        return self.store.get_events(self.run_id, limit=-1)

    def failure_state(self) -> tuple[Any, ...]:
        return (
            self.store.get_run(self.run_id), self.store.get_tasks(self.run_id),
            self.store.get_milestones(self.run_id), self.events(),
        )

    def record_model(self, role: str, spec: str, *, milestone_id: str | None = None) -> None:
        provider, model = spec.split(":", 1)
        self.store.log_event(
            self.run_id, "role_completed", milestone_id=milestone_id,
            payload={"role": role, "provider": provider, "model": model},
        )

    def make_planning_failure(self) -> None:
        self.run_id = fx.legacy_sample(self.store, self.store.create_run(self.failed.repo, self.failed.fixture.root / "rfc.md"))
        self.store.update_run_status(self.run_id, RunStatus.FAILED, summary="Planning failed")

    def test_get_handoff_is_read_only_and_uses_scene_options(self) -> None:
        with self.store._connect() as conn:
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, 'stale')", (self.run_id,))
        refs = self.git("show-ref", "--head")
        worktrees = self.git("worktree", "list", "--porcelain")
        events = self.events()
        with patch("vibebaton.db._is_lock_token_alive", return_value=False):
            status, body = self.request("GET", self.path + "/handoff")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"run_id", "handoff", "failed_models", "retry_models"})
        self.assertEqual(body["run_id"], self.run_id)
        self.assertEqual(body["failed_models"], ["codex_sub:gpt-6.2-sol@max"])
        self.assertFalse(body["handoff"]["worktree_exists"])
        self.assertFalse(Path(body["handoff"]["worktree_path"]).exists())
        self.assertEqual(self.git("show-ref", "--head"), refs)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), worktrees)
        self.assertEqual(self.events(), events)
        with self.store._connect() as conn:
            lock = conn.execute("SELECT token FROM run_execution_locks WHERE run_id = ?", (self.run_id,)).fetchone()
        self.assertIsNotNone(lock)
        self.assertEqual(lock["token"], "stale")

        status, scenes = self.request("GET", "/api/scene-mode")
        self.assertEqual(status, 200, scenes)
        self.assertIn("dsh_deepseek", {option["provider"] for option in scenes["options"]})
        self.assertEqual(body["retry_models"], [
            option for option in scenes["options"] if self.cfg.providers[option["provider"]].type != "http"
        ])

    def test_handoff_unknown_run_is_404(self) -> None:
        path = "/api/runs/unknown-run/handoff"
        self.assertEqual(self.request("GET", path)[0], 404)
        for action in ("prepare", "return"):
            with self.subTest(action=action):
                self.assertEqual(self.request("POST", path, {"action": action, "idempotency_key": "missing"})[0], 404)

    def test_get_handoff_uses_only_current_milestone_executor_models(self) -> None:
        self.store.update_task(self.run_id, "T1", status=TaskStatus.PASSED)
        self.record_model("critical_executor", "codex_sub:earlier", milestone_id="M1")
        self.store.log_event(self.run_id, "failure_retried")
        self.record_model("critical_executor", "codex_sub:zeta@max", milestone_id="M1")
        self.record_model("critical_executor", MODEL, milestone_id="M1")
        self.record_model("critical_executor", MODEL, milestone_id="M1")
        self.record_model("critical_executor", "codex_sub:other-milestone", milestone_id="M2")
        self.record_model("milestone_reviewer", "agy_sub:reviewer", milestone_id="M1")
        status, body = self.request("GET", self.path + "/handoff")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["failed_models"], [MODEL, "codex_sub:zeta@max"])

    def test_planning_failure_lists_and_accepts_http_models(self) -> None:
        self.make_planning_failure()
        self.record_model("tactical_planner", "codex_sub:old-planner")
        self.store.log_event(self.run_id, "failure_retried")
        self.record_model("tactical_planner", MODEL)
        self.record_model("critical_executor", "codex_sub:executor")
        status, body = self.request("GET", self.path + "/handoff")
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["handoff"])
        self.assertEqual(body["failed_models"], [MODEL])
        self.assertIn("dsh_deepseek", {option["provider"] for option in body["retry_models"]})
        self.assert_conflict(self.post_return(), "HANDOFF_UNAVAILABLE")
        status, retry = self.request("POST", self.path + "/retry", {"retry_model": HTTP_MODEL})
        self.assertEqual(status, 200, retry)
        self.assertEqual(retry["applied"]["retry_model"], HTTP_MODEL)

    def test_prepare_keeps_checkout_and_baseline_after_recreation(self) -> None:
        initial = self.prepare()
        worktree = Path(initial["worktree_path"])
        committed = self.commit(worktree)
        draft = worktree / "draft.txt"
        draft.write_text("unfinished", encoding="utf-8")
        again = self.prepare()
        self.assertEqual(draft.read_text(encoding="utf-8"), "unfinished")
        self.assertEqual(again["baseline_sha"], initial["baseline_sha"])
        self.assertEqual(again["head_sha"], committed)
        prepared = [event for event in self.events() if event["kind"] == "handoff_worktree_prepared"]
        self.assertEqual([event["actor"] for event in prepared], ["human"])

        draft.unlink()
        self.assertTrue(worktree.resolve().is_relative_to(self.failed.repo))
        shutil.rmtree(worktree)
        recreated = self.prepare()
        self.assertEqual(recreated["baseline_sha"], initial["baseline_sha"])
        self.assertEqual(recreated["head_sha"], committed)
        self.assertEqual(recreated["ahead_commits"], 1)
        self.assertTrue(recreated["can_return"])

    def test_dirty_checkout_blocks_return_and_retry_before_model_validation(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        draft = worktree / "draft.txt"
        draft.write_text("unfinished", encoding="utf-8")
        worktrees = self.git("worktree", "list", "--porcelain")
        events = self.events()
        for endpoint, payload in (
            ("/handoff", {"action": "return"}),
            ("/retry", {"retry_model": "unknown:model"}),
        ):
            with self.subTest(endpoint=endpoint):
                body = self.assert_conflict(self.request("POST", self.path + endpoint, payload), "WORKTREE_DIRTY")
                self.assertEqual(body["dirty_files"], ["draft.txt"])
                self.assertEqual(draft.read_text(encoding="utf-8"), "unfinished")
                self.assertEqual(self.git("worktree", "list", "--porcelain"), worktrees)
                self.assertEqual(self.events(), events)

    def test_return_requires_a_new_commit(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        self.assert_conflict(self.post_return(), "NO_HANDOFF_COMMIT")
        self.assertTrue(worktree.is_dir())

    def test_return_rejects_reset_to_baseline_after_inspection(self) -> None:
        info = self.prepare()
        worktree = Path(info["worktree_path"])
        self.commit(worktree)
        before = self.failure_state()
        inspect_handoff = web_server.handoff.inspect_handoff

        def reset_after_inspection(*args: Any) -> dict[str, Any] | None:
            inspected = inspect_handoff(*args)
            self.git("-C", str(worktree), "reset", "--hard", info["baseline_sha"])
            return inspected

        with patch.object(web_server.handoff, "inspect_handoff", side_effect=reset_after_inspection):
            self.assert_conflict(self.post_return(), "NO_HANDOFF_COMMIT")

        self.assertTrue(worktree.is_dir())
        self.assertEqual(self.git("-C", str(worktree), "rev-parse", "HEAD"), info["baseline_sha"])
        self.assertEqual(self.failure_state(), before)

    def test_return_rejects_a_new_tip_after_inspection_and_can_be_retried(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        first_commit = self.commit(worktree)
        before = self.failure_state()
        inspect_handoff = web_server.handoff.inspect_handoff

        def commit_after_inspection(*args: Any) -> dict[str, Any] | None:
            inspected = inspect_handoff(*args)
            self.git("-C", str(worktree), "commit", "--allow-empty", "-m", "Update the repair")
            return inspected

        request = {"idempotency_key": "return-after-refresh"}
        with patch.object(web_server.handoff, "inspect_handoff", side_effect=commit_after_inspection):
            body = self.assert_conflict(self.post_return(**request), "INVALID_HANDOFF_BASE")
            self.assertIn("refresh", body["error"])

        self.assertTrue(worktree.is_dir())
        current_sha = self.git("-C", str(worktree), "rev-parse", "HEAD")
        self.assertNotEqual(current_sha, first_commit)
        self.assertEqual(self.failure_state(), before)

        status, body = self.request("GET", self.path + "/handoff")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["handoff"]["head_sha"], current_sha)
        status, body = self.post_return(**request)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["handoff_sha"], current_sha)
        self.spawner.assert_called_once()

    def test_return_requires_the_run_base_ancestry(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        self.commit(worktree)
        self.failed.fixture.add_commit("new-base.txt", "new integration base", "Advance the integration base")
        self.git("branch", self.cfg.daemon.dev_branch)
        self.assert_conflict(self.post_return(), "INVALID_HANDOFF_BASE")
        self.assertTrue(worktree.is_dir())

    def test_return_requires_failed_status(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.PAUSED)
        self.assert_conflict(self.post_return(), "RUN_NOT_FAILED")
        self.assert_conflict(self.request("POST", self.path + "/handoff", {"action": "prepare"}), "RUN_NOT_FAILED")

    def test_return_blocks_live_executor_stop_request_and_open_decision(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        self.commit(worktree)

        self.store.update_run_status(self.run_id, RunStatus.PAUSED)
        token = self.store.claim_run_execution(self.run_id)
        try:
            self.store.update_run_status(self.run_id, RunStatus.FAILED)
            self.assert_conflict(self.post_return(), "RUN_BUSY")
            self.assertTrue(worktree.is_dir())
        finally:
            self.store.release_run_execution(self.run_id, token)

        self.store.request_run_stop(self.run_id)
        self.assert_conflict(self.post_return(), "RUN_BUSY")
        self.assertTrue(worktree.is_dir())
        self.store.abort_run_stop(self.run_id, "Test stop released")

        self.store.update_run_status(self.run_id, RunStatus.PAUSED)
        self.store.open_decision(self.run_id, "general", None, None, None)
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        self.assert_conflict(self.post_return(), "RUN_BUSY")
        self.assertTrue(worktree.is_dir())

    def test_retry_with_an_open_decision_preserves_the_failed_run(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        self.store.update_run_status(self.run_id, RunStatus.PAUSED)
        decision_id = self.store.open_decision(self.run_id, "general", None, None, None)
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        before = self.failure_state()
        worktrees = self.git("worktree", "list", "--porcelain")

        self.assert_conflict(self.request("POST", self.path + "/retry"), "RUN_BUSY")

        self.assertTrue(worktree.is_dir())
        self.assertEqual(self.git("worktree", "list", "--porcelain"), worktrees)
        self.assertEqual(self.failure_state(), before)
        self.assertEqual([item["decision_id"] for item in self.store.list_open_decisions(self.run_id)], [decision_id])

    def test_return_with_legacy_pending_signoff_preserves_the_failed_run(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        sha = self.commit(worktree)
        self.store.log_event(
            self.run_id, "waiting_human_decision", milestone_id="M1", payload={"decision_kind": "milestone_signoff"},
        )
        self.assertEqual(self.store.list_open_decisions(self.run_id), [])
        before = self.failure_state()
        worktrees = self.git("worktree", "list", "--porcelain")

        self.assert_conflict(self.post_return(idempotency_key="return-with-signoff"), "RUN_BUSY")

        self.assertTrue(worktree.is_dir())
        self.assertEqual(self.git("worktree", "list", "--porcelain"), worktrees)
        self.assertEqual(self.git("-C", str(worktree), "rev-parse", "HEAD"), sha)
        self.assertEqual(self.failure_state(), before)

    def test_return_rechecks_admission_after_inspecting_the_commit(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        sha = self.commit(worktree)
        run, tasks, milestones, events = self.failure_state()
        inspect_handoff = web_server.handoff.inspect_handoff

        def request_stop_after_inspection(*args: Any) -> dict[str, Any] | None:
            info = inspect_handoff(*args)
            self.store.request_run_stop(self.run_id)
            return info

        with patch.object(web_server.handoff, "inspect_handoff", side_effect=request_stop_after_inspection):
            self.assert_conflict(self.post_return(), "RUN_BUSY")

        self.assertEqual(self.git("-C", str(worktree), "rev-parse", "HEAD"), sha)
        self.assertEqual(self.store.get_run(self.run_id)["status"], run["status"])
        self.assertTrue(self.store.is_stop_requested(self.run_id))
        self.assertEqual(self.store.get_tasks(self.run_id), tasks)
        self.assertEqual(self.store.get_milestones(self.run_id), milestones)
        self.assertEqual(self.events(), events)

    def test_handoff_return_persists_commit_and_replays_without_resuming_twice(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        sha = self.commit(worktree)
        event_count = len(self.events())
        request = {"idempotency_key": "handoff-1", "note": " reviewed the repair "}
        status, result = self.post_return(**request)
        self.assertEqual(status, 200, result)
        applied = {"handoff_sha": sha, "note": "reviewed the repair"}
        self.assertEqual(result, {
            "run_id": self.run_id, "status": "RUNNING", "milestone_id": "M1", "handoff_sha": sha,
            "retried_tasks": ["T1"], "daemon_pid": DAEMON_PID, "applied": applied,
        })
        self.assertFalse(worktree.exists())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{self.failed.branch}"), sha)
        self.assertEqual(self.store.get_tasks(self.run_id)[0]["status"], "PASSED")
        events = self.events()
        self.assertEqual([event["kind"] for event in events[event_count:]],
                         ["manual_handoff_returned", "failure_retried", "run_resumed", "daemon_spawned"])
        self.assertEqual(events[-2]["message"], "Run resumed after manual handoff")
        self.assertEqual(self.post_return(**request), (200, {
            "run_id": self.run_id, "status": "RUNNING", "retried_tasks": ["T1"],
            "applied": applied, "replayed": True,
        }))
        self.assertEqual(self.post_return(**{**request, "note": 1})[0], 400)
        self.assertEqual(self.request("POST", self.path + "/retry", {"idempotency_key": "handoff-1"})[0], 400)
        self.assertEqual(self.events(), events)
        self.spawner.assert_called_once_with(self.failed.repo, self.config_path, self.run_id)

    def test_return_holds_milestone_ref_while_recording_the_receipt(self) -> None:
        info = self.prepare()
        worktree = Path(info["worktree_path"])
        sha = self.commit(worktree)
        ref = f"refs/heads/{info['branch_name']}"
        log_event = self.store._log_event_in_conn

        def move_ref_while_recording(conn: Any, run_id: str, kind: str, **kwargs: Any) -> Any:
            if kind == "manual_handoff_returned":
                self.assertFalse(worktree.exists())
                moved = subprocess.run(
                    ["git", "-C", str(self.failed.repo), "-c", "core.filesRefLockTimeout=0",
                     "update-ref", ref, info["baseline_sha"], sha],
                    capture_output=True, check=False,
                )
                self.assertNotEqual(moved.returncode, 0)
                self.assertIn(b"cannot lock ref", moved.stderr)
            return log_event(conn, run_id, kind, **kwargs)

        with patch.object(self.store, "_log_event_in_conn", side_effect=move_ref_while_recording):
            status, result = self.post_return()

        self.assertEqual(status, 200, result)
        self.assertEqual(result["handoff_sha"], sha)
        self.assertEqual(self.git("rev-parse", ref), sha)
        self.git("update-ref", ref, sha, sha)  # The ref is writable again once the transaction is finished.

    def test_return_rejects_a_retry_key(self) -> None:
        retry = {"idempotency_key": "retry-1"}
        status, result = self.request("POST", self.path + "/retry", retry)
        self.assertEqual(status, 200, result)
        self.store.update_task(self.run_id, "T1", status=TaskStatus.FAILED)
        self.store.update_milestone(self.run_id, "M1", TaskStatus.FAILED)
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        worktree = Path(self.prepare()["worktree_path"])
        draft = worktree / "draft.txt"
        draft.write_text("new draft", encoding="utf-8")
        events = self.events()
        self.assertEqual(self.post_return(idempotency_key="retry-1")[0], 400)
        self.assertEqual(self.request("POST", self.path + "/retry", {**retry, "retry_model": "bad"}), (200, {
            "run_id": self.run_id, "status": "FAILED", "retried_tasks": ["T1"],
            "applied": result["applied"], "replayed": True,
        }))
        self.assertEqual(draft.read_text(encoding="utf-8"), "new draft")
        self.assertEqual(self.events(), events)
        self.spawner.assert_called_once()

    def test_stop_and_replan_releases_residual_checkout(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        sha = self.commit(worktree)
        cleanup = web_server.handoff.cleanup_takeover_worktrees

        # Leave a residual checkout on the engine's first cleanup attempt.
        def clean_on_second_attempt(*args: Any, **kwargs: Any) -> None:
            if mocked.call_count == 1:
                raise OSError("temporary cleanup failure")
            cleanup(*args, **kwargs)

        with patch.object(web_server.handoff, "cleanup_takeover_worktrees", side_effect=clean_on_second_attempt) as mocked:
            status, result = self.request("POST", self.path + "/stop-and-replan", {})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["status"], "SUPERSEDED")
        self.assertEqual(mocked.call_count, 2)
        self.assertFalse(worktree.exists())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{self.failed.branch}"), sha)

    def test_invalid_handoff_bodies_leave_checkout_intact(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        self.commit(worktree)
        events = self.events()
        for body in (
            [], {}, {"action": "rewind"}, {"action": "prepare", "extra": True},
            {"action": "return", "force": True}, {"action": "return", "idempotency_key": "has spaces"},
            {"action": "return", "note": "x" * (diagnosis.MAX_NOTE_CHARS + 1)},
        ):
            with self.subTest(body=repr(body)[:100]):
                status, result = self.request("POST", self.path + "/handoff", body)
                self.assertEqual(status, 400, result)
        self.assertTrue(worktree.is_dir())
        self.assertEqual(self.events(), events)
        self.spawner.assert_not_called()

    def test_invalid_or_unready_retry_keeps_clean_checkout(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        events = self.events()
        for body in (
            {"retry_model": None}, {"retry_model": "malformed"}, {"retry_model": "unknown:model"},
            {"retry_model": HTTP_MODEL}, {"retry_model": MODEL, "scope_extension": "bad"},
        ):
            with self.subTest(body=body):
                status, result = self.request("POST", self.path + "/retry", body)
                self.assertEqual(status, 400, result)
                self.assertTrue(worktree.is_dir())
        snapshot = make_readiness_snapshot(self.cfg, not_ready={"agy_sub"})
        with patch.object(web_server._CanvasRequestHandler, "_readiness", return_value=snapshot):
            self.assert_conflict(self.request("POST", self.path + "/retry", {"retry_model": MODEL}),
                                 "PROVIDER_NOT_READY")
        self.assertTrue(worktree.is_dir())
        self.assertEqual(self.events(), events)
        self.assertEqual(self.store.get_run(self.run_id)["status"], "FAILED")

    def test_retry_preserves_a_draft_saved_during_readiness(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        draft = worktree / "draft.txt"
        before = self.failure_state()

        def save_draft(_binary: str, argv: list[str], **_kwargs: Any) -> tuple[int, str]:
            if argv[0] == "agy":
                draft.write_text("saved during readiness", encoding="utf-8")
            return 0, "test version"

        self.cli_probe.side_effect = save_draft
        response = self.assert_conflict(
            self.request("POST", self.path + "/retry", {"retry_model": MODEL}), "WORKTREE_DIRTY",
        )
        self.assertEqual(response["dirty_files"], ["draft.txt"])
        self.assertEqual(draft.read_text(encoding="utf-8"), "saved during readiness")
        self.assertEqual(self.failure_state(), before)

    def test_retry_rechecks_authentication_after_reading_cached_options(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        before = self.failure_state()
        authenticated = True
        auth_checks: list[bool] = []

        def probe(_binary: str, argv: list[str], **_kwargs: Any) -> tuple[int, str]:
            if argv == ["codex", "login", "status"]:
                auth_checks.append(authenticated)
                return (0, "logged in") if authenticated else (1, "not logged in")
            return 0, "test version"

        self.cli_probe.side_effect = probe
        status, body = self.request("GET", self.path + "/handoff")
        self.assertEqual(status, 200, body)
        option = next(option for option in body["retry_models"] if option["provider"] == "codex_sub")
        model = f"codex_sub:{option['model']}"
        self.assertEqual(auth_checks, [True])
        authenticated = False
        self.assertEqual(self.request("GET", self.path + "/handoff"), (200, body))
        self.assertEqual(auth_checks, [True])

        self.assert_conflict(self.request("POST", self.path + "/retry", {"retry_model": model}), "PROVIDER_NOT_READY")

        self.assertEqual(auth_checks, [True, False])
        self.assertTrue(worktree.is_dir())
        self.assertEqual(self.failure_state(), before)

    def test_retry_model_is_recorded_and_checkout_is_released_before_spawn(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        sha = self.git("rev-parse", f"refs/heads/{self.failed.branch}")

        def spawn(_repo: Path, _config: Path, run_id: str) -> int:
            self.assertFalse(worktree.exists())
            self.assertEqual(self.store.get_tasks(run_id)[0]["status"], "PENDING")
            return DAEMON_PID

        self.spawner.side_effect = spawn
        status, body = self.request("POST", self.path + "/retry", {"retry_model": MODEL})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["applied"]["retry_model"], MODEL)
        event = next(event for event in self.events() if event["kind"] == "failure_retried")
        self.assertEqual(json.loads(event["payload_json"])["retry_model"], MODEL)
        self.assertEqual(self.git("rev-parse", f"refs/heads/{self.failed.branch}"), sha)
        self.spawner.assert_called_once()

    def _interrupt_dispatch(self, method: str, *, resume: bool = False) -> None:
        original = getattr(self.store, method)
        other = StateStore(self.store.db_path)

        def interrupt(*args, **kwargs):
            result = original(*args, **kwargs)
            other.pause_run(self.run_id, manual_request="Pause after retry")
            if resume:
                other.resume_run(self.run_id, manual_request="New request")
            return result

        self.enterContext(patch.object(self.store, method, interrupt))

    def test_retry_cannot_start_after_another_client_pauses(self) -> None:
        self._interrupt_dispatch("retry_failed_run")
        self.assert_conflict(self.request("POST", self.path + "/retry"), "RUN_BUSY")
        self.assertEqual(self.store.get_run(self.run_id)["status"], "PAUSED")
        self.assertEqual(self.events()[-1]["kind"], "run_paused")

    def test_handoff_cannot_start_on_behalf_of_a_later_resume(self) -> None:
        self.commit(Path(self.prepare()["worktree_path"]))
        self._interrupt_dispatch("return_handoff_run", resume=True)
        self.assert_conflict(self.post_return(idempotency_key="keep-return"), "RUN_BUSY")
        self.assertTrue(self.post_return(idempotency_key="keep-return")[1]["replayed"])
        self.spawner.assert_not_called()
        self.assertEqual(self.events()[-1]["message"], "New request")

    def test_legacy_retry_and_diagnosis_keep_their_contracts(self) -> None:
        status, body = self.request("GET", self.path + "/diagnosis")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"run_id", "facts", "signals", "diagnoses", "current_id", "selected_id",
                                     "report_markdown", "chat", "skipped"})
        self.assertEqual(self.request("POST", self.path + "/retry"), (200, {
            "run_id": self.run_id, "status": "RUNNING", "retried_tasks": ["T1"], "daemon_pid": DAEMON_PID,
        }))
        retried, resumed, spawned = self.events()[-3:]
        self.assertEqual([event["kind"] for event in (retried, resumed, spawned)],
                         ["failure_retried", "run_resumed", "daemon_spawned"])
        self.assertEqual(retried["payload_json"], '{"task_ids": ["T1"], "milestone_ids": ["M1"]}')
        self.assertEqual(resumed["message"], "Run retry requested from the canvas")
        self.assertEqual(spawned["message"], f"Detached daemon started (pid={DAEMON_PID})")

    def test_return_rejects_integration_branch_advance_after_inspect(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        self.commit(worktree)
        before = self.failure_state()
        inspect = web_server.handoff.inspect_handoff

        def advance_dev_after_inspect(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
            info = inspect(*args, **kwargs)
            dev_branch = (
                f"baton/runs/{self.run_id}" if self.store.get_run(self.run_id)["start_sha"] else self.cfg.daemon.dev_branch
            )
            tree = self.git("rev-parse", "HEAD^{tree}").strip()
            moved = self.git("commit-tree", tree, "-p", "HEAD", "-m", "External dev advance").strip()
            self.git("update-ref", f"refs/heads/{dev_branch}", moved)
            return info

        with patch.object(web_server.handoff, "inspect_handoff", side_effect=advance_dev_after_inspect):
            self.assert_conflict(self.post_return(), "INVALID_HANDOFF_BASE")
        self.assertTrue(worktree.is_dir())
        self.assertEqual(self.failure_state(), before)

    def test_return_reruns_zero_test_failed_task_when_allowed_paths_untouched(self) -> None:
        self.store.update_task(
            self.run_id,
            "T1",
            status=TaskStatus.FAILED,
            attempts=6,
            self_heal_count=2,
            review_reject_count=1,
            escalated=1,
            last_error=(
                "### Gate `python tests/test_api.py EmptyTests` -> FAIL (exit=5) (0.3s)\n\n"
                "STDERR:\n----------------------------------------------------------------------\n"
                "Ran 0 tests in 0.000s\n\nNO TESTS RAN"
            ),
        )
        worktree = Path(self.prepare()["worktree_path"])
        (worktree / "tests" / "test_api.py").write_text("assert True\n", encoding="utf-8")
        self.git("-C", str(worktree), "add", "tests/test_api.py")
        self.git("-C", str(worktree), "commit", "-m", "Populate missing tests outside task whitelist")

        status, body = self.post_return(note="Populated empty test suite")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["retried_tasks"], ["T1"])
        task = self.store.get_task(self.run_id, "T1")
        self.assertEqual(task["status"], TaskStatus.PENDING.value)
        self.assertEqual(task["attempts"], 0)
        self.assertEqual(task["self_heal_count"], 0)
        self.assertEqual(task["review_reject_count"], 0)
        self.assertEqual(task["escalated"], 0)
        self.assertIsNone(task["last_error"])
        event = next(e for e in reversed(self.events()) if e["kind"] == "manual_handoff_returned")
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["resolved_task_ids"], [])
        self.assertEqual(payload["rerun_task_ids"], ["T1"])

    def test_return_explicit_rerun_failed_tasks_flag(self) -> None:
        worktree = Path(self.prepare()["worktree_path"])
        self.commit(worktree)
        self.assertEqual(self.post_return(rerun_failed_tasks="yes")[0], 400)
        status, body = self.post_return(rerun_failed_tasks=True)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["applied"]["rerun_failed_tasks"], True)
        self.assertEqual(self.store.get_task(self.run_id, "T1")["status"], TaskStatus.PENDING.value)

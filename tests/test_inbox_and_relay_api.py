"""Red-phase HTTP and pure-function contract tests for Milestone 4 (AC 10 & AC 11).

    GET /api/inbox                         -> 200 {"window": 20, "items": [...]}
    GET /api/runs/<id>/relay-timeline      -> 200 {"run_id": ..., "calls": int, "lanes": [...], "range": ...}
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.test_guided_api import GuidedApiTestCase
from vibebaton.evidence import derive_handoffs, derive_relay_timeline
from vibebaton.report import compute_run_telemetry, derive_inbox
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

RFC_TEXT = "# Inbox & Relay Test\n\n## Goals\n\nTest inbox and relay timeline.\n"
INBOX_ITEM_KEYS = {"id", "run_id", "kind", "severity", "title", "message", "target", "created_at"}
TARGET_KEYS = {"stage", "milestone_id", "task_id"}


class InboxAndRelayApiTests(GuidedApiTestCase):
    def _write_rfc(self) -> Path:
        rfc_path = self.repo / ".baton" / "00_RFC.md"
        rfc_path.parent.mkdir(parents=True, exist_ok=True)
        rfc_path.write_text(RFC_TEXT, encoding="utf-8")
        return rfc_path

    def _make_run_with_task(
        self,
        run_id: str,
        *,
        milestone_id: str = "M1",
        task_id: str = "T1",
        status: RunStatus = RunStatus.PENDING,
        summary: str | None = None,
        human_prompt: str | None = None,
    ) -> str:
        rfc_path = self._write_rfc()
        self.store.create_run(self.repo, rfc_path, run_id=run_id)
        if status == RunStatus.READY_FOR_FINAL_GATE:
            fx.legacy_sample(self.store, run_id)
        plan = PlanDAG(
            rfc_version="v1.0",
            complexity_tier="S",
            milestones=[
                MilestoneSpec(
                    id=milestone_id,
                    title="Milestone",
                    tasks=[TaskSpec(id=task_id, title="Task", description="Do it")],
                )
            ],
        )
        self.store.register_plan(run_id, plan)
        if status != RunStatus.PENDING or summary is not None or human_prompt is not None:
            self.store.update_run_status(run_id, status, summary=summary, human_prompt=human_prompt)
        return run_id

    def test_inbox_covers_all_five_attention_kinds_and_contract_fields(self) -> None:
        r_human = self._make_run_with_task(
            "run-inbox-human", milestone_id="M1", task_id="T1",
            status=RunStatus.WAITING_HUMAN, human_prompt="Approve schema change?",
        )
        self.store.update_task(r_human, "T1", status=TaskStatus.WAITING_HUMAN, last_error="Needs human approval")

        r_gate = self._make_run_with_task(
            "run-inbox-gate", milestone_id="M2", task_id="T2",
            status=RunStatus.READY_FOR_FINAL_GATE, summary="All checks passed",
        )
        self.store.log_event(r_gate, "ready_for_final_gate", message="Ready for final sign-off")

        r_failed = self._make_run_with_task(
            "run-inbox-failed", milestone_id="M3", task_id="T3",
            status=RunStatus.FAILED, summary="Verification failed",
        )
        self.store.update_task(r_failed, "T3", status=TaskStatus.FAILED, last_error="Unit test failed")
        self.store.log_event(r_failed, "task_failed", milestone_id="M3", task_id="T3", message="Unit test failed")

        r_paused = self._make_run_with_task(
            "run-inbox-paused", milestone_id="M4", task_id="T4",
            status=RunStatus.PAUSED, summary="Paused by operator",
        )
        self.store.log_event(r_paused, "run_paused", message="Paused by operator")

        r_cooldown = self._make_run_with_task(
            "run-inbox-cooldown", milestone_id="M5", task_id="T5",
            status=RunStatus.RUNNING, summary="Waiting on provider cooldown",
        )
        self.store.update_task(r_cooldown, "T5", status=TaskStatus.COOLDOWN)
        self.store.log_event(
            r_cooldown,
            "quota_cooldown_wait",
            milestone_id="M5",
            task_id="T5",
            message="Waiting 600.0s for codex_sub quota cooldown",
            payload={"wait_sec": 600.0},
        )

        pure = derive_inbox(self.store)
        status, body = self._get("/api/inbox")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["window"], 20)
        self.assertEqual(pure["window"], 20)
        self.assertEqual(len(body["items"]), 5, body)
        self.assertEqual(len(pure["items"]), 5, pure)

        by_kind = {item["kind"]: item for item in body["items"]}
        self.assertEqual(
            set(by_kind),
            {"waiting_human", "ready_for_final_gate", "failed", "paused", "long_cooldown"},
        )
        for kind, item in by_kind.items():
            with self.subTest(kind=kind):
                self.assertTrue(INBOX_ITEM_KEYS.issubset(item.keys()), item)
                self.assertIsInstance(item["id"], str)
                self.assertTrue(item["id"])
                self.assertIsInstance(item["run_id"], str)
                self.assertIsInstance(item["severity"], str)
                self.assertIsInstance(item["title"], str)
                self.assertIsInstance(item["message"], str)
                self.assertIsInstance(item["created_at"], (int, float))
                self.assertEqual(set(item["target"]), TARGET_KEYS)

        self.assertEqual(by_kind["waiting_human"]["run_id"], r_human)
        self.assertEqual(by_kind["ready_for_final_gate"]["run_id"], r_gate)
        self.assertEqual(by_kind["failed"]["run_id"], r_failed)
        self.assertEqual(by_kind["paused"]["run_id"], r_paused)
        self.assertEqual(by_kind["long_cooldown"]["run_id"], r_cooldown)

    def test_inbox_excludes_superseded_completed_and_pending_runs(self) -> None:
        r_superseded = self._make_run_with_task("run-superseded", status=RunStatus.SUPERSEDED)
        r_completed = self._make_run_with_task("run-completed", status=RunStatus.COMPLETED)
        r_pending = self._make_run_with_task("run-pending", status=RunStatus.PENDING)
        for rid in (r_superseded, r_completed, r_pending):
            self.store.update_task(rid, "T1", status=TaskStatus.WAITING_HUMAN, last_error="Stale prompt")
            self.store.log_event(rid, "quota_cooldown_wait", milestone_id="M1", task_id="T1", payload={"wait_sec": 600})
            self.store.log_event(rid, "error", message="Should not surface in inbox")

        self.assertEqual(derive_inbox(self.store)["items"], [])
        status, body = self._get("/api/inbox")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["items"], [])

    def test_waiting_human_item_disappears_when_resolved_to_running(self) -> None:
        run_id = self._make_run_with_task(
            "run-resolve-human", milestone_id="M1", task_id="T1",
            status=RunStatus.WAITING_HUMAN, human_prompt="Confirm migration",
        )
        self.store.update_task(run_id, "T1", status=TaskStatus.WAITING_HUMAN)

        status, before = self._get("/api/inbox")
        self.assertEqual(status, 200, before)
        self.assertEqual([item["kind"] for item in before["items"]], ["waiting_human"])

        self.store.update_task(run_id, "T1", status=TaskStatus.RUNNING)
        self.store.update_run_status(run_id, RunStatus.RUNNING)

        self.assertEqual(derive_inbox(self.store)["items"], [])
        status, after = self._get("/api/inbox")
        self.assertEqual(status, 200, after)
        self.assertEqual(after["items"], [])

    def test_inbox_target_stage_for_signoff_paused_and_build_runs(self) -> None:
        r_gate = self._make_run_with_task(
            "run-stage-gate", milestone_id="M1", task_id="T1",
            status=RunStatus.READY_FOR_FINAL_GATE,
        )
        self.store.log_event(r_gate, "ready_for_final_gate", message="Ready for signoff")

        r_paused_signoff = self._make_run_with_task(
            "run-stage-paused-signoff", milestone_id="M1", task_id="T1",
            status=RunStatus.PAUSED,
        )
        self.store.log_event(r_paused_signoff, "ready_for_final_gate", message="Previously ready for signoff")
        self.store.log_event(r_paused_signoff, "run_paused", message="Sent back for revision")

        r_paused_build = self._make_run_with_task(
            "run-stage-paused-build", milestone_id="M1", task_id="T1",
            status=RunStatus.PAUSED,
        )
        self.store.log_event(r_paused_build, "run_paused", message="Paused mid-build")

        r_human = self._make_run_with_task(
            "run-stage-human", milestone_id="M1", task_id="T1",
            status=RunStatus.WAITING_HUMAN, human_prompt="Decision needed",
        )
        self.store.update_task(r_human, "T1", status=TaskStatus.WAITING_HUMAN)

        r_failed = self._make_run_with_task(
            "run-stage-failed", milestone_id="M1", task_id="T1",
            status=RunStatus.FAILED,
        )
        self.store.update_task(r_failed, "T1", status=TaskStatus.FAILED)

        r_cooldown = self._make_run_with_task(
            "run-stage-cooldown", milestone_id="M1", task_id="T1",
            status=RunStatus.RUNNING,
        )
        self.store.update_task(r_cooldown, "T1", status=TaskStatus.COOLDOWN)
        self.store.log_event(r_cooldown, "quota_cooldown_wait", milestone_id="M1", task_id="T1", payload={"wait_sec": 600})

        status, body = self._get("/api/inbox")
        self.assertEqual(status, 200, body)
        by_run = {item["run_id"]: item for item in body["items"]}
        self.assertEqual(by_run[r_gate]["target"]["stage"], "signoff")
        self.assertEqual(by_run[r_paused_signoff]["target"]["stage"], "signoff")
        self.assertEqual(by_run[r_paused_build]["target"]["stage"], "build")
        self.assertEqual(by_run[r_human]["target"]["stage"], "build")
        self.assertEqual(by_run[r_failed]["target"]["stage"], "build")
        self.assertEqual(by_run[r_cooldown]["target"]["stage"], "build")

    def test_expired_cooldown_does_not_emit_long_cooldown_inbox_item(self) -> None:
        run_id = self._make_run_with_task(
            "run-expired-cooldown", milestone_id="M1", task_id="T1", status=RunStatus.RUNNING,
        )
        self.store.update_task(run_id, "T1", status=TaskStatus.COOLDOWN)
        self.store.log_event(
            run_id,
            "quota_cooldown_wait",
            milestone_id="M1",
            task_id="T1",
            message="Short expired cooldown",
            payload={"wait_sec": 10},
        )
        expired_at = time.time() - 120.0
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET created_at = ? WHERE run_id = ?", (expired_at, run_id))

        self.assertEqual(derive_inbox(self.store)["items"], [])
        status, body = self._get("/api/inbox")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["items"], [])

    def test_derive_relay_timeline_lanes_paired_and_open_ended_calls(self) -> None:
        events = [
            {
                "id": 1, "kind": "role_invoked", "actor": "codex_sub:gpt-6.2-sol@max",
                "task_id": "T1", "milestone_id": "M1", "payload_json": '{"artifact_key": "k1"}', "created_at": 100.0,
            },
            {
                "id": 2, "kind": "role_completed", "actor": "codex_sub:gpt-6.2-sol@max",
                "task_id": "T1", "milestone_id": "M1", "payload_json": '{"status": "ok", "duration_sec": 12.5}',
                "created_at": 112.5,
            },
            {
                "id": 3, "kind": "role_invoked", "actor": "claude_sub:claude-opus-5-5@medium",
                "task_id": "T2", "milestone_id": "M1", "payload_json": '{"artifact_key": "k2"}', "created_at": 115.0,
            },
        ]
        timeline = derive_relay_timeline(events)
        self.assertEqual(timeline["calls"], 2)
        self.assertEqual([lane["model"] for lane in timeline["lanes"]], ["gpt-6.2-sol@max", "claude-opus-5-5@medium"])

        first_bar = timeline["lanes"][0]["bars"][0]
        self.assertFalse(first_bar["open"])
        self.assertEqual(first_bar["start"], 100.0)
        self.assertEqual(first_bar["end"], 112.5)

        second_bar = timeline["lanes"][1]["bars"][0]
        self.assertTrue(second_bar["open"])
        self.assertEqual(second_bar["start"], 115.0)
        self.assertIsNone(second_bar["end"])

        self.assertEqual(timeline["range"], {"start": 100.0, "end": 115.0})

    def test_relay_timeline_route_covers_all_events_beyond_200_event_window(self) -> None:
        run_id = self._make_run_with_task("run-relay-260", milestone_id="M1", task_id="T1", status=RunStatus.RUNNING)
        self.store.log_event(
            run_id, "role_invoked", actor="codex_sub:gpt-6.2-sol@max",
            milestone_id="M1", task_id="T1", payload={"artifact_key": "early_call_1"},
        )
        self.store.log_event(
            run_id, "role_completed", actor="codex_sub:gpt-6.2-sol@max",
            milestone_id="M1", task_id="T1", payload={"status": "ok", "duration_sec": 3.0},
        )
        self.store.log_event(
            run_id, "role_invoked", actor="claude_sub:claude-opus-5-5@medium",
            milestone_id="M1", task_id="T1", payload={"artifact_key": "early_call_2"},
        )
        self.store.log_event(
            run_id, "role_completed", actor="claude_sub:claude-opus-5-5@medium",
            milestone_id="M1", task_id="T1", payload={"status": "ok", "duration_sec": 4.0},
        )
        for index in range(260):
            self.store.log_event(run_id, "task_progress", milestone_id="M1", task_id="T1", message=f"Step {index}")

        status, body = self._get(f"/api/runs/{run_id}/relay-timeline")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["calls"], 2)
        self.assertEqual(len(body["lanes"]), 2)
        self.assertEqual([lane["model"] for lane in body["lanes"]], ["gpt-6.2-sol@max", "claude-opus-5-5@medium"])

        missing_status, _ = self._get("/api/runs/nonexistent-run/relay-timeline")
        self.assertEqual(missing_status, 404)

    def test_the_wait_until_a_dead_run_is_reopened_is_not_model_time(self) -> None:
        run_id = self._make_run_with_task("run-relay-exit", milestone_id="M1", task_id="T1", status=RunStatus.RUNNING)
        self.store.log_event(run_id, "role_invoked", actor="codex_sub:gpt-6.2-sol@max", milestone_id="M1", task_id="T1",
                             payload={"call_id": "c1", "purpose": "task_execute"})
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET created_at = created_at - 250000 WHERE run_id = ?", (run_id,))
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, 'pid:999999:1:gone')", (run_id,))
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED)

        timeline = derive_relay_timeline(self.store.get_events(run_id, limit=-1))
        bar = timeline["lanes"][0]["bars"][0]
        self.assertEqual((bar["status"], bar["open"], timeline["range"]["end"]), ("error", True, bar["start"]))
        telemetry = compute_run_telemetry(self.store, run_id)
        self.assertEqual((telemetry["models"][0]["duration_sec"], telemetry["task_timings"]["T1"]["duration_sec"]), (0, 0))

    def test_relay_timeline_with_zero_calls_returns_empty_shape(self) -> None:
        events = [{"id": 1, "kind": "run_created", "actor": "engine", "payload_json": "{}", "created_at": 10.0}]
        self.assertEqual(derive_relay_timeline(events), {"calls": 0, "lanes": [], "range": None})

        run_id = self._make_run_with_task("run-relay-empty", status=RunStatus.RUNNING)
        status, body = self._get(f"/api/runs/{run_id}/relay-timeline")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["calls"], 0)
        self.assertEqual(body["lanes"], [])
        self.assertIsNone(body["range"])

    def test_derive_handoffs_does_not_leak_completed_at_into_sides(self) -> None:
        milestones = [{"id": "M1", "status": "PASSED", "reviewer_role": "milestone_reviewer"}]
        tasks = [{"id": "T1", "milestone_id": "M1", "status": "PASSED", "assigned_model": "gpt-6.2-sol@max"}]
        events = [
            {
                "id": 1, "kind": "role_invoked", "actor": "tactical_planner:claude-opus-5-5@medium",
                "task_id": None, "milestone_id": None, "payload_json": '{"artifact_key": "p1"}', "created_at": 100.0,
            },
            {
                "id": 2, "kind": "role_completed", "actor": "tactical_planner:claude-opus-5-5@medium",
                "task_id": None, "milestone_id": None, "payload_json": '{"status": "ok", "duration_sec": 5.0}',
                "created_at": 105.0,
            },
            {
                "id": 3, "kind": "role_invoked", "actor": "critical_executor:gpt-6.2-sol@max",
                "task_id": "T1", "milestone_id": "M1", "payload_json": '{"artifact_key": "t1"}', "created_at": 110.0,
            },
            {
                "id": 4, "kind": "role_completed", "actor": "critical_executor:gpt-6.2-sol@max",
                "task_id": "T1", "milestone_id": "M1", "payload_json": '{"status": "ok", "duration_sec": 8.0}',
                "created_at": 118.0,
            },
            {
                "id": 5, "kind": "task_passed", "actor": "engine",
                "task_id": "T1", "milestone_id": "M1", "payload_json": "{}", "created_at": 120.0,
            },
        ]
        handoffs = derive_handoffs(events, milestones, tasks)
        invocations = [inv for handoff in handoffs for inv in handoff.get("invocations", [])]
        self.assertTrue(invocations)
        for inv in invocations:
            self.assertNotIn("completed_at", inv)
            self.assertIn(inv["side"], ("from", "to"))

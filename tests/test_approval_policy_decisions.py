"""Acceptance examples for decision transactions and task reruns (RFC 10–12)."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import (
    DESKPILOT_CASE,
    deskpilot_plan,
    events_of_kind,
    fixture_git,
    stub_executor,
    stub_reviewer,
)
from tests.approval_policy_helpers import ApprovalEngineCase, _FIRST_CASE, _NEW_CASE, _PASS, rerun_roles
from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.cli_runner import CLIResult
from vibebaton.db import ActiveRunError, DecisionConflictError, DecisionKind, ResolveDecisionResult, RunDecision, StateStore
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus


_TASKS = ("M1-T01", "M1-T02", "M1-T03", "M1-T04")


class DecisionTransactionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = StateStore(self.root / "state.sqlite")
        policy = resolve_launch_policy("overnight", "step_by_step", ())
        self.run_id = self.store.create_run(self.root, self.root / "RFC.md", approval_policy=policy)
        tasks = [TaskSpec(task_id, f"Case {task_id}") for task_id in _TASKS]
        self.store.register_plan(self.run_id, PlanDAG("v1", "M", [MilestoneSpec("M1", "Cases", tasks=tasks)]))
        self.store.update_run_status(self.run_id, RunStatus.RUNNING)

    def open(self, kind: DecisionKind, task_id: str | None = _TASKS[0], *, sha: str = "a" * 40) -> str:
        return self.store.open_decision(self.run_id, kind, "M1", task_id, sha)

    def events(self, kind: str) -> list[dict]:
        return events_of_kind(self.store, self.run_id, kind)

    def task_statuses(self) -> list[str]:
        return [task["status"] for task in self.store.get_tasks(self.run_id)]

    def test_approve_same_kind_keeps_merge_conflict_and_general_waiting(self) -> None:
        self._check_same_kind_approval(legacy=False)

    def test_legacy_same_kind_approval_keeps_original_event_order(self) -> None:
        fx.legacy_sample(self.store, self.run_id)
        self._check_same_kind_approval(legacy=True)

    def test_one_card_cannot_also_approve_a_legacy_sibling(self) -> None:
        self.open("general")
        self.store.update_task(self.run_id, _TASKS[1], status=TaskStatus.WAITING_HUMAN)
        result = self.store.record_human_decision(self.run_id, "approve", require_single=True)
        self.assertFalse(result["should_start_daemon"])
        self.assertEqual(result["run_status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(self.task_statuses()[:2], [TaskStatus.PENDING, TaskStatus.WAITING_HUMAN])
        remaining = self.store.record_human_decision(self.run_id, "approve", require_single=True)
        self.assertTrue(remaining["should_start_daemon"])
        self.assertEqual(self.task_statuses()[1], TaskStatus.PENDING)

    def _check_same_kind_approval(self, *, legacy: bool) -> None:
        chosen = self.open("task_scope_amendment")
        conflict = self.open("merge_conflict", _TASKS[1], sha="b" * 40)
        sibling = self.open("task_scope_amendment", _TASKS[2], sha="c" * 40)
        general = self.open("general", _TASKS[3], sha="d" * 40)
        waiting = self.store.list_open_decisions(self.run_id)
        self.assertEqual([row["decision_id"] for row in waiting], [chosen, conflict, sibling, general])
        self.assertEqual([event["payload"] for event in self.events("waiting_human_decision")], waiting)
        self.assertEqual(self.task_statuses(), [TaskStatus.WAITING_HUMAN] * 4)

        result = self.store.resolve_decision(
            self.run_id, "approve", "Keep the existing file scope.", decision_id=chosen,
            expected_policy_version=1, idempotency_key="approve-amendments", auto_approve_same_kind=True,
        )

        self.assertEqual(result, {
            "run_status": RunStatus.WAITING_HUMAN, "remaining_open_decisions": 2, "should_start_daemon": False,
        })
        self.assertEqual(self.store.list_open_decisions(self.run_id), [waiting[1], waiting[3]])
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(self.task_statuses(), [
            TaskStatus.PENDING, TaskStatus.WAITING_HUMAN, TaskStatus.PENDING, TaskStatus.WAITING_HUMAN,
        ])
        human, = self.events("human_decision")
        automatic, = self.events("auto_approved")
        initial, updated = self.events("approval_policy_updated")
        self.assertEqual(human["actor"], "human")
        self.assertEqual(human["payload"]["decision_id"], chosen)
        self.assertEqual(updated["payload"]["scope"], "run_ephemeral")
        self.assertEqual(updated["payload"]["version"], initial["payload"]["version"] + 1)
        self.assertEqual(updated["payload"]["gates"], ["milestone_amendment", "milestone_signoff", "final_merge"])
        if legacy:
            self.assertLess(human["id"], updated["id"])
            self.assertLess(updated["id"], automatic["id"])
        else:
            # Version 1 binds pending decisions to the revised policy before consuming either one.
            self.assertLess(updated["id"], human["id"])
            self.assertLess(human["id"], automatic["id"])
        self.assertEqual((automatic["actor"], automatic["task_id"]), ("engine", _TASKS[2]))
        self.assertEqual(automatic["payload"]["decision_id"], sibling)
        self.assertEqual(automatic["payload"]["source"], "policy")
        self.assertEqual(automatic["payload"]["policy_event_id"], updated["id"])
        with closing(sqlite3.connect(self.store.db_path)) as conn:
            settled = conn.execute(
                "SELECT decision_id, status, consumed_at FROM run_decisions WHERE run_id = ? AND status != 'open'",
                (self.run_id,),
            ).fetchall()
        self.assertEqual({key: status for key, status, _ in settled}, {chosen: "consumed", sibling: "auto_approved"})
        self.assertTrue(all(at is not None for _, _, at in settled))

        reopened = StateStore(self.store.db_path)
        before = reopened.get_events(self.run_id, limit=-1)
        self.assertEqual(reopened.resolve_decision(
            self.run_id, "approve", decision_id=chosen, expected_policy_version=1, idempotency_key="approve-amendments",
        ), result)
        self.assertEqual(reopened.get_events(self.run_id, limit=-1), before)

    def test_failed_sibling_write_rolls_back_the_approval_and_policy_change(self) -> None:
        chosen = self.open("task_scope_amendment")
        self.open("task_scope_amendment", _TASKS[1])
        before_decisions = self.store.list_open_decisions(self.run_id)
        before_tasks = self.store.get_tasks(self.run_id)
        before_events = self.store.get_events(self.run_id, limit=-1)
        log_event = self.store._log_event_in_conn

        def log(conn: sqlite3.Connection, run_id: str, kind: str, **kwargs: object) -> int:
            if kind == "auto_approved":
                raise sqlite3.OperationalError("could not record the sibling approval")
            return log_event(conn, run_id, kind, **kwargs)

        def approve() -> ResolveDecisionResult:
            return self.store.resolve_decision(
                self.run_id, "approve", decision_id=chosen, expected_policy_version=1,
                idempotency_key="atomic-approval", auto_approve_same_kind=True,
            )

        with patch.object(self.store, "_log_event_in_conn", side_effect=log):
            with self.assertRaisesRegex(sqlite3.OperationalError, "sibling approval"):
                approve()
        self.assertEqual(self.store.list_open_decisions(self.run_id), before_decisions)
        self.assertEqual(self.store.get_tasks(self.run_id), before_tasks)
        self.assertEqual(self.store.get_events(self.run_id, limit=-1), before_events)
        self.assertTrue(approve()["should_start_daemon"])

    def test_two_clients_cannot_consume_the_same_decision(self) -> None:
        chosen = self.open("task_scope_amendment")
        clients = (self.store, StateStore(self.store.db_path))
        ready = threading.Barrier(len(clients))

        def submit(index: int) -> ResolveDecisionResult | DecisionConflictError:
            ready.wait(timeout=10)
            try:
                return clients[index].resolve_decision(
                    self.run_id, "approve", decision_id=chosen, expected_policy_version=1, idempotency_key=f"tab-{index}",
                )
            except DecisionConflictError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=len(clients)) as pool:
            results = list(pool.map(submit, range(len(clients))))

        success, = [result for result in results if isinstance(result, dict)]
        self.assertEqual(success, {
            "run_status": RunStatus.RUNNING, "remaining_open_decisions": 0, "should_start_daemon": True,
        })
        losing_request, = [result for result in results if isinstance(result, DecisionConflictError)]
        self.assertEqual(losing_request.latest_state["run_status"], RunStatus.RUNNING)
        self.assertEqual(losing_request.latest_state["open_decisions"], [])
        self.assertEqual(len(self.events("human_decision")), 1)

        self.open("task_scope_amendment", sha="b" * 40)
        latest = self.store.list_open_decisions(self.run_id)
        with self.assertRaises(DecisionConflictError) as raised:
            self.store.resolve_decision(self.run_id, "approve", decision_id=chosen, idempotency_key="stale-tab")
        self.assertEqual(raised.exception.latest_state["open_decisions"], latest)
        self.assertEqual(self.store.list_open_decisions(self.run_id), latest)
        self.assertEqual(self.task_statuses()[0], TaskStatus.WAITING_HUMAN)

    def test_baseline_validates_gates_and_leaves_existing_waits_for_explicit_policy_apply(self) -> None:
        chosen = self.open("task_scope_amendment")
        before_tasks = self.store.get_tasks(self.run_id)
        before_decisions = self.store.list_open_decisions(self.run_id)
        with self.assertRaisesRegex(ValueError, "final_merge"):
            self.store.append_policy_baseline(self.run_id, ["milestone_amendment"], 1, "baseline")
        self.assertEqual(len(self.events("approval_policy_updated")), 1)

        baseline = self.store.append_policy_baseline(self.run_id, ["final_merge"], 1, "baseline")
        self.assertEqual(baseline, self.store.append_policy_baseline(self.run_id, ["final_merge"], 1, "baseline"))
        _, updated = self.events("approval_policy_updated")
        self.assertEqual((updated["actor"], baseline["scope"], baseline["version"]), ("human", "run_baseline", 2))
        self.assertEqual(updated["payload"], baseline)
        self.assertEqual(self.store.get_tasks(self.run_id), before_tasks)
        self.assertEqual(self.store.list_open_decisions(self.run_id), before_decisions)
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.WAITING_HUMAN)

        with self.assertRaises(DecisionConflictError) as raised:
            self.store.resolve_decision(
                self.run_id, "approve", decision_id=chosen, expected_policy_version=1, idempotency_key="apply",
            )
        self.assertEqual(raised.exception.latest_state["policy_version"], 2)
        self.assertEqual(raised.exception.latest_state["approval_policy"], baseline)
        self.assertEqual(raised.exception.latest_state["open_decisions"], before_decisions)
        self.assertEqual(self.store.get_tasks(self.run_id), before_tasks)
        self.assertEqual(self.events("human_decision"), [])

        result = self.store.resolve_decision(
            self.run_id, "approve", decision_id=chosen, expected_policy_version=2,
            idempotency_key="apply", source="policy_apply",
        )
        self.assertTrue(result["should_start_daemon"])
        applied, = self.events("human_decision")
        self.assertEqual(applied["actor"], "engine")
        self.assertEqual(applied["payload"]["source"], "policy_apply")
        self.assertEqual(applied["payload"]["policy_event_id"], updated["id"])

    def test_merge_conflict_and_general_reject_same_kind_approval_without_writes(self) -> None:
        for kind, task_id in zip(("merge_conflict", "general"), _TASKS):
            with self.subTest(kind=kind):
                chosen = self.open(kind, task_id)
                before = self.store.get_events(self.run_id, limit=-1)
                with self.assertRaisesRegex(ValueError, "auto_approve_same_kind"):
                    self.store.resolve_decision(
                        self.run_id, "approve", decision_id=chosen, expected_policy_version=1,
                        idempotency_key=f"approve-{kind}", auto_approve_same_kind=True,
                    )
                self.assertIn(chosen, [row["decision_id"] for row in self.store.list_open_decisions(self.run_id)])
                self.assertEqual(self.store.get_task(self.run_id, task_id)["status"], TaskStatus.WAITING_HUMAN)
                self.assertEqual(self.store.get_events(self.run_id, limit=-1), before)

    def test_approval_during_executor_cleanup_keeps_daemon_stopped(self) -> None:
        self._check_approval_during_cleanup(self.open("task_scope_amendment"), _TASKS[0], crashed=False)

    def test_answered_wait_recovers_if_the_executor_crashes_before_release(self) -> None:
        self._check_approval_during_cleanup(self.open("task_scope_amendment"), _TASKS[0], crashed=True)

    def test_answered_wait_after_policy_change_ignores_a_rejected_signoff(self) -> None:
        self._check_approval_during_cleanup(self._open_task_after_rejected_signoff(), "T", crashed=True)
        self.assertFalse(self.events("milestone_signoff_recorded"))

    def _check_approval_during_cleanup(self, chosen: str, task_id: str, *, crashed: bool) -> None:
        token = self.store.claim_run_execution(self.run_id)
        self.addCleanup(self.store.release_run_execution, self.run_id, token)
        with patch("vibebaton.db.time.time", return_value=1_900_000_000):
            result = self.store.resolve_decision(self.run_id, "approve", decision_id=chosen)
            self.assertEqual(result, {
                "run_status": RunStatus.WAITING_HUMAN, "remaining_open_decisions": 0, "should_start_daemon": False,
            })
            self.assertEqual(self.store.get_task(self.run_id, task_id)["status"], TaskStatus.PENDING)
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.WAITING_HUMAN)
        if crashed:
            self.store.set_waiting_human_prompt(self.run_id, "Late summary")
            with patch("vibebaton.db._is_lock_token_alive", return_value=False):
                self.assertFalse(self.store.has_run_executor(self.run_id))
        else:
            self.store.release_run_execution(self.run_id, token)
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.PAUSED)
        self.assertEqual(len(self.events("executor_recovered")), int(crashed))
        self.store.resume_run(self.run_id, manual_request="Continue")
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.RUNNING)

    def test_dead_executor_keeps_a_wait_for_another_task_without_a_decision_record(self) -> None:
        chosen = self.open("task_scope_amendment")
        self.store.claim_run_execution(self.run_id)
        self.store.update_task(self.run_id, _TASKS[1], status=TaskStatus.WAITING_HUMAN)
        self.store.resolve_decision(self.run_id, "approve", decision_id=chosen)
        self.assertFalse(self.store.list_open_decisions(self.run_id))
        with patch("vibebaton.db._is_lock_token_alive", return_value=False):
            self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.WAITING_HUMAN)
        self.assertFalse(self.store.has_run_executor(self.run_id))
        self.assertEqual(self.task_statuses()[1], TaskStatus.WAITING_HUMAN)
        self.assertFalse(self.events("executor_recovered"))

    def test_approval_preserves_manual_pause_and_stop_request(self) -> None:
        chosen = self.open("task_scope_amendment")
        self.store.pause_run(self.run_id, summary="Paused by owner")
        with self.assertRaisesRegex(ActiveRunError, "open human decisions"):
            self.store.resume_run(self.run_id)
        paused = self.store.resolve_decision(self.run_id, "approve", decision_id=chosen)
        self.assertEqual(paused, {
            "run_status": RunStatus.PAUSED, "remaining_open_decisions": 0, "should_start_daemon": False,
        })
        self.store.resume_run(self.run_id)
        chosen = self.open("milestone_amendment", None)
        self.store.request_run_stop(self.run_id)
        stopping = self.store.resolve_decision(self.run_id, "approve", decision_id=chosen)
        self.assertEqual(stopping, paused)
        self.assertTrue(self.store.is_stop_requested(self.run_id))

    def _reject_signoff(self) -> tuple[str, RunDecision]:
        sha = "a" * 40
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET status = ? WHERE run_id = ? AND id = ?",
                         (TaskStatus.PASSED.value, self.run_id, "M1"))
        self.store.log_event(self.run_id, "milestone_passed", milestone_id="M1", payload={"commit_sha": sha})
        self.assertTrue(self.store.wait_for_milestone_signoff(self.run_id, "M1", "Review M1", commit_sha=sha))
        first, = self.store.list_open_decisions(self.run_id)
        rejected = self.store.resolve_decision(self.run_id, "reject", decision_id=first["decision_id"])
        self.assertEqual(rejected["run_status"], RunStatus.PAUSED)
        self.assertEqual(self.events("milestone_signoff_recorded"), [])
        return sha, first

    def _open_task_after_rejected_signoff(self) -> str:
        self._reject_signoff()
        self.store.append_policy_baseline(self.run_id, ["final_merge"], 1, "skip-signoff")
        self.store.resume_run(self.run_id, manual_request="Continue")
        self.store.register_plan(self.run_id, PlanDAG("v1", "M", [
            MilestoneSpec("M1", "Cases"), MilestoneSpec("M2", "Next", tasks=[TaskSpec("T", "Following")])]))
        return self.store.open_decision(self.run_id, "general", "M2", "T", None)

    def test_task_approval_is_not_blocked_by_a_rejected_signoff(self) -> None:
        self._open_task_after_rejected_signoff()
        result = self.store.record_human_decision(self.run_id, "approve", task_id="T", require_single=True)
        self.assertTrue(result["should_start_daemon"])
        self.assertFalse(self.events("milestone_signoff_recorded"))

    def test_run_level_approval_of_one_task_does_not_sign_a_rejected_milestone(self) -> None:
        self._open_task_after_rejected_signoff()
        result = self.store.record_human_decision(self.run_id, "approve", require_single=True)
        self.assertTrue(result["should_start_daemon"])
        self.assertFalse(self.store.list_open_decisions(self.run_id))
        self.assertFalse(self.events("milestone_signoff_recorded"))

    def test_legacy_and_unmatched_signoff_records_still_block_task_approval(self) -> None:
        _, first = self._reject_signoff()
        other = self.store.create_run(self.root / "other", self.root / "RFC.md")
        for run, milestone, details in (
            (self.run_id, "M1", {}), (self.run_id, "M1", {"decision_id": "missing"}),
            (self.run_id, "M2", first), (other, "M1", first),
        ):
            with self.subTest(run=run, milestone=milestone, decision=details.get("decision_id")):
                self.store.log_event(run, "waiting_human_decision", milestone_id=milestone,
                                     payload={**details, "decision_kind": "milestone_signoff"})
                with self.assertRaisesRegex(ValueError, "Milestone signoff"):
                    self.store.record_human_decision(run, "approve", task_id="T", require_single=True)

    def test_rejected_signoff_can_open_a_new_decision_on_resume(self) -> None:
        sha, first = self._reject_signoff()
        self.store.resume_run(self.run_id)
        self.assertTrue(self.store.wait_for_milestone_signoff(self.run_id, "M1", "Review M1", commit_sha=sha))
        second, = self.store.list_open_decisions(self.run_id)
        self.assertNotEqual(second["decision_id"], first["decision_id"])
        self.assertEqual((second["task_id"], second["candidate_sha"]), (None, sha))
        with self.store._connect() as conn:
            self.assertIsNotNone(self.store._pending_milestone_signoff(conn, self.run_id))
        self.assertTrue(self.store.resolve_decision(self.run_id, "approve", decision_id=second["decision_id"])["should_start_daemon"])
        recorded, = self.events("milestone_signoff_recorded")
        self.assertEqual(recorded["payload"]["decision_id"], second["decision_id"])

    def test_additive_migration_preserves_legacy_run_and_waiting_task(self) -> None:
        self.store.update_task(self.run_id, _TASKS[0], status=TaskStatus.WAITING_HUMAN)
        self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN)
        before = self.store.get_run(self.run_id)
        with closing(sqlite3.connect(self.store.db_path)) as conn, conn:
            conn.execute("DROP TABLE run_decisions")
            conn.execute("DROP TABLE run_resolve_idempotency")

        reopened = StateStore(self.store.db_path)
        self.assertEqual(reopened.get_run(self.run_id), before)
        self.assertEqual(reopened.get_task(self.run_id, _TASKS[0])["status"], TaskStatus.WAITING_HUMAN)
        reopened.record_human_decision(self.run_id, "approve", task_id=_TASKS[0])
        self.assertEqual(reopened.get_task(self.run_id, _TASKS[0])["status"], TaskStatus.PENDING)
        next_wait = reopened.open_decision(self.run_id, "general", "M1", None, None)
        result = reopened.resolve_decision(self.run_id, "approve", decision_id=next_wait, idempotency_key="migrated")
        self.assertTrue(result["should_start_daemon"])
        self.assertEqual(StateStore(self.store.db_path).resolve_decision(self.run_id, "approve", idempotency_key="migrated"), result)


class DecisionEngineTests(ApprovalEngineCase):
    async def test_approved_task_rebuilds_in_a_fresh_worktree_and_records_a_new_gate(self) -> None:
        plan = deskpilot_plan()
        task, = plan.milestones[0].tasks
        run_id = self.start(plan)
        worker, reviewer, invoke = rerun_roles()

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)
        waiting, = self.store.list_open_decisions(run_id)
        first_gate, = self.task_receipts(run_id)
        first_sha = first_gate["payload"]["candidate_sha"]
        self.assertEqual(waiting["candidate_sha"], first_sha)
        self.assertEqual((waiting["decision_kind"], waiting["milestone_id"], waiting["task_id"]), (
            "task_scope_amendment", "M1", task.id,
        ))
        self.assertEqual(fixture_git(self.repo, "show", f"{first_sha}:{DESKPILOT_CASE}"), _FIRST_CASE)
        stopped_task = self.store.get_task(run_id, task.id)
        self.assertEqual(stopped_task["status"], TaskStatus.WAITING_HUMAN)
        self.assertFalse(Path(stopped_task["worktree_path"]).exists())
        self.assertEqual(fixture_git(self.repo, "branch", "--list", stopped_task["branch_name"]), "")

        # Even if the host changes the gate ordering, an approved rebuild must be verified.
        self.config.write_text(self.config.read_text(encoding="utf-8").replace(
            "[policies]\n", "[policies]\nmachine_gate_before_ai_review = false\n",
        ), encoding="utf-8")
        self.reopen_engine()
        note = "Keep the workbook adapter outside this task."
        result = self.store.resolve_decision(
            run_id, "approve", note, decision_id=waiting["decision_id"],
            expected_policy_version=waiting["policy_version"], idempotency_key="approve-workbook-case",
        )
        self.assertTrue(result["should_start_daemon"])
        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(worker.await_count, 2)
        self.assertIn(note, worker.await_args.kwargs["prompt"])
        self.assertIn(note, reviewer.await_args.kwargs["prompt"])
        original, fresh_gate = self.task_receipts(run_id)
        self.assertEqual(original, first_gate)
        self.assertEqual(fresh_gate["payload"]["command"], task.verify_cmd)
        self.assertEqual(fresh_gate["payload"]["exit_code"], 0)
        approved, = self.events(run_id, "human_decision")
        self.assertLess(approved["id"], fresh_gate["id"])
        new_sha = fresh_gate["payload"]["candidate_sha"]
        self.assertNotEqual(new_sha, first_sha)
        self.assertEqual(fixture_git(self.repo, "show", f"{new_sha}:{DESKPILOT_CASE}"), _NEW_CASE)
        self.assertEqual(self.store.list_open_decisions(run_id), [])

    async def test_real_merge_conflict_opens_typed_decision_when_auto_resolution_is_disabled(self) -> None:
        self.config.write_text(self.config.read_text(encoding="utf-8").replace(
            "[policies]\n", "[policies]\nauto_resolve_merge_conflicts = false\n",
        ), encoding="utf-8")
        plan = deskpilot_plan()
        first, = plan.milestones[0].tasks
        second = replace(first, id="M1-T06", title="Add a competing workbook case")
        plan.milestones[0].tasks.append(second)
        run_id = self.start(plan)
        first_worker = stub_executor({DESKPILOT_CASE: _FIRST_CASE})
        second_worker = stub_executor({DESKPILOT_CASE: _NEW_CASE})
        reviewer = stub_reviewer(_PASS, _PASS)
        second_checked_out = asyncio.Event()
        first_merged = asyncio.Event()
        complete_task = self.store.complete_task

        def complete(rid: str, milestone_id: str, task_id: str, **kwargs: object) -> None:
            complete_task(rid, milestone_id, task_id, **kwargs)
            if task_id == first.id:
                first_merged.set()

        async def invoke(*, role_name: str, task_id: str, **kwargs: object) -> tuple[CLIResult, str]:
            if role_name == "micro_orchestrator":
                return await reviewer(**kwargs)
            self.assertEqual(role_name, "bulk_worker")
            if task_id == first.id:
                await asyncio.wait_for(second_checked_out.wait(), timeout=20)
                return await first_worker(**kwargs)
            second_checked_out.set()
            await asyncio.wait_for(first_merged.wait(), timeout=20)
            return await second_worker(**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke), patch.object(self.store, "complete_task", side_effect=complete):
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)

        waiting, = self.store.list_open_decisions(run_id)
        event, = self.events(run_id, "waiting_human_decision")
        self.assertEqual(event["payload"], waiting)
        self.assertEqual((waiting["decision_kind"], waiting["milestone_id"], waiting["task_id"]), (
            "merge_conflict", "M1", second.id,
        ))
        second_gate, = self.task_receipts(run_id, second.id)
        self.assertEqual(waiting["candidate_sha"], second_gate["payload"]["candidate_sha"])
        self.assertEqual(self.store.get_task(run_id, first.id)["status"], TaskStatus.PASSED)
        self.assertEqual(self.store.get_task(run_id, second.id)["status"], TaskStatus.WAITING_HUMAN)
        milestone, = self.store.get_milestones(run_id)
        self.assertEqual(fixture_git(self.repo, "show", f"{milestone['branch_name']}:{DESKPILOT_CASE}"), _FIRST_CASE)

    async def test_worker_quota_exhaustion_opens_general_decision(self) -> None:
        plan = deskpilot_plan()
        task, = plan.milestones[0].tasks
        run_id = self.start(plan)
        quota = CLIResult("rate_limited", 1, "", "Provider quota exhausted", 0, ["stub"])
        with patch.object(self.engine, "_invoke_role", return_value=(quota, "stub:fixture")) as invoke:
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)
        self.assertEqual([call.kwargs["role_name"] for call in invoke.await_args_list], ["bulk_worker", "critical_executor"])
        waiting, = self.store.list_open_decisions(run_id)
        self.assertEqual((waiting["decision_kind"], waiting["milestone_id"], waiting["task_id"]), ("general", "M1", task.id))
        self.assertIsNone(waiting["candidate_sha"])
        event, = self.events(run_id, "waiting_human_decision")
        self.assertEqual(event["payload"], waiting)

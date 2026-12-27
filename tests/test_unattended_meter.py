"""使用真实创建、预占和回执事务验证第 5 节的整期计量。"""
import json
import multiprocessing
import os
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from tests import repair_fixtures, test_guided_api
from vibebaton.cli_runner import CLIResult
from vibebaton.config import ProviderConfig, parse_config_dict
from vibebaton.db import ActiveRunError, RunTerminalError, StateStore
from vibebaton.diagnosis import ROLE, _reserve, _settle
from vibebaton.report import compute_run_limit_state
from vibebaton.review_repair import NodeKey
from vibebaton.schemas import RunLimitPause, RunStatus
from vibebaton.unattended import NO_LIMITS, REFERENCE, PhaseLimits


def _mp_context():
    if os.name != "nt" and threading.active_count() == 1:
        return multiprocessing.get_context("fork")
    return multiprocessing.get_context("spawn")


def reserve(path, run, barrier, results, payload):
    store = StateStore(path)
    barrier.wait(timeout=15)
    try:
        store.log_event(run, "role_invoked", payload=payload)
    except RunLimitPause:
        results.put(False)
    else:
        results.put(True)


def exit_during_diagnosis(path, run, purpose):
    _reserve(StateStore(path), run, "p", "m", purpose, purpose)


def exit_with_overlapping_diagnoses(path, run, release):
    store = StateStore(path)
    token = store.claim_run_execution(run)
    store.update_run_status(run, RunStatus.FAILED)
    for purpose in ("diagnosis", "diagnosis_chat"):
        _reserve(store, run, "p", "m", purpose, purpose)
    if release:
        store.release_run_execution(run, token)


def exit_after_receipt_save(path, run):
    store = StateStore(path)
    store.claim_run_execution(run)
    store.update_run_status(run, RunStatus.RUNNING)
    call = dict(call_id="saved", role="planner", provider="p", model="m", purpose="planning", artifact_key="plan")
    store.log_event(run, "role_invoked", payload=call)

    def crash(conn, rid):
        raise SystemExit(0)

    store._settle_phase = crash
    store.log_event(run, "role_completed", payload=dict(call, status="ok", cost_usd=2.5, duration_sec=30))
    raise AssertionError("fault did not interrupt settlement")


def exit_with_reservation(path, run):
    store = StateStore(path)
    store.claim_run_execution(run)
    store.update_run_status(run, RunStatus.RUNNING)
    start = dict(role="planner", provider="p", model="m", purpose="planning", artifact_key="plan")
    failed = dict(start, call_id="unstarted")
    store.log_event(run, "role_invoked", payload=failed)
    store.log_event(run, "role_completed", payload=dict(failed, status="error", failure_kind="startup_error"))
    store.log_event(run, "role_invoked", payload=dict(start, call_id="interrupted"))


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = StateStore(self.root / "state.sqlite")

    def launch(self, name, parent=None, enabled=True):
        if parent:
            self.store.set_run_result_sha(parent, "a" * 40)
        return self.store.create_lineage_run(
            self.root, name, parent_run_id=parent, mode="overnight", plan_path=None, model_overrides=None,
            cfg=parse_config_dict({"unattended": {"enabled": enabled}}),
            prepare=lambda _: (self.root / "rfc.md", "a" * 40),
        )

    def state(self, run):
        return compute_run_limit_state(self.store.get_events(run, limit=-1))

    def call(self, run, **result):
        self.store.log_event(run, "role_invoked", payload={"artifact_key": "plan"})
        self.store.log_event(run, "role_completed", payload=result)

    def test_history_omits_voided_rework_but_keeps_its_charges(self):
        from tests.test_unattended_limits import writer

        run = self.launch("parent")
        for i in range(4):
            call = json.loads(writer(i, "milestone_repair", target_id=f"M{i}")["payload_json"])
            self.store.log_event(run, "role_invoked", payload=call)
            self.store.log_event(run, "role_completed", payload=dict(
                call, status="ok" if i else "rate_limited", duration_sec=60, cost_usd=1))
            if not i:
                self.store.log_event(run, "milestone_fix_round_voided", payload=dict(round=1, call_id=call["call_id"]))
        self.store.pause_run(run)
        child = self.launch("child", run)
        self.assertEqual(self.state(child)["usage"]["reworks"], 3)
        self.store.update_run_status(child, RunStatus.COMPLETED)
        snapshot = self.store.unattended_snapshot(self.launch("next"))
        self.assertEqual(snapshot.warning, PhaseLimits(5, 5, 5, 4))
        self.assertEqual(snapshot.limits, PhaseLimits(8, 8, 8, 6))
        self.assertEqual(snapshot.history_coverage, (4, 4))

    def test_history_and_two_revisions(self):
        old = self.launch("old", enabled=False)
        self.call(old, duration_sec=60, cost_usd=1)
        self.store.update_run_status(old, RunStatus.COMPLETED)
        run = self.launch("second")
        snapshot = self.store.unattended_snapshot(run)
        self.assertFalse(snapshot.first_run)
        self.assertEqual(snapshot.limits, PhaseLimits(2, 2, 2, 6))
        self.assertEqual(self.state(run)["usage"]["invocations"], 0)
        self.call(run, duration_sec=30)
        self.call(run, duration_sec=90, cost_usd=2.5)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.assertEqual(self.state(run)["usage"]["coverage"]["rate"], 0.5)
        for bad in (PhaseLimits(3, 2, 3, 6), PhaseLimits(3, 3, 2.5, 6), NO_LIMITS):
            with self.assertRaises(ValueError):
                self.store.update_phase_limits(run, bad)
            with self.assertRaises(ActiveRunError):
                self.store.resume_run(run)
        limits = PhaseLimits(10, 4, 4, 6)
        self.store.update_phase_limits(run, limits)
        self.assertEqual(self.store.unattended_snapshot(run), snapshot)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.store.resume_run(run)
        for child in ("child", "grandchild"):
            self.store.pause_run(run)
            run = self.launch(child, run, enabled=False)
            self.assertEqual(self.store.unattended_snapshot(run).limits, limits)
            self.call(run, duration_sec=15, cost_usd=0)
        self.store = StateStore(self.store.db_path)
        usage = self.state(run)["usage"]
        self.assertEqual((usage["invocations"], usage["model_minutes"], usage["reported_cost_usd"]), (4, 2.5, 2.5))
        self.assertEqual(usage["coverage"]["rate"], 0.75)
        budget = self.store.read_recovery(NodeKey(run, "task", "T")).budget
        self.assertEqual(budget.cumulative, budget.period)
        self.assertEqual(budget.period.invocations, 4)
        self.store.update_run_status(run, RunStatus.COMPLETED)
        next_run = self.launch("next")
        self.assertEqual(self.store.unattended_snapshot(next_run).limits, PhaseLimits(8, 5, 5, 6))

    def test_first_and_no_samples(self):
        first = self.launch("first")
        self.assertTrue(self.store.unattended_snapshot(first).first_run)
        self.store.update_run_status(first, RunStatus.FAILED)
        self.store.archive_run(first)
        second = self.launch("second")
        self.assertFalse(self.store.unattended_snapshot(second).first_run)
        self.assertEqual(self.store.unattended_snapshot(second).limits, NO_LIMITS)
        self.assertEqual(self.store.unattended_snapshot(second).warning, REFERENCE["medium"])
        self.call(second, duration_sec=42000)
        self.assertIsNone(self.state(second)["reached"])
        self.assertEqual(self.kinds(second).count("limit_warning"), 1)

    def kinds(self, run):
        return [e["kind"] for e in self.store.get_events(run, limit=-1)]

    def limited(self, limits):
        run = self.launch("limited")
        self.store.update_phase_limits(run, limits)
        return run

    def race(self, run, payloads):
        context = _mp_context()
        barrier, results = context.Barrier(2), context.Queue()
        workers = [context.Process(target=reserve, args=(self.store.db_path, run, barrier, results, p))
                   for p in payloads]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(25)
            self.assertEqual(worker.exitcode, 0)
        self.assertCountEqual([results.get(timeout=3) for _ in workers], [True, False])
        self.store = StateStore(self.store.db_path)

    def test_two_tasks_compete_for_last_rework(self):
        run = self.limited(PhaseLimits(10, 0, 0, 1))
        calls = []
        for task in ("T1", "T2"):
            start = dict(role="worker", provider="p", model="m", node_kind="task", target_id=task,
                         cycle=0, purpose="task_execute", call_id=task, artifact_key=f"{task}_exec_1")
            self.store.log_event(run, "role_invoked", task_id=task, payload=start)
            self.store.log_event(run, "role_completed", task_id=task, payload=dict(start, status="ok"))
            calls.append(dict(start, call_id=f"{task}-repair", artifact_key=f"{task}_exec_2"))
        self.race(run, calls)
        state = self.state(run)
        self.assertEqual(state["hits"], ["max_reworks"])
        self.assertEqual((state["usage"]["invocations"], state["usage"]["reworks"]), (3, 1))
        self.assertIsNone(state["reached"])
        winner = next(e for e in reversed(self.store.get_events(run)) if e["kind"] == "role_invoked")
        self.store.log_event(run, "role_completed", payload=dict(json.loads(winner["payload_json"]), status="ok"))
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.assertEqual(self.state(run)["limit_pause"]["hits"], ["max_reworks"])

    def test_competing_processes_and_late_receipts(self):
        run = self.limited(PhaseLimits(2, 1, 1, 0))
        self.store.log_event(run, "role_invoked")
        self.race(run, [{"artifact_key": key} for key in ("panel", "plan")])
        self.assertEqual(self.kinds(run).count("role_invoked"), 2)
        self.assertEqual(self.state(run)["pending"], 2)
        self.assertIsNone(self.state(run)["reached"])
        self.assertNotIn("limit_reached", self.kinds(run))
        for key in ("plan", "panel", "diagnosis", "chat"):
            with self.assertRaises(RunLimitPause):
                self.store.log_event(run, "role_invoked", payload={"artifact_key": key})
        self.store.log_event(run, "role_completed", payload=dict(duration_sec=90, cost_usd=1.5))
        first = self.state(run)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.assertEqual(first["limit_pause"]["hits"], ["max_model_minutes", "max_reported_cost_usd"])
        self.store.log_event(run, "panel_member_completed", payload=dict(metered_dispatch=True, cost_usd=1.5))
        self.store.log_event(run, "role_completed", payload=dict(duration_sec=30, cost_usd=2))
        state = self.state(run)
        self.assertEqual(state["hits"], ["max_invocations", "max_model_minutes", "max_reported_cost_usd"])
        self.assertEqual(state["limit_pause"]["hits"], state["hits"])
        self.assertEqual(state["usage"]["reported_cost_usd"], 3.5)
        self.assertEqual(state["usage"]["coverage"]["completed"], 2)
        self.store.update_run_status(run, RunStatus.FAILED)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        with self.assertRaises(ActiveRunError):
            self.store.resume_run(run)

    def test_atomic_charge_and_bound_refund(self):
        run = self.limited(PhaseLimits(10, 0, 0, 1))
        task = dict(role="worker", provider="p", model="m", node_kind="task", target_id="T",
                    cycle=0, purpose="task_execute", call_id="one", artifact_key="T_exec_1")
        self.store.log_event(run, "role_invoked", payload=task)
        self.store.log_event(run, "role_completed", payload=dict(task, status="ok"))
        repair = dict(task, call_id="two", purpose="task_repair", round=1, attempt=1, candidate_id="c")
        self.store.log_event(run, "role_invoked", payload=repair)
        self.assertEqual(self.state(run)["hits"], ["max_reworks"])
        with self.assertRaises(RunLimitPause):
            self.store.log_event(run, "role_invoked", payload=task)
        self.store.log_event(run, "role_completed", payload=dict(repair, status="error", failure_kind="startup_error"))
        usage = self.state(run)["usage"]
        self.assertEqual((usage["invocations"], usage["reworks"], usage["coverage"]["completed"]), (1, 0, 1))
        self.assertIsNone(usage["reported_cost_usd"])
        retry = dict(repair, call_id="three")
        self.store.log_event(run, "role_invoked", payload=retry)
        with self.store._connect() as conn:
            conn.execute("""CREATE TRIGGER reject_pause BEFORE INSERT ON events WHEN NEW.kind='limit_reached'
                            BEGIN SELECT RAISE(ABORT,'pause rejected'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.log_event(run, "role_completed", payload=dict(retry, status="ok"))
        self.assertEqual(self.state(run)["pending"], 1)
        self.assertEqual(self.kinds(run).count("role_completed"), 2)
        self.assertNotEqual(self.store.get_run(run)["status"], "PAUSED")
        with self.store._connect() as conn:
            conn.execute("DROP TRIGGER reject_pause")
        self.store.log_event(run, "role_completed", payload=dict(retry, status="ok"))
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.assertEqual(self.state(run)["settled_hits"], ["max_reworks"])

    def test_last_call_refund_and_warning_after_restart(self):
        old = self.launch("history")
        self.call(old)
        self.store.update_run_status(old, RunStatus.COMPLETED)
        run = self.launch("new")
        self.assertEqual(self.store.unattended_snapshot(run).warning.max_invocations, 1)
        start = dict(role="planner", provider="p", model="m", artifact_key="plan", purpose="planning")
        for step in range(2):
            attempt = dict(start, call_id=f"bad-{step}")
            self.store.log_event(run, "role_invoked", payload=attempt)
            self.store = StateStore(self.store.db_path)
            if step:
                with self.assertRaises(RunLimitPause):
                    self.store.log_event(run, "role_invoked", payload=start)
            self.store.log_event(run, "role_completed", payload=dict(
                attempt, status="error", failure_kind="startup_error", duration_sec=180))
            self.assertEqual(self.state(run)["usage"]["invocations"], step)
            self.assertEqual(self.kinds(run).count("limit_warning"), step)
            self.assertNotIn("limit_reached", self.kinds(run))
            self.assertEqual(self.store.get_run(run)["status"], "PENDING")
            actual = dict(start, call_id=f"ok-{step}")
            self.store.log_event(run, "role_invoked", payload=actual)
            self.store.log_event(run, "role_completed", payload=dict(actual, status="ok"))
        self.assertEqual(self.kinds(run).count("limit_warning"), 1)
        self.assertEqual(self.kinds(run).count("limit_reached"), 1)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")

    def test_warning_counts_only_settled_calls_and_follows_revisions(self):
        old = self.launch("old")
        self.call(old)
        self.store.update_run_status(old, RunStatus.COMPLETED)
        run = self.launch("root")
        self.store.update_phase_limits(run, PhaseLimits(4, 0, 0, 0))
        for cid in ("first", "last"):
            self.store.log_event(run, "role_invoked", payload={"call_id": cid})
        self.store.log_event(run, "role_completed", payload={"call_id": "last"})
        warning, = [e for e in self.store.get_events(run) if e["kind"] == "limit_warning"]
        self.assertEqual(json.loads(warning["payload_json"])["measured_value"], 1)
        self.assertEqual(self.state(run)["pending"], 1)
        self.store.log_event(run, "role_completed", payload={"call_id": "first"})
        child = self.launch("child", run)
        self.call(child)
        self.assertNotIn("limit_warning", self.kinds(child))

    def test_void_retry_does_not_erase_a_real_stop(self):
        run = self.limited(PhaseLimits(2, 0, 0, 1))
        task = dict(role="worker", provider="p", model="m", node_kind="task", target_id="T",
                    cycle=0, purpose="task_execute", call_id="one", artifact_key="T_exec_1")
        repair = dict(task, call_id="two", purpose="task_repair", round=1, attempt=1, candidate_id="c")
        for call in (task, repair):
            self.store.log_event(run, "role_invoked", payload=call)
            self.store.log_event(run, "role_completed", payload=dict(call, status="ok"))
        self.store.log_event(run, "repair_round_voided", payload=dict(repair, void_reason="gate_environment"))
        self.store = StateStore(self.store.db_path)
        self.assertEqual(self.state(run)["usage"]["reworks"], 0)
        self.assertEqual(self.state(run)["hits"], ["max_invocations"])
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        with self.assertRaises(ActiveRunError):
            self.store.resume_run(run)
        with self.assertRaises(ValueError):
            self.store.update_phase_limits(run, PhaseLimits(2, 0, 0, 2))
        self.store.update_phase_limits(run, PhaseLimits(3, 0, 0, 2))
        self.store.resume_run(run)
        self.assertEqual(self.store.get_run(run)["status"], "RUNNING")

    def test_non_node_refunds_require_matching_dispatch_and_no_billing(self):
        run = self.launch("root")
        for purpose in ("planning", "panel", "diagnosis", "diagnosis_chat"):
            start = dict(role="planner", provider="p", model="m", artifact_key=purpose,
                         purpose=purpose, call_id=purpose)
            self.store.log_event(run, "role_invoked", payload=start)
            self.store.log_event(run, "role_completed", payload=dict(
                start, status="error", failure_kind="template_error", duration_sec=120,
            ))
        self.assertEqual(self.state(run)["usage"]["invocations"], 0)
        for i, change in enumerate((dict(provider="other"), dict(cost_usd=1), dict(prompt_tokens=10))):
            start["call_id"] = str(i)
            self.store.log_event(run, "role_invoked", payload=start)
            self.store.log_event(run, "role_completed", payload=dict(
                start, status="error", failure_kind="startup_error", duration_sec=60, **change,
            ))
        events = self.store.get_events(run, limit=-1)
        usage = compute_run_limit_state(events + events)["usage"]
        self.assertEqual((usage["invocations"], usage["model_minutes"], usage["reported_cost_usd"]), (3, 3, 1))

    def test_stop_cannot_be_bypassed_by_revision_approval_or_legacy_baseline(self):
        run = self.limited(PhaseLimits(1, 0, 0, 0))
        self.call(run)
        with self.assertRaises(ActiveRunError):
            self.launch("revision", run)
        with self.assertRaises(ValueError):
            self.store.log_event(run, "limits_in_force", payload={"max_invocations": 99})
        self.store.record_human_decision(run, "approve")
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.assertEqual(self.kinds(run).count("limit_reached"), 1)
        self.assertEqual(self.state(run)["baseline_event_id"], 0)
        with self.assertRaises(ActiveRunError):
            self.store.request_run_stop(run)
        self.assertFalse(self.store.is_stop_requested(run))
        self.store.update_phase_limits(run, PhaseLimits(2, 0, 0, 0))
        with self.assertRaises(ValueError):
            self.store.update_phase_limits(run, NO_LIMITS)
        with self.assertRaises(RunLimitPause):
            self.store.log_event(run, "role_invoked")
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")

    def test_limit_while_stopping_for_replan(self):
        run = self.limited(PhaseLimits(1, 0, 0, 0))
        self.store.log_event(run, "role_invoked")
        self.store.request_run_stop(run)
        self.store.log_event(run, "role_completed")
        with self.assertRaises(ActiveRunError):
            self.store.complete_run_stop(run, "a" * 40)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.store.update_phase_limits(run, PhaseLimits(2, 0, 0, 0))
        self.store.complete_run_stop(run, "a" * 40)
        child = self.launch("child", run)
        self.assertEqual(self.state(child)["usage"]["invocations"], 1)

    def test_adjustment_waits_for_the_parking_executor_and_late_diagnosis(self):
        run = self.limited(PhaseLimits(0, 0, 2, 0))
        other = StateStore(self.store.db_path)
        token = self.store.claim_run_execution(run)
        self.store.update_run_status(run, RunStatus.RUNNING)
        other.update_phase_limits(run, PhaseLimits(0, 0, 1, 0))
        diagnosis = dict(purpose="diagnosis", call_id="late", role="diagnostic", provider="p",
                         model="m", artifact_key="diagnosis")
        self.store.log_event(run, "role_invoked", payload=diagnosis)
        self.call(run, cost_usd=1)
        paused = self.state(run)["limit_pause"]
        raised = PhaseLimits(0, 0, 4, 0)
        with self.assertRaises(ActiveRunError):
            other.update_phase_limits(run, raised)
        self.store.log_event(run, "role_completed", payload=dict(diagnosis, status="ok", cost_usd=1))
        self.assertEqual(self.state(run)["pending"], 0)
        with self.assertRaises(ActiveRunError):
            other.update_phase_limits(run, raised)
        self.assertEqual(self.state(run)["limit_pause"], paused)
        self.store.release_run_execution(run, token)
        other.update_phase_limits(run, raised)
        self.assertIsNone(self.state(run)["limit_pause"])
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        other.resume_run(run)
        self.assertEqual(self.state(run)["usage"]["reported_cost_usd"], 2)

    def test_replan_waits_for_diagnosis_and_chat_before_inheriting_cost(self):
        for purpose, cost in (("diagnosis", 0.5), ("diagnosis_chat", 2)):
            with self.subTest(purpose=purpose):
                self.store = StateStore(self.root / f"{purpose}.sqlite")
                run = self.limited(PhaseLimits(0, 0, 1, 0))
                self.store.update_run_status(run, RunStatus.FAILED, summary="gate failed")
                start = dict(purpose=purpose, call_id="first", role="diagnostic", provider="p",
                             model="m", artifact_key=purpose)
                self.store.log_event(run, "role_invoked", payload=start)
                self.store.request_run_stop(run)
                self.assertFalse(self.store.run_stop_settled(run))
                with self.assertRaises(ActiveRunError):
                    self.store.complete_run_stop(run, "a" * 40)
                with self.assertRaises(RunLimitPause):
                    self.store.log_event(run, "role_invoked", payload=dict(start, call_id="late"))
                self.store.log_event(run, "role_completed", payload=dict(start, status="ok", cost_usd=cost))
                self.assertTrue(self.store.run_stop_settled(run))
                if cost > 1:
                    with self.assertRaises(ActiveRunError):
                        self.store.complete_run_stop(run, "a" * 40)
                    self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
                    self.store.update_phase_limits(run, PhaseLimits(0, 0, 3, 0))
                self.store.complete_run_stop(run, "a" * 40)
                child = self.launch("child-" + purpose, run)
                usage = self.state(child)["usage"]
                self.assertEqual((usage["invocations"], usage["reported_cost_usd"]), (1, cost))

    def test_reap_external_diagnosis_and_chat_preserves_live_sibling(self):
        run = self.limited(PhaseLimits(3, 0, 0, 0))
        self.store.update_run_status(run, RunStatus.FAILED, summary="gate failed")
        live = _reserve(self.store, run, "p", "m", "manual", "diagnosis")
        for purpose in ("diagnosis", "diagnosis_chat"):
            worker = _mp_context().Process(
                target=exit_during_diagnosis, args=(self.store.db_path, run, purpose))
            worker.start()
            worker.join(20)
            self.assertEqual(worker.exitcode, 0)
        self.store = StateStore(self.store.db_path)
        self.assertFalse(self.store.has_run_executor(run))
        self.assertEqual(self.state(run)["pending"], 1)
        self.assertEqual(self.store.get_run(run)["status"], "FAILED")
        self.store.log_event(run, "role_completed", payload=dict(live, status="ok", cost_usd=1))
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        events = self.store.get_events(run, limit=-1)
        def calls(kind):
            return [json.loads(e["payload_json"]) for e in events if e["kind"] == kind]
        starts = calls("role_invoked")
        ends = calls("role_completed")
        self.assertCountEqual([(p["call_id"], p["executor_id"]) for p in starts],
                              [(p["call_id"], p["executor_id"]) for p in ends])
        self.assertCountEqual([p["status"] for p in ends], ["error", "error", "ok"])
        self.store.update_phase_limits(run, PhaseLimits(4, 0, 0, 0))
        self.store.request_run_stop(run)
        self.assertTrue(self.store.run_stop_settled(run))
        self.store.complete_run_stop(run, "a" * 40)
        usage = self.state(self.launch("child", run))["usage"]
        self.assertEqual((usage["invocations"], usage["reported_cost_usd"]), (3, 1))

    def test_release_settles_only_owned_pending_calls_and_keeps_first_receipt(self):
        run = self.limited(PhaseLimits(3, 0, 0, 0))
        token = self.store.claim_run_execution(run)
        self.store.update_run_status(run, RunStatus.RUNNING)
        # 旧运行可能在持有执行锁时已有独立追问，释放运行锁不能代它结算。
        live = dict(call_id="independent", role=ROLE, provider="p", model="m",
                    artifact_key="independent", purpose="diagnosis_chat")
        self.store.log_event(run, "role_invoked", actor=f"{ROLE}:m", payload=live)
        for key in ("unknown", "complete"):
            call = dict(call_id=key, purpose="planning", role="planner", provider="p", model="m", artifact_key=key)
            self.store.log_event(run, "role_invoked", payload=call)
        receipt = dict(call, status="ok", cost_usd=2.5, duration_sec=30)
        self.store.log_event(run, "role_completed", payload=receipt)
        self.store.log_event(run, "role_completed", payload=receipt)
        self.store.release_run_execution(run, "not-owner")
        self.assertEqual(self.state(run)["pending"], 2)
        self.store.release_run_execution(run, token)
        self.store = StateStore(self.store.db_path)
        self.assertFalse(self.store.has_run_executor(run))
        self.assertEqual(self.state(run)["pending"], 1)
        self.assertEqual(self.kinds(run).count("role_completed"), 2)
        self.store.log_event(run, "role_completed", payload=dict(live, status="ok", cost_usd=1))
        state = self.state(run)
        self.assertEqual((state["pending"], state["usage"]["invocations"]), (0, 3))
        self.assertEqual((state["usage"]["reported_cost_usd"], state["usage"]["model_minutes"]), (3.5, 0.5))
        self.assertEqual(self.kinds(run).count("limit_reached"), 1)

    def test_saved_result_survives_exit_before_limit_commit(self):
        run = self.limited(PhaseLimits(0, 0, 1, 0))
        worker = _mp_context().Process(target=exit_after_receipt_save, args=(self.store.db_path, run))
        worker.start()
        worker.join(20)
        self.assertEqual(worker.exitcode, 0)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT call_id FROM phase_receipts").fetchone()[0], "saved")
        self.assertFalse(self.store.has_run_executor(run))
        self.store = StateStore(self.store.db_path)
        completed, = [json.loads(e["payload_json"]) for e in self.store.get_events(run) if e["kind"] == "role_completed"]
        self.assertEqual((completed["status"], completed["cost_usd"], completed["duration_sec"]), ("ok", 2.5, 30))
        self.assertEqual(self.kinds(run).count("limit_reached"), 1)
        self.assertEqual(self.state(run)["pending"], 0)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        with self.store._connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM phase_receipts").fetchone())

    def test_diagnoses_outlive_same_process_run_lock(self):
        for release in (True, False):
            with self.subTest(release=release):
                self.store = StateStore(self.root / f"overlap-{release}.sqlite")
                run = self.limited(PhaseLimits(2, 0, 0, 0))
                worker = _mp_context().Process(
                    target=exit_with_overlapping_diagnoses, args=(self.store.db_path, run, release))
                worker.start()
                worker.join(20)
                self.assertEqual(worker.exitcode, 0)
                self.assertFalse(self.store.has_run_executor(run))
                self.assertEqual(self.state(run)["pending"], 0)
                self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
                ends = [json.loads(e["payload_json"]) for e in self.store.get_events(run)
                        if e["kind"] == "role_completed"]
                self.assertCountEqual([p["purpose"] for p in ends], ["diagnosis", "diagnosis_chat"])
                self.assertEqual(len({p["executor_id"] for p in ends}), 2)
                self.assertEqual(self.kinds(run).count("limit_reached"), 1)
                self.store.update_phase_limits(run, PhaseLimits(3, 0, 0, 0))
                self.assertEqual(self.store.get_run(run)["status"], "FAILED")
                self.store.request_run_stop(run)
                self.assertTrue(self.store.run_stop_settled(run))

    def test_reap_only_dead_owners_unsettled_reservations(self):
        run = self.limited(PhaseLimits(2, 0, 0, 0))
        diagnostic = dict(purpose="diagnosis", call_id="external", role="diagnostic", provider="p",
                          model="m", artifact_key="diagnosis")
        worker = _mp_context().Process(
            target=exit_with_reservation, args=(self.store.db_path, run))
        worker.start()
        worker.join(20)
        self.assertEqual(worker.exitcode, 0)
        self.store.log_event(run, "role_invoked", payload=diagnostic)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.assertFalse(self.store.has_run_executor(run))
        self.assertEqual(self.state(run)["pending"], 1)
        self.assertEqual(self.kinds(run).count("role_completed"), 2)
        self.assertIsNone(self.state(run)["limit_pause"])
        self.store.log_event(run, "role_completed", payload=dict(diagnostic, status="ok", cost_usd=1))
        self.assertEqual(self.state(run)["pending"], 0)
        self.assertEqual(self.state(run)["limit_pause"]["hits"], ["max_invocations"])
        self.store.update_phase_limits(run, PhaseLimits(3, 0, 0, 0))
        self.store.resume_run(run)
        self.store.pause_run(run)
        child = self.launch("child", run)
        usage = self.state(child)["usage"]
        self.assertEqual((usage["invocations"], usage["coverage"]["completed"]), (2, 2))
        self.assertEqual(usage["coverage"]["reported"], 1)

    def test_archive_and_diagnosis_reservations_exclude_each_other(self):
        for purpose in ("diagnosis", "diagnosis_chat"):
            for cost in (0.5, 1):
                with self.subTest(purpose=purpose, cost=cost):
                    self.store = StateStore(self.root / f"{purpose}-{cost}.sqlite")
                    other = StateStore(self.store.db_path)
                    run = self.limited(PhaseLimits(0, 0, 1, 0))
                    self.store.update_run_status(run, RunStatus.FAILED)
                    start = _reserve(self.store, run, "p", "m", purpose, purpose)
                    with self.assertRaises(ActiveRunError):
                        other.archive_run(run)
                    self.store.log_event(run, "role_completed", payload=dict(start, status="ok", cost_usd=cost))
                    self.assertEqual(other.get_run(run)["status"], "PAUSED" if cost == 1 else "FAILED")
                    other.archive_run(run)
                    with self.assertRaises(RunTerminalError):
                        _reserve(self.store, run, "p", "m", "late", purpose)
                    other.unarchive_run(run)
                    self.assertEqual(self.kinds(run).count("limit_reached"), int(cost == 1))
                    if cost == 1:
                        other.update_phase_limits(run, PhaseLimits(0, 0, 2, 0))
                    other.request_run_stop(run)
                    other.complete_run_stop(run, "a" * 40)
                    self.assertEqual(self.state(run)["usage"]["reported_cost_usd"], cost)

    def test_unarchive_restores_missing_stop_after_late_diagnosis(self):
        run = self.limited(PhaseLimits(1, 0, 0, 0))
        self.store.update_run_status(run, RunStatus.FAILED, summary="gate failed")
        start = _reserve(self.store, run, "p", "m", "manual", "diagnosis")
        # Recreate a previously allowed archive during an in-flight dispatch.
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET archived_at=1 WHERE id=?", (run,))
        self.store.log_event(run, "role_completed", payload=dict(start, status="ok"))
        self.assertIsNone(self.state(run)["limit_pause"])
        self.assertEqual(self.store.unarchive_run(run)["status"], "PAUSED")
        self.store.update_phase_limits(run, PhaseLimits(2, 0, 0, 0))
        self.assertEqual(self.store.get_run(run)["summary"], "gate failed")
        self.assertEqual(self.state(run)["usage"]["invocations"], 1)

    def test_diagnosis_preserves_failed_retry(self):
        run = self.limited(PhaseLimits(1, 0, 0, 0))
        self.store.update_run_status(run, RunStatus.FAILED, summary="gate failed")
        self.call(run)
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        with self.assertRaises(ValueError):
            self.store.retry_failed_run(run, source="auto_apply")
        self.store.update_phase_limits(run, PhaseLimits(2, 0, 0, 0))
        self.assertEqual(self.store.get_run(run)["status"], "FAILED")
        self.assertEqual(self.store.get_run(run)["summary"], "gate failed")
        with self.assertRaises(ActiveRunError):
            self.store.retry_failed_run(run, source="auto_apply")
        self.assertNotIn("failure_retried", self.kinds(run))

    def test_abnormal_parent_excludes_whole_sample_and_legacy_stays_local(self):
        run = self.launch("old", enabled=False)
        self.call(run, cost_usd=900)
        self.store.log_event(run, "limit_reached")
        self.store.log_event(run, "limits_in_force", payload={"max_invocations": 1})
        self.assertEqual(self.state(run)["usage"]["invocations"], 0)
        self.store.log_event(run, "unattended_abnormal", actor="human", payload={"abnormal": True})
        child = self.launch("child", run)
        self.store.update_run_status(child, RunStatus.COMPLETED)
        second = self.launch("ordinary")
        self.assertEqual(self.store.unattended_snapshot(second).limits, NO_LIMITS)
        self.call(second)
        self.store.update_run_status(second, RunStatus.COMPLETED)
        third = self.launch("third")
        self.assertEqual(self.state(third)["history_coverage"]["rate"], 0)
        self.assertEqual(self.store.unattended_snapshot(third).limits.max_reported_cost_usd, 0)
        self.assertNotIn("limits_in_force", self.kinds(third))


class LegacyDiagnosisApprovalTests(test_guided_api.GuidedApiTestCase):
    def test_legacy_approval_waits_for_diagnosis(self):
        self._check_approval("diagnosis", 0.5, 1)

    def test_legacy_approval_waits_for_chat_and_limit_adjustment(self):
        self._check_approval("diagnosis_chat", 2.5, 90)

    def _ready_approval(self):
        git = test_guided_api._git
        original = git(self.repo, "rev-parse", "main")
        git(self.repo, "checkout", "-q", "-b", "dev")
        (self.repo / "feature.txt").write_text("approved", encoding="utf-8")
        git(self.repo, "add", "feature.txt")
        git(self.repo, "commit", "-qm", "feature")
        git(self.repo, "checkout", "-q", "main")
        cfg = parse_config_dict({"unattended": {"enabled": True}})
        rfc = self.repo / ".baton" / "00_RFC.md"
        rfc.write_text("# Offline approval", encoding="utf-8")
        run = repair_fixtures.legacy_sample(self.store, self.store.create_run(self.repo, rfc, cfg=cfg))
        self.assertIsNone(self.store.get_run(run)["start_sha"])
        self.store.update_phase_limits(run, PhaseLimits(20, 1, 1, 0))
        self.store.update_run_status(run, RunStatus.READY_FOR_FINAL_GATE)
        workspace = self._get("/api/config/roles")[1]["workspace"]
        path = f"/api/runs/{run}/finalize?" + urlencode({"expected_workspace": json.dumps(workspace)})
        return run, path, original

    def _archive_order(self, archive_first):
        from vibebaton import web_server

        run, path, original = self._ready_approval()
        other = StateStore(self.repo / ".baton" / "state.sqlite")
        create_tag = web_server.create_backup_tag

        def prepare(*args, **kwargs):
            tag = create_tag(*args, **kwargs)
            if archive_first:
                other.archive_run(run)
            return tag

        with (
            patch.object(web_server, "create_backup_tag", side_effect=prepare) as backup,
            patch.object(web_server, "_move_base_ref", wraps=web_server._move_base_ref) as move,
        ):
            status, response = self._post(path, {"action": "approve"})
            if response.get("code") == "UNATTENDED_CHECKLIST_CHANGED":
                self.assertEqual(status, 409)
                status, response = self._post(path, {
                    "action": "approve", "reviewed_merge_sha": response["unattended"]["merge_sha"],
                })
            backup.assert_called_once()
        if archive_first:
            move.assert_not_called()
            self.assert_error((status, response), 409)
            self.assertEqual(response["code"], "RUN_STALE")
            self.assertEqual(test_guided_api._git(self.repo, "rev-parse", "main"), original)
            self.assertEqual(other.get_run(run)["status"], RunStatus.READY_FOR_FINAL_GATE)
            self.assertIsNotNone(other.get_run(run)["archived_at"])
        else:
            self.assertEqual(status, 200, response)
            move.assert_called_once()
            with self.assertRaises(RunTerminalError):
                other.archive_run(run)
            self.assertEqual(test_guided_api._git(self.repo, "show", "main:feature.txt"), "approved")
            self.assertEqual(other.get_run(run)["status"], RunStatus.COMPLETED)
            self.assertIsNone(other.get_run(run)["archived_at"])
        order = [e["kind"] for e in other.get_events(run) if e["kind"] in ("run_archived", "final_gate_approved")]
        self.assertEqual(order, ["run_archived" if archive_first else "final_gate_approved"])

    def test_archive_during_preparation_prevents_approval(self):
        self._archive_order(True)

    def test_approval_prevents_late_archive(self):
        self._archive_order(False)

    def _check_approval(self, purpose, cost, seconds):
        git = test_guided_api._git
        run, path, original = self._ready_approval()
        # 旧版在状态变化后仍可能写下不带 failure_epoch 的诊断预占。
        call = dict(call_id="legacy", purpose=purpose, artifact_key=purpose, role=ROLE, provider="demo", model="model")
        self.store.log_event(run, "role_invoked", payload=call)

        def assert_unmerged():
            self.assertEqual(git(self.repo, "rev-parse", "main"), original)
            self.assertFalse(any(e["kind"] == "final_gate_approved" for e in self.store.get_events(run)))

        self.assertEqual(compute_run_limit_state(self.store.get_events(run))["pending"], 1)
        approval = {"action": "approve"}
        status, response = self._post(path, approval)
        if response.get("code") == "UNATTENDED_CHECKLIST_CHANGED":
            self.assertEqual(status, 409)
            assert_unmerged()
            approval["reviewed_merge_sha"] = response["unattended"]["merge_sha"]
            self.assertTrue(approval["reviewed_merge_sha"])
            status, response = self._post(path, approval)
        self.assert_error((status, response), 409)
        assert_unmerged()
        _settle(self.store, run, ProviderConfig("demo"), "model", call,
                CLIResult("ok", 0, "", "", seconds, [], cost_usd=cost))
        state = compute_run_limit_state(self.store.get_events(run))
        self.assertEqual((state["pending"], state["usage"]["reported_cost_usd"]), (0, cost))
        if cost >= 1:
            self.assertEqual(self.store.get_run(run)["status"], RunStatus.PAUSED)
            self.assertCountEqual(state["limit_pause"]["hits"], ["max_model_minutes", "max_reported_cost_usd"])
            self.assert_error(self._post(path, approval), 409)
            with self.assertRaises(ValueError):
                self.store.update_phase_limits(run, PhaseLimits(20, 1, 3, 0))
            self.store.update_phase_limits(run, PhaseLimits(20, 2, 3, 0))
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.READY_FOR_FINAL_GATE)
        assert_unmerged()
        status, response = self._post(path, approval)
        self.assertEqual(status, 200, response)
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.COMPLETED)
        self.assertEqual(git(self.repo, "show", "main:feature.txt"), "approved")
        events = [e["kind"] for e in self.store.get_events(run)]
        for kind in ("role_invoked", "role_completed", "final_gate_approved"):
            self.assertEqual(events.count(kind), 1)


class DiagnosisFinalizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_diagnosis_blocks_retry_until_settled(self):
        await self._check_retry("diagnosis", 0.5)

    async def test_pending_chat_parks_before_finalization(self):
        await self._check_retry("diagnosis_chat", 2.5)

    async def _check_retry(self, purpose, cost):
        from tests.test_unattended_dispatch import DispatchTests
        from vibebaton.web_server import _check_lineage_approval_in_conn

        case = DispatchTests()
        case.enterContext = self.enterContext
        case.setUp()
        store = case.store
        run = case.engine.create_run(case.rfc)
        store.update_phase_limits(run, PhaseLimits(20, 0, 1, 0))
        store.update_run_status(run, RunStatus.FAILED, summary="planning failed")
        other = StateStore(store.db_path, workspace=case.repo)
        call = _reserve(store, run, "demo", "model", purpose, purpose)
        self.assertEqual(case.state(run)["pending"], 1)
        self.assertFalse(case.state(run)["hits"])
        with self.assertRaises(ActiveRunError):
            other.retry_failed_run(run, resume_message="retry")
        self.assertEqual(other.get_run(run)["status"], RunStatus.FAILED)
        for kind in ("failure_retried", "run_resumed", "ready_for_final_gate", "final_gate_approved"):
            self.assertFalse(case.events(run, kind))
        _settle(store, run, ProviderConfig("demo"), "model", call, CLIResult("ok", 0, "", "", 1, [], cost_usd=cost))
        self.assertEqual(case.state(run)["pending"], 0)
        self.assertEqual(len(case.events(run, "limit_reached")), int(cost >= 1))
        if cost >= 1:
            self.assertEqual(other.get_run(run)["status"], RunStatus.PAUSED)
            self.assertEqual(case.state(run)["hits"], ["max_reported_cost_usd"])
            with self.assertRaises(ActiveRunError):
                other.resume_run(run)
            with self.assertRaises(ValueError):
                other.update_phase_limits(run, PhaseLimits(20, 0, cost, 0))
            other.update_phase_limits(run, PhaseLimits(20, 0, 3, 0))
        self.assertEqual(other.get_run(run)["status"], RunStatus.FAILED)
        other.retry_failed_run(run, resume_message="retry")

        async def offline(*args, **kwargs):
            return replace(await case.provider(*args, **kwargs), cost_usd=0)

        with patch("vibebaton.engine.run_provider_cli", offline):
            self.assertEqual(await case.engine.execute_run(run), RunStatus.READY_FOR_FINAL_GATE)
        token = other.claim_run_execution(run)
        try:
            ready = other.get_run(run)
            with other._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                _check_lineage_approval_in_conn(conn, ready, token)
        finally:
            other.release_run_execution(run, token)
        self.assertEqual(case.state(run)["usage"]["reported_cost_usd"], cost)
        self.assertEqual(len(case.events(run, "failure_retried")), 1)
        for kind in ("role_invoked", "role_completed"):
            self.assertEqual(sum(p.get("call_id") == call["call_id"] for p in case.events(run, kind)), 1)
        self.assertFalse(case.events(run, "final_gate_approved"))

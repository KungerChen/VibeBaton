"""Phase 32 M6-T05: targeted failure retry, scheduling and node-scoped history (AC20, AC21, AC30).

Store scenarios extend the M6 golden ``RecoveryFixture``: a real SQLite store, real Git
candidates and scripted v1 ledgers. Scheduler scenarios drive ``_execute_milestone`` with
scripted task executors, so the persisted selection is what decides each dispatch.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock, patch

from tests import repair_fixtures as fx
from tests import test_engine_poll_and_cleanup as poll
from tests import test_repair_recovery as golden
from vibebaton import diagnosis, web_diagnosis
from vibebaton.db import StateStore
from vibebaton.diagnosis import DiagnosisError
from vibebaton.engine import OrchestrationEngine
from vibebaton.review_repair import CycleOpening, NodeKey, RetryScope, node_cycle
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, SchemaValidationError, TaskSpec, TaskStatus

M1, M2 = "M1", "M2"
MODEL = "worker:pro@high"


def plan() -> PlanDAG:
    """A and B fail, C passes, D waits on A. E sits in a later milestone."""
    return PlanDAG("1", "small", [
        MilestoneSpec(M1, "Targeted", tasks=[
            TaskSpec("A", "Task A"), TaskSpec("B", "Task B"), TaskSpec("C", "Task C"),
            TaskSpec("D", "Task D", depends_on=["A"]),
        ]),
        MilestoneSpec(M2, "Later", tasks=[TaskSpec("E", "Task E")]),
    ])


def mark_v1(store, run: str) -> None:
    # Production creation stamps the marker in M7. The samples select their version explicitly.
    with store._connect() as conn:
        conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                     (json.dumps(golden.V1), run))


def fail(store, run: str, failed=("A", "B"), passed=("C",), milestones=(M1,)) -> None:
    """Leave the run FAILED with the given task and milestone outcomes."""
    for task_id in failed:
        store.update_task(run, task_id, status=TaskStatus.FAILED)
    for task_id in passed:
        store.update_task(run, task_id, status=TaskStatus.PASSED)
    for milestone_id in milestones:
        store.update_milestone(run, milestone_id, TaskStatus.FAILED)
    store.update_run_status(run, RunStatus.FAILED, summary="failed")


class RetryStoreFixture(golden.RecoveryFixture):
    def create(self, run_id: str, marker: dict | None = golden.V1) -> str:
        run = self.store.create_run(self.repo.path, self.rfc, run_id=run_id)
        self.store.register_plan(run, plan())
        if marker is None:
            fx.legacy_sample(self.store, run)
        else:
            mark_v1(self.store, run)
        return run

    def status(self, run: str) -> dict[str, str]:
        rows = {t["id"]: t["status"] for t in self.store.get_tasks(run)}
        rows.update({m["id"]: m["status"] for m in self.store.get_milestones(run)})
        rows["run"] = self.store.get_run(run)["status"]
        return rows

    def payload(self, run: str) -> dict:
        return json.loads(self.events(run, "failure_retried")[-1]["payload_json"])


class TargetedRetryStoreTests(RetryStoreFixture):
    def setUp(self) -> None:
        super().setUp()
        self.run = self.create("multi")
        self.a, self.b = NodeKey(self.run, "task", "A"), NodeKey(self.run, "task", "B")
        self.milestone = NodeKey(self.run, "milestone", M1)

    def test_only_the_selected_task_starts_a_new_cycle(self):
        a, b = self.two_rejects(self.a), self.two_rejects(self.b)
        for task_id in ("A", "B"):
            self.log_task(task_id, "task_exec_error", f"{task_id} crashed in cycle zero")
        fail(self.store, self.run)
        self.assertEqual([self.store.get_task(self.run, t)["review_reject_count"] for t in "AB"], [2, 2])
        milestone_before = self.store.read_recovery(self.milestone).budget

        retried = self.store.retry_failed_run(self.run, retry_task_ids=["A"], retry_model=MODEL,
                                              idempotency_key="retry-a", resume_message="go")
        self.assertEqual((list(retried), retried.replayed), (["A"], False))
        self.assertEqual(self.status(self.run), {"A": "PENDING", "B": "FAILED", "C": "PASSED", "D": "PENDING",
                                                 "E": "PENDING", M1: "PENDING", M2: "PENDING", "run": "RUNNING"})
        self.assertEqual([self.store.get_task(self.run, t)["review_reject_count"] for t in "AB"], [0, 2])
        payload = self.payload(self.run)
        self.assertEqual({k: payload[k] for k in ("task_ids", "milestone_ids", "reopened_milestone_ids",
                                                  "retry_task_ids", "remaining_task_ids", "retry_model")},
                         {"task_ids": ["A"], "milestone_ids": [], "reopened_milestone_ids": [M1],
                          "retry_task_ids": ["A"], "remaining_task_ids": ["B"], "retry_model": MODEL})
        retry_a = RetryScope.from_event(self.events(self.run, "failure_retried")[-1])

        events = self.store.get_events(self.run, limit=-1)
        self.assertEqual([node_cycle(self.events(self.run), n) for n in (self.a, self.b, self.milestone)],
                         [retry_a.event_id, 0, 0])
        self.assertTrue(self.store.read_recovery(self.a).cycle_pending)
        self.assertEqual(self.store.read_recovery(self.b).state, b)
        self.assertEqual(self.store.read_recovery(self.milestone).budget, milestone_before)
        self.assertEqual(diagnosis.targeted_retry(events, M1), ("A",))
        self.assertEqual(diagnosis.task_overlay(events, "A", []).retry_model, MODEL)
        self.assertIsNone(diagnosis.task_overlay(events, "B", []).retry_model)
        self.assertIsNone(diagnosis.milestone_retry_model(events, M1))  # no specialist rides on a task retry
        # B still shows the evidence of its own failure, recorded before A's retry.
        facts = diagnosis.failure_facts(self.store, self.run)
        self.assertEqual([(t["task_id"], [e["message"] for e in t["exec_errors"]]) for t in facts["failed_tasks"]],
                         [("B", ["B crashed in cycle zero"])])

        # The recorded retry already revoked the prior cycle, even before the scheduler runs.
        self.assertEqual(self.store.read_recovery(self.a).budget.repairs_used, 0)
        self.assertEqual(self.store.read_recovery(self.a).budget.cycle, retry_a.event_id)
        with self.assertRaisesRegex(SchemaValidationError, "superseded"):
            self.register(a)
        self.assertEqual(self.store.get_repair_state(self.a), a)

        # The ledger of A opens only through the stored event; B cannot borrow it.
        with self.assertRaises(SchemaValidationError):
            self.commit(b, CycleOpening(retry_a, self.candidate(self.b, retry_a.event_id)), "open-B")
        opened = self.commit(a, CycleOpening(retry_a, self.candidate(self.a, retry_a.event_id)), "open-A")
        self.assertEqual((opened.valid_rejects, opened.repairs_used, opened.issues), (0, 0, a.issues))

        # A replay registers nothing and starts no second retry. A changed request under the key conflicts.
        before = self.events(self.run)
        replay = self.store.retry_failed_run(self.run, retry_task_ids=["A"], retry_model=MODEL,
                                             idempotency_key="retry-a")
        self.assertEqual((list(replay), replay.replayed), (["A"], True))
        for changed in (dict(retry_task_ids=["B"], retry_model=MODEL), dict(retry_task_ids=["A"]),
                        dict(retry_model=MODEL), dict(retry_task_ids=["A"], retry_model="worker:flash@low")):
            with self.subTest(changed=changed), self.assertRaises(DiagnosisError) as raised:
                self.store.retry_failed_run(self.run, idempotency_key="retry-a", **changed)
            self.assertEqual(raised.exception.code, "idempotency_key_conflict")
        self.assertEqual(self.events(self.run), before)

        # A passes. A later retry of B leaves A's cycle, ledger and evidence untouched.
        self.store.update_task(self.run, "A", status=TaskStatus.PASSED)
        passed_id = self.log_task("A", "task_passed", "A passed in its new cycle")
        fail(self.store, self.run, failed=("B",), passed=())
        self.store.retry_failed_run(self.run, retry_task_ids=["B"], idempotency_key="retry-b")
        retry_b = RetryScope.from_event(self.events(self.run, "failure_retried")[-1])
        events = self.store.get_events(self.run, limit=-1)
        self.assertEqual([node_cycle(self.events(self.run), n) for n in (self.a, self.b, self.milestone)],
                         [retry_a.event_id, retry_b.event_id, 0])
        self.assertEqual(self.store.read_recovery(self.a).state, opened)
        self.assertIn(passed_id, [e["id"] for e in diagnosis.node_events(events, "task", "A")])
        self.assertEqual(diagnosis.task_overlay(events, "A", []).retry_model, MODEL)
        self.assertIsNone(diagnosis.task_overlay(events, "B", []).retry_model)
        self.assertEqual((self.payload(self.run)["remaining_task_ids"], diagnosis.targeted_retry(events, M1)),
                         ([], ("B",)))
        self.assertEqual(self.store.read_recovery(self.milestone).budget.cycle, 0)
        self.assertEqual(self.status(self.run)["B"], "PENDING")

    def test_invalid_selection_is_rejected_as_a_whole(self):
        fail(self.store, self.run, failed=("A", "B", "D", "E"), milestones=(M1, M2))
        cases = [
            (dict(retry_task_ids=[]), "invalid_retry_task_ids"),
            (dict(retry_task_ids=["A", "A"]), "invalid_retry_task_ids"),
            (dict(retry_task_ids="A"), "invalid_retry_task_ids"),
            (dict(retry_task_ids=[" "]), "invalid_retry_task_ids"),
            (dict(retry_task_ids=["A", "Z"]), "unknown_task"),
            (dict(retry_task_ids=["A", "C"]), "task_not_failed"),
            (dict(retry_task_ids=["A", "E"]), "cross_milestone_retry"),
            (dict(retry_task_ids=["A", "D"]), "dependencies_unmet"),
            (dict(retry_task_ids=["A"], gate_timeout_sec=3600), "partial_retry_global_option"),
            (dict(retry_task_ids=["A"], scope_extension={"task_id": "B", "add_paths": ["x.py"]}),
             "scope_extension_outside_selection"),
        ]
        before = (self.events(self.run), self.status(self.run))
        for options, code in cases:
            with self.subTest(options=options):
                hook = Mock()
                with self.assertRaises(DiagnosisError) as raised:
                    self.store.retry_failed_run(self.run, before_retry=hook, **options)
                self.assertEqual(raised.exception.code, code)
                hook.assert_not_called()
                self.assertEqual((self.events(self.run), self.status(self.run)), before)

    def test_batch_retry_milestone_only_and_planner_failures_keep_their_semantics(self):
        # No selector: every failed target, as before. The legacy payload form retries them explicitly.
        fail(self.store, self.run)
        self.store.retry_failed_run(self.run, note="look again")
        payload = self.payload(self.run)
        self.assertEqual((payload["task_ids"], payload["milestone_ids"]), (["A", "B"], [M1]))
        self.assertNotIn("reopened_milestone_ids", payload)
        self.assertNotIn("retry_task_ids", payload)
        events = self.events(self.run)
        self.assertEqual([node_cycle(events, n) for n in (self.a, self.b, self.milestone)], [events[-1]["id"]] * 3)
        self.assertIsNone(diagnosis.targeted_retry(self.store.get_events(self.run, limit=-1), M1))

        # Milestone-only failure: no task can be selected, and a plain retry reaches the specialist.
        fail(self.store, self.run, failed=(), passed=("A", "B"))
        with self.assertRaises(DiagnosisError) as raised:
            self.store.retry_failed_run(self.run, retry_task_ids=["A"])
        self.assertEqual(raised.exception.code, "retry_task_ids_unsupported")
        self.store.retry_failed_run(self.run, retry_model=MODEL)
        self.assertEqual((self.payload(self.run)["task_ids"], self.payload(self.run)["milestone_ids"]), ([], [M1]))
        self.assertEqual(diagnosis.milestone_retry_model(self.store.get_events(self.run, limit=-1), M1), MODEL)

        # Planning failure: nothing to select.
        planner = self.store.create_run(self.repo.path, self.rfc, run_id="planner")
        mark_v1(self.store, planner)
        self.store.update_run_status(planner, RunStatus.FAILED)
        with self.assertRaises(DiagnosisError) as raised:
            self.store.retry_failed_run(planner, retry_task_ids=["A"])
        self.assertEqual(raised.exception.code, "retry_task_ids_unsupported")
        self.assertEqual(list(self.store.retry_failed_run(planner)), [])

    def test_an_approval_goes_on_with_what_was_chosen_for_the_retry(self):
        def approve(task_id=None):
            key = self.store.open_decision(self.run, "general", M1, task_id, None, reason="unfinished_write")
            self.store.resolve_decision(self.run, "approve", decision_id=key)
            self.assertIn("decision_id", self.payload(self.run))
            return self.store.get_events(self.run, limit=-1)

        def chosen(events):
            tasks = [diagnosis.task_overlay(events, t, []) for t in "ABC"]
            return [(t.retry_model, "Use pro" in t.retry_note) for t in tasks]
        fail(self.store, self.run, failed="ABC", passed=())
        self.store.retry_failed_run(self.run, retry_task_ids=["A", "B"], retry_model=MODEL, note="Use pro", resume_message="go")
        events = approve("A")
        self.assertEqual(diagnosis.targeted_retry(events, M1), ("A", "B"))
        self.assertTrue(diagnosis.parked_failures(events, {"C"}))
        self.assertEqual(chosen(events), [(MODEL, True), (MODEL, True), (None, False)])
        # To redo a node drops its writer, the others keep theirs.
        self.store.log_event(self.run, "failure_retried", payload=dict(
            decision_id="redo", separation_redo=True, task_ids=["A"], milestone_ids=[]))
        self.assertEqual(chosen(self.store.get_events(self.run, limit=-1)), [(None, False), (MODEL, True), (None, False)])

        fail(self.store, self.run, failed=(), passed="ABC")
        self.store.retry_failed_run(self.run, retry_model=MODEL, note="Use pro", resume_message="go")
        self.store.update_milestone(self.run, M1, TaskStatus.RUNNING)
        for writer in (None, "worker:flash@low"):  # one that the node was given since the retry goes first
            self.store.log_event(self.run, "node_model_updated", payload=dict(
                node_kind="milestone", target_id=M1, review_model="worker:flash@low", fix_model=writer))
            events = approve()
            self.assertEqual(diagnosis.milestone_retry_model(events, M1), None if writer else MODEL)
            self.assertIn("Use pro", diagnosis.milestone_retry_note(events, M1))

    def test_a_failed_run_never_keeps_a_running_milestone(self):
        for stored in (False, True):  # an earlier version left one behind after an unhandled error
            with self.subTest(stored=stored):
                run = self.create(f"left-{stored}")
                self.store.update_milestone(run, M1, TaskStatus.RUNNING)
                self.store.update_task(run, "A", status=TaskStatus.FAILED)
                if stored:
                    with self.store._connect() as conn:
                        conn.execute("UPDATE runs SET status='FAILED' WHERE id=?", (run,))
                    self.store = StateStore(self.store.db_path)
                else:
                    self.store.update_run_status(run, RunStatus.FAILED)
                self.assertEqual({k: self.status(run)[k] for k in (M1, M2)}, {M1: "FAILED", M2: "PENDING"})
                self.store.retry_failed_run(run, retry_task_ids=["A"])
                fail(self.store, run, failed=(), passed="ABCD", milestones=())
                self.store.update_milestone(run, M1, TaskStatus.RUNNING)
                self.store.update_run_status(run, RunStatus.FAILED)
                self.store.retry_failed_run(run, retry_model=MODEL)
                self.assertEqual(self.payload(run)["milestone_ids"], [M1])
                self.assertEqual(diagnosis.milestone_retry_model(self.store.get_events(run, limit=-1), M1), MODEL)

    def test_scheduler_admission_cannot_reopen_parked_or_passed_tasks(self):
        fail(self.store, self.run)
        self.store.retry_failed_run(self.run, retry_task_ids=["A"], resume_message="go")
        before = self.status(self.run)
        for tid in ("B", "C"):
            self.assertFalse(self.store.try_dispatch_task(self.run, tid, resume_existing=True))
        self.assertEqual(self.status(self.run), before)
        self.assertTrue(self.store.try_dispatch_task(self.run, "A"))
        self.assertFalse(self.store.try_dispatch_task(self.run, "A"))

    def test_v1_batch_replay_cannot_change_the_model(self):
        fail(self.store, self.run)
        args = {"idempotency_key": "batch", "retry_model": MODEL}
        self.store.retry_failed_run(self.run, **args)
        self.assertTrue(self.store.retry_failed_run(self.run, **args).replayed)
        for other in ("worker:other", None):
            changed = dict(args, retry_model=other)
            with self.assertRaises(DiagnosisError):
                self.store.retry_failed_run(self.run, **changed)
            with self.assertRaises(DiagnosisError):
                web_diagnosis.retry_replay(self.store, self.run, changed)

    def test_parked_failures_survive_diagnosis_and_automatic_retry(self):
        fail(self.store, self.run)
        self.store.retry_failed_run(self.run, retry_task_ids=["A"], resume_message="go")
        fail(self.store, self.run, failed=["B"], passed=["A", "C"])
        result = {"category": "transient", "diagnosis_id": "after-a", "recommended_action": {"kind": "retry"},
                  "failure_epoch": diagnosis.failure_epoch(self.events(self.run))}
        self.assertEqual(diagnosis.auto_apply_plan(self.store, self.run, result), (None, "parked_failures"))
        before = self.events(self.run)
        with self.assertRaises(DiagnosisError) as denied:
            self.store.retry_failed_run(self.run, source="auto_apply")
        self.assertEqual(denied.exception.code, "parked_failures")
        self.assertEqual(self.events(self.run), before)
        self.assertEqual(self.status(self.run)["B"], "FAILED")

    def test_legacy_contract_rejects_the_selector(self):
        legacy = self.create("legacy", marker=None)
        fail(self.store, legacy)
        with self.assertRaises(DiagnosisError) as raised:
            self.store.retry_failed_run(legacy, retry_task_ids=["A"])
        self.assertEqual(raised.exception.code, "retry_task_ids_unsupported")
        self.assertEqual(self.status(legacy)["A"], "FAILED")
        self.assertEqual(list(self.store.retry_failed_run(legacy)), ["A", "B"])  # batch semantics unchanged
        self.assertEqual(self.status(legacy)[M1], "PENDING")

    def test_auto_apply_never_reopens_a_held_node(self):
        self.two_rejects(self.a)
        fail(self.store, self.run)
        # Unresolved review duty: an automatic retry would reset the node's rejection and repair counts.
        self.assertEqual(diagnosis.auto_apply_plan(self.store, self.run, None), (None, "open_review"))

        stopped = self.create("stopped")
        fail(self.store, stopped)
        self.store.log_event(stopped, "repair_stopped", task_id="B", milestone_id=M1,
                             payload={"reason": "budget_exhausted"})
        self.assertEqual(diagnosis.auto_apply_plan(self.store, stopped, None), (None, "repair_stopped"))
        # The same stop before B's own explicit retry belongs to an earlier cycle.
        self.store.retry_failed_run(stopped, retry_task_ids=["B"])
        fail(self.store, stopped)
        self.assertEqual(diagnosis.auto_apply_plan(self.store, stopped, None), (None, "no_diagnosis"))

        legacy = self.create("legacy", marker=None)
        fail(self.store, legacy)
        self.store.log_event(legacy, "repair_stopped", task_id="B", milestone_id=M1, payload={})
        self.assertEqual(diagnosis.auto_apply_plan(self.store, legacy, None), (None, "no_diagnosis"))

    def test_web_retry_accepts_the_selector_and_rejects_a_conflicting_replay(self):
        from vibebaton.web_server import _BadRequest

        options = web_diagnosis.retry_options({"retry_task_ids": ["A"], "idempotency_key": "web-a"})
        self.assertEqual(options, {"retry_task_ids": ["A"], "idempotency_key": "web-a"})
        self.assertEqual(web_diagnosis.retry_options({}), {})
        for invalid in (None, [], {}, "A", 1, False):
            with self.assertRaises(_BadRequest):
                web_diagnosis.retry_options({"retry_task_ids": invalid})
        with self.assertRaises(_BadRequest):
            web_diagnosis.retry_options({"task_ids": ["A"]})
        fail(self.store, self.run)
        with self.assertRaises(_BadRequest):
            web_diagnosis.retry_failed_run(self.store, self.run, {"retry_task_ids": ["C"]})
        self.assertEqual(list(web_diagnosis.retry_failed_run(self.store, self.run, options)), ["A"])
        self.assertTrue(web_diagnosis.retry_replay(self.store, self.run, options)["replayed"])
        for changed in ({"retry_task_ids": ["B"]}, {}):
            with self.subTest(changed=changed), self.assertRaises(DiagnosisError):
                web_diagnosis.retry_replay(self.store, self.run, {"idempotency_key": "web-a", **changed})

    def log_task(self, task_id: str, kind: str, message: str) -> int:
        self.store.log_event(self.run, kind, task_id=task_id, milestone_id=M1, message=message)
        return self.events(self.run)[-1]["id"]


class TargetedSchedulingTests(poll.EngineHarness):
    """The scheduler follows the persisted selection across retries, approvals and restarts."""

    def setUp(self) -> None:
        super().setUp()
        self.plan = plan()
        self.run = self.store.create_run(self.repo, self.rfc_path)
        self.store.register_plan(self.run, self.plan)
        mark_v1(self.store, self.run)
        fail(self.store, self.run)
        self.calls: list[str] = []
        self.review = AsyncMock(return_value=True)
        self.executor = self.enterContext(patch.object(OrchestrationEngine, "_execute_task", autospec=True,
                                                       side_effect=self.execute))
        self.enterContext(patch.object(OrchestrationEngine, "_run_milestone_gate_and_review", self.review))
        self.write_config(poll_interval_sec=0.05)
        self.engine.config_loader.reload(force=True)
        self.waiting_once: set[str] = set()

    async def execute(self, engine, *, run_id: str, spec: TaskSpec, **_: object) -> bool:
        self.calls.append(spec.id)
        if spec.id in self.waiting_once:
            self.waiting_once.discard(spec.id)
            self.store.update_task(run_id, spec.id, status=TaskStatus.WAITING_HUMAN, last_error="needs a person")
            self.store.update_run_status(run_id, RunStatus.WAITING_HUMAN)
            return False
        self.store.update_task(run_id, spec.id, status=TaskStatus.PASSED)
        return True

    async def milestone(self, engine: OrchestrationEngine | None = None) -> bool:
        engine = engine or self.engine
        self.store.update_milestone(self.run, M1, TaskStatus.RUNNING)
        return await engine._execute_milestone(
            run_id=self.run, plan=self.plan, milestone=self.plan.milestones[0], milestone_branch="ms",
            dev_branch="dev", rfc_text="", overrides={}, catalog=[],
        )

    def status(self) -> dict[str, str]:
        rows = {t["id"]: t["status"] for t in self.store.get_tasks(self.run)}
        rows.update({m["id"]: m["status"] for m in self.store.get_milestones(self.run)})
        rows["run"] = self.store.get_run(self.run)["status"]
        return rows

    async def test_selected_task_runs_alone_and_the_milestone_stays_failed(self):
        self.store.retry_failed_run(self.run, retry_task_ids=["A"], retry_model=MODEL, resume_message="go")
        self.assertFalse(await self.milestone())
        self.assertEqual(self.calls, ["A"])  # B is not retried, C is not rerun, D downstream does not start
        self.review.assert_not_awaited()
        self.assertEqual(self.status(), {"A": "PASSED", "B": "FAILED", "C": "PASSED", "D": "PENDING",
                                         "E": "PENDING", M1: "FAILED", M2: "PENDING", "run": "FAILED"})
        self.assertIn("B", self.store.get_run(self.run)["summary"])
        incomplete = [e for e in self.store.get_events(self.run, limit=-1) if e["kind"] == "targeted_retry_incomplete"]
        self.assertEqual(json.loads(incomplete[-1]["payload_json"])["remaining_task_ids"], ["B"])

        # Retrying B resolves the last failure: normal scheduling resumes and the milestone is reviewed.
        self.store.retry_failed_run(self.run, retry_task_ids=["B"], resume_message="go")
        self.assertTrue(await self.milestone())
        self.assertEqual(sorted(self.calls[1:]), ["B", "D"])
        self.review.assert_awaited_once()

    async def test_approval_pause_and_restart_keep_the_persisted_selection(self):
        self.waiting_once.add("A")
        self.store.retry_failed_run(self.run, retry_task_ids=["A"], resume_message="go")
        self.assertFalse(await self.milestone())
        self.assertEqual((self.calls, self.status()["run"]), (["A"], "WAITING_HUMAN"))
        decision = self.store.list_open_decisions(self.run)[0]
        self.store.resolve_decision(self.run, "approve", decision_id=decision["decision_id"])
        self.assertEqual(self.status()["A"], "PENDING")

        self.store.pause_run(self.run)
        self.assertFalse(await self.milestone())
        self.assertEqual(self.calls, ["A"])  # nothing dispatched while paused
        self.store.resume_run(self.run)

        restarted = OrchestrationEngine(self.repo, self.engine.config_loader, self.store)
        self.assertFalse(await self.milestone(restarted))
        self.assertEqual(self.calls, ["A", "A"])  # the unselected failure never runs and never blocks A
        self.assertEqual((self.status()["B"], self.status()[M1], self.status()["run"]), ("FAILED", "FAILED", "FAILED"))
        self.assertEqual(len([e for e in self.store.get_events(self.run, limit=-1)
                              if e["kind"] == "failure_retried"]), 1)
        self.review.assert_not_awaited()

    async def test_review_approved_before_task_unwinds_is_rescheduled_once(self):
        from vibebaton import review_repair as rr

        self.store.retry_failed_run(self.run, retry_task_ids=["A"], resume_message="go")
        node = NodeKey(self.run, "task", "A")
        cycle = self.store.read_recovery(node).cycle

        async def approved_during_exit(engine, *, run_id, spec, **kwargs):
            self.calls.append(spec.id)
            self.assertEqual(spec.id, "A")
            if len(self.calls) == 1:
                candidate = rr.Candidate(node, cycle, "C", "a" * 40, "b" * 40, "c" * 40)
                review = rr.ReviewRequest("old", candidate, "task", (), ())
                self.store.commit_repair(node, rr.NodeState(node, cycle, 1, candidate,
                    pending=rr.Pending("review", review)), expected_revision=None, request_id=None, operation_id="open")
                decision = self.store.open_decision(run_id, "general", M1, "A", candidate.candidate_sha, reason="review_only")
                self.store.resolve_decision(run_id, "approve", decision_id=decision)
                self.assertEqual(self.status()["A"], "REVIEWING")
                return False
            self.assertEqual(len(self.calls), 2)
            state = self.store.get_repair_state(node)
            self.assertNotEqual(state.pending.request.review_id, "old")
            self.store.update_task(run_id, "A", status=TaskStatus.PASSED)
            return True

        self.executor.side_effect = approved_during_exit
        self.assertFalse(await self.milestone())
        self.assertEqual(self.calls, ["A", "A"])
        self.assertEqual(self.status()["B"], "FAILED")
        self.review.assert_not_awaited()

    async def test_selected_task_failing_again_fails_the_milestone_as_before(self):
        self.store.retry_failed_run(self.run, retry_task_ids=["A"], resume_message="go")

        async def fail_a(engine, *, run_id: str, spec: TaskSpec, **_: object) -> bool:
            self.calls.append(spec.id)
            self.store.update_task(run_id, spec.id, status=TaskStatus.FAILED)
            return False

        self.executor.side_effect = fail_a
        self.assertFalse(await self.milestone())
        self.assertEqual((self.calls, self.status()["A"], self.status()[M1]), (["A"], "FAILED", "FAILED"))
        self.assertFalse([e for e in self.store.get_events(self.run, limit=-1)
                          if e["kind"] == "targeted_retry_incomplete"])

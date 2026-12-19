"""M5-T04: six takeover entries and review-seat fallbacks on real temporary branches."""
import json
import subprocess
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from tests import test_repair_review as reviews, test_repair_scope as scope
from tests import test_repair_routing as routing_mod
from tests.test_repair_routing import BACKUP, EXPERT, WORKER
from vibebaton import gates, git_ops, review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.config import RoleConfig, build_model_catalog
from vibebaton.engine import task_review_duty
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec, TaskTier, VerdictKind

WRONG = "<main><h1>Wrong</h1></main>"
STALE = "<main><h1>Still wrong</h1></main>"
RIGHT = "<main><h1>Right</h1></main>"
MISSING_MAIN = "<p>missing main</p>"
TIMEOUT = 1800


async def run_gate_suite(commands, workdir, timeout_sec=TIMEOUT, on_command_start=None, **_):
    """Run the configured gate commands without the host's asyncio pipe restriction."""
    results = []
    for index, command in enumerate(commands, 1):
        if on_command_start is not None:
            on_command_start(index, len(commands), command)
        try:
            completed = subprocess.run(
                command, cwd=workdir, shell=True, capture_output=True, text=True,
                timeout=timeout_sec, encoding="utf-8", errors="replace",
            )
            exit_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        except subprocess.TimeoutExpired as exc:
            exit_code = 124
            stdout = exc.stdout or ""
            stderr = (exc.stderr or "") + "\nGate command timed out"
        results.append(gates.GateCommandResult(command, exit_code == 0, exit_code, stdout, stderr, 0.0))
        if exit_code != 0:
            break
    return gates.GateSuiteResult(bool(results) and all(result.passed for result in results), results)


class TakeoverTests(unittest.IsolatedAsyncioTestCase):
    """Use real refs, SQLite, gates and scripted provider replies."""

    def prepare(self, *, reviewer=None, limit=0, command=True, max_self_heal=0,
                overrides=None, size=None, review_model=None, escalate=False,
                task_kind="task"):
        case = scope.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp()
        self.case = case
        self.node = scope.NODE
        self.path = "web/index.html"
        case.root = case.repo
        for name in (*case.git, "check_path_whitelist"):
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        self.enterContext(patch("vibebaton.engine.run_gate_suite", run_gate_suite))
        self.git = case.git_command
        self.git("branch", "ms", case.start)
        case.rfc_path.write_text("## Verification & Acceptance Criteria\n1. Restore correct h1.\n")
        case.store.create_run(case.repo, case.rfc_path, run_id="run")
        gate = """python -c "from pathlib import Path; assert '<main>' in Path('web/index.html').read_text()" """
        self.task = TaskSpec(
            "T1", "Heading", domain="backend", reviewer_role=reviewer,
            verify_cmd=gate.strip() if command else "", max_review_rejects=limit,
            max_self_heal=max_self_heal, allowed_paths=[self.path],
        )
        if task_kind == "core":
            self.task.assignee_role = EXPERT.role
            self.task.tier = TaskTier.CRITICAL
        child = TaskSpec("child", "Dependent", depends_on=["T1"])
        plan = PlanDAG("1", "small", [MilestoneSpec("M1", "Title", tasks=[self.task, child])])
        case.store.register_plan("run", plan)
        with case.store._connect() as conn:
            conn.execute("UPDATE milestones SET branch_name='ms' WHERE id='M1'")
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", ('{"repair_contract":1}',))
        if size is not None or task_kind == "core":
            payload = {"lineup": {"size": size or "small"}}
            if task_kind == "core":
                slot = BACKUP.provider + ":" + BACKUP.spec
                payload["scenes"] = {"table": {"backend_core": {"review": [slot]}}}
            case.store.log_event("run", "guided_launch_selection", payload=payload)
        if review_model is not None:
            case.store.log_event("run", "node_model_updated", task_id="T1", payload=dict(
                node_kind="task", target_id="T1", review_model=review_model,
            ))
        if overrides:
            with case.store._connect() as conn:
                conn.execute("UPDATE runs SET model_overrides_json=? WHERE id='run'",
                             (json.dumps(overrides),))
        if escalate:
            case.store.escalate_task("run", "T1")
        case.store.freeze_merge_branches("run", "main", "dev")
        self.args = dict(
            run_id="run", plan=plan, milestone_id="M1", spec=self.task,
            milestone_branch="ms", overrides=dict(overrides or {}),
            catalog=build_model_catalog(case.engine.cfg, None),
        )
        case.cli.side_effect = self.respond
        self.calls = []
        self.replies = []

    def events(self, kind):
        return [json.loads(e["payload_json"]) for e in self.case.store.get_events("run", limit=-1)
                if e["kind"] == kind]

    def respond(self, *args, **kw):
        call = self.case.events("role_invoked")[-1]
        self.calls.append(call["purpose"])
        state = self.case.store.get_repair_state(self.node)
        file = Path(kw["workdir"]) / self.path
        reply = self.replies.pop(0)
        if callable(reply):
            return reply(file, state)
        if call["purpose"] == "task_execute":
            file.parent.mkdir(exist_ok=True)
            file.write_text(reply)
            return CLIResult("ok", 0, "done", "", 0, [])
        if call["purpose"] == "task_repair":
            file.write_text(reply)
            raw = dict(candidate_id=state.candidate.candidate_id, repairs=[
                dict(id=i.id, action="as_suggested", files=[self.path], reason="Fix title",
                     verification="Inspect h1") for i in state.unresolved])
        else:
            self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
            self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")
            raw = dict(reviews.initial_pass(), target_id="T1", candidate_id=state.candidate.candidate_id,
                       summary="Inspect title", verdict=reply)
            if reply == "invalid":
                raw = {}
            elif state.issues:
                related = "footer" not in file.read_text()
                result = "related" if related else "unrelated"
                raw.update(
                    delta_result=result,
                    issue_checks=[
                        dict(id=i.id, result="resolved" if reply == "PASS" else "open", refs=["F1"],
                             evidence="Correct h1" if reply == "PASS" else "Wrong h1")
                        for i in state.unresolved
                    ],
                    change_checks=[
                        dict(id=r.id, issue_ids=["B001"], result=result,
                             evidence="Changes h1" if related else "Unrelated footer")
                        for r in state.pending.request.evidence if r.kind == "change"
                    ],
                )
            elif reply != "PASS":
                raw.update(blocking_issues=[dict(
                    file=self.path, tier="blocking", category="content", line=1,
                    criterion="AC-1", message="Wrong title", suggested_fix="Restore h1",
                    verification="Inspect h1",
                )])
        return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

    async def execute(self, replies, success):
        self.replies = list(replies)
        actual = await self.case.engine._execute_task(**self.args)
        self.assertEqual(actual, success, self.case.store.get_task("run", "T1")["last_error"])
        self.assertFalse(self.replies)
        self.assertEqual(len(self.events("task_passed")), int(success))
        if success:
            self.assertEqual(self.git("rev-list", "--count", self.case.start + "..ms"), "1")
            self.assertEqual(self.git("show", "ms:" + self.path), RIGHT)
        else:
            self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
            self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")
        return self.case.store.get_repair_state(self.node)

    def assert_independent_review(self, state, seat, reason):
        self.assertIn(rr.ReviewSource.TAKEOVER, state.duty.sources)
        self.assertEqual(state.duty.takeover_reason, reason)
        calls = self.events("role_invoked")
        reviews = [c for c in calls if c["purpose"] == "task_review"]
        workers = [c for c in calls if c["purpose"] in ("task_execute", "task_repair")]
        self.assertTrue(reviews, calls)
        self.assertTrue(workers, calls)
        self.assertTrue(all(c["role"] == seat for c in reviews), reviews)
        self.assertEqual(len({c["call_id"] for c in calls}), len(calls), calls)
        self.assertEqual(len({c["artifact_key"] for c in calls}), len(calls), calls)
        for review in reviews:
            for worker in workers:
                self.assertNotEqual(review["call_id"], worker["call_id"])
                self.assertNotEqual(review["artifact_key"], worker["artifact_key"])
        receipts = self.events("gate_receipt")
        for accepted in state.reviews:
            request = accepted.review.request
            self.assertIsNotNone(accepted.gate_suite)
            self.assertEqual(accepted.gate_suite.candidate, request.candidate)
            self.assertTrue(accepted.gate_suite.passed)
            self.assertTrue(any(r.get("candidate") == asdict(request.candidate) and r["passed"]
                                for r in receipts), request.candidate)
        self.assertEqual(state.gate_suite.candidate, state.candidate)
        self.assertEqual(state.reviews[-1].review.request.candidate, state.candidate)
        self.assertTrue(self.events("merge_intent"))

    async def test_six_takeover_entries_gate_then_independent_review(self):
        def forbidden(file, state):
            (file.parent.parent / "outside.txt").write_text("forbidden")
            return CLIResult("ok", 0, "done", "", 0, [])

        def failed(file, state):
            return CLIResult("error", 1, "", "failed", 0, [])

        worker_override = {WORKER.role: WORKER.provider + ":" + WORKER.spec}
        cases = (
            ("second_minor", dict(
                reviewer="milestone_reviewer", limit=2, command=True, max_self_heal=0,
                overrides=worker_override,
            ), [WRONG, "MINOR_FIX", STALE, "MINOR_FIX", RIGHT, "PASS"],
             rr.TakeoverReason.SECOND_MINOR, "milestone_reviewer"),
            ("major", dict(
                reviewer="milestone_reviewer", limit=1, command=True, max_self_heal=0,
                review_model=f"{WORKER.provider}:{WORKER.spec}",
            ), [WRONG, "MAJOR_REWORK", RIGHT, "PASS"],
             rr.TakeoverReason.MAJOR, "milestone_reviewer"),
            ("gate", dict(
                reviewer=None, limit=0, command=True, max_self_heal=0, overrides=worker_override,
            ), [MISSING_MAIN, RIGHT, "PASS"],
             rr.TakeoverReason.GATE, "milestone_reviewer"),
            ("execution", dict(
                reviewer=None, limit=0, command=True, max_self_heal=0, overrides=worker_override,
            ), [failed, RIGHT, "PASS"],
             rr.TakeoverReason.EXECUTION, "milestone_reviewer"),
            ("path", dict(
                reviewer=None, limit=0, command=True, max_self_heal=0, overrides=worker_override,
            ), [forbidden, RIGHT, "PASS"],
             rr.TakeoverReason.PATH, "milestone_reviewer"),
            ("manual", dict(
                reviewer=None, limit=0, command=True, max_self_heal=0, size="small",
                escalate=True, review_model=f"{EXPERT.provider}:{EXPERT.spec}",
            ), [RIGHT, "PASS"],
             rr.TakeoverReason.MANUAL, "micro_orchestrator"),
        )
        for name, options, replies, reason, seat in cases:
            with self.subTest(name=name):
                self.prepare(**options)
                if name == "manual":
                    self.case.engine.cfg.roles["micro_orchestrator"] = RoleConfig(
                        "micro_orchestrator", BACKUP.provider, BACKUP.spec,
                    )
                state = await self.execute(replies, True)
                self.assert_independent_review(state, seat, reason)
                if name == "second_minor":
                    self.assertEqual(state.repairs_used, 2)
                    self.assertEqual([r.review.verdict for r in state.reviews],
                                     [VerdictKind.MINOR_FIX, VerdictKind.MINOR_FIX, VerdictKind.PASS])
                    self.assertEqual(len(self.events("task_review_rejected")), 2)
                    self.assertEqual(self.calls, [
                        "task_execute", "task_review", "task_repair",
                        "task_review", "task_repair", "task_review",
                    ])
                    repairs = [c for c in self.events("role_invoked") if c["purpose"] == "task_repair"]
                    self.assertEqual([c["role"] for c in repairs], ["bulk_worker", "critical_executor"])
                    results = [r for r in self.events("repair_routing") if r.get("phase") == "result"]
                    self.assertEqual([r["reason"] for r in results], ["minor_fix", "repeated_rejection"])
                    self.assertTrue(results[-1]["role_takeover"])
                elif name == "major":
                    self.assertEqual(state.repairs_used, 1)
                    self.assertEqual([r.review.verdict for r in state.reviews],
                                     [VerdictKind.MAJOR_REWORK, VerdictKind.PASS])
                    repairs = [c for c in self.events("role_invoked") if c["purpose"] == "task_repair"]
                    self.assertEqual([(c["role"], c["model"]) for c in repairs],
                                     [("critical_executor", EXPERT.spec)])
                    self.assertEqual(state.duty.manual_model, f"{WORKER.provider}:{WORKER.spec}")
                    review_calls = [c for c in self.events("role_invoked")
                                    if c["purpose"] == "task_review"]
                    self.assertTrue(all((c["provider"], c["model"]) == (WORKER.provider, WORKER.spec)
                                        for c in review_calls))
                elif name == "gate":
                    self.assertEqual([g["passed"] for g in self.events("gate_receipt")], [False, True])
                elif name == "path":
                    self.assertNotIn("outside.txt", self.git("ls-tree", "-r", "--name-only", "ms"))
                elif name == "manual":
                    calls = self.events("role_invoked")
                    worker, reviewer = calls
                    self.assertEqual((worker["purpose"], reviewer["purpose"]),
                                     ("task_execute", "task_review"))
                    self.assertEqual((worker["provider"], worker["model"]),
                                     (EXPERT.provider, EXPERT.spec))
                    self.assertEqual((reviewer["provider"], reviewer["model"]),
                                     (EXPERT.provider, EXPERT.spec))
                    self.assertNotEqual(worker["call_id"], reviewer["call_id"])
                    self.assertNotEqual(worker["artifact_key"], reviewer["artifact_key"])
                    self.assertEqual(state.duty.sources, (rr.ReviewSource.TAKEOVER,))
                    self.assertFalse(self.events("task_step_up"))
                    self.assertFalse(any(r.get("capability_upgrade") for r in self.events("repair_routing")))
                self.assertEqual(self.case.store.get_task("run", "T1")["current_role"],
                                 "critical_executor")

    async def test_same_base_model_missing_fix_keeps_issue_open(self):
        review_model = f"{EXPERT.provider}:{EXPERT.spec}"
        self.prepare(reviewer=None, limit=0, command=True, max_self_heal=0,
                     review_model=review_model, escalate=True)
        state = await self.execute([WRONG, "MINOR_FIX"], False)
        calls = self.events("role_invoked")
        self.assertEqual([c["purpose"] for c in calls], ["task_execute", "task_review"])
        worker, reviewer = calls
        self.assertEqual((worker["provider"], worker["model"]),
                         (EXPERT.provider, EXPERT.spec))
        self.assertEqual((reviewer["provider"], reviewer["model"]),
                         (EXPERT.provider, EXPERT.spec))
        self.assertNotEqual(worker["call_id"], reviewer["call_id"])
        self.assertNotEqual(worker["artifact_key"], reviewer["artifact_key"])
        self.assertEqual(reviewer["role"], "milestone_reviewer")
        self.assertEqual(state.duty.takeover_reason, rr.TakeoverReason.MANUAL)
        self.assertFalse(self.events("task_step_up"))
        self.assertFalse(any(r.get("capability_upgrade") for r in self.events("repair_routing")))
        self.assertEqual(self.case.store.get_task("run", "T1")["escalated"], 1)
        accepted = state.reviews[-1]
        self.assertEqual(accepted.gate_suite.candidate, accepted.review.request.candidate)
        self.assertTrue(accepted.gate_suite.passed)
        self.assertEqual(state.reviews[-1].effective_verdict, VerdictKind.MINOR_FIX)
        self.assertEqual([issue.id for issue in state.unresolved], ["B001"])
        self.assertIsNone(state.merge_intent)
        self.assertEqual(self.events("repair_stopped")[-1]["reason"], "budget_exhausted")
        self.assertFalse(self.events("task_passed"))
        self.assertEqual(self.git("rev-parse", "ms"), self.case.start)

    async def test_missing_or_failed_reviewer_waits_without_unlocking(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                self.prepare(reviewer=None, limit=0, command=True, max_self_heal=0, escalate=True)
                replies = [RIGHT]
                if missing:
                    del self.case.engine.cfg.roles["milestone_reviewer"]
                    expected_calls = ["task_execute"]
                else:
                    replies.append(lambda file, state: CLIResult("error", 1, "", "review failed", 0, []))
                    expected_calls = ["task_execute", "task_review"]
                state = await self.execute(replies, False)
                self.assertEqual(self.calls, expected_calls)
                self.assertEqual(state.pending.kind, "review_wait")
                self.assertEqual(state.pending.request.candidate, state.candidate)
                self.assertEqual(state.gate_suite.candidate, state.candidate)
                self.assertTrue(state.gate_suite.passed)
                self.assertFalse(state.reviews)
                self.assertIsNone(state.merge_intent)
                self.assertEqual(state.duty.takeover_reason, rr.TakeoverReason.MANUAL)
                decision, = self.case.store.list_open_decisions("run")
                self.assertEqual((decision["decision_kind"], decision["task_id"]),
                                 ("general", "T1"))
                self.assertEqual(decision["decision_id"], state.pending.decision_id)
                self.assertEqual(state.approval.purpose, rr.ApprovalPurpose.REVIEW_RETRY)
                self.assertEqual(self.case.store.get_task("run", "T1")["status"], "WAITING_HUMAN")
                self.assertEqual(self.case.store.get_task("run", "child")["attempts"], 0)
                self.assertFalse(self.events("task_passed"))
                self.assertFalse(self.events("merge_intent"))
                self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
                self.assertEqual([g["passed"] for g in self.events("gate_receipt")], [True])

    async def test_small_project_and_lean_add_no_review_until_obligation(self):
        cases = (
            ("lean", dict(reviewer=None, command=True, max_self_heal=0)),
            ("small_scene_core", dict(reviewer=None, command=True, max_self_heal=0,
                                      size="small", task_kind="core")),
        )
        for name, options in cases:
            with self.subTest(name=name):
                self.prepare(**options)
                state = await self.execute([RIGHT], True)
                self.assertIsNone(state)
                self.assertEqual(self.calls, ["task_execute"])
                self.assertEqual(len(self.events("role_invoked")), 1)
                self.assertFalse(self.events("task_review_passed"))
                self.assertFalse(self.events("repair_started"))
                self.assertFalse(self.events("merge_intent"))
                self.assertEqual([g["passed"] for g in self.events("gate_receipt")], [True])
                self.assertEqual(self.case.store.get_task("run", "T1")["status"], "PASSED")
                self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")

    def test_review_seat_fallback_order(self):
        duty = rr.ReviewDuty(takeover_reason=rr.TakeoverReason.MANUAL)
        self.assertEqual(duty.reviewer({"milestone_reviewer": object()}),
                         "milestone_reviewer")
        self.assertEqual(duty.reviewer({"micro_orchestrator": object(), "milestone_reviewer": object()}),
                         "micro_orchestrator")
        self.assertIsNone(duty.reviewer({}))
        planned = task_review_duty(
            TaskSpec("T", "Core", reviewer_role="planned"),
            manual_model="provider:manual", takeover=rr.TakeoverReason.MANUAL,
        )
        self.assertEqual(planned.reviewer({"planned": object(), "milestone_reviewer": object()}),
                         "planned")
        self.assertIsNone(planned.reviewer({"micro_orchestrator": object(), "milestone_reviewer": object()}))
        self.assertEqual(planned.manual_model, "provider:manual")
        self.assertIn(rr.ReviewSource.TAKEOVER, planned.sources)
        self.assertEqual(rr.ReviewDuty().reviewer({"milestone_reviewer": object()}), None)

    def test_same_model_role_or_channel_change_is_not_capability_upgrade(self):
        same_role = rr.RepairTarget("critical_executor", WORKER.provider, WORKER.model,
                                    WORKER.effort, WORKER.speed)
        same_channel = replace(same_role, provider=BACKUP.provider)
        for expert, expected_target in ((same_role, same_role), (same_channel, same_channel)):
            with self.subTest(expert=expert):
                route = routing_mod.routing(
                    rr.RepairSeat(WORKER, "default"),
                    rr.RepairSeat(expert, "default", "expert"),
                )
                if expert.provider != WORKER.provider:
                    base = routing_mod.entry(WORKER)
                    mixed = {
                        **base,
                        "providers": [WORKER.provider, expert.provider],
                        "provider_listed": [WORKER.provider, expert.provider],
                        "provider_efforts": {**base["provider_efforts"],
                                             expert.provider: ["medium", "high", "max"]},
                        "effort_sources": {**base["effort_sources"],
                                           expert.provider: "cli_models"},
                        "provider_speeds": {**base["provider_speeds"],
                                            expert.provider: ["fast"]},
                    }
                    route = replace(route, catalog=(mixed, *route.catalog))
                route = replace(route, confirmed=rr.preview_repair(route))
                state = routing_mod.reviewed(
                    routing_mod.initial(), verdict=VerdictKind.MAJOR_REWORK, new=1,
                )
                decision = rr.choose_repair(state, route)
                self.assertEqual(decision.action, "dispatch")
                self.assertEqual(decision.reason, "major_rework")
                self.assertEqual(decision.option, rr.RepairOption(expected_target, role_takeover=True))
                self.assertTrue(decision.option.role_takeover)
                self.assertFalse(decision.option.capability_upgrade)


if __name__ == "__main__":
    unittest.main()

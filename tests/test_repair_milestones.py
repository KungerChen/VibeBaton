"""Offline Phase 31 M1 replay with real milestone integration refs and duplicate commands."""
import atexit
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from tests import test_repair_scope as scope, test_repair_review as reviews
from vibebaton import git_ops, review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.schemas import MilestoneSpec, PlanDAG, SchemaValidationError, TaskSpec, TaskStatus


def exit_during_validation(repo, config, database, checkout, raw, stop):
    """Run a real gate in a child that cannot execute Python cleanup after the committed event."""
    import asyncio
    import os

    from vibebaton.config import HotReloadConfig
    from vibebaton.db import StateStore
    from vibebaton.engine import OrchestrationEngine

    store = StateStore(Path(database))
    engine = OrchestrationEngine(Path(repo), HotReloadConfig(Path(config)), store)
    data = json.loads(raw)
    candidate = rr.Candidate(**{**data, "node": rr.NodeKey(**data["node"])})
    record = store.log_event

    def crash(run, kind, *args, **kwargs):
        record(run, kind, *args, **kwargs)
        if kind == stop:
            os._exit(73)

    with patch.object(store, "log_event", side_effect=crash):
        asyncio.run(engine.validate_candidate(candidate, Path(checkout)))


_MILESTONE_TEMPLATE_LOCK = threading.Lock()
_MILESTONE_TEMPLATE_DIRS: list[tempfile.TemporaryDirectory[str]] = []
_MILESTONE_TEMPLATES: dict[str, tuple] = {}


def _get_milestone_template(initial: str):
    with _MILESTONE_TEMPLATE_LOCK:
        cached = _MILESTONE_TEMPLATES.get(initial)
        if cached is not None and cached[0].exists():
            return cached
        tmp = tempfile.TemporaryDirectory(prefix="baton-ms-tpl-")
        atexit.register(tmp.cleanup)
        _MILESTONE_TEMPLATE_DIRS.append(tmp)
        repo = Path(tmp.name) / "repo"
        tpl_repo, start = scope._get_scoped_template_repo()
        shutil.copytree(tpl_repo, repo)

        def run_git(*args: str) -> str:
            return subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", *args],
                cwd=repo, check=True, capture_output=True, encoding="utf8",
            ).stdout.rstrip("\n")

        run_git("branch", "dev", start)
        (repo / scope.FILE).write_text(initial + " preset\n")
        run_git("commit", "-qam", "delivery")
        run_git("branch", "ms", start)
        child = rr.NodeKey("run", "task", "T1")
        candidate = rr.Candidate(child, 0, "delivery", start, run_git("rev-parse", "HEAD"),
                                 run_git("write-tree"))
        source = "sampletask"
        checkout = Path(tmp.name) / "child"
        run_git("worktree", "add", "-q", "-b", source, str(checkout), "HEAD")
        intent = git_ops.prepare_merge_intent(checkout, candidate, rr.MergePath.TASK, source, "ms")
        facts = rr.ProgressFacts(candidate, (), None, (), ())
        proof = git_ops.merge_branch_into(checkout, source, "ms", "delivery", Path(tmp.name) / "trees",
                                          intent=intent, source_sha=candidate.candidate_sha)
        run_git("worktree", "remove", "--force", str(checkout))
        entry = (repo, start, candidate, intent, facts, proof)
        _MILESTONE_TEMPLATES[initial] = entry
        return entry


class MilestoneLoopTests(unittest.IsolatedAsyncioTestCase):
    def prepare(self, initial="broken", *, extra=()):
        case = self.case = scope.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp(create_candidate_worktree=False, init_git=False)
        case.root = case.repo
        tpl_repo, start, candidate, intent, facts, proof = _get_milestone_template(initial)
        shutil.copytree(tpl_repo, case.repo, dirs_exist_ok=True)
        case.start = start
        for name in case.git:
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        self.git = case.git_command
        case.rfc_path.write_text("## Verification & Acceptance Criteria\n1. Check cross review.\n2. Keep preset.\n")
        self.store = case.store
        self.store.create_run(case.repo, case.rfc_path, run_id="run")
        command = f"""python -c "assert 'bad' not in open('{scope.FILE}').read()" """
        task = TaskSpec("T1", "Review", reviewer_role=None, allowed_paths=["ui/**"])
        self.spec = MilestoneSpec("M1", "Cross review", tasks=[task, *extra], gate_commands=[command.strip()] * 2)
        self.store.register_plan("run", PlanDAG("1", "small", [self.spec]))
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", ('{"repair_contract":1}',))
            conn.execute("UPDATE milestones SET branch_name='ms' WHERE id='M1'")
        self.store.freeze_merge_branches("run", "trunk", "dev")
        child = candidate.node
        ready = self.store.record_merge_intent(rr.NodeState(child, 0, 1, candidate), facts, intent)
        self.store.complete_task("run", "M1", "T1", actor="worker", message="delivery", duration_sec=0,
                                 self_heals=0, rejects=0, escalated=False, summary="", verified_state=ready,
                                 commit_sha=proof.result_sha, merge_base_sha=case.start, facts=facts)
        self.node = rr.NodeKey("run", "milestone", "M1")
        case.cli.side_effect = self.respond
        self.calls = []
        self.violation = False
        self.writes = ["fixed preset", "fixed default"]

    def respond(self, *args, **kw):
        state = self.store.get_repair_state(self.node)
        call = self.case.events("role_invoked")[-1]
        self.assertEqual(self.git("rev-parse", "dev"), self.case.start)
        path = Path(kw["workdir"]) / scope.FILE
        if call["role"] == "critical_executor":
            self.calls.append(call["model"].split("@")[-1])
            path.write_text(self.writes.pop(0) + "\n")
            if self.violation:
                (path.parent / "outside.py").write_text("extra")
            raw = dict(candidate_id=state.candidate.candidate_id, repairs=[
                dict(id=i.id, action="as_suggested", files=[scope.FILE], reason="Restore setting",
                     verification="Check setting") for i in state.unresolved])
        else:
            self.calls.append("review")
            self.assertEqual(self.git("rev-parse", "ms"), state.candidate.candidate_sha)
            request = state.pending.request
            n = len(state.issues)
            raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id)
            if not n and any(r.id == "H2" for r in request.evidence):
                raw.update(delta_result="related")
            if n:
                raw.update(delta_result="related", issue_checks=[
                    dict(id=i, result="resolved", refs=["F1"], evidence="Restored setting")
                    for i in request.required_issue_ids], change_checks=[
                    dict(id=r.id, issue_ids=[request.required_issue_ids[-1]], result="related", evidence="Setting")
                    for r in request.evidence if r.kind == "change"])
            if n < 2:
                raw.update(verdict="MINOR_FIX", blocking_issues=[dict(
                    file=scope.FILE, tier="blocking", category="bug", line=1, criterion=f"AC-{n+1}",
                    message=("Missing cross review", "Wrong preset")[n], suggested_fix="Restore setting",
                    verification="Check setting")])
        return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

    async def execute(self):
        return await self.case.engine._run_milestone_gate_and_review(
            run_id="run", milestone=self.spec, milestone_branch="ms", dev_branch="dev",
            rfc_text=self.case.rfc_path.read_text(), overrides={})

    def test_missing_child_delivery_cannot_be_inferred_from_status(self):
        self.prepare()
        with self.store._connect() as conn:
            conn.execute("DELETE FROM events WHERE kind='task_merge_prepared'")
            with self.assertRaises(SchemaValidationError):
                self.store._require_completed_tasks(conn, "run", "M1")

    async def test_milestone_only_handoff_verifies_old_issues_on_the_manual_sha(self):
        from vibebaton.schemas import RunStatus

        self.prepare()
        self.case.engine.cfg.policies.max_review_rejects = 0
        self.assertFalse(await self.execute())
        old = self.store.get_repair_state(self.node)
        self.assertEqual([i.id for i in old.unresolved], ["B001"])
        self.store.update_run_status("run", RunStatus.FAILED)
        self.git("switch", "-q", "ms")
        (self.case.repo / scope.FILE).write_text("fixed by owner\n")
        self.git("commit", "-qam", "manual")
        head = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "-")
        self.store.return_handoff_run("run", milestone_id="M1", branch_name="ms",
                                     baseline_sha=old.candidate.candidate_sha, handoff_sha=head,
                                     changed_files=[scope.FILE], resume_message="go")
        ev = self.store.get_events("run", limit=-1)
        returned = next(e for e in ev if e["kind"] == "manual_handoff_returned")
        cycle = next(e["id"] for e in ev if e["kind"] == "failure_retried")

        def review(*args, **kw):
            state = self.store.get_repair_state(self.node)
            self.assertEqual((state.candidate.candidate_sha, state.cycle), (head, cycle))
            self.calls.append("manual review")
            req = state.pending.request
            self.assertEqual(req.required_issue_ids, ("milestone/M1/B001",))
            raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id,
                       delta_result="related",
                       issue_checks=[dict(id="milestone/M1/B001", result="resolved", refs=["F1"], evidence="Manual fix present")],
                       change_checks=[dict(id=r.id, issue_ids=["milestone/M1/B001"], result="related", evidence="Manual change")
                                      for r in req.evidence if r.kind == "change"],
                       handoff_checks=[dict(id=f"handoff/{returned['id']}/T1", result="resolved",
                                            refs=["F1", "G1"], evidence="Rechecked child delivery")])
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        self.case.cli.side_effect = review
        self.assertTrue(await self.execute(), [e["message"] for e in self.store.get_events("run")
                                               if e["kind"] == "milestone_blocked"])
        self.assertEqual(self.calls, ["review", "manual review"])
        done = self.store.get_repair_state(self.node)
        self.assertFalse(done.unresolved)
        self.assertEqual(done.reviews[:-1], old.reviews)
        self.assertEqual(self.git("rev-parse", "ms"), head)
        self.assertEqual(self.git("rev-parse", "ms^{tree}"), self.git("rev-parse", "dev^{tree}"))

    async def test_handoff_checked_for_both_failed_and_previously_passed_task(self):
        from vibebaton.config import build_model_catalog
        from vibebaton.schemas import RunStatus

        task = TaskSpec("A", "Repair A", reviewer_role=None, allowed_paths=["src/a.py"],
                        verify_cmd="git diff --check", acceptance_criteria=["Confirm A on the handoff"])
        self.prepare(extra=[task])
        self.store.update_task("run", "A", status=TaskStatus.FAILED)
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        self.store.update_run_status("run", RunStatus.FAILED)
        base = self.git("rev-parse", "ms")
        self.git("switch", "-q", "ms")
        (self.case.repo / "src").mkdir()
        (self.case.repo / "src/a.py").write_text("edited = True\n")
        (self.case.repo / scope.FILE).write_text("former delivery affected\n")
        self.git("add", "src", "ui")
        self.git("commit", "-qm", "handoff")
        head = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "-")
        self.store.return_handoff_run("run", milestone_id="M1", branch_name="ms", baseline_sha=base,
                                      handoff_sha=head, changed_files=["src/a.py", scope.FILE], resume_message="go")
        event = next(e for e in self.store.get_events("run", limit=-1) if e["kind"] == "manual_handoff_returned")
        ids = [f"handoff/{event['id']}/{tid}" for tid in ("A", "T1")]

        def review(*args, **kwargs):
            state = self.store.get_repair_state(self.node)
            self.calls.append("review")
            self.assertIn(head, kwargs["prompt"])
            for key in ids:
                self.assertIn(key, kwargs["prompt"])
            raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id)
            # An unqualified PASS must produce a correction, never a milestone completion.
            if len(self.calls) > 1:
                raw["handoff_checks"] = [dict(id=k, result="resolved", refs=["H1", "G1"],
                                                evidence="Checked both changed paths against their criteria") for k in ids]
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        self.case.cli.side_effect = review
        ok = await self.case.engine._execute_milestone(
            run_id="run", plan=PlanDAG("1", "small", [self.spec]), milestone=self.spec, milestone_branch="ms",
            dev_branch="dev", rfc_text=self.case.rfc_path.read_text(), overrides={},
            catalog=build_model_catalog(self.case.engine.cfg, None))
        self.assertTrue(ok, [e["message"] for e in self.store.get_events("run") if e["kind"] == "milestone_blocked"])
        self.assertEqual(self.calls, ["review", "review"])
        self.assertEqual(self.git("rev-parse", "ms"), head)
        self.assertEqual(len(self.case.events("milestone_passed")), 1)
        accepted = self.store.get_repair_state(self.node).reviews[-1].review
        self.assertCountEqual([c.id for c in accepted.handoff_checks], ids)
        self.assertEqual([e["purpose"] for e in self.case.events("role_invoked")], ["milestone_review"] * 2)

    async def test_restart_both_merges_without_rewriting_or_rechecking_successful_calls(self):
        class Interrupted(BaseException):
            pass

        self.prepare()
        with patch.object(self.store, "finish_internal_merge", side_effect=Interrupted()):
            with self.assertRaises(Interrupted):
                await self.execute()
        current = self.store.get_repair_state(self.node)
        self.assertEqual(current.merge_intent.path, rr.MergePath.INTERNAL)
        self.assertEqual(self.calls, ["review", "medium"])
        self.assertFalse(self.case.events("milestone_fix_applied"))
        first = self.git("rev-parse", "ms")
        with patch.object(self.store, "complete_milestone", side_effect=Interrupted()):
            with self.assertRaises(Interrupted):
                await self.execute()
        final = self.git("rev-parse", "dev")
        self.assertEqual(self.store.get_repair_state(self.node).merge_intent.path, rr.MergePath.DELIVERY)
        self.assertEqual(self.calls, ["review", "medium", "review", "high", "review"])
        self.assertTrue(await self.execute())
        self.assertEqual(self.git("rev-parse", "dev"), final)
        self.assertEqual(self.calls, ["review", "medium", "review", "high", "review"])
        self.assertEqual(len(self.case.events("gate_receipt")), 6)
        self.assertEqual(len(self.case.events("milestone_passed")), 1)
        self.assertEqual([e["commit_sha"] for e in self.case.events("milestone_fix_applied")],
                         [first, self.git("rev-parse", "ms")])

    async def test_uncertain_milestone_checkout_retains_unsealed_writes(self):
        class Interrupted(BaseException):
            pass

        self.prepare()
        writes = []

        def write_then_die(*args, **kwargs):
            path = Path(kwargs["workdir"]) / "draft.txt"
            path.write_text("not sealed", encoding="utf8")
            writes.append(path)
            raise Interrupted()

        original = self.respond

        def dispatch(*args, **kwargs):
            if self.calls:
                return write_then_die(*args, **kwargs)
            return original(*args, **kwargs)

        self.case.cli.side_effect = dispatch
        with self.assertRaises(Interrupted):
            await self.execute()
        self.assertEqual(writes[0].read_text(encoding="utf8"), "not sealed")
        self.assertFalse(await self.execute())
        self.assertEqual(writes[0].read_text(encoding="utf8"), "not sealed")
        self.assertEqual(len(writes), 1)

    async def test_two_distinct_defects(self):
        self.prepare()
        passed = await self.execute()
        self.assertTrue(passed, (self.calls, [e["message"] for e in self.store.get_events("run")
                                             if e["kind"] == "milestone_blocked"]))
        self.assertEqual(len(self.case.events("milestone_rejected")), 2)
        self.assertEqual(self.calls, ["review", "medium", "review", "high", "review"])
        state = self.store.get_repair_state(self.node)
        self.assertEqual(state.repairs_used, 2)
        self.assertFalse(state.unresolved)
        self.assertEqual(self.git("show", "dev:" + scope.FILE).strip(), "fixed default")
        receipts = self.case.events("gate_receipt")
        self.assertEqual([g["candidate"]["candidate_sha"] for g in receipts],
                         [a.review.request.candidate.candidate_sha for a in state.reviews for _ in range(2)])
        self.assertEqual(len({g["gate_suite_id"] for g in receipts}), 3)
        self.assertEqual([item["commit_sha"] for item in self.case.events("milestone_fix_applied")],
                         [r.output_candidate.candidate_sha for r in state.rounds])
        self.assertEqual(self.git("rev-parse", "dev^{tree}"), self.git("rev-parse", "ms^{tree}"))
        self.assertEqual(len(self.case.events("milestone_fix_applied")), 2)
        for item, repair in zip(self.case.events("milestone_fix_applied"), state.rounds):
            self.assertNotEqual(item["source_candidate"]["candidate_id"], item["candidate_id"])
            self.assertEqual(item["integrated_candidate"], asdict(repair.output_candidate))
        self.assertEqual(len(self.case.events("milestone_passed")), 1)

    async def test_shared_budget_and_scoped_heal(self):
        for ordinary in (True, False):
            with self.subTest(ordinary=ordinary):
                self.prepare("bad" if ordinary else "broken")
                self.writes = ["broken preset" if ordinary else "bad preset", "fixed preset"]
                self.assertFalse(await self.execute())
                state = self.store.get_repair_state(self.node)
                self.assertEqual((state.repairs_used, state.valid_rejects), (2, 2))
                self.assertEqual(len(self.case.events("milestone_fix_round")), 2)
                self.assertEqual(len(self.case.events("milestone_fix_applied")), 2)
                self.assertEqual(self.git("rev-parse", "dev"), self.case.start)
                self.assertFalse(self.case.events("milestone_passed"))
                self.assertEqual(state.rounds[-1].allowed_files, (scope.FILE,))
                if ordinary:
                    self.assertEqual(self.calls, ["medium", "review", "medium", "review"])
                    self.assertEqual(state.rounds[0].issue_ids, ())
                else:
                    self.assertEqual(self.calls, ["review", "medium", "medium", "review"])
                    self.assertEqual(len(state.rounds), 1)
                    self.assertEqual(len(state.rounds[0].attempts), 2)

    async def test_handoff_cannot_reopen_two_charged_rounds(self):
        from vibebaton.schemas import RunStatus

        self.prepare("bad")
        self.case.engine.cfg.policies.max_review_rejects = 4
        self.writes = ["bad one", "bad two", "third"]
        self.assertFalse(await self.execute())
        self.assertEqual(self.writes, ["third"])
        self.store.update_run_status("run", RunStatus.FAILED)
        baseline = self.git("rev-parse", "ms")
        self.git("switch", "-q", "ms")
        (self.case.repo / scope.FILE).write_text("bad manual\n")
        self.git("commit", "-qam", "manual")
        head = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "-")
        self.store.return_handoff_run("run", milestone_id="M1", branch_name="ms",
                                      baseline_sha=baseline, handoff_sha=head, changed_files=[scope.FILE],
                                      resume_message="go")
        self.assertFalse(await self.execute())
        stop = self.case.events("repair_stopped")[-1]
        self.assertGreater(stop["cycle"], 0)
        self.assertEqual(stop["repairs_used"], 0)
        self.assertTrue(stop["evidence_event_ids"])
        self.assertEqual(stop["attempt_ids"], [e["call_id"] for e in self.case.events("milestone_fix_round")])
        self.assertEqual(self.writes, ["third"])

    async def test_scope_violation_blocks_integration(self):
        self.prepare()
        before = self.git("rev-parse", "ms")
        self.violation = True
        self.assertFalse(await self.execute())
        self.assertEqual(self.calls, ["review", "medium"])
        self.assertEqual(self.git("rev-parse", "ms"), before)
        self.assertEqual(self.git("rev-parse", "dev"), self.case.start)
        self.assertFalse(self.case.events("merge_intent"))
        self.assertEqual(self.case.events("repair_scope_checked")[-1]["result"], "rejected")

    def test_void_requires_evidence_for_this_call_and_refunds_once(self):
        self.prepare()
        candidate = rr.Candidate(self.node, 0, "C1", self.case.start, self.git("rev-parse", "ms"),
                                 self.git("rev-parse", "ms^{tree}"))
        state = rr.NodeState(self.node, 0, 1, candidate)
        self.store.commit_repair(self.node, state, expected_revision=None, request_id=None,
                                 operation_id="start", entry="milestone_repair")
        item = rr.RepairRound(1, None, candidate, (), (), "worker", "charged")
        call = dict(purpose="milestone_repair", cycle=0, round=1, candidate_id="C1", attempt=1,
                    role="critical_executor", model="worker", provider="fixture", call_id="call")
        self.store.register_repair_call(state, item, last_event=self.store.get_events("run")[-1]["id"],
                                        payload=call, milestone_id="M1", task_id=None)
        charged = self.store.get_repair_state(self.node)
        void = replace(item, billing_status="voided", void_reason="auth_failed")

        def refund():
            return self.store.commit_repair(self.node, void, operation_id="refund",
                                            expected_revision=charged.revision, request_id=None)

        for key in ("other", "call"):
            with self.subTest(key=key):
                self.store.log_event("run", "role_completed", milestone_id="M1",
                                     payload=dict(call, call_id=key, status="auth_failed"))
                if key == "other":
                    with self.assertRaises(SchemaValidationError):
                        refund()
                    self.assertEqual(self.store.get_repair_state(self.node), charged)
                else:
                    self.assertEqual(refund().repairs_used, 0)
                    self.assertEqual(refund().repairs_used, 0)
        self.assertEqual(len(self.case.events("milestone_fix_round_voided")), 1)

    def test_verified_void_after_application_counts_once(self):
        from vibebaton.engine import _count_non_voided_repair_rounds

        history = [dict(kind="milestone_fix_" + suffix, payload_json='{"round":1}')
                   for suffix in ("round", "applied", "round_voided", "round_voided")]
        self.assertEqual(_count_non_voided_repair_rounds(history), 0)

    async def test_ordinary_amendment_uses_the_shared_budget_under_project_policy(self):
        from vibebaton.approval_policy import resolve_launch_policy

        self.prepare()
        self.store.initialize_approval_policy("run", resolve_launch_policy("overnight", "final_gate_only", []))

        def amend(*args, **kw):
            state = self.store.get_repair_state(self.node)
            raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id)
            if not state.pending:
                (Path(kw["workdir"]) / scope.FILE).write_text("fixed default")
                return CLIResult("ok", 0, "done", "", 0, [])
            if not state.reviews:
                raw.update(verdict="PLAN_AMENDMENT", summary="Use the original default")
            else:
                raw.update(delta_result="related")
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        self.case.cli.side_effect = amend
        self.assertTrue(await self.execute(), self.case.events("milestone_blocked"))
        self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 1)
        self.assertFalse(self.store.list_open_decisions("run"))
        self.assertEqual(self.case.events("auto_approved")[0]["purpose"], rr.ApprovalPurpose.SCOPE)
        self.assertEqual(self.case.events("milestone_fix_round")[0]["decision_kind"], "milestone_amendment")

    async def test_interruption_between_milestone_launch_failure_and_refund(self):
        from vibebaton.report import compute_run_limit_state

        class Interrupted(BaseException):
            pass

        self.prepare("bad")
        self.case.cli.side_effect = [
            CLIResult("error", 127, "", "missing", 0, [], failure_kind="startup_error"),
            CLIResult("error", 1, "", "actual failure", 0, []),
        ]
        with patch.object(self.store, "void_unstarted_milestone", side_effect=Interrupted()):
            with self.assertRaises(Interrupted):
                await self.execute()
        charged = self.store.get_repair_state(self.node)
        self.assertEqual(charged.repairs_used, 1)
        self.assertFalse(await self.execute())  # next call starts but fails, so it remains charged
        after = self.store.get_repair_state(self.node)
        self.assertEqual([r.billing_status for r in after.rounds], ["voided", "charged"])
        self.assertEqual(after.repairs_used, 1)
        self.assertEqual(len(self.case.events("milestone_fix_round_voided")), 1)
        self.assertEqual(len(self.case.events("role_invoked")), 2)
        self.assertEqual(compute_run_limit_state(self.store.get_events("run", limit=-1))["usage"]["invocations"], 1)
        self.assertFalse(await self.execute())
        self.assertEqual(self.store.get_repair_state(self.node), after)
        self.assertEqual(len(self.case.events("role_invoked")), 2)

    async def test_two_partial_integration_suites_never_combine_receipts(self):
        class Interrupted(BaseException):
            pass

        self.prepare()
        import subprocess
        import sys

        validate = self.case.engine.validate_candidate
        interrupted = []
        for stop in ("gate_started", "gate_receipt"):
            async def die(candidate, checkout, **kwargs):
                if self.calls != ["review", "medium"]:
                    return await validate(candidate, checkout, **kwargs)
                code = ("import sys; from tests.test_repair_milestones import exit_during_validation; "
                        "exit_during_validation(*sys.argv[1:])")
                child = subprocess.run([sys.executable, "-B", "-c", code, str(self.case.repo),
                    str(self.case.config_path), str(self.store.db_path), str(checkout),
                    json.dumps(asdict(candidate)), stop], capture_output=True)
                self.assertEqual(child.returncode, 73, child.stderr[-500:])
                raise Interrupted()

            with patch.object(self.case.engine, "validate_candidate", side_effect=die):
                with self.assertRaises(Interrupted):
                    await self.execute()
            self.assertEqual(self.calls, ["review", "medium"])
            key = self.case.events(stop)[-1]["gate_suite_id"]
            interrupted.append(key)
            remaining = self.case.engine._worktree_root() / ("gate-" + key)
            self.assertTrue(remaining.is_dir())
            if stop == "gate_started":
                with patch("vibebaton.engine._is_lock_token_alive", return_value=True):
                    self.assertFalse(await self.execute())
                self.assertFalse(self.case.events("gate_round_interrupted"))
            if stop == "gate_receipt":
                draft = remaining / "draft.txt"
                draft.write_text("hold")
                self.assertFalse(await self.execute())
                self.assertEqual(draft.read_text(), "hold")
                draft.unlink()
        self.assertEqual(len(set(interrupted)), 2)
        self.assertTrue(await self.execute(), [e["message"] for e in self.store.get_events("run")
                                               if e["kind"] == "milestone_blocked"])
        self.assertEqual(self.calls, ["review", "medium", "review", "high", "review"])
        state = self.store.get_repair_state(self.node)
        suite = state.reviews[1].gate_suite
        self.assertNotIn(suite.gate_suite_id, interrupted)
        receipts = self.case.events("gate_receipt")
        self.assertEqual([p["index"] for p in receipts if p["gate_suite_id"] == suite.gate_suite_id], [1, 2])
        self.assertEqual([p["gate_suite_id"] for p in receipts if p["gate_suite_id"] in interrupted], interrupted[1:])
        self.assertEqual(len(self.case.events("milestone_fix_applied")), 2)

    def pass_remaining(self, *args, **kw):
        response = self.respond(*args, **kw)
        if self.calls[-1] != "review":
            return response
        data = dict(json.loads(response.text), verdict="PASS", blocking_issues=[])
        returned = [e for e in self.store.get_events("run", limit=-1) if e["kind"] == "manual_handoff_returned"]
        if returned:
            data["handoff_checks"] = [dict(id=f"handoff/{returned[-1]['id']}/T1", result="resolved",
                                           refs=["F1", "G1"], evidence="Fixed integration checked")]
        return CLIResult("ok", 0, json.dumps(data), "", 0, [])

    async def test_failed_scoped_integration_allows_retry_or_manual_replacement(self):
        from vibebaton.schemas import RunStatus

        for manual in (False, True):
            with self.subTest(manual=manual):
                self.prepare()
                self.case.engine.cfg.policies.max_review_rejects = 1
                self.writes = ["bad preset"]
                self.assertFalse(await self.execute())
                failed = self.store.get_repair_state(self.node)
                sha = self.git("rev-parse", "ms")
                self.assertEqual(failed.candidate.candidate_sha, sha)
                self.assertEqual(failed.rounds[-1].output_candidate, failed.candidate)
                self.assertTrue(failed.rounds[-1].failure_key)
                self.assertEqual(failed.repairs_used, 1)
                self.assertEqual([i.id for i in failed.unresolved], ["B001"])
                self.store.update_run_status("run", RunStatus.FAILED)
                if manual:
                    self.git("switch", "-q", "ms")
                    (self.case.repo / scope.FILE).write_text("correct preset\n")
                    self.git("commit", "-qam", "owner fix")
                    head = self.git("rev-parse", "HEAD")
                    self.git("switch", "-q", "-")
                    self.store.return_handoff_run("run", milestone_id="M1", branch_name="ms", baseline_sha=sha,
                        handoff_sha=head, changed_files=[scope.FILE], resume_message="go")
                else:
                    self.store.retry_failed_run("run", resume_message="go")
                self.case.cli.side_effect = self.pass_remaining
                self.writes = ["correct preset"]
                self.assertTrue(await self.execute(), [e["message"] for e in self.store.get_events("run")
                                                       if e["kind"] == "milestone_blocked"])
                final = self.store.get_repair_state(self.node)
                self.assertFalse(final.unresolved)
                self.assertEqual(final.repairs_used, int(not manual))
                self.assertEqual(final.rounds[0], failed.rounds[0])
                self.assertEqual(self.git("show", "dev:" + scope.FILE).strip(), "correct preset")

    async def test_explicit_milestone_retry_preserves_the_invalid_writers_draft(self):
        from vibebaton.schemas import RunStatus

        self.prepare()
        old = []
        def invalid(*args, **kw):
            if not self.calls:
                return self.respond(*args, **kw)
            draft = Path(kw["workdir"]) / scope.FILE
            draft.write_text("draft awaiting owner")
            old.append(draft)
            return CLIResult("ok", 0, "missing receipt", "", 0, [])
        self.case.cli.side_effect = invalid
        for n in (1, 2):
            self.assertFalse(await self.execute())
            failed = self.store.get_repair_state(self.node)
            self.assertEqual((len(failed.rounds), failed.repairs_used), (n, 1))
            self.assertTrue(failed.rounds[-1].failure_key)
            self.assertEqual([i.id for i in failed.unresolved], ["B001"])
            self.store.update_run_status("run", RunStatus.FAILED)
            self.store.retry_failed_run("run", resume_message="go")
        retry = next(rr.RetryScope.from_event(e) for e in reversed(self.store.get_events("run", limit=-1))
                     if e["kind"] == "failure_retried")
        for field in ("base_sha", "candidate_sha", "tree_sha"):
            wrong = replace(failed.candidate, cycle=retry.event_id, candidate_id="wrong", **{field: "f" * 40})
            self.assertIsNone(rr.repair_trigger(rr.open_cycle(failed, rr.CycleOpening(retry, wrong))))
        from vibebaton.repair_recovery import milestone_budget

        candidate = replace(failed.candidate, cycle=retry.event_id, candidate_id="retry")
        opened = rr.open_cycle(failed, rr.CycleOpening(retry, candidate))
        events = self.store.get_events("run", limit=-1)
        self.assertEqual(milestone_budget(events, opened), (1, {}))
        for change in (dict(mode="handoff"), dict(source="auto_apply"), dict(decision_id="approval")):
            replay = [dict(e, payload={**json.loads(e["payload_json"]), **change})
                      if e["id"] == retry.event_id else e for e in events]
            self.assertEqual(milestone_budget(replay, opened)[0], 0)
        self.case.cli.side_effect = self.pass_remaining
        self.assertTrue(await self.execute(), [e["message"] for e in self.store.get_events("run")
                                               if e["kind"] == "milestone_blocked"])
        self.assertEqual(len(set(old)), 2)
        self.assertTrue(all(p.read_text() == "draft awaiting owner" for p in old))
        state = self.store.get_repair_state(self.node)
        self.assertEqual(state.rounds[:-1], failed.rounds)
        self.assertEqual(len({r.input_candidate.cycle for r in state.rounds}), 3)
        self.assertEqual((state.repairs_used, state.valid_rejects), (1, 0))
        self.assertFalse(state.unresolved)
        self.assertEqual(state.reviews[-1].review.request.required_issue_ids, ("milestone/M1/B001",))
        self.assertEqual(len(self.case.events("milestone_passed")), 1)

    async def test_restart_refunds_only_unstarted_heal_and_keeps_the_first_charge(self):
        class Crash(BaseException):
            pass

        self.prepare()
        self.writes = ["bad preset", "fixed preset"]
        record = self.store.log_event

        def early_failure(*args, **kw):
            if self.case.events("role_invoked")[-1].get("self_heal"):
                return CLIResult("error", 127, "", "not launched", 0, [], failure_kind="startup_error")
            return self.respond(*args, **kw)

        def cut(run, kind, *args, **kw):
            record(run, kind, *args, **kw)
            if kind == "role_completed" and kw["payload"].get("self_heal"):
                raise Crash()

        self.case.cli.side_effect = early_failure
        with patch.object(self.store, "log_event", side_effect=cut):
            with self.assertRaises(Crash):
                await self.execute()
        failed = self.store.get_repair_state(self.node)
        self.assertEqual(failed.repairs_used, 2)
        self.assertFalse(self.case.events("repair_heal_voided"))
        from vibebaton.db import StateStore

        invoked = self.case.events("role_invoked")[-1]
        for case in ("unconfirmed", "ran", "fallback_ran", "wrong_identity"):
            probe = StateStore(Path(self.enterContext(tempfile.TemporaryDirectory())) / "copy.db")
            with self.store._connect() as original, probe._connect() as destination:
                original.backup(destination)
                if case == "unconfirmed":
                    destination.execute("DELETE FROM events WHERE kind='role_completed' AND "
                                        "json_extract(payload_json, '$.call_id')=?", (invoked["call_id"],))
                elif case == "fallback_ran":
                    fallback = dict(invoked, self_heal=False, attempt=3, call_id="other")
                    for kind, payload in [("role_invoked", fallback), ("role_completed", dict(fallback, status="ok"))]:
                        probe._log_event_in_conn(destination, "run", kind, milestone_id="M1", payload=payload)
                else:
                    changed = dict(invoked, status="ok") if case == "ran" else dict(
                        invoked, model="other", status="error", failure_kind="startup_error")
                    destination.execute("UPDATE events SET payload_json=? WHERE kind='role_completed' "
                                        "AND json_extract(payload_json, '$.call_id')=?",
                                        (json.dumps(changed), invoked["call_id"]))
            self.assertFalse(probe.void_repair_heal(failed, invoked["call_id"]))
            self.assertEqual(probe.get_repair_state(self.node), failed)
        self.case.cli.side_effect = self.pass_remaining
        self.assertTrue(await self.execute(), [e["message"] for e in self.store.get_events("run")
                                               if e["kind"] == "milestone_blocked"])
        current = self.store.get_repair_state(self.node)
        self.assertEqual(current.repairs_used, 2)
        void, = self.case.events("repair_heal_voided")
        self.assertFalse(self.store.void_repair_heal(current, void["call_id"], "startup_error"))
        self.assertEqual([c["attempt"] for c in self.case.events("role_invoked")
                          if c["purpose"] == "milestone_repair"], [1, 2, 3])
        self.assertEqual(self.git("show", "dev:" + scope.FILE).strip(), "fixed preset")
        self.assertEqual(len(self.case.events("milestone_passed")), 1)

    async def test_milestone_exact_grant_owns_only_approved_integration_operation(self):
        from vibebaton.diagnosis import DiagnosisError
        from vibebaton.schemas import RunStatus

        self.prepare()
        self.case.engine.cfg.policies.max_review_rejects = 0
        self.assertFalse(await self.execute())
        state = self.store.get_repair_state(self.node)
        target = "integration.py"
        self.git("switch", "-q", "ms")
        (self.case.repo / target).write_text("fixed = True\n")
        self.git("add", target)
        self.git("commit", "-qm", "approved integration")
        head = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "-")

        def handoff(*, probe=False):
            from vibebaton.db import StateStore

            store = self.store
            if probe:
                # Each rejection is probed on its own snapshot. A real failed run stays failed.
                copy = StateStore(Path(self.enterContext(tempfile.TemporaryDirectory())) / "probe.db")
                with store._connect() as original, copy._connect() as destination:
                    original.backup(destination)
                store = copy
            store.update_run_status("run", RunStatus.FAILED)
            store.update_milestone("run", "M1", TaskStatus.FAILED)
            return store.return_handoff_run("run", milestone_id="M1", branch_name="ms",
                baseline_sha=state.candidate.candidate_sha, handoff_sha=head, changed_files=[target], resume_message="go")

        def approve(operation, version, key):
            self.store.update_run_status("run", RunStatus.RUNNING)
            request = rr.ScopeRequest(rr.RepairBaseline(state.candidate, 1),
                                      (rr.RepairPath("B001", target, operation, "Integration point"),))
            decision = self.store.request_repair_paths(request, "M1")
            digest = self.store.waiting_decision_payloads("run")[decision]["repair_paths_digest"]
            self.store.resolve_decision("run", "approve", "only this operation", decision_id=decision,
                                        expected_policy_version=version, idempotency_key=key, repair_paths_digest=digest)

        with self.assertRaises(DiagnosisError):
            handoff(probe=True)
        approve("modify", 0, "wrong")
        with self.assertRaises(DiagnosisError):
            handoff(probe=True)
        approve("create", 0, "right")
        self.store.append_policy_baseline("run", ["final_merge"], 0, "new-policy")
        with self.assertRaises(DiagnosisError):
            handoff(probe=True)
        approve("create", 1, "fresh")
        self.assertEqual(list(handoff()), [])
        self.assertEqual(self.store.repair_grants(rr.NodeKey("run", "task", "T1")), ())
        returned = next(e for e in self.store.get_events("run", limit=-1) if e["kind"] == "manual_handoff_returned")
        record = json.loads(returned["payload_json"])["handoff_plan"]
        self.assertEqual(record["affected_passed_task_ids"], [])
        self.assertEqual(record["integration"], [{"path": target, "issue_id": "B001", "operation": "create"}])

        def review(*args, **kw):
            current = self.store.get_repair_state(self.node)
            ref = f"handoff/{returned['id']}/milestone/M1"
            self.assertIn(ref, kw["prompt"])
            self.assertIn(target, kw["prompt"])
            req = current.pending.request
            raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=current.candidate.candidate_id,
                delta_result="related", issue_checks=[dict(id="milestone/M1/B001", result="resolved", refs=["H2"],
                                                           evidence="Integration point added")],
                change_checks=[dict(id=r.id, issue_ids=["milestone/M1/B001"], result="related", evidence="Integration")
                               for r in req.evidence if r.kind == "change"],
                handoff_checks=[dict(id=ref, result="resolved", refs=["H2", "G1"], evidence="Checked integration")])
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        self.case.cli.side_effect = review
        self.assertTrue(await self.execute(), [e["message"] for e in self.store.get_events("run")
                                               if e["kind"] == "milestone_blocked"])
        self.assertEqual(self.git("rev-parse", "ms"), head)

    async def test_gate_repair_start_failure_returns_only_the_unused_charge(self):
        self.prepare("bad")
        self.case.cli.side_effect = [CLIResult("error", 127, "", "could not start", 0, [],
                                              failure_kind="startup_error")]
        self.assertFalse(await self.execute())
        active = self.store.get_repair_state(self.node)
        self.assertEqual(active.repairs_used, 0)
        self.assertEqual(active.rounds[-1].billing_status, "voided")
        self.assertEqual(len(self.case.events("milestone_fix_round_voided")), 1)
        self.assertFalse(self.case.events("milestone_passed"))

    async def test_locked_milestone_cooldown_waits_before_charging_and_rechecks(self):
        for changed in ("same", "provider", "effort", "model", "retry"):
            with self.subTest(changed=changed):
                await self._check_cooling_milestone(changed)

    async def _check_cooling_milestone(self, changed):
        from vibebaton.engine import _ProviderQuotaExhausted

        self.prepare("bad")
        engine, store = self.case.engine, self.store
        engine.cfg.policies.max_quota_sleep_sec = 60
        engine.cfg.roles["critical_executor"].fallback = [scope.FallbackTarget(scope.BACKUP.provider, scope.BACKUP.spec)]
        primary = scope.EXPERT.provider
        candidate = rr.Candidate(self.node, 0, "C1", self.case.start, self.git("rev-parse", "ms"),
                                 self.git("rev-parse", "ms^{tree}"))
        active = rr.NodeState(self.node, 0, 2, candidate)
        git_ops.seal_candidate_ref(self.case.repo, candidate)
        store.commit_repair(self.node, active, expected_revision=None, request_id=None,
                            operation_id="start", entry="milestone_repair")

        def update(target):
            store.log_event("run", "node_model_updated", milestone_id="M1",
                            payload=dict(node_kind="milestone", target_id="M1",
                                         fix_model=target.provider + ":" + target.spec))

        def targets():
            return engine._milestone_targets(active, store.get_events("run", limit=-1))

        def cool(seconds, kind="window_cooldown"):
            store.reset_provider_backoff(primary)
            store.trigger_provider_cooldown(primary, [seconds], "test", explicit_wait_sec=seconds, quota_kind=kind)

        self.assertEqual(targets()[0], scope.EXPERT)
        cool(10)
        self.assertEqual(targets()[0].provider, scope.BACKUP.provider)
        update(scope.EXPERT)
        cool(90)
        with self.assertRaises(_ProviderQuotaExhausted):
            targets()
        cool(10, "billing_exhausted")
        with self.assertRaises(_ProviderQuotaExhausted):
            targets()
        cool(10)
        self.assertEqual(targets(), (scope.EXPERT,))
        if changed == "retry":
            update(scope.BACKUP)
            store.log_event("run", "failure_retried", payload={
                "milestone_ids": ["M1"], "task_ids": [], "retry_model": primary + ":" + scope.EXPERT.spec})
            self.assertEqual(targets(), (scope.EXPERT,))
        expected = {
            "provider": scope.BACKUP,
            "effort": replace(scope.EXPERT, effort="high"),
            "model": replace(scope.EXPERT, model=scope.WORKER.model),
        }.get(changed, scope.EXPERT)
        seen = []

        async def wake(rid, provider, delay, *, wake_check):
            self.assertEqual(provider, primary)
            self.assertTrue(0 < delay <= 60)
            self.assertEqual(store.get_repair_state(self.node).repairs_used, 0)
            self.assertFalse(self.case.events("milestone_fix_round"))
            # A retry lock must not wake up for a lower-priority node choice.
            self.assertFalse(wake_check())
            seen.append(provider)
            if changed in ("provider", "effort", "model"):
                update(expected)
            store.reset_provider_backoff(primary)
            return wake_check()

        self.case.cli.side_effect = [CLIResult("error", 1, "", "actual failure", 0, [])]

        def delay(provider):
            return 10.0 if provider == primary and not seen else 0.0

        with patch.object(engine, "_wait_provider_cooldown", side_effect=wake), patch.object(
                store, "get_provider_cooldown", side_effect=delay):
            self.assertFalse(await self.execute())
        self.assertEqual(seen, [primary])
        self.assertEqual([(e["provider"], e["model"]) for e in self.case.events("role_invoked")],
                         [(expected.provider, expected.spec)])
        self.assertEqual(store.get_repair_state(self.node).repairs_used, 1)

    async def test_no_superseded_target_or_quota_race_at_milestone_admission(self):
        # Script the Git and time boundaries; the selection, provider slot and SQLite writer are real.
        for boundary in ("wake", "candidate", "transaction"):
            for change in ("effort", "model", "provider", "billing", "over_limit", "short"):
                with self.subTest(boundary=boundary, change=change):
                    await self._race(boundary, change)

    async def test_reselection_auth_belongs_to_actual_writer_without_duplicate_fallback(self):
        for boundary in ("candidate", "transaction"):
            for locked in (True, False):
                for limited in (True, False):
                    with self.subTest(boundary=boundary, locked=locked, limited=limited):
                        await self._race(boundary, "provider", auth=True, locked=locked, limited=limited)
        await self._race("wake", "provider", auth=True, limited=True)
        await self._race("unchanged", "provider", auth=True, locked=False)
        await self._race("unchanged", "provider", auth=True, locked=True)

    async def _race(self, boundary, change, *, auth=False, locked=True, limited=False):
        from tests.test_engine_poll_and_cleanup import EngineHarness
        from vibebaton.engine import _ProviderAuthExpired, _ProviderQuotaExhausted

        case = EngineHarness()
        case.enterContext = self.enterContext
        case.setUp()
        primary, backup = scope.EXPERT, scope.BACKUP
        cfg = case.engine.cfg
        cfg.policies.max_quota_sleep_sec = 60
        cfg.providers = {t.provider: scope.ProviderConfig(t.provider, command=[
            "worker", "{model_name}", "{effort}", "{speed}"]) for t in (primary, backup)}
        cfg.roles[primary.role] = scope.RoleConfig(primary.role, primary.provider, primary.spec,
                                                 fallback=[scope.FallbackTarget(backup.provider, backup.spec)])
        cfg.roles[scope.WORKER.role] = scope.RoleConfig(scope.WORKER.role, scope.WORKER.provider, scope.WORKER.spec)
        catalog = [scope.entry(t, efforts=("medium", "high")) for t in (primary, backup, scope.WORKER)]
        store = case.store
        rid = store.create_run(case.repo, case.rfc_path, run_id="admission")
        spec = MilestoneSpec("M1", "test", tasks=[TaskSpec("T1", "Writer")])
        store.register_plan(rid, PlanDAG("1", "small", [spec]))
        with store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", ('{"repair_contract":1}',))
        node = rr.NodeKey(rid, "milestone", spec.id)
        active = rr.NodeState(node, 0, 2, rr.Candidate(node, 0, "C1", "a"*40, "0"*40, "b"*40))
        store.commit_repair(node, active, expected_revision=None, request_id=None,
                            operation_id="start", entry="milestone_repair")

        def choose(target):
            store.log_event(rid, "node_model_updated", milestone_id=spec.id,
                            payload=dict(node_kind="milestone", target_id=spec.id,
                                         fix_model=target.provider + ":" + target.spec))

        if locked:
            choose(backup if boundary == "unchanged" else primary)
        if limited:
            case.engine._limited_runs.add(rid)
            store.log_event(rid, "limits_in_force", payload={"max_invocations": 1})
        expected = {"effort": replace(primary, effort="high"),
                    "model": replace(primary, model=scope.WORKER.model), "provider": backup}.get(change, primary)
        injected = False

        def cool(seconds, kind="window_cooldown"):
            store.trigger_provider_cooldown(primary.provider, [seconds], "test", explicit_wait_sec=seconds,
                                            quota_kind=kind)

        def inject(at):
            nonlocal injected
            if injected or at != boundary:
                return
            injected = True
            if change in ("billing", "over_limit", "short"):
                cool(10 if change != "over_limit" else 90,
                     "billing_exhausted" if change == "billing" else "window_cooldown")
            else:
                choose(expected)
                if boundary == "wake" and change == "provider":
                    cool(90)

        if boundary == "wake":
            cool(10)

        async def wake(run_id, provider, remaining, *, wake_check):
            self.assertEqual(store.get_repair_state(node).repairs_used, 0)
            inject("wake")
            if change in ("over_limit", "billing", "provider") and boundary == "wake":
                wake_check()
            store.reset_provider_backoff(provider)
            return wake_check()

        def seal(*args):
            inject("candidate")

        register = store.register_repair_call

        def enter(*args, **kw):
            inject("transaction")
            return register(*args, **kw)

        async def launch():
            return await case.engine._apply_milestone_fix(
                run_id=rid, milestone=spec, milestone_branch="ms", fix_branch="fix", workdir=case.repo,
                fix_round=1, feedback="gate failed", deferrals=[], overrides={}, amendment_remediation=False,
                active=active)

        def execute(provider, **kwargs):
            self.assertEqual(store.get_provider_cooldown(provider.name), 0)
            self.assertFalse(case.engine._provider_is_billing_exhausted(provider.name))
            return CLIResult("auth_failed" if auth else "error", 1, "", "scripted execution", 0, [])

        case.cli.side_effect = execute
        blocked = change in ("over_limit", "billing")
        with patch("vibebaton.model_catalog.get_model_catalog", return_value={"models": catalog}), patch.object(
                case.engine, "_wait_provider_cooldown", side_effect=wake), patch.object(
                git_ops, "check_sealed_candidate", side_effect=seal), patch.object(
                store, "register_repair_call", side_effect=enter):
            if auth:
                with self.assertRaises(_ProviderAuthExpired) as failure:
                    await launch()
                self.assertEqual(failure.exception.provider, backup.provider)
                await case.engine._request_auth_decision(rid, failure.exception, milestone_id=spec.id,
                                                          candidate_sha=active.candidate.candidate_sha)
                decision, = store.list_open_decisions(rid)
                info = store.waiting_decision_payloads(rid)[decision["decision_id"]]
                self.assertEqual((info["provider"], info["reason"]), (backup.provider, "auth_expired"))
                self.assertNotEqual(info.get("login_cmd"), "codex login")
            elif blocked:
                with self.assertRaises(_ProviderQuotaExhausted):
                    await launch()
            else:
                self.assertFalse(await launch())
        self.assertEqual(injected, boundary != "unchanged")
        history = store.get_events(rid, limit=-1)
        calls = [json.loads(e["payload_json"]) for e in history if e["kind"] == "role_invoked"]
        if auth:
            targets = [primary, backup] if boundary == "unchanged" and not locked else [backup]
            self.assertEqual([(c["provider"], c["model"], c["attempt"]) for c in calls],
                             [(t.provider, t.spec, n) for n,t in enumerate(targets, 1)])
            self.assertEqual(case.cli.call_count, len(targets))
            self.assertEqual(len({call["artifact_key"] for call in calls}), len(targets))
            self.assertEqual(len({call["call_id"] for call in calls}), len(targets))
            self.assertEqual([c["round"] for c in calls], [1] * len(targets))
            self.assertEqual(store.get_repair_state(node).repairs_used, 0)
            self.assertEqual(sum(e["kind"] == "milestone_fix_round_voided" for e in history), 1)
            self.assertFalse(any(e["kind"] == "limit_reached" for e in history))
            self.assertEqual([e["actor"] for e in history if e["kind"] == "provider_auth_expired"],
                             [backup.provider])
            self.assertEqual(store.get_run(rid)["status"], "WAITING_HUMAN")
            return
        self.assertEqual([(c["provider"], c["model"], c["attempt"]) for c in calls],
                         [] if blocked else [(expected.provider, expected.spec, 1)])
        self.assertEqual(store.get_repair_state(node).repairs_used, int(not blocked))
        self.assertEqual(case.cli.call_count, int(not blocked))

    async def test_locked_unavailable_milestone_never_falls_through(self):
        self.prepare("bad")
        self.case.engine.cfg.roles["critical_executor"].fallback = [
            scope.FallbackTarget(scope.BACKUP.provider, scope.BACKUP.spec)]
        self.store.log_event("run", "node_model_updated", milestone_id="M1",
                             payload=dict(node_kind="milestone", target_id="M1", fix_model="removed:model"))
        self.case.cli.side_effect = [CLIResult("error", 1, "", "should not run", 0, [])]
        self.assertFalse(await self.execute())
        self.assertFalse(self.case.events("role_invoked"))
        self.assertFalse(self.case.events("milestone_fix_round"))

    async def test_round_zero_preserves_deferral_when_reviewed_ref_moves(self):
        self.prepare()
        self.store.log_event("run", "scope_deferred", milestone_id="M1", payload={
            "deferral_id": "D1", "criterion_ref": "AC-2", "suggested_paths": [scope.FILE]})

        def reply(*args, **kwargs):
            state = self.store.get_repair_state(self.node)
            if not state.pending:
                (Path(kwargs["workdir"]) / scope.FILE).write_text("fixed default")
                return CLIResult("ok", 0, "done", "", 0, [])
            self.git("update-ref", "refs/heads/ms", self.case.start, state.candidate.candidate_sha)
            raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id,
                       resolved_deferral_ids=["D1"])
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        self.case.cli.side_effect = reply
        self.assertFalse(await self.execute())
        self.assertEqual(self.case.cli.call_count, 2)
        self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 0)
        self.assertFalse(self.case.events("milestone_fix_round"))
        call, done = self.case.events("role_invoked")[0], self.case.events("role_completed")[0]
        self.assertEqual((call["purpose"], call["round"]), ("milestone_repair", 0))
        self.assertTrue(call["call_id"])
        self.assertEqual((call["call_id"], call["artifact_key"]), (done["call_id"], done["artifact_key"]))
        self.assertEqual(self.case.events("scope_deferred_fix_finished")[0]["status"], "applied")
        self.assertTrue(self.store.open_scope_deferrals("run", "M1"))
        self.assertFalse(self.case.events("milestone_passed"))
        self.assertEqual(self.git("rev-parse", "dev"), self.case.start)

    def test_amendment_needs_bound_approval_and_gate_refund_needs_matching_output(self):
        self.prepare()
        candidate = rr.Candidate(self.node, 0, "C1", self.case.start, self.git("rev-parse", "ms"),
                                 self.git("rev-parse", "ms^{tree}"))
        request = rr.ReviewRequest("R1", candidate, "milestone", (), ())
        initial = rr.NodeState(self.node, 0, 1, candidate, pending=rr.Pending("review", request))
        self.store.commit_repair(self.node, initial, expected_revision=None, request_id=None, operation_id="start")
        review = rr.Review(request, "reviewer", rr.VerdictKind.PLAN_AMENDMENT, "Amend preset")
        self.store.commit_repair(self.node, review, expected_revision=0, request_id="R1", operation_id="review")
        item = rr.RepairRound(1, None, candidate, (), (), "worker", "charged")
        call = dict(purpose="milestone_repair", cycle=0, round=1, candidate_id="C1", attempt=1,
                    role="critical_executor", model="worker", provider="fixture", call_id="call",
                    decision_kind="milestone_amendment")

        def dispatch():
            state = self.store.get_repair_state(self.node)
            return self.store.register_repair_call(state, item, last_event=self.store.get_events("run")[-1]["id"],
                                                   payload=call, milestone_id="M1", task_id=None)

        for kind in ("general", "milestone_amendment"):
            decision = self.store.open_decision("run", kind, "M1", None, candidate.candidate_sha)
            self.store.resolve_decision("run", "approve", decision_id=decision)
            if kind == "general":
                with self.assertRaises(SchemaValidationError):
                    dispatch()
                self.assertFalse(self.case.events("role_invoked"))
        self.assertTrue(dispatch())
        state = self.store.get_repair_state(self.node)
        self.assertEqual((state.valid_rejects, state.repairs_used), (0, 1))
        output = replace(candidate, candidate_id="C2")
        done = replace(item, output_candidate=output)
        state = self.store.commit_repair(self.node, done, expected_revision=state.revision,
                                         request_id=None, operation_id="finish")
        void = replace(done, billing_status="voided", void_reason="gate_environment")

        def refund():
            return self.store.commit_repair(self.node, void, expected_revision=state.revision,
                                            request_id=None, operation_id="refund")

        started = dict(candidate=asdict(output), gate_suite_id="latest", index=1,
                       commands=self.spec.gate_commands, command=self.spec.gate_commands[0], checkout="detached")
        self.store.log_event("run", "gate_started", milestone_id="M1", payload=started)
        for observed, suite in ((candidate, "latest"), (output, "old"), (output, "latest")):
            self.store.log_event("run", "gate_receipt", milestone_id="M1", payload=dict(
                started, candidate=asdict(observed), gate_suite_id=suite, environment_error="cannot start"))
            if observed == candidate or suite != "latest":
                with self.assertRaises(SchemaValidationError):
                    refund()
            else:
                self.assertEqual(refund().repairs_used, 0)

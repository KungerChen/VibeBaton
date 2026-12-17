"""M5 golden path: use real refs, validated v1 replies and independent gate observations."""
import json
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from tests import repair_fixtures as fx, test_repair_review as reviews, test_scene_mode_engine as scenes
from vibebaton import git_ops, review_repair as rr
from vibebaton.engine import prepare_candidate_merge, task_review_duty
from vibebaton.schemas import RunLimitPause, SchemaValidationError, TaskSpec, TaskTier, VerdictKind


def scripted_worker(before):
    path = "web/index.html"
    scope = rr.RepairScope(rr.RepairBaseline(before, 1), rr.OuterScope((path,)), ("B001",),
                           (rr.RepairPath("B001", path, "modify", "Correct the title"),))
    return rr.validate_repair_receipt({
        "candidate_id": before.candidate_id,
        "repairs": [dict(id="B001", action="as_suggested", files=[path],
                         reason="Restore heading", verification="Inspect h1")],
    }, scope)


def scripted_gate(candidate):
    command = "check-main"
    validation = rr.ValidationRound(candidate, "suite-1", (command,))
    receipt = rr.CommandReceipt(validation, 1, 1, command, "log-1", 0)
    suite = rr.validate_gate_suite(validation, (receipt,), observed=candidate, clean=True)
    return rr.ProgressFacts(candidate, validation.commands, suite, (), ())


def scripted_review(state, raw):
    refs = (rr.EvidenceRef("G1", "gate", "log-1"), rr.EvidenceRef("F1", "file", "web/index.html"))
    request = rr.ReviewRequest("independent", state.candidate, "task", (), refs)
    queued = rr.queue_review(state, rr.ReviewDispatch(request, state.gate_suite))
    evidence = rr.CandidateEvidence(state.candidate, refs, state.gate_suite, {})
    context = rr.ReviewContext(queued, request, "micro_orchestrator:same-model", "review-1",
                               (), evidence, {})
    result = rr.validate_review(raw, context)
    if isinstance(result, rr.ReviewInvalid):
        raise SchemaValidationError(result.error)
    return rr.apply_review(queued, result)


class CandidateMergeTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, encoding="utf8").strip()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "task")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.file = self.repo / "web/index.html"
        self.file.parent.mkdir()
        self.file.write_text("<main><h1>Wrong</h1></main>")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        self.base = self.git("rev-parse", "HEAD")
        self.git("branch", "milestone")
        before = rr.Candidate(fx.TASK, 0, "C16", self.base, self.base, self.git("write-tree"))
        self.before = before
        self.assertEqual(scripted_worker(before).repairs[0].files, ("web/index.html",))
        self.file.write_text("<main><h1>Right</h1></main>")
        self.git("commit", "-qam", "correct title")
        candidate = rr.Candidate(fx.TASK, 0, "C17", self.base, self.git("rev-parse", "HEAD"), self.git("write-tree"))
        self.facts = scripted_gate(candidate)
        self.state = rr.NodeState(fx.TASK, 0, 2, candidate, self.facts.gates,
                                  duty=rr.ReviewDuty().triggered(takeover=True))
        self.passed = scripted_review(self.state, dict(reviews.initial_pass(), summary="F1 has the correct h1"))

    def prepare(self, state, facts=None):
        return prepare_candidate_merge(self.repo, state, facts or self.facts, rr.MergePath.TASK, "task", "milestone")

    def test_takeover_needs_real_pass_and_only_one_intent(self):
        with self.assertRaises(SchemaValidationError):
            scripted_review(self.state, {"verdict": "PASS"})
        for state, facts in (
            (self.state, self.facts), (self.passed, replace(self.facts, gates=None)),
            (self.passed, replace(self.facts, open_deferrals=("D1",))),
            (self.passed, replace(self.facts, open_decisions=("pending",))),
            (self.passed, replace(self.facts, candidate=replace(self.state.candidate, candidate_id="new"))),
        ):
            with self.subTest(facts=facts), self.assertRaises(SchemaValidationError):
                self.prepare(state, facts)
            self.assertEqual(self.git("rev-parse", "milestone"), self.base)
        ready = self.prepare(self.passed)
        self.assertEqual(rr.decode_state(json.dumps(asdict(ready))), ready)
        with self.assertRaises(SchemaValidationError):
            self.prepare(ready)
        intent = ready.merge_intent
        self.assertEqual((intent.target_before, intent.expected_tree), (self.base, ready.candidate.tree_sha))
        git_ops.merge_branch_into(self.repo, "task", "milestone", "deliver", self.repo.parent / "trees",
                                  source_sha=intent.source_sha)
        sha = self.git("rev-parse", "milestone")
        proof = dict(intent=intent, result_sha=sha, target_sha=sha, target_tree=self.git("rev-parse", "milestone^{tree}"))
        rr.require_completion(ready, self.facts, **proof)
        self.assertEqual(self.git("rev-list", "--count", "milestone"), "2")
        self.assertIn("Right", self.git("show", "milestone:web/index.html"))
        for change in (dict(target_sha=self.base), dict(target_tree="other"), dict(result_sha="")):
            with self.assertRaises(SchemaValidationError):
                rr.require_completion(ready, self.facts, **(proof | change))
        with self.assertRaises(SchemaValidationError):
            rr.require_completion(ready, replace(self.facts, open_decisions=("new",)), **proof)

    def test_footer_only_passes_weak_gate_but_reviewer_keeps_issue_open(self):
        self.git("switch", "-qc", "footer", self.base)
        request = rr.ReviewRequest("first", self.before, "task", (), ())
        state = rr.NodeState(fx.TASK, 0, 2, self.before, pending=rr.Pending("review", request))
        issue = rr.Finding("web/index.html", "content", "Incorrect heading", "AC09",
                           "Restore h1", "Inspect h1", line=1)
        state = rr.apply_review(state, rr.Review(request, "reviewer:same", VerdictKind.MAJOR_REWORK,
                                                 "Wrong h1", (issue,), artifact_key="first-review"))
        item = rr.RepairRound(1, "first", self.before, ("B001",), ("web/index.html",),
                              "expert:same", "charged")
        state = rr.apply_round(state, item)
        self.file.write_text("<main><h1>Wrong</h1></main><footer>Extra</footer>")
        self.git("commit", "-qam", "footer only")
        candidate = replace(self.state.candidate, candidate_sha=self.git("rev-parse", "HEAD"),
                            tree_sha=self.git("write-tree"))
        receipt = scripted_worker(self.before)
        self.assertEqual(receipt.repairs[0].action, "as_suggested")
        state = rr.apply_round(state, replace(item, output_candidate=candidate,
                                              changed_paths=receipt.repairs[0].files, receipt_key="worker"))
        state = replace(state, duty=state.duty.triggered(takeover=True))
        self.assertIn("<main>", self.file.read_text())
        facts = replace(scripted_gate(candidate), verified_repair=candidate)
        refs = (rr.EvidenceRef("H1", "change", "footer-diff"), rr.EvidenceRef("G1", "gate", "log-1"))
        request = rr.ReviewRequest("second", candidate, "task", ("B001",), refs)
        state = rr.queue_review(state, rr.ReviewDispatch(request, facts.gates))
        context = rr.ReviewContext(state, request, "reviewer:same", "second-review",
                                   (rr.CriterionRef("AC09", "a" * 64, 1, "Restore h1"),),
                                   rr.CandidateEvidence(candidate, refs, facts.gates, {}, True, ("H1",)), {})
        raw = dict(reviews.initial_pass(), verdict="MINOR_FIX", summary="Wrong h1 and unrelated footer",
                   delta_result="unrelated",
                   issue_checks=[dict(id="B001", result="open", refs=["H1"], evidence="h1 still wrong")],
                   change_checks=[dict(id="H1", issue_ids=["B001"], result="unrelated", evidence="Footer only")])
        review = rr.validate_review(raw, context)
        self.assertIsInstance(review, rr.Review)
        rejected = rr.apply_review(state, review)
        self.assertEqual((rejected.valid_rejects, rejected.repairs_used), (2, 1))
        self.assertEqual([i.id for i in rejected.unresolved], ["B001"])
        with self.assertRaises(SchemaValidationError):
            prepare_candidate_merge(self.repo, rejected, facts, rr.MergePath.TASK, "footer", "milestone")
        self.assertEqual(self.git("rev-parse", "milestone"), self.base)

    def test_dirty_delivery_index_and_switched_branch(self):
        self.file.write_text("changed")
        with self.assertRaises(git_ops.GitError):
            self.prepare(self.passed)
        self.git("add", ".")
        with self.assertRaises(git_ops.GitError):
            self.prepare(self.passed)
        self.git("restore", "--staged", "--worktree", ".")
        self.git("switch", "-qc", "other")
        with self.assertRaises(git_ops.GitError):
            self.prepare(self.passed)
        self.git("branch", "-f", "task", self.base)
        self.git("switch", "-q", "task")
        with self.assertRaises(git_ops.GitError):
            self.prepare(self.passed)
        self.assertEqual(self.git("rev-parse", "milestone"), self.base)

    def test_parallel_target_and_conflict(self):
        self.git("switch", "-q", "milestone")
        (self.repo / "parallel").write_text("retain")
        self.git("add", ".")
        self.git("commit", "-qm", "parallel")
        self.git("switch", "-q", "task")
        intent = self.prepare(self.passed).merge_intent
        self.assertEqual(self.git("show", intent.expected_tree + ":parallel"), "retain")
        self.assertIn("Right", self.git("show", intent.expected_tree + ":web/index.html"))
        self.git("switch", "-q", "milestone")
        self.file.write_text("conflict")
        self.git("commit", "-qam", "conflict")
        self.git("switch", "-q", "task")
        target = self.git("rev-parse", "milestone")
        with self.assertRaises(git_ops.GitError):
            self.prepare(self.passed)
        self.assertEqual(self.git("rev-parse", "milestone"), target)


class DutyTests(unittest.TestCase):
    def test_review_sources_and_seats(self):
        task = TaskSpec("T", "Core", tier=TaskTier.CRITICAL, assignee_role="critical_executor", reviewer_role=None)
        self.assertFalse(task_review_duty(task).sources)
        for trigger in rr.TakeoverReason:
            with self.subTest(trigger=trigger):
                duty = task_review_duty(task, takeover=trigger, manual_model="provider:same")
                self.assertEqual(duty.takeover_reason, trigger)
                self.assertEqual(duty.sources, (rr.ReviewSource.TAKEOVER,))
                self.assertEqual(duty.reviewer({"milestone_reviewer": True}), "milestone_reviewer")
                self.assertIsNone(duty.reviewer({}))
                self.assertEqual(duty.manual_model, "provider:same")
        self.assertEqual(task_review_duty(task, upgraded=True).sources, (rr.ReviewSource.UPGRADE,))
        scene = task_review_duty(task, scene_domain="frontend", scene_slot=["provider:scene"])
        self.assertEqual(scene.triggered(takeover=True).scene_slot, ("provider:scene",))
        self.assertIn(rr.ReviewSource.SCENE, scene.sources)
        planned = task_review_duty(replace(task, reviewer_role="original"), takeover=rr.TakeoverReason.MANUAL)
        self.assertEqual(planned.reviewer({"original": True, "micro_orchestrator": True}), "original")
        initial = fx.awaiting_review()
        rejected = rr.apply_review(initial, fx.initial_review(initial))
        self.assertIn(rr.ReviewSource.REJECT, rejected.duty.sources)
        self.assertEqual(rejected.valid_rejects, 1)

    def test_internal_is_not_delivery(self):
        node = replace(fx.TASK, node_kind="milestone")
        candidate = fx.candidate(2, node)
        repair = rr.RepairRound(1, "R1", fx.candidate(1, node), ("B001",), ("web/index.html",),
                                "expert", "charged", output_candidate=candidate, receipt_key="receipt")
        state = rr.NodeState(node, 0, 2, candidate, rounds=(repair,))
        facts = rr.ProgressFacts(candidate, ("gate",), None, (), ("D1",))
        with self.assertRaises(SchemaValidationError):
            rr.require_progress(state, rr.MergePath.INTERNAL, facts)
        verified = replace(facts, verified_repair=candidate)
        rr.require_progress(state, rr.MergePath.INTERNAL, verified)
        with self.assertRaises(SchemaValidationError):
            rr.require_progress(state, rr.MergePath.DELIVERY, verified)


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    def harness(self, cls):
        case = cls()
        case.enterContext = self.enterContext
        case.setUp()
        return case

    async def test_legacy_scene_unresolved_still_transfers(self):
        case = self.harness(scenes.SceneTaskTests)
        case.script_reviews(VerdictKind.PLAN_AMENDMENT)
        run = await case.execute(case.core_task, case.core_scenes)
        case.assert_unresolved(run, "plan_amendment", VerdictKind.PLAN_AMENDMENT)
        self.assertEqual(case.store.repair_contract(run), rr.Contract.LEGACY)

    async def test_v1_scene_wait_and_retry_never_authorize_worker(self):
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare("scene_core_review", extra=TaskSpec("next", "Dependent", depends_on=[fx.TASK.target_id]))
        case.cli.side_effect = [case.reply({"verdict": "PASS"}) for _ in range(2)]
        with self.assertRaises(RunLimitPause):
            await case.call()
        state = case.store.get_repair_state(fx.TASK)
        self.assertEqual(state.pending.kind, "review_wait")
        self.assertEqual(state.approval.purpose, rr.ApprovalPurpose.REVIEW_RETRY)
        self.assertEqual((state.repairs_used, state.valid_rejects, case.cli.await_count), (0, 0, 2))
        self.assertFalse(case.events("task_passed"))
        self.assertEqual(case.store.get_task("v1", "next")["status"], "PENDING")
        case.store.resolve_decision("v1", "approve", decision_id=state.pending.decision_id)
        self.assertIsNone(case.engine._latest_approval("v1", task_id=fx.TASK.target_id))
        self.assertIsNone(case.store.read_approval(state.approval))
        self.assertFalse(case.store.try_dispatch_task("v1", fx.TASK.target_id))
        self.assertEqual(case.store.get_repair_state(fx.TASK).pending.kind, "review")

    async def test_bound_scope_then_conflict(self):
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare()
        store = case.store
        candidate = case.sample.request.candidate
        for kind, purpose in (("task_scope_amendment", rr.ApprovalPurpose.SCOPE),
                              ("merge_conflict", rr.ApprovalPurpose.CONFLICT)):
            key = store.open_decision("v1", kind, "M1", fx.TASK.target_id, candidate.candidate_sha)
            binding = store.get_repair_state(fx.TASK).approval
            self.assertEqual((binding.decision_id, binding.purpose), (key, purpose))
            self.assertIsNone(store.read_approval(binding))
            store.resolve_decision("v1", "approve", decision_id=key)
            self.assertEqual(store.read_approval(binding), binding)
            self.assertEqual(bool(case.engine._latest_approval("v1", task_id=fx.TASK.target_id)),
                             purpose == rr.ApprovalPurpose.SCOPE)
            for other in (replace(binding, decision_id="old"), replace(binding, revision=100),
                          replace(binding, policy_version=100),
                          replace(binding, candidate=replace(candidate, candidate_id="wrong")),
                          replace(binding, candidate=replace(candidate, candidate_sha="wrong")),
                          replace(binding, candidate=replace(candidate, cycle=1)),
                          replace(binding, candidate=replace(candidate, node=replace(fx.TASK, target_id="other")))):
                self.assertIsNone(store.read_approval(other))
            if purpose == rr.ApprovalPurpose.SCOPE:
                scope = binding
                self.assertIsNone(store.read_approval(replace(binding, purpose=rr.ApprovalPurpose.PATHS,
                                                               repair_paths_digest="a" * 64)))
            else:
                self.assertIsNone(store.read_approval(scope))

    async def test_intent_is_durable_and_compare_and_set(self):
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare()
        case.cli.return_value = case.reply(reviews.initial_pass())
        self.assertEqual((await case.call()).verdict, VerdictKind.PASS)
        state = case.store.get_repair_state(fx.TASK)
        candidate = state.candidate
        intent = rr.MergeIntent(rr.MergePath.TASK, candidate, "refs/heads/task", candidate.candidate_sha,
                                "refs/heads/milestone", candidate.base_sha, candidate.tree_sha)
        facts = rr.ProgressFacts(candidate, ("python check.py",), state.gate_suite, (), ())
        with self.assertRaises(SchemaValidationError):
            case.store.record_merge_intent(state, replace(facts, commands=("unrelated",)), intent)
        self.assertEqual(case.events("merge_intent"), [])
        ready = case.store.record_merge_intent(state, facts, intent)
        self.assertEqual(case.store.get_repair_state(fx.TASK), ready)
        with self.assertRaises(SchemaValidationError):
            case.store.record_merge_intent(state, facts, intent)
        self.assertEqual(case.events("merge_intent"), [asdict(intent)])
        self.assertFalse(case.events("task_passed"))

    async def test_auth_is_bound_to_review_and_cannot_be_replayed_as_retry(self):
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare()
        request = case.sample.request
        key = case.store.open_decision("v1", "general", "M1", fx.TASK.target_id, request.candidate.candidate_sha,
                                       reason="auth_expired", details={"review_id": request.review_id})
        case.store.resolve_decision("v1", "approve", decision_id=key)
        state = case.store.get_repair_state(fx.TASK)
        self.assertEqual(state.approval.purpose, rr.ApprovalPurpose.REVIEW_AUTH)
        self.assertEqual(case.store.read_approval(state.approval), state.approval)
        self.assertIsNone(case.store.read_approval(replace(state.approval, purpose=rr.ApprovalPurpose.REVIEW_RETRY)))
        self.assertIsNone(case.engine._latest_approval("v1", task_id=fx.TASK.target_id))
        self.assertEqual(state.pending.request, request)
        self.assertEqual(case.cli.await_count, 0)

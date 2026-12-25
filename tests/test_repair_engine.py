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

    def test_regression_requires_a_causal_change_in_the_repair(self):
        from tests import test_repair_routing as routing
        from vibebaton.engine import OrchestrationEngine

        rejected = routing.reviewed(routing.initial())
        repaired = routing.repaired(rejected, rr.choose_repair(rejected, routing.routing()))
        for path, reason, expected in (("a.py", "diff removed guard", True),
                                       ("old.py", "diff removed guard", False),
                                       ("a.py", "old defect", False)):
            with self.subTest(path=path, reason=reason):
                item = replace(repaired.rounds[0], changed_paths=(path,))
                state = routing.reviewed(replace(repaired, rounds=(item,)), cause=reason,
                                         message="diff removed guard allowing invalid presets through")
                proof = OrchestrationEngine._task_regression(state)
                self.assertEqual(bool(proof), expected)
                route = replace(routing.routing(), regression=proof)
                self.assertEqual(rr.choose_repair(state, route).reason,
                                 "regression" if expected else "repeated_rejection")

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
        self.assertEqual(case.store.get_run("v1")["status"], "WAITING_HUMAN")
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
        case.store.freeze_merge_branches("v1", "trunk", "dev")
        with self.assertRaises(SchemaValidationError):
            case.store.freeze_merge_branches("v1", "trunk", "trunk")
        case.cli.return_value = case.reply(reviews.initial_pass())
        self.assertEqual((await case.call()).verdict, VerdictKind.PASS)
        state = case.store.get_repair_state(fx.TASK)
        candidate = state.candidate
        intent = rr.MergeIntent(rr.MergePath.TASK, candidate, "refs/heads/task", candidate.candidate_sha,
                                "refs/heads/milestone/v1-m1", candidate.base_sha, candidate.tree_sha)
        facts = rr.ProgressFacts(candidate, ("python check.py",), state.gate_suite, (), ())
        with self.assertRaises(SchemaValidationError):
            case.store.record_merge_intent(state, replace(facts, commands=("unrelated",)), intent)
        self.assertEqual(case.events("merge_intent"), [])
        with self.assertRaises(SchemaValidationError):
            case.store.record_merge_intent(state, facts, replace(intent, target_ref="refs/heads/dev"))
        ready = case.store.record_merge_intent(state, facts, intent)
        self.assertEqual(case.store.get_repair_state(fx.TASK), ready)
        with self.assertRaises(SchemaValidationError):
            case.store.record_merge_intent(state, facts, intent)
        self.assertEqual(case.events("merge_intent"), [asdict(intent)])
        self.assertFalse(case.events("task_passed"))

    async def test_pending_decision_stops_manual_upgrade_and_dispatch_even_without_ledger(self):
        for kind in ("general", "merge_conflict", "task_scope_amendment", "milestone_amendment"):
            with self.subTest(kind=kind):
                case = self.harness(reviews.ReviewIntegrationTests)
                case.prepare(extra=TaskSpec("next", "Next"))
                store = case.store
                task = None if kind == "milestone_amendment" else "next"
                store.open_decision("v1", kind, "M1", task, case.sample.request.candidate.candidate_sha)
                with self.assertRaises(ValueError):
                    store.escalate_task("v1", "next")
                self.assertFalse(store.try_dispatch_task("v1", "next"))
                self.assertFalse(store.get_task("v1", "next")["escalated"])
                self.assertEqual(len(store.list_open_decisions("v1")), 1)

    async def test_no_review_call_no_delivery(self):
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare()
        case.store.freeze_merge_branches("v1", "trunk", "dev")
        case.cli.return_value = case.reply(reviews.initial_pass())
        await case.call()
        state = case.store.get_repair_state(fx.TASK)
        candidate = state.candidate
        intent = rr.MergeIntent(rr.MergePath.TASK, candidate, "refs/heads/task", candidate.candidate_sha,
                                "refs/heads/milestone/v1-m1", candidate.base_sha, candidate.tree_sha)
        facts = rr.ProgressFacts(candidate, ("python check.py",), state.gate_suite, (), ())
        with case.store._connect() as conn:
            conn.execute("DELETE FROM events WHERE kind='role_completed'")
        with self.assertRaises(SchemaValidationError):
            case.store.record_merge_intent(state, facts, intent)

    async def test_same_kind_approval_survives_its_own_policy_change(self):
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare()
        candidate = case.sample.request.candidate
        key = case.store.open_decision("v1", "task_scope_amendment", "M1", fx.TASK.target_id,
                                       candidate.candidate_sha)
        prior = case.store.get_repair_state(fx.TASK).approval
        case.store.resolve_decision("v1", "approve", decision_id=key, auto_approve_same_kind=True)
        after = case.store.get_repair_state(fx.TASK).approval
        self.assertEqual(after.policy_version, prior.policy_version + 1)
        self.assertIsNone(case.store.read_approval(prior))
        self.assertEqual(case.store.read_approval(after), after)
        self.assertIsNotNone(case.engine._latest_approval("v1", task_id=fx.TASK.target_id))

    async def test_policy_change_preserves_other_live_bindings(self):
        from vibebaton.approval_policy import resolve_launch_policy

        for mode in ("consumed", "waiting", "same_kind"):
            with self.subTest(mode=mode):
                case = self.harness(reviews.ReviewIntegrationTests)
                case.prepare(extra=TaskSpec("sibling", "Sibling", reviewer_role="micro_orchestrator"))
                store = case.store
                store.initialize_approval_policy("v1", resolve_launch_policy("interactive", "step_by_step", []))
                first = store.get_repair_state(fx.TASK)
                other = replace(first.node, target_id="sibling")
                candidate = replace(first.candidate, node=other, candidate_id="C18")
                request = rr.ReviewRequest("R18", candidate, "task", (), (), no_commands=True)
                state = rr.NodeState(other, 0, 1, candidate, pending=rr.Pending("review", request))
                store.commit_repair(other, state, expected_revision=None, request_id=None, operation_id="sibling")
                if mode == "waiting":
                    case.cli.side_effect = [case.reply({}), case.reply({})]
                    with self.assertRaises(RunLimitPause):
                        await case.call()
                    key = store.get_repair_state(fx.TASK).pending.decision_id
                else:
                    key = store.open_decision("v1", "task_scope_amendment", "M1", fx.TASK.target_id,
                                              first.candidate.candidate_sha)
                    if mode == "consumed":
                        store.resolve_decision("v1", "approve", decision_id=key)
                old = store.get_repair_state(fx.TASK).approval
                second = store.open_decision("v1", "task_scope_amendment", "M1", other.target_id,
                                             candidate.candidate_sha)
                result = store.resolve_decision("v1", "approve", decision_id=second, auto_approve_same_kind=True)
                self.assertIsNone(store.read_approval(old))
                live = store.get_repair_state(fx.TASK)
                self.assertEqual(live.approval.policy_version, 2)
                self.assertEqual(live.approval.candidate, first.candidate)
                if mode == "waiting":
                    self.assertEqual(result["remaining_open_decisions"], 1)
                    self.assertEqual(live.pending.kind, "review_wait")
                    self.assertIsNone(case.engine._latest_approval("v1", task_id=fx.TASK.target_id))
                    store.resolve_decision("v1", "approve", decision_id=key, expected_policy_version=2)
                    self.assertEqual(store.get_repair_state(fx.TASK).pending.kind, "review")
                else:
                    self.assertEqual(result["remaining_open_decisions"], 0)
                    self.assertEqual(store.read_approval(live.approval), live.approval)
                    self.assertIsNotNone(case.engine._latest_approval("v1", task_id=fx.TASK.target_id))
                self.assertIsNotNone(case.engine._latest_approval("v1", task_id=other.target_id))

    async def test_paths_have_their_own_non_automatic_decision(self):
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare()
        finding = dict(asdict(reviews.A), criterion="AC-11", related_paths=[])
        case.cli.return_value = case.reply(dict(reviews.initial_pass(), verdict="MINOR_FIX", blocking_issues=[finding]))
        await case.call()
        state = case.store.get_repair_state(fx.TASK)
        request = rr.ScopeRequest(rr.RepairBaseline(state.candidate, 1), (
            rr.RepairPath("B001", "ui/new.ts", "create", "Add missing entry"),))
        key = case.store.request_repair_paths(request, "M1")
        binding = case.store.get_repair_state(fx.TASK).approval
        payload = case.store.waiting_decision_payloads("v1")[key]
        self.assertEqual(binding.purpose, rr.ApprovalPurpose.PATHS)
        self.assertEqual(payload["repair_paths_digest"], binding.repair_paths_digest)
        self.assertEqual(payload["repair_paths"]["missing"], [asdict(request.missing[0])])
        self.assertIsNone(case.engine._latest_approval("v1", task_id=fx.TASK.target_id))
        for auto in (True, False):
            with self.assertRaises(ValueError):
                case.store.resolve_decision("v1", "approve", decision_id=key, auto_approve_same_kind=auto)
        self.assertIsNone(case.store.read_approval(binding))
        self.assertEqual(case.store.list_open_decisions("v1")[0]["decision_id"], key)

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


class TaskLoopTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the scheduler's task entry with real Git, SQLite, gates and scripted transport."""

    def prepare(self, *, limit=1, reviewer="milestone_reviewer", command=True, leaf=False):
        from unittest.mock import patch
        from tests import test_repair_scope as scope
        from vibebaton.schemas import MilestoneSpec, PlanDAG
        from vibebaton.config import build_model_catalog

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
        self.git = case.git_command
        self.git("branch", "ms", case.start)
        case.rfc_path.write_text("## Verification & Acceptance Criteria\n1. Restore correct h1.\n")
        case.store.create_run(case.repo, case.rfc_path, run_id="run")
        gate = """python -c "from pathlib import Path; assert '<main>' in Path('web/index.html').read_text()" """
        self.task = TaskSpec("T1", "Heading", domain="backend", reviewer_role=reviewer,
                             verify_cmd=gate.strip() if command is True else command or "", max_review_rejects=limit,
                             max_self_heal=1, allowed_paths=[self.path])
        child = TaskSpec("child", "Dependent", depends_on=["T1"])
        plan = PlanDAG("1", "small", [MilestoneSpec("M1", "Title", tasks=[self.task] if leaf else [self.task, child],
                                                        gate_commands=["verify-all"] if leaf else [])])
        case.store.register_plan("run", plan)
        with case.store._connect() as conn:
            conn.execute("UPDATE milestones SET branch_name='ms' WHERE id='M1'")
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", ('{"repair_contract":1}',))
        case.store.freeze_merge_branches("run", "main", "dev")
        self.args = dict(run_id="run", plan=plan, milestone_id="M1", spec=self.task,
                         milestone_branch="ms", overrides={}, catalog=build_model_catalog(case.engine.cfg, None))
        case.cli.side_effect = self.respond
        self.calls = []
        self.replies = []

    def respond(self, *args, **kw):
        from vibebaton.cli_runner import CLIResult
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
                raw.update(delta_result=result, issue_checks=[
                    dict(id=i.id, result="resolved" if reply == "PASS" else "open", refs=["F1"],
                         evidence="Correct h1" if reply == "PASS" else "Wrong h1") for i in state.unresolved],
                    change_checks=[dict(id=r.id, issue_ids=["B001"], result=result,
                                        evidence="Changes h1" if related else "Unrelated footer")
                                   for r in state.pending.request.evidence if r.kind == "change"])
            elif reply != "PASS":
                raw.update(blocking_issues=[dict(file=self.path, tier="blocking", category="content",
                    line=1, criterion="AC-1", message="Wrong title", suggested_fix="Restore h1",
                    verification="Inspect h1")])
        return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

    wrong = "<main><h1>Wrong</h1></main>"
    right = "<main><h1>Right</h1></main>"

    async def execute(self, replies, success):
        self.replies = list(replies)
        actual = await self.case.engine._execute_task(**self.args)
        self.assertEqual(actual, success, self.case.store.get_task("run", "T1")["last_error"])
        self.assertFalse(self.replies)
        self.assertEqual(len(self.case.events("task_passed")), int(success))
        if success:
            self.assertEqual(self.git("rev-list", "--count", self.case.start + "..ms"), "1")
            self.assertEqual(self.git("show", "ms:" + self.path), self.right)
        else:
            self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
            self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")
        return self.case.store.get_repair_state(self.node)

    async def test_empty_attempt_cannot_inherit_a_gate_write(self):
        from vibebaton.cli_runner import CLIResult

        self.prepare(reviewer=None, command=(
            """python -c "from pathlib import Path; p=Path('web/index.html'); """
            """p.parent.mkdir(exist_ok=True); p.exists() or p.write_text('unearned')" """
        ).strip())
        self.replies = [lambda *_: CLIResult("ok", 0, "done", "", 0, [])]
        self.assertFalse(await self.case.engine._execute_task(**self.args))
        starts = self.case.events("gate_started")
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["candidate"]["candidate_sha"], self.case.start)
        self.assertFalse(self.case.events("task_passed"))
        self.assertEqual(self.git("rev-parse", "ms"), self.case.start)

    async def test_partial_write_never_transfers_to_another_author(self):
        from vibebaton.cli_runner import CLIResult

        def partial(path, state):
            path.parent.mkdir(exist_ok=True)
            path.write_text(self.wrong)
            return CLIResult("error", 1, "", "failed after write", 0, [])

        self.prepare(reviewer=None, command=False)
        self.replies = [partial, self.right, "PASS"]
        self.assertFalse(await self.case.engine._execute_task(**self.args))
        self.assertEqual(self.calls, ["task_execute"])
        self.assertFalse(self.case.events("task_passed"))
        workdir = self.case.store.get_task("run", "T1")["worktree_path"]
        self.assertEqual((Path(workdir) / self.path).read_text(), self.wrong)

    async def test_leaf_scope_review_reuses_candidate_and_records_deferral(self):
        from vibebaton.approval_policy import resolve_launch_policy
        from vibebaton.cli_runner import CLIResult

        self.prepare(leaf=True)
        store = self.case.store
        store.initialize_approval_policy("run", resolve_launch_policy("overnight", "final_gate_only", []))

        def reply(file, state):
            raw = dict(reviews.initial_pass(), target_id="T1", candidate_id=state.candidate.candidate_id,
                       verdict="PASS" if state.reviews else "PLAN_AMENDMENT", summary="Also need stylesheet")
            if len(state.reviews) == 1:
                raw["deferred_items"] = [dict(criterion_ref="AC-1", missing_behavior="Style", suggested_paths=[
                    "styles.css"], verification_hint="Check the stylesheet")]
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        state = await self.execute([self.right, reply, reply], True)
        self.assertEqual(self.calls, ["task_execute", "task_review", "task_scope_review"])
        first, second = state.reviews
        self.assertEqual(first.review.request.candidate, second.review.request.candidate)
        self.assertEqual(first.gate_suite, second.gate_suite)
        self.assertEqual(len(self.case.events("gate_receipt")), 1)
        deferred, = store.open_scope_deferrals("run", "M1")
        self.assertEqual(deferred["commit_sha"], self.git("rev-parse", "ms"))
        self.assertEqual(deferred["items"][0]["suggested_paths"], ["styles.css"])
        self.assertFalse(store.list_open_decisions("run"))

        # Merged with parallel work, it is another candidate. One approval lets that one be reviewed from the start.
        self.prepare(leaf=True)
        self.case.engine.cfg.policies.auto_resolve_merge_conflicts = True
        store = self.case.store
        store.initialize_approval_policy("run", resolve_launch_policy("overnight", "final_gate_only", []))

        def parallel(file, state):
            other = self.case.repo / self.path
            other.parent.mkdir(exist_ok=True)
            other.write_text("parallel")
            self.git("add", self.path)
            self.git("commit", "-qm", "parallel")
            self.case.start = self.git("rev-parse", "HEAD")
            self.git("update-ref", "refs/heads/ms", self.case.start)
            return reply(file, state)

        def resolve(file, state):
            file.write_text(self.right)
            return CLIResult("ok", 0, "resolved", "", 0, [])

        self.replies = [self.right, reply, parallel, resolve]
        self.assertFalse(await self.case.engine._execute_task(**self.args))
        decision, = store.list_open_decisions("run")
        self.assertEqual(decision["decision_kind"], "merge_conflict")
        store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
        await self.execute([resolve, reply], True)

    async def test_conflict_is_reviewed_before_publication(self):
        from vibebaton.cli_runner import CLIResult

        for outcome in ("PASS", "MINOR_FIX", "gate", "PLAN_AMENDMENT", "repaired"):
            with self.subTest(outcome=outcome):
                self.prepare()
                self.case.engine.cfg.policies.auto_resolve_merge_conflicts = True
                observed = []

                def review(file, state):
                    merged = bool(observed)
                    if not merged:
                        parallel = self.case.repo / self.path
                        parallel.parent.mkdir(exist_ok=True)
                        parallel.write_text("parallel")
                        self.git("add", self.path)
                        self.git("commit", "-qm", "parallel")
                        self.git("update-ref", "refs/heads/ms", self.git("rev-parse", "HEAD"), self.case.start)
                        observed.append(self.git("rev-parse", "ms"))
                    self.assertEqual(self.git("rev-parse", "ms"), observed[0])
                    self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")
                    raw = dict(reviews.initial_pass(), target_id="T1", candidate_id=state.candidate.candidate_id,
                               summary="Inspect title")
                    if state.issues:
                        raw.update(delta_result="not_applicable" if merged else "related", issue_checks=[
                            dict(id="B001", result="resolved", refs=["F1"], evidence="Correct h1")])
                    if merged:
                        self.assertIn("parallel", file.read_text())
                        if outcome == "PLAN_AMENDMENT":
                            raw.update(verdict=outcome)
                        if outcome == "MINOR_FIX":
                            raw.update(verdict=outcome, blocking_issues=[dict(file=self.path, tier="blocking",
                                category="content", line=1, criterion="AC-1", message="Wrong title",
                                suggested_fix="Restore h1", verification="Inspect h1")])
                    return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

                def resolve(file, state):
                    file.write_text("broken parallel" if outcome == "gate" else self.right + "parallel")
                    return CLIResult("ok", 0, "resolved", "", 0, [])

                repaired = outcome == "repaired"
                self.replies = [*([self.wrong, "MINOR_FIX"] if repaired else []), self.right, review, resolve]
                self.replies += [] if outcome == "gate" else [review]
                success = await self.case.engine._execute_task(**self.args)
                self.assertEqual(success, repaired or outcome == "PASS", self.case.store.get_task("run", "T1")["last_error"])
                self.assertFalse(self.replies)
                expected = ["task_execute", "task_review", *["task_repair", "task_review"] * repaired, "merge_conflict"]
                self.assertEqual(self.calls, expected if outcome == "gate" else [*expected, "task_review"])
                self.assertEqual(self.case.store.get_repair_state(self.node).repairs_used, int(repaired))
                receipts = self.case.events("gate_receipt")[repaired:]
                self.assertEqual([g["passed"] for g in receipts], [True, outcome != "gate"])
                self.assertNotEqual(receipts[0]["candidate"], receipts[1]["candidate"])
                self.assertEqual(len(self.case.events("task_passed")), int(success))
                if outcome == "PLAN_AMENDMENT":
                    decision, = self.case.store.list_open_decisions("run")
                    self.assertEqual(decision["candidate_sha"], receipts[1]["candidate"]["candidate_sha"])
                    self.assertEqual(decision["decision_kind"], "task_scope_amendment")
                if success:
                    self.assertEqual(self.git("show", "ms:" + self.path), self.right + "parallel")
                    self.assertEqual(self.git("rev-parse", "ms^"), observed[0])
                else:
                    self.assertEqual(self.git("rev-parse", "ms"), observed[0])
                    self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")

    async def test_unverified_completion_and_ready_are_blocked(self):
        self.prepare()
        store = self.case.store
        with self.assertRaises(SchemaValidationError):
            store.complete_task("run", "M1", "T1", actor="human", message="approve", duration_sec=0,
                                self_heals=0, rejects=0, escalated=False, summary="", commit_sha=self.case.start)
        with self.assertRaises(SchemaValidationError):
            store.mark_run_ready("run", self.case.start, "approve")
        self.assertFalse(self.case.events("task_passed"))

    async def test_final_gate_rechecks_delivered_result(self):
        from tests.test_repair_milestones import MilestoneLoopTests
        from vibebaton.cli_runner import CLIResult
        from vibebaton.schemas import RunStatus

        case = MilestoneLoopTests()
        case.enterContext = self.enterContext
        case.prepare()

        def accept(*args, **kwargs):
            state = case.store.get_repair_state(case.node)
            raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id)
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        case.case.cli.side_effect = accept
        self.assertTrue(await case.execute(), case.case.events("milestone_blocked"))
        result = case.git("rev-parse", "dev")
        self.assertNotEqual(result, case.case.start)
        self.assertEqual(case.case.events("milestone_passed")[0]["result_sha"], result)
        with self.assertRaises(SchemaValidationError):
            case.store.mark_run_ready("run", case.case.start, "wrong result")
        self.assertTrue(case.store.mark_run_ready("run", result, "ready"))
        self.assertEqual(case.store.get_run("run")["status"], RunStatus.READY_FOR_FINAL_GATE)
        case.store.require_final_delivery("run", result)
        case.git("update-ref", "refs/heads/dev", case.case.start, result)
        with self.assertRaises(git_ops.GitError):
            case.store.claim_run_execution("run")
        self.assertFalse(case.case.events("final_gate_approved"))

    async def test_expert_title(self):
        for correct in (False, True):
            with self.subTest(correct=correct):
                self.prepare()
                state = await self.execute([self.wrong, "MAJOR_REWORK",
                    self.right if correct else self.wrong + "<footer>Extra</footer>",
                    "PASS" if correct else "MINOR_FIX"], correct)
                self.assertEqual(self.calls, ["task_execute", "task_review", "task_repair", "task_review"])
                self.assertEqual(state.repairs_used, 1)
                self.assertIn(rr.ReviewSource.TAKEOVER, state.duty.sources)
                self.assertEqual(state.duty.takeover_reason, rr.TakeoverReason.MAJOR)
                self.assertEqual(self.case.store.get_task("run", "T1")["current_role"], "critical_executor")
                self.assertEqual(len(self.case.events("merge_intent")), int(correct))
                self.assertEqual([g["passed"] for g in self.case.events("gate_receipt")], [True, True])
                if not correct:
                    self.assertEqual(state.valid_rejects, 2)
                    self.assertEqual(state.unresolved[0].id, "B001")
                    self.assertEqual(state.reviews[-1].review.delta_result, "unrelated")

    async def test_minor_budget_and_correction(self):
        for limit in (0, 2):
            with self.subTest(limit=limit):
                self.prepare(limit=limit, command=False)
                replies = [self.wrong, "MINOR_FIX"]
                if limit:
                    replies += [self.wrong + "partial", "invalid", "MINOR_FIX", self.right, "PASS"]
                state = await self.execute(replies, bool(limit))
                self.assertEqual(state.repairs_used, limit)
                self.assertEqual(self.calls.count("task_repair"), limit)
                self.assertEqual(self.calls.count("task_review"), 4 if limit else 1)
                self.assertEqual(len(self.case.events("task_step_up")), int(bool(limit)))
                self.assertEqual(len(self.case.events("task_review_rejected")), 2 if limit else 1)
                self.assertFalse(self.case.events("gate_receipt"))
                if not limit:
                    self.assertEqual(self.case.events("repair_stopped")[-1]["reason"], "budget_exhausted")

    async def test_manual_same_model_or_lean(self):
        from tests.test_repair_routing import EXPERT
        for manual in (False, True):
            with self.subTest(manual=manual):
                self.prepare(reviewer=None, command=False)
                if manual:
                    self.case.store.escalate_task("run", "T1")
                    self.case.store.log_event("run", "node_model_updated", task_id="T1", payload=dict(
                        node_kind="task", target_id="T1", review_model=EXPERT.provider + ":" + EXPERT.spec))
                state = await self.execute([self.right] + ["PASS"] * manual, True)
                if not manual:
                    self.assertIsNone(state)
                    self.assertEqual(self.calls, ["task_execute"])
                    continue
                self.assertEqual(state.duty.takeover_reason, rr.TakeoverReason.MANUAL)
                self.assertEqual(self.calls, ["task_execute", "task_review"])
                worker, reviewer = self.case.events("role_invoked")
                self.assertNotEqual(worker["call_id"], reviewer["call_id"])
                self.assertEqual(worker["model"], reviewer["model"])
                self.assertEqual(reviewer["role"], "milestone_reviewer")
                self.assertFalse(self.case.events("task_step_up"))

    async def test_missing_reviewer_or_changed_candidate(self):
        from vibebaton.cli_runner import CLIResult

        def dirty(file, state):
            file.write_text("not reviewed")
            raw = dict(reviews.initial_pass(), target_id="T1", candidate_id=state.candidate.candidate_id)
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        for missing in (False, True):
            with self.subTest(missing=missing):
                self.prepare(reviewer=None, command=False)
                self.case.store.escalate_task("run", "T1")
                if missing:
                    del self.case.engine.cfg.roles["milestone_reviewer"]
                state = await self.execute([self.right] if missing else [self.right, dirty], False)
                self.assertFalse(state.reviews)
                self.assertIsNone(state.merge_intent)
                if missing:
                    self.assertEqual(state.pending.kind, "review_wait")
                    self.assertEqual(self.calls, ["task_execute"])

    async def test_scoped_gate_heal_keeps_baseline(self):
        self.prepare()
        state = await self.execute([self.wrong, "MAJOR_REWORK", "missing main", self.right, "PASS"], True)
        self.assertEqual(self.calls, ["task_execute", "task_review", "task_repair", "task_repair", "task_review"])
        self.assertEqual(self.case.store.get_task("run", "T1")["self_heal_count"], 1)
        self.assertEqual(state.repairs_used, 1)
        self.assertEqual(len(state.rounds[0].attempts), 2)
        self.assertEqual([g["passed"] for g in self.case.events("gate_receipt")], [True, False, True])
        failed, fixed = self.case.events("repair_scope_checked")
        self.assertEqual(failed["baseline"], fixed["baseline"])
        for call in self.case.events("role_invoked"):
            if call["purpose"] == "task_repair":
                path = self.case.engine._runtime_dir("run") / "prompts" / (call["artifact_key"] + ".md")
                prompt = path.read_text("utf8")
                for phrase in ("B001", "Restore correct h1.", self.path, state.rounds[0].input_candidate.candidate_id):
                    self.assertIn(phrase, prompt)

    async def test_unplanned_takeovers(self):
        from tests.test_repair_routing import WORKER
        from vibebaton.cli_runner import CLIResult

        def forbidden(file, state):
            (file.parent.parent / "outside.txt").write_text("forbidden")
            return CLIResult("ok", 0, "done", "", 0, [])

        def failed(file, state):
            return CLIResult("error", 1, "", "failed", 0, [])

        for cause, first in ((rr.TakeoverReason.PATH, forbidden), (rr.TakeoverReason.EXECUTION, failed),
                             (rr.TakeoverReason.GATE, "missing main")):
            with self.subTest(cause=cause):
                self.prepare(reviewer=None)
                self.task.max_self_heal = 0
                self.args["overrides"] = {WORKER.role: WORKER.provider + ":" + WORKER.spec}
                state = await self.execute([first, self.right, "PASS"], True)
                self.assertEqual(self.calls, ["task_execute", "task_execute", "task_review"])
                self.assertEqual(state.duty.takeover_reason, cause)
                self.assertEqual((state.valid_rejects, state.repairs_used), (0, 0))
                self.assertEqual(self.git("diff", "--name-only", self.case.start, "ms"), self.path)
                self.assertEqual(state.gate_suite.candidate, state.reviews[-1].review.request.candidate)
                self.assertEqual([g["passed"] for g in self.case.events("gate_receipt")],
                                 [False, True] if cause == rr.TakeoverReason.GATE else [True])

    async def test_scene_rejection_blocks_scheduler(self):
        from tests.test_repair_routing import EXPERT, BACKUP
        self.prepare(reviewer=None, command=False, limit=0)
        self.task.assignee_role = EXPERT.role
        self.task.tier = TaskTier.CRITICAL
        self.case.store.update_task("run", "T1", spec_json=json.dumps(self.task.to_dict()))
        slot = BACKUP.provider + ":" + BACKUP.spec
        self.case.store.log_event("run", "guided_launch_selection",
                                  payload={"scenes": {"table": {"backend_core": {"review": [slot]}}}})
        self.replies = [self.wrong, "MINOR_FIX"]
        args = {k: v for k, v in self.args.items() if k not in ("spec", "milestone_id")}
        self.assertFalse(await self.case.engine._execute_milestone(
            **args, milestone=args["plan"].milestones[0], dev_branch="dev", rfc_text=""))
        state = self.case.store.get_repair_state(self.node)
        self.assertEqual((state.valid_rejects, state.repairs_used), (1, 0))
        self.assertEqual((state.duty.scene_domain, state.duty.scene_slot), ("backend", (slot,)))
        self.assertEqual(self.calls, ["task_execute", "task_review"])
        self.assertFalse(self.case.events("task_scene_review_unresolved"))
        self.assertEqual(self.case.store.get_task("run", "child")["attempts"], 0)
        self.assertEqual(self.git("rev-parse", "ms"), self.case.start)

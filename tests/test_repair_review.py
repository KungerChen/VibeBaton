"""Scripted v1 reviews with immutable fixtures and an isolated SQLite engine harness."""
import hashlib
import json
import sys
import subprocess
import unittest
from unittest.mock import patch
from dataclasses import asdict, replace
from pathlib import Path

from tests.repair_fixtures import A, B, C, TASK, awaiting_review, initial_review
from vibebaton.review_repair import (
    CandidateEvidence, Coverage, CriterionRef, EvidenceRef, IssueImpact, IssueStatus,
    NodeKey, Pending, Review, ReviewContext, ReviewDispatch, ReviewInvalid, apply_review,
    compatibility_projection, decode_state, select_required_issues, validate_review,
)
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton.cli_runner import CLIResult, parse_cli_output_and_usage
from vibebaton.config import FallbackTarget, ProviderConfig, RoleConfig
from vibebaton.evidence import ReviewSample, index_gate_suite, record_gate_started, record_gate_receipts
from vibebaton.review_repair import ValidationRound
from vibebaton.gates import GateCommandResult
from vibebaton.schemas import (
    CriterionBinding, MilestoneSpec, PlanDAG, RunLimitPause, SchemaValidationError, TaskSpec, VerdictKind,
)

TASK_TEMPLATE = Path(__file__).resolve().parents[1] / "prompts/repair_v1_task_review.md"
CRITERIA = tuple(CriterionRef(f.criterion, "f" * 64, n, f.suggested_fix)
                 for n, f in enumerate((A, B, C), 11))
COVERAGE = Coverage(CRITERIA[0], "python -m unittest test_preserve_A")


def scripted_context(previous=None, *, number=17, node=TASK, tasks=(), impacts=None,
                     blocks=1, suspicious=("H1",), correction=0):
    state = awaiting_review(number, previous, node=node)
    suite = replace(state.gate_suite, receipt_ids=("G1",))
    refs = tuple(EvidenceRef(f"H{i}", "change", f"C{number}/diff/{i}") for i in range(1, blocks + 1))
    refs += (EvidenceRef("G1", "gate", f"C{number}/gate/1"), EvidenceRef("F1", "file", f"C{number}/src"))
    evidence = CandidateEvidence(state.candidate, refs, suite, {"G1": COVERAGE}, bool(blocks), suspicious)
    state = replace(state, gate_suite=suite)
    selection = select_required_issues(state, evidence, impacts or {}, tasks)
    request = replace(state.pending.request, evidence=refs, required_issue_ids=selection.required_issue_ids,
                      reused=selection.reused, correction=correction)
    state = replace(state, pending=Pending("review", request))
    return ReviewContext(state, request, "task_reviewer", f"raw-{number}", CRITERIA, evidence, impacts or {}, tasks)


def c17_context(**kwargs):
    first = awaiting_review(16)
    return scripted_context(apply_review(first, initial_review(first)), **kwargs)


def golden_review():
    return {
        "target_id": "M1-T05", "candidate_id": "C17", "verdict": "MINOR_FIX",
        "summary": "内置预设已能升级，外部预设仍会被覆盖。",
        "blocking_issues": [], "delta_result": "related",
        "issue_checks": [
            {"id": "B001", "result": "resolved", "refs": ["H1", "G1"],
             "evidence": "H1 保留内置代表型号的解析，内置预设用例通过。"},
            {"id": "B002", "result": "open", "refs": ["H1"],
             "evidence": "H1 的条件没有判断来源，外部副本仍进入升级路径。"},
        ],
        "change_checks": [
            {"id": "H1", "issue_ids": ["B001", "B002"], "result": "related",
             "evidence": "该条件决定两类预设的解析。"}
        ],
        "nitpicks": [],
    }


def initial_pass():
    return dict(golden_review(), verdict="PASS", summary="Both presets preserved", delta_result="not_applicable",
                issue_checks=[], change_checks=[])


class RepairReviewTests(unittest.TestCase):
    def accept(self, raw, ctx):
        review = validate_review(raw, ctx)
        self.assertIsInstance(review, Review)
        result = apply_review(ctx.state, review)
        self.assertEqual(decode_state(json.dumps(asdict(result))), result)
        return result

    def invalid(self, raw, ctx, action="correct"):
        before = asdict(ctx.state)
        error = validate_review(raw, ctx)
        self.assertIsInstance(error, ReviewInvalid)
        self.assertEqual(error.action, action)
        self.assertEqual(before, asdict(ctx.state))
        return error.error

    def test_pass_with_escalation_reason_requires_correction(self):
        self.invalid(dict(initial_pass(), escalate_reason="Change approved scope"),
                     scripted_context(blocks=0, suspicious=()))

    def test_duplicate_review_fields(self):
        for key, value in (("blocking_issues", "[{}]"), ("verdict", '"MINOR_FIX"'),
                           ("issue_checks", "[{}]"), ("result", '"open"')):
            with self.subTest(key=key):
                nested = key == "result"
                raw = json.dumps(golden_review() if nested else initial_pass())
                ctx = c17_context() if nested else scripted_context(blocks=0, suspicious=())
                self.accept(raw, ctx)
                raw = raw.replace(f'"{key}":', f'"{key}": {value}, "{key}":', 1)
                self.invalid(raw, ctx)

    def test_golden_review(self):
        ctx = c17_context()
        state = self.accept(json.dumps(golden_review()), ctx)
        self.assertEqual(state.valid_rejects, 2)
        self.assertEqual([i.id for i in state.unresolved], ["B002"])
        self.assertEqual(state.reviews[-1].review.change_checks[0].id, "H1")
        self.assertEqual(compatibility_projection(state)["blocking_issues"][0]["message"], B.message)
        self.assertEqual(ctx.state.valid_rejects, 1)

    def test_required_fields_identity_and_correction(self):
        raw = golden_review()
        ctx = c17_context()
        for key in raw.keys() - {"nitpicks"}:
            with self.subTest(key=key):
                self.invalid({k: v for k, v in raw.items() if k != key}, ctx)
                self.invalid(dict(raw, **{key: {}}), ctx)
        for field, value in (("candidate_id", "C16"), ("target_id", "M1"), ("review_id", "R0"),
                             ("repair_contract", True), ("verdict", "ok"), ("summary", " ")):
            self.invalid(dict(raw, **{field: value}), ctx)
        self.invalid("{broken", ctx)
        self.invalid(json.dumps([raw]), ctx)
        self.invalid(dict(raw, confidence=True), ctx)
        self.invalid("{broken", c17_context(correction=1), "wait")
        self.invalid(raw, replace(ctx, request=replace(ctx.request, review_id="other")), "discard")
        self.accept(raw, c17_context(correction=1))

    def test_checks_history_and_refs(self):
        raw = golden_review()
        ctx = c17_context()
        a, b = raw["issue_checks"]
        for checks in ([a], [a, b, b], [a, dict(b, id="B999")], [a, dict(b, result="reopened")],
                       [a, dict(b, refs=[])], [a, dict(b, refs=["G16"])], [a, dict(b, evidence=" ")]):
            self.invalid(dict(raw, issue_checks=checks), ctx)
        duplicate = dict(asdict(A), related_paths=[], line=42, message="Preset  A is overwritten")
        self.assertIn("B001", self.invalid(dict(raw, blocking_issues=[duplicate]), ctx))
        self.accept(dict(raw, blocking_issues=[dict(duplicate, message="Different failure")]), ctx)
        raw["blocking_issues"] = [{"message": "rename", "tier": "suggestion"}]
        self.assertEqual(self.accept(raw, ctx).reviews[-1].effective_verdict, VerdictKind.MINOR_FIX)
        self.assertIn("B002", self.invalid(dict(raw, verdict="PASS"), ctx))

    def test_new_blockers_tiers_and_amendment(self):
        ctx = scripted_context(blocks=0, suspicious=())
        raw = initial_pass()
        self.accept(raw, ctx)
        reject = dict(raw, verdict="MAJOR_REWORK")
        self.invalid(reject, ctx)
        self.invalid(dict(reject, escalate_reason="upgrade"), ctx)
        for tier in ("suggestion", "known_limitation"):
            item = {"message": "extra", "tier": tier}
            result = self.accept(dict(reject, blocking_issues=[item]), ctx)
            self.assertEqual(result.reviews[-1].effective_verdict, VerdictKind.PASS)
            self.assertTrue(result.reviews[-1].downgrade_reason)
            self.invalid(dict(reject, blocking_issues=[item], escalate_reason="upgrade"), ctx)
        blocker = dict(asdict(A), tier="unknown", related_paths=[{"path": "tests/a.py", "reason": "test"}])
        self.invalid(dict(raw, blocking_issues=[blocker]), ctx)
        for field in ("file", "category", "message", "criterion", "line", "verification", "suggested_fix"):
            self.invalid(dict(reject, blocking_issues=[{k: v for k, v in blocker.items() if k != field}]), ctx)
        for bad in ({"file": "../a"}, {"line": True}, {"related_paths": [{}]}, {"criterion": "AC99"}):
            self.invalid(dict(reject, blocking_issues=[blocker | bad]), ctx)
        del blocker["tier"]
        for bad_path in ("src/a|b.py", "tests/b<.py", "src/a\\nb.py", "src/CON.txt", "src/dir./x"):
            for bad in (dict(file=bad_path), dict(related_paths=[dict(path=bad_path, reason="test")])):
                self.invalid(dict(reject, blocking_issues=[blocker | bad]), ctx)
        result = self.accept(dict(reject, blocking_issues=[blocker, blocker, dict(asdict(B), related_paths=[])]), ctx)
        self.assertEqual((len(result.issues), result.valid_rejects), (2, 1))
        amend = dict(target_id=TASK.target_id, candidate_id="C17", verdict="PLAN_AMENDMENT")
        ctx = c17_context()
        self.invalid(amend, ctx)
        amend["summary"] = "Need authorization to change external file format"
        self.assertEqual(self.accept(amend, ctx).issues, ctx.state.issues)
        self.invalid(dict(amend, issue_checks=golden_review()["issue_checks"]), ctx)


    def test_delta_and_original_index(self):
        raw = golden_review()
        ctx = c17_context(blocks=50, suspicious=())
        self.accept(dict(raw, change_checks=[]), ctx)
        ctx = c17_context(blocks=50, suspicious=("H1",))
        h = raw["change_checks"][0]
        for checks in ([], [h, h], [dict(h, id="H51")], [dict(h, issue_ids=[])],
                       [dict(h, evidence="")], [dict(h, result="unrelated")]):
            self.invalid(dict(raw, change_checks=checks), ctx)
        raw.update(delta_result="unrelated", blocking_issues=[
            {"message": "rename", "tier": "suggestion"}, dict(asdict(C), related_paths=[])])
        for index in (0, True, -1, 2):
            self.invalid(dict(raw, change_checks=[dict(h, result="unrelated", new_issue_index=index)]), ctx)
        raw["change_checks"] = [dict(h, result="unrelated", issue_ids=[], new_issue_index=1)]
        self.accept(raw, ctx)
        self.invalid(dict(raw, verdict="PASS"), ctx)

    def test_manual_resolution_cannot_become_retrospective_coverage(self):
        for with_receipt in (False, True):
            ctx = replace(c17_context(), bindings=())
            raw = golden_review()
            if not with_receipt:
                raw["issue_checks"][0]["refs"] = ["H1"]
            closed = self.accept(raw, ctx)
            impact = IssueImpact(False, COVERAGE, "G1")
            later = scripted_context(closed, number=18, impacts={"B001": impact})
            self.assertIn("B001", later.request.required_issue_ids)

    def test_duplicate_keeps_all_related_paths(self):
        from vibebaton.review_repair import RelatedPath
        state = awaiting_review()
        review = initial_review(state)
        first = replace(A, related_paths=(RelatedPath("lib/a.py", "caller"),))
        second = replace(A, related_paths=(RelatedPath("lib/b.py", "callee"),))
        merged = apply_review(state, replace(review, blocking_issues=(first, second, first, B)))
        self.assertEqual(len(merged.issues), 2)
        self.assertEqual(merged.issues[0].finding.related_paths, first.related_paths + second.related_paths)

    def test_sealed_paths_override_negative_impact(self):
        from vibebaton.review_repair import RelatedPath, RepairRound
        state = self.accept(golden_review(), c17_context())
        first, *rest = state.issues
        finding = replace(first.finding, related_paths=(RelatedPath("lib/dep.py", "used by A"),))
        state = replace(state, issues=(replace(first, finding=finding), *rest))
        proof = IssueImpact(False, COVERAGE, "G1")
        ctx = scripted_context(state, number=18, impacts={"B001": proof})
        for path, required in ((finding.file, True), ("lib/dep.py", True), ("other.py", False)):
            with self.subTest(path=path):
                repair = RepairRound(1, "R17", state.candidate, ("B002",), (path,), "worker", "charged",
                                     output_candidate=ctx.state.candidate, changed_paths=(path,))
                checked = replace(ctx.state, rounds=(repair,))
                selected = select_required_issues(checked, ctx.evidence, ctx.impacts)
                self.assertEqual("B001" in selected.required_issue_ids, required)

    def test_reuse_requires_matching_coverage_and_no_impact(self):
        state = self.accept(golden_review(), c17_context())
        proof = IssueImpact(False, COVERAGE, "G1")
        def next_context(impact):
            return scripted_context(state, number=18, impacts={"B001": impact, "B002": impact})
        for impact in (IssueImpact(), replace(proof, affected=True), replace(proof, affected=None),
                       replace(proof, receipt_id="G2"), replace(proof, previous=None),
                       replace(proof, previous=replace(COVERAGE, command="different")),
                       replace(proof, previous=replace(COVERAGE, criterion=CRITERIA[1]))):
            self.assertEqual(next_context(impact).request.required_issue_ids, ("B001", "B002"))
        ctx = next_context(proof)
        binding = CriterionBinding(COVERAGE.criterion.id, 11, COVERAGE.criterion.text,
                                   [COVERAGE.command], "human_confirmed", True)
        for bindings in ((), (replace(binding, confirmed=False),), (replace(binding, gate_commands=["new"]),)):
            selection = select_required_issues(ctx.state, ctx.evidence, ctx.impacts, bindings=bindings)
            self.assertEqual(selection.required_issue_ids, ("B001", "B002"))
        self.assertEqual(select_required_issues(ctx.state, ctx.evidence, ctx.impacts,
                                                bindings=(binding,)).reused, (("B001", "G1"),))
        stale = replace(ctx.evidence, gate_suite=state.gate_suite)
        failed = replace(ctx.evidence, gate_suite=replace(ctx.state.gate_suite, passed=False))
        for evidence in (stale, failed, replace(ctx.evidence, refs=())):
            self.assertEqual(select_required_issues(ctx.state, evidence, ctx.impacts).required_issue_ids,
                             ("B001", "B002"))
        self.assertEqual(ctx.request.reused, (("B001", "G1"),))
        self.assertEqual(ctx.request.required_issue_ids, ("B002",))
        raw = dict(golden_review(), candidate_id="C18", verdict="PASS")
        a, b = raw["issue_checks"]
        b["result"] = "resolved"
        self.accept(dict(raw, issue_checks=[b]), ctx)
        a["result"] = "reopened"
        self.invalid(raw, ctx)
        state = self.accept(dict(raw, verdict="MINOR_FIX"), ctx)
        self.assertEqual(state.issues[0].status, IssueStatus.REOPENED)

    def test_milestone_qualifies_each_task_and_preserves_history(self):
        first = c17_context().state
        other = awaiting_review(node=replace(TASK, target_id="M1-T06"))
        second = apply_review(other, initial_review(other))
        ctx = scripted_context(node=NodeKey(TASK.run_id, "milestone", "M1"), tasks=(first, second),
                               blocks=0, suspicious=())
        ids = ctx.request.required_issue_ids
        self.assertEqual(len(set(ids)), 4)
        checks = [dict(id=k, result="open", refs=["F1"], evidence="Still replaced") for k in ids]
        result = self.accept(dict(initial_pass(), target_id="M1", verdict="MAJOR_REWORK", issue_checks=checks), ctx)
        self.assertEqual(tuple(i.source_id for i in result.issues), ids)
        self.assertEqual(len(first.issues), 2)
        self.assertEqual([i.history[-1].disposition for i in result.issues], ["persistent"] * 4)

    def test_scope_and_milestone_checks_are_independent(self):
        ctx = replace(scripted_context(blocks=0, suspicious=()), scope_review=True)
        item = dict(criterion_ref="AC11", missing_behavior="Integration", suggested_paths=["src/a.py"],
                    verification_hint="test integration")
        raw = dict(initial_pass(), deferred_items=[item])
        self.accept(raw, ctx)
        self.invalid(dict(raw, deferred_items=[{}]), ctx)
        self.invalid(raw, replace(ctx, scope_review=False))
        task = self.accept(golden_review(), c17_context())
        node = NodeKey(TASK.run_id, "milestone", "M1")
        ctx = replace(scripted_context(node=node, tasks=(task,), blocks=0, suspicious=()), deferral_ids=("D1",))
        ids = ctx.request.required_issue_ids
        self.assertEqual(ids, ("task/M1-T05/B001", "task/M1-T05/B002"))
        checks = [dict(id=k, result="resolved", refs=["F1"], evidence="Both paths preserved") for k in ids]
        raw = dict(initial_pass(), target_id="M1", issue_checks=checks, resolved_deferral_ids=["D1"])
        self.accept(raw, ctx)
        self.invalid(dict(raw, issue_checks=checks[:1]), ctx)
        for values in ([], ["D1", "D1"], [ids[0]]):
            self.invalid(dict(raw, resolved_deferral_ids=values), ctx)
        checks[0]["result"] = "reopened"
        raw.update(verdict="MINOR_FIX", resolved_deferral_ids=[])
        linked = self.accept(raw, ctx)
        self.assertEqual(linked.issues[0].source_id, ids[0])
        ctx = scripted_context(linked, number=18, tasks=(task,), blocks=0, suspicious=())
        checks.append(dict(checks[0], id="milestone/M1/B001", result="open"))
        self.assertEqual(len(self.accept(dict(raw, candidate_id="C18"), ctx).issues), 1)

    def test_task_template_contract(self):
        template = TASK_TEMPLATE.read_text(encoding="utf-8")
        for field in (*golden_review(), "required_issue_ids", "new_issue_index", "PLAN_AMENDMENT",
                      "resolved", "reopened", "known_limitation", "repair_contract=1"):
            self.assertIn(field, template)
        self.assertIn("PASS requires all prior issues closed", template)
        self.assertNotIn("_REVIEW_TIER_RULES", template)


class ReviewIntegrationTests(EngineHarness):
    def prepare(self, kind="task", *, extra=None, no_gate=False, real_tree=None):
        self.rfc_path.write_text("x" * 4000 + "\n## Verification & Acceptance Criteria\n11. Preserve A\n")
        digest = hashlib.sha256(self.rfc_path.read_bytes()).hexdigest()
        self.store.create_run(self.repo, self.rfc_path, run_id="v1")
        task = TaskSpec(TASK.target_id, "Task", allowed_paths=["src/a.py"], verify_cmd="python check.py")
        milestone = MilestoneSpec("M1", "Integration", tasks=[task, extra] if extra else [task],
                                  gate_commands=[] if no_gate else ["python check.py"])
        self.store.register_plan("v1", PlanDAG("1", "small", [milestone]))
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", ('{"repair_contract":1}',))
        self.rfc_path.write_text("changed after launch")
        final = kind == "milestone"
        if final:
            self.store.commit_repair(TASK, awaiting_review(), expected_revision=None,
                                     operation_id="child", request_id=None)
        self.node = NodeKey("v1", "milestone", "M1") if final else TASK
        state = awaiting_review(17, node=self.node)
        candidate = state.candidate
        if not real_tree:
            self.enterContext(patch.object(self.engine, "_review_workspace", return_value="## main"))
            # The in-memory transport harness has no Git checkout. Only stand in
            # for the physical identity, preserving all manifest and log checks.
            self.enterContext(patch("vibebaton.evidence.check_gate_candidate",
                                    side_effect=lambda c, root: c.tree_sha + ":" + str(root)))
        if real_tree:
            from vibebaton.git_ops import resolve_ref_sha
            head = resolve_ref_sha(real_tree, "HEAD")
            candidate = replace(candidate, base_sha=head, candidate_sha=head,
                                tree_sha=subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"],
                                                                 cwd=real_tree, text=True).strip())
            state = replace(state, candidate=candidate, gate_suite=replace(state.gate_suite, candidate=candidate),
                            pending=Pending("review", replace(state.pending.request, candidate=candidate)))
        self.git["resolve_ref_sha"].return_value = candidate.candidate_sha
        workdir = real_tree or self.repo
        if no_gate:
            state = replace(state, gate_suite=None)
        else:
            gate = GateCommandResult("python check.py", True, 0, "passed", "", 1)
            validation = ValidationRound(candidate, state.gate_suite.gate_suite_id, (gate.command,))
            record_gate_started(self.store, validation, 1, 1, gate.command, workdir=workdir, timeout_sec=30)
            record_gate_receipts(self.store, "v1", self.node.node_kind, self.node.target_id, [gate],
                                 validation=validation, workdir=workdir)
            index = index_gate_suite(validation, self.store.get_events("v1", limit=-1), workdir=workdir)
            state = replace(state, gate_suite=index.suite)
        artifacts = {"F1": "src/a.py\npreserve()", "H1": "+preserve()"}
        refs = tuple(EvidenceRef(key, category, f"{candidate.tree_sha}/{category}/"
                                 + hashlib.sha256(artifacts[key].encode()).hexdigest())
                     for key, category in (("F1", "file"), ("H1", "change")))
        if not no_gate:
            refs += index.refs
        evidence = CandidateEvidence(candidate, refs, state.gate_suite, {})
        request = replace(state.pending.request, review_kind=kind, evidence=refs, no_commands=no_gate)
        state = replace(state, pending=Pending("review", request))
        self.store.commit_repair(self.node, state, expected_revision=None, operation_id="start", request_id=None)
        self.sample = ReviewSample(request, milestone if final else task, digest, evidence, artifacts, 50000,
                                   workdir=workdir)
        cfg = self.engine.cfg
        (self.repo / "prompts").mkdir()
        (self.repo / "legacy.md").write_text("conflicting template")
        cfg.providers["main"] = ProviderConfig("main", command=[sys.executable, "-c", "print(42)", "{model}"])
        cfg.roles["milestone_reviewer"] = RoleConfig("milestone_reviewer", "main", "model", "legacy.md")
        self.args = dict(run_id="v1", target_id=self.node.target_id, task_id=None if final else TASK.target_id,
                         milestone_id="M1", context_title="test", acceptance_criteria=[], diff_text="legacy",
                         policy_scope_note="Review scope" if kind == "scope_review" else None, workdir=self.repo,
                         artifact_key="review", overrides={}, reviewer_role="milestone_reviewer", cfg=cfg)

    def events(self, kind):
        return [json.loads(e["payload_json"]) for e in self.store.get_events("v1") if e["kind"] == kind]

    def call(self):
        return self.engine._run_review(**self.args, review_sample=self.sample)

    def reply(self, raw):
        return CLIResult("ok", 0, json.dumps(raw), "", 1, [])

    async def exhausted(self, kind):
        self.prepare(kind)
        self.cli.side_effect = [self.reply({}), self.reply(dict(initial_pass(), candidate_id="wrong"))]
        with self.assertRaises(RunLimitPause):
            await self.call()
        state = self.store.get_repair_state(self.node)
        self.assertEqual((state.valid_rejects, state.repairs_used, state.rounds, state.reviews), (0, 0, (), ()))
        self.assertEqual([e["action"] for e in self.events("review_invalid")], ["correct", "wait"])
        calls = self.events("role_invoked")
        self.assertEqual([(c["review_kind"], c["correction"]) for c in calls], [(kind, 0), (kind, 1)])
        prompts = [(self.engine._runtime_dir("v1") / "prompts" / (c["artifact_key"] + ".md")).read_text(
            encoding="utf-8") for c in calls]
        self.assertTrue(all("Preserve A" in p and "python check.py" in p for p in prompts))
        self.assertFalse(any("conflicting template" in p for p in prompts))
        self.assertEqual(calls[0]["context_hash"], calls[1]["context_hash"])
        self.assertIn("correction_errors", prompts[1])
        decision, = self.store.list_open_decisions("v1")
        self.assertEqual((decision["decision_kind"], decision["decision_id"]), ("general", state.pending.decision_id))
        with self.assertRaises(SchemaValidationError):
            await self.call()
        self.assertEqual(self.cli.await_count, 2)

    async def test_task_wait_and_approved_rereview(self):
        await self.exhausted("task")
        with self.assertRaises(ValueError):
            self.store.resolve_decision("v1", "revise")
        self.store.resolve_decision("v1", "approve")
        self.assertFalse(self.store.try_dispatch_task("v1", TASK.target_id))
        self.assertEqual(self.store.get_task("v1", TASK.target_id)["status"], "REVIEWING")
        request = self.store.get_repair_state(TASK).pending.request
        self.assertNotEqual(request.review_id, self.sample.request.review_id)
        self.sample = replace(self.sample, request=request)
        self.cli.side_effect = [self.reply(initial_pass())]
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)

    async def test_scene_wait(self):
        await self.exhausted("scene_core_review")
        self.store.resolve_decision("v1", "reject")
        self.assertEqual(self.store.get_run("v1")["status"], "PAUSED")
        self.assertEqual(self.store.get_repair_state(TASK).pending.kind, "review_wait")

    async def test_scope_wait(self):
        await self.exhausted("scope_review")

    async def test_milestone_wait(self):
        await self.exhausted("milestone")

    async def test_milestone_deferral_and_actor(self):
        self.prepare("milestone")
        self.store.log_event("v1", "scope_deferred", milestone_id="M1", payload={"deferral_id": "D1"})
        raw = dict(initial_pass(), target_id="M1", reviewer="forged")
        self.cli.side_effect = [self.reply(raw), self.reply(dict(raw, resolved_deferral_ids=["D1"]))]
        verdict = await self.call()
        self.assertEqual((verdict.verdict, verdict.reviewer), (VerdictKind.PASS, "main:model"))
        accepted, = self.store.get_repair_state(self.node).reviews
        self.assertEqual(accepted.review.artifact_key, self.events("role_completed")[-1]["artifact_key"])
        self.assertEqual(accepted.review.resolved_deferral_ids, ("D1",))

    async def test_pause_before_correction(self):
        self.prepare()
        def pause(*args, **kwargs):
            self.store.pause_run("v1")
            return self.reply({})
        self.cli.side_effect = pause
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(self.cli.await_count, 1)
        self.assertEqual(self.store.get_repair_state(TASK).pending.request.correction, 1)

        key = self.events("role_invoked")[0]["artifact_key"]
        (self.engine._runtime_dir("v1") / "prompts" / f"{key}.template").write_bytes(b"changed")
        self.store.resume_run("v1")
        self.sample = replace(self.sample, request=self.store.get_repair_state(TASK).pending.request)
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(self.cli.await_count, 1)
        self.assertEqual(self.store.get_repair_state(TASK).pending.kind, "review_wait")

    async def test_late_invalid_reply_cannot_correct_superseded_request(self):
        self.prepare()

        def supersede(*args, **kwargs):
            request = replace(self.sample.request, review_id="next")
            self.store.commit_repair(TASK, ReviewDispatch(request, self.sample.evidence.gate_suite),
                                     operation_id="next", expected_revision=0, request_id="R17")
            return self.reply({})

        self.cli.side_effect = supersede
        with self.assertRaisesRegex(SchemaValidationError, "stale"):
            await self.call()
        self.assertEqual(self.cli.await_count, 1)
        self.assertEqual(len(self.events("repair_result_discarded")), 1)
        self.assertFalse(self.events("review_invalid"))
        self.assertEqual(self.store.get_repair_state(TASK).pending.request.review_id, "next")

    async def test_candidate_changed_before_correction(self):
        self.prepare()
        sha = self.sample.request.candidate.candidate_sha
        self.git["resolve_ref_sha"].side_effect = [sha, sha, "f" * 40]
        self.cli.side_effect = [self.reply({})]
        with self.assertRaisesRegex(SchemaValidationError, "candidate changed"):
            await self.call()
        self.assertEqual(len(self.events("role_invoked")), 1)
        self.assertFalse(self.events("review_issues_updated"))

    async def test_corrected_rejection_is_accepted_once(self):
        self.prepare()
        finding = dict(asdict(A), criterion="AC-11", related_paths=[])
        raw = dict(initial_pass(), verdict="MINOR_FIX", blocking_issues=[finding], reviewer="worker")
        self.cli.side_effect = [self.reply({}), self.reply(raw)]
        verdict = await self.call()
        self.assertEqual(verdict.blocking_issues[0].message, A.message)
        state = self.store.get_repair_state(TASK)
        self.assertEqual((state.valid_rejects, state.repairs_used), (1, 0))
        accepted, = state.reviews
        self.assertEqual(accepted.review.request.correction, 1)
        self.store.commit_repair(TASK, accepted.review, operation_id="redelivery",
                                 expected_revision=1, request_id="R17")
        self.assertEqual(len(self.events("review_issues_updated")), 1)
        self.assertEqual(self.store.get_repair_state(TASK), state)
        projection = json.loads(self.store.get_task("v1", TASK.target_id)["last_review_json"])
        self.assertEqual(projection["blocking_issues"][0]["id"], "B001")

    async def test_scope_cannot_defer_within_whitelist(self):
        self.prepare("scope_review")
        self.args["allowed_paths"] = ["src/a.py", "b.py"]
        item = dict(criterion_ref="AC-11", missing_behavior="Integration", suggested_paths=["b.py"],
                    verification_hint="test integration")
        self.cli.side_effect = [self.reply(dict(initial_pass(), deferred_items=[item])),
                                self.reply(dict(initial_pass(), deferred_items=[dict(item, suggested_paths=["ui/[id].tsx"])]))]
        verdict = await self.call()
        self.assertEqual(verdict.deferred_items[0].suggested_paths, ["ui/[id].tsx"])
        for call in self.cli.await_args_list:
            self.assertIn('"b.py"', call.kwargs["prompt"])
        self.assertEqual(len(self.events("review_invalid")), 1)

    async def test_scope_summary_and_mixed_refs(self):
        self.prepare("scope_review")
        item = dict(criterion_ref="AC-11", missing_behavior="Integration", suggested_paths=["b.py"],
                    verification_hint="test integration")
        invalid = dict(initial_pass(), summary="Scope deferred: UNKNOWN | Missing | Check")
        valid = dict(initial_pass(), summary="Scope deferred: AC-11 | Missing | Check")
        self.cli.side_effect = [self.reply(dict(invalid, deferred_items=[item])),
                                self.reply(dict(valid, deferred_items=[item]))]
        verdict = await self.call()
        self.assertEqual(len(self.events("review_invalid")), 1)
        self.assertEqual([i.suggested_paths for i in verdict.deferred_items], [["b.py"], []])
        self.assertEqual(tuple(verdict.deferred_items), self.store.get_repair_state(TASK).reviews[-1].review.deferred_items)

    async def test_scope_summary_only(self):
        self.prepare("scope_review")
        self.cli.side_effect = [self.reply(dict(initial_pass(), deferred_items=[],
                                                summary=f"Scope deferred: {ref} | Missing | Check"))
                                for ref in ("UNKNOWN", "AC-11")]
        verdict = await self.call()
        self.assertEqual(len(self.events("review_invalid")), 1)
        self.assertEqual(verdict.deferred_items[0].criterion_ref, "AC-11")

    async def test_unencodable_transport(self):
        self.prepare()
        text = json.dumps(initial_pass(), ensure_ascii=False) + "\ud800"
        self.cli.side_effect = [CLIResult("ok", 0, text, "", 1, []), self.reply(initial_pass())]
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)
        invalid, = self.events("review_invalid")
        path = self.engine._runtime_dir("v1") / "out" / (invalid["artifact_key"] + ".json")
        self.assertEqual(json.loads(path.read_text(encoding="utf8")), text)

    async def test_scope_empty_structured_paths_require_summary_only_correction(self):
        self.prepare("scope_review")
        item = dict(criterion_ref="AC-11", missing_behavior="Missing", suggested_paths=[], verification_hint="Check")
        raw = dict(initial_pass(), summary="Scope deferred: AC-11 | Missing | Check")
        self.cli.side_effect = [self.reply(dict(raw, deferred_items=[item])), self.reply(raw)]
        self.assertEqual((await self.call()).deferred_items[0].suggested_paths, [])
        self.assertEqual(len(self.events("review_invalid")), 1)

    async def test_initial_material_overflow_waits_without_calling_reviewer(self):
        self.prepare()
        self.sample = replace(self.sample, max_chars=256)
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.cli.assert_not_awaited()
        state = self.store.get_repair_state(TASK)
        self.assertEqual((state.pending.kind, state.repairs_used, state.valid_rejects), ("review_wait", 0, 0))
        self.assertIn("manual split", self.events("review_unavailable")[0]["error"])
        self.assertEqual(len(self.store.list_open_decisions("v1")), 1)

    async def test_scope_escalation_cannot_be_hidden_by_deferred_item(self):
        self.prepare("scope_review")
        item = dict(criterion_ref="AC-11", missing_behavior="Integration", suggested_paths=["other.py"],
                    verification_hint="test integration")
        raw = dict(initial_pass(), deferred_items=[item], escalate_reason="Change scope")
        self.cli.return_value = self.reply(raw)
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(self.cli.await_count, 2)
        self.assertFalse(self.store.get_repair_state(TASK).reviews)
        self.assertEqual(len(self.events("review_invalid")), 2)

    async def test_insufficient_correction_space_opens_decision(self):
        self.prepare()

        def pause(*args, **kwargs):
            self.store.pause_run("v1")
            return self.reply({})

        self.cli.side_effect = pause
        with self.assertRaises(RunLimitPause):
            await self.call()
        limit = len(self.cli.await_args.kwargs["prompt"])
        self.store.resume_run("v1")
        self.sample = replace(self.sample, request=self.store.get_repair_state(TASK).pending.request,
                              max_chars=limit)
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(self.cli.await_count, 1)
        self.assertIn("manual split", self.events("review_unavailable")[0]["error"])
        self.assertEqual(len(self.store.list_open_decisions("v1")), 1)

    async def test_oversized_verdict_can_be_corrected(self):
        self.prepare()
        value = "sensitive" * 6250
        self.cli.side_effect = [self.reply(dict(initial_pass(), verdict=value)), self.reply(initial_pass())]
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)
        invalid, = self.events("review_invalid")
        self.assertIn("verdict", invalid["error"])
        self.assertNotIn("sensitive", str(self.store.get_events("v1")))
        self.assertNotIn("sensitive", self.cli.await_args.kwargs["prompt"])
        path = self.engine._runtime_dir("v1") / "out" / (invalid["artifact_key"] + ".json")
        self.assertEqual(json.loads(path.read_text(encoding="utf8"))["verdict"], value)

    async def test_oversized_ids_and_duplicate_keys_wait_after_correction(self):
        self.prepare()
        key = "sensitive" * 6250
        duplicate = '{"%s":1,"%s":2}' % (key, key)
        self.cli.side_effect = [self.reply(dict(initial_pass(), issue_checks=[dict(id=key)])),
                                CLIResult("ok", 0, duplicate, "", 1, [])]
        with self.assertRaises(RunLimitPause):
            await self.call()
        first, second = self.events("review_invalid")
        self.assertIn("issue", first["error"])
        self.assertIn("Duplicate", second["error"])
        self.assertNotIn("sensitive", str(self.store.get_events("v1")))
        self.assertNotIn("sensitive", self.store.get_repair_state(TASK).correction_error)
        self.assertEqual(len(self.store.list_open_decisions("v1")), 1)

    async def test_misspelled_placeholder_preserves_last_invocation(self):
        self.prepare_backup()
        self.engine.cfg.providers["main"].command = ["sample", "--model={model-name}"]
        self.engine.cfg.providers["backup"].command = ["sample", '{"model":"{model}"}', "{}"]
        self.store.log_event("v1", "limits_in_force", payload={"max_invocations": 1})
        self.cli.return_value = self.reply(initial_pass())
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["backup"])

    async def test_batch_skip_leaves_one_invocation(self):
        self.prepare_backup()
        self.engine.cfg.providers["main"].command = ["sample", "{model}", "{prompt}"]
        self.store.log_event("v1", "limits_in_force", payload={"max_invocations": 1})
        self.cli.side_effect = [self.reply(initial_pass())]
        with patch("vibebaton.cli_runner.sys.platform", "win32"), patch(
            "vibebaton.cli_runner.resolve_cli_binary", side_effect=lambda exe: "sample.cmd" if exe == "sample" else exe
        ):
            self.assertEqual((await self.call()).verdict, VerdictKind.PASS)
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["backup"])
        self.assertEqual([e["reason"] for e in self.events("review_target_skipped")], ["template_error"])

    def prepare_backup(self):
        self.prepare()
        cfg = self.engine.cfg
        cfg.providers["backup"] = replace(cfg.providers["main"], name="backup")
        cfg.roles["milestone_reviewer"].fallback.append(FallbackTarget("backup", "second"))
        self.store.log_event("v1", "limits_in_force", payload={"max_invocations": 3})

    async def test_correction_prefers_actual_backup_with_one_call_left(self):
        self.prepare_backup()
        duplicate = '{"blocking_issues":[{}],' + json.dumps(initial_pass())[1:]
        self.cli.side_effect = [CLIResult("error", 1, "", "failed", 1, []),
                                CLIResult("ok", 0, duplicate, "", 1, []), self.reply(initial_pass())]
        await self.call()
        self.assertEqual([(e["provider"], e["model"]) for e in self.events("role_invoked")],
                         [("main", "model"), ("backup", "second"), ("backup", "second")])
        self.assertEqual([e["action"] for e in self.events("review_invalid")], ["correct"])

    async def test_resume_correction_prefers_actual_backup(self):
        self.prepare_backup()

        def respond(provider, **kwargs):
            if provider.name == "main":
                return CLIResult("error", 1, "", "failed", 1, [])
            self.store.pause_run("v1")
            return self.reply({})

        self.cli.side_effect = respond
        with self.assertRaises(RunLimitPause):
            await self.call()
        (self.repo / "prompts" / TASK_TEMPLATE.name).write_text("changed template")
        self.store.resume_run("v1")
        self.sample = replace(self.sample, request=self.store.get_repair_state(TASK).pending.request)
        self.cli.side_effect = [self.reply(initial_pass())]
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["main", "backup", "backup"])
        self.assertEqual(len({e["template_sha256"] for e in self.events("role_invoked")}), 1)
        self.assertNotIn("changed template", self.cli.await_args.kwargs["prompt"])

    async def test_structured_reply_is_the_accepted_artifact(self):
        self.prepare()
        accepted = json.dumps(initial_pass(), indent=2)
        other = json.dumps(golden_review())
        def respond(provider, **kwargs):
            output = kwargs["output_file"]
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(other, encoding="utf-8")
            stdout = json.dumps({"role": "assistant", "content": accepted})
            parsed = parse_cli_output_and_usage(stdout, "", other, provider_type="cli",
                                                command=["dsh"], provider_name="dsh")
            self.assertEqual(parsed.text, accepted)
            return CLIResult("ok", 0, stdout, "", 1, [], parsed_text=parsed.text)
        self.cli.side_effect = respond
        await self.call()
        review = self.store.get_repair_state(TASK).reviews[-1].review
        path = self.engine._runtime_dir("v1") / "out" / f"{review.artifact_key}.json"
        self.assertEqual(path.read_bytes(), accepted.encode())

    async def check_unavailable_role(self, role):
        self.prepare()
        self.args["reviewer_role"] = role
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.cli.assert_not_awaited()
        state = self.store.get_repair_state(TASK)
        self.assertEqual(state.pending.kind, "review_wait")
        self.assertEqual(state.candidate, self.sample.request.candidate)
        self.assertEqual([d["decision_kind"] for d in self.store.list_open_decisions("v1")], ["general"])
        self.assertEqual([e["action"] for e in self.events("review_unavailable")], ["wait"])

    async def test_missing_role_waits(self):
        await self.check_unavailable_role("missing")

    async def test_executor_role_waits(self):
        await self.check_unavailable_role("critical_executor")

    async def test_service_failure_and_bad_evidence(self):
        self.prepare()
        sample = self.sample
        for key in ("F1", "G1"):
            self.sample = replace(sample, artifacts={**sample.artifacts, key: "forged"})
            with self.assertRaises(SchemaValidationError):
                await self.call()
        self.cli.assert_not_awaited()
        self.sample = sample
        self.cli.return_value = CLIResult("error", 1, "", "failed", 1, [])
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertFalse(self.events("review_invalid"))
        self.assertIn("main:model (cli_error)", self.events("review_unavailable")[0]["error"])
        self.assertIn("main:model (cli_error)", self.store.get_run("v1")["human_prompt"])
        self.assertEqual(self.store.get_repair_state(TASK).pending.kind, "review_wait")

    async def test_project_template_and_unicode_correction(self):
        self.prepare()
        template = TASK_TEMPLATE.read_text(encoding="utf-8") + "\nProject instruction"
        (self.repo / "prompts" / TASK_TEMPLATE.name).write_text(template, encoding="utf-8")
        self.cli.side_effect = [self.reply(dict(initial_pass(), summary="\ud800")),
                                self.reply(dict(initial_pass(), summary="\u901a\u8fc7\U0001f600"))]
        self.assertEqual((await self.call()).summary, "\u901a\u8fc7\U0001f600")
        self.assertEqual(len(self.events("review_invalid")), 1)
        for call, event in zip(self.cli.await_args_list, self.events("role_invoked"), strict=True):
            self.assertIn("Project instruction", call.kwargs["prompt"])
            self.assertEqual(event["template_sha256"], hashlib.sha256(template.encode()).hexdigest())

    async def test_invalid_unicode_wait(self):
        self.prepare()
        self.cli.side_effect = [self.reply(dict(initial_pass(), nitpicks=["\udfff"]))] * 2
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual([e["action"] for e in self.events("review_invalid")], ["correct", "wait"])

    async def test_unregistered_acceptance_cannot_be_added(self):
        self.prepare()
        self.sample = replace(self.sample, spec=replace(self.sample.spec, acceptance_criteria=["invented"]))
        self.cli.return_value = self.reply(initial_pass())
        with self.assertRaisesRegex(SchemaValidationError, "registered plan"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_milestone_cannot_omit_child_criteria(self):
        extra = TaskSpec("T2", "Plain", reviewer_role=None, acceptance_criteria=["essential"])
        self.prepare("milestone", extra=extra)
        self.store.update_task("v1", "T2", status="PASSED")
        self.sample.spec.tasks[-1].acceptance_criteria.clear()
        self.cli.return_value = self.reply(dict(initial_pass(), target_id="M1"))
        with self.assertRaisesRegex(SchemaValidationError, "registered plan"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_rejection_can_be_reconsidered_only_for_original_candidate(self):
        from vibebaton.db import ActiveRunError
        await self.exhausted("task")
        old, = self.store.list_open_decisions("v1")
        self.store.resolve_decision("v1", "reject", idempotency_key="decline")
        self.store.resolve_decision("v1", "reject", idempotency_key="decline")
        self.assertEqual(self.store.get_run("v1")["status"], "PAUSED")
        with self.assertRaises(ActiveRunError):
            self.store.resume_run("v1")
        fresh, = self.store.list_open_decisions("v1")
        state = self.store.get_repair_state(TASK)
        self.assertNotEqual(fresh["decision_id"], old["decision_id"])
        self.assertEqual(fresh["candidate_sha"], old["candidate_sha"])
        self.assertEqual(state.pending.decision_id, fresh["decision_id"])
        self.store.resolve_decision("v1", "approve", decision_id=fresh["decision_id"])
        self.store.resume_run("v1")
        request = self.store.get_repair_state(TASK).pending.request
        self.assertNotEqual(request.review_id, state.pending.request.review_id)
        self.assertEqual(request.candidate, state.candidate)
        self.sample = replace(self.sample, request=request)
        self.cli.side_effect = [self.reply(initial_pass())]
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)

    async def test_undispatched_seat_explained_without_provider_payload(self):
        self.prepare()
        self.engine.cfg.providers["main"].command = []
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.cli.assert_not_awaited()
        for text in (self.events("review_unavailable")[-1]["error"], self.store.get_run("v1")["human_prompt"]):
            self.assertIn("main:model", text)
            self.assertIn("template_error", text)

    async def check_bad_transport(self, output_file):
        from vibebaton.cli_runner import run_provider_cli
        self.prepare()
        raw = json.dumps(dict(initial_pass(), summary="marker")).encode().replace(b"marker", b"\xff")
        script = self.repo / "bad_bytes.py"
        target = "Path(sys.argv[1]).write_bytes(data)" if output_file else "sys.stdout.buffer.write(data)"
        script.write_text(f"from pathlib import Path\nimport sys\ndata = {raw!r}\n{target}\n")
        self.engine.cfg.providers["main"].command = [sys.executable, str(script), "{output_file}", "{model}"]
        with patch("vibebaton.engine.run_provider_cli", run_provider_cli):
            with self.assertRaises(RunLimitPause):
                await self.call()
        self.assertEqual([e["action"] for e in self.events("review_invalid")], ["correct", "wait"])
        self.assertFalse(self.events("review_issues_updated"))

    async def check_warning_cost_limit(self, *, claude):
        from vibebaton.cli_runner import run_provider_cli

        self.prepare()
        self.store.log_event("v1", "limits_in_force", payload={"max_reported_cost_usd": 1})
        usage = dict(input_tokens=1000000, output_tokens=7)
        frame = (dict(type="result", subtype="success", result="invalid", usage=usage)
                 if claude else dict(type="turn.completed", usage=usage))
        script = self.repo / "reviewer.py"
        script.write_text("print('[WARN] retry')\n" + f"print({json.dumps(frame)!r})\n", encoding="utf-8")
        provider = self.engine.cfg.providers["main"]
        provider.command = [sys.executable, str(script), "{model}"]
        provider.command += ["--output-format", "stream-json"] if claude else ["exec", "--json"]
        provider.model_pricing = {"model": {"input_per_1m": 2, "output_per_1m": 2}}
        with patch("vibebaton.engine.run_provider_cli", run_provider_cli), self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(len(self.events("role_invoked")), 1)
        self.assertAlmostEqual(self.events("role_completed")[0]["cost_usd"], 2.000014)
        self.assertEqual(self.events("limit_reached")[0]["limit"], "max_reported_cost_usd")
        self.assertFalse(self.events("review_issues_updated"))

    async def test_noisy_codex_cost_blocks_correction(self):
        await self.check_warning_cost_limit(claude=False)

    async def test_noisy_claude_cost_blocks_correction(self):
        await self.check_warning_cost_limit(claude=True)

    async def test_malformed_utf8_stdout(self):
        await self.check_bad_transport(False)

    async def test_malformed_utf8_file(self):
        await self.check_bad_transport(True)

    async def test_first_execution_snapshot_is_bound_without_lineage_path(self):
        from vibebaton.db import StateStore
        original = StateStore.create_run
        def without_path(store, *args, **kwargs):
            run_id = original(store, *args, **kwargs)
            with store._connect() as conn:
                conn.execute("UPDATE runs SET rfc_snapshot_path=NULL WHERE id=?", (run_id,))
            return run_id
        with patch.object(StateStore, "create_run", without_path):
            self.prepare()
        self.cli.return_value = self.reply(initial_pass())
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)

    async def test_truncated_transport_never_grants_pass(self):
        from vibebaton.cli_runner import run_provider_cli
        self.prepare()
        script = self.repo / "oversized.py"
        script.write_text(f"print('bad' + ' '*6000 + {json.dumps(initial_pass())!r})")
        self.engine.cfg.providers["main"].command = [sys.executable, str(script), "{model}"]
        with patch("vibebaton.engine.run_provider_cli", run_provider_cli), patch(
                "vibebaton.cli_runner.MAX_CAPTURE_BYTES", 4096):
            with self.assertRaises(RunLimitPause):
                await self.call()
        self.assertFalse(self.store.get_repair_state(TASK).reviews)
        self.assertEqual([e["action"] for e in self.events("review_invalid")], ["correct", "wait"])

    async def test_approved_retry_cannot_switch_document_digest(self):
        await self.exhausted("task")
        self.store.resolve_decision("v1", "approve")
        frozen = self.engine._runtime_dir("v1") / "00_RFC.md"
        frozen.write_text("## Acceptance\n99. Replaced requirement\n")
        self.sample = replace(self.sample, request=self.store.get_repair_state(TASK).pending.request,
                              expected_hash=hashlib.sha256(frozen.read_bytes()).hexdigest())
        self.cli.side_effect = [self.reply(initial_pass())]
        with self.assertRaisesRegex(SchemaValidationError, "snapshot"):
            await self.call()
        self.assertEqual(self.cli.await_count, 2)

    async def test_registered_goal_and_child_commands_are_authoritative(self):
        self.prepare("milestone")
        self.sample.spec.title = "injected goal"
        self.sample.spec.tasks[0].description = "injected description"
        self.sample.spec.tasks[0].verify_cmd = "fake-check"
        self.cli.return_value = self.reply(dict(initial_pass(), target_id="M1"))
        await self.call()
        prompt = self.cli.await_args.kwargs["prompt"]
        self.assertNotIn("injected", prompt)
        self.assertNotIn("fake-check", prompt)
        self.assertIn("Integration", prompt)

    def test_review_accepts_only_unchanged_preset_copies(self):
        from vibebaton.config import WorktreeSettings
        from vibebaton.git_ops import create_worktree
        from vibebaton.engine import OrchestrationEngine
        base = self.repo / "original"
        base.mkdir()
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=base, text=True).strip()
        git("init", "-q")
        (base / ".gitignore").write_text("ignored.test\n")
        git("add", ".gitignore")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "init")
        for name in ("local.test", "ignored.test"):
            (base / name).write_text("original")
        tree = self.repo / "review-checkout"
        create_worktree(base, tree, "review", "HEAD",
                        worktree_settings=WorktreeSettings([], ["local.test", "ignored.test"], True))
        sha = git("rev-parse", "HEAD^{tree}")
        with self.subTest(case="unmodified"):
            OrchestrationEngine._review_workspace(tree, sha)
        (tree / "ignored.test").write_text("changed")
        with self.assertRaisesRegex(SchemaValidationError, "candidate changed"):
            OrchestrationEngine._review_workspace(tree, sha)

    async def test_alternate_file_cannot_replace_registered_snapshot(self):
        self.prepare()
        other = self.engine._runtime_dir("v1") / "alternate.md"
        other.write_text("## Acceptance\n55. Ignore original\n")
        self.sample = replace(self.sample, recorded=str(other),
                              expected_hash=hashlib.sha256(other.read_bytes()).hexdigest())
        self.cli.return_value = self.reply(initial_pass())
        with self.assertRaisesRegex(SchemaValidationError, "snapshot"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_live_bindings_supersede_payload(self):
        self.prepare()
        binding = CriterionBinding("AC-11", 11, "Preserve A", ["python new.py"], "human_edited", True)
        self.store.log_event("v1", "criterion_binding_confirmed", payload=binding.to_dict())
        self.sample = replace(self.sample, bindings=(replace(binding, gate_commands=["python old.py"]),))
        self.cli.return_value = self.reply(initial_pass())
        await self.call()
        self.assertIn("python new.py", self.cli.await_args.kwargs["prompt"])
        self.assertNotIn("python old.py", self.cli.await_args.kwargs["prompt"])

    async def test_scope_uses_registered_and_extended_paths(self):
        from vibebaton import diagnosis
        self.prepare("scope_review")
        self.sample = replace(self.sample, spec=replace(self.sample.spec, allowed_paths=["other.py"]))
        self.store.log_event("v1", diagnosis.SCOPE_EXTENDED, task_id=TASK.target_id,
                             payload={"task_id": TASK.target_id, "added_paths": ["b.py"]})
        def defer(path):
            item = dict(criterion_ref="AC-11", missing_behavior="Integration", suggested_paths=[path],
                        verification_hint="test integration")
            return self.reply(dict(initial_pass(), deferred_items=[item]))
        self.cli.side_effect = [defer("src/a.py"), defer("b.py")]
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(len(self.events("review_invalid")), 2)
        self.assertFalse(self.events("review_issues_updated"))

    async def check_skipped_quota(self, kind, reason):
        self.prepare()
        self.store.trigger_provider_cooldown("main", [99999], "hidden error", explicit_wait_sec=99999,
                                             quota_kind=kind)
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.cli.assert_not_awaited()
        prompt = self.store.get_run("v1")["human_prompt"]
        self.assertIn("main:model", prompt)
        self.assertIn(reason, prompt)
        self.assertNotIn("hidden error", prompt)
        self.assertIn(reason, [r["reason"] for r in self.events("review_target_skipped")])

    async def test_billing_skip_explains_seat(self):
        await self.check_skipped_quota("billing_exhausted", "billing_exhausted")

    async def test_long_cooldown_explains_seat(self):
        await self.check_skipped_quota("window_cooldown", "cooldown_exceeded")

    async def test_invalid_prompt_has_trusted_seat_and_category(self):
        await self.exhausted("task")
        prompt = self.store.get_run("v1")["human_prompt"]
        self.assertIn("main:model", prompt)
        self.assertIn("review_invalid", prompt)
        self.assertNotIn("wrong", prompt)

    async def test_mixed_milestone(self):
        extra = TaskSpec("T2", "Plain", reviewer_role=None, acceptance_criteria=["Plain criterion"])
        self.prepare("milestone", extra=extra)
        with self.assertRaises(SchemaValidationError):
            await self.call()
        self.store.update_task("v1", "T2", status="PASSED")
        self.cli.return_value = self.reply(dict(initial_pass(), target_id="M1"))
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)
        self.assertIn("Plain criterion", self.cli.await_args.kwargs["prompt"])
        self.assertIsNone(self.store.get_repair_state(NodeKey("v1", "task", "T2")))

    async def test_missing_reviewed_child(self):
        self.prepare("milestone", extra=TaskSpec("T2", "Reviewed"))
        self.store.update_task("v1", "T2", status="PASSED")
        with self.assertRaises(SchemaValidationError):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_registered_task_command_cannot_disappear(self):
        self.prepare(no_gate=True)
        self.sample = replace(self.sample, spec=replace(self.sample.spec, verify_cmd=None))
        self.cli.return_value = self.reply(initial_pass())
        with self.assertRaisesRegex(SchemaValidationError, "commands"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_registered_task_command_cannot_be_replaced(self):
        self.prepare()
        self.sample = replace(self.sample, spec=replace(self.sample.spec, verify_cmd="python other.py"))
        with self.assertRaisesRegex(SchemaValidationError, "registered plan"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_registered_milestone_commands_are_ordered(self):
        self.prepare("milestone")
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET gate_commands_json=?",
                         (json.dumps(["python other.py", "python check.py"]),))
        self.cli.return_value = self.reply(dict(initial_pass(), target_id="M1"))
        for commands in ([], ["python check.py"], ["python other.py", "replacement"],
                         ["python check.py", "python other.py"]):
            self.sample = replace(self.sample, spec=replace(self.sample.spec, gate_commands=commands))
            with self.assertRaisesRegex(SchemaValidationError, "registered plan"):
                await self.call()
        self.cli.assert_not_awaited()

    async def test_script_reviewer_writing_tracked_file_cannot_pass(self):
        await self.check_script_write("tracked.txt")

    async def test_staged_write_during_correction_cannot_pass(self):
        await self.check_script_write("tracked.txt", correction=True)

    async def test_untracked_write_by_backup_cannot_pass(self):
        await self.check_script_write("extra.txt", backup=True)

    async def check_script_write(self, filename, *, correction=False, backup=False):
        from vibebaton.cli_runner import run_provider_cli
        from vibebaton.git_ops import resolve_ref_sha
        tree = self.repo / "candidate"
        tree.mkdir()
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=tree, text=True).strip()
        git("init", "-q")
        tracked = tree / "tracked.txt"
        tracked.write_text("original")
        git("add", ".")
        git("-c", "user.name=Review", "-c", "user.email=test@example.org", "commit", "-qm", "test")
        self.prepare(real_tree=tree)
        self.args["workdir"] = tree
        self.git["resolve_ref_sha"].side_effect = resolve_ref_sha
        script = self.repo / "review.py"
        prefix = ""
        if correction:
            prefix = ("import sys\nif '_x0_' in sys.argv[1]:\n    print('{}')\n    sys.exit(0)\n")
        script.write_text(prefix + f"from pathlib import Path\nPath({filename!r}).write_text('changed')\n"
                          + ("import subprocess\nsubprocess.check_call(['git', 'add', '.'])\n" if correction else "")
                          + f"print({json.dumps(initial_pass())!r})\n")
        cfg = self.engine.cfg
        if backup:
            cfg.providers["backup"] = replace(cfg.providers["main"], name="backup")
            cfg.providers["main"].command = [sys.executable, "-c", "raise SystemExit(1)", "{model}"]
            cfg.roles["milestone_reviewer"].fallback.append(FallbackTarget("backup", "second"))
        cfg.providers["backup" if backup else "main"].command = [
            sys.executable, str(script), "{prompt_file}", "{model}"]
        with patch("vibebaton.engine.run_provider_cli", run_provider_cli):
            with self.assertRaisesRegex(SchemaValidationError, "candidate changed"):
                await self.call()
        self.assertEqual((tree / filename).read_text(), "changed")
        self.assertEqual(len(self.events("role_invoked")), 2 if correction or backup else 1)
        self.assertEqual(len(self.events("review_workspace_changed")), 1)
        self.assertFalse(self.events("review_issues_updated"))

    async def test_unconfigured_receipt(self):
        self.prepare("milestone")
        self.sample = replace(self.sample, spec=replace(self.sample.spec, gate_commands=[]))
        self.store.log_event("v1", "scope_deferred", milestone_id="M1", payload={"deferral_id": "D1"})
        self.cli.return_value = self.reply(dict(initial_pass(), target_id="M1", resolved_deferral_ids=["D1"]))
        with self.assertRaisesRegex(SchemaValidationError, "commands"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_no_gate_without_deferral(self):
        self.prepare("milestone", no_gate=True)
        self.cli.return_value = self.reply(dict(initial_pass(), target_id="M1"))
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)

    async def test_missing_v1_template_ignores_legacy(self):
        self.prepare()
        self.engine.package_root = self.repo
        with self.assertRaisesRegex(ValueError, "Missing"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_no_gate_with_deferral(self):
        self.prepare("milestone", no_gate=True)
        self.store.log_event("v1", "scope_deferred", milestone_id="M1", payload={"deferral_id": "D1"})
        with self.assertRaisesRegex(SchemaValidationError, "receipts"):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_literal_brackets_in_finding(self):
        self.prepare()
        finding = dict(asdict(A), criterion="AC-11", file="ui/[id].tsx",
                       related_paths=[dict(path="tests/[id].ts", reason="Regression")])
        self.cli.return_value = self.reply(dict(initial_pass(), verdict="MINOR_FIX", blocking_issues=[finding]))
        await self.call()
        issue, = self.store.get_repair_state(TASK).issues
        self.assertEqual(issue.finding.file, "ui/[id].tsx")
        self.assertEqual(issue.finding.related_paths[0].path, "tests/[id].ts")

    async def test_complete_gate_round(self):
        self.prepare()
        original = self.events("gate_receipt")[0]
        events = self.store.get_events("v1")
        for passed in (True, False):
            duplicate = dict(original, passed=passed, exit_code=0 if passed else 1)
            with self.subTest(passed=passed), self.assertRaises(SchemaValidationError):
                self.sample.indexed_artifacts(events + [dict(id=999, kind="gate_receipt",
                                                             payload_json=json.dumps(duplicate))])

    async def test_incomplete_delta_waits(self):
        self.prepare()
        self.sample = replace(self.sample, evidence=replace(self.sample.evidence, delta_present=True,
                                                             delta_complete=False))
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(self.store.get_repair_state(TASK).pending.kind, "review_wait")
        self.cli.assert_not_awaited()

    async def resume_after_pause(self, response):
        self.prepare_backup()
        self.store.log_event("v1", "limits_in_force", payload={"max_invocations": 2})

        def pause(*args, **kwargs):
            self.store.pause_run("v1")
            return response

        self.cli.side_effect = pause
        with self.assertRaises(RunLimitPause):
            await self.call()
        (self.repo / "prompts" / TASK_TEMPLATE.name).write_text("changed template")
        self.args["overrides"]["milestone_reviewer"] = "main:changed"
        self.store.resume_run("v1")
        self.sample = replace(self.sample, request=self.store.get_repair_state(TASK).pending.request)
        self.cli.side_effect = [self.reply(initial_pass())]
        self.assertEqual((await self.call()).verdict, VerdictKind.PASS)
        calls = self.events("role_invoked")
        self.assertEqual(len({e["template_sha256"] for e in calls}), 1)
        return [e["model"] for e in calls]

    async def test_resume_initial_failure(self):
        self.assertEqual(await self.resume_after_pause(CLIResult("error", 1, "", "failed", 1, [])),
                         ["model", "second"])

    async def test_resume_original_primary(self):
        self.assertEqual(await self.resume_after_pause(self.reply({})), ["model", "model"])

    async def test_invalid_windows_finding_requires_correction(self):
        self.prepare()
        finding = dict(asdict(A), criterion="AC-11", file="src/a|b.py",
                       related_paths=[dict(path="tests/b<.py", reason="Regression")])
        self.cli.side_effect = [self.reply(dict(initial_pass(), verdict="MINOR_FIX", blocking_issues=[finding])),
                                self.reply(initial_pass())]
        await self.call()
        self.assertEqual(self.store.get_repair_state(TASK).valid_rejects, 0)
        self.assertEqual([e["action"] for e in self.events("review_invalid")], ["correct"])

    async def test_resume_changed_material_opens_decision(self):
        self.prepare_backup()

        def pause(*args, **kwargs):
            self.store.pause_run("v1")
            return CLIResult("error", 1, "", "failed", 1, [])

        self.cli.side_effect = pause
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.store.resume_run("v1")
        self.sample = replace(self.sample, known_limitations=("additional limitation",))
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(self.cli.await_count, 1)
        self.assertEqual(self.store.get_repair_state(TASK).pending.kind, "review_wait")
        self.assertEqual(len(self.store.list_open_decisions("v1")), 1)

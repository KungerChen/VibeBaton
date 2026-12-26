"""Phase 32 M6-T08: approval isolation, concurrency and replay matrix.

Builds on the M6 recovery fixtures and the purpose-bound decision interface. Table-driven
scenarios vary the node, cycle, candidate, policy version, exact path digest, idempotency
key and legacy client shape against temporary SQLite stores and the golden repo fixture.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

from tests import test_repair_review as reviews
from tests.test_repair_recovery import MILESTONE, RecoveryFixture, request
from tests.test_web_server import WebServerTestCase
from vibebaton import cli, diagnosis, mcp_server
from vibebaton.db import ActiveRunError, DecisionConflictError, StateStore
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.review_repair import (
    ApprovalBinding, ApprovalPurpose, Candidate, CycleOpening, ExactGrant, Finding,
    IssueCheck, NodeKey, NodeState, OuterScope, Pending, RecoveryPoint, RepairBaseline,
    RepairPath, Review, ReviewDispatch, ReviewRequest, ScopeRequest, RetryScope,
)
from vibebaton.schemas import (
    MilestoneSpec, PlanDAG, RunStatus, SchemaValidationError, TaskSpec, TaskStatus, VerdictKind,
)

FILE = "ui/[id].tsx"
TEST_PATH = "tests/test_lookup.py"
OTHER_NODE = NodeKey("other-run", "task", "T1")


def digest_of(scope: ScopeRequest) -> str:
    return hashlib.sha256(json.dumps(asdict(scope), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def path_scope(state: NodeState) -> ScopeRequest:
    issue = state.unresolved[0].id
    return ScopeRequest(RepairBaseline(state.candidate, len(state.rounds) + 1), (
        RepairPath(issue, FILE, "modify", "responsible function"),
        RepairPath(issue, TEST_PATH, "create", "regression test"),
    ))


def prompt_material(prompt: str) -> dict:
    """Read the engine material from a full prompt (instructions + separator + JSON)."""
    _, separator, material = prompt.partition("\n\n---\n\n")
    return json.loads(material if separator else prompt)


def seed_store_rejection(store: StateStore, repo: Path, run_id: str, kind: str,
                         verdict: VerdictKind, *, sibling: bool) -> NodeState:
    rfc = repo / "RFC.md"
    rfc.write_text("# RFC\n", encoding="utf-8")
    store.create_run(repo, rfc, run_id=run_id)
    tasks = [TaskSpec("A", "lookup", allowed_paths=["src/**"])]
    if sibling:
        tasks.append(TaskSpec("B", "sibling"))
    store.register_plan(run_id, PlanDAG("1", "small", [MilestoneSpec("M1", "delivery", tasks=tasks)]))
    with store._connect() as conn:
        conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                     (json.dumps({"repair_contract": 1}), run_id))
    node = NodeKey(run_id, kind, "A" if kind == "task" else "M1")
    before = Candidate(node, 0, "C17", "a" * 40, "b" * 40, "c" * 40)
    first = ReviewRequest("R1", before, kind, (), ())
    state = NodeState(node, 0, 2, before, pending=Pending("review", first))
    store.commit_repair(node, state, expected_revision=None, operation_id="start", request_id=None)
    finding = Finding(FILE, "bug", "wrong preset", "AC-1", "fix lookup", "run test", 1)
    return store.commit_repair(
        node, Review(first, "reviewer", verdict, "listed", (finding,)),
        expected_revision=0, operation_id="review", request_id="R1",
    )


def reopen_rejection(store: StateStore, state: NodeState, **changes) -> NodeState:
    node = state.node
    payload = ({"task_ids": ["A"], "milestone_ids": [], "reopened_milestone_ids": ["M1"]}
               if node.node_kind == "task" else {"task_ids": [], "milestone_ids": ["M1"]})
    store.log_event(node.run_id, "failure_retried", payload=payload)
    retry = RetryScope.from_event(store.get_events(node.run_id, limit=-1)[-1])
    fresh = replace(state.candidate, cycle=retry.event_id, candidate_id="C18", **changes)
    return store.commit_repair(
        node, CycleOpening(retry, fresh), operation_id="open-cycle",
        expected_revision=state.revision, request_id=state.pending.request.review_id,
    )


def seed_store_only(store: StateStore, repo: Path, run_id: str, kind: str = "task",
                    cycle: int = 0) -> tuple[NodeKey, str, ScopeRequest, str]:
    """A v1 node with one stored rejection, optionally in cycle 1, and a path request."""
    state = seed_store_rejection(store, repo, run_id, kind, VerdictKind.MINOR_FIX, sibling=True)
    node = state.node
    if cycle:
        opened = reopen_rejection(store, state, candidate_sha="d" * 40, tree_sha="e" * 40)
        second, suite = request(50, opened.candidate, ("B001",))
        queued = store.commit_repair(
            node, ReviewDispatch(second, suite),
            expected_revision=opened.revision, operation_id="queue-cycle", request_id=None,
        )
        checks = (IssueCheck("B001", "open", ("H1",), "still present"),)
        state = store.commit_repair(
            node, Review(second, "reviewer", VerdictKind.MINOR_FIX, "still listed", (),
                         issue_checks=checks),
            expected_revision=queued.revision, operation_id="review-cycle", request_id=second.review_id,
        )
    scope = path_scope(state)
    key = store.request_repair_paths(scope, "M1")
    return node, key, scope, digest_of(scope)


class DecisionMatrixFixture(RecoveryFixture):
    """Golden fixtures plus a temporary store for purpose and route matrices.

    Approval bindings compare immutable candidate identities; only the merge checkpoint
    scenario needs real candidate commits, so other cases use deterministic SHA values to
    keep the matrix fast.
    """

    def setUp(self) -> None:
        super().setUp()
        self.run_count = 0
        self.real_git = False

    def candidate(self, node: NodeKey, cycle: int = 0) -> Candidate:
        if self.real_git:
            return super().candidate(node, cycle)
        self.labels += 1
        seed = f"{node.run_id}/{node.node_kind}/{node.target_id}/{cycle}/{self.labels}"
        return Candidate(
            node, cycle, f"C{self.labels}", self.repo.base,
            hashlib.sha256(("sha-" + seed).encode()).hexdigest(),
            hashlib.sha256(("tree-" + seed).encode()).hexdigest(),
        )

    def new_run(self, label: str = "decision") -> str:
        self.run_count += 1
        run = f"{label}-{self.run_count}"
        self.create(run)
        return run

    def fresh_node_state(self, run_id: str, kind: str, cycle: int = 0) -> tuple[NodeKey, NodeState]:
        node = NodeKey(run_id, kind, "A" if kind == "task" else MILESTONE)
        if cycle == 0:
            return node, self.reject(self.start(node))
        state = self.reject(self.start(node))
        scope = (self.retry(run_id, tasks=[node.target_id], reopened=[MILESTONE])
                 if kind == "task" else self.retry(run_id, milestones=[MILESTONE], reopened=[]))
        fresh = self.candidate(node, scope.event_id)
        opened = self.commit(state, CycleOpening(scope, fresh), f"cycle-open-{run_id}")
        req, suite = request(50 + self.run_count, fresh, tuple(issue.id for issue in opened.issues))
        queued = self.commit(opened, ReviewDispatch(req, suite), f"cycle-queue-{run_id}")
        checks = tuple(IssueCheck(issue.id, "open", ("H1",), "still present") for issue in opened.issues)
        rejected = self.commit(
            queued, Review(req, "task_reviewer", VerdictKind.MINOR_FIX, "still wrong", (),
                           issue_checks=checks, artifact_key=f"cycle-review-{run_id}"),
            f"cycle-reject-{run_id}",
        )
        return node, rejected

    def open_path_request(self, state: NodeState) -> tuple[str, ScopeRequest, str]:
        scope = path_scope(state)
        key = self.store.request_repair_paths(scope, MILESTONE)
        return key, scope, digest_of(scope)

    def open_for(self, run: str, node: NodeKey, state: NodeState, kind: str, *,
                 reason: str | None = None, details: dict | None = None) -> str:
        task_id = node.target_id if node.node_kind == "task" and kind != "milestone_amendment" else None
        if kind == "milestone_signoff":
            task_id = None
        if details and details.get("review_id") == "<pending>":
            details = {**details, "review_id": state.pending.request.review_id}
        return self.store.open_decision(
            run, kind, MILESTONE, task_id, state.candidate.candidate_sha,
            reason=reason, details=details,
        )

    def payloads(self, run: str, decision_id: str) -> list[dict]:
        result = []
        for event in self.store.get_events(run, limit=-1):
            if event["kind"] in ("human_decision", "auto_approved"):
                payload = json.loads(event["payload_json"])
                if payload.get("decision_id") == decision_id:
                    result.append(payload)
        return result

    def assert_unconsumed_path(self, node: NodeKey, key: str, scope: ScopeRequest, digest: str,
                               open_ids: list[str] | None = None) -> None:
        state = self.store.get_repair_state(node)
        self.assertIsNotNone(state)
        self.assertIsNotNone(state.approval)
        self.assertEqual((state.approval.decision_id, state.approval.purpose, state.approval.repair_paths_digest),
                         (key, ApprovalPurpose.PATHS, digest))
        self.assertEqual(sorted(row["decision_id"] for row in self.store.list_open_decisions(node.run_id)),
                         sorted(open_ids if open_ids is not None else [key]))
        self.assertEqual(self.store.repair_grants(node), ())
        self.assertIsNone(self.store.read_approval(state.approval))
        self.assertEqual(self.payloads(node.run_id, key), [])
        self.assertEqual(len(self.store.waiting_decision_payloads(node.run_id)[key]["repair_paths"]["missing"]), 2)


class PurposeMatrixTests(DecisionMatrixFixture):
    CASES = (
        ("task scope", "task", 0, "task_scope_amendment", None, None, ApprovalPurpose.SCOPE),
        ("milestone scope", "milestone", 0, "milestone_amendment", None, None, ApprovalPurpose.SCOPE),
        ("task scope cycle 1", "task", 1, "task_scope_amendment", None, None, ApprovalPurpose.SCOPE),
        ("milestone scope cycle 1", "milestone", 1, "milestone_amendment", None, None, ApprovalPurpose.SCOPE),
        ("task review retry", "task", 0, "general", "review_only", None, ApprovalPurpose.REVIEW_RETRY),
        ("milestone review retry", "milestone", 0, "general", "review_only", None, ApprovalPurpose.REVIEW_RETRY),
        ("task review auth", "task", 0, "general", "auth_expired", {"review_id": "<pending>"},
         ApprovalPurpose.REVIEW_AUTH),
        ("milestone review auth", "milestone", 0, "general", "auth_expired", {"review_id": "<pending>"},
         ApprovalPurpose.REVIEW_AUTH),
        ("task conflict", "task", 0, "merge_conflict", None, None, ApprovalPurpose.CONFLICT),
        ("milestone conflict", "milestone", 0, "merge_conflict", None, None, ApprovalPurpose.CONFLICT),
        ("milestone signoff", "milestone", 0, "milestone_signoff", None, None, ApprovalPurpose.MILESTONE),
        ("task unbound general", "task", 0, "general", None, None, None),
        ("milestone unbound general", "milestone", 0, "general", None, None, None),
    )

    def _approve_review(self, *, after_rejection=False):
        run = self.new_run("queue")
        node, state = self.fresh_node_state(run, "task")
        key = self.open_for(run, node, state, "general", reason="review_only")
        if after_rejection:
            self.store.resolve_decision(run, "reject", decision_id=key)
            key = self.store.list_open_decisions(run)[0]["decision_id"]
        self.store.resolve_decision(run, "approve", decision_id=key)
        self.assertEqual(self.store.get_task(run, node.target_id)["status"], TaskStatus.REVIEWING)
        return run, node

    def test_replan_stop_recognizes_an_approved_queued_review_after_pause(self) -> None:
        run, node = self._approve_review(after_rejection=True)
        other = StateStore(self.db_path)
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.PAUSED)
        other.request_run_stop(run)
        with self.assertRaises(ActiveRunError):
            self.store.claim_run_execution(run)
        self.assertFalse(self.store.try_dispatch_task(run, node.target_id, resume_existing=True))
        self.assertTrue(other.run_stop_settled(run))
        self.assertEqual(self.store.get_task(run, node.target_id)["status"], TaskStatus.REVIEWING)
        for status in (TaskStatus.RUNNING, TaskStatus.REVIEWING):
            self.store.update_task(run, "B", status=status)
            self.assertFalse(other.run_stop_settled(run))
            with self.assertRaises(ActiveRunError):
                other.complete_run_stop(run, self.repo.base)
        self.store.update_task(run, "B", status=TaskStatus.PENDING)
        self.assertTrue(other.run_stop_settled(run))
        other.complete_run_stop(run, self.repo.base)
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.SUPERSEDED)
        self.assertEqual(self.store.get_task(run, node.target_id)["status"], TaskStatus.PENDING)
        self.assertFalse(self.events(run, "role_invoked"))

    def test_failed_run_stop_preserves_the_actual_failure_without_failing_queued_reviews(self) -> None:
        run, node = self._approve_review()
        self.store.update_task(run, "C", status=TaskStatus.FAILED, last_error="real failure")
        self.store.update_run_status(run, RunStatus.FAILED, summary="C failed")
        self.store.request_run_stop(run)
        self.store.complete_run_stop(run, self.repo.base)
        self.assertEqual(self.store.get_run(run)["summary"], "C failed")
        self.assertEqual(self.store.get_task(run, node.target_id)["status"], TaskStatus.PENDING)
        failed = {t["id"]: t["last_error"] for t in self.store.get_tasks(run) if t["status"] == TaskStatus.FAILED}
        self.assertEqual(failed, {"C": "real failure"})

    def test_replan_stop_does_not_release_an_already_dispatched_review(self) -> None:
        run, node = self._approve_review()
        request = self.store.get_repair_state(node).pending.request
        payload = dict(call_id="started", purpose="task_review", role="task_reviewer", provider="p", model="m",
                       context_hash="a" * 64, template_sha256="b" * 64, lineup=["p:m"], artifact_key="review")
        with self.store.review_dispatch(request, actor="task_reviewer", message="review", task_id=node.target_id,
                                        milestone_id=MILESTONE, payload=payload, expected_attempts=0) as attempt:
            self.assertEqual(attempt, 1)
        self.store.pause_run(run)
        self.store.request_run_stop(run)
        self.assertFalse(self.store.run_stop_settled(run))
        with self.assertRaises(ActiveRunError):
            self.store.complete_run_stop(run, self.repo.base)

    def test_replan_stop_rejects_queue_evidence_superseded_by_a_retry_of_this_task(self) -> None:
        run, node = self._approve_review()
        self.store.pause_run(run)
        self.retry(run, tasks=["B"], reopened=[MILESTONE])
        self.store.request_run_stop(run)
        self.assertTrue(self.store.run_stop_settled(run))
        self.retry(run, tasks=[node.target_id], reopened=[MILESTONE])
        self.assertFalse(self.store.run_stop_settled(run))
        with self.assertRaises(ActiveRunError):
            self.store.complete_run_stop(run, self.repo.base)

    def test_each_decision_binds_one_purpose_and_only_scope_reads_back(self) -> None:
        for number, (label, kind, cycle, decision_kind, reason, details, purpose) in enumerate(self.CASES):
            with self.subTest(case=label):
                run = self.new_run("purpose")
                node, state = self.fresh_node_state(run, kind, cycle)
                key = self.open_for(run, node, state, decision_kind, reason=reason, details=details)
                opened = self.store.get_repair_state(node)
                payload = self.store.waiting_decision_payloads(run)[key]
                self.assertEqual(payload["decision_kind"], decision_kind)
                binding = opened.approval
                if purpose is None:
                    self.assertIsNone(binding)
                    self.assertNotIn("purpose", payload)
                    self.assertIsNone(payload.get("cycle"))
                    self.assertIsNone(payload.get("candidate_id"))
                    scope_kind = "task_scope_amendment" if kind == "task" else "milestone_amendment"
                    self.assertIsNone(self.store.read_approval(
                        ApprovalBinding(key, state.candidate, scope_kind, ApprovalPurpose.SCOPE, 0, 0),
                    ))
                else:
                    self.assertEqual((payload.get("cycle"), payload.get("candidate_id")),
                                     (opened.cycle, state.candidate.candidate_id))
                    self.assertIsNotNone(binding)
                    self.assertEqual((binding.decision_id, binding.decision_kind, binding.purpose,
                                      binding.policy_version, binding.revision),
                                     (key, decision_kind, purpose, 0, opened.revision))
                    self.assertEqual(binding.candidate, state.candidate)
                    self.assertEqual(payload["purpose"], purpose.value)
                    self.assertIsNone(self.store.read_approval(binding))
                    self.assertEqual(self.store.repair_grants(node), ())
                    for wrong in (
                        replace(binding, decision_id="other"),
                        replace(binding, revision=binding.revision + 1),
                        replace(binding, policy_version=binding.policy_version + 1),
                        replace(binding, candidate=replace(binding.candidate, candidate_id="C99")),
                        replace(binding, candidate=replace(binding.candidate, candidate_sha="f" * 40)),
                        replace(binding, candidate=replace(binding.candidate, cycle=binding.candidate.cycle + 1)),
                        replace(binding, candidate=replace(binding.candidate, node=replace(
                            binding.candidate.node, run_id="other-run"))),
                        replace(binding, candidate=replace(binding.candidate, node=replace(
                            binding.candidate.node, target_id="other-target"))),
                    ):
                        self.assertIsNone(self.store.read_approval(wrong))
                idempotency_key = f"p-{number}"
                result = self.store.resolve_decision(
                    run, "approve", "owner reviewed", decision_id=key, expected_policy_version=0,
                    idempotency_key=idempotency_key,
                )
                self.assertEqual(result, {"run_status": RunStatus.RUNNING, "remaining_open_decisions": 0,
                                          "should_start_daemon": True})
                events_after = self.store.get_events(run, limit=-1)
                after = self.store.get_repair_state(node)
                if purpose is ApprovalPurpose.REVIEW_RETRY:
                    self.assertEqual(after.pending.kind, "review")
                    self.assertNotEqual(after.pending.request.review_id, state.pending.request.review_id)
                    self.assertEqual(after.pending.request.candidate, state.candidate)
                    if kind == "task":
                        self.assertEqual(self.store.get_task(run, node.target_id)["status"],
                                         TaskStatus.REVIEWING)
                    self.assertIsNone(self.store.read_approval(binding))
                elif purpose is not None:
                    self.assertEqual(self.store.read_approval(binding), binding)
                    self.assertEqual(self.store.repair_grants(node), ())
                    self.assertEqual(self.store.get_repair_state(node), opened)
                else:
                    self.assertEqual(after, opened)
                    self.assertEqual(self.store.get_repair_state(node), opened)
                self.assertEqual(len(self.payloads(run, key)), 1)
                # Same key replays only the stored response, from this or another store instance.
                replay_store = StateStore(self.db_path)
                replay = replay_store.resolve_decision(
                    run, "approve", "owner reviewed", decision_id=key, expected_policy_version=0,
                    idempotency_key=idempotency_key,
                )
                self.assertEqual(replay, result)
                self.assertEqual(self.store.get_events(run, limit=-1), events_after)
                with self.assertRaises(DecisionConflictError):
                    self.store.resolve_decision(run, "approve", "other", decision_id=key,
                                                expected_policy_version=0, idempotency_key=f"other-{number}")
                self.assertEqual(self.store.get_events(run, limit=-1), events_after)

    def test_scope_only_authority_and_binding_validation(self) -> None:
        self.assertTrue(issubclass(SchemaValidationError, ValueError))
        node = NodeKey("run", "task", "T1")
        task_candidate = Candidate(node, 0, "C1", "a" * 40, "b" * 40, "c" * 40)
        milestone_node = NodeKey("run", "milestone", "M1")
        milestone_candidate = Candidate(milestone_node, 0, "C1", "a" * 40, "b" * 40, "c" * 40)
        valid = ApprovalBinding("key", task_candidate, "task_scope_amendment", ApprovalPurpose.SCOPE, 0, 1)
        self.assertEqual(valid.policy_version, 0)
        bad = (
            lambda: ApprovalBinding("", task_candidate, "task_scope_amendment", ApprovalPurpose.SCOPE, 0, 0),
            lambda: ApprovalBinding("key", task_candidate, "general", ApprovalPurpose.SCOPE, 0, 0),
            lambda: ApprovalBinding("key", task_candidate, "task_scope_amendment", ApprovalPurpose.SCOPE, -1, 0),
            lambda: ApprovalBinding("key", task_candidate, "task_scope_amendment", ApprovalPurpose.SCOPE, 0, True),
            lambda: ApprovalBinding("key", task_candidate, "task_scope_amendment", ApprovalPurpose.PATHS, 0, 0),
            lambda: ApprovalBinding("key", task_candidate, "task_scope_amendment", ApprovalPurpose.PATHS, 0, 0,
                                    "A" * 64),
            lambda: ApprovalBinding("key", task_candidate, "task_scope_amendment", ApprovalPurpose.PATHS, 0, 0,
                                    "a" * 63),
            lambda: ApprovalBinding("key", task_candidate, "task_scope_amendment", ApprovalPurpose.SCOPE, 0, 0,
                                    "a" * 64),
            lambda: ApprovalBinding("key", task_candidate, "milestone_signoff", ApprovalPurpose.MILESTONE, 0, 0),
            lambda: ApprovalBinding("key", milestone_candidate, "task_scope_amendment", ApprovalPurpose.SCOPE,
                                    0, 0),
            lambda: ApprovalBinding("key", milestone_candidate, "milestone_amendment", ApprovalPurpose.SCOPE,
                                    0, 0, "a" * 64),
        )
        for number, build in enumerate(bad):
            with self.subTest(number=number), self.assertRaises(SchemaValidationError):
                build()
        # Fabricated plan/final bindings never resolve to a live approval on a node.
        run = self.new_run("scope-only")
        task_node, state = self.fresh_node_state(run, "task")
        scope_key = self.open_for(run, task_node, state, "task_scope_amendment")
        self.store.resolve_decision(run, "approve", decision_id=scope_key, expected_policy_version=0,
                                    idempotency_key="scope")
        self.assertEqual(self.store.repair_grants(task_node), ())
        self.assertIsNotNone(self.store.read_approval(self.store.get_repair_state(task_node).approval))
        for forged in (
            ApprovalBinding("forged", replace(state.candidate, node=milestone_node), "final_merge",
                            ApprovalPurpose.FINAL, 0, 0),
            ApprovalBinding("forged", replace(state.candidate, node=milestone_node), "plan_signoff",
                            ApprovalPurpose.PLAN, 0, 0),
            ApprovalBinding(scope_key, state.candidate, "task_scope_amendment", ApprovalPurpose.PATHS,
                            0, 0, "a" * 64),
        ):
            self.assertIsNone(self.store.read_approval(forged))
        self.assertEqual(self.store.repair_grants(task_node), ())


class ExactPathRouteMatrixTests(DecisionMatrixFixture):
    CASES = (("task", 0), ("milestone", 0), ("task", 1), ("milestone", 1))

    def test_every_unconfirmed_store_route_is_refused_across_nodes_and_cycles(self) -> None:
        for kind, cycle in self.CASES:
            with self.subTest(node_kind=kind, cycle=cycle):
                run = self.new_run("routes")
                node, state = self.fresh_node_state(run, kind, cycle)
                key, scope, digest = self.open_path_request(state)
                wrong_scope = replace(scope, missing=(replace(scope.missing[0], reason="another reason"),
                                                      scope.missing[1]))
                task_id = node.target_id if kind == "task" else None
                approve = partial(self.store.resolve_decision, run, "approve",
                                  decision_id=key, expected_policy_version=0)
                exact = partial(approve, repair_paths_digest=digest)
                routes = {
                    "legacy run approve": lambda: self.store.record_human_decision(run, "approve"),
                    "legacy task approve": lambda: self.store.record_human_decision(run, "approve", task_id=task_id),
                    "inferred single decision": lambda: approve(decision_id=None, idempotency_key="a1"),
                    "task selector without id": lambda: approve(decision_id=None, task_id=task_id, idempotency_key="a2"),
                    "missing policy version": lambda: exact(expected_policy_version=None, idempotency_key="a3"),
                    "stale policy version": lambda: exact(expected_policy_version=1, idempotency_key="a4"),
                    "missing idempotency key": lambda: exact(idempotency_key=None),
                    "invalid idempotency key": lambda: exact(idempotency_key="bad key"),
                    "missing digest": lambda: approve(idempotency_key="a5"),
                    "forged digest": lambda: exact(idempotency_key="a6", repair_paths_digest="0" * 64),
                    "uppercase digest": lambda: exact(idempotency_key="a7", repair_paths_digest=digest.upper()),
                    "short digest": lambda: exact(idempotency_key="a8", repair_paths_digest=digest[:63]),
                    "different request digest": lambda: exact(
                        idempotency_key="a9", repair_paths_digest=digest_of(wrong_scope)),
                    "policy apply": lambda: exact(idempotency_key="a10", source="policy_apply"),
                    "same-kind auto approval": lambda: exact(idempotency_key="a11", auto_approve_same_kind=True),
                    "unknown decision": lambda: exact(idempotency_key="a12", decision_id="missing"),
                }
                for label, attempt in routes.items():
                    with self.subTest(route=label):
                        with self.assertRaises(ValueError):
                            attempt()
                        self.assert_unconsumed_path(node, key, scope, digest)
                # A task selector for another task settles neither the decision nor grants anything.
                self.store.record_human_decision(run, "approve", task_id="B")
                self.assert_unconsumed_path(node, key, scope, digest)
                # Old clients may still reject, but that settles nothing and grants nothing.
                rejected = self.store.record_human_decision(run, "reject", "too broad")
                self.assertEqual(rejected["remaining_open_decisions"], 0)
                self.assertEqual(self.store.repair_grants(node), ())
                self.assertEqual(self.store.list_open_decisions(run), [])
                with self.assertRaises(DecisionConflictError):
                    self.store.resolve_decision(
                        run, "approve", decision_id=key, expected_policy_version=0,
                        idempotency_key="late", repair_paths_digest=digest)

    def test_exact_approval_grants_only_listed_paths_and_expires_with_cycle_candidate_and_policy(self) -> None:
        for kind, cycle in self.CASES:
            with self.subTest(node_kind=kind, cycle=cycle):
                run = self.new_run("exact")
                node, state = self.fresh_node_state(run, kind, cycle)
                key, scope, digest = self.open_path_request(state)
                before = self.store.get_repair_state(node)
                binding = before.approval
                result = self.store.resolve_decision(
                    run, "approve", "each file checked", decision_id=key, expected_policy_version=0,
                    idempotency_key="exact", repair_paths_digest=digest,
                )
                self.assertEqual(result["remaining_open_decisions"], 0)
                payload = self.payloads(run, key)
                self.assertEqual(len(payload), 1)
                approved = payload[0]
                self.assertEqual((approved["purpose"], approved["repair_paths_digest"], approved["source"]),
                                 ("repair_paths", digest, "human"))
                self.assertEqual(approved["repair_grants"], [
                    {"issue_id": scope.missing[0].issue_id, "operation": "modify", "path": FILE},
                    {"issue_id": scope.missing[1].issue_id, "operation": "create", "path": TEST_PATH},
                ])
                grants = self.store.repair_grants(node)
                self.assertEqual(grants, (
                    ExactGrant(node, before.cycle, FILE, "modify", scope.missing[0].issue_id),
                    ExactGrant(node, before.cycle, TEST_PATH, "create", scope.missing[1].issue_id),
                ))
                self.assertEqual(self.store.read_approval(binding), binding)
                self.assertIs(self.store.read_approval(replace(binding, purpose=ApprovalPurpose.SCOPE,
                                                               repair_paths_digest="")), None)
                self.assertIsNone(self.store.read_approval(
                    replace(binding, repair_paths_digest="f" * 64)))
                for other in (NodeKey(run, "milestone" if kind == "task" else "task",
                                      MILESTONE if kind == "task" else "A"),
                              NodeKey(run, "task", "B")):
                    self.assertEqual(self.store.repair_grants(other), ())
                outer = OuterScope(grants=grants)
                for allowed in ((FILE, "modify", scope.missing[0].issue_id),
                                (TEST_PATH, "create", scope.missing[1].issue_id)):
                    self.assertTrue(outer.permits(before.candidate, *allowed))
                for path, operation, issue_id, candidate in (
                    (FILE, "delete", scope.missing[0].issue_id, before.candidate),
                    (FILE, "modify", "B999", before.candidate),
                    ("src/other.py", "modify", scope.missing[0].issue_id, before.candidate),
                    (FILE, "modify", scope.missing[0].issue_id, replace(before.candidate, cycle=99)),
                    (FILE, "modify", scope.missing[0].issue_id, replace(before.candidate, node=OTHER_NODE)),
                ):
                    self.assertFalse(outer.permits(candidate, path, operation, issue_id))
                # Replays do not duplicate grants or transitions.
                events_after = self.store.get_events(run, limit=-1)
                self.assertEqual(self.store.resolve_decision(
                    run, "approve", "each file checked", decision_id=key, expected_policy_version=0,
                    idempotency_key="exact", repair_paths_digest=digest,
                ), result)
                self.assertEqual(self.store.repair_grants(node), grants)
                self.assertEqual(self.store.get_events(run, limit=-1), events_after)
                with self.assertRaises(DecisionConflictError):
                    self.store.resolve_decision(
                        run, "approve", decision_id=key, expected_policy_version=0,
                        idempotency_key="another", repair_paths_digest=digest,
                    )

    def test_pending_work_change_expires_the_exact_request(self) -> None:
        for kind, cycle in self.CASES:
            with self.subTest(node_kind=kind, cycle=cycle):
                run = self.new_run("stale")
                node, state = self.fresh_node_state(run, kind, cycle)
                key, scope, digest = self.open_path_request(state)
                # Registering work advances the repair revision; the open approval cannot follow.
                registered = self.register(self.store.get_repair_state(node))
                self.assertGreater(registered.revision, state.revision)
                with self.assertRaisesRegex(ValueError, "Stale"):
                    self.store.resolve_decision(
                        run, "approve", decision_id=key, expected_policy_version=0,
                        idempotency_key="stale", repair_paths_digest=digest,
                    )
                self.assertEqual(self.store.repair_grants(node), ())
                self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run)], [key])

    def open_sibling_scope(self, run, kind, state):
        """Open a second decision of the same kind to exercise policy changes."""
        if kind == "task":
            decision_kind = "task_scope_amendment"
            sibling = self.store.open_decision(run, decision_kind, MILESTONE, "B", state.candidate.candidate_sha)
        else:
            decision_kind = "milestone_amendment"
            sibling = self.store.open_decision(run, decision_kind, "M2", None, None)
        return sibling, decision_kind

    def test_policy_baseline_never_exempts_exact_paths(self) -> None:
        for kind in ("task", "milestone"):
            with self.subTest(node_kind=kind):
                run = self.new_run("policy")
                node, state = self.fresh_node_state(run, kind)
                sibling, _ = self.open_sibling_scope(run, kind, state)
                key, scope, digest = self.open_path_request(state)
                prior = self.store.get_repair_state(node).approval

                baseline = self.store.append_policy_baseline(
                    run, ["final_merge"], 0, "baseline", include_decisions=True,
                )
                self.assertEqual(baseline["version"], 1)
                self.assertEqual(baseline["newly_exempt_decision_ids"], [sibling])
                self.assertEqual(sorted(row["decision_id"] for row in self.store.list_open_decisions(run)),
                                 sorted([sibling, key]))
                for invalid in (0, True, 1.0, -1, "1"):
                    with self.assertRaises(ValueError):
                        self.store.resolve_decision(
                            run, "approve", decision_id=key, expected_policy_version=invalid,
                            idempotency_key="stale", repair_paths_digest=digest,
                        )
                self.assert_unconsumed_path(node, key, scope, digest, open_ids=[sibling, key])
                self.assertIsNone(self.store.read_approval(prior))
                self.assertEqual(self.store.repair_grants(node), ())
                self.store.resolve_decision(
                    run, "approve", decision_id=key, expected_policy_version=1,
                    idempotency_key="fresh", repair_paths_digest=digest,
                )
                self.assertEqual(len(self.store.repair_grants(node)), len(scope.missing))
                self.store.append_policy_baseline(run, ["final_merge"], 1, "next")
                self.assertEqual(self.store.repair_grants(node), ())

    def test_version_zero_rejects_boolean_and_float_without_consuming_decision(self):
        run = self.new_run("strict-version")
        node, state = self.fresh_node_state(run, "task")
        key, scope, digest = self.open_path_request(state)
        for version in (False, 0.0):
            with self.assertRaises(ValueError):
                self.store.append_policy_baseline(run, ["final_merge"], version, "invalid-version")
            with self.assertRaises(ValueError):
                self.store.resolve_decision(run, "approve", decision_id=key, expected_policy_version=version,
                                            idempotency_key="approve", repair_paths_digest=digest)
        self.assert_unconsumed_path(node, key, scope, digest)
        self.store.resolve_decision(run, "approve", decision_id=key, expected_policy_version=0,
                                    idempotency_key="approve", repair_paths_digest=digest)
        self.assertEqual(len(self.store.repair_grants(node)), len(scope.missing))

    def test_same_kind_auto_approval_rebinds_but_never_approves_exact_paths(self) -> None:
        for kind in ("task", "milestone"):
            with self.subTest(node_kind=kind):
                run = self.new_run("auto")
                node, state = self.fresh_node_state(run, kind)
                sibling, sibling_kind = self.open_sibling_scope(run, kind, state)
                key, scope, digest = self.open_path_request(state)
                prior = self.store.get_repair_state(node).approval
                switched = StateStore(self.db_path)
                result = switched.resolve_decision(
                    run, "approve", decision_id=sibling, expected_policy_version=0,
                    idempotency_key="switch", auto_approve_same_kind=True,
                )
                self.assertNotIn("daemon_launch", result)
                self.assertEqual(sorted(row["decision_id"] for row in switched.list_open_decisions(run)), [key])
                rebound = switched.get_repair_state(node).approval
                self.assertEqual((rebound.purpose, rebound.policy_version, rebound.repair_paths_digest),
                                 (ApprovalPurpose.PATHS, 1, digest))
                self.assertEqual(switched.repair_grants(node), ())
                self.assertIsNone(switched.read_approval(prior))
                sibling_events = self.payloads(run, sibling)
                self.assertEqual([(event["decision"], event["decision_kind"]) for event in sibling_events],
                                 [("approve", sibling_kind)])
                self.assertEqual([event for event in switched.get_events(run, limit=-1)
                                  if event["kind"] == "auto_approved"], [])
                self.assertEqual(self.payloads(run, key), [])
                with self.assertRaises((DecisionConflictError, ValueError)):
                    switched.resolve_decision(
                        run, "approve", decision_id=key, expected_policy_version=0,
                        idempotency_key="old-version", repair_paths_digest=digest,
                    )
                self.assert_unconsumed_path(node, key, scope, digest)
                switched.resolve_decision(
                    run, "approve", decision_id=key, expected_policy_version=1,
                    idempotency_key="confirmed", repair_paths_digest=digest,
                )
                self.assertEqual(len(switched.repair_grants(node)), 2)
                self.assertEqual(switched.read_approval(rebound), rebound)

    def test_multi_node_digest_swaps_and_cycle_grants_never_cross(self) -> None:
        # Two path requests in one run cannot settle each other's decisions.
        run = self.new_run("cross")
        node_a, state_a = self.fresh_node_state(run, "task")
        node_b = NodeKey(run, "task", "B")
        state_b = self.reject(self.start(node_b))
        key_a, scope_a, digest_a = self.open_path_request(state_a)
        # Opening on B while A's request is open is allowed: exact requests are per node.
        key_b, scope_b, digest_b = self.open_path_request(state_b)
        self.assertNotEqual(digest_a, digest_b)
        both_open = [key_a, key_b]
        with self.assertRaises(ValueError):
            self.store.resolve_decision(
                run, "approve", decision_id=key_b, expected_policy_version=0,
                idempotency_key="swap", repair_paths_digest=digest_a,
            )
        self.assert_unconsumed_path(node_b, key_b, scope_b, digest_b, open_ids=both_open)
        with self.assertRaises(ValueError):
            self.store.resolve_decision(
                run, "approve", decision_id=key_a, expected_policy_version=0,
                idempotency_key="swap-a", repair_paths_digest=digest_b,
            )
        self.assertEqual(self.store.repair_grants(node_a), ())
        self.assertEqual(self.store.repair_grants(node_b), ())

        # Cycle 1 drops cycle 0 grants and needs a fresh exact request and confirmation.
        self.store.resolve_decision(
            run, "approve", decision_id=key_a, expected_policy_version=0,
            idempotency_key="cycle0", repair_paths_digest=digest_a,
        )
        approved_state = self.store.get_repair_state(node_a)
        approved_binding = approved_state.approval
        self.assertEqual(len(self.store.repair_grants(node_a)), 2)
        retry = self.retry(run, tasks=["A"], reopened=[MILESTONE])
        fresh = self.candidate(node_a, retry.event_id)
        opened = self.commit(approved_state, CycleOpening(retry, fresh), "open-next-cycle")
        self.assertEqual(opened.cycle, retry.event_id)
        self.assertEqual(self.store.repair_grants(node_a), ())
        self.assertIsNone(self.store.read_approval(approved_binding))
        req, suite = request(77, fresh, tuple(issue.id for issue in opened.issues))
        queued = self.commit(opened, ReviewDispatch(req, suite), "queue-next-cycle")
        checks = tuple(IssueCheck(issue.id, "open", ("H1",), "still present") for issue in opened.issues)
        rejected = self.commit(
            queued, Review(req, "task_reviewer", VerdictKind.MINOR_FIX, "cycle 1", (),
                           issue_checks=checks, artifact_key="cycle-1-review"),
            "reject-next-cycle",
        )
        key_c1, scope_c1, digest_c1 = self.open_path_request(rejected)
        self.assert_unconsumed_path(node_a, key_c1, scope_c1, digest_c1, open_ids=[key_c1, key_b])
        self.store.resolve_decision(
            run, "approve", decision_id=key_c1, expected_policy_version=0,
            idempotency_key="cycle1", repair_paths_digest=digest_c1,
        )
        grants = self.store.repair_grants(node_a)
        self.assertEqual(len(grants), 2)
        self.assertTrue(all(grant.cycle == retry.event_id for grant in grants))
        self.assertEqual(grants[0], ExactGrant(node_a, retry.event_id, FILE, "modify", "B001"))


def run_together(first, second):
    barrier = threading.Barrier(2)

    def invoke(action):
        barrier.wait(timeout=10)
        return action()

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(invoke, (first, second)))


class ReplayAndConcurrencyTests(DecisionMatrixFixture):
    def test_competing_approvals_only_one_valid_transition(self) -> None:
        for kind, cycle in ExactPathRouteMatrixTests.CASES:
            with self.subTest(node_kind=kind, cycle=cycle):
                run = self.new_run("race")
                node, state = self.fresh_node_state(run, kind, cycle)
                key, scope, digest = self.open_path_request(state)

                def approve(key_suffix: str):
                    try:
                        return self.store.resolve_decision(
                            run, "approve", decision_id=key, expected_policy_version=0,
                            idempotency_key=key_suffix, repair_paths_digest=digest,
                        )
                    except ValueError as exc:
                        return exc

                outcomes = run_together(partial(approve, "left"), partial(approve, "right"))
                self.assertEqual(sorted(type(item).__name__ for item in outcomes),
                                 ["DecisionConflictError", "dict"])
                self.assertEqual(len(self.payloads(run, key)), 1)
                self.assertEqual(len(self.store.repair_grants(node)), 2)
                self.assertEqual(self.store.list_open_decisions(run), [])

        # Identical concurrent replay keys return the same stored result only once.
        for kind in ("task", "milestone"):
            with self.subTest(same_key_kind=kind):
                run = self.new_run("same-key")
                node, state = self.fresh_node_state(run, kind)
                key, _, digest = self.open_path_request(state)
                replay = partial(self.store.resolve_decision, run, "approve", decision_id=key,
                                 expected_policy_version=0, idempotency_key="shared-key", repair_paths_digest=digest)
                results = run_together(replay, replay)
                self.assertEqual(len(results), 2)
                self.assertEqual(results[0], results[1])
                self.assertEqual(len(self.payloads(run, key)), 1)
                self.assertEqual(len(self.store.repair_grants(node)), 2)

    def test_concurrent_scope_approvals_complete_once_with_one_launch(self) -> None:
        run = self.new_run("two-tasks")
        node_a, state_a = self.fresh_node_state(run, "task")
        node_b = NodeKey(run, "task", "B")
        state_b = self.reject(self.start(node_b))
        key_a = self.open_for(run, node_a, state_a, "task_scope_amendment")
        key_b = self.open_for(run, node_b, state_b, "task_scope_amendment")
        self.assertEqual(len(self.store.list_open_decisions(run)), 2)
        outcomes: dict[str, object] = {}

        def approve(label: str, key: str) -> None:
            try:
                outcomes[label] = self.store.resolve_decision(
                    run, "approve", decision_id=key, expected_policy_version=0,
                    idempotency_key=f"scope-{label}",
                )
            except ValueError as exc:
                outcomes[label] = exc

        run_together(partial(approve, "a", key_a), partial(approve, "b", key_b))
        self.assertEqual(set(outcomes), {"a", "b"})
        self.assertTrue(all(isinstance(item, dict) for item in outcomes.values()), outcomes)
        self.assertEqual(sorted(item["should_start_daemon"] for item in outcomes.values()), [False, True])
        self.assertEqual(sorted(item["remaining_open_decisions"] for item in outcomes.values()), [0, 1])
        self.assertEqual(self.store.list_open_decisions(run), [])
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.RUNNING)
        self.assertEqual(self.store.get_task(run, "A")["status"], TaskStatus.PENDING)
        self.assertEqual(self.store.get_task(run, "B")["status"], TaskStatus.PENDING)
        events_after = self.store.get_events(run, limit=-1)
        # Replaying the first approval returns its original snapshot without changing the run.
        replay = self.store.resolve_decision(
            run, "approve", decision_id=key_a, expected_policy_version=0, idempotency_key="scope-a",
        )
        self.assertIsInstance(outcomes["a"], dict)
        self.assertEqual(replay, outcomes["a"])
        self.assertEqual(self.store.get_events(run, limit=-1), events_after)
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.RUNNING)

        # A keyed daemon launch is also a single transition across racing callers.
        spawned: list[str] = []

        def spawn() -> int:
            spawned.append("launch")
            return 4343

        # Either approval can finish last. Only the one that cleared the final wait can launch.
        waiting, ready = sorted(outcomes, key=lambda label: outcomes[label]["should_start_daemon"])
        launch = partial(self.store.launch_after_resolution, run, spawn)
        self.assertIsNone(launch(idempotency_key=f"scope-{waiting}").pid)
        self.assertFalse(spawned)
        start = partial(launch, idempotency_key=f"scope-{ready}")
        launches = run_together(start, start)
        self.assertEqual(launches, [(4343, RunStatus.RUNNING, None)] * 2)
        self.assertEqual(spawned, ["launch"])

    def test_replay_key_cannot_cross_operations_or_invalid_keys(self) -> None:
        run = self.new_run("idem")
        node, state = self.fresh_node_state(run, "task")
        key = self.open_for(run, node, state, "task_scope_amendment")
        result = self.store.resolve_decision(
            run, "approve", decision_id=key, expected_policy_version=0, idempotency_key="shared",
        )
        events = self.store.get_events(run, limit=-1)
        with self.assertRaisesRegex(ValueError, "different operation"):
            self.store.append_policy_baseline(run, ["final_merge"], 0, "shared")
        self.assertEqual(self.store.get_events(run, limit=-1), events)

        for bad_key in ("", " ", "x" * 129, "with space", "unicode-\u4e2d"):
            with self.subTest(key=bad_key):
                with self.assertRaises(ValueError):
                    self.store.resolve_decision(
                        run, "approve", decision_id=key, expected_policy_version=0, idempotency_key=bad_key,
                    )
        self.assertEqual(self.store.get_events(run, limit=-1), events)
        self.assertEqual(self.store.resolve_decision(
            run, "approve", decision_id=key, expected_policy_version=0, idempotency_key="shared",
        ), result)


class ClientAndLegacyRouteTests(unittest.TestCase):
    """CLI and MCP must not settle an exact path request without the confirmed digest."""

    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")

    def test_cli_and_mcp_route_matrix(self) -> None:
        for number, (kind, cycle) in enumerate(ExactPathRouteMatrixTests.CASES):
            with self.subTest(node_kind=kind, cycle=cycle):
                run_id = f"client-{number}"
                node, key, scope, digest = seed_store_only(self.store, self.repo, run_id, kind, cycle)
                base = ["resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve"]
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    with self.assertRaises(ValueError):
                        cli.main(base)
                self.assertIsNotNone(self.store.get_repair_state(node).approval)
                invalid_extra = (
                    ["--repair-paths-digest", digest],  # digest without id
                    ["--decision-id", key],  # missing version, key, digest
                    ["--decision-id", key, "--expected-policy-version", "0",
                     "--idempotency-key", "cli-missing-digest"],
                    ["--decision-id", key, "--expected-policy-version", "0",
                     "--idempotency-key", "cli-wrong", "--repair-paths-digest", "0" * 64],
                    ["--decision-id", key, "--expected-policy-version", "1",
                     "--idempotency-key", "cli-stale", "--repair-paths-digest", digest],
                    ["--decision-id", key, "--expected-policy-version", "0",
                     "--idempotency-key", "bad key", "--repair-paths-digest", digest],
                )
                for extra in invalid_extra:
                    with self.subTest(client="cli", extra=extra):
                        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                            self.assertEqual(cli.main([*base, *extra]), 1)
                        self.assertEqual(self.store.repair_grants(node), ())
                        self.assertEqual(
                            [row["decision_id"] for row in self.store.list_open_decisions(run_id)], [key],
                        )

                server = VibeBatonMCPServer(default_repo=self.repo)
                mcp_base = {"run_id": run_id, "decision": "approve"}
                with self.assertRaises(ValueError):
                    server.dispatch_tool("baton_resolve", mcp_base)
                exact = {**mcp_base, "decision_id": key, "expected_policy_version": 0,
                         "idempotency_key": "mcp-exact"}
                for payload in (
                    mcp_base,
                    {**mcp_base, "repair_paths_digest": digest},
                    exact | {"repair_paths_digest": "0" * 64},
                    exact | {"expected_policy_version": 1, "repair_paths_digest": digest},
                    exact | {"idempotency_key": "bad key", "repair_paths_digest": digest},
                    exact,
                ):
                    with self.subTest(client="mcp", payload=payload):
                        with self.assertRaises(ValueError):
                            server.dispatch_tool("baton_resolve", payload)
                        self.assertEqual(self.store.repair_grants(node), ())
                        self.assertEqual(
                            [row["decision_id"] for row in self.store.list_open_decisions(run_id)], [key],
                        )

                exact_cli = [*base, "--decision-id", key, "--expected-policy-version", "0",
                             "--idempotency-key", "cli-exact", "--repair-paths-digest", digest, "--resume"]
                with patch.object(cli, "_spawn_detached_daemon", return_value=4242) as spawn:
                    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                        self.assertEqual(cli.main(exact_cli), 0)
                        self.assertEqual(cli.main(exact_cli), 0)
                    self.assertEqual(spawn.call_count, 1)
                self.assertEqual(len(self.store.repair_grants(node)), 2)
                # Give the next table case a clean run while keeping the same store.
                self.assertEqual(self.store.list_open_decisions(run_id), [])


class WebLegacyClientTests(WebServerTestCase):
    def test_web_legacy_and_partial_payloads_never_bypass_exact_paths(self) -> None:
        store: StateStore = self.server.store
        node, key, scope, digest = seed_store_only(store, self.repo, "web")
        exact = {"decision": "approve", "decision_id": key, "expected_policy_version": 0,
                 "idempotency_key": "web-exact"}
        invalid = (
            {"decision": "approve"},
            {"decision": "approve", "task_id": "A"},
            {"decision": "approve", "repair_paths_digest": digest},
            exact,
            exact | {"repair_paths_digest": "0" * 64},
            exact | {"repair_paths_digest": digest.upper()},
            exact | {"repair_paths_digest": digest, "source": "policy_apply"},
            exact | {"repair_paths_digest": digest, "auto_approve_same_kind": True},
            {"decision": "approve", "decision_id": key, "expected_policy_version": 1,
             "idempotency_key": "stale", "repair_paths_digest": digest},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                status, _, body = self.send_json("/api/runs/web/resolve", payload)
                self.assertIn(status, (400, 409), body)
                self.assertEqual(store.repair_grants(node), ())
                self.assertEqual([row["decision_id"] for row in store.list_open_decisions("web")], [key])
        valid = exact | {"repair_paths_digest": digest}
        for _ in range(2):
            status, _, body = self.send_json("/api/runs/web/resolve", valid)
            self.assertEqual(status, 200, body)
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertEqual(len(store.repair_grants(node)), 2)
        self.assertEqual(len([e for e in store.get_events("web", limit=-1) if e["kind"] == "human_decision"]), 1)


class EngineDecisionTests(unittest.IsolatedAsyncioTestCase):
    """Engine-level evidence for AC29 and AC21 prompt/authority boundaries."""

    def harness(self, cls):
        case = cls()
        case.enterContext = self.enterContext
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    async def test_general_review_approval_is_not_scope_prompt_and_allows_amendment(self) -> None:
        for kind in ("task", "milestone"):
            with self.subTest(node_kind=kind):
                case = self.harness(reviews.ReviewIntegrationTests)
                await case.exhausted(kind)
                store = case.store
                node = case.node
                state = store.get_repair_state(node)
                self.assertEqual((state.pending.kind, state.approval.purpose),
                                 ("review_wait", ApprovalPurpose.REVIEW_RETRY))
                decision, = store.list_open_decisions("v1")
                self.assertEqual((decision["decision_kind"], decision["decision_id"]),
                                 ("general", state.pending.decision_id))
                self.assertIsNone(case.engine._latest_approval(
                    "v1", task_id=node.target_id if kind == "task" else None, milestone_id="M1",
                ))
                key = decision["decision_id"]
                store.resolve_decision("v1", "approve", "retry the review only", decision_id=key,
                                       expected_policy_version=0, idempotency_key="retry")
                state = store.get_repair_state(node)
                self.assertEqual(state.pending.kind, "review")
                self.assertEqual(state.approval.purpose, ApprovalPurpose.REVIEW_RETRY)
                self.assertIsNone(store.read_approval(state.approval))
                latest = (case.engine._latest_approval("v1", task_id=node.target_id)
                          if kind == "task" else case.engine._latest_approval("v1", milestone_id="M1"))
                self.assertIsNone(latest)
                self.assertEqual(store.repair_grants(node), ())
                if kind == "task":
                    spec = case.sample.spec
                    prompt = case.engine._build_task_prompt(
                        spec, case.repo, "feedback", human_approval=latest,
                    )
                    self.assertNotIn("human project owner APPROVED", prompt)
                    self.assertNotIn("Do NOT return `PLAN_AMENDMENT`", prompt)
                    approval = case.engine._build_task_prompt(
                        spec, case.repo, "feedback",
                        human_approval={"decision": "approve", "note": "scope note", "source": "human"},
                    )
                    self.assertIn("human project owner APPROVED", approval)
                case.sample = replace(case.sample, request=state.pending.request)
                raw = dict(reviews.initial_pass(), verdict="PLAN_AMENDMENT", summary="Need a contract revision")
                if kind == "milestone":
                    raw["target_id"] = "M1"
                raw["candidate_id"] = state.candidate.candidate_id
                case.cli.side_effect = [case.reply(raw)]
                verdict = await case.call()
                self.assertEqual(verdict.verdict, VerdictKind.PLAN_AMENDMENT)
                prompt = case.cli.await_args.kwargs["prompt"]
                material = prompt_material(prompt)
                self.assertEqual(material["approvals"], [])
                self.assertNotIn("APPROVED", prompt)
                self.assertNotIn("Do NOT return", prompt)
                after = store.get_repair_state(node)
                self.assertEqual(after.pending.kind, "amendment")
                self.assertEqual(after.reviews[-1].effective_verdict, VerdictKind.PLAN_AMENDMENT)
                self.assertEqual(after.issues, state.issues)

    async def test_auth_approval_does_not_become_scope_approval(self) -> None:
        case = self.harness(reviews.ReviewIntegrationTests)
        case.prepare()
        store = case.store
        task = reviews.TASK
        request = case.sample.request
        key = store.open_decision(
            "v1", "general", "M1", task.target_id, request.candidate.candidate_sha,
            reason="auth_expired", details={"review_id": request.review_id},
        )
        state = store.get_repair_state(task)
        self.assertEqual((state.approval.purpose, state.pending.request), (ApprovalPurpose.REVIEW_AUTH, request))
        self.assertIsNone(case.engine._latest_approval("v1", task_id=task.target_id))
        store.resolve_decision("v1", "approve", "sign in and review only", decision_id=key,
                               expected_policy_version=0, idempotency_key="auth")
        state = store.get_repair_state(task)
        self.assertEqual(state.pending.request, request)
        self.assertEqual(state.approval.purpose, ApprovalPurpose.REVIEW_AUTH)
        self.assertEqual(store.read_approval(state.approval), state.approval)
        self.assertIsNone(case.engine._latest_approval("v1", task_id=task.target_id))
        self.assertEqual(store.repair_grants(task), ())
        case.cli.side_effect = [case.reply(reviews.initial_pass())]
        verdict = await case.call()
        self.assertEqual(verdict.verdict, VerdictKind.PASS)
        prompt = case.cli.await_args.kwargs["prompt"]
        self.assertEqual(prompt_material(prompt)["approvals"], [])
        self.assertNotIn("APPROVED", prompt)
        self.assertNotIn("sign in and review only", prompt)


class DiagnosisAndPendingGuardTests(DecisionMatrixFixture):
    def test_diagnosis_cannot_bypass_hard_limit_or_pending_decision_or_lock(self) -> None:
        # A limit reached while diagnosing blocks automatic application.
        limited_run = self.new_run("diag-limit")
        limited_node, limited_state = self.fresh_node_state(limited_run, "task")
        self.log(limited_run, "limits_in_force", {"max_invocations": 1})
        self.log(limited_run, "role_invoked", {
            "purpose": "task_execute", "call_id": "c1", "role": "bulk_worker", "model": "m",
            "provider": "p", "target_id": "A", "cycle": 0,
        })
        self.store.update_run_status(limited_run, RunStatus.FAILED, summary="limit")
        retry_result = {"diagnosis_id": "d1", "failure_epoch": 0, "category": "transient",
                        "recommended_action": {"kind": "retry"}}
        self.assertEqual(diagnosis.auto_apply_plan(self.store, limited_run, retry_result),
                         (None, "limit_reached"))
        self.assertEqual(self.store.get_repair_state(limited_node), limited_state)
        self.assertFalse([e for e in self.store.get_events(limited_run, limit=-1)
                          if e["kind"] == "failure_retried"])

        # A pending decision plus a node lock blocks diagnosis-driven and manual escalation.
        run = self.new_run("diag-lock")
        node, state = self.fresh_node_state(run, "task")
        self.store.log_event(
            run, "node_model_updated", task_id="A", milestone_id=MILESTONE, actor="human",
            payload={"node_kind": "task", "target_id": "A", "execute_model": "stub:locked@high",
                     "review_model": None},
        )
        decision = self.store.open_decision(run, "general", MILESTONE, "A", state.candidate.candidate_sha)
        self.store.update_task(run, "A", status=TaskStatus.FAILED)
        self.store.update_milestone(run, MILESTONE, TaskStatus.FAILED)
        self.store.update_run_status(run, RunStatus.FAILED, summary="Still failed")
        before_task = self.store.get_task(run, "A")
        self.assertEqual(diagnosis.node_models(self.store.get_events(run, limit=-1), "task", "A")
                         .execute_model, "stub:locked@high")
        plan, reason = diagnosis.auto_apply_plan(self.store, run, retry_result)
        self.assertIsNone(reason)
        self.assertIsNotNone(plan)
        with self.assertRaises(ActiveRunError):
            self.store.retry_failed_run(run, **plan, actor="engine", source="auto_apply")
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.FAILED)
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run)], [decision])
        with self.assertRaises(ValueError):
            self.store.escalate_task(run, "A")
        self.assertFalse(self.store.try_dispatch_task(run, "A"))
        after_task = self.store.get_task(run, "A")
        self.assertEqual((after_task["current_role"], after_task["escalated"]),
                         (before_task["current_role"], before_task["escalated"]))
        self.assertNotIn("manual_escalation", [e["kind"] for e in self.store.get_events(run, limit=-1)])
        self.assertEqual(diagnosis.node_models(self.store.get_events(run, limit=-1), "task", "A")
                         .execute_model, "stub:locked@high")
        self.assertFalse([e for e in self.store.get_events(run, limit=-1) if e["kind"] == "failure_retried"])
        self.assertEqual(self.store.get_repair_state(node), state)

    def test_pending_ledger_states_and_unresolved_issues_block_escalation_and_dispatch(self) -> None:
        for label, state in (("repair", "rejected"), ("review", "queued")):
            with self.subTest(state=label):
                run = self.new_run("pending-" + label)
                node, rejected = self.fresh_node_state(run, "task")
                current = rejected if state == "rejected" else self.queue(rejected)
                events = self.store.get_events(run, limit=-1)
                with self.assertRaises(ValueError):
                    self.store.escalate_task(run, node.target_id)
                self.assertFalse(self.store.try_dispatch_task(run, node.target_id))
                self.assertEqual(self.store.get_task(run, node.target_id)["escalated"], 0)
                self.assertEqual(self.store.get_events(run, limit=-1), events)
                self.assertEqual([issue.id for issue in current.unresolved], ["B001", "B002"])

        # A recorded merge intent is also un-escapable pending work.
        self.real_git = True
        merged = self.breakpoint(RecoveryPoint.MERGE_RECORDED)
        self.assertIsNotNone(merged.merge_intent)
        with self.assertRaises(ValueError):
            self.store.escalate_task(merged.node.run_id, merged.node.target_id)
        self.assertFalse(self.store.try_dispatch_task(merged.node.run_id, merged.node.target_id))

    def test_every_open_decision_kind_blocks_escalation_dispatch_and_retry(self) -> None:
        cases = (
            ("task scope", "task", "task_scope_amendment", None, None),
            ("milestone scope", "milestone", "milestone_amendment", None, None),
            ("review retry", "task", "general", "review_only", None),
            ("review auth", "task", "general", "auth_expired", {"review_id": "<pending>"}),
            ("conflict", "task", "merge_conflict", None, None),
            ("milestone signoff", "milestone", "milestone_signoff", None, None),
            ("plan signoff", None, "plan_signoff", None, None),
            ("task paths", "task", "repair_paths", None, None),
            ("milestone paths", "milestone", "repair_paths", None, None),
        )
        for label, kind, decision_kind, reason, details in cases:
            with self.subTest(case=label):
                run = self.new_run("open-block")
                if kind is None:
                    key = self.store.open_decision(run, decision_kind, None, None, None)
                else:
                    node, state = self.fresh_node_state(run, kind)
                    key = (self.open_path_request(state)[0] if decision_kind == "repair_paths" else
                           self.open_for(run, node, state, decision_kind, reason=reason, details=details))
                events = self.store.get_events(run, limit=-1)
                before = self.store.get_task(run, "A")
                with self.assertRaises(ValueError):
                    self.store.escalate_task(run, "A")
                self.assertFalse(self.store.try_dispatch_task(run, "A"))
                self.assertEqual(self.store.get_task(run, "A")["escalated"], before["escalated"])
                self.assertEqual(self.store.get_events(run, limit=-1), events)
                with self.assertRaisesRegex(ActiveRunError, "open human decisions|milestone signoff"):
                    self.store.resume_run(run)
                with self.store._connect() as conn:
                    conn.execute("UPDATE runs SET status='FAILED' WHERE id=?", (run,))
                with self.assertRaises(ActiveRunError):
                    self.store.retry_failed_run(run, actor="engine", source="auto_apply")
                self.assertEqual(self.store.get_run(run)["status"], RunStatus.FAILED)
                self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run)], [key])
                self.assertNotIn("manual_escalation",
                                 [event["kind"] for event in self.store.get_events(run, limit=-1)])
                self.assertNotIn("failure_retried",
                                 [event["kind"] for event in self.store.get_events(run, limit=-1)])

    def test_pending_decisions_and_node_models_block_reassignment_escalation_and_retry(self) -> None:
        run = self.new_run("locks")
        node, state = self.fresh_node_state(run, "task")
        # A task-level decision makes the task itself non-editable and non-escalatable.
        task_key = self.open_for(run, node, state, "task_scope_amendment")
        before_events = self.store.get_events(run, limit=-1)
        self.assertEqual(self.store.record_node_models(
            run, "task", "A", {"execute_model": "stub:locked@high", "review_model": None},
            message="Too late",
        ), "not_editable")
        self.assertEqual(self.store.get_events(run, limit=-1), before_events)
        with self.assertRaises(ValueError):
            self.store.escalate_task(run, "A")
        self.assertFalse(self.store.try_dispatch_task(run, "A"))
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run)], [task_key])

        # A milestone-level decision keeps tasks PENDING so model reassignment can be attempted;
        # the pending decision still blocks dispatch, escalation and any retry.
        run = self.new_run("milestone-locks")
        node, state = self.fresh_node_state(run, "task")
        key = self.store.open_decision(run, "milestone_amendment", MILESTONE, None,
                                       state.candidate.candidate_sha)
        token = self.store.claim_run_execution(run)
        self.assertFalse(self.store.try_dispatch_task(run, "A"))
        with self.assertRaises(ValueError):
            self.store.escalate_task(run, "A")
        outcome = self.store.record_node_models(
            run, "task", "A", {"execute_model": "stub:locked@high", "review_model": None},
            message="User pinned the task model",
        )
        self.assertEqual(outcome, "recorded")
        self.assertEqual(diagnosis.node_models(self.store.get_events(run, limit=-1), "task", "A").execute_model,
                         "stub:locked@high")
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run)], [key])
        self.assertFalse(self.store.try_dispatch_task(run, "A"))
        with self.assertRaises(ValueError):
            self.store.escalate_task(run, "A")
        self.assertEqual(self.store.get_task(run, "A")["escalated"], 0)
        self.assertNotIn("manual_escalation",
                         [event["kind"] for event in self.store.get_events(run, limit=-1)])
        self.store.release_run_execution(run, token)
        self.store.update_run_status(run, RunStatus.FAILED, summary="blocked")
        with self.assertRaises(ActiveRunError):
            self.store.retry_failed_run(run, note="auto retry", source="auto_apply")
        self.assertEqual(diagnosis.node_models(self.store.get_events(run, limit=-1), "task", "A").execute_model,
                         "stub:locked@high")
        # Reassigning the milestone cannot clear its pending approval or allow dispatch.
        milestone_outcome = self.store.record_node_models(
            run, "milestone", MILESTONE, {"review_model": "stub:reviewer", "fix_model": None},
            message="Reassigned reviewer",
        )
        self.assertEqual(milestone_outcome, "recorded")
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run)], [key])
        with self.assertRaises(ValueError):
            self.store.escalate_task(run, "A")

    def test_signoff_plan_and_final_delivery_are_human_only(self) -> None:
        run = self.new_run("signoff")
        node, state = self.fresh_node_state(run, "milestone")
        self.store.update_run_status(run, RunStatus.RUNNING)
        self.assertTrue(self.store.wait_for_milestone_signoff(
            run, MILESTONE, "Review M1", commit_sha=state.candidate.candidate_sha,
        ))
        decision, = self.store.list_open_decisions(run)
        key = decision["decision_id"]
        binding = self.store.get_repair_state(node).approval
        self.assertEqual((decision["decision_kind"], binding.purpose, binding.decision_kind),
                         ("milestone_signoff", ApprovalPurpose.MILESTONE, "milestone_signoff"))
        self.assertEqual(self.store.waiting_decision_payloads(run)[key]["commit_sha"],
                         state.candidate.candidate_sha)
        with self.assertRaisesRegex(ValueError, "run-level decision"):
            self.store.record_human_decision(run, "approve", task_id="A")
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run)], [key])
        with self.assertRaises(ValueError):
            self.store.resolve_decision(run, "approve", decision_id=key, expected_policy_version=0,
                                        idempotency_key="policy", source="policy_apply")
        self.assertEqual(len(self.store.list_open_decisions(run)), 1)
        self.assertFalse(self.store.try_dispatch_task(run, "A"))
        with self.assertRaises(ActiveRunError):
            self.store.resume_run(run)
        with self.assertRaises(SchemaValidationError):
            self.store.require_final_delivery(run, state.candidate.candidate_sha)
        result = self.store.resolve_decision(run, "approve", "signed off", decision_id=key,
                                             expected_policy_version=0, idempotency_key="sign")
        self.assertTrue(result["should_start_daemon"])
        self.assertEqual(self.store.read_approval(binding), binding)
        recorded = [json.loads(e["payload_json"]) for e in self.store.get_events(run, limit=-1)
                    if e["kind"] == "milestone_signoff_recorded"]
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]["commit_sha"], state.candidate.candidate_sha)
        events = self.store.get_events(run, limit=-1)
        self.assertEqual(self.store.resolve_decision(run, "approve", "signed off", decision_id=key,
                                                     expected_policy_version=0, idempotency_key="sign"), result)
        self.assertEqual(self.store.get_events(run, limit=-1), events)

        # The run-level plan signoff is not bound to a node, accepts only a human approval, and
        # replays without touching the run once settled.
        plan_run = self.new_run("plan")
        self.store.update_run_status(plan_run, RunStatus.RUNNING)
        self.assertEqual(self.store.wait_for_plan_signoff(plan_run, "Adjust models"), "opened")
        plan_decision, = self.store.list_open_decisions(plan_run)
        plan_key = plan_decision["decision_id"]
        self.assertEqual(plan_decision["candidate_sha"], None)
        with self.assertRaises(ValueError):
            self.store.resolve_decision(plan_run, "approve", decision_id=plan_key,
                                        expected_policy_version=0, idempotency_key="policy-plan",
                                        source="policy_apply")
        self.store.record_human_decision(plan_run, "approve", task_id="A")
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(plan_run)], [plan_key])
        self.assertFalse(self.store.try_dispatch_task(plan_run, "A"))
        approved = self.store.record_human_decision(plan_run, "approve", "start the plan")
        self.assertEqual(approved["run_status"], RunStatus.RUNNING)
        self.assertEqual(self.store.list_open_decisions(plan_run), [])

        # Final merge with an open node decision is refused; fabricated plan/final bindings never resolve.
        forged = ApprovalBinding("forged", state.candidate, "final_merge", ApprovalPurpose.FINAL, 0, 1)
        self.assertIsNone(self.store.read_approval(forged))
        self.assertEqual(self.store.repair_grants(node), ())
        with self.assertRaises(SchemaValidationError):
            self.store.require_final_delivery(run, None)

    def test_unresolved_issues_survive_retry_and_do_not_authorize_scope(self) -> None:
        run = self.new_run("unresolved")
        node, state = self.fresh_node_state(run, "task")
        self.store.update_task(run, "A", status=TaskStatus.FAILED)
        self.store.update_milestone(run, MILESTONE, TaskStatus.FAILED)
        self.store.update_run_status(run, RunStatus.FAILED, summary="rejected")
        before = self.store.get_repair_state(node)
        self.assertEqual([issue.id for issue in before.unresolved], ["B001", "B002"])
        self.store.retry_failed_run(run, note="retry note", idempotency_key="retry-1")
        retried = self.store.get_repair_state(node)
        self.assertEqual(retried, before)
        self.assertEqual([issue.id for issue in retried.unresolved], ["B001", "B002"])
        self.assertEqual(self.store.repair_grants(node), ())
        self.assertFalse(self.store.try_dispatch_task(run, "A"))
        with self.assertRaises(ValueError):
            self.store.escalate_task(run, "A")
        # Replaying the same retry key does not duplicate the reset event or clear issues again.
        events = self.store.get_events(run, limit=-1)
        replay = self.store.retry_failed_run(run, note="retry note", idempotency_key="retry-1")
        self.assertTrue(replay.replayed)
        self.assertEqual(self.store.get_events(run, limit=-1), events)
        self.assertEqual(self.store.get_repair_state(node), before)

    def test_exact_path_approval_succeeds_after_retry_cycle_opening_without_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            store = StateStore(Path(tmp) / "state.sqlite")
            run_id = "retry-paths-no-pending"
            state = seed_store_rejection(store, repo, run_id, "milestone", VerdictKind.MAJOR_REWORK, sibling=False)
            opened = reopen_rejection(store, state)
            node = opened.node
            self.assertIsNone(opened.pending)
            scope = path_scope(opened)
            digest = digest_of(scope)
            decision_id = store.request_repair_paths(scope, "M1")
            result = store.resolve_decision(
                run_id, "approve", decision_id=decision_id,
                expected_policy_version=0, idempotency_key="approve-retry-paths",
                repair_paths_digest=digest, source="human",
            )
            self.assertEqual(result["remaining_open_decisions"], 0)
            self.assertEqual(store.list_open_decisions(run_id), [])
            self.assertEqual(store.repair_grants(node)[0].path, FILE)


if __name__ == "__main__":
    unittest.main()

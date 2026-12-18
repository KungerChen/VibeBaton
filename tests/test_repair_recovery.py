"""Phase 32 M6 golden example: recovery state, node cycles and interruption points.

Every scenario runs against a temporary SQLite store, real temporary Git objects
and refs, a controllable clock and scripted review and repair results. Later M6
tasks extend these fixtures instead of building their own ledgers.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import tempfile
import time as real_time
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

from tests.repair_fixtures import A, B
from vibebaton import git_ops
from vibebaton.db import StateStore
from vibebaton.review_repair import (
    CANDIDATE_REF_PREFIX, Candidate, Contract, CycleOpening, EvidenceRef, GateSuite, HandoffGroup,
    HandoffObligation, HandoffPlan, IssueCheck, IssueStatus, MergeIntent, MergePath, NodeKey, NodeState,
    Pending, RecoveryPoint, RecoveryRequest, RepairAttempt, RepairRound, RetryScope, Review, ReviewDispatch,
    ReviewRequest, VoidCredential, candidate_ref, node_cycle, open_cycle, recovery_point, registered_dispatch,
    verify_candidate_ref,
)
from vibebaton.schemas import (
    MilestoneSpec, PlanDAG, RunLimitPause, SchemaValidationError, TaskSpec, VerdictKind,
)

MILESTONE = "M1"
TASKS = ("A", "B", "C")
V1 = {"repair_contract": 1}


class Clock:
    """Deterministic wall clock for event timestamps. Everything else uses the real module."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def time(self) -> float:
        self.now += 1.0
        return self.now

    def __getattr__(self, name):
        return getattr(real_time, name)


class Repo:
    """Real Git objects without touching a working tree or index."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.git("init", "-q")
        self.base, _ = self.commit("base", parent=None)

    def git(self, *args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=self.path, input=stdin, capture_output=True, text=True, check=check,
        )

    def commit(self, label: str, *, parent: str | None = "base") -> tuple[str, str]:
        blob = self.git("hash-object", "-w", "--stdin", stdin=label).stdout.strip()
        tree = self.git("mktree", stdin=f"100644 blob {blob}\tfile.txt\n").stdout.strip()
        parents = [] if parent is None else ["-p", self.base if parent == "base" else parent]
        sha = self.git("commit-tree", tree, *parents, "-m", label).stdout.strip()
        return sha, tree

    def read_ref(self, ref: str) -> tuple[str | None, str | None]:
        found = self.git("rev-parse", "--verify", "--quiet", ref, check=False)
        if found.returncode:
            return None, None
        return found.stdout.strip(), self.git("rev-parse", ref + "^{tree}").stdout.strip()


def request(number: int, candidate: Candidate, required: tuple[str, ...]) -> tuple[ReviewRequest, GateSuite]:
    suite = GateSuite(f"S{number}", candidate, True, (f"G{number}",))
    evidence = (EvidenceRef("H1", "change", f"diff-{number}"), EvidenceRef(f"G{number}", "gate", f"gate-{number}"))
    return ReviewRequest(f"R{number}", candidate, candidate.node.node_kind, required, evidence), suite


class RecoveryFixture(unittest.TestCase):
    """Scripted ledger transitions through the real StateStore transaction entry points."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "repo").mkdir()
        self.repo = Repo(root / "repo")
        self.rfc = root / "repo" / "spec.md"
        self.rfc.write_text("Fixture RFC", encoding="utf-8")
        self.db_path = root / "state.db"
        self.clock = Clock()
        patcher = mock.patch("vibebaton.db.time", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = StateStore(self.db_path)
        self.labels = 0

    # -- run and event fixtures ---------------------------------------------------------------

    def create(self, run_id: str, marker: dict | None = V1) -> str:
        run = self.store.create_run(self.repo.path, self.rfc, run_id=run_id)
        self.store.register_plan(run, PlanDAG("1", "small", [MilestoneSpec(
            MILESTONE, "Recovery", tasks=[TaskSpec(t, f"Task {t}") for t in TASKS])]))
        if marker is not None:
            # Production creation stamps the marker in M7. Here the sample selects its version explicitly.
            with self.store._connect() as conn:
                conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                             (json.dumps(marker), run))
        return run

    def events(self, run: str, kind: str | None = None) -> list[dict]:
        with self.store._connect() as conn:
            rows = conn.execute("SELECT * FROM events WHERE run_id=? ORDER BY id", (run,)).fetchall()
        return [dict(r) for r in rows if kind is None or r["kind"] == kind]

    def log(self, run: str, kind: str, payload: dict) -> int:
        self.store.log_event(run, kind, payload=payload)
        return self.events(run)[-1]["id"]

    def retry(self, run: str, tasks=(), milestones=(), reopened=None) -> RetryScope:
        payload = {"task_ids": list(tasks), "milestone_ids": list(milestones)}
        if reopened is not None:
            payload["reopened_milestone_ids"] = list(reopened)
        self.log(run, "failure_retried", payload)
        return RetryScope.from_event(self.events(run)[-1])

    # -- scripted ledger transitions ------------------------------------------------------------

    def candidate(self, node: NodeKey, cycle: int = 0) -> Candidate:
        self.labels += 1
        sha, tree = self.repo.commit(f"{node.run_id}/{node.target_id}/{self.labels}")
        return Candidate(node, cycle, f"C{self.labels}", self.repo.base, sha, tree)

    def commit(self, state: NodeState, change, op: str, **kw):
        return self.store.commit_repair(
            state.node, change, operation_id=op, expected_revision=state.revision,
            request_id=state.pending.request.review_id if state.pending else None, **kw,
        )

    def start(self, node: NodeKey) -> NodeState:
        first = self.candidate(node)
        req, suite = request(1, first, ())
        state = NodeState(node, 0, 2, first, suite, Pending("review", req))
        return self.store.commit_repair(node, state, operation_id="start", expected_revision=None, request_id=None)

    def reject(self, state: NodeState) -> NodeState:
        req = state.pending.request
        if not state.issues:
            review = Review(req, "task_reviewer", VerdictKind.MINOR_FIX, "A and B are overwritten", (A, B),
                            artifact_key=f"review-{req.review_id}")
        else:
            review = Review(req, "task_reviewer", VerdictKind.MINOR_FIX, "Still overwritten", (), tuple(
                IssueCheck(i.id, "open", ("H1",), "H1 still replaces it") for i in state.issues
            ), artifact_key=f"review-{req.review_id}", delta_result="related")
        return self.commit(state, review, "accept-" + req.review_id)

    def register(self, state: NodeState) -> NodeState:
        item = RepairRound(len(state.rounds) + 1, state.pending.request.review_id, state.candidate,
                           tuple(i.id for i in state.unresolved), (A.file,), "worker", "charged")
        return self.commit(state, item, f"register-{item.round}")

    def seal(self, state: NodeState) -> NodeState:
        item = replace(registered_dispatch(state), attempts=(RepairAttempt(1, "worker", "patch"),),
                       output_candidate=self.candidate(state.node, state.cycle), changed_paths=(A.file,),
                       receipt_key=f"receipt-{len(state.rounds)}")
        return self.commit(state, item, f"seal-{item.round}")

    def queue(self, state: NodeState) -> NodeState:
        number = len(state.reviews) + 1
        req, suite = request(number, state.candidate, tuple(i.id for i in state.issues))
        return self.commit(state, ReviewDispatch(req, suite), f"queue-{number}")

    def approve(self, state: NodeState) -> NodeState:
        req = state.pending.request
        checks = tuple(IssueCheck(i, "resolved", ("H1", req.evidence[-1].id), "fixed and gated")
                       for i in req.required_issue_ids)
        review = Review(req, "task_reviewer", VerdictKind.PASS, "All fixed", issue_checks=checks,
                        delta_result="related", artifact_key=f"review-{req.review_id}")
        return self.commit(state, review, "accept-" + req.review_id)

    def two_rejects(self, node: NodeKey) -> NodeState:
        return self.reject(self.queue(self.seal(self.register(self.reject(self.start(node))))))

    def record_merged_in_git(self, state: NodeState) -> NodeState:
        """Write the intent as the merge transaction would, then let Git finish before the database."""
        cand = state.candidate
        self.repo.git("update-ref", "refs/heads/task-" + cand.node.target_id, cand.candidate_sha)
        target = f"refs/heads/baton/{cand.node.run_id}/{MILESTONE}"
        self.repo.git("update-ref", target, self.repo.base)
        intent = MergeIntent(MergePath.TASK, cand, "refs/heads/task-" + cand.node.target_id, cand.candidate_sha,
                             target, self.repo.base, cand.tree_sha)
        recorded = replace(state, merge_intent=intent, revision=state.revision + 1)
        with self.store._connect() as conn:
            conn.execute("UPDATE review_repair_state SET revision=?,state_json=? "
                         "WHERE run_id=? AND node_kind=? AND target_id=?",
                         (recorded.revision, json.dumps(asdict(recorded)), *asdict(cand.node).values()))
        merged = self.repo.git("commit-tree", intent.expected_tree, "-p", intent.target_before,
                               "-m", "squash").stdout.strip()
        self.repo.git("update-ref", target, merged, intent.target_before)
        self.repo.git("update-ref", git_ops._merge_receipt(intent), merged)
        return recorded

    def breakpoint(self, point: RecoveryPoint) -> NodeState:
        """Build each AC19 interruption point independently in its own run."""
        node = NodeKey(self.create("bp-" + point.value), "task", "A")
        state = self.reject(self.start(node))
        if point == RecoveryPoint.REJECT_STORED:
            return state
        state = self.register(state)
        if point == RecoveryPoint.DISPATCH_REGISTERED:
            return state
        state = self.seal(state)
        if point == RecoveryPoint.CANDIDATE_SEALED:
            return state
        state = self.queue(state)
        if point == RecoveryPoint.AWAITING_REVIEW:
            return state
        return self.record_merged_in_git(self.approve(state))


class InterruptionPointTests(RecoveryFixture):
    EXPECTED = {
        RecoveryPoint.REJECT_STORED: (1, 0, "repair"),
        RecoveryPoint.DISPATCH_REGISTERED: (1, 1, "repair"),
        RecoveryPoint.CANDIDATE_SEALED: (1, 1, None),
        RecoveryPoint.AWAITING_REVIEW: (1, 1, "review"),
        RecoveryPoint.MERGE_RECORDED: (0, 1, None),
    }

    def test_five_breakpoints_survive_restart_unchanged(self):
        for point, (rejects, used, pending) in self.EXPECTED.items():
            with self.subTest(point=point):
                state = self.breakpoint(point)
                events = self.events(state.node.run_id)
                # A new store instance models a restarted process reading the same file.
                view = StateStore(self.db_path).read_recovery(state.node)
                self.assertEqual(view.point, point)
                self.assertEqual(recovery_point(view.state), point)
                self.assertEqual(view.state, state)
                self.assertEqual(view.contract, Contract.V1)
                self.assertEqual((view.cycle, view.cycle_pending), (0, False))
                self.assertEqual((view.budget.valid_rejects, view.budget.repairs_used), (rejects, used))
                self.assertEqual(view.state.pending.kind if view.state.pending else None, pending)
                self.assertEqual([i.id for i in view.state.issues], ["B001", "B002"])
                self.assertEqual(self.events(state.node.run_id), events, "reading must not write")

    def test_git_merged_before_database_completion_is_observable(self):
        state = self.breakpoint(RecoveryPoint.MERGE_RECORDED)
        facts = git_ops.read_merge_facts(self.repo.path, state.merge_intent)
        self.assertEqual(facts.result_sha, self.repo.read_ref(state.merge_intent.target_ref)[0])
        self.assertEqual(facts.target_tree, state.candidate.tree_sha)
        self.assertNotEqual(self.store.get_task(state.node.run_id, "A")["status"], "passed")
        with self.assertRaisesRegex(SchemaValidationError, "Reconcile"):
            open_cycle(state, CycleOpening(RetryScope(99, ("A",), ()), replace(state.candidate, cycle=99,
                                                                                 candidate_id="new")))

    def test_failed_transaction_rolls_back_and_replay_is_idempotent(self):
        state = self.breakpoint(RecoveryPoint.REJECT_STORED)
        run = state.node.run_id
        before = self.events(run)
        item = RepairRound(1, "R1", state.candidate, ("B001", "B002"), (A.file,), "worker", "charged")
        with mock.patch.object(StateStore, "_log_event_in_conn", side_effect=sqlite3.OperationalError("disk I/O")):
            with self.assertRaises(sqlite3.OperationalError):
                self.commit(state, item, "register-1")
        self.assertEqual(self.store.read_recovery(state.node).state, state)
        self.assertEqual(self.events(run), before)

        registered = self.commit(state, item, "register-1")
        self.assertEqual(recovery_point(registered), RecoveryPoint.DISPATCH_REGISTERED)
        after = self.events(run)
        self.assertEqual(self.commit(state, item, "register-1"), registered)  # duplicate delivery
        self.assertEqual(self.events(run), after)
        self.assertIsNone(self.commit(state, item, "late-register"))         # stale revision
        self.assertEqual(self.events(run)[-1]["kind"], "repair_result_discarded")
        self.assertEqual(self.store.read_recovery(state.node).budget.repairs_used, 1)

    def test_void_credential_binds_one_registered_dispatch(self):
        state = self.breakpoint(RecoveryPoint.DISPATCH_REGISTERED)
        credential = VoidCredential(state.node, 0, 1, "call-1", "startup_error")
        self.assertFalse(credential.applies_to(state))
        self.assertFalse(credential.applies_to(state, call_id="other"))
        self.assertTrue(credential.applies_to(state, call_id="call-1"))
        self.assertEqual(credential.operation_id, "void/0/1/call-1")
        for other in (replace(credential, round=2), replace(credential, cycle=7),
                      replace(credential, node=replace(state.node, target_id="B"))):
            self.assertFalse(other.applies_to(state, call_id="call-1"))
        self.assertFalse(credential.applies_to(self.seal(state), call_id="call-1"))
        for bad in (dict(reason="model_failed"), dict(round=0), dict(call_id=" "), dict(cycle=-1)):
            with self.subTest(bad=bad), self.assertRaises(SchemaValidationError):
                replace(credential, **bad)
        with self.assertRaisesRegex(SchemaValidationError, "void credential"):
            open_cycle(state, CycleOpening(RetryScope(99, ("A",), ()), replace(state.candidate, cycle=99,
                                                                                 candidate_id="new")))


class NodeCycleTests(RecoveryFixture):
    def setUp(self) -> None:
        super().setUp()
        self.run = self.create("multi")
        self.a, self.b = (NodeKey(self.run, "task", t) for t in ("A", "B"))
        self.milestone = NodeKey(self.run, "milestone", MILESTONE)

    def cycles(self) -> list[int]:
        events = self.events(self.run)
        return [node_cycle(events, n) for n in (self.a, self.b, NodeKey(self.run, "task", "C"), self.milestone)]

    def test_targeted_retry_opens_only_the_selected_cycle(self):
        a, b = self.two_rejects(self.a), self.two_rejects(self.b)
        self.assertEqual([(s.valid_rejects, s.repairs_used) for s in (a, b)], [(2, 1), (2, 1)])

        retry_a = self.retry(self.run, tasks=["A"], reopened=[MILESTONE])
        self.assertEqual(self.cycles(), [retry_a.event_id, 0, 0, 0])  # schedule reopen keeps the milestone cycle
        self.assertTrue(self.store.read_recovery(self.a).cycle_pending)
        self.assertFalse(self.store.read_recovery(self.b).cycle_pending)

        fresh = self.candidate(self.a, retry_a.event_id)
        events = self.events(self.run)
        for forged in (CycleOpening(retry_a, replace(fresh, node=self.b)),
                       CycleOpening(replace(retry_a, task_ids=("A", "B")), fresh),
                       CycleOpening(replace(retry_a, event_id=retry_a.event_id - 1), fresh)):
            with self.subTest(forged=forged), self.assertRaises(SchemaValidationError):
                self.commit(b if forged.candidate.node == self.b else a, forged, "forged")
        self.assertEqual(self.events(self.run), events)

        opened = self.commit(a, CycleOpening(retry_a, fresh), "open-A")
        self.assertEqual((opened.cycle, opened.valid_rejects, opened.repairs_used), (retry_a.event_id, 0, 0))
        self.assertEqual(opened.issues, a.issues)  # same IDs, statuses and history
        self.assertEqual((opened.rounds, opened.reviews, opened.duty), (a.rounds, a.reviews, a.duty))
        self.assertEqual(opened.superseded_candidates[-1], a.candidate)
        self.assertIsNone(opened.pending)
        self.assertEqual(self.store.get_task(self.run, "A")["review_reject_count"], 0)
        self.assertEqual(self.store.get_task(self.run, "B")["review_reject_count"], 2)
        self.assertEqual(self.store.read_recovery(self.b).state, b)
        logged = self.events(self.run)[-1]
        self.assertEqual(logged["kind"], "repair_cycle_opened")
        self.assertEqual(json.loads(logged["payload_json"])["previous_cycle"], 0)
        self.assertEqual(self.commit(a, CycleOpening(retry_a, fresh), "open-A"), opened)
        self.assertIsNone(self.commit(a, CycleOpening(retry_a, fresh), "open-A-again"))

        # Retrying B later must not truncate A's cycle or evidence.
        retry_b = self.retry(self.run, tasks=["B"], reopened=[MILESTONE])
        self.assertEqual(self.cycles(), [retry_a.event_id, retry_b.event_id, 0, 0])
        self.assertEqual(self.store.read_recovery(self.a).state, opened)
        with self.assertRaises(SchemaValidationError):  # A's ledger cannot jump to B's event
            self.commit(opened, CycleOpening(retry_b, self.candidate(self.a, retry_b.event_id)), "open-A-b")

    def test_explicit_milestone_legacy_batch_and_withdrawn_retries(self):
        explicit = self.retry(self.run, milestones=[MILESTONE], reopened=[])
        self.assertEqual(self.cycles(), [0, 0, 0, explicit.event_id])
        batch = self.retry(self.run, tasks=["A", "B"], milestones=[MILESTONE])  # legacy form: all explicit
        self.assertEqual(self.cycles(), [batch.event_id, batch.event_id, 0, batch.event_id])
        self.retry(self.run, tasks=["C"], reopened=[MILESTONE])
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET kind='failure_retry_interrupted' WHERE id=(SELECT MAX(id) FROM events)")
        self.assertEqual(self.cycles(), [batch.event_id, batch.event_id, 0, batch.event_id])

    def test_malformed_retry_targets_are_rejected(self):
        for payload in ({"task_ids": ["A", "A"]}, {"task_ids": "A"}, {"task_ids": [""]},
                        {"milestone_ids": [MILESTONE], "reopened_milestone_ids": [MILESTONE]}):
            with self.subTest(payload=payload), self.assertRaises(SchemaValidationError):
                RetryScope.from_event({"id": 5, "kind": "failure_retried", "payload_json": json.dumps(payload)})
        with self.assertRaises(SchemaValidationError):
            node_cycle([{"id": 5, "run_id": "other", "kind": "failure_retried", "payload_json": "{}"}], self.a)
        with self.assertRaises(SchemaValidationError):
            RetryScope.from_event({"id": 5, "kind": "manual_handoff_returned", "payload_json": "{}"})


class VersionAndCandidateRefTests(RecoveryFixture):
    def test_legacy_and_unknown_runs_stay_isolated(self):
        legacy = NodeKey(self.create("legacy", marker=None), "task", "A")
        before = self.events("legacy")
        view = self.store.read_recovery(legacy)
        self.assertEqual((view.contract, view.state, view.point), (Contract.LEGACY, None, RecoveryPoint.NONE))
        self.assertIsNone(view.budget.repair_limit)
        scope = self.retry("legacy", tasks=["A"])
        with self.assertRaisesRegex(SchemaValidationError, "Legacy"):
            self.store.commit_repair(legacy, CycleOpening(scope, self.candidate(legacy, scope.event_id)),
                                     operation_id="open", expected_revision=0, request_id=None)
        self.assertEqual(len(self.events("legacy")), len(before) + 1)  # only the retry fixture
        with self.store._connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM review_repair_state WHERE run_id='legacy'").fetchone())
        future = NodeKey(self.create("future", marker={"repair_contract": 2}), "task", "A")
        with self.assertRaises(SchemaValidationError):
            self.store.read_recovery(future)
        with self.assertRaises(ValueError):
            self.store.read_recovery(NodeKey("missing", "task", "A"))

    def test_candidate_ref_checks_full_node_identity_in_git(self):
        node = NodeKey(self.create("run-abc"), "task", "A")
        cand = self.candidate(node)
        twins = [replace(cand, node=n) for n in (
            NodeKey("x-run-abc", "task", "A"), NodeKey("run-abc", "milestone", "A"), NodeKey("run-abc", "task", "B"),
        )] + [replace(cand, cycle=4), replace(cand, candidate_id="C99")]
        refs = {candidate_ref(c) for c in (cand, *twins)}
        self.assertEqual(len(refs), len(twins) + 1)
        ref = candidate_ref(cand)
        self.assertTrue(ref.startswith(CANDIDATE_REF_PREFIX))
        self.assertNotIn("run-abc", ref)
        self.repo.git("check-ref-format", ref)

        self.assertEqual(self.repo.read_ref(ref), (None, None))
        with self.assertRaisesRegex(SchemaValidationError, "missing"):
            verify_candidate_ref(cand, ref, commit_sha=None, tree_sha=None)
        self.repo.git("update-ref", ref, cand.candidate_sha, "0" * 40)
        verify_candidate_ref(cand, ref, **dict(zip(("commit_sha", "tree_sha"), self.repo.read_ref(ref))))
        for twin in twins:
            with self.subTest(twin=twin), self.assertRaisesRegex(SchemaValidationError, "another"):
                verify_candidate_ref(twin, ref, commit_sha=cand.candidate_sha, tree_sha=cand.tree_sha)
        moved, _ = self.repo.commit("moved")
        self.repo.git("update-ref", ref, moved, cand.candidate_sha)
        with self.assertRaisesRegex(SchemaValidationError, "moved"):
            verify_candidate_ref(cand, ref, **dict(zip(("commit_sha", "tree_sha"), self.repo.read_ref(ref))))


class BudgetReadingTests(RecoveryFixture):
    def call(self, run: str, call_id: str, **completed) -> None:
        base = {"purpose": "task_review", "call_id": call_id, "role": "task_reviewer", "model": "m",
                "provider": "p", "target_id": "A", "cycle": 0}
        self.log(run, "role_invoked", base)
        self.log(run, "role_completed", {**base, "status": "ok", **completed})

    def test_cumulative_period_and_node_counters_are_independent(self):
        run = self.create("budget")
        node = NodeKey(run, "task", "A")
        state = self.reject(self.start(node))
        self.log(run, "limits_in_force", {"max_invocations": 1})
        self.call(run, "c1", duration_sec=16, cost_usd=0.12)
        self.log(run, "limit_reached", {"limit": "max_invocations"})
        resumed = self.log(run, "limits_in_force", {"max_invocations": 2})  # explicit user resume

        budget = self.store.read_recovery(node).budget
        self.assertEqual((budget.cumulative.invocations, budget.cumulative.model_duration_sec,
                          budget.cumulative.reported_cost_usd), (1, 16.0, 0.12))
        self.assertEqual((budget.period.invocations, budget.period_baseline_event_id), (0, resumed))
        self.assertEqual((budget.cycle, budget.valid_rejects, budget.repairs_used, budget.repair_limit),
                         (0, state.valid_rejects, state.repairs_used, 2))

        self.log(run, "run_paused", {})
        self.log(run, "run_resumed", {})  # an ordinary pause never grants a new period
        self.call(run, "c2")              # no reported cost is not zero cost
        budget = self.store.read_recovery(node).budget
        self.assertEqual((budget.cumulative.invocations, budget.period.invocations), (2, 1))
        self.assertEqual(budget.period_baseline_event_id, resumed)
        self.assertEqual(budget.cumulative.unreported_cost_invocations, 1)
        self.assertEqual(budget.cumulative.reported_cost_usd, 0.12)
        self.assertEqual((budget.valid_rejects, budget.repairs_used), (1, 0))


class RecoveryValueTests(unittest.TestCase):
    def test_idempotent_request_identity(self):
        first = RecoveryRequest("run", "retry", "key-1", ("B", "A"), "gpt@high")
        self.assertEqual(first.targets, ("A", "B"))
        self.assertTrue(RecoveryRequest("run", "retry", "key-1", ("A", "B"), "gpt@high").replays(first))
        self.assertFalse(RecoveryRequest("run", "retry", "key-2", ("A",)).replays(first))
        self.assertFalse(RecoveryRequest("other", "retry", "key-1", ("A",)).replays(first))
        for changed in (dict(targets=("A",)), dict(retry_model=None), dict(operation="handoff")):
            with self.subTest(changed=changed), self.assertRaisesRegex(SchemaValidationError, "conflict"):
                replace(first, **changed).replays(first)
        for bad in (dict(targets=()), dict(targets=("A", "A")), dict(idempotency_key=""), dict(operation="all")):
            with self.subTest(bad=bad), self.assertRaises(SchemaValidationError):
                replace(first, **bad)

    def test_handoff_plan_lists_only_targets_needing_verification(self):
        a, b, c = (NodeKey("run", "task", t) for t in TASKS)
        plan = HandoffPlan("run", MILESTONE, "1" * 40, "2" * 40, (
            HandoffObligation(a, HandoffGroup.VERIFY, ("src/b.py", "src/a.py"), ("B001",)),
            HandoffObligation(b, HandoffGroup.UNTOUCHED, (), ("B001",)),
            HandoffObligation(c, HandoffGroup.RERUN),
        ))
        self.assertEqual(plan.outstanding, (a, c))
        self.assertEqual(plan.obligations[0].paths, ("src/a.py", "src/b.py"))
        invalid = (
            lambda: HandoffObligation(b, HandoffGroup.UNTOUCHED, ("src/a.py",)),
            lambda: HandoffObligation(a, HandoffGroup.VERIFY, ("src/a.py", "src/a.py")),
            lambda: HandoffObligation(a, HandoffGroup.VERIFY, ("../escape.py",)),
            lambda: replace(plan, handoff_sha=plan.baseline_sha),
            lambda: replace(plan, obligations=plan.obligations[:1] * 2),
            lambda: replace(plan, obligations=(HandoffObligation(NodeKey("other", "task", "A"), HandoffGroup.RERUN),)),
            lambda: replace(plan, obligations=(HandoffObligation(NodeKey("run", "milestone", "M2"),
                                                                 HandoffGroup.VERIFY),)),
        )
        for index, build in enumerate(invalid):
            with self.subTest(index=index), self.assertRaises(SchemaValidationError):
                build()



# -- M6-T09: one recovery entry, limit guards before every reservation, cross-phase consistency ------

BLOCKERS = (
    # (label, limits_in_force payload, metered call fields); None marks a user control action.
    ("max_invocations", {"max_invocations": 1}, {}),
    ("max_model_minutes", {"max_model_minutes": 0.25}, {"duration_sec": 16}),
    ("max_reported_cost_usd", {"max_reported_cost_usd": 0.1}, {"cost_usd": 0.12}),
    ("paused", None, None),
    ("stop_requested", None, None),
)
HEX = "a" * 64


def record_nonstart(store, state, call_id):
    item, node = state.rounds[-1], state.node
    payload = dict(purpose="task_repair", call_id=call_id, artifact_key="fix-" + call_id, role="bulk_worker",
                   provider="p", model="m", attempt=1, cycle=state.cycle, round=item.round,
                   candidate_id=state.candidate.candidate_id, review_id=item.trigger_review_id,
                   node_kind="task", target_id=node.target_id)
    store.log_event(node.run_id, "role_invoked", task_id=node.target_id, payload=payload)
    store.log_event(node.run_id, "role_completed", task_id=node.target_id,
                    payload=dict(payload, status="error", failure_kind="startup_error"))


class ReservationGuardTests(RecoveryFixture):
    """Each metered reservation re-reads limits and stop signals under the writer lock (AC18).

    The repair reservation covers a first dispatch, an upgrade and an availability fallback (all go
    through register_repair_call). The review reservation covers a first review, a correction and a
    reviewer fallback (all go through review_dispatch).
    """

    def block(self, run: str, label: str, limits, call) -> None:
        if limits is not None:
            self.log(run, "limits_in_force", limits)
            base = {"purpose": "task_execute", "call_id": "x-" + label, "role": "bulk_worker", "model": "m",
                    "provider": "p", "target_id": "C", "cycle": 0, "artifact_key": "x"}
            self.log(run, "role_invoked", base)
            self.log(run, "role_completed", {**base, "status": "ok", **call})
        elif label == "paused":
            self.store.pause_run(run)
        else:
            self.store.request_run_stop(run)

    def reserve_repair(self, state: NodeState, call_id: str, store: StateStore | None = None) -> bool:
        item = RepairRound(len(state.rounds) + 1, state.pending.request.review_id, state.candidate,
                           tuple(i.id for i in state.unresolved), (A.file,), "p:m", "charged")
        payload = dict(purpose="task_repair", call_id=call_id, artifact_key="fix-" + call_id, role="bulk_worker",
                       provider="p", model="m", attempt=1, cycle=state.cycle, round=item.round,
                       candidate_id=state.candidate.candidate_id, review_id=item.trigger_review_id,
                       node_kind="task", target_id=state.node.target_id)
        return (store or self.store).register_repair_call(
            state, item, last_event=self.events(state.node.run_id)[-1]["id"], payload=payload,
            task_id=state.node.target_id, milestone_id=MILESTONE)

    def reserve_review(self, state: NodeState, call_id: str):
        payload = dict(call_id=call_id, purpose="task_review", role="task_reviewer", provider="p", model="m",
                       context_hash=HEX, template_sha256=HEX, lineup=["p:m"], template_version=1)
        with self.store.review_dispatch(state.pending.request, actor="task_reviewer:m", message="review",
                                        task_id=state.node.target_id, milestone_id=MILESTONE, payload=payload,
                                        expected_attempts=0) as attempt:
            if attempt is not None:
                payload["artifact_key"] = "review-" + call_id
        return attempt

    def test_void_needs_the_registered_call_and_every_attempt_proven_unstarted(self):
        for status in ("ok", "unconfirmed", "startup_error", "mismatch", "fallback"):
            with self.subTest(status=status):
                run = self.create("refund-" + status)
                node = NodeKey(run, "task", "A")
                before = self.reject(self.start(node))
                self.assertTrue(self.reserve_repair(before, "original"))
                state = self.store.get_repair_state(node)
                item = state.rounds[-1]
                call = json.loads(self.events(run, "role_invoked")[-1]["payload_json"])
                if status != "unconfirmed":
                    done = dict(call, status="ok" if status == "ok" else "error", failure_kind="startup_error")
                    if status == "mismatch":
                        done["model"] = "other"
                    self.store.log_event(run, "role_completed", task_id="A", milestone_id=MILESTONE, payload=done)
                if status == "fallback":
                    extra = dict(call, attempt=2, call_id="second", artifact_key="second")
                    self.store.log_event(run, "role_invoked", task_id="A", milestone_id=MILESTONE, payload=extra)
                    self.store.log_event(run, "role_completed", task_id="A", milestone_id=MILESTONE,
                                         payload=dict(extra, status="ok"))
                with self.assertRaises(SchemaValidationError):
                    self.store.commit_repair(node, replace(item, billing_status="voided", void_reason="not_dispatched"),
                        expected_revision=state.revision, request_id=item.trigger_review_id, operation_id="unrelated")
                self.assertEqual(self.store.get_repair_state(node), state)
                self.assertEqual(self.store.void_unstarted_task(state), status == "startup_error")
                self.assertEqual(self.store.get_repair_state(node).repairs_used, int(status != "startup_error"))

    def test_every_blocker_stops_repair_and_review_reservations_without_charge(self):
        for label, limits, call in BLOCKERS:
            for kind in ("repair", "review"):
                with self.subTest(blocker=label, reservation=kind):
                    run = self.create(f"guard-{label}-{kind}")
                    node = NodeKey(run, "task", "A")
                    state = self.reject(self.start(node))
                    if kind == "review":
                        state = self.queue(self.seal(self.register(state)))
                    self.block(run, label, limits, call)
                    before = self.events(run)
                    if kind == "repair" or limits is None:
                        with self.assertRaises(RunLimitPause):
                            (self.reserve_repair if kind == "repair" else self.reserve_review)(state, "c1")
                    else:
                        self.assertIsNone(self.reserve_review(state, "c1"))  # the engine records limit_reached
                    self.assertEqual(self.events(run), before, "a blocked reservation writes nothing")
                    view = self.store.read_recovery(node)
                    self.assertEqual(view.state, state)
                    self.assertEqual((view.budget.valid_rejects, view.budget.repairs_used),
                                     (state.valid_rejects, state.repairs_used))
                    self.assertEqual([i.id for i in view.state.unresolved], ["B001", "B002"])
                    with self.store._connect() as conn:  # settle the run so the next sample may start
                        conn.execute("DELETE FROM run_stop_requests WHERE run_id=?", (run,))
                        conn.execute("UPDATE runs SET status='FAILED' WHERE id=?", (run,))

    def test_explicit_resume_alone_reopens_reservations_and_keeps_node_budgets(self):
        for label, limits, call in BLOCKERS[:3]:
            with self.subTest(limit=label):
                run = self.create("resume-" + label)
                node = NodeKey(run, "task", "A")
                state = self.reject(self.start(node))
                self.block(run, label, limits, call)
                self.log(run, "limit_reached", {"limit": label})
                cumulative = self.store.read_recovery(node).budget.cumulative
                # An ordinary pause and resume or a restarted process never grants a new period.
                self.log(run, "run_paused", {})
                self.log(run, "run_resumed", {})
                for store in (self.store, StateStore(self.db_path)):
                    with self.assertRaises(RunLimitPause):
                        self.reserve_repair(state, "early", store)
                self.assertFalse([e for e in self.events(run, "role_invoked")
                                  if json.loads(e["payload_json"])["purpose"] == "task_repair"])

                resumed = self.log(run, "limits_in_force", {**limits, "reason": "resume"})  # explicit resume
                budget = self.store.read_recovery(node).budget
                self.assertEqual((budget.period.invocations, budget.period_baseline_event_id), (0, resumed))
                self.assertEqual(budget.cumulative, cumulative)
                self.assertTrue(self.reserve_repair(state, "after"))
                charged = self.store.read_recovery(node)
                self.assertEqual((charged.budget.valid_rejects, charged.budget.repairs_used), (1, 1))
                self.assertEqual(charged.point, RecoveryPoint.DISPATCH_REGISTERED)
                self.assertEqual(charged.budget.cumulative.invocations, cumulative.invocations + 1)
                self.assertEqual(charged.budget.period.invocations, 1)
                # A repeated delivery of the same reservation is refused, never charged twice.
                with self.assertRaises(SchemaValidationError):
                    self.reserve_repair(state, "after")
                self.assertEqual(self.store.read_recovery(node).budget.repairs_used, 1)


class AutoApplyHoldTests(RecoveryFixture):
    """Diagnosis never reopens a node with unresolved review duty (AC21); an open decision holds it in the store."""

    def test_unresolved_node_is_held_by_diagnosis_or_by_the_open_decision(self):
        from vibebaton import diagnosis
        from vibebaton.db import ActiveRunError
        from vibebaton.schemas import RunStatus, TaskStatus

        retry = {"diagnosis_id": "d1", "failure_epoch": 0, "category": "transient",
                 "recommended_action": {"kind": "retry"}}
        for with_decision in (False, True):
            with self.subTest(open_decision=with_decision):
                run = self.create(f"hold-{int(with_decision)}")
                node = NodeKey(run, "task", "A")
                state = self.reject(self.start(node))
                if with_decision:
                    self.store.open_decision(run, "general", MILESTONE, "A", state.candidate.candidate_sha)
                self.store.update_task(run, "A", status=TaskStatus.FAILED)
                self.store.update_run_status(run, RunStatus.FAILED, summary="failed")
                plan, reason = diagnosis.auto_apply_plan(self.store, run, retry)
                if with_decision:
                    self.assertIsNone(reason)
                    with self.assertRaises(ActiveRunError):
                        self.store.retry_failed_run(run, **plan, actor="engine", source="auto_apply")
                else:
                    self.assertEqual((plan, reason), (None, "open_review"))
                self.assertEqual(self.store.get_repair_state(node), state)
                self.assertEqual(self.store.get_run(run)["status"], RunStatus.FAILED)
                self.assertFalse(self.events(run, "failure_retried"))


class UnifiedTaskRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """The scheduler's task entry after a limit pause, a user pause or a pending decision.

    Real Git, SQLite and gates; scripted transport. Re-entering the task is what a restart, an
    explicit resume or an approved decision does, so all three share these checks.
    """

    def setUp(self) -> None:
        from tests import test_repair_engine as engine_tests

        loop = engine_tests.TaskLoopTests()
        loop.enterContext = self.enterContext
        loop.prepare(limit=2)
        self.loop, self.case, self.store, self.node = loop, loop.case, loop.case.store, loop.node

    async def enter(self, replies, success: bool) -> NodeState:
        self.loop.replies = list(replies)
        result = await self.case.engine._execute_task(**self.loop.args)
        self.assertEqual(result, success, self.store.get_task("run", "T1")["last_error"])
        self.assertFalse(self.loop.replies)
        return self.store.get_repair_state(self.node)

    async def scheduled(self, replies, success=True) -> NodeState:
        """Exercise the scheduler's admission before the existing task's recovery entry."""
        args = {k: v for k, v in self.loop.args.items() if k not in ("spec", "milestone_id")}
        # Stop at this task's completion without starting its dependent or the milestone review.
        ms = replace(args["plan"].milestones[0], tasks=[self.loop.task])
        self.loop.replies = list(replies)
        with mock.patch.object(self.case.engine, "_run_milestone_gate_and_review", return_value=True) as delivery:
            result = await self.case.engine._execute_milestone(
                **args, milestone=ms, dev_branch="dev", rfc_text=self.case.rfc_path.read_text())
        self.assertEqual(result, success, self.store.get_task("run", "T1")["last_error"])
        self.assertEqual(delivery.await_count, int(success))
        self.assertFalse(self.loop.replies)
        self.assertFalse(self.case.events("dag_deadlock"))
        return self.store.get_repair_state(self.node)

    def purposes(self) -> list[str]:
        return [e["purpose"] for e in self.case.events("role_invoked")]

    def explicit_resume(self, limits: dict) -> int:
        self.store.resume_run("run")
        self.store.log_event("run", "limits_in_force", payload={**limits, "reason": "resume"})
        return self.store.get_events("run", limit=-1)[-1]["id"]

    def assert_merged_once(self) -> None:
        self.assertEqual(len(self.case.events("task_passed")), 1)
        self.assertEqual(self.loop.git("rev-list", "--count", self.case.start + "..ms"), "1")
        self.assertEqual(self.loop.git("show", "ms:" + self.loop.path), self.loop.right)

    async def test_limit_before_repair_resumes_the_stored_rejection_once(self):
        self.store.log_event("run", "limits_in_force", payload={"max_invocations": 2})
        paused = await self.enter([self.loop.wrong, "MINOR_FIX"], False)
        self.assertEqual(recovery_point(paused), RecoveryPoint.REJECT_STORED)
        self.assertEqual((paused.valid_rejects, paused.repairs_used), (1, 0))
        self.assertEqual(self.store.get_run("run")["status"], "PAUSED")
        self.assertEqual(self.purposes(), ["task_execute", "task_review"])
        usage = self.store.read_recovery(self.node).budget.cumulative

        # A restart while still paused dispatches nothing and changes nothing.
        await self.enter([], False)
        self.assertEqual(self.store.get_repair_state(self.node), paused)
        self.assertEqual(self.purposes(), ["task_execute", "task_review"])

        resumed = self.explicit_resume({"max_invocations": 2})
        done = await self.scheduled([self.loop.right, "PASS"])
        self.assertEqual(self.purposes(), ["task_execute", "task_review", "task_repair", "task_review"])
        self.assertEqual(len(self.case.events("task_review_rejected")), 1)  # the stored reject is not recounted
        self.assertEqual((done.repairs_used, done.issues[0].id, len(done.rounds)), (1, "B001", 1))
        self.assertEqual(done.rounds[0].trigger_review_id, paused.pending.request.review_id)
        budget = self.store.read_recovery(self.node).budget
        self.assertEqual(budget.period_baseline_event_id, resumed)
        self.assertEqual(budget.period.invocations, 2)
        self.assertEqual(budget.cumulative.invocations, usage.invocations + 2)
        self.assert_merged_once()
        self.assertEqual(self.store.get_task("run", "T1")["status"], "PASSED")

    async def test_limit_before_initial_review_dispatches_the_stored_request(self):
        self.store.log_event("run", "limits_in_force", payload={"max_invocations": 1})
        paused = await self.enter([self.loop.right], False)
        self.assertEqual(recovery_point(paused), RecoveryPoint.AWAITING_REVIEW)
        self.assertEqual(self.purposes(), ["task_execute"])
        request = paused.pending.request

        self.explicit_resume({"max_invocations": 1})  # the same limit: exactly one more call
        done = await self.scheduled(["PASS"])
        review, = [e for e in self.case.events("role_invoked") if e["purpose"] == "task_review"]
        self.assertEqual((review["review_id"], review["candidate_id"]),
                         (request.review_id, paused.candidate.candidate_id))
        self.assertEqual(done.reviews[-1].review.request, request)
        self.assertEqual(len(self.case.events("repair_started")), 1)  # no second start, no new candidate
        self.assert_merged_once()

    async def test_selected_retry_reopens_only_the_exhausted_cycle(self):
        from vibebaton.schemas import RunStatus, TaskStatus

        bad = self.loop.wrong
        original = await self.enter([bad, "MINOR_FIX", bad + "first", "MINOR_FIX",
                                     bad + "second", "MINOR_FIX"], False)
        self.assertEqual((original.valid_rejects, original.repairs_used), (3, 2))
        self.assertEqual(self.store.get_task("run", "T1")["status"], "FAILED")
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        self.store.update_run_status("run", RunStatus.FAILED)
        self.store.retry_failed_run("run", retry_task_ids=["T1"], idempotency_key="T1-once", resume_message="go")
        retry = self.store.read_recovery(self.node)
        self.assertTrue(retry.cycle_pending)
        done = await self.scheduled([self.loop.right, "PASS"])
        self.assertEqual((done.repairs_used, done.valid_rejects, done.cycle), (1, 0, retry.cycle))
        self.assertEqual(done.rounds[:-1], original.rounds)
        self.assertEqual(done.reviews[:-1], original.reviews)
        self.assertEqual(done.rounds[-1].trigger_review_id, original.pending.request.review_id)
        self.assertEqual(done.reviews[-1].review.request.required_issue_ids, ("B001",))
        self.assertNotEqual(done.gate_suite, original.gate_suite)
        self.assertFalse(self.store.read_recovery(self.node).cycle_pending)
        self.assertEqual(self.purposes().count("task_execute"), 1)
        self.assertEqual(len(self.case.events("repair_cycle_opened")), 1)
        self.assertIsNone(self.store.get_task("run", "T1")["last_error"])
        self.assert_merged_once()

    async def test_sealed_delta_reuses_receipts_before_review_and_correction(self):
        class Crash(BaseException):
            pass

        commit = self.store.commit_repair

        def stop_before_queue(node, change, **kwargs):
            if isinstance(change, ReviewDispatch) and change.request.required_issue_ids:
                raise Crash()
            return commit(node, change, **kwargs)

        with mock.patch.object(self.store, "commit_repair", side_effect=stop_before_queue):
            with self.assertRaises(Crash):
                await self.enter([self.loop.wrong, "MINOR_FIX", self.loop.right], False)
        sealed = self.store.get_repair_state(self.node)
        self.assertEqual(recovery_point(sealed), RecoveryPoint.CANDIDATE_SEALED)
        before = self.case.events("gate_receipt")
        self.store.log_event("run", "limits_in_force", payload={"max_invocations": 3})
        queued = await self.scheduled([], False)
        self.assertEqual(recovery_point(queued), RecoveryPoint.AWAITING_REVIEW)
        self.assertEqual(queued.pending.request.required_issue_ids, ("B001",))
        self.assertFalse(self.store.try_dispatch_task("run", "T1"))
        self.explicit_resume({"max_invocations": 1})
        correcting = await self.scheduled(["invalid"], False)
        self.assertEqual(correcting.pending.request, replace(queued.pending.request, correction=1))
        self.explicit_resume({"max_invocations": 1})
        done = await self.scheduled(["PASS"])
        self.assertEqual((done.rounds, done.repairs_used), (sealed.rounds, 1))
        self.assertEqual(self.purposes(), ["task_execute", "task_review", "task_repair", "task_review", "task_review"])
        self.assertEqual(self.case.events("gate_receipt"), before)
        self.assert_merged_once()

    async def test_user_pause_and_stop_before_repair_never_charge_and_plain_resume_continues(self):
        for action in ("pause", "stop"):
            with self.subTest(action=action):
                self.setUp()
                respond = self.loop.respond

                def respond_then_block(*args, **kw):
                    result = respond(*args, **kw)
                    if self.loop.calls[-1] == "task_review":
                        (self.store.pause_run if action == "pause" else self.store.request_run_stop)("run")
                    return result

                self.case.cli.side_effect = respond_then_block
                paused = await self.enter([self.loop.wrong, "MINOR_FIX"], False)
                self.assertEqual((recovery_point(paused), paused.repairs_used), (RecoveryPoint.REJECT_STORED, 0))
                self.assertNotIn("task_repair", self.purposes())
                self.assertFalse(self.case.events("repair_routing"))
                if action == "stop":
                    continue
                self.case.cli.side_effect = respond
                self.store.resume_run("run")
                await self.enter([self.loop.right, "PASS"], True)
                self.assertEqual(self.purposes().count("task_repair"), 1)
                self.assert_merged_once()

    async def test_pending_decision_or_moved_checkout_keeps_the_scene(self):
        self.store.log_event("run", "limits_in_force", payload={"max_invocations": 2})
        paused = await self.enter([self.loop.wrong, "MINOR_FIX"], False)
        self.store.resume_run("run")
        self.store.log_event("run", "limits_in_force", payload={"max_invocations": 9, "reason": "resume"})
        decision = self.store.open_decision("run", "general", "M1", "T1", paused.candidate.candidate_sha)
        calls = self.purposes()
        await self.enter([], False)
        self.assertEqual(self.case.events("repair_stopped")[-1]["reason"], "pending_task_decision")
        self.assertEqual((self.purposes(), self.store.get_repair_state(self.node)), (calls, paused))
        self.store.resolve_decision("run", "approve", "", decision_id=decision)

        workdir = Path(self.store.get_task("run", "T1")["worktree_path"])
        self.loop.git("-C", str(workdir), "commit", "--allow-empty", "-q", "-m", "manual")
        await self.enter([], False)
        self.assertEqual(self.case.events("repair_stopped")[-1]["reason"], "unowned_checkout")
        self.assertEqual((self.purposes(), self.store.get_repair_state(self.node)), (calls, paused))
        self.assertEqual(self.loop.git("rev-parse", "ms"), self.case.start)


class MilestoneReviewRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_milestone_after_repair_before_review(self):
        from tests.test_repair_milestones import MilestoneLoopTests

        loop = MilestoneLoopTests()
        loop.enterContext = self.enterContext
        loop.prepare()
        loop.store.log_event("run", "limits_in_force", payload={"max_invocations": 2})
        with self.assertRaises(RunLimitPause):
            await loop.execute()
        state = loop.store.get_repair_state(loop.node)
        self.assertEqual(recovery_point(state), RecoveryPoint.AWAITING_REVIEW)
        self.assertEqual(loop.calls, ["review", "medium"])
        loop.store.pause_run("run")
        loop.store.resume_run("run")
        loop.store.log_event("run", "limits_in_force", payload={"max_invocations": 3, "reason": "resume"})
        self.assertTrue(await loop.execute(), [e["message"] for e in loop.store.get_events("run")
                                               if e["kind"] == "milestone_blocked"])
        self.assertEqual(loop.calls, ["review", "medium", "review", "high", "review"])
        final = loop.store.get_repair_state(loop.node)
        self.assertEqual(final.reviews[1].review.request, state.pending.request)
        self.assertEqual(len(loop.case.events("gate_receipt")), 6)


if __name__ == "__main__":
    unittest.main()

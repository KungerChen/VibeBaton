"""Phase 32 M6-T04: purpose-bound approvals and exact, per-file repair authorization.

A path request is settled only by a human naming the decision, policy version, idempotency
key and the digest of the request stored by the engine. Every other route (legacy selectors,
same-kind bulk approval, policy application, CLI or MCP without an ID) can only view or reject.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from tests import test_repair_scope as scoped
from tests.test_web_server import WebServerTestCase
from vibebaton import cli, mcp_server
from vibebaton.db import DecisionConflictError, StateStore
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.review_repair import (
    ApprovalPurpose, Candidate, ExactGrant, Finding, NodeKey, NodeState, OuterScope, Pending, RepairBaseline,
    RepairPath, Review, ReviewRequest, ScopeRequest,
)
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec, VerdictKind

FILE = "ui/[id].tsx"
TEST = "tests/test_lookup.py"


def seed(store: StateStore, repo: Path, run_id: str = "run") -> tuple[NodeKey, str, ScopeRequest]:
    """A v1 task with one rejection and an engine-generated exact path request."""
    rfc = repo / "RFC.md"
    rfc.write_text("# RFC\n", encoding="utf-8")
    store.create_run(repo, rfc, run_id=run_id)
    tasks = [TaskSpec("T1", "lookup", allowed_paths=["src/**"]), TaskSpec("T2", "sibling")]
    store.register_plan(run_id, PlanDAG("1", "small", [MilestoneSpec("M1", "delivery", tasks=tasks)]))
    with store._connect() as conn:
        conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                     (json.dumps({"repair_contract": 1}), run_id))
    node = NodeKey(run_id, "task", "T1")
    before = Candidate(node, 0, "C17", "a" * 40, "b" * 40, "c" * 40)
    request = ReviewRequest("R1", before, "task", (), ())
    store.commit_repair(node, NodeState(node, 0, 2, before, pending=Pending("review", request)),
                        expected_revision=None, operation_id="start", request_id=None)
    finding = Finding(FILE, "bug", "wrong preset", "AC-1", "fix lookup", "run test", 1)
    store.commit_repair(node, Review(request, "reviewer", VerdictKind.MINOR_FIX, "listed", (finding,)),
                        expected_revision=0, operation_id="review", request_id="R1")
    scope = ScopeRequest(RepairBaseline(before, 1), (
        RepairPath("B001", FILE, "modify", "responsible function"),
        RepairPath("B001", TEST, "create", "regression test"),
    ))
    return node, store.request_repair_paths(scope, "M1"), scope


def digest_of(scope: ScopeRequest) -> str:
    return hashlib.sha256(json.dumps(asdict(scope), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class StoreFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.node, self.key, self.scope = seed(self.store, self.repo)
        self.digest = digest_of(self.scope)

    def events(self, kind: str, run_id: str = "run") -> list[dict]:
        return [json.loads(e["payload_json"]) for e in self.store.get_events(run_id, limit=-1) if e["kind"] == kind]

    def approve(self, key: str = "k-approve", **changes):
        fields = dict(decision_id=self.key, expected_policy_version=0, idempotency_key=key,
                      repair_paths_digest=self.digest)
        fields.update(changes)
        return self.store.resolve_decision("run", "approve", "reviewed each file", **fields)

    def assert_unconsumed(self) -> None:
        self.assertEqual([d["decision_id"] for d in self.store.list_open_decisions("run")], [self.key])
        self.assertEqual(self.store.repair_grants(self.node), ())
        self.assertFalse([e for e in self.events("human_decision") if e.get("decision_id") == self.key])
        self.assertFalse(self.events("auto_approved"))
        self.assertEqual(self.store.get_task("run", "T1")["status"], "WAITING_HUMAN")

    def tamper_waiting(self, path: str) -> None:
        with self.store._connect() as conn:
            row = conn.execute("SELECT id, payload_json FROM events WHERE kind='waiting_human_decision'").fetchone()
            payload = json.loads(row["payload_json"])
            payload["repair_paths"]["missing"][0]["path"] = path
            conn.execute("UPDATE events SET payload_json=? WHERE id=?", (json.dumps(payload), row["id"]))


class ExactPathApprovalTests(StoreFixture):
    def test_request_is_published_with_its_canonical_digest(self):
        binding = self.store.get_repair_state(self.node).approval
        payload = self.store.waiting_decision_payloads("run")[self.key]
        self.assertEqual((binding.purpose, binding.repair_paths_digest), (ApprovalPurpose.PATHS, self.digest))
        self.assertEqual((payload["purpose"], payload["repair_paths_digest"], payload["cycle"]),
                         ("repair_paths", self.digest, 0))
        self.assertEqual([(p["issue_id"], p["operation"], p["path"], p["reason"])
                          for p in payload["repair_paths"]["missing"]],
                         [("B001", "modify", FILE, "responsible function"), ("B001", "create", TEST, "regression test")])
        self.assertEqual(self.store.repair_grants(self.node), ())

    def test_every_unconfirmed_route_is_refused(self):
        routes = {
            "legacy run approval": lambda: self.store.record_human_decision("run", "approve"),
            "legacy task approval": lambda: self.store.record_human_decision("run", "approve", task_id="T1"),
            "inferred single decision": lambda: self.approve("k1", decision_id=None),
            "task selector without id": lambda: self.approve("k2", decision_id=None, task_id="T1"),
            "missing policy version": lambda: self.approve("k3", expected_policy_version=None),
            "missing idempotency key": lambda: self.approve(None),
            "missing digest": lambda: self.approve("k4", repair_paths_digest=None),
            "forged digest": lambda: self.approve("k5", repair_paths_digest="0" * 64),
            "uppercase digest": lambda: self.approve("k6", repair_paths_digest=self.digest.upper()),
            "policy application": lambda: self.approve("k7", source="policy_apply"),
            "same-kind bulk approval": lambda: self.approve("k8", auto_approve_same_kind=True),
            "old policy version": lambda: self.approve("k9", expected_policy_version=7),
        }
        for name, route in routes.items():
            with self.subTest(route=name):
                with self.assertRaises(ValueError):
                    route()
                self.assert_unconsumed()

    def test_human_digest_approval_grants_only_listed_operations_once(self):
        binding = self.store.get_repair_state(self.node).approval
        result = self.approve()
        self.assertEqual(result, {"run_status": "RUNNING", "remaining_open_decisions": 0,
                                  "should_start_daemon": True})
        # Approval, authorization record and next step land together.
        decision, = self.events("human_decision")
        self.assertEqual((decision["purpose"], decision["repair_paths_digest"], decision["source"]),
                         ("repair_paths", self.digest, "human"))
        self.assertEqual(decision["repair_grants"], [dict(issue_id="B001", operation="modify", path=FILE),
                                                     dict(issue_id="B001", operation="create", path=TEST)])
        self.assertEqual(self.store.get_task("run", "T1")["status"], "PENDING")
        self.assertEqual(self.store.read_approval(binding), binding)
        grants = self.store.repair_grants(self.node)
        self.assertEqual(grants, (ExactGrant(self.node, 0, FILE, "modify", "B001"),
                                  ExactGrant(self.node, 0, TEST, "create", "B001")))
        before = self.scope.baseline.candidate
        outer = OuterScope(grants=grants)
        self.assertTrue(outer.permits(before, FILE, "modify", "B001"))
        for path, op, issue, candidate in (
            (FILE, "delete", "B001", before), (FILE, "modify", "B002", before), ("src/other.py", "modify", "B001", before),
            (FILE, "modify", "B001", replace(before, node=replace(self.node, target_id="T2"))),
            (FILE, "modify", "B001", replace(before, cycle=1)),
        ):
            with self.subTest(path=path, op=op, issue=issue, candidate=candidate):
                self.assertFalse(outer.permits(candidate, path, op, issue))
        # Siblings and the parent milestone never inherit the grant.
        self.assertEqual(self.store.repair_grants(NodeKey("run", "task", "T2")), ())
        self.assertEqual(self.store.repair_grants(NodeKey("run", "milestone", "M1")), ())
        # Replays return the stored result; another key finds the decision settled.
        self.assertEqual(self.approve(), result)
        with self.assertRaises(DecisionConflictError):
            self.approve("k-other")
        self.assertEqual(len(self.events("human_decision")), 1)

    def test_reject_is_open_to_old_clients_and_grants_nothing(self):
        self.store.record_human_decision("run", "reject", "too broad")
        self.assertEqual(self.store.get_run("run")["status"], "PAUSED")
        self.assertEqual(self.store.repair_grants(self.node), ())
        self.assertIsNone(self.store.read_approval(self.store.get_repair_state(self.node).approval))
        with self.assertRaises(DecisionConflictError):
            self.approve()

    def test_substituted_paths_never_authorize(self):
        self.tamper_waiting("src/other.py")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.approve()
        self.assert_unconsumed()
        self.tamper_waiting(FILE)
        self.approve()
        self.assertEqual(len(self.store.repair_grants(self.node)), 2)
        self.tamper_waiting("src/other.py")
        self.assertEqual(self.store.repair_grants(self.node), ())

    def test_changed_candidate_or_policy_expires_the_request(self):
        with self.subTest("pending work changed"):
            state = self.store.get_repair_state(self.node)
            with self.store._connect() as conn:
                conn.execute("UPDATE review_repair_state SET revision=?, state_json=? WHERE target_id='T1'",
                             (state.revision + 1, json.dumps(asdict(replace(state, revision=state.revision + 1)))))
            with self.assertRaisesRegex(ValueError, "Stale"):
                self.approve()
            self.assert_unconsumed()
            with self.store._connect() as conn:
                conn.execute("UPDATE review_repair_state SET revision=?, state_json=? WHERE target_id='T1'",
                             (state.revision, json.dumps(asdict(state))))
        with self.subTest("policy switched"):
            baseline = self.store.append_policy_baseline("run", ["final_merge"], 0, "baseline", include_decisions=True)
            self.assertEqual(baseline["newly_exempt_decision_ids"], [])
            with self.assertRaisesRegex(ValueError, "changed"):
                self.approve(expected_policy_version=0)
            self.assert_unconsumed()
            self.approve(expected_policy_version=1)
            self.assertTrue(self.store.repair_grants(self.node))

    def test_same_kind_bulk_approval_skips_paths_but_rebinds_them(self):
        other = self.store.open_decision("run", "task_scope_amendment", "M1", "T2", "d" * 40)
        with self.assertRaisesRegex(ValueError, "only confirms"):
            self.store.resolve_decision("run", "approve", decision_id=other, expected_policy_version=0,
                                        idempotency_key="digest-on-scope", repair_paths_digest=self.digest)
        self.store.resolve_decision("run", "approve", decision_id=other, auto_approve_same_kind=True)
        self.assertEqual([d["decision_id"] for d in self.store.list_open_decisions("run")], [self.key])
        self.assertEqual(self.store.repair_grants(self.node), ())
        with self.assertRaises(ValueError):
            self.approve()
        self.approve("after-policy", expected_policy_version=1)
        self.assertEqual(len(self.store.repair_grants(self.node)), 2)

    def test_grants_end_with_the_cycle(self):
        self.approve()
        state = self.store.get_repair_state(self.node)
        candidate = replace(state.candidate, cycle=1, candidate_id="C30")
        moved = replace(state, cycle=1, candidate=candidate, pending=None, approval=None,
                        superseded_candidates=(state.candidate,), revision=state.revision + 1)
        with self.store._connect() as conn:
            conn.execute("UPDATE review_repair_state SET revision=?, state_json=? WHERE target_id='T1'",
                         (moved.revision, json.dumps(asdict(moved))))
        self.assertEqual(self.store.repair_grants(self.node), ())

    def test_concurrent_approvals_consume_once_and_launch_once(self):
        barrier = threading.Barrier(2)
        outcomes: list[object] = []

        def attempt(key: str) -> None:
            barrier.wait()
            try:
                outcomes.append(self.approve(key))
            except ValueError as exc:
                outcomes.append(exc)

        threads = [threading.Thread(target=attempt, args=(k,)) for k in ("left", "right")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(type(o).__name__ for o in outcomes), ["DecisionConflictError", "dict"])
        self.assertEqual(len(self.events("human_decision")), 1)
        with self.store._connect() as conn:
            (winner,), = conn.execute("SELECT idempotency_key FROM run_resolve_idempotency").fetchall()
        spawned: list[int] = []
        launch = lambda: spawned.append(1) or 4242  # noqa: E731
        first = self.store.launch_after_resolution("run", launch, idempotency_key=winner)
        again = self.store.launch_after_resolution("run", launch, idempotency_key=winner)
        self.assertEqual((first, again, spawned), ((4242, "RUNNING", None), (4242, "RUNNING", None), [1]))
        self.assertNotIn("daemon_launch", self.approve(winner))
        self.assertEqual(len(self.events("daemon_spawned")), 1)

    def test_manual_upgrade_cannot_pass_an_open_request(self):
        with self.assertRaises(ValueError):
            self.store.escalate_task("run", "T1")
        self.assertFalse(self.store.try_dispatch_task("run", "T1"))
        self.assertFalse(self.store.get_task("run", "T1")["escalated"])

    def test_other_purposes_never_become_file_authority(self):
        repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = StateStore(repo / "state.sqlite")
        node, key, _ = seed(store, repo, run_id="other")
        store.record_human_decision("other", "reject")
        sha = store.get_repair_state(node).candidate.candidate_sha
        for kind, purpose in (("task_scope_amendment", ApprovalPurpose.SCOPE),
                              ("merge_conflict", ApprovalPurpose.CONFLICT)):
            with self.subTest(kind=kind):
                decision = store.open_decision("other", kind, "M1", "T1", sha)
                binding = store.get_repair_state(node).approval
                self.assertEqual(binding.purpose, purpose)
                store.resolve_decision("other", "approve", decision_id=decision)
                self.assertEqual(store.read_approval(binding), binding)
                if purpose == ApprovalPurpose.SCOPE:
                    self.assertIsNone(store.read_approval(replace(binding, purpose=ApprovalPurpose.PATHS,
                                                                  repair_paths_digest=self.digest)))
                self.assertEqual(store.repair_grants(node), ())
                # A forged approval event that claims the path purpose still finds no stored request.
                with store._connect() as conn:
                    row = conn.execute("SELECT id, payload_json FROM events WHERE kind='human_decision' "
                                       "ORDER BY id DESC LIMIT 1").fetchone()
                    payload = dict(json.loads(row["payload_json"]), purpose="repair_paths",
                                   repair_paths_digest=self.digest)
                    conn.execute("UPDATE events SET payload_json=? WHERE id=?", (json.dumps(payload), row["id"]))
                self.assertEqual(store.repair_grants(node), ())


class CliMcpTests(StoreFixture):
    def test_cli_requires_the_id_and_digest(self):
        base = ["resolve", "--repo", str(self.repo), "--run-id", "run", "--decision", "approve"]
        with self.assertRaises(ValueError):
            cli.main(base)
        self.assertEqual(cli.main([*base, "--repair-paths-digest", self.digest]), 1)
        exact = [*base, "--decision-id", self.key, "--expected-policy-version", "0", "--idempotency-key", "cli-1"]
        self.assertEqual(cli.main([*exact, "--repair-paths-digest", "0" * 64]), 1)
        self.assert_unconsumed()
        with patch.object(cli, "_spawn_detached_daemon", return_value=4242) as spawn:
            self.assertEqual(cli.main([*exact, "--repair-paths-digest", self.digest, "--resume"]), 0)
            self.assertEqual(cli.main([*exact, "--repair-paths-digest", self.digest, "--resume"]), 0)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(len(self.store.repair_grants(self.node)), 2)

    def test_mcp_requires_the_id_and_digest(self):
        server = VibeBatonMCPServer(default_repo=self.repo)
        with self.assertRaises(ValueError):
            server.dispatch_tool("baton_resolve", {"run_id": "run", "decision": "approve"})
        exact = {"run_id": "run", "decision": "approve", "decision_id": self.key,
                 "expected_policy_version": 0, "idempotency_key": "mcp-1"}
        for version in (False, 0.0):
            with self.assertRaises(ValueError):
                server.dispatch_tool("baton_resolve", {**exact, "expected_policy_version": version,
                                                        "repair_paths_digest": self.digest})
        for digest in (None, "0" * 64):
            with self.subTest(digest=digest), self.assertRaises(ValueError):
                server.dispatch_tool("baton_resolve", {**exact, **({"repair_paths_digest": digest} if digest else {})})
        self.assert_unconsumed()
        with patch.object(mcp_server, "_spawn_detached_daemon", return_value=4242) as spawn:
            first = server.dispatch_tool("baton_resolve", {**exact, "repair_paths_digest": self.digest})
            again = server.dispatch_tool("baton_resolve", {**exact, "repair_paths_digest": self.digest})
        self.assertEqual((first["resumed_daemon_pid"], again["resumed_daemon_pid"], spawn.call_count), (4242, 4242, 1))
        self.assertEqual(len(self.store.repair_grants(self.node)), 2)


class WebResolveTests(WebServerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store: StateStore = self.server.store
        self.node, self.key, scope = seed(self.store, self.repo)
        self.digest = digest_of(scope)

    def resolve(self, **fields):
        status, _, body = self.send_json("/api/runs/run/resolve", {"decision": "approve", **fields})
        return status, body

    def test_resolve_requires_the_confirmed_digest(self):
        status, _, body = self.get("/api/runs/run")
        self.assertEqual(status, 200, body)
        decision, = body["open_decisions"]
        self.assertEqual((decision["purpose"], decision["repair_paths_digest"], decision["candidate_id"]),
                         ("repair_paths", self.digest, "C17"))
        self.assertEqual([p["path"] for p in decision["repair_paths"]["missing"]], [FILE, TEST])
        exact = dict(decision_id=self.key, expected_policy_version=0, idempotency_key="web-1")
        for fields in ({}, {"repair_paths_digest": self.digest}, exact, {**exact, "repair_paths_digest": "0" * 64},
                       {**exact, "repair_paths_digest": self.digest, "source": "policy_apply"},
                       {**exact, "repair_paths_digest": self.digest, "auto_approve_same_kind": True}):
            with self.subTest(fields=fields):
                status, body = self.resolve(**fields)
                self.assertIn(status, (400, 409), body)
                self.assertEqual([d["decision_id"] for d in self.store.list_open_decisions("run")], [self.key])
        self.assertEqual(self.store.repair_grants(self.node), ())
        for _ in range(2):
            status, body = self.resolve(**exact, repair_paths_digest=self.digest)
            self.assertEqual(status, 200, body)
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertEqual(len(self.store.repair_grants(self.node)), 2)


class EngineGrantTests(unittest.IsolatedAsyncioTestCase):
    """Real worktree, store and dispatch from the M4 harness; only the provider is scripted."""

    async def test_delete_and_both_rename_endpoints_survive_approval(self):
        from vibebaton.review_repair import RelatedPath

        for operation in ("delete", "rename"):
            with self.subTest(operation=operation):
                case = scoped.ScopedEngineTests()
                case.enterContext = self.enterContext
                case.setUp()
                self.addCleanup(case.doCleanups)
                dest = "ui/moved.tsx"
                related = (RelatedPath(dest, "new location"),) if operation == "rename" else ()
                commit = case.store.commit_repair

                def record(node, change, **kwargs):
                    if isinstance(change, Review):
                        finding, limitation = change.blocking_issues
                        change = replace(change, blocking_issues=(replace(finding, related_paths=related), limitation))
                    return commit(node, change, **kwargs)

                with patch.object(case.store, "commit_repair", side_effect=record):
                    case.start_run(paths=())
                files = [FILE, dest] if related else [FILE]
                request = await case.run_repair(operations=dict.fromkeys(files, operation))
                self.assertEqual([(p.path, p.operation) for p in request.missing], [(p, operation) for p in files])
                key = case.store.request_repair_paths(request, "M1")
                case.cli.assert_not_called()
                case.store.resolve_decision("run", "approve", decision_id=key, expected_policy_version=0,
                                            idempotency_key="exact-op", repair_paths_digest=digest_of(request))

                def worker(*args, **kwargs):
                    if related:
                        (case.root / FILE).rename(case.root / dest)
                    else:
                        (case.root / FILE).unlink()
                    return case.reply(files=files)

                case.cli.side_effect = worker
                sample = await case.run_repair()
                self.assertNotIsInstance(sample, ScopeRequest)
                self.assertEqual(case.cli.call_count, 1)
                self.assertEqual(set(case.store.get_repair_state(case.node).rounds[-1].changed_paths), set(files))

    async def test_confirmed_request_unblocks_only_that_repair(self):
        case = scoped.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.start_run(paths=())
        request = await case.run_repair()
        self.assertIsInstance(request, ScopeRequest)
        key = case.store.request_repair_paths(request, "M1")
        digest = case.store.waiting_decision_payloads("run")[key]["repair_paths_digest"]
        self.assertIsInstance(await case.run_repair(), ScopeRequest)  # no authority before approval
        case.cli.assert_not_called()
        case.store.resolve_decision("run", "approve", decision_id=key, expected_policy_version=0,
                                    idempotency_key="engine-1", repair_paths_digest=digest)

        def worker(*args, **kwargs):
            (case.root / FILE).write_text("fixed\n")
            return case.reply()

        case.cli.side_effect = worker
        sample = await case.run_repair()
        self.assertNotIsInstance(sample, ScopeRequest)
        self.assertEqual(case.cli.call_count, 1)
        self.assertEqual(case.store.get_repair_state(case.node).repairs_used, 1)


if __name__ == "__main__":
    unittest.main()

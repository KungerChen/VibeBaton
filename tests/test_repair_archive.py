"""Phase 32 M6-T07: archive, reference ownership and version restoration matrix.

Extends the M6 golden fixtures with real temporary candidate refs, four archiveable
run statuses and explicit restoration steps. Every scenario uses temporary
repositories and SQLite stores; no shared workspace or real run is touched.
"""
from __future__ import annotations

import json
import unittest
from dataclasses import replace

from tests.test_repair_recovery import RecoveryFixture
from vibebaton import git_ops
from vibebaton.db import ActiveRunError, StateStore, registered_candidates
from vibebaton.report import generate_battle_report
from vibebaton.review_repair import (
    ApprovalPurpose, Contract, IssueStatus, NodeKey, RecoveryPoint, candidate_ref,
)
from vibebaton.schemas import RunStatus, SchemaValidationError, VerdictKind

MILESTONE = "M1"


class ArchiveFixture(RecoveryFixture):
    def awaiting_state(self, node: NodeKey):
        return self.queue(self.seal(self.register(self.reject(self.start(node)))))

    def ref_snapshot(self, state) -> dict[str, tuple[str | None, str | None]]:
        return {candidate_ref(c): self.repo.read_ref(candidate_ref(c)) for c in registered_candidates(state)}

    def seal_all(self, state) -> dict[str, tuple[str | None, str | None]]:
        for candidate in registered_candidates(state):
            git_ops.seal_candidate_ref(self.repo.path, candidate)
        return self.ref_snapshot(state)

    def current_state(self, node: NodeKey):
        state = self.store.get_repair_state(node)
        self.assertIsNotNone(state)
        return state

    def set_status(self, run_id: str, status: RunStatus) -> None:
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET status=? WHERE id=?", (status.value, run_id))

    def open_scope(self, state):
        decision_id = self.store.open_decision(
            state.node.run_id, "task_scope_amendment", MILESTONE, state.node.target_id,
            state.candidate.candidate_sha,
        )
        return decision_id, self.current_state(state.node)

    def open_review_retry(self, state):
        decision_id = self.store.open_decision(
            state.node.run_id, "general", MILESTONE, state.node.target_id,
            state.candidate.candidate_sha, reason="review_only",
        )
        return decision_id, self.current_state(state.node)

    def record_usage(self, run_id: str, call_id: str) -> None:
        payload = {
            "purpose": "task_review", "call_id": call_id, "role": "task_reviewer", "model": "m",
            "provider": "p", "target_id": "A", "cycle": 0,
        }
        self.log(run_id, "role_invoked", payload)
        self.log(run_id, "role_completed", {**payload, "status": "ok", "duration_sec": 16, "cost_usd": 0.12})

    def prepare_archive_case(self, status: RunStatus) -> dict:
        run_id = "archive-" + status.value.replace("_", "-")
        node = NodeKey(self.create(run_id), "task", "A")
        state = self.awaiting_state(node)
        if status == RunStatus.PAUSED:
            decision_id, state = self.open_scope(state)
            self.store.pause_run(run_id)
            pending = True
        elif status == RunStatus.WAITING_HUMAN:
            decision_id, state = self.open_review_retry(state)
            pending = True
        else:
            decision_id, state = self.open_scope(state)
            self.store.resolve_decision(run_id, "approve", decision_id=decision_id)
            state = self.current_state(node)
            if status == RunStatus.FAILED:
                self.store.update_run_status(run_id, RunStatus.FAILED)
            else:
                self.set_status(run_id, RunStatus.READY_FOR_FINAL_GATE)
            pending = False
        self.record_usage(run_id, "call-" + status.value)
        refs = self.seal_all(state)
        return {
            "status": status, "run": run_id, "node": node, "state": state,
            "decision_id": decision_id, "pending": pending, "refs": refs,
        }


class ArchiveMatrixTests(ArchiveFixture):
    def test_four_statuses_archive_preserve_ledger_refs_and_unarchive_without_execution(self):
        for status in (RunStatus.PAUSED, RunStatus.WAITING_HUMAN, RunStatus.FAILED, RunStatus.READY_FOR_FINAL_GATE):
            with self.subTest(status=status):
                case = self.prepare_archive_case(status)
                run, node, state, refs = case["run"], case["node"], case["state"], case["refs"]
                before = self.store.read_recovery(node)
                self.assertEqual((before.contract, before.cycle), (Contract.V1, 0))
                self.assertEqual(before.state, state)
                self.assertEqual([(i.id, i.status) for i in state.issues], [
                    ("B001", IssueStatus.PENDING_REVIEW), ("B002", IssueStatus.PENDING_REVIEW),
                ])
                self.assertEqual((state.gate_suite.gate_suite_id, state.gate_suite.receipt_ids), ("S2", ("G2",)))
                self.assertEqual(state.rounds[0].receipt_key, "receipt-1")
                self.assertEqual(state.reviews[0].gate_suite.receipt_ids, ("G1",))
                self.assertEqual(state.pending.request.evidence[-1].id, "G2")
                self.assertEqual((before.budget.cumulative.invocations, before.budget.period.invocations), (1, 1))
                self.assertEqual((before.budget.cumulative.model_duration_sec,
                                  before.budget.period.model_duration_sec), (16.0, 16.0))
                self.assertAlmostEqual(before.budget.cumulative.reported_cost_usd, 0.12)
                self.assertEqual((before.budget.cycle, before.budget.valid_rejects, before.budget.repairs_used,
                                  before.budget.repair_limit), (0, 1, 1, 2))

                self.assertIsNotNone(state.approval)
                self.assertEqual(state.approval.decision_id, case["decision_id"])
                self.assertEqual(state.approval.candidate, state.candidate)
                if status == RunStatus.WAITING_HUMAN:
                    self.assertEqual(state.approval.purpose, ApprovalPurpose.REVIEW_RETRY)
                    self.assertEqual((state.pending.kind, state.pending.decision_id),
                                     ("review_wait", case["decision_id"]))
                else:
                    self.assertEqual(state.approval.purpose, ApprovalPurpose.SCOPE)
                self.assertEqual(len(refs), 2)
                for candidate in registered_candidates(state):
                    ref = candidate_ref(candidate)
                    self.assertIsNotNone(refs[ref][0])
                    self.assertEqual(self.repo.read_ref(ref), refs[ref])
                    self.assertEqual(git_ops.check_candidate_ref(self.repo.path, candidate), ref)

                tasks_before = {t["id"]: t["status"] for t in self.store.get_tasks(run)}
                events_before = self.events(run)
                archived = self.store.archive_run(run, reason="matrix")
                self.assertEqual((archived["status"], archived["archive_reason"]), (status.value, "matrix"))
                self.assertIsNotNone(archived["archived_at"])
                events_archived = self.events(run)
                self.assertEqual([e["kind"] for e in events_archived[len(events_before):]], ["run_archived"])

                view = StateStore(self.db_path).read_recovery(node)
                self.assertEqual(view.contract, Contract.V1)
                self.assertEqual((view.state, view.point, view.budget), (state, before.point, before.budget))
                self.assertEqual([i.id for i in view.state.issues], ["B001", "B002"])
                self.assertEqual(view.state.rounds[0].receipt_key, "receipt-1")
                self.assertEqual(view.state.gate_suite.receipt_ids, ("G2",))
                self.assertEqual([(c.candidate_id, candidate_ref(c)) for c in registered_candidates(view.state)],
                                 [(c.candidate_id, candidate_ref(c)) for c in registered_candidates(state)])
                self.assertEqual(self.ref_snapshot(state), refs)

                payloads = self.store.waiting_decision_payloads(run)
                self.assertEqual(payloads[case["decision_id"]]["candidate_id"], state.candidate.candidate_id)
                self.assertEqual(payloads[case["decision_id"]]["cycle"], state.cycle)
                if case["pending"]:
                    with self.store._connect() as conn:
                        row = conn.execute("SELECT status FROM run_decisions WHERE decision_id=?",
                                           (case["decision_id"],)).fetchone()
                    self.assertEqual(row["status"], "open")
                    self.assertEqual(self.store.list_open_decisions(run), [])
                    self.assertIsNone(self.store.read_approval(state.approval))
                else:
                    self.assertEqual(self.store.read_approval(state.approval), state.approval)
                    self.assertEqual(self.store.list_open_decisions(run), [])

                unarchived = self.store.unarchive_run(run)
                self.assertEqual((unarchived["archived_at"], unarchived["archive_reason"], unarchived["status"]),
                                 (None, None, status.value))
                events_unarchived = self.events(run)
                self.assertEqual([e["kind"] for e in events_unarchived[len(events_archived):]], ["run_unarchived"])
                self.assertEqual({t["id"]: t["status"] for t in self.store.get_tasks(run)}, tasks_before)
                final = StateStore(self.db_path).read_recovery(node)
                self.assertEqual((final.state, final.budget, final.point), (state, before.budget, before.point))
                self.assertEqual([i.id for i in final.state.issues], ["B001", "B002"])
                self.assertEqual(final.state.gate_suite.receipt_ids, ("G2",))
                self.assertEqual(final.state.rounds[0].receipt_key, "receipt-1")
                self.assertEqual(self.ref_snapshot(state), refs)
                if case["pending"]:
                    open_decisions = self.store.list_open_decisions(run)
                    self.assertEqual([d["decision_id"] for d in open_decisions], [case["decision_id"]])
                    self.assertIsNone(self.store.read_approval(state.approval))
                else:
                    self.assertEqual(self.store.read_approval(state.approval), state.approval)


class ArchiveRestoreTests(ArchiveFixture):
    def test_explicit_recovery_per_status_re_reviews_original_candidate(self):
        for status in (RunStatus.PAUSED, RunStatus.WAITING_HUMAN, RunStatus.FAILED, RunStatus.READY_FOR_FINAL_GATE):
            with self.subTest(status=status):
                case = self.prepare_archive_case(status)
                run, node, state, decision_id = case["run"], case["node"], case["state"], case["decision_id"]
                self.store.archive_run(run, reason="restore")
                self.store.unarchive_run(run)
                self.assertEqual(self.store.get_run(run)["status"], status.value)

                if status == RunStatus.PAUSED:
                    with self.assertRaisesRegex(ActiveRunError, "open human decisions"):
                        self.store.resume_run(run)
                    self.store.resolve_decision(run, "approve", decision_id=decision_id)
                    self.assertEqual(self.store.get_run(run)["status"], RunStatus.PAUSED.value)
                    self.assertEqual(self.store.read_approval(state.approval), state.approval)
                    self.store.resume_run(run)
                    review_state = self.store.get_repair_state(node)
                    self.assertEqual(review_state, state)
                elif status == RunStatus.WAITING_HUMAN:
                    self.assertEqual(state.pending.kind, "review_wait")
                    with self.assertRaisesRegex(ActiveRunError, "open human decisions"):
                        self.store.resume_run(run)
                    self.store.resolve_decision(run, "approve", decision_id=decision_id)
                    review_state = self.store.get_repair_state(node)
                    self.assertEqual(review_state.candidate, state.candidate)
                    self.assertEqual((review_state.pending.kind, review_state.pending.request.candidate),
                                     ("review", state.candidate))
                    self.assertNotEqual(review_state.pending.request.review_id, state.pending.request.review_id)
                elif status == RunStatus.FAILED:
                    self.store.retry_failed_run(run)
                    self.assertEqual(self.store.get_run(run)["status"], RunStatus.PAUSED.value)
                    self.assertEqual(self.store.get_repair_state(node), state)
                    self.assertEqual(self.store.read_recovery(node).cycle, 0)
                    self.store.resume_run(run)
                    review_state = state
                else:
                    self.assertEqual(self.store.get_run(run)["status"], RunStatus.READY_FOR_FINAL_GATE.value)
                    self.store.resume_run(run)
                    review_state = state

                self.assertEqual(self.store.get_run(run)["status"], RunStatus.RUNNING.value)
                approved = self.approve(review_state)
                self.assertEqual(approved.candidate, state.candidate)
                self.assertIsNone(approved.pending)
                self.assertEqual((approved.valid_rejects, approved.repairs_used), (0, state.repairs_used))
                self.assertEqual([i.id for i in approved.issues], ["B001", "B002"])
                self.assertTrue(all(i.status == IssueStatus.RESOLVED for i in approved.issues))
                last_review = approved.reviews[-1]
                self.assertEqual(last_review.effective_verdict, VerdictKind.PASS)
                self.assertEqual(last_review.review.request.candidate, state.candidate)
                self.assertEqual(self.ref_snapshot(state), case["refs"])
                self.assertEqual(git_ops.check_candidate_ref(self.repo.path, state.candidate),
                                 candidate_ref(state.candidate))

    def test_unarchive_checks_active_workspace_conflict(self):
        self.assert_restore_conflict(RunStatus.PAUSED)

    def test_unarchive_checks_conflict_for_retryable_failure(self):
        self.assert_restore_conflict(RunStatus.FAILED)

    def assert_restore_conflict(self, status):
        case = self.prepare_archive_case(status)
        run = case["run"]
        self.store.archive_run(run)
        other = self.create("active-conflict")
        self.store.set_run_lineage(other, parent_run_id=None, base_ref="main", start_sha=self.repo.base)
        self.set_status(other, RunStatus.PAUSED)
        events = self.events(run)
        with self.assertRaisesRegex(ActiveRunError, "active run"):
            self.store.unarchive_run(run)
        self.assertIsNotNone(self.store.get_run(run)["archived_at"])
        self.assertEqual(self.events(run), events)
        self.assertEqual(self.ref_snapshot(case["state"]), case["refs"])


class CandidateOwnershipTests(ArchiveFixture):
    def test_unarchive_refuses_missing_or_moved_refs_without_twin_or_branch_substitution(self):
        for damage in ("missing", "moved", "foreign"):
            with self.subTest(damage=damage):
                run = self.create("run-" + damage)
                node = NodeKey(run, "task", "A")
                state = self.two_rejects(node)
                refs = self.seal_all(state)
                twin_node = NodeKey(self.create("x-run-" + damage), "task", "A")
                twin_state = self.two_rejects(twin_node)
                twin_refs = self.seal_all(twin_state)
                self.assertTrue(set(refs).isdisjoint(twin_refs))
                self.set_status(run, RunStatus.FAILED)
                self.store.archive_run(run)

                ref = candidate_ref(state.candidate)
                if damage == "missing":
                    self.repo.git("update-ref", "-d", ref)
                elif damage == "moved":
                    self.repo.git("update-ref", ref, self.repo.base, state.candidate.candidate_sha)
                else:
                    self.repo.git("update-ref", ref, twin_state.candidate.candidate_sha, state.candidate.candidate_sha)
                branch = f"refs/heads/baton/{run}/a"
                self.repo.git("update-ref", branch, state.candidate.candidate_sha)
                before_events = self.events(run)
                with self.assertRaises(git_ops.CandidateRefError) as caught:
                    self.store.unarchive_run(run)
                self.assertEqual(caught.exception.reason, "missing" if damage == "missing" else "moved")
                self.assertIsNotNone(self.store.get_run(run)["archived_at"])
                self.assertEqual(self.events(run), before_events)
                if damage == "missing":
                    self.assertEqual(self.repo.read_ref(ref), (None, None))
                elif damage == "moved":
                    self.assertEqual(self.repo.read_ref(ref), self.repo.read_ref(self.repo.base))
                else:
                    self.assertEqual(self.repo.read_ref(ref)[0], twin_state.candidate.candidate_sha)
                self.assertEqual(self.repo.read_ref(branch)[0], state.candidate.candidate_sha)
                self.assertEqual(self.ref_snapshot(twin_state), twin_refs)

    def test_release_requires_permanent_status_and_finished_children(self):
        parent = self.create("release-parent")
        node = NodeKey(parent, "task", "A")
        state = self.two_rejects(node)
        refs = self.seal_all(state)
        child = self.create("release-child")
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET parent_run_id=? WHERE id=?", (parent, child))

        for status in (RunStatus.PAUSED, RunStatus.WAITING_HUMAN, RunStatus.FAILED, RunStatus.READY_FOR_FINAL_GATE):
            with self.subTest(status=status):
                self.set_status(parent, status)
                events = self.events(parent)
                with self.assertRaises(ActiveRunError):
                    self.store.release_candidate_refs(parent)
                self.assertEqual(self.ref_snapshot(state), refs)
                self.assertEqual(self.events(parent), events)

        self.set_status(parent, RunStatus.COMPLETED)
        self.set_status(child, RunStatus.FAILED)
        with self.assertRaisesRegex(ActiveRunError, "Child run"):
            self.store.release_candidate_refs(parent)
        self.assertEqual(self.ref_snapshot(state), refs)
        self.store.archive_run(child)
        with self.assertRaisesRegex(ActiveRunError, "Child run"):
            self.store.release_candidate_refs(parent)
        self.assertEqual(self.ref_snapshot(state), refs)

        self.set_status(child, RunStatus.COMPLETED)
        report = self.store.release_candidate_refs(parent)
        self.assertEqual((sorted(report["released"]), report["missing"], report["moved"]),
                         (sorted(refs), [], []))
        self.assertTrue(all(self.repo.read_ref(ref) == (None, None) for ref in refs))

        settled = self.create("release-superseded")
        settled_node = NodeKey(settled, "task", "A")
        settled_state = self.two_rejects(settled_node)
        settled_refs = self.seal_all(settled_state)
        self.set_status(settled, RunStatus.SUPERSEDED)
        report = self.store.release_candidate_refs(settled)
        self.assertEqual(sorted(report["released"]), sorted(settled_refs))

        lineage_parent = self.create("lineage-parent")
        lineage_child = self.create("lineage-child")
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET parent_run_id=? WHERE id=?", (lineage_parent, lineage_child))
        parent_state = self.two_rejects(NodeKey(lineage_parent, "task", "A"))
        parent_refs = self.seal_all(parent_state)
        self.set_status(lineage_parent, RunStatus.COMPLETED)
        self.set_status(lineage_child, RunStatus.SUPERSEDED)
        report = self.store.release_candidate_refs(lineage_parent)
        self.assertEqual(sorted(report["released"]), sorted(parent_refs))

    def test_release_reports_missing_moved_and_unknown_owners_without_touching_them(self):
        run = self.create("run-abc")
        node = NodeKey(run, "task", "A")
        state = self.two_rejects(node)
        state = self.seal(self.register(state))
        state = self.queue(state)
        current = state.candidate
        earlier = state.rounds[0].input_candidate
        middle = state.rounds[0].output_candidate
        refs = self.seal_all(state)
        self.assertEqual(len(refs), 3)

        twin_node = NodeKey(self.create("x-run-abc"), "task", "A")
        twin_canonical = replace(current, node=twin_node)
        twin_ref = git_ops.seal_candidate_ref(self.repo.path, twin_canonical)
        self.assertNotEqual(candidate_ref(current), twin_ref)
        self.assertEqual(self.repo.read_ref(twin_ref), (current.candidate_sha, current.tree_sha))

        orphan = self.candidate(NodeKey(run, "task", "B"))
        orphan_ref = git_ops.seal_candidate_ref(self.repo.path, orphan)
        unknown_ref = "refs/vibebaton/repair/unknown-owner/unknown-candidate"
        self.repo.git("update-ref", unknown_ref, self.repo.base)
        branch = "refs/heads/task-current"
        self.repo.git("update-ref", branch, current.candidate_sha)

        missing_ref = candidate_ref(earlier)
        moved_ref = candidate_ref(middle)
        released_ref = candidate_ref(current)
        self.repo.git("update-ref", "-d", missing_ref)
        moved_commit, _ = self.repo.commit("moved")
        self.repo.git("update-ref", moved_ref, moved_commit, middle.candidate_sha)
        self.set_status(run, RunStatus.COMPLETED)

        report = self.store.release_candidate_refs(run)
        self.assertEqual((report["released"], report["missing"], report["moved"]),
                         ([released_ref], [missing_ref], [moved_ref]))
        self.assertEqual(self.repo.read_ref(released_ref), (None, None))
        self.assertEqual(self.repo.read_ref(missing_ref), (None, None))
        self.assertEqual(self.repo.read_ref(moved_ref)[0], moved_commit)
        self.assertEqual(self.repo.read_ref(twin_ref), (current.candidate_sha, current.tree_sha))
        self.assertEqual(self.repo.read_ref(orphan_ref), (orphan.candidate_sha, orphan.tree_sha))
        self.assertEqual(self.repo.read_ref(unknown_ref)[0], self.repo.base)
        self.assertEqual(self.repo.read_ref(branch)[0], current.candidate_sha)
        self.assertNotIn(orphan_ref, report["released"] + report["missing"] + report["moved"])
        self.assertNotIn(unknown_ref, report["released"] + report["missing"] + report["moved"])

        logged = self.events(run, "candidate_refs_released")[-1]
        self.assertEqual(logged["actor"], "engine")
        self.assertEqual(json.loads(logged["payload_json"]),
                         {"purge": False, "released": 1, "missing": 1, "moved": 1})

        again = self.store.release_candidate_refs(run)
        self.assertEqual((again["released"], sorted(again["missing"]), again["moved"]),
                         ([], sorted([missing_ref, released_ref]), [moved_ref]))
        self.assertEqual(self.repo.read_ref(twin_ref), (current.candidate_sha, current.tree_sha))
        self.assertEqual(self.repo.read_ref(orphan_ref), (orphan.candidate_sha, orphan.tree_sha))

    def test_explicit_purge_releases_only_exact_refs_of_the_requested_run(self):
        run = self.create("purge-parent")
        node = NodeKey(run, "task", "A")
        state = self.two_rejects(node)
        state = self.seal(self.register(state))
        state = self.queue(state)
        current = state.candidate
        earlier = state.rounds[0].input_candidate
        middle = state.rounds[0].output_candidate
        refs = self.seal_all(state)
        self.assertEqual(len(refs), 3)

        twin_node = NodeKey(self.create("x-purge-parent"), "task", "A")
        twin_canonical = replace(current, node=twin_node)
        twin_ref = git_ops.seal_candidate_ref(self.repo.path, twin_canonical)
        child = self.create("purge-child")
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET parent_run_id=? WHERE id=?", (run, child))

        missing_ref = candidate_ref(earlier)
        moved_ref = candidate_ref(middle)
        intact_ref = candidate_ref(current)
        self.repo.git("update-ref", "-d", missing_ref)
        moved_commit, _ = self.repo.commit("purged-moved")
        self.repo.git("update-ref", moved_ref, moved_commit, middle.candidate_sha)
        self.set_status(run, RunStatus.FAILED)
        self.store.archive_run(run)

        events = self.events(run)
        with self.assertRaises(ActiveRunError):
            self.store.release_candidate_refs(run)
        self.assertEqual(self.events(run), events)

        report = self.store.release_candidate_refs(run, purge=True)
        self.assertEqual((report["released"], report["missing"], report["moved"]),
                         ([intact_ref], [missing_ref], [moved_ref]))
        self.assertEqual(self.repo.read_ref(intact_ref), (None, None))
        self.assertEqual(self.repo.read_ref(missing_ref), (None, None))
        self.assertEqual(self.repo.read_ref(moved_ref)[0], moved_commit)
        self.assertEqual(self.repo.read_ref(twin_ref), (current.candidate_sha, current.tree_sha))
        logged = self.events(run, "candidate_refs_released")[-1]
        self.assertEqual(logged["actor"], "human")
        self.assertEqual(json.loads(logged["payload_json"]),
                         {"purge": True, "released": 1, "missing": 1, "moved": 1})


class VersionRestoreTests(ArchiveFixture):
    def test_legacy_run_restores_under_old_contract_without_new_state(self):
        run = self.create("legacy-restore", marker=None)
        node = NodeKey(run, "task", "A")
        self.store.update_task(run, "A", last_review_json={"summary": "old"}, review_reject_count=3)
        self.assertEqual(self.store.repair_contract(run), Contract.LEGACY)
        view = self.store.read_recovery(node)
        self.assertEqual((view.contract, view.state, view.point, view.cycle), (Contract.LEGACY, None, RecoveryPoint.NONE, 0))
        self.assertFalse(view.cycle_pending)
        self.assertEqual((view.budget.cumulative.invocations, view.budget.valid_rejects,
                          view.budget.repairs_used, view.budget.repair_limit), (0, 0, 0, None))
        self.assertIsNone(self.store.get_repair_state(node))

        self.store.pause_run(run)
        events_before = self.events(run)
        archived = self.store.archive_run(run, reason="legacy archive")
        self.assertEqual((archived["archived_at"] is not None, archived["status"]), (True, RunStatus.PAUSED.value))
        self.assertIn(run, generate_battle_report(self.store, run))
        after_archive = StateStore(self.db_path).read_recovery(node)
        self.assertEqual((after_archive.contract, after_archive.state), (Contract.LEGACY, None))
        self.assertEqual([e["kind"] for e in self.events(run)[len(events_before):]], ["run_archived"])

        unarchived = self.store.unarchive_run(run)
        self.assertEqual((unarchived["archived_at"], unarchived["status"]), (None, RunStatus.PAUSED.value))
        self.assertEqual([e["kind"] for e in self.events(run)[len(events_before):]], ["run_archived", "run_unarchived"])
        self.store.resume_run(run)
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.RUNNING.value)
        self.assertEqual(self.store.repair_contract(run), Contract.LEGACY)
        self.assertEqual(self.store.read_recovery(node).contract, Contract.LEGACY)
        self.assertEqual(json.loads(self.store.get_task(run, "A")["last_review_json"]), {"summary": "old"})
        self.assertEqual(self.store.get_task(run, "A")["review_reject_count"], 3)
        with self.store._connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM review_repair_state WHERE run_id=?", (run,)).fetchone())
            marker = conn.execute("SELECT payload_json FROM events WHERE run_id=? AND kind='run_created'",
                                  (run,)).fetchone()["payload_json"]
        self.assertNotIn("repair_contract", json.loads(marker))

    def test_v1_normal_and_lineage_runs_restore_independently_of_parents(self):
        legacy_root = self.create("legacy-root", marker=None)
        self.set_status(legacy_root, RunStatus.SUPERSEDED)
        normal = self.create("v1-normal", marker={"repair_contract": 1})
        normal_node = NodeKey(normal, "task", "A")
        normal_state = self.awaiting_state(normal_node)
        normal_refs = self.seal_all(normal_state)
        self.set_status(normal, RunStatus.PAUSED)
        self.store.archive_run(normal)
        self.assertEqual(StateStore(self.db_path).read_recovery(normal_node).state, normal_state)
        self.store.unarchive_run(normal)
        self.store.resume_run(normal)
        self.assertEqual(self.store.repair_contract(normal), Contract.V1)
        approved = self.approve(normal_state)
        self.assertEqual((approved.candidate, approved.pending), (normal_state.candidate, None))
        self.assertEqual(self.ref_snapshot(normal_state), normal_refs)
        self.set_status(normal, RunStatus.COMPLETED)

        child = self.create("v1-lineage", marker={"repair_contract": 1})
        self.store.set_run_lineage(child, parent_run_id=legacy_root, base_ref="main", start_sha=self.repo.base)
        self.assertEqual(self.store.get_run(child)["parent_run_id"], legacy_root)
        self.assertEqual(self.store.repair_contract(child), Contract.V1)
        child_node = NodeKey(child, "task", "A")
        child_state = self.awaiting_state(child_node)
        child_refs = self.seal_all(child_state)
        self.set_status(child, RunStatus.PAUSED)
        self.store.archive_run(child)
        archived = StateStore(self.db_path).read_recovery(child_node)
        self.assertEqual((archived.contract, archived.state), (Contract.V1, child_state))
        self.store.unarchive_run(child)
        self.store.resume_run(child)
        approved_child = self.approve(child_state)
        self.assertEqual((approved_child.candidate, approved_child.pending), (child_state.candidate, None))
        self.assertEqual(self.ref_snapshot(child_state), child_refs)
        self.set_status(child, RunStatus.COMPLETED)

        legacy_child = self.create("legacy-child", marker=None)
        self.store.set_run_lineage(legacy_child, parent_run_id=normal, base_ref="main", start_sha=self.repo.base)
        legacy_child_node = NodeKey(legacy_child, "task", "A")
        self.assertEqual(self.store.repair_contract(legacy_child), Contract.LEGACY)
        self.assertEqual(StateStore(self.db_path).read_recovery(legacy_child_node).contract, Contract.LEGACY)
        self.assertEqual(self.store.repair_contract(legacy_root), Contract.LEGACY)
        self.assertIsNone(self.store.read_recovery(NodeKey(legacy_root, "task", "A")).state)
        with self.store._connect() as conn:
            rows = {row["run_id"]: row["count"] for row in conn.execute(
                "SELECT run_id, COUNT(*) AS count FROM review_repair_state GROUP BY run_id")}
        self.assertEqual(rows, {normal: 1, child: 1})

    def test_unknown_contract_is_blocked_before_resume_execution_and_batch_retry(self):
        run = self.create("incompatible", marker={"repair_contract": 2})
        for status, service in [(RunStatus.PAUSED, self.store.resume_run),
                                (RunStatus.PAUSED, self.store.claim_run_execution),
                                (RunStatus.FAILED, self.store.retry_failed_run)]:
            self.set_status(run, status)
            before = self.events(run)
            with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                service(run)
            self.assertEqual(self.events(run), before)
            self.assertEqual(self.store.get_run(run)["status"], status)

    def test_unknown_version_markers_are_read_only_and_rejected(self):
        for marker in (2, None, True, False, "1", 0, -1, 1.0):
            with self.subTest(marker=marker):
                run = self.create(f"unknown-{str(marker).replace('.', '_')}", marker={"repair_contract": marker})
                node = NodeKey(run, "task", "A")
                events = self.events(run)
                with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                    self.store.repair_contract(run)
                with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                    self.store.read_recovery(node)
                with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                    self.store.get_repair_state(node)
                with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                    self.store.freeze_repair_authorization(run, {})
                with self.assertRaisesRegex(SchemaValidationError, "unknown"):
                    self.start(node)
                self.assertEqual(self.events(run), events)
                with self.store._connect() as conn:
                    self.assertIsNone(conn.execute("SELECT 1 FROM review_repair_state WHERE run_id=?", (run,)).fetchone())

    def test_state_without_version_record_is_inconsistent_and_stops(self):
        run = self.create("inconsistent-marker", marker={"repair_contract": 1})
        node = NodeKey(run, "task", "A")
        state = self.awaiting_state(node)
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json='{}' WHERE run_id=? AND kind='run_created'", (run,))
        events = self.events(run)
        with self.assertRaisesRegex(SchemaValidationError, "inconsistent"):
            self.store.repair_contract(run)
        with self.assertRaisesRegex(SchemaValidationError, "inconsistent"):
            self.store.read_recovery(node)
        with self.assertRaisesRegex(SchemaValidationError, "inconsistent"):
            self.store.get_repair_state(node)
        with self.assertRaisesRegex(SchemaValidationError, "inconsistent"):
            self.reject(state)
        self.assertEqual(self.events(run), events)


if __name__ == "__main__":
    unittest.main()

"""Phase 32 M6-T02: candidate refs, archive lifecycle and interruption reconciliation.

Extends the M6 golden fixtures with real candidate refs and linked worktrees, and drives
the scheduler's task entry through a simulated process death and a restart. Every
scenario uses temporary repositories and databases only.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tests import test_repair_engine as engine_tests
from tests.test_repair_recovery import RecoveryFixture
from vibebaton import git_ops
from vibebaton.db import ActiveRunError, StateStore, registered_candidates
from vibebaton.review_repair import (
    Candidate, NodeKey, NodeState, RecoveryPoint, VoidCredential, candidate_ref, recovery_point, registered_dispatch,
)
from vibebaton.schemas import RunStatus, SchemaValidationError


class Crash(BaseException):
    """Process death at a chosen point. Ordinary engine error handling cannot absorb it."""


class LedgerRefs(RecoveryFixture):
    def seal_all(self, state: NodeState) -> dict[str, tuple[str | None, str | None]]:
        for candidate in registered_candidates(state):
            git_ops.seal_candidate_ref(self.repo.path, candidate)
        return self.refs(state)

    def refs(self, state: NodeState) -> dict[str, tuple[str | None, str | None]]:
        return {candidate_ref(c): self.repo.read_ref(candidate_ref(c)) for c in registered_candidates(state)}

    def set_status(self, run: str, status: RunStatus) -> None:
        # Only the run row is under test here; the delivery checks of mark_run_ready are not.
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET status=? WHERE id=?", (status.value, run))

    def checkout_candidate(self, node: NodeKey, label: str) -> Candidate:
        """A candidate whose tree can be checked out on every platform."""
        blob = self.repo.git("hash-object", "-w", "--stdin", stdin=label).stdout.strip()
        tree = subprocess.run(["git", "mktree"], cwd=self.repo.path, check=True, capture_output=True,
                              input=f"100644 blob {blob}\tfile.txt\n".encode()).stdout.decode().strip()
        sha = self.repo.git("commit-tree", tree, "-p", self.repo.base, "-m", label).stdout.strip()
        return Candidate(node, 0, label, self.repo.base, sha, tree)


class CandidateRefTests(LedgerRefs):
    def test_a_missing_directory_with_its_registration_restores_only_its_own_ref(self):
        import shutil

        candidate = self.checkout_candidate(NodeKey(self.create("missing"), "task", "A"), "sealed")
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        workdir = root / "owned"
        sibling = root / "sibling"
        git_ops.seal_candidate_ref(self.repo.path, candidate)
        for p, branch in ((workdir, "recovered"), (sibling, "neighbor")):
            git_ops.create_worktree(self.repo.path, p, branch, candidate.candidate_sha)
        self.assertEqual(workdir.resolve(), root / "owned")
        self.assertTrue((workdir / ".git").is_file())
        shutil.rmtree(workdir)
        git_ops.restore_candidate_checkout(self.repo.path, workdir, "recovered", candidate)
        self.assertEqual((workdir / "file.txt").read_text(), "sealed")
        self.assertEqual(git_ops.check_sealed_candidate(sibling, candidate), "refs/heads/neighbor")
        git_ops.remove_worktree(self.repo.path, workdir, branch_name="recovered")
        git_ops.remove_worktree(self.repo.path, sibling, branch_name="neighbor")


    def test_seal_is_create_only_and_outlives_branch_reset_and_cleanup(self):
        cand = self.candidate(NodeKey(self.create("run-abc"), "task", "A"))
        ref = git_ops.seal_candidate_ref(self.repo.path, cand)
        self.assertEqual(ref, candidate_ref(cand))
        self.assertEqual(git_ops.seal_candidate_ref(self.repo.path, cand), ref)  # replay
        self.assertEqual(self.repo.read_ref(ref), (cand.candidate_sha, cand.tree_sha))
        # create_worktree -B resets the task branch and the task cleanup deletes it.
        branch = "refs/heads/baton/un-abc/a"
        self.repo.git("update-ref", branch, cand.candidate_sha)
        self.repo.git("update-ref", branch, self.repo.base)
        self.repo.git("update-ref", "-d", branch)
        self.repo.git("reflog", "expire", "--expire=now", "--all")
        self.repo.git("gc", "-q", "--prune=now")
        self.assertEqual(git_ops.check_candidate_ref(self.repo.path, cand), ref)

    def test_seal_refuses_moved_refs_and_invalid_candidates(self):
        node = NodeKey(self.create("run-abc"), "task", "A")
        cand, other = self.candidate(node), self.candidate(node)
        ref = candidate_ref(cand)
        self.repo.git("update-ref", ref, other.candidate_sha)
        with self.assertRaises(git_ops.CandidateRefError) as caught:
            git_ops.seal_candidate_ref(self.repo.path, cand)
        self.assertEqual(caught.exception.reason, "moved")
        self.assertEqual(self.repo.read_ref(ref)[0], other.candidate_sha)

        root, _ = self.repo.commit("unrelated", parent=None)
        for bad in (replace(cand, candidate_id="X1", tree_sha=other.tree_sha),
                    replace(cand, candidate_id="X2", base_sha=root),
                    replace(cand, candidate_id="X3", candidate_sha="f" * 40)):
            with self.subTest(bad=bad), self.assertRaises(git_ops.GitError):
                git_ops.seal_candidate_ref(self.repo.path, bad)
            self.assertEqual(self.repo.read_ref(candidate_ref(bad)), (None, None))

    def test_check_never_falls_back_to_a_branch_head(self):
        node = NodeKey(self.create("run-abc"), "task", "A")
        cand = self.candidate(node)
        self.repo.git("update-ref", "refs/heads/baton/un-abc/a", cand.candidate_sha)
        with self.assertRaises(git_ops.CandidateRefError) as caught:
            git_ops.check_candidate_ref(self.repo.path, cand)
        self.assertEqual(caught.exception.reason, "missing")
        git_ops.seal_candidate_ref(self.repo.path, cand)
        self.repo.git("update-ref", candidate_ref(cand), self.candidate(node).candidate_sha)
        with self.assertRaises(git_ops.CandidateRefError) as caught:
            git_ops.check_candidate_ref(self.repo.path, cand)
        self.assertEqual(caught.exception.reason, "moved")

    def test_release_compares_the_exact_ref_and_commit(self):
        cand = self.candidate(NodeKey(self.create("run-abc"), "task", "A"))
        twin = self.candidate(NodeKey(self.create("x-run-abc"), "task", "A"))  # same ID suffix
        for c in (cand, twin):
            git_ops.seal_candidate_ref(self.repo.path, c)
        self.assertEqual(git_ops.release_candidate_ref(self.repo.path, cand), "released")
        self.assertEqual(self.repo.read_ref(candidate_ref(cand)), (None, None))
        self.assertEqual(self.repo.read_ref(candidate_ref(twin))[0], twin.candidate_sha)
        self.assertEqual(git_ops.release_candidate_ref(self.repo.path, cand), "missing")

        moved, _ = self.repo.commit("moved")
        self.repo.git("update-ref", candidate_ref(twin), moved)
        self.assertEqual(git_ops.release_candidate_ref(self.repo.path, twin), "moved")
        self.assertEqual(self.repo.read_ref(candidate_ref(twin))[0], moved)

    def test_checkout_ownership_before_reset_or_cleanup(self):
        node = NodeKey(self.create("run-abc"), "task", "A")
        sealed, unsealed = self.checkout_candidate(node, "sealed"), self.checkout_candidate(node, "unsealed")
        git_ops.seal_candidate_ref(self.repo.path, sealed)
        worktree, branch = self.repo.path.parent / "wt", "baton/un-abc/a"

        def owned() -> bool:
            return git_ops.candidate_checkout_owned(self.repo.path, worktree, branch, (sealed, unsealed))

        def in_worktree(*args: str) -> None:
            subprocess.run(["git", *args], cwd=worktree, check=True, capture_output=True)

        self.assertTrue(owned())                          # nothing to lose
        self.repo.git("branch", branch, unsealed.candidate_sha)
        self.assertFalse(owned())                         # branch holds unsealed work
        self.repo.git("branch", "-f", branch, sealed.candidate_sha)
        self.assertTrue(owned())
        self.repo.git("worktree", "add", "-q", str(worktree), branch)
        self.assertTrue(owned())
        for damage in ("untracked", "modified", "staged"):
            with self.subTest(damage=damage):
                target = worktree / ("draft.txt" if damage == "untracked" else "file.txt")
                target.write_text("human draft", encoding="utf-8")
                if damage == "staged":
                    in_worktree("add", "file.txt")
                self.assertFalse(owned())
                self.assertEqual(target.read_text(encoding="utf-8"), "human draft")
                in_worktree("reset", "-q", "--hard")
                in_worktree("clean", "-qfd")
                self.assertTrue(owned())
        in_worktree("switch", "-q", "--detach")
        self.assertFalse(owned())                         # not on the task branch
        in_worktree("switch", "-q", branch)
        self.repo.git("worktree", "remove", "--force", str(worktree))
        worktree.mkdir()
        (worktree / "file.txt").write_text("unregistered", encoding="utf-8")
        self.assertFalse(owned())


class ArchiveLifecycleTests(LedgerRefs):
    CASES = (
        (RunStatus.PAUSED, RecoveryPoint.DISPATCH_REGISTERED),
        (RunStatus.WAITING_HUMAN, RecoveryPoint.AWAITING_REVIEW),
        (RunStatus.FAILED, RecoveryPoint.REJECT_STORED),
        (RunStatus.READY_FOR_FINAL_GATE, RecoveryPoint.CANDIDATE_SEALED),
    )

    def test_archive_keeps_everything_and_unarchive_only_rechecks(self):
        for status, point in self.CASES:
            with self.subTest(status=status):
                state = self.breakpoint(point)
                run = state.node.run_id
                refs = self.seal_all(state)
                self.set_status(run, status)
                before = self.store.read_recovery(state.node)
                self.store.archive_run(run, reason="later")
                archived = StateStore(self.db_path).read_recovery(state.node)
                self.assertEqual((archived.state, archived.point, archived.budget),
                                 (before.state, point, before.budget))
                self.assertEqual(self.refs(state), refs)

                self.store.unarchive_run(run)
                row = self.store.get_run(run)
                self.assertEqual((row["archived_at"], row["status"]), (None, status))  # no automatic resume
                self.assertEqual(self.store.read_recovery(state.node).state, before.state)
                self.assertEqual([i.id for i in before.state.issues], ["B001", "B002"])
                self.assertEqual(git_ops.check_candidate_ref(self.repo.path, state.candidate),
                                 candidate_ref(state.candidate))
                self.assertEqual(self.refs(state), refs)

    def test_unarchive_refuses_missing_or_moved_candidates(self):
        for damage in ("missing", "moved"):
            with self.subTest(damage=damage):
                run = self.create("lost-" + damage)
                state = self.two_rejects(NodeKey(run, "task", "A"))
                self.seal_all(state)
                self.set_status(run, RunStatus.FAILED)
                self.store.archive_run(run)
                ref = candidate_ref(state.candidate)
                if damage == "missing":
                    self.repo.git("update-ref", "-d", ref)
                else:
                    self.repo.git("update-ref", ref, self.repo.base)
                # A branch at the right commit is no substitute for the candidate ref.
                self.repo.git("update-ref", f"refs/heads/baton/{run}/a", state.candidate.candidate_sha)
                events = self.events(run)
                with self.assertRaises(git_ops.CandidateRefError) as caught:
                    self.store.unarchive_run(run)
                self.assertEqual(caught.exception.reason, damage)
                self.assertIsNotNone(self.store.get_run(run)["archived_at"])
                self.assertEqual(self.events(run), events)
                self.assertEqual(self.repo.read_ref(ref)[0], None if damage == "missing" else self.repo.base)

    def test_release_only_after_permanent_end_and_only_exact_refs(self):
        run = self.create("done")
        state = self.two_rejects(NodeKey(run, "task", "A"))
        refs = self.seal_all(state)
        self.assertGreaterEqual(len(refs), 2)
        twin = self.two_rejects(NodeKey(self.create("x-done"), "task", "A"))
        twin_refs = self.seal_all(twin)

        for status in (RunStatus.FAILED, RunStatus.PAUSED):  # retryable or resumable
            self.set_status(run, status)
            with self.assertRaises(ActiveRunError):
                self.store.release_candidate_refs(run)
        child = self.create("child")
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET parent_run_id=? WHERE id=?", (run, child))
        self.set_status(run, RunStatus.COMPLETED)
        with self.assertRaisesRegex(ActiveRunError, "Child run"):
            self.store.release_candidate_refs(run)
        self.assertEqual(self.refs(state), refs)

        self.set_status(child, RunStatus.COMPLETED)
        earlier = state.rounds[0].input_candidate
        self.assertNotEqual(earlier, state.candidate)
        moved_ref = candidate_ref(earlier)
        self.repo.git("update-ref", moved_ref, self.repo.base)
        report = self.store.release_candidate_refs(run)
        self.assertEqual(report["moved"], [moved_ref])
        self.assertEqual(sorted(report["released"]), sorted(set(refs) - {moved_ref}))
        self.assertEqual(report["missing"], [])
        self.assertEqual(self.repo.read_ref(moved_ref)[0], self.repo.base)  # reported, not deleted
        self.assertEqual(self.refs(twin), twin_refs)
        logged = json.loads(self.events(run, "candidate_refs_released")[-1]["payload_json"])
        self.assertEqual((logged["released"], logged["moved"], logged["purge"]), (len(refs) - 1, 1, False))

        again = self.store.release_candidate_refs(run)
        self.assertEqual((again["released"], sorted(again["missing"])), ([], sorted(report["released"])))

    def test_explicit_purge_releases_a_retryable_run(self):
        run = self.create("purge")
        state = self.two_rejects(NodeKey(run, "task", "A"))
        refs = self.seal_all(state)
        self.set_status(run, RunStatus.FAILED)
        report = self.store.release_candidate_refs(run, purge=True)
        self.assertEqual(sorted(report["released"]), sorted(refs))
        self.assertTrue(all(self.repo.read_ref(r) == (None, None) for r in refs))


class VoidRefundTests(RecoveryFixture):
    def test_registered_dispatch_refunds_once(self):
        state = self.breakpoint(RecoveryPoint.DISPATCH_REGISTERED)
        from tests.test_repair_recovery import record_nonstart

        record_nonstart(self.store, state, "register-1")
        credential = VoidCredential(state.node, state.cycle, registered_dispatch(state).round, "register-1",
                                    "startup_error")
        item = replace(registered_dispatch(state), billing_status="voided", void_reason=credential.reason)

        def void(op: str):
            return self.store.commit_repair(state.node, item, operation_id=op, expected_revision=state.revision,
                                            request_id=item.trigger_review_id)

        with self.assertRaisesRegex(SchemaValidationError, "void evidence"):
            void(replace(credential, call_id="another").operation_id)
        refunded = void(credential.operation_id)
        self.assertEqual((refunded.repairs_used, recovery_point(refunded)), (0, RecoveryPoint.REJECT_STORED))
        self.assertEqual(void(credential.operation_id), refunded)  # duplicate delivery
        void(replace(credential, call_id="call-2").operation_id)    # a second credential refunds nothing
        self.assertEqual(self.store.read_recovery(state.node).state, refunded)
        self.assertEqual(self.store.read_recovery(state.node).budget.repairs_used, 0)
        self.assertEqual(len(self.events(state.node.run_id, "repair_round_voided")), 1)


class SchedulerRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def task(self, *, reviewer="milestone_reviewer", command=True):
        from tests.test_repair_recovery import UnifiedTaskRecoveryTests

        fixture = UnifiedTaskRecoveryTests()
        loop = engine_tests.TaskLoopTests()
        loop.enterContext = self.enterContext
        loop.prepare(limit=2, reviewer=reviewer, command=command)
        fixture.loop, fixture.case, fixture.store, fixture.node = loop, loop.case, loop.case.store, loop.node
        return fixture

    async def test_completed_first_writer_without_sealed_output_requires_explicit_retry(self):
        fx = self.task(command=False)
        call = dict(purpose="task_execute", node_kind="task", target_id="T1", cycle=0, call_id="old")
        fx.store.log_event("run", "role_invoked", task_id="T1", milestone_id="M1", payload=call)
        fx.store.log_event("run", "role_completed", task_id="T1", milestone_id="M1", payload=dict(call, status="ok"))
        await fx.scheduled([], False)
        self.assertEqual(fx.purposes(), ["task_execute"])
        self.assertEqual(fx.case.events("repair_stopped")[-1]["reason"], "unconfirmed_task_dispatch")
        self.assertEqual(fx.store.get_task("run", "T1")["status"], "FAILED")

    async def test_first_writer_crash_preserves_the_draft_and_does_not_redispatch(self):
        fx = self.task()
        def write_then_crash(file, state):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("unfinished", encoding="utf8")
            raise Crash()

        with self.assertRaises(Crash):
            await fx.enter([write_then_crash], False)
        task = fx.store.get_task("run", "T1")
        draft = Path(task["worktree_path"]) / fx.loop.path
        self.assertEqual(draft.read_text(), "unfinished")
        self.assertIsNone(fx.store.get_repair_state(fx.node))
        await fx.scheduled([], False)
        self.assertEqual(fx.purposes(), ["task_execute"])
        self.assertEqual(draft.read_text(), "unfinished")
        self.assertEqual(fx.store.get_task("run", "T1")["status"], "FAILED")

    async def test_known_failed_outputs_remain_charged_until_explicit_retry(self):
        from vibebaton.cli_runner import CLIResult
        from vibebaton.schemas import TaskStatus

        for outcome in ("blocked", "unchanged", "malformed"):
            with self.subTest(outcome=outcome):
                fx = self.task(command=False)

                def worker(file, state):
                    if outcome == "malformed":
                        file.write_text("failed draft", encoding="utf8")
                        return CLIResult("ok", 0, "not json", "", 0, [])
                    raw = dict(candidate_id=state.candidate.candidate_id, repairs=[
                        dict(id="B001", action="blocked" if outcome == "blocked" else "as_suggested",
                             files=[] if outcome == "blocked" else [fx.loop.path],
                             reason="Blocked or no change", verification="Inspect heading")])
                    return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

                before = await fx.enter([fx.loop.wrong, "MINOR_FIX", worker], False)
                self.assertEqual(before.repairs_used, 1)
                self.assertEqual(before.rounds[-1].billing_status, "charged")
                self.assertIsNone(registered_dispatch(before))
                self.assertTrue(before.rounds[-1].failure_key)
                self.assertEqual(len(fx.case.events("repair_attempt_failed")), 1)
                self.assertFalse(fx.store.void_unstarted_task(before))
                self.assertEqual([i.id for i in before.unresolved], ["B001"])
                old = Path(fx.store.get_task("run", "T1")["worktree_path"]) / fx.loop.path
                fx.store.update_milestone("run", "M1", TaskStatus.FAILED)
                fx.store.update_run_status("run", RunStatus.FAILED)
                fx.store.retry_failed_run("run", retry_task_ids=["T1"], resume_message="go")
                final = await fx.scheduled([fx.loop.right, "PASS"])
                self.assertEqual(final.rounds[0], before.rounds[0])
                self.assertEqual(final.repairs_used, 1)
                self.assertEqual(fx.purposes(), ["task_execute", "task_review", "task_repair",
                                                 "task_repair", "task_review"])
                if outcome == "malformed":
                    self.assertEqual(old.read_text(encoding="utf8"), "failed draft")
                fx.assert_merged_once()

    async def test_unreviewed_task_reconciles_git_before_worker_and_exactly_once(self):
        fx = self.task(reviewer=None)
        with mock.patch.object(StateStore, "complete_task", side_effect=Crash()):
            with self.assertRaises(Crash):
                await fx.enter([fx.loop.right], False)
        head = fx.loop.git("rev-parse", "ms")
        before = fx.purposes()
        self.assertEqual(before, ["task_execute"])
        self.assertFalse(fx.case.events("task_passed"))
        await fx.scheduled([])
        fx.assert_merged_once()
        self.assertEqual(fx.loop.git("rev-parse", "ms"), head)
        self.assertEqual(fx.purposes(), before)

    async def test_approved_candidate_survives_removed_branch_and_archive(self):
        fx = self.task(command=False)
        with mock.patch.object(fx.case.engine, "_publish_candidate", side_effect=Crash()):
            with self.assertRaises(Crash):
                await fx.enter([fx.loop.right, "PASS"], False)
        state = fx.store.get_repair_state(fx.node)
        task = fx.store.get_task("run", "T1")
        git_ops.remove_worktree(fx.case.repo, Path(task["worktree_path"]), branch_name=task["branch_name"])
        git_ops.check_candidate_ref(fx.case.repo, state.candidate)
        fx.store.pause_run("run")
        fx.store.archive_run("run")
        fx.store.unarchive_run("run")
        fx.store.resume_run("run")
        await fx.scheduled([])
        fx.assert_merged_once()
        self.assertEqual(fx.purposes(), ["task_execute", "task_review"])

    async def test_login_approval_resumes_review_without_repeating_the_worker(self):
        from vibebaton.cli_runner import CLIResult

        fx = self.task(command=False)

        def auth_failed(*args):
            return CLIResult("auth_failed", 1, "", "login required", 0, [])

        state = await fx.enter([fx.loop.right, auth_failed], False)
        waiting, = fx.store.list_open_decisions("run")
        self.assertEqual(state.pending.kind, "review")
        fx.store.resolve_decision("run", "approve", decision_id=waiting["decision_id"])
        if fx.store.get_run("run")["status"] != RunStatus.RUNNING:
            fx.store.resume_run("run")
        final = await fx.scheduled(["PASS"])
        self.assertEqual(final.reviews[-1].review.request, state.pending.request)
        self.assertEqual(fx.purposes(), ["task_execute", "task_review", "task_review"])
        fx.assert_merged_once()

    async def test_login_approval_continues_with_merged_parallel_work(self):
        """A retried and repaired task shares a file with another task. Git merges both without a conflict."""
        from vibebaton.cli_runner import CLIResult
        from vibebaton.schemas import TaskStatus

        fx = self.task()
        loop, store, rest = fx.loop, fx.store, "\nline" * 9

        def reply(raw):
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        def other_task(text):
            file = fx.case.repo / loop.path
            file.parent.mkdir(exist_ok=True)
            file.write_text(text)
            loop.git("add", loop.path)
            loop.git("commit", "-qm", "other task")
            fx.case.start = loop.git("rev-parse", "HEAD")
            loop.git("update-ref", "refs/heads/ms", fx.case.start)

        def blocked(file, state):
            return reply(dict(candidate_id=state.candidate.candidate_id, repairs=[
                dict(id="B001", action="blocked", files=[], reason="Blocked", verification="Inspect heading")]))

        def accept(file, state, verdict="PASS", result="resolved"):
            if "other" not in file.read_text():
                other_task("<main>" + rest + " other")
            return reply(dict(engine_tests.reviews.initial_pass(), target_id="T1", delta_result="related", verdict=verdict,
                              candidate_id=state.candidate.candidate_id, issue_checks=[
                                  dict(id="B001", result=result, refs=["F1"], evidence="Inspected h1")]))

        def reject(file, state):
            return accept(file, state, "MINOR_FIX", "reopened")

        other_task("<main>" + rest)
        await fx.enter([loop.wrong + rest, "MINOR_FIX", blocked], False)
        store.update_milestone("run", "M1", TaskStatus.FAILED)
        store.update_run_status("run", RunStatus.FAILED)
        store.retry_failed_run("run", retry_task_ids=["T1"], resume_message="go")

        def signed_out(file, state):
            return CLIResult("auth_failed", 1, "", "login required", 0, [])

        # The merged code is repaired as well, in the checkout its gates run in.
        repaired = loop.right.replace("Right", "Repaired") + rest + " other"
        for replies in ([loop.right + rest, accept, signed_out], [reject, repaired, signed_out]):
            waiting = await fx.scheduled(replies, False)
            decision, = store.list_open_decisions("run")
            self.assertEqual(decision["decision_kind"], "general")
            store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
            if store.get_run("run")["status"] != RunStatus.RUNNING:
                store.resume_run("run")
        final = await fx.scheduled([accept])
        self.assertEqual(final.reviews[-1].review.request, waiting.pending.request)
        self.assertEqual((final.cycle, final.repairs_used), (waiting.cycle, 2))
        loop.right = repaired
        fx.assert_merged_once()
        self.assertNotIn("recheck-", loop.git("worktree", "list"))
        with store._connect() as conn:  # the milestone accepts the delivery
            conn.execute("DELETE FROM tasks WHERE id='child'")
            store._require_completed_tasks(conn, "run", "M1")

    async def test_recheck_merge_cleans_up_temporary_recheck_branch(self):
        """One-shot recheck merge removes both the recheck worktree and baton/recheck/<sha>."""
        from vibebaton.cli_runner import CLIResult

        fx = self.task()
        loop, rest = fx.loop, "\nline" * 9

        def other_task(text):
            file = fx.case.repo / loop.path
            file.parent.mkdir(exist_ok=True)
            file.write_text(text)
            loop.git("add", loop.path)
            loop.git("commit", "-qm", "other task")
            fx.case.start = loop.git("rev-parse", "HEAD")
            loop.git("update-ref", "refs/heads/ms", fx.case.start)

        def accept(file, state):
            if "other" not in file.read_text():
                other_task("<main>" + rest + " other")
            return CLIResult("ok", 0, json.dumps(dict(
                engine_tests.reviews.initial_pass(), target_id="T1", verdict="PASS",
                candidate_id=state.candidate.candidate_id,
            )), "", 0, [])

        other_task("<main>" + rest)
        await fx.enter([loop.right + rest, accept, accept], True)
        loop.right = loop.right + rest + " other"
        fx.assert_merged_once()
        self.assertNotIn("recheck-", loop.git("worktree", "list"))
        self.assertEqual(loop.git("branch", "--list", "baton/recheck/*"), "")

    async def test_recheck_rejection_keeps_branch_while_unreferenced_gate_failure_cleans_it(self):
        """A recheck rejection retains baton/recheck/<sha>; a pre-review gate failure deletes it."""
        from vibebaton.cli_runner import CLIResult
        from vibebaton.engine import RepairGateFailed
        from vibebaton.review_repair import GateSuite

        fx = self.task()
        loop, rest = fx.loop, "\nline" * 9

        def other_task(text):
            file = fx.case.repo / loop.path
            file.parent.mkdir(exist_ok=True)
            file.write_text(text)
            loop.git("add", loop.path)
            loop.git("commit", "-qm", "other task")
            fx.case.start = loop.git("rev-parse", "HEAD")
            loop.git("update-ref", "refs/heads/ms", fx.case.start)

        def accept(file, state):
            if "other" not in file.read_text():
                other_task("<main>" + rest + " other")
            return CLIResult("ok", 0, json.dumps(dict(
                engine_tests.reviews.initial_pass(), target_id="T1", verdict="PASS",
                candidate_id=state.candidate.candidate_id,
            )), "", 0, [])

        other_task("<main>" + rest)
        rejected = await fx.enter([loop.right + rest, accept, "MINOR_FIX"], False)
        recheck_branch = "baton/recheck/" + rejected.candidate.candidate_sha
        self.assertIn(recheck_branch, loop.git("branch", "--list", "baton/recheck/*"))
        self.assertNotIn("recheck-", loop.git("worktree", "list"))

        # Unreferenced recheck failure (gate fails before ReviewDispatch commits the recheck candidate):
        fx2 = self.task()
        loop2 = fx2.loop

        def other_task2(text):
            file = fx2.case.repo / loop2.path
            file.parent.mkdir(exist_ok=True)
            file.write_text(text)
            loop2.git("add", loop2.path)
            loop2.git("commit", "-qm", "other task")
            fx2.case.start = loop2.git("rev-parse", "HEAD")
            loop2.git("update-ref", "refs/heads/ms", fx2.case.start)

        def accept2(file, state):
            if "other" not in file.read_text():
                other_task2("<main>" + rest + " other")
            return CLIResult("ok", 0, json.dumps(dict(
                engine_tests.reviews.initial_pass(), target_id="T1", verdict="PASS",
                candidate_id=state.candidate.candidate_id,
            )), "", 0, [])

        other_task2("<main>" + rest)
        orig_validate = fx2.case.engine.validate_candidate
        calls = 0

        async def fail_recheck_gate(candidate, workdir, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RepairGateFailed(GateSuite("g-recheck", (), (), False))
            return await orig_validate(candidate, workdir, **kwargs)

        with mock.patch.object(fx2.case.engine, "validate_candidate", side_effect=fail_recheck_gate):
            await fx2.enter([loop2.right + rest, accept2], False)
        self.assertEqual(calls, 2)
        self.assertNotIn("recheck-", loop2.git("worktree", "list"))
        self.assertEqual(loop2.git("branch", "--list", "baton/recheck/*"), "")

    async def test_recheck_waiting_keeps_referenced_branch_until_merged(self):
        """A recheck that pauses for human decision retains baton/recheck/<sha> until resumed and merged."""
        from vibebaton.cli_runner import CLIResult

        fx = self.task()
        loop, store, rest = fx.loop, fx.store, "\nline" * 9

        def other_task(text):
            file = fx.case.repo / loop.path
            file.parent.mkdir(exist_ok=True)
            file.write_text(text)
            loop.git("add", loop.path)
            loop.git("commit", "-qm", "other task")
            fx.case.start = loop.git("rev-parse", "HEAD")
            loop.git("update-ref", "refs/heads/ms", fx.case.start)

        def accept(file, state):
            if "other" not in file.read_text():
                other_task("<main>" + rest + " other")
            return CLIResult("ok", 0, json.dumps(dict(
                engine_tests.reviews.initial_pass(), target_id="T1", verdict="PASS",
                candidate_id=state.candidate.candidate_id,
            )), "", 0, [])

        def signed_out(file, state):
            return CLIResult("auth_failed", 1, "", "login required", 0, [])

        other_task("<main>" + rest)
        waiting = await fx.enter([loop.right + rest, accept, signed_out], False)
        recheck_branch = "baton/recheck/" + waiting.candidate.candidate_sha
        self.assertIn(recheck_branch, loop.git("branch", "--list", "baton/recheck/*"))
        self.assertNotIn("recheck-", loop.git("worktree", "list"))

        decision, = store.list_open_decisions("run")
        store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
        if store.get_run("run")["status"] != RunStatus.RUNNING:
            store.resume_run("run")
        await fx.scheduled([accept])
        loop.right = loop.right + rest + " other"
        fx.assert_merged_once()
        self.assertNotIn("recheck-", loop.git("worktree", "list"))
        self.assertEqual(loop.git("branch", "--list", "baton/recheck/*"), "")

    async def test_scope_approval_rechecks_the_candidate_without_granting_worker_access(self):
        from vibebaton.cli_runner import CLIResult

        fx = self.task(command=False)

        def amend(file, state):
            reply = dict(target_id="T1", candidate_id=state.candidate.candidate_id,
                         verdict="PLAN_AMENDMENT", summary="clarify", escalate_reason="clarify heading")
            return CLIResult("ok", 0, json.dumps(reply), "", 0, [])

        before = await fx.enter([fx.loop.right, amend], False)
        decision, = fx.store.list_open_decisions("run")
        self.assertEqual(decision["decision_kind"], "task_scope_amendment")
        fx.store.resolve_decision("run", "approve", "Keep the heading", decision_id=decision["decision_id"])
        if fx.store.get_run("run")["status"] != RunStatus.RUNNING:
            fx.store.resume_run("run")
        done = await fx.scheduled(["PASS"])
        self.assertIn("Keep the heading", fx.case.cli.await_args.kwargs["prompt"])
        self.assertEqual(done.candidate, before.candidate)
        self.assertFalse(fx.store.repair_grants(fx.node))
        self.assertEqual(fx.purposes(), ["task_execute", "task_review", "task_review"])
        fx.assert_merged_once()

    async def test_approved_rereview_goes_through_the_scheduler_once(self):
        fx = self.task(command=False)
        before = await fx.enter([fx.loop.right, "invalid", "invalid"], False)
        self.assertEqual(before.pending.kind, "review_wait")
        decision, = fx.store.list_open_decisions("run")
        fx.store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
        if fx.store.get_run("run")["status"] != RunStatus.RUNNING:
            fx.store.resume_run("run")
        final = await fx.scheduled(["PASS"])
        self.assertNotEqual(final.reviews[-1].review.request.review_id, before.pending.request.review_id)
        self.assertEqual(final.candidate, before.candidate)
        self.assertEqual(fx.purposes(), ["task_execute", "task_review", "task_review", "task_review"])
        fx.assert_merged_once()

    async def test_restart_releases_a_proven_nonstart_and_not_an_unknown_call(self):
        from vibebaton.cli_runner import CLIResult

        fx = self.task()
        record = fx.store.log_event

        def after_nonstart(run_id, kind, *args, **kwargs):
            record(run_id, kind, *args, **kwargs)
            if kind == "role_completed" and kwargs["payload"].get("purpose") == "task_repair":
                raise Crash()

        def failed_launch(*args):
            return CLIResult("error", 1, "", "", 0, [], failure_kind="startup_error")

        with mock.patch.object(fx.store, "log_event", side_effect=after_nonstart):
            with self.assertRaises(Crash):
                await fx.enter([fx.loop.wrong, "MINOR_FIX", failed_launch], False)
        self.assertEqual(fx.store.read_recovery(fx.node).point, RecoveryPoint.DISPATCH_REGISTERED)
        done = await fx.scheduled([fx.loop.right, "PASS"])
        self.assertEqual([i.billing_status for i in done.rounds], ["voided", "charged"])
        self.assertEqual(done.repairs_used, 1)
        self.assertEqual(len(fx.case.events("repair_round_voided")), 1)
        fx.assert_merged_once()


class TaskRestartTests(unittest.IsolatedAsyncioTestCase):
    """The scheduler's task entry, killed at one point and then started again on the same files."""

    def setUp(self) -> None:
        loop = engine_tests.TaskLoopTests()
        loop.enterContext = self.enterContext
        loop.prepare(limit=2)
        self.loop, self.case, self.store, self.node = loop, loop.case, loop.case.store, loop.node

    @staticmethod
    def die(*_):
        raise Crash()

    async def crash(self, replies) -> NodeState:
        self.loop.replies = list(replies)
        with self.assertRaises(Crash):
            await self.case.engine._execute_task(**self.loop.args)
        self.assertFalse(self.loop.replies)
        return self.store.get_repair_state(self.node)

    def observe(self) -> dict:
        task = self.store.get_task("run", "T1")
        return dict(state=self.store.get_repair_state(self.node), ms=self.loop.git("rev-parse", "ms"),
                    passed=len(self.case.events("task_passed")), calls=len(self.case.events("role_invoked")),
                    receipts=len(self.case.events("gate_receipt")), worktree=Path(task["worktree_path"]).exists(),
                    branch=self.loop.git("rev-parse", "--verify", "-q", task["branch_name"]))

    async def restart(self, success: bool, reason: str | None) -> dict:
        result = await self.case.engine._execute_task(**self.loop.args)
        self.assertEqual(result, success)
        stops = self.case.events("repair_stopped")
        if reason:
            self.assertEqual(stops[-1]["reason"], reason)
        return stops[-1] if stops else {}

    async def test_registered_repair_is_neither_redispatched_nor_refunded(self):
        state = await self.crash([self.loop.wrong, "MINOR_FIX", self.die])
        self.assertEqual(recovery_point(state), RecoveryPoint.DISPATCH_REGISTERED)
        before = self.observe()
        for _ in range(2):
            stop = await self.restart(False, "dispatch_unconfirmed")
            self.assertEqual(self.observe(), before)
        self.assertEqual((stop["recovery_point"], stop["candidate_ref"]),
                         ("dispatch_registered", candidate_ref(state.candidate)))
        self.assertEqual((state.repairs_used, [i.id for i in state.unresolved]), (1, ["B001"]))
        self.assertEqual(before["ms"], self.case.start)

    async def test_git_merge_before_database_completion_is_recorded_once(self):
        with mock.patch.object(StateStore, "complete_task", side_effect=Crash()):
            state = await self.crash([self.loop.right, "PASS"])
        self.assertEqual(recovery_point(state), RecoveryPoint.MERGE_RECORDED)
        merged = self.loop.git("rev-parse", "ms")
        self.assertNotEqual(merged, self.case.start)
        self.assertNotEqual(self.store.get_task("run", "T1")["status"], "PASSED")
        self.assertFalse(self.case.events("task_passed"))

        calls = len(self.case.events("role_invoked"))
        await self.restart(True, None)
        passed, = self.case.events("task_passed")
        self.assertEqual((passed["commit_sha"], passed["merge_base_sha"]), (merged, self.case.start))
        self.assertEqual(self.loop.git("rev-parse", "ms"), merged)          # never merged twice
        self.assertEqual(self.loop.git("rev-list", "--count", self.case.start + "..ms"), "1")
        self.assertEqual(len(self.case.events("role_invoked")), calls)      # nothing dispatched again
        self.assertEqual(self.store.get_task("run", "T1")["status"], "PASSED")
        self.assertFalse(Path(self.store.get_task("run", "T1")["worktree_path"]).exists())
        git_ops.check_candidate_ref(self.case.repo, state.candidate)       # branch gone, candidate kept

        await self.restart(False, "merge_unverified")                      # a replay completes nothing
        self.assertEqual(len(self.case.events("task_passed")), 1)
        self.assertEqual(self.loop.git("rev-parse", "ms"), merged)

    async def test_unclear_merge_target_keeps_the_scene(self):
        with mock.patch.object(StateStore, "complete_task", side_effect=Crash()):
            await self.crash([self.loop.right, "PASS"])
        moved = self.loop.git("rev-parse", "ms")
        self.loop.git("update-ref", "refs/heads/ms", self.case.start, moved)
        before = self.observe()
        stop = await self.restart(False, "merge_unknown")
        self.assertEqual(stop["recovery_point"], "merge_recorded")
        self.assertEqual(self.observe(), before)
        self.assertEqual((before["ms"], before["passed"], before["worktree"]), (self.case.start, 0, True))

    async def test_lost_or_moved_candidate_ref_is_never_replaced(self):
        state = await self.crash([self.loop.wrong, "MINOR_FIX", self.die])
        ref = candidate_ref(state.candidate)
        self.loop.git("update-ref", "-d", ref)
        before = self.observe()
        await self.restart(False, "candidate_ref_missing")
        self.assertEqual(self.observe(), before)
        self.loop.git("update-ref", ref, self.case.start)
        await self.restart(False, "candidate_ref_moved")
        self.assertEqual(self.observe(), before)
        self.assertEqual(self.loop.git("rev-parse", ref), self.case.start)

    async def test_unsealed_checkout_content_is_left_for_takeover(self):
        state = await self.crash([self.loop.right, self.die])
        self.assertEqual(recovery_point(state), RecoveryPoint.AWAITING_REVIEW)
        draft = Path(self.store.get_task("run", "T1")["worktree_path"]) / "draft.txt"
        draft.write_text("human edit", encoding="utf-8")
        before = self.observe()
        await self.restart(False, "unowned_checkout")
        self.assertEqual(self.observe(), before)
        self.assertEqual(draft.read_text(encoding="utf-8"), "human edit")
        draft.unlink()
        await self.restart(False, "existing_candidate")
        self.assertEqual(self.observe(), before)

    async def test_pending_review_after_repair_keeps_issue_baseline_and_receipts(self):
        state = await self.crash([self.loop.wrong, "MINOR_FIX", self.loop.right, self.die])
        self.assertEqual(recovery_point(state), RecoveryPoint.AWAITING_REVIEW)
        last = state.rounds[-1]
        self.assertEqual((last.output_candidate, state.pending.request.candidate), (state.candidate,) * 2)
        self.assertEqual(state.pending.request.required_issue_ids, ("B001",))
        before = self.observe()
        stop = await self.restart(False, "existing_candidate")
        self.assertEqual(stop["recovery_point"], "awaiting_review")
        after = self.observe()
        self.assertEqual(after, before)
        self.assertEqual((after["state"].issues, after["state"].rounds[-1].input_candidate, after["state"].gate_suite,
                          after["state"].rounds[-1].receipt_key),
                         (state.issues, last.input_candidate, state.gate_suite, last.receipt_key))
        for candidate in (last.input_candidate, last.output_candidate):
            git_ops.check_candidate_ref(self.case.repo, candidate)


if __name__ == "__main__":
    unittest.main()

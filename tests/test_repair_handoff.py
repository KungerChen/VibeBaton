"""Phase 32 M6-T06: per-task attribution and verification of a manual handoff (AC20, AC31).

A repair_contract=1 handoff never writes PASSED in its transaction. It freezes the actual
baseline -> handoff paths and splits the failed tasks into reimplement, verify-only and untouched.
Verify-only tasks pass only after their gate ran on the fixed handed-back commit, which is never
merged again. Store cases run on a temporary SQLite store and real Git objects; engine cases use
the git-free engine harness with scripted gate results.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_engine_poll_and_cleanup as poll
from tests import test_repair_recovery as golden
from vibebaton import diagnosis
from vibebaton.db import StateStore, _plan_handoff, handoff_verification
from vibebaton.diagnosis import DiagnosisError
from vibebaton.engine import OrchestrationEngine
from vibebaton.gates import GateCommandResult, GateSuiteResult
from vibebaton.handoff import changed_files_between
from vibebaton.review_repair import HandoffGroup
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, SchemaValidationError, TaskSpec, TaskStatus

M1 = "M1"
BASE, HEAD = "1" * 40, "2" * 40
ZERO = "Gate `python -m unittest` -> FAIL (exit=5)\nRan 0 tests in 0.000s\nNO TESTS RAN"


def plan(shared: bool = False) -> PlanDAG:
    """A and B fail, C passed. With ``shared`` A and B may both write src/shared.py."""
    extra = ["src/shared.py"] if shared else []
    return PlanDAG("1", "small", [MilestoneSpec(M1, "Handoff", tasks=[
        TaskSpec("A", "Task A", allowed_paths=["src/a.py", "tests/test_a.py", *extra], verify_cmd="test-a"),
        TaskSpec("B", "Task B", allowed_paths=["src/b.py", *extra], verify_cmd="test-b"),
        TaskSpec("C", "Task C", allowed_paths=["src/c.py"], verify_cmd="test-c"),
    ])])


def mark_v1(store: StateStore, run: str) -> None:
    # Production creation stamps the marker in M7. The samples select their version explicitly.
    with store._connect() as conn:
        conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                     (json.dumps(golden.V1), run))


def fail(store: StateStore, run: str, *, b_error: str = "B gate failed") -> None:
    store.update_task(run, "A", status=TaskStatus.FAILED, last_error="A gate failed", review_reject_count=2)
    store.update_task(run, "B", status=TaskStatus.FAILED, last_error=b_error, review_reject_count=2)
    store.update_task(run, "C", status=TaskStatus.PASSED)
    store.update_milestone(run, M1, TaskStatus.FAILED)
    store.update_run_status(run, RunStatus.FAILED, summary="failed")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=f", "-c", "user.email=f@example.invalid", *args], cwd=repo,
                          capture_output=True, text=True, check=True).stdout.strip()


class HandoffStoreFixture(unittest.TestCase):
    v1 = True
    shared = False

    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = tmp / "repo"
        self.repo.mkdir()
        rfc = self.repo / "rfc.md"
        rfc.write_text("Fixture RFC", encoding="utf-8")
        self.store = StateStore(tmp / "state.db")
        self.run = self.store.create_run(self.repo, rfc, run_id="handoff")
        self.store.register_plan(self.run, plan(self.shared))
        if self.v1:
            mark_v1(self.store, self.run)
        fail(self.store, self.run)
        self.released: list[str] = []

    def hand_back(self, paths, rerun=None, key: str | None = None, sha: str = HEAD):
        return self.store.return_handoff_run(
            self.run, milestone_id=M1, branch_name="baton/ms", baseline_sha=BASE, handoff_sha=sha,
            idempotency_key=key, rerun_failed_tasks=rerun, changed_files=paths,
            before_return=lambda: self.released.append("released"), resume_message="go")

    def status(self) -> dict[str, str]:
        rows = {t["id"]: t["status"] for t in self.store.get_tasks(self.run)}
        rows.update({m["id"]: m["status"] for m in self.store.get_milestones(self.run)})
        rows["run"] = self.store.get_run(self.run)["status"]
        return rows

    def events(self, kind: str | None = None) -> list[dict]:
        return [e for e in self.store.get_events(self.run, limit=-1) if kind is None or e["kind"] == kind]

    def payload(self, kind: str) -> dict:
        return json.loads(self.events(kind)[-1]["payload_json"])

    def rejects(self, task_id: str) -> int:
        return self.store.get_task(self.run, task_id)["review_reject_count"]


class HandoffPlanTests(HandoffStoreFixture):
    def test_only_a_changed_verifies_a_and_keeps_b_failed_by_default_and_with_false(self):
        for rerun in (None, False):
            with self.subTest(rerun=rerun):
                self.setUp()
                retried = self.hand_back(["src/a.py"], rerun)
                self.assertEqual(list(retried), ["A"])
                # Nothing passes inside the handoff transaction.
                self.assertEqual(self.status(), {"A": "PENDING", "B": "FAILED", "C": "PASSED", M1: "PENDING",
                                                 "run": "RUNNING"})
                self.assertEqual((self.rejects("A"), self.rejects("B")), (2, 2))  # no free rounds
                returned = self.payload("manual_handoff_returned")
                self.assertEqual((returned["resolved_task_ids"], returned["verify_task_ids"],
                                  returned["rerun_task_ids"], returned["remaining_task_ids"]), ([], ["A"], [], ["B"]))
                record = returned["handoff_plan"]
                self.assertEqual((record["baseline_sha"], record["handoff_sha"], record["changed_paths"]),
                                 (BASE, HEAD, ["src/a.py"]))
                retry = self.payload("failure_retried")
                self.assertEqual({k: retry[k] for k in ("task_ids", "retry_task_ids", "remaining_task_ids", "mode")},
                                 {"task_ids": ["A"], "retry_task_ids": ["A"], "remaining_task_ids": ["B"],
                                  "mode": "handoff"})
                events = self.store.get_events(self.run, limit=-1)
                self.assertEqual(diagnosis.targeted_retry(events, M1), ("A",))
                self.assertEqual(diagnosis.node_retry(events, "task", "B")[0], 0)  # B's history is not cut
                self.assertEqual(handoff_verification(events, "A")["paths"], ["src/a.py"])
                self.assertIsNone(handoff_verification(events, "B"))
                self.assertEqual(self.released, ["released"])

    def test_partial_and_full_handoff_separate_retry_from_reopening(self):
        from vibebaton.review_repair import NodeKey, RetryScope

        for rerun in (False, True):
            with self.subTest(rerun=rerun):
                self.setUp()
                targets = self.hand_back(["src/a.py"], rerun)
                scope = RetryScope.from_event(self.events("failure_retried")[-1])
                self.assertEqual(scope.task_ids, tuple(targets))
                self.assertFalse(set(scope.reopened_milestone_ids) & set(scope.milestone_ids))
                self.assertEqual(self.store.read_recovery(NodeKey(self.run, "task", "A")).cycle, scope.event_id)
                self.assertEqual(self.store.read_recovery(NodeKey(self.run, "task", "B")).cycle,
                                 scope.event_id if rerun else 0)
                self.assertEqual(self.store.read_recovery(NodeKey(self.run, "milestone", M1)).cycle, 0)

    def test_archived_handoff_keeps_the_takeover_and_events(self):
        from vibebaton.db import RunTerminalError

        self.store.archive_run(self.run)
        before = self.events()
        with self.assertRaises(RunTerminalError):
            self.hand_back(["src/a.py"])
        self.assertEqual((self.events(), self.released), (before, []))

    def test_true_reimplements_the_explicit_failed_list(self):
        retried = self.hand_back(["src/a.py"], True)
        self.assertEqual(list(retried), ["A", "B"])
        self.assertEqual(self.status(), {"A": "PENDING", "B": "PENDING", "C": "PASSED", M1: "PENDING", "run": "RUNNING"})
        self.assertEqual((self.rejects("A"), self.rejects("B")), (0, 0))
        retry = self.payload("failure_retried")
        self.assertEqual((retry["rerun_task_ids"], retry["verify_task_ids"]), (["A", "B"], []))
        self.assertNotIn("retry_task_ids", retry)  # nothing parked, normal scheduling
        events = self.store.get_events(self.run, limit=-1)
        self.assertIsNone(handoff_verification(events, "A"))

    def test_zero_test_failure_follows_the_legacy_rerun_rule_only_when_unspecified(self):
        cases = {None: ("A", "B", "RERUN"), False: ("A", None, "FAILED"), True: (None, "B", "RERUN")}
        for rerun, (verify, rerun_b, b_state) in cases.items():
            with self.subTest(rerun=rerun):
                self.setUp()
                fail(self.store, self.run, b_error=ZERO)
                self.hand_back(["src/a.py"], rerun)
                returned = self.payload("manual_handoff_returned")
                self.assertEqual(returned["verify_task_ids"], [verify] if verify else [])
                self.assertEqual("B" in returned["rerun_task_ids"], b_state == "RERUN")
                self.assertEqual(self.status()["B"], "PENDING" if b_state == "RERUN" else "FAILED")

    def test_test_only_change_is_verified_not_passed(self):
        self.hand_back(["tests/test_a.py"], False)
        self.assertEqual(self.status()["A"], "PENDING")
        item = self.payload("manual_handoff_returned")["handoff_plan"]["obligations"][0]
        self.assertEqual((item["task_id"], item["group"], item["test_only"]), ("A", "verify", True))

    def test_change_to_passed_task_keeps_its_milestone_obligation(self):
        self.hand_back(["src/a.py", "src/c.py"])
        record = self.payload("manual_handoff_returned")["handoff_plan"]
        self.assertEqual(record["affected_passed_task_ids"], ["C"])
        self.assertEqual(self.status()["C"], "PASSED")

    def test_unattributable_or_untargeted_changes_stop_without_writing(self):
        cases = {
            "handoff_unattributed": (["src/a.py", "docs/other.md"], None),
            "handoff_no_target": (["src/c.py"], False),
            "handoff_paths_unknown": ([], None),
        }
        before = (self.status(), len(self.events()))
        for code, (paths, rerun) in cases.items():
            with self.subTest(code=code):
                with self.assertRaises(DiagnosisError) as raised:
                    self.hand_back(paths, rerun)
                self.assertEqual(raised.exception.code, code)
                self.assertEqual((self.status(), len(self.events())), before)
                self.assertEqual(self.released, [])  # the takeover worktree is kept

    def test_replay_and_a_second_key_never_apply_the_commit_twice(self):
        first = self.hand_back(["src/a.py"], key="handoff-1")
        from vibebaton import web_diagnosis

        replay = self.hand_back(["src/a.py"], key="handoff-1")
        for option in (True, False):
            with self.assertRaises(DiagnosisError):
                self.hand_back(["src/a.py"], option, key="handoff-1")
            with self.assertRaises(DiagnosisError):
                web_diagnosis.retry_replay(self.store, self.run, {
                    "idempotency_key": "handoff-1", "rerun_failed_tasks": option}, handoff_mode=True)
        self.assertEqual((list(replay), replay.replayed), (list(first), True))
        self.assertEqual(len(self.events("manual_handoff_returned")), 1)
        self.store.update_run_status(self.run, RunStatus.FAILED, summary="failed again")
        with self.assertRaises(DiagnosisError) as raised:
            self.hand_back(["src/a.py"], key="handoff-2")
        self.assertEqual(raised.exception.code, "handoff_already_returned")
        self.assertEqual(len(self.events("manual_handoff_returned")), 1)

    def test_unresolved_issue_file_attributes_a_change_outside_the_scope(self):
        tasks = [dict(t) for t in self.store.get_tasks(self.run)]
        issue = SimpleNamespace(id="B001", finding=SimpleNamespace(file="src/legacy.py"))
        states = {"B": SimpleNamespace(unresolved=(issue,))}
        handoff_plan, record = _plan_handoff(self.run, M1, BASE, HEAD, tasks, [], states, ["src/legacy.py"], None)
        groups = {o.node.target_id: (o.group, o.paths, o.issue_ids) for o in handoff_plan.obligations}
        self.assertEqual(groups, {"A": (HandoffGroup.UNTOUCHED, (), ()),
                                  "B": (HandoffGroup.VERIFY, ("src/legacy.py",), ("B001",))})
        self.assertEqual(record["verify_task_ids"], ["B"])


class SharedFileTests(HandoffStoreFixture):
    shared = True

    def test_a_shared_file_is_verified_per_related_task(self):
        self.hand_back(["src/shared.py"], False)
        record = self.payload("manual_handoff_returned")["handoff_plan"]
        self.assertEqual(record["verify_task_ids"], ["A", "B"])
        self.assertEqual([o["paths"] for o in record["obligations"]], [["src/shared.py"], ["src/shared.py"]])
        self.assertEqual(self.status()["A"], "PENDING")
        self.assertEqual(self.status()["B"], "PENDING")


class LegacyHandoffTests(HandoffStoreFixture):
    v1 = False

    def test_legacy_runs_keep_the_old_direct_resolution(self):
        self.hand_back(["src/a.py"], False)
        self.assertEqual(self.status(), {"A": "PASSED", "B": "PASSED", "C": "PASSED", M1: "PENDING", "run": "RUNNING"})
        self.assertNotIn("handoff_plan", self.payload("manual_handoff_returned"))


class VerificationEvidenceTests(HandoffStoreFixture):
    """Completion and milestone acceptance read the frozen plan and the real milestone branch."""

    def setUp(self) -> None:
        super().setUp()
        git(self.repo, "init", "-q")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
        git(self.repo, "add", "src/a.py")
        git(self.repo, "commit", "-qm", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "branch", "baton/ms")
        git(self.repo, "switch", "-q", "baton/ms")
        (self.repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "manual fix")
        self.head = git(self.repo, "rev-parse", "HEAD")
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET branch_name='baton/ms' WHERE run_id=? AND id=?", (self.run, M1))

    def verified(self) -> bool:
        with self.store._connect() as conn:
            return self.store._handoff_verified(conn, self.run, M1, "A", self.repo)

    def test_pass_once_on_the_fixed_commit_and_reject_a_lost_commit(self):
        self.assertEqual(changed_files_between(self.repo, self.base, self.head), ("src/a.py",))
        self.hand_back(list(changed_files_between(self.repo, self.base, self.head)), False, sha=self.head)
        complete = lambda sha: self.store.complete_handoff_verification(  # noqa: E731
            self.run, "A", handoff_sha=sha, verify_cmd="test-a", duration_sec=1.0)
        self.assertFalse(complete(self.head))  # not dispatched yet
        self.store.update_task(self.run, "A", status=TaskStatus.RUNNING)
        self.assertFalse(complete(self.base))  # another commit
        self.assertTrue(complete(self.head))
        self.assertFalse(complete(self.head))  # replay after a restart
        passed = self.events("task_passed")
        self.assertEqual(len(passed), 1)
        receipt = json.loads(passed[0]["payload_json"])
        self.assertEqual((receipt["handoff_sha"], receipt["source"], receipt["paths"]),
                         (self.head, "manual_handoff", ["src/a.py"]))
        self.assertNotIn("commit_sha", receipt)  # no merge: the commit is already in the milestone
        self.assertTrue(self.verified())

        git(self.repo, "update-ref", "refs/heads/baton/ms", self.base)  # ref moved, handed-back commit lost
        with self.assertRaises(SchemaValidationError):
            self.verified()

    def test_rename_lists_both_names(self):
        git(self.repo, "mv", "src/a.py", "src/b.py")
        git(self.repo, "commit", "-qm", "rename")
        self.assertEqual(sorted(changed_files_between(self.repo, self.head, git(self.repo, "rev-parse", "HEAD"))),
                         ["src/a.py", "src/b.py"])


class VerifyOnlyEngineTests(poll.EngineHarness):
    """The verify-only path runs the task gate on the fixed commit, never a worker or a merge."""

    def setUp(self) -> None:
        super().setUp()
        self.plan = plan()
        self.run = self.store.create_run(self.repo, self.rfc_path)
        self.store.register_plan(self.run, self.plan)
        mark_v1(self.store, self.run)
        fail(self.store, self.run)
        self.store.return_handoff_run(self.run, milestone_id=M1, branch_name="baton/ms", baseline_sha=BASE,
                                      handoff_sha=HEAD, changed_files=["src/a.py"], resume_message="go")
        self.git["resolve_ref_sha"].return_value = HEAD
        self.ancestor = 0
        real_run_git = OrchestrationEngine.__init__.__globals__["_run_git"]

        def run_git(cwd, args, **kwargs):
            if args[:2] == ["merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(args, self.ancestor, "", "")
            return real_run_git(cwd, args, **kwargs)

        self.enterContext(patch("vibebaton.engine._run_git", side_effect=run_git))

    def gate(self, passed: bool, stdout: str, exit_code: int = 0) -> None:
        result = GateSuiteResult(passed, [GateCommandResult("test-a", passed, exit_code, stdout, "", 0.1)])
        self.enterContext(patch("vibebaton.engine.run_gate_suite", return_value=result))

    async def execute(self, task_id: str = "A") -> bool:
        self.store.try_dispatch_task(self.run, task_id)
        spec = next(t for t in self.plan.milestones[0].tasks if t.id == task_id)
        return await self.engine._execute_task(run_id=self.run, plan=self.plan, milestone_id=M1, spec=spec,
                                               milestone_branch="baton/ms", overrides={}, catalog=[])

    def failure(self) -> dict:
        events = [e for e in self.store.get_events(self.run, limit=-1) if e["kind"] == "handoff_verification_failed"]
        return json.loads(events[-1]["payload_json"]) if events else {}

    async def test_gate_pass_on_the_fixed_commit_completes_without_worker_or_merge(self):
        self.gate(True, "Ran 3 tests in 0.1s\nOK")
        self.assertTrue(await self.execute())
        self.assertEqual(self.store.get_task(self.run, "A")["status"], "PASSED")
        self.cli.assert_not_called()
        self.git["merge_branch_into"].assert_not_called()
        self.git["commit_worktree_changes"].assert_not_called()
        args = self.git["create_worktree"].call_args.args
        self.assertEqual((args[2], args[3]), (None, HEAD))  # detached checkout at the handed-back commit
        self.git["remove_worktree"].assert_called()
        # Restart: the task is PASSED, so a stale verification of the same obligation records nothing.
        self.assertFalse(self.store.complete_handoff_verification(
            self.run, "A", handoff_sha=HEAD, verify_cmd="test-a", duration_sec=0.0))
        self.assertEqual(len([e for e in self.store.get_events(self.run, limit=-1) if e["kind"] == "task_passed"]), 1)

    async def test_failures_keep_the_task_failed_with_the_reason(self):
        cases = {
            "zero_tests": (False, "Ran 0 tests in 0.000s\nNO TESTS RAN", 5, 0),
            "gate_failed": (False, "FAILED (failures=1)", 1, 0),
            "handoff_commit_missing": (True, "Ran 3 tests\nOK", 0, 1),
        }
        for reason, (passed, stdout, exit_code, ancestor) in cases.items():
            with self.subTest(reason=reason):
                self.store.update_task(self.run, "A", status=TaskStatus.PENDING)
                self.gate(passed, stdout, exit_code)
                self.ancestor = ancestor
                self.assertFalse(await self.execute())
                task = self.store.get_task(self.run, "A")
                self.assertEqual((task["status"], self.failure()["reason"]), ("FAILED", reason))
                self.assertEqual(task["review_reject_count"], 2)
                self.cli.assert_not_called()
        self.assertFalse([e for e in self.store.get_events(self.run, limit=-1) if e["kind"] == "task_passed"])

    async def test_untouched_task_is_not_verify_only(self):
        events = self.store.get_events(self.run, limit=-1)
        self.assertIsNone(handoff_verification(events, "B"))
        self.assertEqual(self.store.get_task(self.run, "B")["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()

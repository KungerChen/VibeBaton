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

from tests import test_repair_recovery as golden
from tests.repair_fixtures import legacy_sample
from vibebaton import diagnosis
from vibebaton.db import StateStore, _plan_handoff, handoff_verification
from vibebaton.diagnosis import DiagnosisError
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
        if not self.v1:
            legacy_sample(self.store, self.run)
        self.store.register_plan(self.run, plan(self.shared))
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET branch_name='baton/ms' WHERE id='M1'")
        if self.v1:
            mark_v1(self.store, self.run)
        fail(self.store, self.run)
        self.released: list[str] = []

    def hand_back(self, paths, rerun=None, key: str | None = None, sha: str = HEAD):
        from contextlib import nullcontext

        # The plan matrix has no Git repository. Real commit, path and gate checks are below.
        fixture = (patch("vibebaton.handoff.handoff_operations", return_value=dict.fromkeys(paths or (), "modify"))
                   if sha == HEAD else nullcontext())
        with fixture:
            return self.store.return_handoff_run(
                self.run, milestone_id=M1, branch_name="baton/ms", baseline_sha=getattr(self, "base", BASE),
                handoff_sha=sha, idempotency_key=key, rerun_failed_tasks=rerun, changed_files=paths,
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

    def test_non_boolean_handoff_cannot_select_a_group(self):
        before = self.events()
        for value in (0, 1, "true", []):
            with self.assertRaises(DiagnosisError):
                self.hand_back(["src/a.py"], value)
        self.assertEqual((self.events(), self.released), (before, []))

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

    def test_impact_alone_is_not_write_authority(self):
        from vibebaton.review_repair import ExactGrant, NodeKey

        tasks = [dict(t) for t in self.store.get_tasks(self.run)]
        issue = SimpleNamespace(id="B001", finding=SimpleNamespace(file="src/legacy.py", related_paths=()))
        states = {"B": SimpleNamespace(unresolved=(issue,), cycle=0)}
        args = (self.run, M1, BASE, HEAD, tasks, [], states, ["src/legacy.py"], None)
        with self.assertRaises(DiagnosisError):
            _plan_handoff(*args)
        tasks[1]["spec_json"] = json.dumps({"allowed_paths": []})
        with self.assertRaises(DiagnosisError):
            _plan_handoff(*args)
        grant = ExactGrant(NodeKey(self.run, "task", "B"), 0, "src/legacy.py", "delete", "B001")
        with self.assertRaises(DiagnosisError):
            _plan_handoff(*args, grants={"B": (grant,)}, operations={"src/legacy.py": "modify"})
        handoff_plan, record = _plan_handoff(*args, grants={"B": (grant,)}, operations={"src/legacy.py": "delete"})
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

    def test_direct_completion_refuses_missing_proof_and_pause(self):
        self.assertEqual(changed_files_between(self.repo, self.base, self.head), ("src/a.py",))
        self.hand_back(list(changed_files_between(self.repo, self.base, self.head)), False, sha=self.head)
        complete = lambda sha: self.store.complete_handoff_verification(  # noqa: E731
            self.run, "A", handoff_sha=sha, verify_cmd="test-a", duration_sec=1.0)
        self.assertFalse(complete(self.head))  # not dispatched yet
        self.store.update_task(self.run, "A", status=TaskStatus.RUNNING)
        self.assertFalse(complete(self.base))  # another commit
        self.assertFalse(complete(self.head))  # no authenticated gate or review
        self.store.pause_run(self.run)
        self.assertFalse(complete(self.head))
        self.assertFalse(self.events("task_passed"))
        self.assertFalse(self.verified())

    def test_renamed_or_unrelated_paths_cannot_be_omitted(self):
        with self.assertRaises(DiagnosisError):
            self.hand_back(["src/b.py"], False, sha=self.head)
        self.assertEqual(self.released, [])

    def test_rename_lists_both_names(self):
        git(self.repo, "mv", "src/a.py", "src/b.py")
        git(self.repo, "commit", "-qm", "rename")
        self.assertEqual(sorted(changed_files_between(self.repo, self.head, git(self.repo, "rev-parse", "HEAD"))),
                         ["src/a.py", "src/b.py"])


class VerifyOnlyEngineTests(unittest.IsolatedAsyncioTestCase):
    """Real Git, scoped gates and SQLite. Only the model boundary is scripted."""

    def prepare(self, command='python -c "print(123)"', *, reviewed=False, rerun=False, both=False):
        from tests import test_repair_scope as scope
        from vibebaton import git_ops

        case = self.case = scope.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp()
        self.addCleanup(case.doCleanups)
        for name in (*case.git, "check_path_whitelist"):
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        self.engine, self.store, self.repo, self.cli = case.engine, case.store, case.repo, case.cli
        case.root = case.repo
        self.git = case.git_command
        self.git("branch", "dev", case.start)
        self.git("switch", "-q", "-c", "baton/ms")
        (self.repo / "src").mkdir()
        self.paths = ["src/a.py", "src/b.py"] if both else ["src/a.py"]
        for path in self.paths:
            (self.repo / path).write_text("manual = 1\n", encoding="utf8")
        self.git("add", "src")
        self.git("commit", "-qm", "manual")
        self.head = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "dev")
        case.rfc_path.write_text("## Verification & Acceptance Criteria\n1. Keep manual changes.\n")
        self.plan = plan()
        for task in self.plan.milestones[0].tasks:
            task.reviewer_role = "milestone_reviewer" if reviewed else None
            task.verify_cmd = command
        self.command = command
        self.run = self.store.create_run(self.repo, case.rfc_path, run_id="run")
        self.store.register_plan(self.run, self.plan)
        mark_v1(self.store, self.run)
        self.store.freeze_merge_branches(self.run, "trunk", "dev")
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET branch_name='baton/ms' WHERE id='M1'")
        fail(self.store, self.run)
        self.store.return_handoff_run(self.run, milestone_id=M1, branch_name="baton/ms", baseline_sha=case.start,
                                      handoff_sha=self.head, changed_files=self.paths, rerun_failed_tasks=rerun,
                                      resume_message="go")

    async def execute(self, task_id="A"):
        from vibebaton.config import build_model_catalog

        self.assertTrue(self.store.try_dispatch_task(self.run, task_id, resume_existing=True))
        spec = next(t for t in self.plan.milestones[0].tasks if t.id == task_id)
        return await self.engine._execute_task(
            run_id=self.run, plan=self.plan, milestone_id=M1, spec=spec, milestone_branch="baton/ms",
            overrides={}, catalog=build_model_catalog(self.engine.cfg, None))

    async def test_gate_pass_on_the_fixed_commit_completes_without_worker_or_merge(self):
        from vibebaton import git_ops

        self.prepare()
        with patch.object(git_ops, "create_worktree", wraps=git_ops.create_worktree) as added:
            self.assertTrue(await self.execute(), self.store.get_task(self.run, "A")["last_error"])
        self.assertTrue(any(c.args[2:4] == (None, self.head) for c in added.call_args_list))
        self.assertEqual(self.store.get_task(self.run, "A")["status"], "PASSED")
        self.assertEqual(self.store.get_task(self.run, "B")["status"], "FAILED")
        self.cli.assert_not_called()
        self.assertEqual(self.git("rev-parse", "baton/ms"), self.head)
        self.assertFalse(self.case.events("task_merge_prepared"))
        self.assertFalse(self.store.complete_handoff_verification(
            self.run, "A", handoff_sha=self.head, verify_cmd=self.command, duration_sec=0.0))
        passed, = self.case.events("task_passed")
        self.assertTrue(passed["handoff_verified"])
        self.assertNotIn("commit_sha", passed)
        with self.store._connect() as conn:
            self.assertTrue(self.store._handoff_verified(conn, self.run, M1, "A", self.repo))
            with conn:
                conn.execute("DELETE FROM events WHERE kind='gate_receipt'")
            with self.assertRaises(SchemaValidationError):
                self.store._handoff_verified(conn, self.run, M1, "A", self.repo)

    async def test_failures_keep_the_task_failed_with_the_reason(self):
        for reason, code in (("zero_tests", "print('Ran 0 tests in 0.0s\\nNO TESTS RAN');exit(5)"),
                             ("zero_tests", "print('# tests 0')"), ("gate_failed", "raise AssertionError()"),
                             ("gate_changed", "open('draft.txt','w').write('manual')"),
                             ("handoff_commit_missing", "print(1)")):
            with self.subTest(reason=reason, code=code):
                self.prepare(f'python -c "{code}"')
                if reason == "handoff_commit_missing":
                    self.git("update-ref", "refs/heads/baton/ms", self.case.start, self.head)
                self.assertFalse(await self.execute())
                task = self.store.get_task(self.run, "A")
                self.assertEqual(task["status"], "FAILED")
                self.assertEqual(self.case.events("handoff_verification_failed")[-1]["reason"], reason)
                self.assertEqual(task["review_reject_count"], 2)
                self.cli.assert_not_called()
                self.assertFalse(self.case.events("task_passed"))

    async def test_untouched_task_is_not_verify_only(self):
        self.prepare()
        events = self.store.get_events(self.run, limit=-1)
        self.assertIsNone(handoff_verification(events, "B"))
        self.assertEqual(self.store.get_task(self.run, "B")["status"], "FAILED")

    async def test_required_reviewer_on_handback_has_to_pass_before_completion(self):
        from tests import test_repair_review as reviews
        from vibebaton.cli_runner import CLIResult
        from vibebaton.review_repair import NodeKey

        self.prepare(reviewed=True)

        def reviewer(*args, **kw):
            state = self.store.get_repair_state(NodeKey(self.run, "task", "A"))
            self.assertEqual(state.candidate.candidate_sha, self.head)
            self.assertNotEqual(self.store.get_task(self.run, "A")["status"], "PASSED")
            raw = dict(reviews.initial_pass(), target_id="A", candidate_id=state.candidate.candidate_id)
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

        self.cli.side_effect = reviewer
        self.assertTrue(await self.execute(), self.store.get_task(self.run, "A")["last_error"])
        self.assertEqual([e["purpose"] for e in self.case.events("role_invoked")], ["task_review"])
        self.assertEqual(self.git("rev-parse", "baton/ms"), self.head)

    async def test_repeated_handoff_preserves_the_first_verification_checkout(self):
        from tests import test_repair_review as reviews
        from vibebaton.cli_runner import CLIResult
        from vibebaton.review_repair import NodeKey

        for rerun, command in ((False, "git diff --check"), (False, ""), (True, "")):
            with self.subTest(rerun=rerun, command=command):
                self.prepare(command, reviewed=True)
                node = NodeKey(self.run, "task", "A")
                self.plan.milestones[0].tasks[0].max_review_rejects = 0
                reviews_seen = []

                def dispatch(*args, **kw):
                    call = self.case.events("role_invoked")[-1]
                    if call["purpose"] == "task_execute":
                        self.assertTrue(rerun)
                        (Path(kw["workdir"]) / "src/a.py").write_text("manual = 3\n")
                        return CLIResult("ok", 0, "updated", "", 0, [])
                    state = self.store.get_repair_state(node)
                    req = state.pending.request
                    self.assertEqual(req.no_commands, not command)
                    reviews_seen.append(req)
                    raw = dict(reviews.initial_pass(), target_id="A", candidate_id=state.candidate.candidate_id)
                    if not state.issues:
                        raw.update(verdict="MINOR_FIX", blocking_issues=[dict(
                            file="src/a.py", tier="blocking", category="content", line=1, criterion="AC-1",
                            message="Still old", suggested_fix="Update value", verification="Read value")])
                    else:
                        raw.update(delta_result="related", issue_checks=[dict(
                            id="B001", result="resolved", refs=["F1"], evidence="Verified updated value")],
                            change_checks=[dict(id=r.id, issue_ids=["B001"], result="related", evidence="New value")
                                           for r in req.evidence if r.kind == "change"])
                    return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

                self.cli.side_effect = dispatch
                self.assertFalse(await self.execute())
                first = self.store.get_repair_state(node)
                self.assertIsNotNone(first)
                self.assertEqual(len(reviews_seen), 1)
                self.assertEqual([i.id for i in first.unresolved], ["B001"])
                directory = Path(self.store.get_task(self.run, "A")["worktree_path"])
                self.assertTrue(directory.exists())
                self.store.update_milestone(self.run, M1, TaskStatus.FAILED)
                self.store.update_run_status(self.run, RunStatus.FAILED)
                self.git("switch", "-q", "baton/ms")
                (self.repo / "src/a.py").write_text("manual = 2\n")
                self.git("commit", "-qam", "second manual")
                second = self.git("rev-parse", "HEAD")
                self.git("switch", "-q", "dev")
                self.store.return_handoff_run(self.run, milestone_id=M1, branch_name="baton/ms", baseline_sha=self.head,
                    handoff_sha=second, changed_files=["src/a.py"], rerun_failed_tasks=rerun, resume_message="go")
                self.assertTrue(await self.execute(), self.store.get_task(self.run, "A")["last_error"])
                self.assertEqual((directory / "src/a.py").read_text().strip(), "manual = 1")
                self.assertNotEqual(self.store.get_task(self.run, "A")["worktree_path"], str(directory))
                self.assertEqual(len(reviews_seen), 2)
                self.assertEqual(reviews_seen[1].required_issue_ids, ("B001",))
                self.assertEqual(len(self.case.events("task_passed")), 1)
                self.assertEqual(len(self.case.events("gate_receipt")), 2 if command else 0)
                self.assertEqual(self.git("rev-list", "--count", second + "..baton/ms"), str(int(rerun)))

    async def test_without_a_gate_or_reviewer_no_handoff_can_pass(self):
        self.prepare("")
        self.assertFalse(await self.execute())
        self.assertFalse(self.case.events("task_passed"))
        self.cli.assert_not_called()

    async def test_occupied_handoff_directory_is_never_removed(self):
        self.prepare()
        obligation = handoff_verification(self.store.get_events(self.run, limit=-1), "A")
        occupied = self.engine._worktree_root() / self.run[-6:] / f"handoff-a-{obligation['retry_event_id']}"
        occupied.mkdir(parents=True)
        file = occupied / "draft.txt"
        file.write_text("keep this")
        self.assertFalse(await self.execute())
        self.assertEqual(file.read_text(), "keep this")
        self.assertFalse(self.case.events("task_passed"))
        self.cli.assert_not_called()

    async def test_existing_open_issue_survives_handoff_until_the_reviewer_checks_it(self):
        await self._verify_handoff_after_rejection(False)

    async def test_failed_repair_output_does_not_prevent_manual_replacement(self):
        await self._verify_handoff_after_rejection(True)

    async def _verify_handoff_after_rejection(self, failed):
        from tests.test_repair_restart import SchedulerRecoveryTests
        from vibebaton.cli_runner import CLIResult

        setup = SchedulerRecoveryTests()
        setup.enterContext = self.enterContext
        fx = setup.task(command=True)
        def invalid_receipt(file, state):
            file.write_text("retain the rejected draft", encoding="utf8")
            return CLIResult("ok", 0, "not a receipt", "", 0, [])

        fx.loop.task.max_review_rejects = int(failed)
        replies = [fx.loop.wrong, "MINOR_FIX"] + ([invalid_receipt] if failed else [])
        before = await fx.enter(replies, False)
        if failed:
            self.assertTrue(before.rounds[-1].failure_key)
            draft = Path(fx.store.get_task("run", "T1")["worktree_path"]) / fx.loop.path
        self.assertEqual([i.id for i in before.unresolved], ["B001"])
        fx.store.update_milestone("run", M1, TaskStatus.FAILED)
        fx.store.update_run_status("run", RunStatus.FAILED)
        base = fx.loop.git("rev-parse", "ms")
        fx.loop.git("switch", "-q", "ms")
        path = fx.case.repo / fx.loop.path
        path.parent.mkdir(exist_ok=True)
        path.write_text(fx.loop.right, encoding="utf8")
        fx.loop.git("add", "--", fx.loop.path)
        fx.loop.git("commit", "-qm", "manual heading")
        head = fx.loop.git("rev-parse", "HEAD")
        fx.loop.git("switch", "-q", "-")
        fx.store.return_handoff_run("run", milestone_id=M1, branch_name="ms", baseline_sha=base,
                                    handoff_sha=head, rerun_failed_tasks=False, changed_files=[fx.loop.path],
                                    resume_message="go")
        fx.case.start = head  # the scripted reviewer checks that the target has not moved
        done = await fx.scheduled(["PASS"])
        self.assertEqual(fx.purposes(), ["task_execute", "task_review"] + (["task_repair"] if failed else [])
                         + ["task_review"])
        if failed:
            self.assertEqual(draft.read_text(), "retain the rejected draft")
            self.assertEqual(done.rounds[0], before.rounds[0])
        self.assertEqual(done.reviews[-1].review.request.required_issue_ids, ("B001",))
        self.assertEqual(done.reviews[:-1], before.reviews)
        self.assertFalse(done.unresolved)
        self.assertEqual(fx.loop.git("rev-parse", "ms"), head)
        self.assertEqual(len(fx.case.events("task_passed")), 1)

    async def test_rerun_workers_start_at_the_same_frozen_commit(self):
        from vibebaton.cli_runner import CLIResult

        self.prepare(rerun=True, both=True)
        bases = []

        def worker(*args, **kw):
            root = Path(kw["workdir"])
            bases.append(git(root, "rev-parse", "HEAD"))
            (root / self.paths[len(bases)-1]).write_text("manual = 2\n", encoding="utf8")
            return CLIResult("ok", 0, "updated", "", 0, [])

        self.cli.side_effect = worker
        for tid in ("A", "B"):
            self.assertTrue(await self.execute(tid), self.store.get_task(self.run, tid)["last_error"])
        self.assertEqual(bases, [self.head] * 2)
        self.assertEqual(self.git("rev-list", "--count", self.head + "..baton/ms"), "2")
        for path in self.paths:
            self.assertEqual(self.git("show", "baton/ms:" + path), "manual = 2")


if __name__ == "__main__":
    unittest.main()

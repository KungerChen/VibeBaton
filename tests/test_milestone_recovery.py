"""050aff 离线回放。只有模型由脚本代替，Git、路径审批和测试命令都实际执行。"""
import atexit
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from tests import test_repair_review as reviews, test_repair_scope as fixtures
from tests.test_failure_diagnosis_web import _ServerCase
from vibebaton import diagnosis, git_ops, handoff, milestone_recovery as recovery, review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.db import StateStore, handoff_reviews
from vibebaton.review_separation import ActivationSnapshot
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus, VerdictKind


TEST = "test_runtime.py"
COMMAND = "python -m unittest test_runtime"
OLD = """import sqlite3
import unittest
from pathlib import Path
from shared_lib import marker

class Runtime(unittest.TestCase):
    def test_isolation(self):
        with sqlite3.connect('runtime.db') as db:
            db.execute('CREATE TABLE sample (id INTEGER)')
        self.assertFalse(Path('runtime.db').exists())

    def test_contract(self):
        from product import version
        self.assertEqual(marker, 'ready')
        self.assertEqual(Path('test-copy.txt').read_text(), marker)
        self.assertEqual(version, 1)
"""
FIXED = OLD.replace("connect('runtime.db')", "connect(':memory:')").replace("version, 1", "version, 2")


_RECOVERY_TEMPLATE_LOCK = threading.Lock()
_RECOVERY_TEMPLATE_DIR: tempfile.TemporaryDirectory[str] | None = None
_RECOVERY_TEMPLATE: tuple | None = None


def _get_recovery_template():
    global _RECOVERY_TEMPLATE_DIR, _RECOVERY_TEMPLATE
    with _RECOVERY_TEMPLATE_LOCK:
        if _RECOVERY_TEMPLATE is not None and _RECOVERY_TEMPLATE[0].exists():
            return _RECOVERY_TEMPLATE
        tmp = tempfile.TemporaryDirectory(prefix="baton-recovery-tpl-")
        atexit.register(tmp.cleanup)
        _RECOVERY_TEMPLATE_DIR = tmp
        repo = Path(tmp.name) / "repo"
        tpl_repo, _ = fixtures._get_scoped_template_repo()
        shutil.copytree(tpl_repo, repo)

        def run_git(*args: str) -> str:
            return subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", *args],
                cwd=repo, check=True, capture_output=True, encoding="utf8",
            ).stdout.rstrip("\n")

        (repo / "shared_lib").mkdir()
        (repo / "shared_lib/__init__.py").write_text("marker = 'ready'")
        (repo / "test-copy.txt").write_text("ready")
        (repo / TEST).write_text(OLD)
        (repo / "product.py").write_text("version = 2\n")
        run_git("add", TEST, "product.py")
        run_git("commit", "-qm", "existing tests")
        base = run_git("rev-parse", "HEAD")
        for branch in ("dev", "ms"):
            run_git("branch", branch, base)
        base_branch = run_git("branch", "--show-current")
        tasks = [TaskSpec(f"T{i}", "delivery", reviewer_role=None, allowed_paths=[f"t{i}"]) for i in range(6)]
        deliveries = []
        scratch = Path(tmp.name) / "worktrees"
        for task in tasks:
            ms_base = run_git("rev-parse", "ms")
            root = scratch / task.id
            git_ops.create_worktree(repo, root, task.id, ms_base)
            (root / task.allowed_paths[0]).write_text("delivered")
            git_ops.commit_worktree_changes(root, "delivery", base_ref="ms")
            node = rr.NodeKey("run", "task", task.id)
            candidate = rr.Candidate(node, 0, task.id, ms_base, run_git("rev-parse", task.id),
                                     run_git("rev-parse", task.id + "^{tree}"))
            intent = git_ops.prepare_merge_intent(root, candidate, rr.MergePath.TASK, task.id, "ms")
            facts = rr.ProgressFacts(candidate, (), None, (), ())
            proof = git_ops.merge_branch_into(root, task.id, "ms", "delivery", scratch / "trees",
                                              intent=intent, source_sha=candidate.candidate_sha)
            run_git("worktree", "remove", "--force", str(root))
            deliveries.append((task.id, ms_base, node, candidate, intent, facts, proof))
        node = rr.NodeKey("run", "milestone", "M1")
        start = run_git("rev-parse", "ms")
        ms_candidate = rr.Candidate(node, 0, "C17", base, start, run_git("rev-parse", "ms^{tree}"))
        git_ops.seal_candidate_ref(repo, ms_candidate)
        _RECOVERY_TEMPLATE = (repo, base_branch, start, ms_candidate, tuple(deliveries))
        return _RECOVERY_TEMPLATE


class MilestoneRecoveryTests(unittest.IsolatedAsyncioTestCase, _ServerCase):
    def setUp(self):
        case = self.case = fixtures.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp(create_candidate_worktree=False, init_git=False)
        self.repo = case.root = case.repo
        self.engine, self.store, self.cfg = case.engine, case.store, case.engine.cfg
        self.args = self.store, self.repo, self.cfg, "run"
        tpl_repo, base_branch, start, candidate, deliveries = _get_recovery_template()
        shutil.copytree(tpl_repo, self.repo, dirs_exist_ok=True)
        self.cfg.worktree.explicit = True
        self.cfg.worktree.shared_dirs = ["shared_lib"]
        self.cfg.worktree.copy_files = ["test-copy.txt"]
        case.rfc_path.write_text("## Verification & Acceptance Criteria\n1. Isolate runtime and verify version 2.\n")
        tasks = [TaskSpec(f"T{i}", "delivery", reviewer_role=None, allowed_paths=[f"t{i}"]) for i in range(6)]
        self.spec = MilestoneSpec("M1", "integration", tasks=tasks, gate_commands=[COMMAND])
        plan = PlanDAG("1", "small", [self.spec])
        plan_path = self.repo / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()))
        self.store.create_run(self.repo, case.rfc_path, plan_path=plan_path, run_id="run")
        self.store.register_plan("run", plan)
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", ('{"repair_contract":1}',))
            conn.execute("UPDATE milestones SET branch_name='ms' WHERE id='M1'")
        self.cfg.daemon.base_branch = base_branch
        self.cfg.daemon.dev_branch = "dev"
        self.store.freeze_merge_branches("run", self.cfg.daemon.base_branch, "dev")
        self.store.update_run_status("run", RunStatus.RUNNING)
        ms_ref = self.repo / ".git" / "refs" / "heads" / "ms"
        for task_id, ms_base, node, task_candidate, intent, facts, proof in deliveries:
            ms_ref.write_text(proof.result_sha + "\n", encoding="utf-8")
            ready = self.store.record_merge_intent(rr.NodeState(node, 0, 1, task_candidate), facts, intent)
            self.store.complete_task("run", "M1", task_id, actor="worker", message="delivery", duration_sec=0,
                                     self_heals=0, rejects=0, escalated=False, summary="", verified_state=ready,
                                     commit_sha=proof.result_sha, merge_base_sha=ms_base, facts=facts)
        self.node = candidate.node
        self.start = start
        request = rr.ReviewRequest("R1", candidate, "milestone", (), ())
        self.state = rr.NodeState(self.node, 0, 2, candidate, pending=rr.Pending("review", request))
        self.store.commit_repair(self.node, self.state, operation_id="start", expected_revision=None, request_id=None)
        finding = rr.Finding(TEST, "bug", "Database leak and stale version", "AC-1", "Isolate and update", COMMAND, 1)
        review = rr.Review(request, "reviewer", VerdictKind.MINOR_FIX, "provider_listed", (finding,))
        self.state = self.store.commit_repair(self.node, review, operation_id="review", expected_revision=0, request_id="R1")
        self.engine._repair_snapshots("run")
        self.runtime = self.repo / "runtime.db"
        self.runtime.write_bytes(b"unrelated runtime")

    def deliver(self, task):
        case = self.case
        base = case.git_command("rev-parse", "ms")
        root = self.repo / ".baton" / task.id
        git_ops.create_worktree(self.repo, root, task.id, base)
        (root / task.allowed_paths[0]).write_text("delivered")
        git_ops.commit_worktree_changes(root, "delivery", base_ref="ms")
        node = rr.NodeKey("run", "task", task.id)
        candidate = rr.Candidate(node, 0, task.id, base, case.git_command("rev-parse", task.id),
                                 case.git_command("rev-parse", task.id + "^{tree}"))
        intent = git_ops.prepare_merge_intent(root, candidate, rr.MergePath.TASK, task.id, "ms")
        facts = rr.ProgressFacts(candidate, (), None, (), ())
        ready = self.store.record_merge_intent(rr.NodeState(node, 0, 1, candidate), facts, intent)
        proof = git_ops.merge_branch_into(root, task.id, "ms", "delivery", root.parent / "trees",
                                          intent=intent, source_sha=candidate.candidate_sha)
        self.store.complete_task("run", "M1", task.id, actor="worker", message="delivery", duration_sec=0,
                                 self_heals=0, rejects=0, escalated=False, summary="", verified_state=ready,
                                 commit_sha=proof.result_sha, merge_base_sha=base, facts=facts)

    def approve(self, operation="modify"):
        request = rr.ScopeRequest(rr.RepairBaseline(self.state.candidate, 1),
                                  (rr.RepairPath("B001", TEST, operation, "Integration test"),))
        decision = self.store.request_repair_paths(request, "M1")
        digest = self.store.waiting_decision_payloads("run")[decision]["repair_paths_digest"]
        self.store.resolve_decision("run", "approve", "only this test", decision_id=decision,
                                    expected_policy_version=0, idempotency_key=operation, repair_paths_digest=digest)

    def fail_milestone(self, store):
        store.update_milestone("run", "M1", TaskStatus.FAILED)
        store.update_run_status("run", RunStatus.FAILED)

    async def test_replay(self):
        before = self.store.get_tasks("run")
        # The model that writes the fix is the first choice for the review as well.
        expert, backup = fixtures.EXPERT, fixtures.BACKUP
        self.cfg.roles["milestone_reviewer"] = fixtures.RoleConfig(
            "milestone_reviewer", expert.provider, expert.spec,
            fallback=[fixtures.FallbackTarget(backup.provider, backup.spec)])
        self.store.save_review_separation_snapshot(
            "run", "default", ActivationSnapshot(True, frozenset(), frozenset(), {}))
        self.start_server(self.repo)
        self.server.store = self.store
        self.server.loader = self.engine.config_loader
        self.enterContext(patch.object(self.server.loader, "reload", return_value=self.cfg))
        for name in self.case.git:
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        spawn = self.server.daemon_spawner = Mock(return_value=4242)
        workspace = dict(path=str(self.repo), generation=1)
        url = "/api/runs/run/recovery"
        query = urlencode({"expected_workspace": json.dumps(workspace)})

        def plan_now():
            code, body = self.request("GET", url + "?" + query)
            self.assertEqual(code, 200, body)
            return body

        def submit(plan):
            return self.request("POST", url, dict(expected_workspace=workspace, plan_id=plan["plan_id"]))

        without_grant = StateStore(self.repo / "without-grant.sqlite")
        with self.store._connect() as source, without_grant._connect() as target:
            source.backup(target)
        self.server.store = without_grant
        self.fail_milestone(without_grant)
        blocked = plan_now()
        self.assertFalse(blocked["can_execute"], blocked)
        self.assertEqual(submit(blocked)[0], 409)
        spawn.assert_not_called()
        self.server.store = self.store
        self.approve()
        # A prior approval started its own daemon before that attempt failed.
        self.assertEqual(self.store.launch_after_resolution("run", lambda: 4241, idempotency_key="modify").pid, 4241)
        self.store.log_event("run", "milestone_fix_round", milestone_id="M1",
                             payload=dict(round=1, call_id="prior-attempt"))
        self.fail_milestone(self.store)
        self.assertEqual(submit(blocked)[0], 409)
        plan = plan_now()
        self.assertTrue(plan["can_execute"], plan)
        self.assertEqual(plan["paths"], [TEST])
        self.assertFalse(self.case.events("handoff_worktree_prepared"))
        code, accepted = submit(plan)
        self.assertEqual(code, 200, accepted)
        self.assertEqual(accepted["state"], "accepted")
        self.assertEqual(plan_now()["state"], "waiting")
        self.assertEqual(submit(plan)[0], 409)
        spawn.assert_called_once()

        def worker(*args, **kwargs):
            state = self.store.get_repair_state(self.node)
            if self.case.events("milestone_recovery_verified"):
                request = state.pending.request
                self.assertEqual(plan_now()["state"], "resumed")
                self.assertEqual(plan_now()["cost"], "已报告累计 USD 0.125")
                self.assertEqual(state.superseded_candidates[-1], self.state.candidate)
                self.assertEqual(state.repair_limit, 0)
                self.assertEqual([i.id for i in state.unresolved], ["B001"])
                self.assertFalse(self.case.events("milestone_passed"))
                issue, = request.required_issue_ids
                returned, = handoff_reviews(self.store.get_events("run", limit=-1), "M1")
                raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id,
                           delta_result="related", issue_checks=[
                               dict(id=issue, result="resolved", refs=["F1"], evidence="Isolated database and updated version")],
                           change_checks=[dict(id=r.id, issue_ids=[issue], result="related", evidence="Test fixes")
                                          for r in request.evidence if r.kind == "change"],
                           handoff_checks=[dict(id=returned["id"], result="resolved", refs=["H2", "G1"],
                                                evidence="Exact integration test edit verified")])
                return CLIResult("ok", 0, json.dumps(raw), "", 0, [])
            path = Path(kwargs["workdir"]) / TEST
            self.assertEqual(path.read_text(), OLD)
            self.assertFalse((path.parent / "runtime.db").exists())
            self.assertIn("AssertionError", kwargs["prompt"])
            path.write_text(FIXED)
            return CLIResult("ok", 0, json.dumps(dict(candidate_id="C17", repairs=[dict(
                id="B001", action="as_suggested", files=[TEST], reason="Isolate database",
                verification=COMMAND)])), "", 0, [], cost_usd=0.125)

        self.case.cli.side_effect = worker
        result = await self.engine.execute_run("run")
        self.assertEqual(result, RunStatus.READY_FOR_FINAL_GATE,
                         [e["message"] for e in self.store.get_events("run", limit=-1) if e["message"]][-20:])
        self.assertEqual(submit(plan)[0], 409)
        await recovery.run_pending(self.engine, "run")
        self.assertEqual(self.case.cli.call_count, 2)
        self.assertEqual([c["model"] for c in self.case.events("role_invoked")], [expert.spec, backup.spec])
        self.assertEqual(self.store.get_tasks("run"), before)
        self.assertEqual(self.runtime.read_bytes(), b"unrelated runtime")
        self.assertEqual((self.repo / TEST).read_text(), OLD)
        self.assertEqual(self.case.git_command("show", "ms:" + TEST), FIXED.rstrip())
        self.assertEqual(self.case.git_command("rev-parse", "ms^"), self.start)
        self.assertEqual(self.store.get_milestones("run")[0]["status"], TaskStatus.PASSED)
        checks = self.case.events("milestone_recovery_check")
        self.assertEqual([(c["command"], c["passed"]) for c in checks], [(COMMAND, False), (COMMAND, True)])
        self.assertIn("AssertionError", checks[0]["output_tail"])
        self.assertNotIn("ModuleNotFoundError", checks[0]["output_tail"])
        self.assertFalse(Path(checks[0]["worktree"]).exists())
        self.assertNotIn("repro-", self.case.git_command("worktree", "list", "--porcelain"))
        self.assertEqual((self.repo / "shared_lib/__init__.py").read_text(), "marker = 'ready'")
        review, = handoff_reviews(self.store.get_events("run", limit=-1), "M1")
        self.assertEqual(review["operations"], [dict(path=TEST, operation="modify", issue_id="B001")])
        self.assertEqual(review["handoff_sha"], checks[-1]["sha"])
        state = self.store.get_repair_state(self.node)
        self.assertEqual(state.candidate.candidate_sha, review["handoff_sha"])
        self.assertEqual(state.superseded_candidates[-1], self.state.candidate)
        self.assertIsNone(rr.repair_trigger(state))
        self.assertEqual(state.repair_limit, 0)
        self.assertFalse(state.unresolved)
        self.assertEqual(len(self.case.events("milestone_fix_round")), 2)
        self.assertEqual(len(self.case.events("gate_started")), 1)
        self.assertEqual(len(self.case.events("milestone_passed")), 1)

    async def quota_runs_out(self, *others):
        """额度在隔离修复中途用完：停在里程碑上等人，批准后回到普通返修。others 是同时存进目录的其他文件，返回该目录。"""
        for name in self.case.git:
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        self.enterContext(patch.object(self.engine.config_loader, "reload", return_value=self.cfg))
        self.approve()
        self.fail_milestone(self.store)
        recovery.execute(*self.args, recovery.preview(*self.args)["plan_id"])
        roots = []

        def limited(*args, **kwargs):
            roots.append(Path(kwargs["workdir"]))
            for name in (TEST, *others):
                (roots[0] / name).write_text("half written")
            return CLIResult("rate_limited", 1, "", "usage limit reached", 0, [], retry_after_sec=90_000)

        self.case.cli.side_effect = limited
        self.assertEqual(await self.engine.execute_run("run"), RunStatus.WAITING_HUMAN)
        decision, = self.store.list_open_decisions("run")
        self.assertEqual((decision["decision_kind"], decision["milestone_id"]), ("general", "M1"))
        self.assertIn("限流", self.store.get_run("run")["human_prompt"])

        self.store.reset_provider_backoff(self.cfg.roles["critical_executor"].provider)
        self.store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
        self.assertEqual(await self.engine.execute_run("run"), RunStatus.WAITING_HUMAN)
        decision, = self.store.list_open_decisions("run")  # a new round confirms its paths again
        self.assertEqual((decision["decision_kind"], decision["milestone_id"]), ("milestone_amendment", "M1"))
        self.assertEqual(len(roots), 1)
        self.assertFalse(self.case.events("run_exception"))
        return roots[0]

    async def test_quota_runs_out(self):
        self.assertFalse((await self.quota_runs_out()).exists())
        self.assertFalse(self.case.events("worktree_cleanup_warning"))

    async def test_quota_runs_out_beside_a_file_the_model_may_not_write(self):
        root = await self.quota_runs_out("notes.md")
        handoff.cleanup_takeover_worktrees(*self.args, refuse_dirty=False)
        self.assertEqual((root / "notes.md").read_text(), "half written")
        # When the milestone fails again, taking it over by hand leads back to this folder.
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        self.store.update_run_status("run", RunStatus.FAILED)
        with self.assertRaises(handoff.HandoffConflictError):  # the engine's own preparation leaves it alone
            handoff.prepare_takeover_worktree(*self.args)
        info = handoff.prepare_takeover_worktree(*self.args, actor="human")
        self.assertEqual((Path(info["worktree_path"]), info["dirty"]), (root, True))
        self.assertEqual((root / "notes.md").read_text(), "half written")

    async def test_quota_runs_out_in_a_folder_in_use(self):
        remove = git_ops.remove_worktree

        def in_use(repo, root, *args, **kwargs):
            if root.name.startswith("takeover-"):
                raise git_ops.GitError("Permission denied")
            return remove(repo, root, *args, **kwargs)
        with patch.object(git_ops, "remove_worktree", in_use):
            self.assertTrue((await self.quota_runs_out()).exists())
        self.assertEqual(len(self.case.events("worktree_cleanup_warning")), 1)

    def test_refusals(self):
        for operation in (None, "create"):
            if operation:
                self.approve(operation)
            snapshot = StateStore(self.repo / f"{operation}.sqlite")
            with self.store._connect() as src, snapshot._connect() as dst:
                src.backup(dst)
            self.fail_milestone(snapshot)
            args = snapshot, self.repo, self.cfg, "run"
            plan = recovery.preview(*args)
            self.assertFalse(plan["can_execute"], plan)
            with self.assertRaises(diagnosis.DiagnosisError):
                recovery.execute(*args, plan["plan_id"])
        self.assertFalse(self.case.events("handoff_worktree_prepared"))
        self.approve()
        self.fail_milestone(self.store)
        plan = recovery.preview(*self.args)
        self.assertTrue(plan["can_execute"], plan)
        info = handoff.prepare_takeover_worktree(*self.args)
        draft = Path(info["worktree_path"]) / TEST
        draft.write_text("keep")
        with self.assertRaises(diagnosis.DiagnosisError):
            recovery.execute(*self.args, plan["plan_id"])
        self.assertEqual(draft.read_text(), "keep")
        draft.write_text(OLD)
        for number in (1, 2):
            self.store.log_event("run", "milestone_fix_round", milestone_id="M1", payload={"round": number})
        exhausted = recovery.preview(*self.args)
        self.assertFalse(exhausted["can_execute"])
        self.assertIn("普通返工次数已用完", exhausted["next_step"])
        self.assertFalse(self.case.events("role_invoked"))

    def _prepare_pending_recovery(self):
        for name in self.case.git:
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        self.enterContext(patch.object(self.engine.config_loader, "reload", return_value=self.cfg))
        self.approve()
        self.fail_milestone(self.store)
        plan = recovery.preview(*self.args)
        self.assertTrue(plan["can_execute"], plan)
        recovery.execute(*self.args, plan["plan_id"])

    def _fix_only_worker(self, *args, **kwargs):
        path = Path(kwargs["workdir"]) / TEST
        path.write_text(FIXED)
        return CLIResult("ok", 0, json.dumps(dict(candidate_id="C17", repairs=[dict(
            id="B001", action="as_suggested", files=[TEST], reason="Isolate database",
            verification=COMMAND)])), "", 0, [], cost_usd=0.125)

    async def _assert_return_aborts_on_concurrent_control(self, trigger):
        self._prepare_pending_recovery()
        self.case.cli.side_effect = self._fix_only_worker
        real_seal = git_ops.seal_candidate_ref
        triggered = False

        def seal_with_race(repo, candidate, *args, **kwargs):
            nonlocal triggered
            if not triggered and len(self.case.events("milestone_recovery_check")) == 2:
                triggered = True
                trigger()
            return real_seal(repo, candidate, *args, **kwargs)

        with patch.object(git_ops, "seal_candidate_ref", side_effect=seal_with_race):
            result = await self.engine.execute_run("run")
        self.assertTrue(triggered)
        self.assertEqual(result, RunStatus.PAUSED)
        self.assertEqual(self.store.get_run("run")["status"], RunStatus.PAUSED)
        self.assertFalse(self.case.events("milestone_recovery_verified"))
        self.assertFalse(self.case.events("manual_handoff_returned"))
        self.assertFalse(self.case.events("failure_retried"))
        self.assertFalse(self.case.events("run_resumed"))
        self.assertFalse(self.case.events("run_exception"))

    async def test_return_respects_concurrent_pause(self):
        await self._assert_return_aborts_on_concurrent_control(lambda: self.store.pause_run("run"))

    async def test_return_respects_concurrent_stop(self):
        await self._assert_return_aborts_on_concurrent_control(lambda: self.store.request_run_stop("run"))
        self.assertTrue(self.store.is_stop_requested("run"))

    async def test_return_respects_concurrent_archive(self):
        def archive_run():
            with self.store._write_transaction() as conn:
                conn.execute("UPDATE runs SET archived_at = 1.0 WHERE id = 'run'")

        self._prepare_pending_recovery()
        self.case.cli.side_effect = self._fix_only_worker
        real_seal = git_ops.seal_candidate_ref
        triggered = False

        def seal_with_race(repo, candidate, *args, **kwargs):
            nonlocal triggered
            if not triggered and len(self.case.events("milestone_recovery_check")) == 2:
                triggered = True
                archive_run()
            return real_seal(repo, candidate, *args, **kwargs)

        with patch.object(git_ops, "seal_candidate_ref", side_effect=seal_with_race):
            result = await self.engine.execute_run("run")
        self.assertTrue(triggered)
        self.assertEqual(result, RunStatus.PAUSED)
        self.assertIsNotNone(self.store.get_run("run")["archived_at"])
        self.assertFalse(self.case.events("milestone_recovery_verified"))
        self.assertFalse(self.case.events("manual_handoff_returned"))
        self.assertFalse(self.case.events("failure_retried"))
        self.assertFalse(self.case.events("run_resumed"))
        self.assertFalse(self.case.events("run_exception"))

    async def _assert_run_pending_aborts_on_concurrent_control(self, trigger):
        self._prepare_pending_recovery()
        real_check = self.engine._check_repair_control
        triggered = False

        def check_then_race(run_id, *args, **kwargs):
            nonlocal triggered
            real_check(run_id, *args, **kwargs)
            if not triggered:
                triggered = True
                trigger()

        with patch.object(self.engine, "_check_repair_control", side_effect=check_then_race):
            result = await self.engine.execute_run("run")
        self.assertTrue(triggered)
        self.assertEqual(result, RunStatus.PAUSED)
        self.assertFalse(self.case.events("milestone_recovery_started"))
        self.assertFalse(self.case.events("run_exception"))
        self.assertEqual(self.case.cli.call_count, 0)

    async def test_run_pending_respects_concurrent_pause(self):
        await self._assert_run_pending_aborts_on_concurrent_control(lambda: self.store.pause_run("run"))
        self.assertEqual(self.store.get_run("run")["status"], RunStatus.PAUSED)

    async def test_run_pending_respects_concurrent_stop(self):
        await self._assert_run_pending_aborts_on_concurrent_control(lambda: self.store.request_run_stop("run"))
        self.assertEqual(self.store.get_run("run")["status"], RunStatus.PAUSED)
        self.assertTrue(self.store.is_stop_requested("run"))

    async def test_run_pending_respects_concurrent_archive(self):
        def archive_run():
            with self.store._write_transaction() as conn:
                conn.execute("UPDATE runs SET archived_at = 1.0 WHERE id = 'run'")

        await self._assert_run_pending_aborts_on_concurrent_control(archive_run)
        self.assertIsNotNone(self.store.get_run("run")["archived_at"])

    async def test_failed_post_commit_verification_is_not_offered_as_ready_handoff(self):
        self._prepare_pending_recovery()
        self.start_server(self.repo)
        self.server.store = self.store
        self.server.loader = self.engine.config_loader
        self.enterContext(patch.object(self.server.loader, "reload", return_value=self.cfg))
        spawn = self.server.daemon_spawner = Mock(return_value=4242)

        def partial_fix(*args, **kwargs):
            path = Path(kwargs["workdir"]) / TEST
            # Fixes only runtime.db isolation; version check still fails post-commit _check.
            path.write_text(OLD.replace("connect('runtime.db')", "connect(':memory:')"))
            return CLIResult("ok", 0, json.dumps(dict(candidate_id="C17", repairs=[dict(
                id="B001", action="as_suggested", files=[TEST], reason="Partial fix",
                verification=COMMAND)])), "", 0, [])

        self.case.cli.side_effect = partial_fix
        self.assertEqual(await self.engine.execute_run("run"), RunStatus.FAILED)
        info = handoff.inspect_handoff(*self.args)
        self.assertTrue(info and info["can_return"], info)
        workspace = dict(path=str(self.repo), generation=1)
        url = "/api/runs/run/recovery"
        query = urlencode({"expected_workspace": json.dumps(workspace)})
        code, plan = self.request("GET", url + "?" + query)
        self.assertEqual(code, 200, plan)
        self.assertEqual((plan["state"], plan["action"], plan["can_execute"]), ("blocked", "manual", False))
        self.assertEqual(self.request("POST", url, dict(expected_workspace=workspace, plan_id=plan["plan_id"]))[0], 409)
        spawn.assert_not_called()

    async def test_rejected_unfinished_write_resume_reopens_without_recovery_conflict(self):
        self._prepare_pending_recovery()

        def limited(*args, **kwargs):
            (Path(kwargs["workdir"]) / TEST).write_text("half written")
            return CLIResult("rate_limited", 1, "", "usage limit reached", 0, [], retry_after_sec=90_000)

        self.case.cli.side_effect = limited
        self.assertEqual(await self.engine.execute_run("run"), RunStatus.WAITING_HUMAN)
        decision, = self.store.list_open_decisions("run")
        self.store.resolve_decision("run", "reject", decision_id=decision["decision_id"])
        self.assertEqual(self.store.get_run("run")["status"], RunStatus.PAUSED)
        self.store.resume_run("run")
        self.assertEqual(await self.engine.execute_run("run"), RunStatus.WAITING_HUMAN)
        self.assertFalse(self.case.events("run_exception"))
        reopened, = self.store.list_open_decisions("run")
        self.assertNotEqual(reopened["decision_id"], decision["decision_id"])
        self.assertEqual(reopened["milestone_id"], "M1")

    async def test_unattended_auth_expired_in_recovery_leaves_takeover_and_resumes_cleanly(self):
        from dataclasses import replace as dc_replace
        from vibebaton import unattended

        marker = unattended.launch_snapshot(
            dc_replace(self.cfg, unattended=dc_replace(self.cfg.unattended, enabled=True))
        )
        with self.store._write_transaction() as conn:
            self.store._log_event_in_conn(conn, "run", unattended.SNAPSHOT_EVENT, payload=marker.to_dict())
        self._prepare_pending_recovery()
        roots = []

        def auth_expired(*args, **kwargs):
            roots.append(Path(kwargs["workdir"]))
            return CLIResult("auth_failed", 1, "", "token expired", 0, [])

        self.case.cli.side_effect = auth_expired
        self.assertEqual(await self.engine.execute_run("run"), RunStatus.WAITING_HUMAN)
        self.assertEqual(len(roots), 1)
        self.assertFalse(roots[0].exists())
        decision, = self.store.list_open_decisions("run")
        self.assertEqual(decision["milestone_id"], "M1")
        self.assertEqual(self.case.events("milestone_recovery_deferred")[-1]["reason"], "auth_expired")

        self.store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
        self.assertEqual(await self.engine.execute_run("run"), RunStatus.WAITING_HUMAN)
        self.assertFalse(self.case.events("run_exception"))
        self.assertEqual(self.store.get_run("run")["status"], RunStatus.WAITING_HUMAN)

    def test_fail_running_milestones_transitions_stranded_waiting_human_only(self):
        def clone(name):
            copy = StateStore(self.repo / f"{name}.sqlite")
            with self.store._connect() as src, copy._connect() as dst:
                src.backup(dst)
            return copy

        def m1_status(store):
            return next(m for m in store.get_milestones("run") if m["id"] == "M1")["status"]

        # 1. WAITING_HUMAN with 0 open decisions and no merge_intent -> transitions to FAILED.
        stranded = clone("stranded")
        stranded.update_milestone("run", "M1", TaskStatus.WAITING_HUMAN)
        stranded.update_run_status("run", RunStatus.FAILED)
        self.assertEqual(m1_status(stranded), TaskStatus.FAILED)

        # 2. WAITING_HUMAN with an open decision -> preserved as WAITING_HUMAN.
        with_decision = clone("with-decision")
        with_decision.open_decision("run", "general", "M1", None, self.state.candidate.candidate_sha,
                                    prompt="still waiting")
        self.assertEqual(m1_status(with_decision), TaskStatus.WAITING_HUMAN)
        with_decision.update_run_status("run", RunStatus.FAILED)
        self.assertEqual(m1_status(with_decision), TaskStatus.WAITING_HUMAN)

        # 3. WAITING_HUMAN with 0 open decisions but with merge_intent -> preserved as WAITING_HUMAN.
        from dataclasses import asdict, replace as dc_replace
        with_merge = clone("with-merge")
        with_merge.update_milestone("run", "M1", TaskStatus.WAITING_HUMAN)
        intent = rr.MergeIntent(rr.MergePath.DELIVERY, self.state.candidate, "ms",
                                self.state.candidate.candidate_sha, "dev", self.start, self.state.candidate.tree_sha)
        with with_merge._write_transaction() as conn:
            conn.execute(
                "UPDATE review_repair_state SET state_json=? WHERE run_id='run' AND node_kind='milestone' AND target_id='M1'",
                (json.dumps(asdict(dc_replace(self.state, merge_intent=intent))),),
            )
        with_merge.update_run_status("run", RunStatus.FAILED)
        self.assertEqual(m1_status(with_merge), TaskStatus.WAITING_HUMAN)

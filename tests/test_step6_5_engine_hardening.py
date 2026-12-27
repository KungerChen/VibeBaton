"""Step 6.5 M1: 并发 WAITING_HUMAN 兄弟任务恢复、里程碑交付链校验、round0_repair 边界测试。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.approval_policy_fixtures import make_repo_with_policy
from tests.readiness_fixtures import all_ready_host
from vibebaton import git_ops, review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, find_config_path
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.notifier import AttentionNotifier, NotificationResult
from vibebaton.review_repair import Contract, NodeKey
from vibebaton.schemas import (
    MilestoneSpec,
    PlanDAG,
    RunLimitPause,
    RunStatus,
    SchemaValidationError,
    TaskSpec,
    TaskStatus,
    VerdictKind,
)


class Step65M1Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        directory = self._tmp.name
        for ctx in (
            patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                       HOME=directory, USERPROFILE=directory, VIBEBATON_DISABLE_MODEL_SYNC="1",
                       VIBEBATON_DSH_HOME="", VIBEBATON_DSH_CREDENTIALS=str(Path(directory) / "absent")),
            all_ready_host(),
            patch("vibebaton.engine.pricing.trigger_background_pricing_sync"),
            patch.object(AttentionNotifier, "notify", return_value=NotificationResult(False, None, [])),
        ):
            self.enterContext(ctx)
        self.repo = make_repo_with_policy(Path(directory), None).resolve()
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(find_config_path(self.repo)), self.store)

    def _setup_v1_run(self, plan: PlanDAG) -> tuple[str, str]:
        rfc = self.repo / ".baton" / "00_RFC.md"
        rfc.write_text("# RFC\n\n- AC1: ok\n", encoding="utf-8")
        rid = self.engine.create_run(rfc)
        self.assertEqual(self.store.repair_contract(rid), Contract.V1)
        self.store.register_plan(rid, plan)
        dev_branch = f"baton/runs/{rid}"
        base = "main"
        git_ops.ensure_branch(self.repo, dev_branch, base)
        self.store.freeze_merge_branches(rid, base, dev_branch)
        self.store.update_run_status(rid, RunStatus.RUNNING)
        return rid, dev_branch

    async def test_2a_try_dispatch_blocks_new_v1_task_during_waiting_human(self):
        plan = PlanDAG("v1", "s", [MilestoneSpec("M1", "m1", tasks=[
            TaskSpec("T1", "t1", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["a.txt"]),
            TaskSpec("T2", "t2", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["b.txt"]),
        ])])
        rid, _ = self._setup_v1_run(plan)
        self.store.open_decision(rid, "general", "M1", "T1", None, prompt="wait")
        self.assertEqual(self.store.get_run(rid)["status"], RunStatus.WAITING_HUMAN)
        self.assertTrue(self.store.has_task_waiting_decision(rid, "T1"))
        self.assertFalse(self.store.has_task_waiting_decision(rid, "T2"))
        self.assertFalse(self.store.try_dispatch_task(rid, "T2", resume_existing=True))
        self.assertFalse(self.store.try_dispatch_task(rid, "T2", resume_existing=False))

    async def test_cooling_sibling_yields_to_a_new_decision_without_clearing_quota(self):
        plan = PlanDAG("v1", "s", [MilestoneSpec("M1", "m1", tasks=[TaskSpec("T1", "t1"), TaskSpec("T2", "t2")])])
        rid, _ = self._setup_v1_run(plan)
        self.assertTrue(self.store.try_dispatch_task(rid, "T2"))
        self.store.trigger_provider_cooldown("stub", [60], "limited")

        async def tick(_):
            self.assertEqual(self.store.get_task(rid, "T2")["status"], TaskStatus.COOLDOWN)
            self.assertFalse(self.store.list_open_decisions(rid), "kept sleeping while T1 needs a decision")
            self.store.open_decision(rid, "general", "M1", "T1", None, prompt="wait")

        with patch("vibebaton.engine.asyncio.sleep", tick), self.assertRaises(RunLimitPause):
            await self.engine._invoke_role(rid, "bulk_worker", "work", self.repo, "T2_exec_1", {},
                                           task_id="T2", milestone_id="M1")
        self.assertGreater(self.store.get_provider_cooldown("stub"), 0)
        self.assertEqual(self.store.get_task(rid, "T2")["status"], TaskStatus.RUNNING)

    async def test_2a_sibling_without_review_parks_and_resumes_without_unregistered_checkout(self):
        plan = PlanDAG("v1", "s", [MilestoneSpec("M1", "m1", tasks=[
            TaskSpec("T1", "t1", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["a.txt"]),
            TaskSpec("T2", "t2", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["b.txt"]),
        ])])
        rid, dev_branch = self._setup_v1_run(plan)
        m_branch = self.store.get_milestones(rid)[0]["branch_name"]
        git_ops.ensure_branch(self.repo, m_branch, dev_branch)

        writes = []

        async def fake_invoke(*, workdir, task_id=None, role_name="", **kwargs):
            writes.append((task_id, role_name))
            (Path(workdir) / "b.txt").write_text("from T2\n", encoding="utf-8")
            self.store.open_decision(rid, "general", "M1", "T1", None, prompt="T1 needs human")
            return CLIResult("ok", 0, "done", "", 0.1, []), "codex_sub:gpt-6.3-astra@medium"

        spec = plan.milestones[0].tasks[1]
        with patch.object(self.engine, "_invoke_role", side_effect=fake_invoke):
            ok = await self.engine._execute_task(
                run_id=rid, plan=plan, milestone_id="M1", spec=spec,
                milestone_branch=m_branch, overrides={}, catalog=[],
            )
        self.assertFalse(ok)
        self.assertEqual(len(writes), 1)
        events = self.store.get_events(rid, limit=-1)
        self.assertTrue(any(e["kind"] == "phase_task_sealed" and e["task_id"] == "T2" for e in events))
        self.assertFalse(any(e["kind"] == "repair_stopped" for e in events))

        # Resolve T1 decision and resume T2: must NOT re-invoke writer or hit unregistered_task_checkout.
        decision, = self.store.list_open_decisions(rid)
        self.store.resolve_decision(rid, "approve", decision_id=decision["decision_id"])
        self.store.update_run_status(rid, RunStatus.RUNNING)

        with patch.object(self.engine, "_invoke_role", side_effect=AssertionError("writer should not rerun")):
            ok2 = await self.engine._execute_task(
                run_id=rid, plan=plan, milestone_id="M1", spec=spec,
                milestone_branch=m_branch, overrides={}, catalog=[],
            )
        self.assertTrue(ok2)
        self.assertEqual(self.store.get_task(rid, "T2")["status"], TaskStatus.PASSED)

    async def test_2a_sibling_with_review_seals_ledger_and_parks_before_reviewer(self):
        plan = PlanDAG("v1", "s", [MilestoneSpec("M1", "m1", tasks=[
            TaskSpec("T1", "t1", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["a.txt"]),
            TaskSpec("T2", "t2", assignee_role="bulk_worker", reviewer_role="micro_orchestrator",
                     allowed_paths=["b.txt"], acceptance_criteria=["b.txt exists"]),
        ])])
        rid, dev_branch = self._setup_v1_run(plan)
        m_branch = self.store.get_milestones(rid)[0]["branch_name"]
        git_ops.ensure_branch(self.repo, m_branch, dev_branch)

        async def fake_invoke(*, workdir, role_name="", **kwargs):
            (Path(workdir) / "b.txt").write_text("reviewed T2\n", encoding="utf-8")
            self.store.open_decision(rid, "general", "M1", "T1", None, prompt="T1 needs human")
            return CLIResult("ok", 0, "done", "", 0.1, []), "codex_sub:gpt-6.3-astra@medium"

        spec = plan.milestones[0].tasks[1]
        with patch.object(self.engine, "_invoke_role", side_effect=fake_invoke), \
             patch.object(self.engine, "_run_review", side_effect=AssertionError("review must not run during WAITING_HUMAN")):
            ok = await self.engine._execute_task(
                run_id=rid, plan=plan, milestone_id="M1", spec=spec,
                milestone_branch=m_branch, overrides={}, catalog=[],
            )
        self.assertFalse(ok)
        # Candidate sealed and pending review recorded in repair ledger; no repair_stopped.
        state = self.store.get_repair_state(NodeKey(rid, "task", "T2"))
        self.assertIsNotNone(state)
        self.assertIsNotNone(state.pending)
        self.assertEqual(state.pending.kind, "review")
        self.assertFalse(any(e["kind"] == "repair_stopped" for e in self.store.get_events(rid, limit=-1)))

    async def test_2a_user_pause_and_real_unregistered_checkout_still_blocked(self):
        plan = PlanDAG("v1", "s", [MilestoneSpec("M1", "m1", tasks=[
            TaskSpec("T1", "t1", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["a.txt"]),
            TaskSpec("T2", "t2", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["b.txt"]),
        ])])
        rid, dev_branch = self._setup_v1_run(plan)
        m_branch = self.store.get_milestones(rid)[0]["branch_name"]
        git_ops.ensure_branch(self.repo, m_branch, dev_branch)

        # User PAUSED does NOT satisfy _waiting_sibling.
        self.store.pause_run(rid, summary="user paused")
        self.assertFalse(self.engine._waiting_sibling(rid, "T2"))
        self.store.update_run_status(rid, RunStatus.RUNNING)

        # Real unregistered checkout (leftover branch/worktree with no repair state or parked event) is still blocked.
        branch_name = f"baton/{rid[-6:]}/t2"
        wt_dir = self.engine._worktree_root() / rid[-6:] / "t2"
        git_ops.create_fresh_branch(self.repo, branch_name, m_branch)
        git_ops.create_takeover_worktree(self.repo, wt_dir, branch_name, worktree_settings=self.engine.cfg.worktree)
        spec = plan.milestones[0].tasks[1]
        ok = await self.engine._execute_task(
            run_id=rid, plan=plan, milestone_id="M1", spec=spec,
            milestone_branch=m_branch, overrides={}, catalog=[],
        )
        self.assertFalse(ok)
        self.assertEqual(self.store.get_task(rid, "T2")["status"], TaskStatus.FAILED)
        self.assertIn("unregistered_task_checkout", self.store.get_task(rid, "T2")["last_error"])

    async def test_2b_update_milestone_passed_forbidden_on_v1_and_chain_verified(self):
        plan = PlanDAG("v1", "s", [
            MilestoneSpec("M1", "m1", tasks=[
                TaskSpec("T1", "t1", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["a.txt"]),
            ]),
            MilestoneSpec("M2", "m2", tasks=[
                TaskSpec("T2", "t2", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["b.txt"]),
            ]),
        ])
        rid, dev_branch = self._setup_v1_run(plan)
        with self.assertRaises(SchemaValidationError):
            self.store.update_milestone(rid, "M1", TaskStatus.PASSED)

        # Simulate a corrupted DB where M1 was marked PASSED without a verified delivery on dev_branch.
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET status = ? WHERE run_id = ? AND id = ?",
                         (TaskStatus.PASSED.value, rid, "M1"))
        err = self.engine._verify_previous_milestone_delivery(rid, "M1", dev_branch)
        self.assertIsNotNone(err)
        self.assertIn("M1", err)

        # Running execute_run must stop before creating M2 branch and preserve workspace.
        m2_branch = self.store.get_milestones(rid)[1]["branch_name"]
        plan_path = self.engine._runtime_dir(rid) / "plan.json"
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False), encoding="utf-8")
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET plan_path = ? WHERE id = ?", (str(plan_path), rid))
        status = await self.engine.execute_run(rid)
        self.assertEqual(status, RunStatus.FAILED)
        self.assertFalse(git_ops._branch_exists(self.repo, m2_branch))
        events = self.store.get_events(rid, limit=-1)
        stopped = [e for e in events if e["kind"] == "repair_stopped"]
        self.assertTrue(stopped)
        self.assertEqual(json.loads(stopped[-1]["payload_json"])["reason"], "milestone_delivery_chain_broken")
        self.assertIn("return_handoff_run", self.store.get_run(rid)["summary"])

    async def test_4c_round0_repair_vs_scoped_repair_source_boundary(self):
        plan = PlanDAG("v1", "s", [MilestoneSpec("M1", "m1", gate_commands=["echo ok"], tasks=[
            TaskSpec("T1", "t1", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["a.txt"]),
        ])])
        rid, dev_branch = self._setup_v1_run(plan)
        ms = plan.milestones[0]
        m_branch = self.store.get_milestones(rid)[0]["branch_name"]
        git_ops.ensure_branch(self.repo, m_branch, dev_branch)
        head_sha = git_ops.resolve_ref_sha(self.repo, f"refs/heads/{m_branch}")
        tree_sha = git_ops._run_git(self.repo, ["rev-parse", f"{head_sha}^{{tree}}"]).stdout.strip()
        node = NodeKey(rid, "milestone", "M1")
        cand = rr.Candidate(node, 0, "cand0", head_sha, head_sha, tree_sha)
        active = rr.NodeState(node, 0, 2, cand, duty=rr.ReviewDuty())

        seen_sources: list[str | None] = []
        orig_guard = self.engine._separation_guard

        def spy_guard(run_id, task_id, milestone_id, source=None):
            seen_sources.append(source)
            return orig_guard(run_id, task_id, milestone_id, source)

        with patch.object(self.store, "get_repair_state", return_value=active), \
             patch.object(self.engine, "_milestone_targets",
                          return_value=(rr.RepairTarget.from_spec("critical_executor", "codex_sub", "gpt-6.3-astra@medium"),)), \
             patch.object(self.engine, "_separation_guard", side_effect=spy_guard), \
             patch.object(self.engine, "_invoke_role",
                          new=AsyncMock(return_value=(CLIResult("error", 1, "", "stop", 0.1, []), "codex_sub:gpt-6.3-astra@medium"))):
            ok = await self.engine._apply_milestone_fix(
                run_id=rid, milestone=ms, milestone_branch=m_branch, fix_branch=m_branch,
                workdir=self.repo, fix_round=0, feedback="deferral",
                deferrals=[{"deferral_id": "d1"}], overrides={},
                amendment_remediation=False, active=active,
            )
        self.assertFalse(ok)
        self.assertEqual(seen_sources, ["round0_repair"])

        # Real NodeState with an actual REWORK review (no mock on rr.repair_trigger):
        # repair_trigger(active) is True -> routes to run_scoped_repair (post-review "repair").
        req = rr.ReviewRequest("rev1", cand, "milestone", (), ())
        finding = rr.Finding(file="a.txt", category="bug", message="broken", criterion="AC1",
                             suggested_fix="fix", verification="test", line=1, tier="blocking")
        rev = rr.Review(req, "claude_sub:claude-opus-5-6@high", VerdictKind.MINOR_FIX, "needs fix",
                        blocking_issues=(finding,), delta_result="not_applicable")
        rework_state = rr.apply_review(rr.NodeState(node, 0, 2, cand, pending=rr.Pending("review", req)), rev)
        self.assertIsNotNone(rr.repair_trigger(rework_state))
        with patch.object(self.store, "get_repair_state", return_value=rework_state), \
             patch.object(self.engine, "run_scoped_repair", new=AsyncMock(return_value=True)) as scoped:
            res = await self.engine._apply_milestone_fix(
                run_id=rid, milestone=ms, milestone_branch=m_branch, fix_branch=m_branch,
                workdir=self.repo, fix_round=0, feedback="rework",
                deferrals=[], overrides={},
                amendment_remediation=False, active=rework_state,
            )
        self.assertTrue(res)
        scoped.assert_awaited_once()

    async def test_2a_queued_writer_blocked_and_publish_recheck_parks_sibling(self):
        plan = PlanDAG("v1", "s", [MilestoneSpec("M1", "m1", tasks=[
            TaskSpec("T1", "t1", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["a.txt"]),
            TaskSpec("T2", "t2", assignee_role="bulk_worker", reviewer_role=None, allowed_paths=["b.txt"]),
        ])])
        rid, dev_branch = self._setup_v1_run(plan)
        m_branch = self.store.get_milestones(rid)[0]["branch_name"]
        git_ops.ensure_branch(self.repo, m_branch, dev_branch)

        # X-B2: a queued non-review writer must pause at _dispatch_provider when V1 run is WAITING_HUMAN.
        self.store.open_decision(rid, "general", "M1", "T1", None, prompt="T1 waiting")
        provider = next(iter(self.engine.cfg.providers.values()))
        with self.assertRaises(RunLimitPause):
            await self.engine._dispatch_provider(
                rid, self.engine.cfg, "bulk_worker", provider, "gpt-6.3-astra@medium", "prompt", self.repo,
                "T2_exec_1", record_role=False, task_id="T2", milestone_id="M1",
            )

        # C-B3 / X-B1: review-less sibling pausing during _publish_candidate seals phase_task_sealed.
        decision, = self.store.list_open_decisions(rid)
        self.store.resolve_decision(rid, "approve", decision_id=decision["decision_id"])
        self.store.update_run_status(rid, RunStatus.RUNNING)

        async def fake_invoke(*, workdir, **kwargs):
            (Path(workdir) / "b.txt").write_text("from T2\n", encoding="utf-8")
            return CLIResult("ok", 0, "done", "", 0.1, []), "codex_sub:gpt-6.3-astra@medium"

        async def pause_during_publish(*args, **kwargs):
            self.store.open_decision(rid, "general", "M1", "T1", None, prompt="T1 waiting during recheck")
            raise RunLimitPause()

        spec = plan.milestones[0].tasks[1]
        with patch.object(self.engine, "_invoke_role", side_effect=fake_invoke), \
             patch.object(self.engine, "_publish_candidate", side_effect=pause_during_publish):
            ok = await self.engine._execute_task(
                run_id=rid, plan=plan, milestone_id="M1", spec=spec,
                milestone_branch=m_branch, overrides={}, catalog=[],
            )
        self.assertFalse(ok)
        self.assertTrue(any(
            e["kind"] == "phase_task_sealed" and e["task_id"] == "T2"
            for e in self.store.get_events(rid, limit=-1)
        ))


class CleanWorktreesScriptTests(unittest.TestCase):
    def test_audit_and_apply_archives_and_preserves_dirty_and_branch(self):
        import importlib.util
        import time as _time

        spec = importlib.util.spec_from_file_location(
            "clean_worktrees", Path(__file__).resolve().parents[1] / "scripts" / "clean_worktrees.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = make_repo_with_policy(root / "base", None).resolve()
            clean_wt = repo.parent / f"{repo.name}-wt-clean"
            dirty_wt = repo.parent / f"{repo.name}-wt-dirty"
            shell_wt = repo.parent / f"{repo.name}-wt-shell"
            git_ops._run_git(repo, ["worktree", "add", "-b", "feat/clean", str(clean_wt), "main"])
            git_ops._run_git(repo, ["worktree", "add", "-b", "feat/dirty", str(dirty_wt), "main"])
            (dirty_wt / "untracked.txt").write_text("keep me\n", encoding="utf-8")
            (shell_wt / "web").mkdir(parents=True)
            # Age clean_wt & its gitdir > 48h
            old = _time.time() - 72 * 3600
            gd = Path(git_ops._run_git(clean_wt, ["rev-parse", "--git-dir"]).stdout.strip())
            if not gd.is_absolute():
                gd = (clean_wt / gd).resolve()
            for base_dir in (clean_wt, gd):
                for cur, dirs, files in os.walk(base_dir):
                    for f in files:
                        try:
                            os.utime(Path(cur) / f, (old, old))
                        except OSError:
                            pass
                    try:
                        os.utime(cur, (old, old))
                    except OSError:
                        pass

            with self.assertRaises(ValueError):
                mod.audit_worktrees(repo, min_age_hours=-1.0)
            with self.assertRaises(ValueError):
                mod.audit_worktrees(repo, min_age_hours=float("nan"))

            audit = mod.audit_worktrees(repo, min_age_hours=48.0)
            self.assertEqual([x["path"] for x in audit["eligible_worktrees"]], [str(clean_wt)])
            self.assertEqual([x["path"] for x in audit["dirty_worktrees"]], [str(dirty_wt)])
            self.assertEqual([x["path"] for x in audit["eligible_shells"]], [str(shell_wt)])

            applied = mod.apply_cleanup(repo, audit, min_age_hours=48.0)
            self.assertEqual(applied["errors"], [])
            self.assertEqual(len(applied["removed_worktrees"]), 1)
            self.assertEqual(len(applied["removed_shells"]), 1)
            self.assertFalse(clean_wt.exists())
            self.assertFalse(shell_wt.exists())
            self.assertTrue(dirty_wt.exists())
            self.assertTrue(git_ops._branch_exists(repo, "feat/clean"))
            archive_ref = applied["removed_worktrees"][0]["archive_ref"]
            self.assertEqual(git_ops._run_git(repo, ["show-ref", "--verify", "--quiet", archive_ref], check=False).returncode, 0)

    def test_read_db_blocks_handles_malformed_state_json(self):
        import importlib.util
        import sqlite3

        spec = importlib.util.spec_from_file_location(
            "clean_worktrees", Path(__file__).resolve().parents[1] / "scripts" / "clean_worktrees.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.sqlite"
            conn = sqlite3.connect(db_path)
            with conn:
                conn.execute("CREATE TABLE review_repair_state (run_id TEXT, node_kind TEXT, target_id TEXT, state_json TEXT)")
                rows = [
                    ("run-null", "task", "T1", None),
                    ("run-bad-json", "task", "T1", "{not-json"),
                    ("run-list", "task", "T1", "[]"),
                    ("run-json-null", "task", "T1", "null"),
                    ("run-deep", "task", "T1", "[" * 1500 + "]" * 1500),
                    ("run-clean", "task", "T1", '{"pending": false}'),
                ]
                conn.executemany("INSERT INTO review_repair_state VALUES (?, ?, ?, ?)", rows)
            conn.close()

            blocked_runs, _, unreadable = mod._read_db_blocks(db_path)
            self.assertFalse(unreadable)
            self.assertEqual(blocked_runs, {"run-null", "run-bad-json", "run-list", "run-json-null", "run-deep"})


"""Phase 23 Golden Example: exercise handoff and model retry against a real Git and SQLite fixture.

Work record 20261210-170848-p23-m1-t1-handoff-contract (PST).
M1-T1 adds the takeover worktree and retry-model contracts plus this reusable
fixture for M1-T2 database and M1-T3 engine coverage. The supplied parallel
gate passed 71 tests across four modules. The tests use isolated repositories
and SQLite databases. Status is self-tested, pending user acceptance.
Worktree branch: baton/822ee3/m1-t1. Diff base: 8774a43.

Work record 20261210-171350-p23-m1-t2-handoff-db (PST).
M1-T2 adds the SQLite handoff transaction and retry-model receipt in
src/vibebaton/db.py. HandoffRetryDatabaseTests covers the transaction,
rollback, replay and legacy payload bytes. The initial tests reproduced
the missing APIs. The final specified parallel gate passed 73 tests across
three modules. A separate concurrent return check produced one write and
one replay with two events total. Status is self-tested, pending user
acceptance. Engine and HTTP integration are subsequent Phase 23 tasks.
Worktree branch: baton/822ee3/m1-t2. Diff base: d6bf3fd.

Work record 20261210-172708-p23-m1-t3-handoff-engine (PST).
M1-T3 integrates takeover preparation, cleanup, reviewer notes and model
selection into the engine. The new isolated Git and SQLite cases reproduced
the missing engine wiring before the fix. The first integration gate exposed
two fixture errors involving elapsed time in review prompts and the CLI
workdir argument. The prescribed gate passed 89 tests across three modules
after those fixes. The notification and diagnosis retry-note suites passed
21 more tests. Provider replies are simulated. Status is self-tested,
pending user acceptance.
Worktree branch: baton/822ee3/m1-t3. Diff base: 2255fa2.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, ClassVar, NamedTuple
from unittest.mock import patch

from vibebaton import diagnosis, git_ops, handoff
from vibebaton.cli_runner import CLIResult
from vibebaton.config import BatonConfig, DaemonSettings, HotReloadConfig, PolicySettings, ProviderConfig
from vibebaton.db import ActiveRunError, RetriedTasks, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus, TaskTier
from vibebaton.schemas import RunLimitPause
from tests import repair_fixtures as fx


class HandoffRunCase(unittest.TestCase):
    """A registered two-milestone run with a fresh workspace and database for each test."""

    with_git: ClassVar[bool] = True
    model_overrides: ClassVar[dict[str, str]] = {}

    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "0",
        }))
        self.repo = Path(self.enterContext(TemporaryDirectory(prefix="vb-handoff-"))).resolve()
        self.cfg = BatonConfig(
            DaemonSettings(worktree_root=".baton/takeover trees"), PolicySettings(),
            {"local": ProviderConfig("local"), "remote": ProviderConfig("remote", type="http")}, {},
        )
        self.rfc = self.repo / "RFC.md"
        self.rfc.write_text("# Manual recovery\n", encoding="utf-8")

        self.store = StateStore(self.repo / ".baton" / "state.sqlite", workspace=self.repo)
        # Failures and handoffs are written here directly rather than produced by the engine: a legacy run.
        self.run_id = fx.legacy_sample(self.store, self.store.create_run(
            self.repo, self.rfc, run_id="run-handoff-012abc", model_overrides=self.model_overrides,
        ))
        self.plan = PlanDAG("v1", "Manual recovery", [
            MilestoneSpec("M1", "Recover tasks", tasks=[
                TaskSpec("M1-T1", "Implement recovery"),
                TaskSpec("M1-T2", "Follow up", depends_on=["M1-T1"]),
            ]),
            MilestoneSpec("M2", "Run next milestone", tasks=[TaskSpec("M2-T1", "Continue")]),
        ])
        self.store.register_plan(self.run_id, self.plan)
        self.branches = {row["id"]: row["branch_name"] for row in self.store.get_milestones(self.run_id)}
        if self.with_git:
            self.init_git()

    def init_git(self) -> None:
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_COUNT": "3",
            "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "VibeBaton Tests",
            "GIT_CONFIG_KEY_1": "user.email", "GIT_CONFIG_VALUE_1": "test@vibebaton.local",
            "GIT_CONFIG_KEY_2": "core.autocrlf", "GIT_CONFIG_VALUE_2": "false",
        }))
        self.git("init", "-b", "main")
        self.shared_node_modules = self.repo / "web" / "node_modules"
        self.shared_node_modules.mkdir(parents=True)
        (self.shared_node_modules / "keep.txt").write_text("shared", encoding="utf-8")
        (self.repo / "web" / "index.html").write_text("<main>Test project</main>\n", encoding="utf-8")
        self.git("add", "RFC.md", "web/index.html")
        self.git("commit", "-m", "Initial project")
        self.base_sha = self.git("rev-parse", "HEAD").strip()
        branches = [self.cfg.daemon.dev_branch, *self.branches.values()]
        creates = "".join(f"create refs/heads/{branch} {self.base_sha}\n" for branch in branches)
        git_ops._run_git_bytes(self.repo, ["update-ref", "--stdin"], input_bytes=creates.encode("utf-8"))

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return git_ops._run_git(cwd or self.repo, list(args)).stdout

    def fail_run(self, milestone_id: str = "M1", *, failed_task_id: str | None = "M1-T1") -> None:
        if failed_task_id is not None:
            self.store.update_task(self.run_id, failed_task_id, status=TaskStatus.FAILED)
        self.store.update_milestone(self.run_id, milestone_id, TaskStatus.FAILED)
        self.store.update_run_status(self.run_id, RunStatus.FAILED, summary=f"{milestone_id} failed.")

    def takeover_path(self, milestone_id: str = "M1") -> Path:
        return handoff.takeover_worktree_path(self.repo, self.cfg.daemon.worktree_root, self.run_id, milestone_id)

    def inspect(self) -> dict[str, Any]:
        info = handoff.inspect_handoff(self.store, self.repo, self.cfg, self.run_id)
        if info is None:
            self.fail("Expected a handoff for the failed milestone.")
        return info

    def prepare(self, *, actor: str = "engine") -> dict[str, Any]:
        return handoff.prepare_takeover_worktree(self.store, self.repo, self.cfg, self.run_id, actor=actor)

    def prepare_failed_takeover(self) -> Path:
        self.fail_run()
        self.prepare()
        return self.takeover_path()

    def commit_in_takeover(self, *, amend: bool = False) -> str:
        wt = self.takeover_path()
        (wt / "recovery.txt").write_text("Manual repair\n", encoding="utf-8")
        self.git("add", "recovery.txt", cwd=wt)
        if amend:
            self.git("commit", "--amend", "--no-edit", cwd=wt)
        else:
            self.git("commit", "-m", "Recover the failed milestone", cwd=wt)
        return self.git("rev-parse", "HEAD", cwd=wt).strip()

    def events(self) -> list[dict[str, Any]]:
        return self.store.get_events(self.run_id, limit=-1)

    def record_retry(self, **payload: Any) -> None:
        self.store.log_event(self.run_id, "failure_retried", actor="human", payload=payload)


class HandoffWorktreeTests(HandoffRunCase):
    def test_prepared_path_survives_a_worktree_root_change(self) -> None:
        wt = self.prepare_failed_takeover()
        head = self.commit_in_takeover()
        draft = wt / "draft.txt"
        draft.write_text("Keep my draft", encoding="utf-8")
        self.cfg.daemon.worktree_root = ".baton/new checkout root"
        info = self.inspect()
        self.assertEqual(info["worktree_path"], str(wt))
        self.assertEqual(info["head_sha"], head)
        self.assertEqual(info["baseline_sha"], self.base_sha)
        self.assertTrue(info["worktree_exists"])
        self.assertEqual(info["dirty_files"], ["draft.txt"])
        self.assertFalse(info["can_return"])
        self.assertEqual(self.prepare(), info)
        self.assertFalse(self.takeover_path().exists())
        for operation in (handoff.assert_takeover_worktrees_clean, handoff.cleanup_takeover_worktrees):
            with self.assertRaises(handoff.HandoffConflictError) as error:
                operation(self.store, self.repo, self.cfg, self.run_id)
            self.assertEqual(error.exception.code, "WORKTREE_DIRTY")
        self.assertEqual(draft.read_text(encoding="utf-8"), "Keep my draft")
        draft.unlink()
        self.assertTrue(self.inspect()["can_return"])
        handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertFalse(wt.exists())

    def test_inspect_leaves_index_bytes_unchanged_after_mtime_only_touch(self) -> None:
        wt = self.prepare_failed_takeover()
        tracked = wt / "RFC.md"
        index = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=wt).strip())
        before = index.read_bytes()
        stat = tracked.stat()
        os.utime(tracked, ns=(stat.st_atime_ns, stat.st_mtime_ns - 10_000_000_000))
        with patch.object(git_ops, "probe_git", wraps=git_ops.probe_git) as probe:
            self.assertFalse(self.inspect()["dirty"])
            checkout_queries = [call.args for call in probe.call_args_list if call.args[0] == wt]
            self.assertEqual(len(checkout_queries), 1)
            self.assertIn("--git-common-dir", checkout_queries[0])
            self.assertIn("--git-dir", checkout_queries[0])
        self.assertEqual(index.read_bytes(), before)
        tracked.write_text("Unstaged change", encoding="utf-8")
        (wt / "staged.txt").write_text("Staged", encoding="utf-8")
        self.git("add", "staged.txt", cwd=wt)
        (wt / "untracked.txt").write_text("Untracked", encoding="utf-8")
        outside = self.repo / "link-target"
        outside.mkdir()
        with (self.repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
            exclude.write("\n/escape\n")
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(outside), str(wt / "escape"))
        else:
            (wt / "escape").symlink_to(outside, target_is_directory=True)
        before = index.read_bytes()
        self.assertEqual(self.inspect()["dirty_files"], ["RFC.md", "escape", "staged.txt", "untracked.txt"])
        self.assertEqual(index.read_bytes(), before)

    def test_cleanup_accepts_an_unignored_cache_after_a_manual_commit(self) -> None:
        wt = self.prepare_failed_takeover()
        head = self.commit_in_takeover()
        cache = wt / "__pycache__" / "example.pyc"
        cache.parent.mkdir()
        cache.write_bytes(b"generated bytecode")
        self.assertIn("__pycache__/example.pyc", self.git("status", "--porcelain", "-uall", cwd=wt))
        self.assertEqual(self.inspect()["dirty_files"], [])
        self.assertTrue(self.inspect()["can_return"])

        handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)

        self.assertFalse(wt.exists())
        self.assertEqual(self.git("rev-parse", self.branches["M1"]).strip(), head)
        self.assertEqual((self.shared_node_modules / "keep.txt").read_text(encoding="utf-8"), "shared")

    def test_cleanup_protects_staged_files_in_artifact_paths(self) -> None:
        wt = self.prepare_failed_takeover()
        artifact = wt / "fixture.pyc"
        artifact.write_bytes(b"fixture intended for the repository")
        self.git("add", "fixture.pyc", cwd=wt)
        self.assertEqual(self.inspect()["dirty_files"], ["fixture.pyc"])

        with self.assertRaises(handoff.HandoffConflictError) as error:
            handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertEqual(error.exception.details, {"dirty_files": ["fixture.pyc"]})
        self.assertEqual(artifact.read_bytes(), b"fixture intended for the repository")

    def test_cleanup_preserves_a_draft_saved_after_the_final_dirty_check(self) -> None:
        wt = self.prepare_failed_takeover()
        draft = wt / "late-draft.txt"
        cache = wt / "__pycache__" / "late.pyc"
        cache.parent.mkdir()
        cache.write_bytes(b"generated bytecode")
        run_git = git_ops._run_git

        def save_then_remove(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            if args[:2] == ["worktree", "remove"]:
                self.assertFalse(cache.exists())
                draft.write_text("Saved immediately before removal", encoding="utf-8")
            return run_git(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=save_then_remove):
            with self.assertRaises(handoff.HandoffConflictError) as error:
                handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertEqual(error.exception.code, "WORKTREE_DIRTY")
        self.assertEqual(error.exception.details, {"dirty_files": ["late-draft.txt"]})
        self.assertEqual(draft.read_text(encoding="utf-8"), "Saved immediately before removal")
        self.assertEqual((wt / "web" / "node_modules").resolve(), self.shared_node_modules)
        self.assertTrue(self.inspect()["worktree_exists"])

    def test_prepare_reuses_a_checkout_created_after_registration_was_read(self) -> None:
        self.fail_run()
        wt = self.takeover_path()
        branch = self.branches["M1"]
        create_only = git_ops.create_takeover_worktree

        def create_first(*args: Any, **kwargs: Any) -> Path:
            create_only(self.repo, wt, branch)
            self.commit_in_takeover()
            (wt / "draft.txt").write_text("Saved by the first owner", encoding="utf-8")
            return create_only(*args, **kwargs)

        with patch.object(git_ops, "create_takeover_worktree", side_effect=create_first):
            info = self.prepare()
        self.assertEqual(info["baseline_sha"], self.base_sha)
        self.assertEqual(info["ahead_commits"], 1)
        self.assertEqual(info["dirty_files"], ["draft.txt"])
        self.assertEqual((wt / "draft.txt").read_text(encoding="utf-8"), "Saved by the first owner")

    def test_engine_and_human_preparation_share_one_baseline(self) -> None:
        self.fail_run()
        with ThreadPoolExecutor(max_workers=2) as pool:
            engine = pool.submit(self.prepare, actor="engine")
            human = pool.submit(self.prepare, actor="human")
            self.assertEqual(engine.result(), human.result())
        prepared = [event for event in self.events() if event["kind"] == "handoff_worktree_prepared"]
        self.assertEqual(len(prepared), 1)
        self.assertEqual(json.loads(prepared[0]["payload_json"])["baseline_sha"], self.base_sha)

    def test_takeover_path_resolves_relative_and_absolute_roots(self) -> None:
        expected = self.repo / ".baton" / "takeover trees" / "012abc" / "takeover-m1"
        for root in (".baton/takeover trees", expected.parent.parent):
            with self.subTest(root=root):
                self.assertEqual(handoff.takeover_worktree_path(self.repo, root, self.run_id, "M1"), expected)

    def test_prepare_and_cleanup_reject_invalid_roots_before_git_changes(self) -> None:
        self.prepare_failed_takeover()
        outside = Path(self.enterContext(TemporaryDirectory(prefix="vb-handoff-outside-"))).resolve()
        link = self.repo / "redirected"
        if os.name == "nt":
            subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)], check=True)
            self.addCleanup(os.rmdir, link)
        else:
            link.symlink_to(outside, target_is_directory=True)
        worktrees = self.git("worktree", "list", "--porcelain", "-z")
        branches = self.git("show-ref", "--heads")
        events = self.events()
        for root in (".git/takeovers", str(self.repo / ".git" / "takeovers"), "redirected/takeovers", str(link)):
            for operation in (handoff.prepare_takeover_worktree, handoff.cleanup_takeover_worktrees):
                with self.subTest(root=root, operation=operation.__name__):
                    self.cfg.daemon.worktree_root = root
                    with self.assertRaises(handoff.HandoffConflictError) as error:
                        operation(self.store, self.repo, self.cfg, self.run_id)
                    self.assertEqual(error.exception.code, "HANDOFF_UNAVAILABLE")
                    self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), worktrees)
                    self.assertEqual(self.git("show-ref", "--heads"), branches)
                    self.assertEqual(self.events(), events)
        self.assertFalse((self.repo / ".git" / "takeovers").exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_prepare_and_cleanup_support_an_absolute_root_outside_the_repo(self) -> None:
        self.fail_run()
        outside = Path(self.enterContext(TemporaryDirectory(prefix="vb-handoff-outside-"))).resolve()
        self.cfg.daemon.worktree_root = str(outside / "takeovers")
        info = self.prepare()
        wt = outside / "takeovers" / self.run_id[-6:] / "takeover-m1"
        self.assertEqual(info["worktree_path"], str(wt))
        self.assertTrue(wt.is_dir())
        handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertFalse(wt.exists())

    def test_inspect_returns_fixed_status_for_lowest_index_failed_milestone(self) -> None:
        self.fail_run("M2", failed_task_id="M2-T1")
        self.fail_run()
        self.assertEqual(self.inspect(), {
            "milestone_id": "M1",
            "branch_name": self.branches["M1"],
            "worktree_path": str(self.takeover_path()),
            "worktree_exists": False,
            "baseline_sha": self.base_sha,
            "head_sha": self.base_sha,
            "ahead_commits": 0,
            "dirty": False,
            "dirty_files": [],
            "valid_base": True,
            "can_return": False,
            "failed_task_ids": ["M1-T1"],
            "pending_task_ids": ["M1-T2"],
        })
        self.assertFalse(self.takeover_path().parent.exists())

    def test_inspect_and_prepare_unavailable_states(self) -> None:
        self.assertIsNone(handoff.inspect_handoff(self.store, self.repo, self.cfg, "missing"))
        for state, repo, code in (
            ("pending run", self.repo, "RUN_NOT_FAILED"),
            ("planning failure", self.repo, "HANDOFF_UNAVAILABLE"),
            ("non-Git", self.repo / "missing-repo", "HANDOFF_UNAVAILABLE"),
            ("missing milestone branch", self.repo, "HANDOFF_UNAVAILABLE"),
        ):
            with self.subTest(state=state):
                if state == "planning failure":
                    self.store.update_run_status(self.run_id, RunStatus.FAILED)
                if state == "non-Git":
                    self.fail_run()
                if state == "missing milestone branch":
                    self.git("branch", "-D", self.branches["M1"])
                self.assertIsNone(handoff.inspect_handoff(self.store, repo, self.cfg, self.run_id))
                with self.assertRaises(handoff.HandoffConflictError) as error:
                    handoff.prepare_takeover_worktree(self.store, repo, self.cfg, self.run_id)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(str(error.exception), error.exception.message)

    def test_inspect_preserves_refs_worktree_registration_and_database(self) -> None:
        shutil.rmtree(self.prepare_failed_takeover())
        token = "pid:0:stale"
        with self.store._connect() as conn:
            conn.execute("INSERT INTO run_execution_locks VALUES (?, ?)", (self.run_id, token))
        refs = self.git("show-ref", "--heads")
        worktrees = self.git("worktree", "list", "--porcelain", "-z")
        events = self.events()

        self.assertFalse(self.inspect()["worktree_exists"])

        self.assertFalse(self.takeover_path().exists())
        self.assertEqual(self.git("show-ref", "--heads"), refs)
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), worktrees)
        self.assertEqual(self.events(), events)
        with self.store._connect() as conn:
            lock = conn.execute("SELECT token FROM run_execution_locks WHERE run_id = ?", (self.run_id,)).fetchone()
        self.assertIsNotNone(lock)
        self.assertEqual(lock["token"], token)

    def test_prepare_is_idempotent_and_retains_baseline_after_directory_deletion(self) -> None:
        self.fail_run()
        initial = self.prepare(actor="human")
        wt = self.takeover_path()
        self.assertTrue(initial["worktree_exists"])
        self.assertFalse(initial["can_return"])
        self.assertEqual(initial["ahead_commits"], 0)
        head = self.commit_in_takeover()
        draft = wt / "draft.txt"
        draft.write_text("Keep my draft", encoding="utf-8")
        existing = self.prepare()
        self.assertEqual(draft.read_text(encoding="utf-8"), "Keep my draft")
        self.assertEqual(existing["head_sha"], head)
        self.assertTrue(existing["dirty"])
        self.assertFalse(existing["can_return"])
        draft.unlink()
        shutil.rmtree(wt)

        restored = self.prepare()
        expected_payload = {
            "milestone_id": "M1", "branch_name": self.branches["M1"], "worktree_path": str(wt),
            "baseline_sha": self.base_sha, "failure_epoch": 0,
        }
        prepared = [event for event in self.events() if event["kind"] == "handoff_worktree_prepared"]
        self.assertEqual([event["actor"] for event in prepared], ["human", "engine"])
        self.assertEqual([json.loads(event["payload_json"]) for event in prepared], [expected_payload] * 2)
        self.assertEqual(restored["baseline_sha"], self.base_sha)
        self.assertEqual(restored["head_sha"], head)
        self.assertEqual(restored["ahead_commits"], 1)
        self.assertTrue(restored["worktree_exists"])
        self.assertTrue(restored["can_return"])

    def test_prepare_records_new_epoch_for_registered_worktree(self) -> None:
        self.prepare_failed_takeover()
        head = self.commit_in_takeover()
        self.record_retry(task_ids=["M1-T1"], milestone_ids=["M1"])

        self.assertEqual(self.inspect()["baseline_sha"], head)
        with patch.object(git_ops, "create_worktree", wraps=git_ops.create_worktree) as create:
            self.assertFalse(self.prepare()["can_return"])
        create.assert_not_called()
        self.assertEqual(json.loads(self.events()[-1]["payload_json"])["failure_epoch"], 1)

    def test_amended_baseline_is_returnable_only_if_run_branch_is_an_ancestor(self) -> None:
        run_branch = f"baton/runs/{self.run_id}"
        self.git("branch", run_branch)
        self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=self.base_sha)
        # The original milestone tip and its amended replacement both descend from the run branch.
        self.git("commit", "--allow-empty", "-m", "Milestone progress")
        baseline = self.git("rev-parse", "HEAD").strip()
        self.git("branch", "-f", self.branches["M1"], baseline)
        self.prepare_failed_takeover()
        amended = self.commit_in_takeover(amend=True)
        info = self.inspect()
        self.assertEqual(info["baseline_sha"], baseline)
        self.assertEqual(info["head_sha"], amended)
        self.assertEqual(info["ahead_commits"], 1)
        self.assertTrue(info["can_return"])

        self.git("branch", "-f", run_branch, baseline)
        invalid = self.inspect()
        self.assertFalse(invalid["valid_base"])
        self.assertFalse(invalid["can_return"])
        self.assertEqual(invalid["ahead_commits"], 0)

    def test_prepare_with_uncommitted_conn_sees_recorded_baseline(self) -> None:
        from vibebaton import review_repair as rr

        with self.store._connect() as conn:
            conn.execute(
                "UPDATE events SET payload_json = ? WHERE run_id = ? AND kind = 'run_created'",
                ('{"repair_contract":1}', self.run_id),
            )
        self.fail_run()
        # Advance the milestone branch 1 commit past base_sha and record a repair state at base_sha.
        node = rr.NodeKey(self.run_id, "milestone", "M1")
        candidate = rr.Candidate(
            node, 0, "C1", self.base_sha, self.base_sha,
            self.git("rev-parse", f"{self.base_sha}^{{tree}}").strip(),
        )
        request = rr.ReviewRequest("R1", candidate, "milestone", (), ())
        state = rr.NodeState(node, 0, 1, candidate, pending=rr.Pending("review", request))
        self.store.commit_repair(node, state, operation_id="init", expected_revision=None, request_id=None)
        self.git("commit", "--allow-empty", "-m", "ahead commit")
        head_sha = self.git("rev-parse", "HEAD").strip()
        self.git("branch", "-f", self.branches["M1"], head_sha)

        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            info = handoff.prepare_takeover_worktree(self.store, self.repo, self.cfg, self.run_id, _conn=conn)
            self.assertEqual(info["baseline_sha"], self.base_sha)
            self.assertEqual(info["head_sha"], head_sha)
            self.assertEqual(info["ahead_commits"], 1)
            conn.commit()

    def test_release_takeover_guards_missing_git_dir_and_missing_owner_marker(self) -> None:
        wt = self.prepare_failed_takeover()
        branch = self.branches["M1"]

        with patch.object(handoff, "_worktree_git_dir", return_value=None):
            with self.assertRaises(git_ops.GitError):
                handoff.release_takeover(self.repo, wt)
        # HEAD must still be attached to the milestone branch when git_dir resolution fails.
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).strip(), branch)

        git_dir = handoff._worktree_git_dir(wt)
        self.assertIsNotNone(git_dir)
        (git_dir / handoff._OWNER_MARKER).unlink()

        handoff.release_takeover(self.repo, wt)
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).strip(), "HEAD")
        self.assertTrue((git_dir / handoff._RELEASED_MARKER).exists())

    def test_dirty_checks_ignore_artifacts_and_protect_all_milestone_directories(self) -> None:
        wt = self.prepare_failed_takeover()
        for artifact_dir in (wt / "__pycache__", wt / "node_modules"):
            artifact_dir.mkdir()
            (artifact_dir / "artifact").write_bytes(b"build artifact")
        self.assertEqual(self.inspect()["dirty_files"], [])
        handoff.assert_takeover_worktrees_clean(self.store, self.repo, self.cfg, self.run_id)

        other_wt = self.takeover_path("M2")
        branch = self.branches["M2"]
        git_ops.create_worktree(self.repo, other_wt, branch, f"refs/heads/{branch}")
        (other_wt / "draft.txt").write_text("Uncommitted recovery", encoding="utf-8")
        worktrees = self.git("worktree", "list", "--porcelain", "-z")
        self.assertFalse(self.inspect()["dirty"])
        for operation in (handoff.assert_takeover_worktrees_clean, handoff.cleanup_takeover_worktrees):
            with self.subTest(operation=operation.__name__), self.assertRaises(handoff.HandoffConflictError) as error:
                operation(self.store, self.repo, self.cfg, self.run_id)
            self.assertEqual(error.exception.code, "WORKTREE_DIRTY")
            self.assertEqual(error.exception.details, {"dirty_files": ["draft.txt"]})
            self.assertTrue(wt.is_dir())
            self.assertTrue((other_wt / "draft.txt").is_file())
            self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), worktrees)

    def test_cleanup_preflights_locked_and_detached_worktrees_before_removing_any(self) -> None:
        wt = self.prepare_failed_takeover()
        other_wt = self.takeover_path("M2")
        branch = self.branches["M2"]
        git_ops.create_worktree(self.repo, other_wt, branch, branch)
        self.git("worktree", "lock", "--reason", "owner is editing", str(other_wt))
        worktrees = self.git("worktree", "list", "--porcelain", "-z")
        with self.assertRaisesRegex(git_ops.GitError, "is locked"):
            handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertTrue(wt.is_dir())
        self.assertTrue(other_wt.is_dir())
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), worktrees)

        self.git("worktree", "unlock", str(other_wt))
        self.git("checkout", "--detach", cwd=other_wt)
        worktrees = self.git("worktree", "list", "--porcelain", "-z")
        with self.assertRaises(handoff.HandoffConflictError) as error:
            handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertEqual(error.exception.code, "INVALID_HANDOFF_BASE")
        self.assertTrue(wt.is_dir())
        self.assertTrue(other_wt.is_dir())
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), worktrees)

    def test_cleanup_retains_milestone_ref_and_shared_dependencies(self) -> None:
        wt = self.prepare_failed_takeover()
        head = self.commit_in_takeover()
        self.assertEqual((wt / "web" / "node_modules").resolve(), self.shared_node_modules)
        with patch.object(git_ops, "remove_worktree", wraps=git_ops.remove_worktree) as remove:
            handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        remove.assert_called_once_with(
            self.repo, wt, branch_name=None, expected_branch=self.branches["M1"], allow_detached=False,
            discard_untracked_artifacts=True,
        )
        self.assertFalse(wt.exists())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{self.branches['M1']}").strip(), head)
        self.assertEqual((self.shared_node_modules / "keep.txt").read_text(encoding="utf-8"), "shared")

    def test_cleanup_prunes_a_deleted_directory_and_keeps_its_branch(self) -> None:
        wt = self.prepare_failed_takeover()
        head = self.commit_in_takeover()
        shutil.rmtree(wt)
        self.assertTrue(self.inspect()["can_return"])
        handoff.assert_takeover_worktrees_clean(self.store, self.repo, self.cfg, self.run_id)
        handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertNotIn("takeover-m1", self.git("worktree", "list", "--porcelain", "-z"))
        self.assertEqual(self.git("rev-parse", f"refs/heads/{self.branches['M1']}").strip(), head)

    def test_guarded_cleanup_refuses_detached_checkout_and_force_cleanup_removes_it(self) -> None:
        wt = self.prepare_failed_takeover()
        self.git("checkout", "--detach", cwd=wt)
        info = self.inspect()
        self.assertFalse(info["valid_base"])
        self.assertFalse(info["can_return"])
        for operation in (handoff.prepare_takeover_worktree, handoff.cleanup_takeover_worktrees):
            with self.subTest(operation=operation.__name__), self.assertRaises(handoff.HandoffConflictError) as error:
                operation(self.store, self.repo, self.cfg, self.run_id)
            self.assertEqual(error.exception.code, "INVALID_HANDOFF_BASE")
            self.assertTrue(wt.is_dir())
        with patch.object(git_ops, "remove_worktree", wraps=git_ops.remove_worktree) as remove:
            handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id, refuse_dirty=False)
        remove.assert_called_once_with(
            self.repo, wt, branch_name=None, expected_branch=None, allow_detached=True, discard_untracked_artifacts=False,
        )
        self.assertFalse(wt.exists())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{self.branches['M1']}").strip(), self.base_sha)

    def test_cleanup_maps_branch_mismatch_reported_by_git_remove(self) -> None:
        wt = self.prepare_failed_takeover()
        message = f"Worktree '{wt}' is not on expected branch '{self.branches['M1']}'"
        with patch.object(git_ops, "remove_worktree", side_effect=git_ops.GitError(message)):
            with self.assertRaises(handoff.HandoffConflictError) as error:
                handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id)
        self.assertEqual(error.exception.code, "INVALID_HANDOFF_BASE")
        self.assertTrue(wt.is_dir())


class RetryModelTests(HandoffRunCase):
    with_git = False

    def test_validate_retry_model_syntax_and_provider(self) -> None:
        for spec in (None, 42, " ", "model", ":model", "local:", "local:@high", "local:model@", "lo cal:model",
                     "local:model\tname", "p:" + "m" * 255):
            with self.subTest(spec=spec), self.assertRaises(diagnosis.DiagnosisError) as error:
                diagnosis.validate_retry_model(spec, self.cfg)
            self.assertEqual(error.exception.code, "invalid_retry_model")
        for spec, code in (("missing:model", "unknown_retry_provider"), ("remote:model", "http_provider_cannot_edit")):
            with self.subTest(spec=spec), self.assertRaises(diagnosis.DiagnosisError) as error:
                diagnosis.validate_retry_model(spec, self.cfg)
            self.assertEqual(error.exception.code, code)
        self.assertEqual(diagnosis.validate_retry_model("  local:model@high  ", self.cfg), "local:model@high")
        self.assertEqual(diagnosis.validate_retry_model("p:" + "m" * 254), "p:" + "m" * 254)
        self.assertEqual(
            diagnosis.validate_retry_model("remote:model", self.cfg, needs_worktree_edits=False), "remote:model",
        )

    def test_plan_retry_adds_only_a_none_default_and_allows_http_for_planning(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.FAILED)
        args = self.repo, self.events(), self.store.get_tasks(self.run_id), self.store.get_milestones(self.run_id)
        expected = {
            "note": "Keep retry note", "note_source": "human", "diagnosis_id": None, "idempotency_key": None,
            "failure_epoch": 0, "scope": None, "gate": None, "retry_model": None,
        }
        self.assertEqual(diagnosis.plan_retry(*args, note=" Keep retry note "), expected)
        self.assertEqual(
            diagnosis.plan_retry(*args, note=" Keep retry note ", retry_model=" remote:model ", cfg=self.cfg),
            {**expected, "retry_model": "remote:model"},
        )

    def test_plan_retry_rejects_http_for_a_failed_task_or_milestone(self) -> None:
        for status in (TaskStatus.PENDING, TaskStatus.FAILED):
            with self.subTest(milestone_status=status):
                task_status = TaskStatus.FAILED if status == TaskStatus.PENDING else TaskStatus.PASSED
                self.store.update_task(self.run_id, "M1-T1", status=task_status)
                self.store.update_milestone(self.run_id, "M1", status)
                args = self.repo, self.events(), self.store.get_tasks(self.run_id), self.store.get_milestones(self.run_id)
                with self.assertRaises(diagnosis.DiagnosisError) as error:
                    diagnosis.plan_retry(*args, retry_model="remote:model", cfg=self.cfg)
                self.assertEqual(error.exception.code, "http_provider_cannot_edit")
                self.assertEqual(
                    diagnosis.plan_retry(*args, retry_model="local:model", cfg=self.cfg)["retry_model"], "local:model",
                )

    def test_latest_retry_model_selects_only_its_target(self) -> None:
        model = "local:model@high"
        paths = ["recovery.txt"]
        self.record_retry(task_ids=["M1-T1"], milestone_ids=["M1"], note="Look here.", retry_model=model)
        events = self.events()
        overlay = diagnosis.task_overlay(events, "M1-T1", paths)
        self.assertEqual(overlay.allowed_paths, paths)
        self.assertIn("Look here.", overlay.retry_note)
        self.assertEqual(overlay.retry_model, model)
        self.assertIsNone(diagnosis.task_overlay(events, "M1-T2", paths).retry_model)
        self.assertIsNone(diagnosis.milestone_retry_model(events, "M1"))

        self.record_retry(task_ids=[], milestone_ids=["M1"], retry_model=model)
        events = self.events()
        self.assertIsNone(diagnosis.task_overlay(events, "M1-T1", paths).retry_model)
        self.assertEqual(diagnosis.milestone_retry_model(events, "M1"), model)
        self.assertIsNone(diagnosis.milestone_retry_model(events, "M2"))
        self.assertIsNone(diagnosis.planner_retry_model(events))

        self.record_retry(task_ids=[], milestone_ids=[], retry_model=model)
        self.assertEqual(diagnosis.planner_retry_model(self.events()), model)
        self.record_retry(task_ids=[], milestone_ids=[])
        self.assertIsNone(diagnosis.planner_retry_model(self.events()))
        self.record_retry(retry_model=model)
        self.assertIsNone(diagnosis.planner_retry_model(self.events()))

    def test_handoff_and_invalid_payloads_do_not_override_task_or_milestone_models(self) -> None:
        for metadata in ({"mode": "handoff", "retry_model": "local:ignored"}, {"retry_model": ""}, {"retry_model": 12}):
            with self.subTest(metadata=metadata):
                self.record_retry(task_ids=["M1-T1"], milestone_ids=["M1"], **metadata)
                self.assertIsNone(diagnosis.task_overlay(self.events(), "M1-T1", []).retry_model)
                self.record_retry(task_ids=[], milestone_ids=["M1"], **metadata)
                self.assertIsNone(diagnosis.milestone_retry_model(self.events(), "M1"))


class HandoffRetryDatabaseTests(HandoffRunCase):
    """Exercise the database contract independently of engine dispatch."""

    with_git = False
    base_sha = "b" * 40  # The two tests that prepare real commits replace this with their repository HEAD.

    def return_handoff(self, *, note: str | None = None, idempotency_key: str | None = None) -> RetriedTasks:
        return self.store.return_handoff_run(
            self.run_id, milestone_id="M1", branch_name=self.branches["M1"],
            baseline_sha=self.base_sha, handoff_sha="a" * 40, note=note, idempotency_key=idempotency_key,
        )

    def test_handoff_resolves_failed_tasks_and_records_the_manual_commit(self) -> None:
        self.init_git()
        self.fail_run("M2", failed_task_id="M2-T1")
        self.fail_run()
        self.store.update_task(self.run_id, "M1-T1", last_error="Failed gate")
        self.store.update_milestone(self.run_id, "M1", TaskStatus.FAILED, {"verdict": "reject"})
        self.store.update_milestone(self.run_id, "M2", TaskStatus.FAILED, {"verdict": "reject"})
        self.prepare()
        head = self.commit_in_takeover()
        original_tasks = {task["id"]: task for task in self.store.get_tasks(self.run_id)}
        event_count = len(self.events())

        result = self.store.return_handoff_run(
            self.run_id, milestone_id="M1", branch_name=self.branches["M1"],
            baseline_sha=self.base_sha, handoff_sha=head, note="  Fixed the gate.  ", idempotency_key="return:m1",
        )

        self.assertEqual(result, ["M1-T1"])
        self.assertFalse(result.replayed)
        self.assertEqual(result.applied, {"handoff_sha": head, "note": "Fixed the gate."})
        tasks = {task["id"]: task for task in self.store.get_tasks(self.run_id)}
        self.assertEqual(tasks["M1-T1"]["status"], TaskStatus.PASSED.value)
        self.assertIsNone(tasks["M1-T1"]["last_error"])
        self.assertEqual(tasks["M1-T2"]["status"], TaskStatus.PENDING.value)
        self.assertEqual(tasks["M1-T2"], original_tasks["M1-T2"])
        self.assertEqual(tasks["M2-T1"], original_tasks["M2-T1"])
        first, second = self.store.get_milestones(self.run_id)
        self.assertEqual(first["status"], TaskStatus.PENDING.value)
        self.assertIsNone(first["review_json"])
        self.assertEqual(second["status"], TaskStatus.PENDING.value)
        self.assertEqual(json.loads(second["review_json"]), {"verdict": "reject"})
        run = self.store.get_run(self.run_id)
        self.assertEqual(run["status"], RunStatus.PAUSED.value)
        self.assertIsNone(run["finished_at"])

        returned, retried = self.events()[event_count:]
        receipt = {"branch_name": self.branches["M1"], "baseline_sha": self.base_sha, "handoff_sha": head}
        self.assertEqual(returned["kind"], "manual_handoff_returned")
        self.assertEqual(returned["actor"], "human")
        self.assertEqual(returned["milestone_id"], "M1")
        self.assertEqual(returned["message"], f"Handed back manual commit {head[:7]} on {self.branches['M1']}")
        self.assertEqual(json.loads(returned["payload_json"]), {
            **receipt, "milestone_id": "M1", "resolved_task_ids": ["M1-T1"], "note": "Fixed the gate.",
        })
        self.assertEqual(retried["kind"], "failure_retried")
        self.assertEqual(retried["actor"], "human")
        self.assertEqual(retried["message"], f"Resumed M1 after manual handoff ({head[:7]})")
        self.assertEqual(json.loads(retried["payload_json"]), {
            **receipt, "task_ids": ["M1-T1"], "milestone_ids": ["M1"], "source": "human", "mode": "handoff",
            "note": "Fixed the gate.", "note_source": "human", "diagnosis_id": None,
            "idempotency_key": "return:m1", "applied": result.applied,
        })

    def test_milestone_only_handoff_normalizes_a_blank_note(self) -> None:
        self.fail_run(failed_task_id=None)
        result = self.return_handoff(note=" \t")
        self.assertEqual(result, [])
        self.assertEqual(result.applied, {"handoff_sha": "a" * 40, "note": None})
        returned, retried = self.events()[-2:]
        self.assertNotIn("note", json.loads(returned["payload_json"]))
        payload = json.loads(retried["payload_json"])
        self.assertEqual(payload["task_ids"], [])
        self.assertIsNone(payload["note"])
        self.assertIsNone(payload["note_source"])

    def test_handoff_replays_the_original_result_without_writing(self) -> None:
        self.fail_run()
        original = self.return_handoff(note="Original note", idempotency_key="return:m1")
        events = self.events()
        run = self.store.get_run(self.run_id)
        tasks = self.store.get_tasks(self.run_id)
        milestones = self.store.get_milestones(self.run_id)

        replay = self.return_handoff(note="Different note", idempotency_key="return:m1")

        self.assertTrue(replay.replayed)
        self.assertEqual(replay, original)
        self.assertEqual(replay.applied, original.applied)
        self.assertEqual(self.events(), events)
        self.assertEqual(self.store.get_run(self.run_id), run)
        self.assertEqual(self.store.get_tasks(self.run_id), tasks)
        self.assertEqual(self.store.get_milestones(self.run_id), milestones)

    def test_handoff_rejects_an_idempotency_key_used_for_an_ordinary_retry(self) -> None:
        self.fail_run()
        self.store.retry_failed_run(self.run_id, idempotency_key="used-key")
        events = self.events()
        with self.assertRaises(diagnosis.DiagnosisError) as error:
            self.return_handoff(idempotency_key="used-key")
        self.assertEqual(error.exception.code, "idempotency_key_conflict")
        self.assertEqual(str(error.exception), "idempotency_key was already used for a non-handoff retry.")
        self.assertEqual(self.events(), events)

    def test_ordinary_retry_rejects_an_idempotency_key_used_for_handoff(self) -> None:
        self.init_git()
        self.prepare_failed_takeover()
        head = self.commit_in_takeover()
        self.store.return_handoff_run(
            self.run_id, milestone_id="M1", branch_name=self.branches["M1"],
            baseline_sha=self.base_sha, handoff_sha=head, idempotency_key="same-key",
        )
        events = self.events()
        with self.assertRaises(diagnosis.DiagnosisError) as error:
            self.store.retry_failed_run(self.run_id, idempotency_key="same-key")
        self.assertEqual(error.exception.code, "idempotency_key_conflict")
        self.assertEqual(self.events(), events)

    def test_handoff_validates_note_and_key_before_replay(self) -> None:
        self.fail_run()
        self.return_handoff(idempotency_key="return:m1")
        events = self.events()
        for options, code in (
            ({"idempotency_key": "invalid key"}, "invalid_idempotency_key"),
            ({"idempotency_key": "return:m1", "note": " " * (diagnosis.MAX_NOTE_CHARS + 1)}, "invalid_note"),
        ):
            with self.subTest(code=code), self.assertRaises(diagnosis.DiagnosisError) as error:
                self.return_handoff(**options)
            self.assertEqual(error.exception.code, code)
        self.assertEqual(self.events(), events)

    def test_handoff_requires_a_failed_run(self) -> None:
        events = self.events()
        with self.assertRaisesRegex(ValueError, "not FAILED"):
            self.return_handoff()
        self.assertEqual(self.events(), events)

    def test_handoff_rejects_an_unknown_milestone(self) -> None:
        self.fail_run()
        events = self.events()
        with self.assertRaisesRegex(ValueError, "no milestone"):
            self.store.return_handoff_run(
                self.run_id, milestone_id="M99", branch_name=self.branches["M1"],
                baseline_sha=self.base_sha, handoff_sha="a" * 40,
            )
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.FAILED.value)
        self.assertEqual(self.events(), events)

    def test_handoff_rolls_back_state_and_the_first_event_if_the_second_event_fails(self) -> None:
        self.fail_run()
        self.store.update_milestone(self.run_id, "M1", TaskStatus.FAILED, {"verdict": "reject"})
        events = self.events()
        run = self.store.get_run(self.run_id)
        tasks = self.store.get_tasks(self.run_id)
        milestones = self.store.get_milestones(self.run_id)
        with self.store._connect() as conn:
            conn.execute(
                "CREATE TRIGGER reject_retry_event BEFORE INSERT ON events "
                "WHEN NEW.kind = 'failure_retried' BEGIN SELECT RAISE(ABORT, 'retry event rejected'); END"
            )

        with self.assertRaisesRegex(sqlite3.IntegrityError, "retry event rejected"):
            self.return_handoff()

        self.assertEqual(self.events(), events)
        self.assertEqual(self.store.get_run(self.run_id), run)
        self.assertEqual(self.store.get_tasks(self.run_id), tasks)
        self.assertEqual(self.store.get_milestones(self.run_id), milestones)

    def test_handoff_rejects_an_open_decision(self) -> None:
        self.store.open_decision(self.run_id, "general", None, None, None)
        self.fail_run()
        events = self.events()
        with self.assertRaisesRegex(ActiveRunError, "open human decisions"):
            self.return_handoff()
        self.assertEqual(self.events(), events)

    def test_handoff_rejects_a_stop_request(self) -> None:
        self.fail_run()
        self.store.request_run_stop(self.run_id)
        with self.assertRaisesRegex(ActiveRunError, "stopping"):
            self.return_handoff()

    def test_handoff_rejects_a_live_executor(self) -> None:
        token = self.store.claim_run_execution(self.run_id)
        self.addCleanup(self.store.release_run_execution, self.run_id, token)
        self.fail_run()
        with self.assertRaisesRegex(ActiveRunError, "executor"):
            self.return_handoff()

    def test_handoff_rejects_a_conflicting_run_in_the_same_repository(self) -> None:
        self.fail_run()
        other = self.store.create_run(self.repo, self.rfc)
        self.store.set_run_lineage(other, parent_run_id=None, base_ref="main", start_sha=self.base_sha)
        with self.assertRaisesRegex(ActiveRunError, f"active run {other}"):
            self.return_handoff()

    def test_plain_retry_keeps_the_original_event_bytes_with_or_without_config(self) -> None:
        for config in (None, self.cfg):
            with self.subTest(config=config is not None):
                self.fail_run()
                result = self.store.retry_failed_run(self.run_id, cfg=config)
                self.assertEqual(result, ["M1-T1"])
                self.assertIsNone(result.applied)
                event = self.events()[-1]
                self.assertEqual(event["kind"], "failure_retried")
                self.assertEqual(
                    event["payload_json"].encode("utf-8"), b'{"task_ids": ["M1-T1"], "milestone_ids": ["M1"]}',
                )

    def test_extended_retry_adds_model_keys_only_when_a_model_is_selected(self) -> None:
        self.fail_run()
        without_model = self.store.retry_failed_run(self.run_id, note="Keep this note")
        self.assertNotIn("retry_model", without_model.applied)
        self.assertNotIn("retry_model", json.loads(self.events()[-1]["payload_json"]))

        self.fail_run()
        result = self.store.retry_failed_run(self.run_id, retry_model="  local:model@high  ", cfg=self.cfg)
        self.assertEqual(result, ["M1-T1"])
        self.assertEqual(result.applied, {
            "scope_extension_event_id": None, "gate_timeout_event_id": None, "note": None,
            "retry_model": "local:model@high",
        })
        payload = json.loads(self.events()[-1]["payload_json"])
        self.assertEqual(payload["retry_model"], "local:model@high")
        self.assertEqual(payload["applied"], result.applied)

    def test_model_retry_validates_against_config_before_changing_state(self) -> None:
        self.fail_run()
        events = self.events()
        with self.assertRaises(diagnosis.DiagnosisError) as error:
            self.store.retry_failed_run(self.run_id, retry_model="remote:model", cfg=self.cfg)
        self.assertEqual(error.exception.code, "http_provider_cannot_edit")
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.FAILED.value)
        self.assertEqual(self.events(), events)


class ProviderCall(NamedTuple):
    role: str
    target: str
    task_id: str
    milestone_id: str
    prompt: str


class HandoffRetryEngineTests(HandoffRunCase, unittest.IsolatedAsyncioTestCase):
    """Run the scheduler and its Git and SQLite operations with scripted providers."""

    model_overrides = {"critical_executor": "local:critical-lineup", "tactical_planner": "local:planner-lineup"}

    def setUp(self) -> None:
        super().setUp()
        self.config_path = self.repo / "baton.json"
        self.configure_engine()
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        self.calls: list[ProviderCall] = []
        self.replies: dict[tuple[str, str], CLIResult] = {}
        self.cli = self.enterContext(patch("vibebaton.engine.run_provider_cli", side_effect=self.call_provider))
        for milestone in self.plan.milestones:
            for task in milestone.tasks:
                task.reviewer_role = None
        self.plan.milestones[0].gate_commands = [
            "python -c \"from pathlib import Path; assert Path('RFC.md').is_file()\"",
        ]

    def configure_engine(self, *, max_review_rejects: int = 0, auto_apply: bool = False) -> None:
        roles = ("tactical_planner", "bulk_worker", "critical_executor", "milestone_reviewer")
        self.config_path.write_text(json.dumps({
            "daemon": {"worktree_root": self.cfg.daemon.worktree_root, "prevent_sleep_windows": False},
            "notifications": {"enabled": False},
            "diagnosis": {"auto_on_failure": auto_apply, "auto_apply": auto_apply},
            "pricing": {"auto_sync": False},
            "policies": {"max_review_rejects": max_review_rejects},
            "providers": {name: {} for name in ("local", "scene", "selected")},
            "roles": {role: {"provider": "local", "model": f"{role}-default"} for role in roles},
        }), encoding="utf-8")

    def use_plan(self) -> None:
        plan_path = self.repo / "plan.json"
        plan_path.write_text(json.dumps(self.plan.to_dict()), encoding="utf-8")
        self.store.update_run_status(self.run_id, RunStatus.PENDING, plan_path=str(plan_path))

    @staticmethod
    def verdict(value: str) -> CLIResult:
        return CLIResult("ok", 0, json.dumps({"verdict": value, "summary": f"Fixture {value}"}), "", 0, [])

    @staticmethod
    def provider_error() -> CLIResult:
        return CLIResult("error", 1, "", "Fixture provider failed", 0, [])

    async def call_provider(
        self, provider: ProviderConfig, *, model: str, prompt: str, extra_env: dict[str, str], **kwargs: Any,
    ) -> CLIResult:
        role = extra_env["VIBEBATON_ROLE"]
        task_id, milestone_id = extra_env["VIBEBATON_TASK_ID"], extra_env["VIBEBATON_MILESTONE_ID"]
        self.calls.append(ProviderCall(role, f"{provider.name}:{model}", task_id, milestone_id, prompt))
        if result := self.replies.get((role, task_id or milestone_id)):
            return result
        if role == "milestone_reviewer":
            return self.verdict("PASS")
        return CLIResult("ok", 0, "", "", 0, [])

    async def execute(self, expected: RunStatus) -> None:
        result = await self.engine.execute_run(self.run_id)
        self.assertEqual(result, expected, self.store.get_run(self.run_id)["summary"])

    async def resume(self) -> None:
        self.store.resume_run(self.run_id)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

    def stage_milestone_review_failure(self) -> None:
        self.use_plan()
        for task in self.plan.milestones[0].tasks:
            self.store.update_task(self.run_id, task.id, status=TaskStatus.PASSED)
        self.replies["milestone_reviewer", "M1"] = self.verdict("MINOR_FIX")

    def return_manual_commit(self, note: str | None = None) -> str:
        head = self.commit_in_takeover()
        self.store.return_handoff_run(
            self.run_id, milestone_id="M1", branch_name=self.branches["M1"],
            baseline_sha=self.inspect()["baseline_sha"], handoff_sha=head, note=note,
        )
        return head

    async def test_milestone_handoff_prepares_after_failure_and_resumes_gate_and_review(self) -> None:
        self.stage_milestone_review_failure()
        failure_statuses: list[str] = []
        prepare = handoff.prepare_takeover_worktree

        def observe_preparation(*args: Any, **kwargs: Any) -> dict[str, Any]:
            failure_statuses.append(self.store.get_run(self.run_id)["status"])
            return prepare(*args, **kwargs)

        with patch.object(handoff, "prepare_takeover_worktree", side_effect=observe_preparation):
            await self.execute(RunStatus.FAILED)
        self.assertEqual(failure_statuses, [RunStatus.FAILED.value])
        self.assertTrue(self.takeover_path().is_dir())
        events = self.events()
        [prepared] = [e for e in events if e["kind"] == "handoff_worktree_prepared"]
        [attention] = [e for e in events if e["kind"] == "human_attention_required"]
        self.assertEqual((prepared["actor"], prepared["milestone_id"]), ("engine", "M1"))
        self.assertLess(prepared["id"], attention["id"])
        first_prompt = self.calls[-1].prompt

        head = self.return_manual_commit()
        self.calls.clear()
        del self.replies["milestone_reviewer", "M1"]
        await self.resume()

        self.assertEqual([(call.role, call.milestone_id) for call in self.calls], [
            ("milestone_reviewer", "M1"), ("bulk_worker", "M2"), ("milestone_reviewer", "M2"),
        ])
        # Gate timing and the candidate's Git diff change between these reviews.
        first_criteria = first_prompt.split("## Git Diff", 1)[0]
        resumed_criteria = self.calls[0].prompt.split("## Git Diff", 1)[0]
        gate_timing = r"(?<= -> PASS )\(\d+\.\d+s\)"
        self.assertEqual(re.sub(gate_timing, "", resumed_criteria), re.sub(gate_timing, "", first_criteria))
        self.assertIn("+Manual repair", self.calls[0].prompt)
        resumed = [e for e in self.events() if e["id"] > attention["id"]]
        gate = next(e for e in resumed if e["kind"] == "gate_receipt" and e["milestone_id"] == "M1")
        review = next(e for e in resumed if e["kind"] == "role_invoked" and e["milestone_id"] == "M1")
        self.assertTrue(json.loads(gate["payload_json"])["passed"])
        self.assertLess(gate["id"], review["id"])
        self.assertFalse(self.takeover_path().exists())
        self.assertEqual(self.git("rev-parse", self.branches["M1"]).strip(), head)
        self.assertEqual(self.git("show", f"{self.cfg.daemon.dev_branch}:recovery.txt"), "Manual repair\n")

    async def test_deadlock_prepares_takeover_before_its_single_failure_notification(self) -> None:
        # Exercise a stored cycle, not a plan file that diverges from the registered tasks.
        first = self.plan.milestones[0].tasks[0]
        first.depends_on = ["M1-T2"]
        self.store.update_task(self.run_id, first.id, spec_json=json.dumps(first.to_dict()))
        self.use_plan()
        with patch.object(PlanDAG, "validate_graph", return_value=None):
            await self.execute(RunStatus.FAILED)

        kinds = [e["kind"] for e in self.events()]
        self.assertTrue(self.takeover_path().is_dir())
        self.assertEqual(kinds.count("human_attention_required"), 1)
        self.assertLess(kinds.index("dag_deadlock"), kinds.index("handoff_worktree_prepared"))
        self.assertLess(kinds.index("handoff_worktree_prepared"), kinds.index("human_attention_required"))

    async def test_prepare_error_keeps_failure_and_diagnosis(self) -> None:
        self.stage_milestone_review_failure()
        conflict = handoff.HandoffConflictError("HANDOFF_UNAVAILABLE", "Fixture could not prepare takeover")
        with (
            patch.object(handoff, "prepare_takeover_worktree", side_effect=conflict),
            patch.object(diagnosis, "auto_diagnose_failed_run", return_value=None) as diagnose,
        ):
            await self.execute(RunStatus.FAILED)
        diagnose.assert_awaited_once()
        events = self.events()
        [warning] = [e for e in events if e["kind"] == "worktree_cleanup_warning"]
        self.assertIn(str(conflict), warning["message"])
        self.assertIn("review rejected", self.store.get_run(self.run_id)["summary"])
        self.assertNotIn("run_exception", [e["kind"] for e in events])

    async def skipped_auto_apply(self, diagnose: Any) -> dict[str, Any]:
        with patch.object(diagnosis, "auto_diagnose_failed_run", side_effect=diagnose):
            await self.execute(RunStatus.FAILED)
        events = self.events()
        self.assertNotIn("failure_retried", [event["kind"] for event in events])
        [skip] = [event for event in events if event["kind"] == diagnosis.AUTO_APPLY_SKIPPED]
        return json.loads(skip["payload_json"])

    async def test_auto_apply_skips_retry_when_user_saves_a_draft_during_diagnosis(self) -> None:
        self.configure_engine(auto_apply=True)
        self.stage_milestone_review_failure()
        draft = self.takeover_path() / "work-in-progress.txt"
        draft_text = "Manual changes saved during diagnosis"

        async def diagnose(*args: Any, **kwargs: Any) -> dict[str, Any]:
            self.assertTrue(draft.parent.is_dir())
            draft.write_text(draft_text, encoding="utf-8")
            self.assertEqual(self.inspect()["dirty_files"], [draft.name])
            del self.replies["milestone_reviewer", "M1"]
            receipt = {"diagnosis_id": "diagnosis-fixture", "failure_epoch": 0}
            self.store.log_event(self.run_id, diagnosis.STARTED, payload=receipt)
            self.store.log_event(self.run_id, diagnosis.COMPLETED, payload=receipt)
            return {
                **receipt, "category": "transient",
                "recommended_action": {"kind": "retry"},
            }

        payload = await self.skipped_auto_apply(diagnose)
        self.assertEqual(payload["reason"], "takeover_worktree_dirty")
        self.assertEqual(payload["diagnosis_id"], "diagnosis-fixture")
        self.assertEqual(draft.read_text(encoding="utf-8"), draft_text)
        self.assertTrue(self.inspect()["dirty"])

    async def test_engine_rechecks_takeover_when_resuming_after_retry_is_recorded(self) -> None:
        self.use_plan()
        wt = self.prepare_failed_takeover()
        self.store.retry_failed_run(self.run_id)
        draft = wt / "late-draft.txt"
        draft.write_text("Saved after the retry transaction", encoding="utf-8")
        worktrees = self.git("worktree", "list", "--porcelain", "-z")

        self.assertEqual(await self.engine.resume_run(self.run_id), RunStatus.FAILED)
        self.assertEqual(draft.read_text(encoding="utf-8"), "Saved after the retry transaction")
        self.assertEqual(self.git("worktree", "list", "--porcelain", "-z"), worktrees)
        self.assertEqual(self.calls, [])

    async def test_locked_takeover_skips_auto_apply_and_keeps_failure(self) -> None:
        self.configure_engine(auto_apply=True)
        self.stage_milestone_review_failure()
        wt = self.takeover_path()

        async def diagnose(*args: Any, **kwargs: Any) -> dict[str, Any]:
            self.git("worktree", "lock", str(wt))
            receipt = {"diagnosis_id": "locked-fixture", "failure_epoch": 0}
            self.store.log_event(self.run_id, diagnosis.STARTED, payload=receipt)
            self.store.log_event(self.run_id, diagnosis.COMPLETED, payload=receipt)
            return {**receipt, "category": "transient", "recommended_action": {"kind": "retry"}}

        payload = await self.skipped_auto_apply(diagnose)
        self.assertEqual(payload["reason"], "takeover_worktree_unavailable")
        self.assertEqual(self.store.get_milestones(self.run_id)[0]["status"], TaskStatus.FAILED.value)
        self.assertTrue(self.inspect()["worktree_exists"])

    async def resume_observing_dependent(self) -> list[str]:
        dependent_heads: list[str] = []

        async def observe_dependent(provider: ProviderConfig, *, workdir: Path, **kwargs: Any) -> CLIResult:
            if kwargs["extra_env"]["VIBEBATON_TASK_ID"] == "M1-T2":
                dependent_heads.append(self.git("rev-parse", "HEAD", cwd=workdir).strip())
            return await self.call_provider(provider, workdir=workdir, **kwargs)

        self.cli.side_effect = observe_dependent
        await self.resume()
        return dependent_heads

    async def test_interrupted_retry_can_be_handed_back_after_the_draft_is_committed(self) -> None:
        self.use_plan()
        wt = self.prepare_failed_takeover()
        key = "interrupted-retry"
        self.store.retry_failed_run(self.run_id, idempotency_key=key)
        (wt / "draft.txt").write_text("Saved after retry was recorded", encoding="utf-8")
        self.assertEqual(await self.engine.resume_run(self.run_id), RunStatus.FAILED)
        info = self.inspect()
        self.assertEqual(info["baseline_sha"], self.base_sha)
        self.assertEqual(info["failed_task_ids"], ["M1-T1"])
        self.assertEqual(info["pending_task_ids"], ["M1-T2"])
        self.assertEqual(info["dirty_files"], ["draft.txt"])
        self.assertIsNone(diagnosis.find_retry_replay(self.events(), key))
        self.git("add", "draft.txt", cwd=wt)
        self.git("commit", "-m", "Commit the late draft", cwd=wt)
        self.assertTrue(self.inspect()["can_return"])

        head = self.return_manual_commit()
        dependent_heads = await self.resume_observing_dependent()
        self.assertEqual(dependent_heads, [head])
        self.assertEqual(self.store.get_task(self.run_id, "M1-T1")["status"], TaskStatus.PASSED.value)
        self.assertEqual([call.task_id for call in self.calls if call.task_id], ["M1-T2", "M2-T1"])

    async def test_concurrent_stop_prevents_failure_preparation_and_attention(self) -> None:
        self.stage_milestone_review_failure()
        update_status = self.store.update_run_status

        def stop_before_failure(run_id: str, status: RunStatus, **kwargs: Any) -> None:
            if status == RunStatus.FAILED:
                self.store.request_run_stop(run_id)
            update_status(run_id, status, **kwargs)

        with (
            patch.object(self.store, "update_run_status", side_effect=stop_before_failure),
            patch.object(handoff, "prepare_takeover_worktree") as prepare,
            patch.object(diagnosis, "auto_diagnose_failed_run") as diagnose,
        ):
            await self.execute(RunStatus.PAUSED)
        prepare.assert_not_called()
        diagnose.assert_not_awaited()
        self.assertNotIn("human_attention_required", [e["kind"] for e in self.events()])

    async def test_task_handoff_runs_pending_dependent_task_on_manual_commit_and_forwards_note(self) -> None:
        self.use_plan()
        for role in ("bulk_worker", "critical_executor"):
            self.replies[role, "M1-T1"] = self.provider_error()
        await self.execute(RunStatus.FAILED)
        self.assertEqual(self.store.get_task(self.run_id, "M1-T2")["status"], TaskStatus.PENDING.value)
        note = "The manual commit implements the missing prerequisite."
        manual_head = self.return_manual_commit(note)
        self.calls.clear()
        dependent_heads = await self.resume_observing_dependent()

        self.assertEqual(dependent_heads, [manual_head])
        self.assertEqual([(call.role, call.task_id, call.milestone_id) for call in self.calls], [
            ("bulk_worker", "M1-T2", "M1"), ("milestone_reviewer", "", "M1"),
            ("bulk_worker", "M2-T1", "M2"), ("milestone_reviewer", "", "M2"),
        ])
        self.assertIn(f"Project owner handoff note:\n{note}", self.calls[1].prompt)
        self.assertNotIn(note, self.calls[3].prompt)

    def return_with_open_deferral(self) -> tuple[str, str]:
        self.plan.milestones[0].gate_commands = [
            "python -c \"from pathlib import Path; assert Path('recovery.txt').read_text().strip() == 'Manual repair'\"",
        ]
        self.use_plan()
        self.fail_run(failed_task_id="M1-T2")
        deferral_id = "M1-T1:1"
        self.store.complete_task(
            self.run_id, "M1", "M1-T1", actor="local:reviewer", message="Task passed with deferred scope",
            duration_sec=0, self_heals=0, rejects=0, escalated=False, summary="",
            scope_deferral={
                "deferral_id": deferral_id, "task_id": "M1-T1", "criterion_ref": "1",
                "missing_behavior": "Provide the recovery file.", "suggested_paths": ["recovery.txt"],
                "verification_hint": "Verify recovery.txt contains the manual repair.",
            },
        )
        self.prepare()
        return self.return_manual_commit(), deferral_id

    async def test_handoff_gates_manual_commit_before_reviewing_open_deferrals(self) -> None:
        head, deferral_id = self.return_with_open_deferral()
        self.replies["milestone_reviewer", "M1"] = CLIResult("ok", 0, json.dumps({
            "verdict": "PASS", "summary": "The manual repair resolves the deferred criterion.",
            "resolved_deferral_ids": [deferral_id],
        }), "", 0, [])

        await self.resume()

        [review] = [call for call in self.calls if call.milestone_id == "M1"]
        self.assertEqual(review.role, "milestone_reviewer")
        self.assertIn(deferral_id, review.prompt)
        self.assertIn("resolved_deferral_ids", review.prompt)
        self.assertIn("+Manual repair", review.prompt)
        events = [event for event in self.events() if event["milestone_id"] == "M1"]
        [gate] = [event for event in events if event["kind"] == "gate_receipt"]
        [review_started] = [event for event in events if event["kind"] == "role_invoked"]
        [closed] = [event for event in events if event["kind"] == "scope_deferred_resolved"]
        self.assertLess(gate["id"], review_started["id"])
        self.assertLess(review_started["id"], closed["id"])
        self.assertTrue(json.loads(gate["payload_json"])["passed"])
        self.assertEqual(json.loads(closed["payload_json"]), {
            "deferral_ids": [deferral_id], "milestone_commit_sha": head,
        })
        self.assertEqual(self.store.open_scope_deferrals(self.run_id, "M1"), [])

    async def test_handoff_review_rejects_an_unconfirmed_deferral_before_repair(self) -> None:
        self.configure_engine(max_review_rejects=1)
        _, deferral_id = self.return_with_open_deferral()
        # A bare PASS omits acknowledgment and triggers one normal remediation round.
        self.replies["critical_executor", "M1"] = self.provider_error()
        self.store.resume_run(self.run_id)
        await self.execute(RunStatus.FAILED)
        self.assertEqual(
            [call.role for call in self.calls if call.milestone_id == "M1"],
            ["milestone_reviewer", "critical_executor"],
        )
        events = [event["kind"] for event in self.events() if event["milestone_id"] == "M1"]
        self.assertLess(events.index("gate_receipt"), events.index("milestone_rejected"))
        self.assertLess(events.index("milestone_rejected"), events.index("milestone_fix_round"))
        self.assertNotIn("scope_deferred_fix_started", events)
        self.assertNotIn("scope_deferred_resolved", events)
        [deferral] = self.store.open_scope_deferrals(self.run_id, "M1")
        self.assertEqual(deferral["deferral_id"], deferral_id)

    async def test_retry_model_replaces_scene_pin_and_lineup_only_for_failed_task(self) -> None:
        failed = self.plan.milestones[0].tasks[0]
        failed.pinned, failed.assigned_model = True, "local:pinned"
        for milestone in self.plan.milestones:
            for task in milestone.tasks:
                task.tier, task.assignee_role, task.domain = TaskTier.CRITICAL, "critical_executor", "backend"
        self.use_plan()
        self.store.log_event(self.run_id, "guided_launch_selection", payload={
            "scenes": {"version": 1, "table": {"backend_core": {"execute": ["scene:normal"]}}},
        })
        self.fail_run()
        model = "selected:one-retry@high"
        self.store.retry_failed_run(self.run_id, retry_model=model, cfg=self.engine.cfg)
        await self.resume()
        self.assertEqual([(c.task_id, c.target) for c in self.calls if c.task_id], [
            ("M1-T1", model), ("M1-T2", "scene:normal"), ("M2-T1", "scene:normal"),
        ])
        [allocation] = [e for e in self.events() if e["kind"] == "task_allocated" and e["task_id"] == "M1-T1"]
        self.assertEqual(json.loads(allocation["payload_json"])["reason"], f"Retry model selected after failure: {model}.")

    async def test_milestone_fix_uses_selected_model(self) -> None:
        self.configure_engine(max_review_rejects=1)
        self.stage_milestone_review_failure()
        self.replies["critical_executor", "M1"] = self.provider_error()
        await self.execute(RunStatus.FAILED)
        self.calls.clear()
        del self.replies["critical_executor", "M1"]
        del self.replies["milestone_reviewer", "M1"]
        model = "selected:fix-model"
        self.store.retry_failed_run(self.run_id, retry_model=model, cfg=self.engine.cfg)
        await self.resume()
        self.assertEqual([(c.task_id, c.milestone_id, c.target) for c in self.calls if c.role == "critical_executor"], [
            ("", "M1", model),
        ])

    def retry_task_for_escalation(self) -> str:
        self.use_plan()
        self.fail_run()
        self.replies["bulk_worker", "M1-T1"] = self.provider_error()
        model = "selected:task-retry"
        self.store.retry_failed_run(self.run_id, retry_model=model, cfg=self.engine.cfg)
        return model

    async def test_retry_model_yields_to_new_task_escalation(self) -> None:
        model = self.retry_task_for_escalation()
        await self.resume()
        self.assertEqual([(c.role, c.target) for c in self.calls if c.task_id == "M1-T1"], [
            ("bulk_worker", model), ("critical_executor", self.model_overrides["critical_executor"]),
        ])

    async def test_retry_later_milestone_with_passed_branch_checked_out_elsewhere(self) -> None:
        self.use_plan()
        self.replies["bulk_worker", "M2-T1"] = self.provider_error()
        self.replies["critical_executor", "M2-T1"] = self.provider_error()
        await self.execute(RunStatus.FAILED)
        self.assertEqual(self.inspect()["milestone_id"], "M2")
        self.assertFalse(self.takeover_path("M1").exists())

        ordinary_checkout = self.repo / "ordinary-m1"
        self.git("worktree", "add", str(ordinary_checkout), self.branches["M1"])
        draft = ordinary_checkout / "draft.txt"
        draft.write_text("Keep M1's draft", encoding="utf-8")
        head = self.git("rev-parse", "HEAD", cwd=ordinary_checkout)
        self.calls.clear()
        del self.replies["bulk_worker", "M2-T1"]
        del self.replies["critical_executor", "M2-T1"]
        model = "selected:retry-m2"
        self.store.retry_failed_run(
            self.run_id, retry_model=model, cfg=self.engine.cfg,
            before_retry=lambda: handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id),
        )
        await self.resume()

        self.assertEqual([(c.task_id, c.target) for c in self.calls if c.task_id], [("M2-T1", model)])
        self.assertFalse(self.takeover_path("M2").exists())
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=ordinary_checkout), head)
        self.assertEqual(draft.read_text(encoding="utf-8"), "Keep M1's draft")

    async def pause_before_dispatch(self, task_id: str, model: str, *, after_role_escalation: bool) -> None:
        invoke = self.engine._invoke_role

        async def pause_if_escalating(**kwargs: Any) -> Any:
            if kwargs.get("task_id") == task_id:
                role = kwargs["role_name"]
                if after_role_escalation:
                    should_pause = role == "critical_executor"
                else:
                    should_pause = kwargs["model_overrides"].get(role) != model
                if should_pause:
                    self.store.pause_run(self.run_id)
                    raise RunLimitPause()
            return await invoke(**kwargs)

        self.store.resume_run(self.run_id)
        with patch.object(self.engine, "_invoke_role", side_effect=pause_if_escalating):
            await self.execute(RunStatus.PAUSED)

    async def pause_model_retry_after_gate_failure(self, *, after_role_escalation: bool) -> str:
        spec = self.plan.milestones[0].tasks[0]
        spec.max_self_heal = 0
        spec.verify_cmd = "python -c \"from pathlib import Path; assert Path('verified.txt').is_file()\""
        self.use_plan()
        self.fail_run()
        model = "selected:retry"
        self.store.retry_failed_run(self.run_id, retry_model=model, cfg=self.engine.cfg)
        await self.pause_before_dispatch(spec.id, model, after_role_escalation=after_role_escalation)
        [step_up] = [e for e in self.events() if e["kind"] == "task_step_up" and e["task_id"] == spec.id]
        target = json.loads(step_up["payload_json"])["to"]
        self.assertEqual(target, "local:critical_executor-default")

        async def complete_gate(**kwargs: Any) -> Any:
            if kwargs.get("task_id") == spec.id:
                (kwargs["workdir"] / "verified.txt").touch()
            return await resumed_invoke(**kwargs)

        self.calls.clear()
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        resumed_invoke = self.engine._invoke_role
        with patch.object(self.engine, "_invoke_role", side_effect=complete_gate):
            await self.resume()
        return target

    async def test_retry_model_resumes_the_recorded_step_up_before_dispatch(self) -> None:
        target = await self.pause_model_retry_after_gate_failure(after_role_escalation=False)
        self.assertEqual([(c.role, c.target) for c in self.calls if c.task_id == "M1-T1"], [
            ("bulk_worker", target),
        ])

    async def test_retry_model_resumes_the_role_escalation_after_step_up(self) -> None:
        await self.pause_model_retry_after_gate_failure(after_role_escalation=True)
        self.assertEqual([(c.role, c.target) for c in self.calls if c.task_id == "M1-T1"], [
            ("critical_executor", self.model_overrides["critical_executor"]),
        ])

    async def test_planner_retry_uses_selected_model(self) -> None:
        self.replies["tactical_planner", ""] = self.provider_error()
        await self.execute(RunStatus.FAILED)
        self.calls.clear()
        self.replies["tactical_planner", ""] = CLIResult("ok", 0, json.dumps(self.plan.to_dict()), "", 0, [])
        model = "selected:planner-model"
        self.store.retry_failed_run(self.run_id, retry_model=model, cfg=self.engine.cfg)
        await self.resume()
        self.assertEqual([c.target for c in self.calls if c.role == "tactical_planner"], [model])

    async def test_retry_model_stays_off_after_escalation_and_resume(self) -> None:
        model = self.retry_task_for_escalation()
        await self.pause_before_dispatch("M1-T1", model, after_role_escalation=True)
        self.assertEqual(self.store.get_task(self.run_id, "M1-T1")["current_role"], "critical_executor")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        await self.resume()
        self.assertEqual([(c.role, c.target) for c in self.calls if c.task_id == "M1-T1"], [
            ("bulk_worker", model), ("critical_executor", self.model_overrides["critical_executor"]),
        ])

    async def test_stop_for_replan_removes_takeover_and_keeps_milestone_branch(self) -> None:
        wt = self.prepare_failed_takeover()
        head = self.commit_in_takeover()
        draft = wt / "draft.txt"
        draft.write_text("discard with this run")
        await self.engine.stop_run_for_replan(self.run_id)
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.SUPERSEDED.value)
        self.assertFalse(self.takeover_path().exists())
        self.assertNotIn("branch refs/heads/" + self.branches["M1"], self.git("worktree", "list", "--porcelain"))
        self.assertEqual(self.git("rev-parse", self.branches["M1"]).strip(), head)

        # The same branch and path can now be in use by someone else.
        self.git("worktree", "add", str(self.takeover_path()), self.branches["M1"])
        draft.write_text("new checkout")
        await self.engine.stop_run_for_replan(self.run_id)
        self.assertTrue(draft.is_file())
        self.assertEqual(draft.read_text(), "new checkout")
        self.assertTrue(any(e["kind"] == "worktree_cleanup_warning" for e in self.events()))

    async def test_stop_rechecks_the_takeover_branch_before_discarding_changes(self) -> None:
        wt = self.prepare_failed_takeover()
        draft = wt / "draft.txt"
        draft.write_text("keep this")
        remove = git_ops.remove_worktree

        def switch_after_preflight(*args: Any, **kwargs: Any) -> None:
            self.git("switch", "-c", "other-work", cwd=wt)
            remove(*args, **kwargs)

        with patch.object(git_ops, "remove_worktree", side_effect=switch_after_preflight):
            await self.engine.stop_run_for_replan(self.run_id)
        self.assertTrue(draft.is_file())
        self.assertEqual(self.git("branch", "--show-current", cwd=wt).strip(), "other-work")
        self.git("switch", "--detach", cwd=wt)
        await self.engine.stop_run_for_replan(self.run_id)
        self.assertEqual(draft.read_text(), "keep this")
        self.assertEqual(sum(e["kind"] == "worktree_cleanup_warning" for e in self.events()), 2)

    async def test_unregistered_empty_and_occupied_directories_at_takeover_path(self) -> None:
        self.fail_run()
        wt = self.takeover_path()
        wt.mkdir(parents=True)
        info = self.inspect()
        self.assertFalse(info["worktree_exists"])
        handoff.assert_takeover_worktrees_clean(self.store, self.repo, self.cfg, self.run_id)
        handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id, refuse_dirty=True)

        prepared = self.prepare()
        self.assertTrue(prepared["worktree_exists"])
        handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id, refuse_dirty=True)

        wt.mkdir(parents=True)
        user_file = wt / "notes.txt"
        user_file.write_text("keep me", encoding="utf-8")
        with self.assertRaises(handoff.HandoffConflictError) as ctx:
            self.prepare()
        self.assertEqual(ctx.exception.code, "HANDOFF_UNAVAILABLE")
        self.assertEqual(user_file.read_text(encoding="utf-8"), "keep me")

    async def test_same_suffix_old_run_stop_preserves_active_run_dirty_takeover(self) -> None:
        old_run = self.store.create_run(self.repo, self.rfc, run_id="run-older-012abc")
        self.store.register_plan(old_run, self.plan)
        self.store.update_milestone(old_run, "M1", TaskStatus.FAILED)
        self.store.update_run_status(old_run, RunStatus.FAILED, summary="Old run failed.")

        draft = self.prepare_failed_takeover() / "draft.py"
        draft.write_text("x = 1\n", encoding="utf-8")

        await self.engine.stop_run_for_replan(old_run)
        self.assertEqual(self.store.get_run(old_run)["status"], RunStatus.SUPERSEDED.value)
        self.assertTrue(draft.is_file())
        self.assertEqual(draft.read_text(encoding="utf-8"), "x = 1\n")
        self.assertTrue(self.inspect()["worktree_exists"])
        self.assertTrue(self.inspect()["dirty"])

    async def test_task_handoff_reruns_zero_test_failed_task_when_only_test_file_changed(self) -> None:
        self.plan.milestones[0].tasks[0].allowed_paths = ["src/recovery.py"]
        self.store.update_task(
            self.run_id,
            "M1-T1",
            spec_json=json.dumps(self.plan.milestones[0].tasks[0].to_dict()),
        )
        self.use_plan()
        self.store.update_task(
            self.run_id,
            "M1-T1",
            status=TaskStatus.FAILED,
            attempts=6,
            last_error="Gate `python -m unittest` -> FAIL (exit=5)\nRan 0 tests in 0.000s\nNO TESTS RAN",
        )
        self.fail_run(failed_task_id=None)
        wt = Path(self.prepare()["worktree_path"])
        (wt / "tests").mkdir(parents=True, exist_ok=True)
        (wt / "tests" / "test_empty.py").write_text("import unittest\n", encoding="utf-8")
        self.git("-C", str(wt), "add", "tests/test_empty.py")
        self.git("-C", str(wt), "commit", "-m", "Add missing tests only")
        head = self.git("-C", str(wt), "rev-parse", "HEAD").strip()
        info = self.inspect()
        changed = handoff.changed_files_between(self.repo, info["baseline_sha"], head)
        handoff.cleanup_takeover_worktrees(self.store, self.repo, self.cfg, self.run_id, refuse_dirty=True)
        self.store.return_handoff_run(
            self.run_id,
            milestone_id="M1",
            branch_name=self.branches["M1"],
            baseline_sha=info["baseline_sha"],
            handoff_sha=head,
            changed_files=changed,
            resume_message="Run resumed after manual handoff",
        )
        self.assertEqual(self.store.get_task(self.run_id, "M1-T1")["status"], TaskStatus.PENDING.value)
        self.calls.clear()
        await self.resume()
        self.assertIn(("bulk_worker", "M1-T1", "M1"), [(c.role, c.task_id, c.milestone_id) for c in self.calls])
        self.assertEqual(self.store.get_task(self.run_id, "M1-T1")["status"], TaskStatus.PASSED.value)

    async def test_handoff_cleanup_failure_pauses_run_instead_of_failing_pending_milestone(self) -> None:
        self.use_plan()
        self.fail_run()
        wt = Path(self.prepare()["worktree_path"])
        (wt / "manual.txt").write_text("manual fix\n", encoding="utf-8")
        self.git("-C", str(wt), "add", "manual.txt")
        self.git("-C", str(wt), "commit", "-m", "Manual handoff fix")
        head = self.git("-C", str(wt), "rev-parse", "HEAD").strip()
        info = self.inspect()
        changed = handoff.changed_files_between(self.repo, info["baseline_sha"], head)
        self.store.return_handoff_run(
            self.run_id,
            milestone_id="M1",
            branch_name=self.branches["M1"],
            baseline_sha=info["baseline_sha"],
            handoff_sha=head,
            changed_files=changed,
            resume_message="Run resumed after manual handoff",
        )
        m1_status = lambda: next(m for m in self.store.get_milestones(self.run_id) if m["id"] == "M1")["status"]
        self.assertEqual(m1_status(), TaskStatus.PENDING.value)
        with patch.object(
            handoff, "cleanup_takeover_worktrees",
            side_effect=handoff.HandoffConflictError("HANDOFF_DIRTY", "locked takeover worktree"),
        ):
            status = await self.engine.execute_run(self.run_id)
        self.assertEqual(status, RunStatus.PAUSED)
        run = self.store.get_run(self.run_id)
        self.assertEqual(run["status"], RunStatus.PAUSED.value)
        self.assertIn("locked takeover worktree", run["summary"])
        self.assertEqual(m1_status(), TaskStatus.PENDING.value)
        events = self.store.get_events(self.run_id, limit=-1)
        self.assertTrue(any(e["kind"] == "human_attention_required" for e in events))
        self.assertFalse(any(e["kind"] == "run_exception" for e in events))


if __name__ == "__main__":
    unittest.main()

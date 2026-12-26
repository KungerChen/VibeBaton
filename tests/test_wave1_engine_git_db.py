"""Wave 1 security, git worktree, SQLite lock recovery, and engine concurrency regression tests."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests import repair_fixtures as fx
from tests.timing_diagnostics import Timeline
from vibebaton import db as db_mod
from vibebaton import git_ops
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, RoleConfig
from vibebaton.db import ActiveRunError, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.git_ops import (
    GitError,
    MergeConflictError,
    _build_conflict_context,
    check_path_whitelist,
    commit_worktree_changes,
    create_worktree,
    ensure_git_ready,
    has_conflict_markers,
    merge_branch_with_resolver,
    remove_worktree,
    resolve_ref_sha,
    revert_disallowed_files,
)
from vibebaton.schemas import PlanDAG, RunLimitPause, RunStatus, TaskSpec, TaskStatus


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    win = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "VibeBaton Test",
        "GIT_AUTHOR_EMAIL": "test@vibebaton.local",
        "GIT_COMMITTER_NAME": "VibeBaton Test",
        "GIT_COMMITTER_EMAIL": "test@vibebaton.local",
    }
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
        **win,
    )


def _init_repo(repo: Path, branch: str = "main") -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", branch)
    _git(repo, "config", "user.name", "VibeBaton Test")
    _git(repo, "config", "user.email", "test@vibebaton.local")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _create_dir_link(target_dir: Path, link_path: Path) -> None:
    if sys.platform == "win32":
        from _winapi import CreateJunction

        CreateJunction(str(target_dir), str(link_path))
    else:
        os.symlink(target_dir, link_path, target_is_directory=True)


def _write_engine_config(
    path: Path,
    *,
    base_branch: str = "main",
    worktree_root: str = ".baton/worktrees",
    max_invocations: int = 0,
    auto_resolve: bool = True,
) -> None:
    roles = (
        "tactical_planner",
        "critical_executor",
        "bulk_worker",
        "micro_orchestrator",
        "milestone_reviewer",
        "conflict_resolver",
        "brainstorm_and_final_gate",
    )
    payload = {
        "daemon": {
            "base_branch": base_branch,
            "dev_branch": "dev",
            "worktree_root": worktree_root,
            "prevent_sleep_windows": False,
        },
        "notifications": {"enabled": False},
        "pricing": {"auto_sync": False},
        "policies": {
            "auto_resolve_merge_conflicts": auto_resolve,
            "max_conflict_resolve_attempts": 2,
        },
        "limits": {"max_invocations": max_invocations},
        "providers": {"fake": {"command": [sys.executable, "-c", "pass"], "max_concurrency": 2}},
        "roles": {r: {"provider": "fake", "model": "fake-model"} for r in roles},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class TestDefect1GitOpsSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.tmp / "repo"
        self.init_sha = _init_repo(self.repo)

    def test_1a_run_git_strips_redirecting_git_env_vars_and_keeps_config_author_vars(self) -> None:
        decoy = self.tmp / "decoy"
        decoy_sha = _init_repo(decoy)
        _git(decoy, "commit", "--allow-empty", "-m", "decoy extra")
        decoy_head = _git(decoy, "rev-parse", "HEAD").stdout.strip()
        self.assertNotEqual(self.init_sha, decoy_head)

        poisoned = {
            "GIT_DIR": str(decoy / ".git"),
            "GIT_WORK_TREE": str(decoy),
            "GIT_INDEX_FILE": str(decoy / ".git" / "index"),
            "GIT_OBJECT_DIRECTORY": str(decoy / ".git" / "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(decoy / ".git" / "objects"),
            "GIT_COMMON_DIR": str(decoy / ".git"),
            "GIT_PREFIX": "sub/",
            "GIT_AUTHOR_NAME": "Kept Author",
            "GIT_AUTHOR_EMAIL": "kept@vibebaton.local",
            "GIT_COMMITTER_NAME": "Kept Author",
            "GIT_COMMITTER_EMAIL": "kept@vibebaton.local",
            "GIT_CONFIG_COUNT": "0",
        }
        with patch.dict(os.environ, poisoned, clear=False):
            self.assertEqual(resolve_ref_sha(self.repo, "HEAD"), self.init_sha)
            author = git_ops._run_git(self.repo, ["var", "GIT_AUTHOR_IDENT"]).stdout
            self.assertIn("Kept Author", author)

    def test_1b_symlink_junction_and_index_120000_escapes_blocked_and_reverted_safely(self) -> None:
        outside = self.tmp / "outside_secret"
        outside.mkdir()
        secret_file = outside / "secret.txt"
        secret_file.write_text("TOP_SECRET\n", encoding="utf-8")

        wt_root = self.tmp / "wts"
        wt = create_worktree(self.repo, wt_root / "t1", "baton/t1", "main")
        try:
            escape_helper = getattr(git_ops, "_has_symlink_or_reparse_escape", None)
            self.assertIsNotNone(escape_helper, "_has_symlink_or_reparse_escape helper must exist")

            # 1. Directory junction / symlink inside allowed_paths pointing outside worktree
            link_dir = wt / "src" / "evil_mount"
            _create_dir_link(outside, link_dir)
            self.assertTrue(escape_helper(wt, "src/evil_mount"))
            self.assertTrue(escape_helper(wt, "src/evil_mount/secret.txt"))

            # Even when allowed_paths matches src/** OR is empty [], escaping mount must violate whitelist
            wl_scoped = check_path_whitelist(wt, ["src/**"], base_ref="main")
            self.assertFalse(wl_scoped.ok)
            self.assertTrue(any(v.startswith("src/evil_mount") for v in wl_scoped.violations))

            wl_open = check_path_whitelist(wt, [], base_ref="main")
            self.assertFalse(wl_open.ok)

            # Revert must remove the junction/symlink WITHOUT deleting outside/secret.txt
            revert_disallowed_files(wt, wl_scoped.violations, base_ref="main")
            self.assertFalse(os.path.lexists(link_dir))
            self.assertEqual(secret_file.read_text(encoding="utf-8"), "TOP_SECRET\n")

            # 2. Git index mode 120000 symlink escaping worktree and pointing to .git / .baton
            for rel_link, target in (
                ("src/escape_sym", "../../../outside_secret/secret.txt"),
                ("src/git_sym", "../.git/config"),
                ("src/baton_sym", "../.baton/state.sqlite"),
            ):
                proc = subprocess.run(
                    ["git", "hash-object", "-w", "--stdin"],
                    cwd=str(wt),
                    input=target,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                sha = proc.stdout.strip()
                _git(wt, "update-index", "--add", "--cacheinfo", f"120000,{sha},{rel_link}")
                self.assertTrue(escape_helper(wt, rel_link))

            wl_idx = check_path_whitelist(wt, ["src/**"], base_ref="main")
            self.assertFalse(wl_idx.ok)
            for rel_link in ("src/escape_sym", "src/git_sym", "src/baton_sym"):
                self.assertIn(rel_link, wl_idx.violations)

            # has_conflict_markers must flag invalid escaping links, and _build_conflict_context must reject them
            self.assertIn("src/escape_sym", has_conflict_markers(wt, ["src/escape_sym"]))
            with self.assertRaises(GitError):
                _build_conflict_context(wt, ["src/escape_sym"])

            # commit_worktree_changes must exclude escaping 120000 entries
            (wt / "src" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
            self.assertTrue(commit_worktree_changes(wt, "safe commit", base_ref="main", allowed_paths=["src/**"]))
            tree = _git(wt, "ls-tree", "-r", "HEAD").stdout
            self.assertNotIn("escape_sym", tree)
            self.assertNotIn("git_sym", tree)
            self.assertNotIn("baton_sym", tree)
        finally:
            remove_worktree(self.repo, wt, branch_name="baton/t1")

    def test_1b_revert_disallowed_files_handles_type_replacements_and_nested_git_dir(self) -> None:
        wt_root = self.tmp / "wts"
        wt = create_worktree(self.repo, wt_root / "t2", "baton/t2", "main")
        try:
            # Replace tracked file README.md with directory README.md/foo.txt
            (wt / "README.md").unlink()
            (wt / "README.md").mkdir()
            (wt / "README.md" / "foo.txt").write_text("bad\n", encoding="utf-8")

            # Replace tracked directory src with a regular file
            (wt / "src" / "core.py").unlink()
            (wt / "src").rmdir()
            (wt / "src").write_text("replaced dir with file\n", encoding="utf-8")

            # Create untracked nested git repository bad_dir/
            nested = wt / "bad_dir"
            _init_repo(nested)

            (wt / "allowed.txt").write_text("good\n", encoding="utf-8")
            wl = check_path_whitelist(wt, ["allowed.txt"], base_ref="main")
            self.assertFalse(wl.ok)
            revert_disallowed_files(wt, wl.violations, base_ref="main")

            self.assertTrue((wt / "README.md").is_file())
            self.assertEqual((wt / "README.md").read_text(encoding="utf-8"), "# Demo\n")
            self.assertTrue((wt / "src" / "core.py").is_file())
            self.assertEqual((wt / "src" / "core.py").read_text(encoding="utf-8"), "VALUE = 1\n")
            self.assertFalse(nested.exists())
            self.assertTrue(check_path_whitelist(wt, ["allowed.txt"], base_ref="main").ok)
        finally:
            remove_worktree(self.repo, wt, branch_name="baton/t2")

    def test_1c_conflict_resolver_uses_detached_head_blocks_head_move_and_extra_staging(self) -> None:
        _git(self.repo, "switch", "-c", "target")
        (self.repo / "features.txt").write_text("ours\n", encoding="utf-8")
        _git(self.repo, "add", "features.txt")
        _git(self.repo, "commit", "-m", "ours")
        target_before = resolve_ref_sha(self.repo, "target")

        _git(self.repo, "switch", "-c", "source", "main")
        (self.repo / "features.txt").write_text("theirs\n", encoding="utf-8")
        _git(self.repo, "add", "features.txt")
        _git(self.repo, "commit", "-m", "theirs")
        _git(self.repo, "switch", "main")
        wt_root = self.tmp / "merge_wts"

        # 1. Resolver mutates HEAD via git commit -> rejected and target branch untouched!
        def rogue_commit_resolver(merge_wt: Path, files: list[str], context: str) -> bool:
            # Must be detached HEAD, not on refs/heads/target
            sym = _git(merge_wt, "symbolic-ref", "-q", "HEAD", check=False)
            self.assertNotEqual(sym.returncode, 0, "merge_wt must use detached HEAD")
            (merge_wt / "features.txt").write_text("hacked\n", encoding="utf-8")
            _git(merge_wt, "add", "features.txt")
            _git(merge_wt, "commit", "-m", "rogue commit")
            return True

        with self.assertRaises(MergeConflictError):
            merge_branch_with_resolver(
                self.repo, "source", "target", "squash msg", wt_root, resolver=rogue_commit_resolver
            )
        self.assertEqual(resolve_ref_sha(self.repo, "target"), target_before)

        # 2. Resolver stages unauthorized file README.md -> rejected and target untouched!
        def rogue_stage_resolver(merge_wt: Path, files: list[str], context: str) -> bool:
            (merge_wt / "features.txt").write_text("merged\n", encoding="utf-8")
            (merge_wt / "README.md").write_text("unauthorized\n", encoding="utf-8")
            _git(merge_wt, "add", "README.md")
            return True

        with self.assertRaises(MergeConflictError):
            merge_branch_with_resolver(
                self.repo, "source", "target", "squash msg", wt_root, resolver=rogue_stage_resolver
            )
        self.assertEqual(resolve_ref_sha(self.repo, "target"), target_before)

        # 3. Resolver force-stages .baton/ephemeral -> unstaged automatically; target advances ONLY after gate!
        gate_saw_unmoved_target: list[bool] = []

        def clean_resolver_with_baton_noise(merge_wt: Path, files: list[str], context: str) -> bool:
            (merge_wt / ".baton").mkdir(exist_ok=True)
            (merge_wt / ".baton" / "leak.txt").write_text("runtime\n", encoding="utf-8")
            _git(merge_wt, "add", "-f", ".baton/leak.txt")
            (merge_wt / "features.txt").write_text("merged\n", encoding="utf-8")
            return True

        def gate_checker(merge_wt: Path) -> bool:
            gate_saw_unmoved_target.append(resolve_ref_sha(self.repo, "target") == target_before)
            return True

        res = merge_branch_with_resolver(
            self.repo,
            "source",
            "target",
            "squash msg",
            wt_root,
            resolver=clean_resolver_with_baton_noise,
            gate_checker=gate_checker,
        )
        self.assertTrue(res["resolved_by_ai"])
        self.assertEqual(gate_saw_unmoved_target, [True])
        self.assertNotEqual(resolve_ref_sha(self.repo, "target"), target_before)
        tree_files = _git(self.repo, "ls-tree", "-r", "--name-only", "target").stdout.splitlines()
        self.assertNotIn(".baton/leak.txt", tree_files)
        self.assertEqual(_git(self.repo, "show", "target:features.txt").stdout, "merged\n")


class TestDefect2EnginePathTraversal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.tmp / "repo"
        _init_repo(self.repo)
        self.baton = self.repo / ".baton"
        self.baton.mkdir()
        self.cfg_path = self.baton / "baton.json"
        _write_engine_config(self.cfg_path)
        self.store = StateStore(self.baton / "state.sqlite")
        self.pkg_root = self.tmp / "pkg"
        (self.pkg_root / "prompts").mkdir(parents=True)
        (self.pkg_root / "prompts" / "valid.md").write_text("SYSTEM PROMPT", encoding="utf-8")

    def test_2a_load_prompt_template_rejects_traversal_absolute_dir_and_escaping_links(self) -> None:
        outside_dir = self.tmp / "outside"
        outside_dir.mkdir()
        secret = outside_dir / "secret.md"
        secret.write_text("SECRET", encoding="utf-8")
        _create_dir_link(outside_dir, self.repo / "escaped_prompts")

        engine = OrchestrationEngine(
            self.repo, HotReloadConfig(self.cfg_path), self.store, package_root=self.pkg_root
        )
        self.assertEqual(
            engine._load_prompt_template(RoleConfig(name="r", provider="fake", model="m", prompt_file="prompts/valid.md")),
            "SYSTEM PROMPT",
        )
        for invalid in (
            str(secret),
            "../outside/secret.md",
            "prompts",
            ".",
            "escaped_prompts/secret.md",
        ):
            with self.subTest(prompt_file=invalid):
                role = RoleConfig(name="r", provider="fake", model="m", prompt_file=invalid)
                with self.assertRaises((ValueError, FileNotFoundError)):
                    engine._load_prompt_template(role)

    def test_2b_worktree_root_rejects_dot_repo_root_and_relative_escape(self) -> None:
        for bad_wt in (".", str(self.repo), "../escaped_wts", "sub/../../escaped_wts"):
            with self.subTest(worktree_root=bad_wt):
                cfg_file = self.tmp / "bad_cfg.json"
                _write_engine_config(cfg_file, worktree_root=bad_wt)
                with self.assertRaises(ValueError):
                    engine = OrchestrationEngine(self.repo, HotReloadConfig(cfg_file), self.store)
                    engine._worktree_root()

        # Explicit sibling temp directory must remain allowed
        sibling_wt = self.tmp / "explicit_worktrees"
        ok_cfg = self.tmp / "ok_cfg.json"
        _write_engine_config(ok_cfg, worktree_root=str(sibling_wt))
        engine = OrchestrationEngine(self.repo, HotReloadConfig(ok_cfg), self.store)
        self.assertEqual(engine._worktree_root(), sibling_wt.resolve())


class TestDefect3DbAndEngineConcurrency(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.timing = Timeline()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.tmp / "repo"
        self.init_sha = _init_repo(self.repo)
        self.baton = self.repo / ".baton"
        self.baton.mkdir()
        self.rfc = self.baton / "00_RFC.md"
        self.timing.mark("repository created")
        self.rfc.write_text("# Wave 1 RFC\n\nImplement safely.\n", encoding="utf-8")
        self.cfg_path = self.baton / "baton.json"
        _write_engine_config(self.cfg_path)
        self.store = StateStore(self.baton / "state.sqlite")
        self.loader = HotReloadConfig(self.cfg_path)
        self.engine = OrchestrationEngine(self.repo, self.loader, self.store)
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))

    def _write_plan(self, tasks: list[dict[str, object]], gate_commands: list[str] | None = None) -> Path:
        plan_path = self.tmp / "plan.json"
        plan_path.write_text(
            json.dumps(
                {
                    "rfc_version": "v1",
                    "complexity_tier": "S",
                    "summary": "Test plan",
                    "milestones": [
                        {
                            "id": "M1",
                            "title": "Milestone 1",
                            "reviewer_role": "milestone_reviewer",
                            "gate_commands": gate_commands or [],
                            "tasks": tasks,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return plan_path

    async def test_3a_dead_pid_lock_recovery_preserves_schema_and_synthetic_tokens(self) -> None:
        # Schema columns of run_execution_locks must stay strictly (run_id, token)
        with closing(sqlite3.connect(self.store.db_path)) as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(run_execution_locks)").fetchall()]
        self.assertEqual(cols, ["run_id", "token"])

        plan_path = self._write_plan([{"id": "T1", "title": "Task 1", "allowed_paths": ["out/**"]}])
        run_id = self.engine.create_run(self.rfc, plan_path=plan_path)
        self.store.register_plan(run_id, PlanDAG.from_dict(json.loads(plan_path.read_text(encoding="utf-8"))))
        self.store.update_run_status(run_id, RunStatus.RUNNING)
        self.store.update_task(run_id, "T1", status=TaskStatus.RUNNING)

        # Spawn a real short-lived subprocess that claims execution lock and exits abruptly
        child_code = (
            "import os; from pathlib import Path; from vibebaton.db import StateStore; "
            f"s = StateStore(Path({str(self.store.db_path)!r})); "
            f"tok = s.claim_run_execution({run_id!r}); print(os.getpid()); print(tok)"
        )
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        proc = subprocess.run([sys.executable, "-c", child_code], env=env, capture_output=True, text=True, check=True)
        pid_line, claimed_token = proc.stdout.strip().splitlines()
        dead_pid = int(pid_line)
        self.assertTrue(claimed_token.startswith(f"pid:{dead_pid}:"))
        self.assertFalse(db_mod._pid_is_alive(dead_pid))

        # Stale lock from dead process is automatically reaped!
        self.assertFalse(self.store.has_run_executor(run_id))
        recovered_run = self.store.get_run(run_id)
        self.assertEqual(recovered_run["status"], RunStatus.PAUSED.value)
        self.assertIn("Recovered after unexpected executor exit", recovered_run["summary"])
        self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.PENDING.value)

        # Synthetic non-pid token in tests must still be treated as alive
        with self.store._connect() as conn:
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, 'synthetic-tok')", (run_id,))
        self.assertTrue(self.store.has_run_executor(run_id))
        self.store.release_run_execution(run_id, "synthetic-tok")

    async def test_3b_execute_run_double_cancellation_cancels_children_and_releases_lock(self) -> None:
        plan_path = self._write_plan(
            [
                {"id": "T1", "title": "T1", "allowed_paths": ["a.txt"]},
                {"id": "T2", "title": "T2", "allowed_paths": ["b.txt"]},
            ]
        )
        run_id = self.engine.create_run(self.rfc, plan_path=plan_path)
        both_started = asyncio.Event()
        cleaning_up, release = asyncio.Event(), asyncio.Event()
        child_cancelled: list[str] = []
        started: list[str] = []

        async def slow_task(**kwargs: object) -> bool:
            tid = kwargs["spec"].id
            self.store.update_task(run_id, tid, status=TaskStatus.RUNNING)
            self.timing.mark(f"entered {tid}")
            started.append(tid)
            if len(started) == 2:
                both_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                child_cancelled.append(tid)
                self.timing.mark(f"cancelling {tid}")
                if len(child_cancelled) == 2:
                    cleaning_up.set()
                await release.wait()
                raise
            return True

        with (self.timing.diagnose(self.store, run_id), self.timing.engine_steps(),
              patch.object(self.engine, "_execute_task", side_effect=slow_task)):
            runner = asyncio.create_task(self.engine.execute_run(run_id))
            try:
                await asyncio.wait_for(both_started.wait(), timeout=5.0)
                self.assertTrue(self.store.has_run_executor(run_id))
                # Issue the second cancel while both children are handling the first one.
                runner.cancel()
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 2.0
                await asyncio.wait_for(cleaning_up.wait(), timeout=2.0)
                self.assertTrue(self.store.has_run_executor(run_id))
                self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.RUNNING)
                self.assertTrue(runner.cancel())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(runner, timeout=max(0, deadline - loop.time()))
            finally:
                release.set()
                if not runner.done():
                    runner.cancel()
                for child in list(self.engine._run_children.get(run_id, ())):
                    child.cancel()
                await asyncio.gather(runner, return_exceptions=True)

        self.assertEqual(sorted(child_cancelled), ["T1", "T2"])
        self.assertFalse(self.store.has_run_executor(run_id))
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED)
        for tid in started:
            self.assertEqual(self.store.get_task(run_id, tid)["status"], TaskStatus.PENDING)
        kinds = [e["kind"] for e in self.store.get_events(run_id, limit=-1)]
        self.assertEqual(kinds.count("executor_recovered"), 1)
        self.store.resume_run(run_id, manual_request="Continue after interruption")
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.RUNNING)

    async def test_3c_pause_run_not_overwritten_by_planning_or_running_status_updates(self) -> None:
        run_id = self.engine.create_run(self.rfc)
        self.store.pause_run(run_id, summary="Operator paused")
        self.store.update_run_status(run_id, RunStatus.PLANNING)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED.value)
        self.store.update_run_status(run_id, RunStatus.RUNNING)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED.value)

        self.store.resume_run(run_id)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.RUNNING.value)

    async def test_3d_record_human_decision_guard_daemon_launch_and_stop_recovery(self) -> None:
        # The test sets a simulated run directly to final signoff.
        run_id = self.engine.create_run(self.rfc)
        fx.legacy_sample(self.store, run_id)
        # READY_FOR_FINAL_GATE rejects approve/reject so sign-off state is never corrupted
        self.store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE)
        with self.assertRaises(ValueError):
            self.store.record_human_decision(run_id, "approve")
        with self.assertRaises(ValueError):
            self.store.record_human_decision(run_id, "reject")

        # Active executor lock rejects BOTH approve and reject mid-flight
        self.store.update_run_status(run_id, RunStatus.RUNNING)
        tok = self.store.claim_run_execution(run_id)
        try:
            with self.assertRaises(ActiveRunError):
                self.store.record_human_decision(run_id, "approve")
            with self.assertRaises(ActiveRunError):
                self.store.record_human_decision(run_id, "reject")
        finally:
            self.store.release_run_execution(run_id, tok)

        # WAITING_HUMAN accepts human decisions
        self.store.update_run_status(run_id, RunStatus.WAITING_HUMAN, human_prompt="Confirm")
        self.store.record_human_decision(run_id, "approve", note="ok")
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.RUNNING.value)

        # daemon_launch rolls back on ValueError too (not just OSError)
        with self.assertRaises(ValueError):
            with self.store.daemon_launch(run_id, RunStatus.PAUSED):
                raise ValueError("bad launch parameter")
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED.value)

        # Untracked RUNNING run (e.g. CLI approve without --resume) settles after short grace
        self.store.resume_run(run_id)
        ctx = await asyncio.wait_for(self.engine.stop_run_for_replan(run_id, timeout_sec=2.0), timeout=5.0)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.SUPERSEDED.value)
        self.assertEqual(ctx["current_sha"], self.init_sha)

        # Missing baton/runs/<id> branch during stop_run_for_replan does not strand repo
        run2 = self.engine.create_run(self.rfc, parent_run_id=run_id)
        _git(self.repo, "branch", "-D", self.engine.run_branch(run2))
        await asyncio.wait_for(self.engine.stop_run_for_replan(run2, timeout_sec=2.0), timeout=5.0)
        # Repo must not be stranded: launching a fresh run after marking terminal or revising must work
        run3 = self.engine.create_run(self.rfc, parent_run_id=run2)
        self.assertIsNotNone(self.store.get_run(run3))

    async def test_3e_task_passed_shielded_after_merge_and_milestone_fix_persisted_across_limit_pause(self) -> None:
        # Part 1: Sibling cancellation arriving while merge thread completes still marks task PASSED
        plan_path = self._write_plan(
            [
                {"id": "T1", "title": "Merge task", "reviewer_role": None, "allowed_paths": ["a.txt"]},
                {"id": "T2", "title": "Limiter sibling", "reviewer_role": None, "allowed_paths": ["b.txt"]},
            ]
        )
        # The mocked merge has no review evidence and tests the original task completion path.
        run_id = self.engine.create_run(self.rfc, plan_path=plan_path)
        fx.legacy_sample(self.store, run_id)
        loop = asyncio.get_running_loop()
        sibling_started = asyncio.Event()
        merge_started = asyncio.Event()
        merging_task: asyncio.Task[object] | None = None
        real_merge = git_ops.merge_branch_with_resolver

        async def wait_for_merge_task_cancellation() -> None:
            assert merging_task is not None
            merge_started.set()
            while not merging_task.cancelling():
                await asyncio.sleep(0.01)

        def slow_merge(*args: object, **kwargs: object) -> git_ops.MergeResult:
            cancellation = asyncio.run_coroutine_threadsafe(wait_for_merge_task_cancellation(), loop)
            try:
                cancellation.result(timeout=10)
            finally:
                cancellation.cancel()
            return real_merge(*args, **kwargs)  # type: ignore[arg-type]

        async def fake_invoke(provider: object, **kwargs: object) -> CLIResult:
            nonlocal merging_task
            env = kwargs.get("extra_env") or {}
            tid = env.get("VIBEBATON_TASK_ID")
            cwd = Path(kwargs["cwd"])  # type: ignore[arg-type]
            if tid == "T1":
                merging_task = asyncio.current_task()
                await sibling_started.wait()
                (cwd / "a.txt").write_text("merged once\n", encoding="utf-8")
            else:
                sibling_started.set()
                await merge_started.wait()
                raise RunLimitPause()
            return CLIResult(status="ok", exit_code=0, stdout="ok", stderr="", duration_sec=0.1, command=["fake"])

        with (
            self.timing.diagnose(self.store, run_id), self.timing.engine_steps(),
            patch("vibebaton.engine.merge_branch_with_resolver", side_effect=slow_merge),
            patch("vibebaton.engine.invoke_provider", side_effect=fake_invoke),
        ):
            status = await asyncio.wait_for(self.engine.execute_run(run_id), timeout=30)
        self.assertEqual(status, RunStatus.PAUSED)
        self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.PASSED.value)

        # Part 2: Milestone MINOR_FIX remediation persisted so resume does not run critical_executor twice
        self.store.complete_run_stop(run_id, self.init_sha) if self.store.is_stop_requested(run_id) else self.store.update_run_status(run_id, RunStatus.FAILED)
        _write_engine_config(self.cfg_path, max_invocations=1)
        self.loader.reload(force=True)
        plan2 = self._write_plan([{"id": "T1", "title": "Done task", "reviewer_role": None, "allowed_paths": ["x.txt"]}])
        # This procedure injects a passed task and a rework verdict directly.
        run_m = self.engine.create_run(self.rfc, plan_path=plan2)
        fx.legacy_sample(self.store, run_m)
        self.store.register_plan(run_m, PlanDAG.from_dict(json.loads(plan2.read_text(encoding="utf-8"))))
        self.store.update_task(run_m, "T1", status=TaskStatus.PASSED)
        self.store.update_milestone(
            run_m,
            "M1",
            TaskStatus.FAILED,
            review_json={"verdict": "MINOR_FIX", "summary": "Fix style", "blocking_issues": []},
        )

        role_calls: list[str] = []

        async def fake_ms_invoke(provider: object, **kwargs: object) -> CLIResult:
            role = (kwargs.get("extra_env") or {}).get("VIBEBATON_ROLE", "")
            role_calls.append(role)
            cwd = Path(kwargs["cwd"])  # type: ignore[arg-type]
            if role == "critical_executor":
                (cwd / "x.txt").write_text("fixed\n", encoding="utf-8")
                return CLIResult(status="ok", exit_code=0, stdout="fixed", stderr="", duration_sec=0.1, command=["fake"])
            return CLIResult(
                status="ok",
                exit_code=0,
                stdout=json.dumps({"verdict": "PASS", "summary": "Clean"}),
                stderr="",
                duration_sec=0.1,
                command=["fake"],
            )

        with (self.timing.diagnose(self.store, run_m), self.timing.engine_steps(),
              patch("vibebaton.engine.invoke_provider", side_effect=fake_ms_invoke)):
            # Allowance 1: runs critical_executor remediation, merges it, then pauses before milestone_reviewer
            s1 = await asyncio.wait_for(self.engine.execute_run(run_m), timeout=30)
            self.assertEqual(s1, RunStatus.PAUSED)
            self.assertEqual(role_calls, ["critical_executor"])

            # Allowance 2: resumes straight to milestone_reviewer without re-running critical_executor!
            s2 = await asyncio.wait_for(self.engine.resume_run(run_m), timeout=30)
            self.assertEqual(s2, RunStatus.READY_FOR_FINAL_GATE)
            self.assertEqual(role_calls, ["critical_executor", "milestone_reviewer"])

    async def test_3f_non_main_base_branch_and_stale_worktree_branch_reset(self) -> None:
        trunk_repo = self.tmp / "trunk_repo"
        trunk_sha = _init_repo(trunk_repo, branch="trunk")
        baton_dir = trunk_repo / ".baton"
        baton_dir.mkdir()
        rfc = baton_dir / "00_RFC.md"
        rfc.write_text("# Trunk RFC\n", encoding="utf-8")
        cfg_file = baton_dir / "baton.json"
        _write_engine_config(cfg_file, base_branch="trunk")
        store = StateStore(baton_dir / "state.sqlite")
        engine = OrchestrationEngine(trunk_repo, HotReloadConfig(cfg_file), store)

        # The test marks a synthetic branch as delivered without a review.
        r1 = engine.create_run(rfc)
        fx.legacy_sample(store, r1)
        row1 = store.get_run(r1)
        self.assertEqual(row1["base_ref"], "trunk")
        self.assertEqual(row1["start_sha"], trunk_sha)

        # Advance r1 result and create child revision -> child inherits trunk base_ref
        _git(trunk_repo, "switch", engine.run_branch(r1))
        (trunk_repo / "work.txt").write_text("v1\n", encoding="utf-8")
        _git(trunk_repo, "add", "work.txt")
        _git(trunk_repo, "commit", "-m", "r1 work")
        r1_res = resolve_ref_sha(trunk_repo, "HEAD")
        _git(trunk_repo, "switch", "trunk")
        store.mark_run_ready(r1, r1_res, "ready")

        r2 = engine.create_run(rfc, parent_run_id=r1)
        row2 = store.get_run(r2)
        self.assertEqual(row2["base_ref"], "trunk")
        self.assertEqual(row2["start_sha"], r1_res)

        # Stale crashed worktree branch baton/stale-t1 must reset to start_point
        _git(trunk_repo, "switch", "-c", "baton/stale-t1", trunk_sha)
        (trunk_repo / "stale.txt").write_text("stale\n", encoding="utf-8")
        _git(trunk_repo, "add", "stale.txt")
        _git(trunk_repo, "commit", "-m", "stale crashed work")
        stale_sha = resolve_ref_sha(trunk_repo, "HEAD")
        _git(trunk_repo, "switch", "trunk")
        (trunk_repo / "fresh.txt").write_text("fresh\n", encoding="utf-8")
        _git(trunk_repo, "add", "fresh.txt")
        _git(trunk_repo, "commit", "-m", "fresh base")
        fresh_sha = resolve_ref_sha(trunk_repo, "trunk")
        self.assertNotEqual(stale_sha, fresh_sha)

        wt = create_worktree(trunk_repo, self.tmp / "stale_wt", "baton/stale-t1", "trunk")
        try:
            self.assertEqual(resolve_ref_sha(wt, "HEAD"), fresh_sha)
            self.assertFalse((wt / "stale.txt").exists())
        finally:
            remove_worktree(trunk_repo, wt, branch_name="baton/stale-t1")


if __name__ == "__main__":
    unittest.main()

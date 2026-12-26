"""Unit tests for ``vibebaton.git_ops.ensure_runtime_excluded``."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.no_identity_env import init_repo_without_identity, run_git
from tests.test_web_server import WebServerTestCase
from vibebaton import git_ops
from vibebaton.config import BatonConfig, DaemonSettings, PolicySettings
from vibebaton.engine import OrchestrationEngine


def _make_cfg(
    *,
    db_path: str = ".baton/state.sqlite",
    worktree_root: str = ".baton/worktrees",
) -> BatonConfig:
    return BatonConfig(
        daemon=DaemonSettings(db_path=db_path, worktree_root=worktree_root),
        policies=PolicySettings(),
        providers={},
        roles={},
    )


def _seed_baton_files(workspace: Path, *, db_path: str = ".baton/state.sqlite", worktree_root: str = ".baton/worktrees") -> None:
    baton_dir = workspace / ".baton"
    baton_dir.mkdir(parents=True, exist_ok=True)
    (baton_dir / "baton.toml").write_text("[daemon]\n", encoding="utf-8")
    (baton_dir / "00_RFC.md").write_text("# RFC\n", encoding="utf-8")
    for subdir in ("guided", "logs", "runs", "ui_rfcs", "prompts", "out", "doctor_smoke"):
        target = baton_dir / subdir / "sample.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("runtime\n", encoding="utf-8")

    db_file = Path(db_path)
    resolved_db = db_file if db_file.is_absolute() else (workspace / db_file)
    resolved_db.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{resolved_db}{suffix}").write_text("db\n", encoding="utf-8")

    wt_dir = Path(worktree_root)
    resolved_wt = wt_dir if wt_dir.is_absolute() else (workspace / wt_dir)
    wt_file = resolved_wt / "run1" / "t1" / "scratch.txt"
    wt_file.parent.mkdir(parents=True, exist_ok=True)
    wt_file.write_text("wt\n", encoding="utf-8")


class RuntimeExcludeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_excludes_runtime_paths_only_and_is_idempotent(self) -> None:
        repo = init_repo_without_identity(self.root / "repo")
        cfg = _make_cfg()
        _seed_baton_files(repo)

        self.assertTrue(git_ops.ensure_runtime_excluded(repo, cfg))

        exclude_file = repo / ".git" / "info" / "exclude"
        first_content = exclude_file.read_text(encoding="utf-8")
        self.assertIn("# VibeBaton runtime (added automatically)", first_content)
        self.assertIn(".baton/state.sqlite*", first_content)
        self.assertIn(".baton/worktrees/", first_content)

        status_lines = run_git(repo, "status", "--porcelain", "-uall").stdout.splitlines()
        self.assertEqual(status_lines, ["?? .baton/00_RFC.md", "?? .baton/baton.toml"])

        # Repeat call is idempotent and leaves the file byte-for-byte unchanged.
        self.assertTrue(git_ops.ensure_runtime_excluded(repo, cfg))
        self.assertEqual(exclude_file.read_text(encoding="utf-8"), first_content)

    def test_preserves_existing_exclude_content_and_creates_missing_info_dir(self) -> None:
        repo = init_repo_without_identity(self.root / "existing")
        exclude_file = repo / ".git" / "info" / "exclude"
        exclude_file.write_text("*.tmp\n.baton/logs/\n# trailing line without newline", encoding="utf-8")

        self.assertTrue(git_ops.ensure_runtime_excluded(repo, _make_cfg()))
        lines = exclude_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[:3], ["*.tmp", ".baton/logs/", "# trailing line without newline"])
        self.assertEqual(lines.count(".baton/logs/"), 1)
        self.assertIn(".baton/runs/", lines)

        # Missing info/ directory is created automatically.
        repo_no_info = init_repo_without_identity(self.root / "no-info")
        shutil.rmtree(repo_no_info / ".git" / "info")
        self.assertTrue(git_ops.ensure_runtime_excluded(repo_no_info, _make_cfg()))
        self.assertTrue((repo_no_info / ".git" / "info" / "exclude").is_file())

    def test_linked_worktree_resolves_exclude_path_via_rev_parse(self) -> None:
        repo = init_repo_without_identity(self.root / "main-repo")
        linked_wt = self.root / "linked-wt"
        run_git(repo, "worktree", "add", "-b", "wt-branch", str(linked_wt))
        self.addCleanup(run_git, repo, "worktree", "remove", "--force", str(linked_wt), check=False)

        self.assertTrue((linked_wt / ".git").is_file())
        cfg = _make_cfg()
        _seed_baton_files(linked_wt)

        self.assertTrue(git_ops.ensure_runtime_excluded(linked_wt, cfg))
        common_exclude = repo / ".git" / "info" / "exclude"
        self.assertIn(".baton/runs/", common_exclude.read_text(encoding="utf-8"))

        status_lines = run_git(linked_wt, "status", "--porcelain", "-uall").stdout.splitlines()
        self.assertEqual(status_lines, ["?? .baton/00_RFC.md", "?? .baton/baton.toml"])

    def test_subdirectory_workspace_prefixes_patterns_and_ignores_process_cwd(self) -> None:
        repo = init_repo_without_identity(
            self.root / "monorepo",
            files={"packages/app/README.md": "# App\n"},
        )
        subdir = repo / "packages" / "app"
        unrelated_cwd = self.root / "unrelated-cwd"
        unrelated_cwd.mkdir()
        prev_cwd = os.getcwd()
        self.addCleanup(os.chdir, prev_cwd)
        os.chdir(unrelated_cwd)

        cfg = _make_cfg()
        _seed_baton_files(subdir)
        self.assertTrue(git_ops.ensure_runtime_excluded(subdir, cfg))

        exclude_text = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertIn("packages/app/.baton/runs/", exclude_text)
        self.assertIn("packages/app/.baton/state.sqlite*", exclude_text)
        self.assertIn("packages/app/.baton/worktrees/", exclude_text)

        status_lines = run_git(repo, "status", "--porcelain", "-uall").stdout.splitlines()
        self.assertEqual(
            status_lines,
            ["?? packages/app/.baton/00_RFC.md", "?? packages/app/.baton/baton.toml"],
        )

    def test_custom_db_path_and_worktree_root_change_patterns(self) -> None:
        repo = init_repo_without_identity(self.root / "custom-cfg")
        cfg = _make_cfg(db_path=".baton/custom/my_state.db", worktree_root="tmp/wt")
        _seed_baton_files(repo, db_path=".baton/custom/my_state.db", worktree_root="tmp/wt")

        self.assertTrue(git_ops.ensure_runtime_excluded(repo, cfg))
        exclude_text = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertIn(".baton/custom/my_state.db*", exclude_text)
        self.assertIn("tmp/wt/", exclude_text)
        self.assertNotIn(".baton/state.sqlite*", exclude_text)

        status_lines = run_git(repo, "status", "--porcelain", "-uall").stdout.splitlines()
        self.assertEqual(status_lines, ["?? .baton/00_RFC.md", "?? .baton/baton.toml"])

    def test_unwritable_exclude_file_and_non_git_dir_return_false(self) -> None:
        non_git = self.root / "plain"
        non_git.mkdir()
        self.assertFalse(git_ops.ensure_runtime_excluded(non_git, _make_cfg()))

        repo = init_repo_without_identity(self.root / "readonly-exclude")
        exclude_file = repo / ".git" / "info" / "exclude"
        exclude_file.chmod(0o444)
        self.addCleanup(exclude_file.chmod, 0o644)
        self.assertFalse(git_ops.ensure_runtime_excluded(repo, _make_cfg()))

        repo_git_err = init_repo_without_identity(self.root / "git-err")
        with mock.patch.object(git_ops, "_run_git", side_effect=git_ops.GitError("boom")):
            self.assertFalse(git_ops.ensure_runtime_excluded(repo_git_err, _make_cfg()))


class StudioRuntimeExcludeIntegrationTests(WebServerTestCase):
    """Switching to a new repo through Studio keeps a launched run out of ``git status``."""

    def setUp(self) -> None:
        super().setUp()
        self.target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        init_repo_without_identity(self.target, files={"README.md": "# Target repository\n"})
        baton_dir = self.target / ".baton"
        baton_dir.mkdir()
        (baton_dir / "baton.toml").write_text("[daemon]\n", encoding="utf-8")
        self.rfc = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "00_RFC.md"
        self.rfc.write_text("# Integration RFC\n", encoding="utf-8")

    def _select_target(self) -> None:
        status, _, body = self.send_json("/api/workspace/select", {"path": str(self.target)})
        self.assertEqual(status, 200, body)

    def test_switch_and_run_status_lists_only_the_project_config(self) -> None:
        self._select_target()
        engine = OrchestrationEngine(
            self.server.repo_path, self.server.loader, self.server.store,
            credentials_path=self.server.credentials_path,
        )
        engine.create_run(self.rfc)

        status_lines = run_git(self.target, "status", "--porcelain", "-uall").stdout.splitlines()
        self.assertEqual(status_lines, ["?? .baton/baton.toml"])

        exclude_file = self.target / ".git" / "info" / "exclude"
        first_content = exclude_file.read_text(encoding="utf-8")
        self._select_target()
        self.assertEqual(exclude_file.read_text(encoding="utf-8"), first_content)
        lines = first_content.splitlines()
        self.assertEqual(len(lines), len(set(lines)))


if __name__ == "__main__":
    unittest.main()

"""Windows-only case-insensitive filesystem tests for [worktree] presets."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_worktree_presets import _init_repo
from vibebaton import config, git_ops


@unittest.skipUnless(sys.platform == "win32", "Windows case-insensitive filesystem behavior")
class WorktreePresetCaseInsensitiveWindowsTests(unittest.TestCase):
    def test_copy_file_case_mismatch_is_not_committed_with_empty_allowed_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"config/keep.txt": "keep\n"})
            (repo / "config" / "local.test.json").write_text('{"secret": "local"}\n', encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=["Config/local.test.json"],
                explicit=True,
            )
            wt = root / "wt-case-1"
            git_ops.create_worktree(repo, wt, "feat/case-1", "main", worktree_settings=settings)
            try:
                self.assertEqual(git_ops.list_changed_files(wt, base_ref="main"), [])
                self.assertEqual(git_ops.list_uncommitted_files(wt), [])
                self.assertFalse(
                    git_ops.commit_worktree_changes(wt, "should not commit preset", base_ref="main", allowed_paths=[])
                )

                (wt / "config" / "keep.txt").write_text("keep-updated\n", encoding="utf-8")
                self.assertTrue(
                    git_ops.commit_worktree_changes(wt, "update keep only", base_ref="main", allowed_paths=[])
                )
                committed = subprocess.run(
                    ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
                    cwd=wt, capture_output=True, text=True, check=True,
                ).stdout.split()
                self.assertEqual(committed, ["config/keep.txt"])
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-1", force=True, worktree_settings=settings)

    def test_copy_file_case_mismatch_is_not_flagged_or_deleted_under_narrow_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"config/keep.txt": "keep\n", "src/app.py": "x = 1\n"})
            (repo / "config" / "local.test.json").write_text('{"secret": "local"}\n', encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=["Config/local.test.json"],
                explicit=True,
            )
            wt = root / "wt-case-2"
            git_ops.create_worktree(repo, wt, "feat/case-2", "main", worktree_settings=settings)
            try:
                wl = git_ops.check_path_whitelist(wt, ["src/**"], base_ref="main")
                self.assertTrue(wl.ok, f"Unexpected violations: {wl.violations}")
                self.assertEqual(wl.violations, [])

                git_ops.revert_disallowed_files(wt, ["config/local.test.json"], base_ref="main")
                self.assertEqual(
                    (wt / "config" / "local.test.json").read_text(encoding="utf-8"),
                    '{"secret": "local"}\n',
                )
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-2", force=True, worktree_settings=settings)

    def test_renamed_or_force_staged_copy_file_variant_is_detected_and_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"src/app.py": "x = 1\n"})
            (repo / ".env.local").write_text("API_KEY=secret\n", encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=[".env.local"],
                explicit=True,
            )
            wt = root / "wt-case-3"
            git_ops.create_worktree(repo, wt, "feat/case-3", "main", worktree_settings=settings)
            try:
                (wt / ".env.local").rename(wt / ".ENV.LOCAL")
                self.assertFalse(
                    git_ops.commit_worktree_changes(wt, "must not commit renamed preset", base_ref="main", allowed_paths=[])
                )

                subprocess.run(["git", "add", "-f", ".ENV.LOCAL"], cwd=wt, check=True, capture_output=True)
                wl = git_ops.check_path_whitelist(wt, ["*"], base_ref="main")
                self.assertFalse(wl.ok)
                self.assertTrue(any(v.casefold() == ".env.local" for v in wl.violations), wl.violations)
                self.assertFalse(
                    git_ops.commit_worktree_changes(wt, "must not commit staged preset", base_ref="main", allowed_paths=[])
                )

                git_ops.revert_disallowed_files(wt, wl.violations, base_ref="main")
                self.assertEqual((wt / ".env.local").read_text(encoding="utf-8"), "API_KEY=secret\n")
                self.assertEqual(git_ops.list_uncommitted_files(wt), [])
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-3", force=True, worktree_settings=settings)

    def test_shared_dir_case_mismatch_is_not_reported_as_link_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"web/package.json": "{}\n"})
            dep = repo / "web" / ".venv" / "Lib"
            dep.mkdir(parents=True)
            (dep / "marker.txt").write_text("keep\n", encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=["Web/.venv"],
                copy_files=[],
                explicit=True,
            )
            wt = root / "wt-case-4"
            git_ops.create_worktree(repo, wt, "feat/case-4", "main", worktree_settings=settings)
            try:
                self.assertEqual(git_ops._scan_worktree_link_escapes(wt), set())
                self.assertEqual(git_ops.list_changed_files(wt, base_ref="main"), [])
                self.assertEqual(git_ops.list_uncommitted_files(wt), [])
                wl = git_ops.check_path_whitelist(wt, ["src/**"], base_ref="main")
                self.assertTrue(wl.ok, f"Unexpected violations: {wl.violations}")
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-4", force=True, worktree_settings=settings)


if __name__ == "__main__":
    unittest.main()

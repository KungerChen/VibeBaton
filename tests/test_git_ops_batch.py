"""Regression tests for batched Git symlink checks and non-ASCII stash conflict paths."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vibebaton import git_ops


def _git(repo: Path, *args: str, input_text: str | None = None) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        input=input_text,
    ).stdout.strip()


def _is_symlink_inspection_call(args: list[str]) -> bool:
    if "ls-tree" in args or "cat-file" in args:
        return True
    return "ls-files" in args and "--stage" in args


def _stage_git_symlink(repo: Path, rel_path: str, target: str) -> None:
    blob_sha = _git(repo, "hash-object", "-w", "--stdin", input_text=target)
    _git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob_sha},{rel_path}")


class TestGitOpsBatch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        _git(self.repo, "config", "core.autocrlf", "false")
        (self.repo / "README.md").write_text("base\n", encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "init")

    def _create_many_files(self, count: int = 20) -> list[str]:
        src_dir = self.repo / "src"
        src_dir.mkdir(exist_ok=True)
        rel_paths: list[str] = []
        for idx in range(count):
            rel = f"src/file_{idx:02d}.txt"
            (self.repo / rel).write_text(f"content {idx}\n", encoding="utf-8")
            rel_paths.append(rel)
        return rel_paths

    def test_restore_stashed_changes_reports_unquoted_non_ascii_conflict_path(self) -> None:
        filename = "文档.md"
        doc = self.repo / filename
        doc.write_text("base\n", encoding="utf-8")
        _git(self.repo, "add", "--", filename)
        _git(self.repo, "commit", "-q", "-m", "add doc")

        doc.write_text("stashed change\n", encoding="utf-8")
        stashed = git_ops.stash_uncommitted_changes(self.repo, "non-ascii-conflict")
        assert stashed is not None

        doc.write_text("main change\n", encoding="utf-8")
        _git(self.repo, "add", "--", filename)
        _git(self.repo, "commit", "-q", "-m", "update doc on main")

        result = git_ops.restore_stashed_changes(self.repo, stashed["stash_sha"])
        self.assertFalse(result["ok"])
        self.assertFalse(result["restored"])
        self.assertEqual(result["conflicts"], [filename])

    def test_check_path_whitelist_batches_symlink_inspection_for_20_files(self) -> None:
        rel_paths = self._create_many_files(20)
        original = git_ops._run_git
        inspection_calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            if _is_symlink_inspection_call(args):
                inspection_calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            res = git_ops.check_path_whitelist(self.repo, ["src/**"])

        self.assertTrue(res.ok, res.violations)
        self.assertEqual(res.changed_files, sorted(rel_paths))
        self.assertLessEqual(len(inspection_calls), 2, inspection_calls)

    def test_commit_worktree_changes_batches_symlink_inspection_for_20_files(self) -> None:
        rel_paths = self._create_many_files(20)
        original = git_ops._run_git
        inspection_calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            if _is_symlink_inspection_call(args):
                inspection_calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            committed = git_ops.commit_worktree_changes(
                self.repo, "add 20 files", allowed_paths=["src/**"],
            )

        self.assertTrue(committed)
        self.assertLessEqual(len(inspection_calls), 2, inspection_calls)
        committed_files = _git(self.repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()
        self.assertEqual(sorted(committed_files), sorted(rel_paths))

    def test_batch_catches_staged_120000_escaping_symlink(self) -> None:
        self._create_many_files(5)
        _stage_git_symlink(self.repo, "src/escape_staged", "../../outside.txt")

        res = git_ops.check_path_whitelist(self.repo, ["src/**"])
        self.assertFalse(res.ok)
        self.assertIn("src/escape_staged", res.violations)

        committed = git_ops.commit_worktree_changes(
            self.repo, "commit safe files only", allowed_paths=["src/**"],
        )
        self.assertTrue(committed)
        committed_files = _git(self.repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()
        self.assertNotIn("src/escape_staged", committed_files)
        self.assertEqual(len(committed_files), 5)

    def test_batch_catches_committed_120000_escaping_symlink(self) -> None:
        _stage_git_symlink(self.repo, "src/escape_head", "../../outside.txt")
        _git(self.repo, "commit", "-q", "-m", "commit escaping symlink")

        escaped = git_ops._paths_with_symlink_or_reparse_escape(
            self.repo, ["README.md", "src/escape_head"],
        )
        self.assertEqual(escaped, {"src/escape_head"})

    def test_batch_catches_in_worktree_escaping_link(self) -> None:
        self._create_many_files(5)
        outside_dir = self.tmp / "outside"
        outside_dir.mkdir()
        (outside_dir / "secret.txt").write_text("secret\n", encoding="utf-8")

        link_path = self.repo / "src" / "escape_dir"
        created_real_link = False
        try:
            os.symlink(outside_dir, link_path, target_is_directory=True)
            created_real_link = True
        except OSError:
            if sys.platform == "win32":
                proc = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link_path), str(outside_dir)],
                    capture_output=True,
                    check=False,
                )
                created_real_link = proc.returncode == 0
        if not created_real_link:
            self.skipTest("Could not create symlink or junction in test environment")

        try:
            res = git_ops.check_path_whitelist(self.repo, ["src/**"])
            self.assertFalse(res.ok)
            self.assertIn("src/escape_dir", res.violations)
        finally:
            git_ops._safe_remove_entry(link_path)

    def test_batch_handles_unborn_head_gracefully(self) -> None:
        unborn = self.tmp / "unborn"
        unborn.mkdir()
        _git(unborn, "init", "-q", "-b", "main")
        (unborn / "ok.txt").write_text("ok\n", encoding="utf-8")
        _git(unborn, "add", "ok.txt")
        _stage_git_symlink(unborn, "bad_link", "../outside.txt")

        escaped = git_ops._paths_with_symlink_or_reparse_escape(unborn, ["ok.txt", "bad_link"])
        self.assertEqual(escaped, {"bad_link"})

    def test_chunk_git_paths_respects_limits(self) -> None:
        many = [f"f_{i:04d}.txt" for i in range(450)]
        chunks = git_ops._chunk_git_paths(many)
        self.assertEqual(len(chunks), 3)
        self.assertEqual([len(c) for c in chunks], [200, 200, 50])

        long_paths = [f"{'a' * 5000}_{i}.txt" for i in range(5)]
        long_chunks = git_ops._chunk_git_paths(long_paths)
        self.assertGreater(len(long_chunks), 1)
        for chunk in long_chunks:
            self.assertLessEqual(sum(len(p) + 1 for p in chunk), git_ops._GIT_SYMLINK_BATCH_MAX_CHARS)


if __name__ == "__main__":
    unittest.main()

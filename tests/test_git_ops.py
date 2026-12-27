"""Focused unit tests for git_ops fast-path caches and ref-precedence contracts."""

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


class TestGitOpsFastPaths(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        _git(self.repo, "config", "core.autocrlf", "false")
        (self.repo / "a.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "a.txt")
        _git(self.repo, "commit", "-q", "-m", "c1")
        self.c1 = _git(self.repo, "rev-parse", "HEAD")

        (self.repo / "a.txt").write_text("v2\n", encoding="utf-8")
        _git(self.repo, "add", "a.txt")
        _git(self.repo, "commit", "-q", "-m", "c2")
        self.c2 = _git(self.repo, "rev-parse", "HEAD")

    def test_resolve_dot_git_fast_bails_on_object_dir_env_overrides(self) -> None:
        self.assertIsNotNone(git_ops._resolve_dot_git_fast(self.repo))
        for key in ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            with self.subTest(env_var=key):
                with patch.dict(os.environ, {key: str(self.tmp)}, clear=False):
                    self.assertIsNone(git_ops._resolve_dot_git_fast(self.repo))

    def test_resolve_ref_sha_verified_commits_and_40hex_branch_precedence(self) -> None:
        # Warm _VERIFIED_COMMITS for c1 and c2.
        self.assertEqual(git_ops.resolve_ref_sha(self.repo, self.c1), self.c1)
        self.assertEqual(git_ops.resolve_ref_sha(self.repo, self.c2), self.c2)

        calls: list[list[str]] = []
        original = git_ops._run_git

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            # Warm cache hits: 0 git calls for raw SHA, HEAD, refs/heads/main, and main.
            self.assertEqual(git_ops.resolve_ref_sha(self.repo, self.c2), self.c2)
            self.assertEqual(git_ops.resolve_ref_sha(self.repo, "HEAD"), self.c2)
            self.assertEqual(git_ops.resolve_ref_sha(self.repo, "refs/heads/main"), self.c2)
            self.assertEqual(git_ops.resolve_ref_sha(self.repo, "main"), self.c2)
            self.assertEqual(calls, [])

            # Creating a local branch named after c2 pointing to c1 MUST take precedence over raw c2.
            _git(self.repo, "update-ref", f"refs/heads/{self.c2}", self.c1)
            self.assertEqual(git_ops.resolve_ref_sha(self.repo, self.c2), self.c1)
            self.assertEqual(calls, [])

            # Packed-refs local branch named after c2 must also take precedence over raw c2.
            _git(self.repo, "pack-refs", "--all")
            self.assertEqual(git_ops.resolve_ref_sha(self.repo, self.c2), self.c1)
            self.assertGreaterEqual(len(calls), 1)

            # Removing the branch restores raw commit SHA resolution with 0 git calls.
            _git(self.repo, "update-ref", "-d", f"refs/heads/{self.c2}")
            calls.clear()
            self.assertEqual(git_ops.resolve_ref_sha(self.repo, self.c2), self.c2)
            self.assertEqual(calls, [])

    def test_head_tree_symlinks_cache_avoids_repeat_ls_tree_and_catches_escapes(self) -> None:
        original = git_ops._run_git
        ls_tree_calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            if "ls-tree" in args:
                ls_tree_calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        wt_resolved = self.repo.resolve()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertEqual(git_ops._git_symlink_escapes_batch(self.repo, wt_resolved, ["a.txt"]), set())
            self.assertEqual(len(ls_tree_calls), 1)
            # Second call on same HEAD hits _HEAD_TREE_SYMLINKS with 0 ls-tree calls.
            self.assertEqual(git_ops._git_symlink_escapes_batch(self.repo, wt_resolved, ["a.txt"]), set())
            self.assertEqual(len(ls_tree_calls), 1)

            # Commit an escaping 120000 symlink -> new HEAD populates cache and detects escape.
            blob_sha = _git(self.repo, "hash-object", "-w", "--stdin", input_text="../../outside.txt")
            _git(self.repo, "update-index", "--add", "--cacheinfo", f"120000,{blob_sha},dir/escape")
            _git(self.repo, "commit", "-q", "-m", "add escaping symlink")
            escaped1 = git_ops._git_symlink_escapes_batch(self.repo, wt_resolved, ["a.txt", "dir/escape"])
            self.assertEqual(escaped1, {"dir/escape"})
            self.assertEqual(len(ls_tree_calls), 2)

            # Repeat call on the new HEAD hits cache (no new ls-tree) and still detects escape.
            escaped2 = git_ops._git_symlink_escapes_batch(self.repo, wt_resolved, ["a.txt", "dir/escape"])
            self.assertEqual(escaped2, {"dir/escape"})
            self.assertEqual(len(ls_tree_calls), 2)

    def test_audit_base_fast_path_skips_merge_base_when_equal_to_head(self) -> None:
        # Warm _VERIFIED_COMMITS for c2.
        self.assertEqual(git_ops.resolve_ref_sha(self.repo, "main"), self.c2)

        original = git_ops._run_git
        merge_base_calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            if "merge-base" in args:
                merge_base_calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertEqual(git_ops._audit_base(self.repo, "main"), self.c2)
            self.assertEqual(merge_base_calls, [])

            # When base_ref differs from HEAD, fall back to git merge-base.
            self.assertEqual(git_ops._audit_base(self.repo, self.c1), self.c1)
            self.assertEqual(len(merge_base_calls), 1)


if __name__ == "__main__":
    unittest.main()

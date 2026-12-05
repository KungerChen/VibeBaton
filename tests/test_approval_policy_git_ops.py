"""Real Git examples for merge-conflict classification under approval policies.

Work record 20261205-m3-t03-approval-policy-git.
Scope: M3-T03's allowed paths, on the isolated M3-T03 worktree.
Implemented conflict classification for the merge paths used when
auto_resolve_merge_conflicts is False or max_conflict_resolve_attempts is 0:
a real conflicting merge raises MergeConflictError with the exact file list and
leaves no in-progress merge behind. Clean merges and successful auto-resolution
keep their previous behavior. merge_branch_into also passes
--no-rerere-autoupdate when no failure handler is attached, so a recorded rerere
resolution cannot empty the conflict list and downgrade the error to GitError; a
regression test replays a recorded conflict.
Verification: the required command could not start because the sandbox could not
grant write access to this worktree (SetNamedSecurityInfoW, Win32 5); unittest
never ran in this session.
Status: pending external verification and user acceptance.
Rollback reference: the diff to src/vibebaton/git_ops.py and this test file. No
commit was created. Project LOG/LOG-INDEX updates are outside the whitelist.
"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock

from tests.lineage_fixtures import LineageFixture
from vibebaton import git_ops


class ApprovalPolicyMergeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = LineageFixture()
        self.addCleanup(self.fixture.cleanup)
        self.repo = self.fixture.repo
        self.worktree_root = self.fixture.root / "integration worktrees"
        self.worktree_root.mkdir()
        self.file = "shared.txt"
        self.base = "base\n"
        self.ours = "target edit\n"
        self.theirs = "source edit\n"
        self.source = "baton/approval-source"
        self.target = "baton/approval-target"
        self.message = "Merge approval source"
        self.fixture.add_commit(self.file, self.base, "Add shared base")
        self.fixture.git("checkout", "-b", self.target)
        self.target_head = self.fixture.add_commit(self.file, self.ours, "Target edit")
        self.fixture.git("checkout", "-b", self.source, "main")
        self.fixture.add_commit(self.file, self.theirs, "Source edit")
        self.fixture.git("checkout", "main")

    def git(self, *args: str) -> str:
        return self.fixture.git(*args)

    def assert_conflict_reported(self, error: git_ops.MergeConflictError) -> None:
        self.assertIsInstance(error, git_ops.GitError)
        self.assertEqual(error.source_branch, self.source)
        self.assertEqual(error.target_branch, self.target)
        self.assertEqual(error.conflicted_files, [self.file])
        self.assertIn(self.file, str(error))

    def assert_merge_cleanup(self) -> None:
        self.assertEqual(self.git("branch", "--show-current"), "main")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertFalse((self.repo / ".git" / "MERGE_HEAD").exists())
        self.assertEqual(self.git("rev-parse", self.target), self.target_head)
        self.assertEqual((self.repo / self.file).read_text(encoding="utf-8"), self.base)
        worktrees = self.git("worktree", "list", "--porcelain").splitlines()
        self.assertEqual(sum(line.startswith("worktree ") for line in worktrees), 1)
        self.assertEqual(list(self.worktree_root.iterdir()), [])

    def git_result(self, worktree: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=worktree, env=self.fixture._git_env,
            capture_output=True, text=True, encoding="utf-8", check=False,
        )

    def record_conflict_resolution(self) -> None:
        """Record a hand resolution so rerere.autoupdate replays it on the next merge."""
        self.git("config", "rerere.enabled", "true")
        self.git("config", "rerere.autoupdate", "true")
        resolution_worktree = self.fixture.root / "rerere resolution"
        self.git("worktree", "add", "--detach", str(resolution_worktree), self.target)
        try:
            conflict = self.git_result(resolution_worktree, "merge", "--", self.source)
            self.assertEqual(conflict.returncode, 1, conflict.stderr or conflict.stdout)
            (resolution_worktree / self.file).write_text(self.ours + self.theirs, encoding="utf-8")
            self.git("-C", str(resolution_worktree), "add", "--", self.file)
            self.git("-C", str(resolution_worktree), "rerere")
        finally:
            self.git_result(resolution_worktree, "merge", "--abort")
            self.git("worktree", "remove", "--force", str(resolution_worktree))

    def assert_rerere_autoupdate_replays(self) -> None:
        verify_worktree = self.fixture.root / "rerere verify"
        self.git("worktree", "add", "--detach", str(verify_worktree), self.target)
        try:
            merged = self.git_result(verify_worktree, "merge", "--squash", "--", self.source)
            self.assertEqual(merged.returncode, 1, merged.stderr or merged.stdout)
            self.assertEqual(
                self.git("-C", str(verify_worktree), "diff", "--name-only", "--diff-filter=U"), "",
            )
        finally:
            self.git("worktree", "remove", "--force", str(verify_worktree))

    def test_merge_branch_into_with_rerere_autoupdate_raises_merge_conflict(self) -> None:
        self.record_conflict_resolution()
        self.assert_rerere_autoupdate_replays()

        with self.assertRaises(git_ops.MergeConflictError) as raised:
            git_ops.merge_branch_into(
                self.repo, self.source, self.target, self.message, self.worktree_root,
            )

        self.assert_conflict_reported(raised.exception)
        self.assert_merge_cleanup()

    def test_merge_branch_into_raises_merge_conflict_when_auto_resolve_is_disabled(self) -> None:
        with self.assertRaises(git_ops.MergeConflictError) as raised:
            git_ops.merge_branch_into(
                self.repo, self.source, self.target, self.message, self.worktree_root,
            )

        self.assert_conflict_reported(raised.exception)
        self.assert_merge_cleanup()

    def test_merge_branch_with_resolver_raises_merge_conflict_at_zero_attempts(self) -> None:
        resolver = Mock(return_value=True)
        with self.assertRaises(git_ops.MergeConflictError) as raised:
            git_ops.merge_branch_with_resolver(
                self.repo, self.source, self.target, self.message, self.worktree_root,
                resolver=resolver, max_attempts=0,
            )

        self.assert_conflict_reported(raised.exception)
        resolver.assert_not_called()
        self.assert_merge_cleanup()

    def test_clean_merge_still_advances_the_target(self) -> None:
        self.git("checkout", "-b", "clean-source", "main")
        self.fixture.add_commit("notes.txt", "Release notes\n", "Add release notes")
        self.git("checkout", "main")

        git_ops.merge_branch_into(
            self.repo, "clean-source", self.target, self.message, self.worktree_root,
        )

        self.assertNotEqual(self.git("rev-parse", self.target), self.target_head)
        self.assertEqual(self.git("show", f"{self.target}:notes.txt"), "Release notes")
        self.assertEqual(self.git("show", f"{self.target}:{self.file}"), self.ours.strip())
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(list(self.worktree_root.iterdir()), [])

    def test_auto_resolution_still_merges_both_edits(self) -> None:
        resolved = "target edit\nsource edit\n"

        def resolver(worktree: Path, files: list[str], context: str) -> bool:
            self.assertEqual(files, [self.file])
            self.assertIn("target edit", context)
            self.assertIn("source edit", context)
            (worktree / files[0]).write_text(resolved, encoding="utf-8")
            return True

        result = git_ops.merge_branch_with_resolver(
            self.repo, self.source, self.target, self.message, self.worktree_root,
            resolver=resolver, gate_checker=lambda worktree: True,
        )

        self.assertEqual(result, {"merged": True, "conflicts": [self.file], "resolved_by_ai": True})
        self.assertEqual(self.git("show", f"{self.target}:{self.file}"), "target edit\nsource edit")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(list(self.worktree_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()

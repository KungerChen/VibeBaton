"""A stash created or restored by approval is identified by its object, not by its stack position."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vibebaton import git_ops


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


class TestStashIdentity(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        _git(self.repo, "config", "core.autocrlf", "false")
        (self.repo / "draft.txt").write_text("base\n", encoding="utf-8")
        (self.repo / "other.txt").write_text("base\n", encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "base")

    def external_stash(self) -> str:
        """Another Git process pushes its own draft onto the stash stack."""
        (self.repo / "other.txt").write_text("external draft\n", encoding="utf-8")
        _git(self.repo, "stash", "push", "-q", "-m", "external", "--", "other.txt")
        return _git(self.repo, "rev-parse", "stash@{0}")

    def stash_shas(self) -> list[str]:
        listed = _git(self.repo, "stash", "list", "--format=%H")
        return listed.splitlines() if listed else []

    def interleave_after(self, matches: Any, action: Any) -> Any:
        """Run ``action`` once, right after the first git call for which ``matches(args)`` holds."""
        original = git_ops._run_git
        state: dict[str, Any] = {}

        def run(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            result = original(repo, args, *rest, **kwargs)
            if "done" not in state and matches(args):
                state["done"] = True
                state["value"] = action()
            return result

        return patch.object(git_ops, "_run_git", side_effect=run), state

    def test_creation_records_its_own_stash_when_another_is_pushed_after_it(self) -> None:
        (self.repo / "draft.txt").write_text("approval draft\n", encoding="utf-8")
        interleave, state = self.interleave_after(lambda args: args[:2] == ["stash", "push"], self.external_stash)
        with interleave:
            stashed = git_ops.stash_uncommitted_changes(self.repo, "vibebaton-approve-run")
        assert stashed is not None
        self.assertNotEqual(stashed["stash_sha"], state["value"])
        self.assertEqual(_git(self.repo, "show", f"{stashed['stash_sha']}:draft.txt"), "approval draft")

    def test_index_only_draft_survives_worktree_reverted_to_head(self) -> None:
        draft = self.repo / "draft.txt"
        original = draft.read_bytes()
        draft.write_bytes(b"staged draft\n")
        _git(self.repo, "add", "draft.txt")
        staged = _git(self.repo, "write-tree")
        draft.write_bytes(original)
        stash = git_ops.stash_uncommitted_changes(self.repo, "index-only")
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "")
        result = git_ops.restore_stashed_changes(self.repo, stash["stash_sha"])
        self.assertTrue(result["restored"], result)
        self.assertEqual(_git(self.repo, "write-tree"), staged)
        self.assertEqual(draft.read_bytes(), original)
        self.assertFalse(self.stash_shas())

    def test_restore_keeps_the_index_separate_from_working_and_untracked_files(self) -> None:
        draft = self.repo / "draft.txt"
        draft.write_bytes(b"staged A\n")
        (self.repo / "other.txt").write_bytes(b"only staged\n")
        _git(self.repo, "add", "draft.txt", "other.txt")
        original_tree = _git(self.repo, "write-tree")
        draft.write_bytes(b"working B\n")
        (self.repo / "new.txt").write_bytes(b"untracked\n")

        stashed = git_ops.stash_uncommitted_changes(self.repo, "approve")
        assert stashed is not None
        result = git_ops.restore_stashed_changes(self.repo, stashed["stash_sha"])

        self.assertTrue(result["restored"], result)
        self.assertEqual(_git(self.repo, "write-tree"), original_tree)
        self.assertEqual(draft.read_bytes(), b"working B\n")
        self.assertEqual((self.repo / "other.txt").read_bytes(), b"only staged\n")
        self.assertEqual((self.repo / "new.txt").read_bytes(), b"untracked\n")
        self.assertEqual(self.stash_shas(), [])

    def test_index_conflict_keeps_the_stash_and_its_snapshot(self) -> None:
        draft = self.repo / "draft.txt"
        draft.write_bytes(b"staged A\n")
        _git(self.repo, "add", "draft.txt")
        draft.write_bytes(b"working B\n")
        stashed = git_ops.stash_uncommitted_changes(self.repo, "approve")
        assert stashed is not None
        sha = stashed["stash_sha"]
        draft.write_bytes(b"new base\n")
        _git(self.repo, "commit", "-am", "changed base")

        result = git_ops.restore_stashed_changes(self.repo, sha)

        self.assertFalse(result["restored"])
        self.assertTrue(result["error"])
        self.assertEqual(self.stash_shas(), [sha])
        self.assertEqual(_git(self.repo, "show", f"{sha}^2:draft.txt"), "staged A")
        self.assertEqual(_git(self.repo, "show", ":draft.txt"), "new base")
        self.assertEqual((git_ops._stash_snapshot_dir(self.repo, sha) / "draft.txt").read_bytes(), b"working B\n")

    def test_restore_applies_and_drops_only_its_own_stash(self) -> None:
        (self.repo / "draft.txt").write_text("approval draft\n", encoding="utf-8")
        stashed = git_ops.stash_uncommitted_changes(self.repo, "vibebaton-approve-run")
        assert stashed is not None
        interleave, state = self.interleave_after(lambda args: args[:2] == ["stash", "list"], self.external_stash)
        with interleave:
            result = git_ops.restore_stashed_changes(self.repo, stashed["stash_sha"])
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.repo / "draft.txt").read_text(encoding="utf-8"), "approval draft\n")
        self.assertEqual((self.repo / "other.txt").read_text(encoding="utf-8"), "base\n")
        self.assertEqual(self.stash_shas(), [state["value"]])

    def test_drop_keeps_both_drafts_when_the_stack_moves_before_the_drop(self) -> None:
        (self.repo / "draft.txt").write_text("approval draft\n", encoding="utf-8")
        stashed = git_ops.stash_uncommitted_changes(self.repo, "vibebaton-approve-run")
        assert stashed is not None
        listings = []

        def second_listing(args: list[str]) -> bool:
            if args[:2] == ["stash", "list"]:
                listings.append(args)
            return len(listings) == 2

        interleave, state = self.interleave_after(second_listing, self.external_stash)
        with interleave:
            result = git_ops.restore_stashed_changes(self.repo, stashed["stash_sha"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result.get("stash_kept"), stashed["stash_sha"])
        self.assertEqual(sorted(self.stash_shas()), sorted([stashed["stash_sha"], state["value"]]))
        subjects = _git(self.repo, "stash", "list", "--format=%H %gs").splitlines()
        self.assertIn(f"{state['value']} On main: external", subjects)
        self.assertEqual((self.repo / "draft.txt").read_text(encoding="utf-8"), "approval draft\n")

    def test_restore_still_pops_a_stash_by_sha_prefix(self) -> None:
        (self.repo / "draft.txt").write_text("approval draft\n", encoding="utf-8")
        stashed = git_ops.stash_uncommitted_changes(self.repo, "vibebaton-approve-run")
        assert stashed is not None
        result = git_ops.restore_stashed_changes(self.repo, stashed["stash_sha"][:12])
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.stash_shas(), [])
        self.assertEqual((self.repo / "draft.txt").read_text(encoding="utf-8"), "approval draft\n")


if __name__ == "__main__":
    unittest.main()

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

from vibebaton import evidence, git_ops
from vibebaton.review_repair import Candidate, MergeIntent, MergePath, NodeKey
from vibebaton.schemas import SchemaValidationError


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

    def test_preset_meta_path_fast_path_and_fallbacks(self) -> None:
        wt = self.tmp / "wt_linked"
        _git(self.repo, "worktree", "add", "-q", "-b", "wt-branch", str(wt), "HEAD")
        expected_main = (self.repo / _git(self.repo, "rev-parse", "--git-path", git_ops._PRESET_META_FILE)).resolve()
        raw_wt = Path(_git(wt, "rev-parse", "--git-path", git_ops._PRESET_META_FILE))
        expected_wt = (raw_wt if raw_wt.is_absolute() else wt / raw_wt).resolve()

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertEqual(git_ops._preset_meta_path(self.repo), expected_main)
            self.assertEqual(git_ops._preset_meta_path(wt), expected_wt)
        self.assertEqual(calls, [], f"Expected 0 git calls on fast path, got {calls}")

        # Subdirectory must fall back to git rev-parse --git-path.
        sub = self.repo / "sub"
        sub.mkdir()
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertEqual(git_ops._preset_meta_path(sub), expected_main)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ["rev-parse", "--git-path"])

        # Explicit GIT_DIR env var must bypass fast path and fall back to git.
        calls.clear()
        with patch.dict(os.environ, {"GIT_DIR": str(self.repo / ".git")}), patch.object(
            git_ops, "_run_git", side_effect=spy,
        ):
            self.assertEqual(git_ops._preset_meta_path(self.repo), expected_main)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ["rev-parse", "--git-path"])

    def test_repair_dirty_skips_ignored_baton_scan_when_absent_and_detects_when_present(self) -> None:
        (self.repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
        _git(self.repo, "add", ".gitignore")
        _git(self.repo, "commit", "-q", "-m", "ignore baton")

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertEqual(git_ops._repair_dirty(self.repo), [])
        self.assertFalse(any("--ignored" in c for c in calls), calls)

        # Once .baton exists, ignored .baton files must be detected.
        baton_dir = self.repo / ".baton"
        baton_dir.mkdir()
        (baton_dir / "state.json").write_text("{}\n", encoding="utf-8")
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            dirty = git_ops._repair_dirty(self.repo)
        self.assertEqual(dirty, [".baton/state.json"])
        self.assertTrue(any("--ignored" in c for c in calls), calls)

    def _make_candidate(self) -> Candidate:
        base_sha = _git(self.repo, "rev-parse", "HEAD")
        (self.repo / "work.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "work.txt")
        _git(self.repo, "commit", "-q", "-m", "work")
        cand_sha = _git(self.repo, "rev-parse", "HEAD")
        tree_sha = _git(self.repo, "rev-parse", "HEAD^{tree}")
        return Candidate(
            node=NodeKey("run-1", "task", "T1"),
            cycle=0,
            candidate_id="cand-1",
            base_sha=base_sha,
            candidate_sha=cand_sha,
            tree_sha=tree_sha,
        )

    def test_check_sealed_and_gate_candidate_batching_and_errors(self) -> None:
        cand = self._make_candidate()
        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            attachment = git_ops.check_sealed_candidate(self.repo, cand)
        self.assertEqual(attachment, "refs/heads/main")
        rev_parse_calls = [c for c in calls if c and c[0] == "rev-parse"]
        self.assertEqual(len(rev_parse_calls), 1, rev_parse_calls)
        self.assertFalse(any(c and c[0] == "diff" for c in calls), calls)

        # check_gate_candidate should not run an extra repair_checkout rev-parse or repeat merge-base.
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            digest = evidence.check_gate_candidate(cand, self.repo)
        self.assertEqual(len(digest), 64)
        gate_rev_parse = [c for c in calls if c and c[0] == "rev-parse"]
        self.assertEqual(len(gate_rev_parse), 1, gate_rev_parse)
        self.assertFalse(any(c and c[0] == "merge-base" for c in calls), calls)

        # Detached HEAD at candidate SHA returns "HEAD".
        _git(self.repo, "checkout", "-q", "--detach", cand.candidate_sha)
        self.assertEqual(git_ops.check_sealed_candidate(self.repo, cand), "HEAD")
        _git(self.repo, "checkout", "-q", "main")

        # Subdirectory preserves "Expected repair worktree root".
        sub = self.repo / "subdir"
        sub.mkdir()
        with self.assertRaisesRegex(git_ops.GitError, "Expected repair worktree root"):
            git_ops.check_sealed_candidate(sub, cand)

        # Invalid SHA preserves "Invalid repair object name".
        bad_sha_cand = Candidate(cand.node, 0, "cand-bad", cand.base_sha, "not-a-sha", cand.tree_sha)
        with self.assertRaisesRegex(git_ops.GitError, "Invalid repair object name"):
            git_ops.check_sealed_candidate(self.repo, bad_sha_cand)

        # Tree mismatch preserves "Repair candidate tree mismatch".
        bad_tree_cand = Candidate(cand.node, 0, "cand-tree", cand.base_sha, cand.candidate_sha, "0" * 40)
        with self.assertRaisesRegex(git_ops.GitError, "Repair candidate tree mismatch"):
            git_ops.check_sealed_candidate(self.repo, bad_tree_cand)

        # Dirty worktree raises GitError in check_sealed_candidate and SchemaValidationError in check_gate_candidate.
        (self.repo / "work.txt").write_text("dirty\n", encoding="utf-8")
        with self.assertRaisesRegex(git_ops.GitError, "Candidate changed in HEAD, index or worktree"):
            git_ops.check_sealed_candidate(self.repo, cand)
        with self.assertRaises(SchemaValidationError):
            evidence.check_gate_candidate(cand, self.repo)

    def test_read_merge_facts_and_check_merge_refs_batching(self) -> None:
        base_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feature")
        (self.repo / "feat.txt").write_text("feat\n", encoding="utf-8")
        _git(self.repo, "add", "feat.txt")
        _git(self.repo, "commit", "-q", "-m", "feat")
        feat_sha = _git(self.repo, "rev-parse", "HEAD")
        feat_tree = _git(self.repo, "rev-parse", "HEAD^{tree}")
        cand = Candidate(
            node=NodeKey("run-1", "task", "T1"),
            cycle=0,
            candidate_id="cand-merge",
            base_sha=base_sha,
            candidate_sha=feat_sha,
            tree_sha=feat_tree,
        )
        intent = MergeIntent(
            path=MergePath.TASK,
            candidate=cand,
            source_ref="refs/heads/feature",
            source_sha=feat_sha,
            target_ref="refs/heads/main",
            target_before=base_sha,
            expected_tree=feat_tree,
        )

        # Pending merge returns None.
        self.assertIsNone(git_ops.read_merge_facts(self.repo, intent))

        # Write receipt + advance target.
        receipt_ref = git_ops._merge_receipt(intent)
        _git(self.repo, "update-ref", receipt_ref, feat_sha)
        _git(self.repo, "update-ref", "refs/heads/main", feat_sha)

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            facts = git_ops.read_merge_facts(self.repo, intent)
        assert facts is not None
        self.assertEqual(facts.result_sha, feat_sha)
        self.assertEqual(facts.target_sha, feat_sha)
        self.assertEqual(facts.target_tree, feat_tree)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0][0], "for-each-ref", calls)

        # allow_descendant=True when target advanced past receipt runs for-each-ref + merge-base.
        _git(self.repo, "checkout", "-q", "main")
        (self.repo / "next.txt").write_text("next\n", encoding="utf-8")
        _git(self.repo, "add", "next.txt")
        _git(self.repo, "commit", "-q", "-m", "next")
        next_sha = _git(self.repo, "rev-parse", "HEAD")
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            desc_facts = git_ops.read_merge_facts(self.repo, intent, allow_descendant=True)
        assert desc_facts is not None
        self.assertEqual(desc_facts.result_sha, feat_sha)
        self.assertEqual(desc_facts.target_sha, next_sha)
        self.assertEqual([c[0] for c in calls], ["for-each-ref", "merge-base"])
        with self.assertRaisesRegex(git_ops.GitError, "Merge receipt and current target disagree"):
            git_ops.read_merge_facts(self.repo, intent, allow_descendant=False)
        _git(self.repo, "update-ref", "refs/heads/main", feat_sha)

        # Missing receipt with moved target must raise GitError.
        _git(self.repo, "update-ref", "-d", receipt_ref)
        with self.assertRaisesRegex(git_ops.GitError, "Merge receipt and current target disagree"):
            git_ops.read_merge_facts(self.repo, intent)
        _git(self.repo, "update-ref", receipt_ref, feat_sha)

        # Symref (both live and dangling) must still be rejected by _check_merge_refs.
        _git(self.repo, "symbolic-ref", "refs/heads/sym-live", "refs/heads/main")
        _git(self.repo, "symbolic-ref", "refs/heads/sym-dangling", "refs/heads/does-not-exist")
        with self.assertRaisesRegex(git_ops.GitError, "Indirect merge branch"):
            git_ops._check_merge_refs(self.repo, "refs/heads/sym-live", "refs/heads/main")
        with self.assertRaisesRegex(git_ops.GitError, "Indirect merge branch"):
            git_ops._check_merge_refs(self.repo, "refs/heads/sym-dangling", "refs/heads/main")
        # Missing ref (not a symref) must not raise.
        git_ops._check_merge_refs(self.repo, "refs/heads/nonexistent-branch", "refs/heads/main")

    def test_repair_dirty_combines_ls_files_and_handles_hidden_and_embedded(self) -> None:
        (self.repo / "untracked.txt").write_text("u\n", encoding="utf-8")
        embedded = self.repo / "embedded"
        embedded.mkdir()
        _git(embedded, "init", "-q", "-b", "main")
        (embedded / "nested.txt").write_text("x\n", encoding="utf-8")

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            dirty = git_ops._repair_dirty(self.repo)
        self.assertEqual(dirty, ["embedded/", "untracked.txt"])
        ls_calls = [c for c in calls if c and c[0] == "ls-files"]
        self.assertEqual(len(ls_calls), 1, ls_calls)
        self.assertFalse(any(c and c[0] == "diff" for c in calls), calls)

        # Modified and deleted tracked files trigger git diff and are reported.
        (self.repo / "README.md").write_text("modified\n", encoding="utf-8")
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            dirty_mod = git_ops._repair_dirty(self.repo)
        self.assertEqual(dirty_mod, ["README.md", "embedded/", "untracked.txt"])
        self.assertEqual(sum(1 for c in calls if c and c[0] == "diff"), 1, calls)

        (self.repo / "README.md").unlink()
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            dirty_del = git_ops._repair_dirty(self.repo)
        self.assertEqual(dirty_del, ["README.md", "embedded/", "untracked.txt"])
        self.assertEqual(sum(1 for c in calls if c and c[0] == "diff"), 1, calls)
        _git(self.repo, "checkout", "--", "README.md")

        # Skip-worktree and assume-unchanged entries must still raise GitError.
        _git(self.repo, "update-index", "--skip-worktree", "README.md")
        try:
            with self.assertRaisesRegex(git_ops.GitError, "Cannot verify hidden repair index entry: README.md"):
                git_ops._repair_dirty(self.repo)
        finally:
            _git(self.repo, "update-index", "--no-skip-worktree", "README.md")

        _git(self.repo, "update-index", "--assume-unchanged", "README.md")
        try:
            with self.assertRaisesRegex(git_ops.GitError, "Cannot verify hidden repair index entry: README.md"):
                git_ops._repair_dirty(self.repo)
        finally:
            _git(self.repo, "update-index", "--no-assume-unchanged", "README.md")

    def test_list_changed_files_drops_redundant_ls_files_and_preserves_edge_cases(self) -> None:
        (self.repo / "untracked.txt").write_text("u\n", encoding="utf-8")
        (self.repo / "staged_deleted.txt").write_text("ad\n", encoding="utf-8")
        _git(self.repo, "add", "staged_deleted.txt")
        (self.repo / "staged_deleted.txt").unlink()
        (self.repo / "staged_modified.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "staged_modified.txt")
        (self.repo / "staged_modified.txt").write_text("v2\n", encoding="utf-8")
        (self.repo / "README.md").write_text("v2\n", encoding="utf-8")
        _git(self.repo, "add", "README.md")
        (self.repo / "README.md").write_text("base\n", encoding="utf-8")
        embedded = self.repo / "embedded"
        embedded.mkdir()
        _git(embedded, "init", "-q", "-b", "main")
        (embedded / "x.txt").write_text("x\n", encoding="utf-8")

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            changed = git_ops.list_changed_files(self.repo)
        self.assertEqual(
            changed,
            ["README.md", "embedded", "staged_deleted.txt", "staged_modified.txt", "untracked.txt"],
        )
        self.assertFalse(any(c and c[0] == "ls-files" for c in calls), calls)

        # Unborn HEAD and invalid base_ref must still raise GitError.
        unborn = self.tmp / "unborn_changed"
        unborn.mkdir()
        _git(unborn, "init", "-q", "-b", "main")
        with self.assertRaises(git_ops.GitError):
            git_ops.list_changed_files(unborn)
        with self.assertRaises(git_ops.GitError):
            git_ops.list_changed_files(self.repo, base_ref="nonexistent-ref")

    def test_commit_worktree_changes_uses_single_status_and_skips_redundant_cached_diff(self) -> None:
        (self.repo / "keep.txt").write_text("v1\n", encoding="utf-8")
        (self.repo / "del.txt").write_text("gone\n", encoding="utf-8")
        _git(self.repo, "add", "keep.txt", "del.txt")
        _git(self.repo, "commit", "-q", "-m", "add files")

        (self.repo / "keep.txt").write_text("v2\n", encoding="utf-8")
        (self.repo / "del.txt").unlink()
        (self.repo / "new.txt").write_text("new\n", encoding="utf-8")
        (self.repo / "staged_only.txt").write_text("s\n", encoding="utf-8")
        _git(self.repo, "add", "staged_only.txt")
        embedded = self.repo / "embedded"
        embedded.mkdir()
        _git(embedded, "init", "-q", "-b", "main")
        (embedded / "x.txt").write_text("x\n", encoding="utf-8")

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            committed = git_ops.commit_worktree_changes(self.repo, "batch commit")
        self.assertTrue(committed)
        self.assertEqual(sum(1 for c in calls if c and c[0] == "status"), 1, calls)
        self.assertFalse(any(c and c[0] == "ls-files" and "--others" in c for c in calls), calls)
        diff_calls = [c for c in calls if c and c[0] == "diff"]
        self.assertEqual(len(diff_calls), 1, diff_calls)
        committed_files = sorted(
            _git(self.repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()
        )
        self.assertEqual(committed_files, ["del.txt", "keep.txt", "new.txt", "staged_only.txt"])

        # Clean worktree with base_ref="HEAD" returns False without extra cached diff.
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertFalse(git_ops.commit_worktree_changes(self.repo, "noop"))
        diff_calls = [c for c in calls if c and c[0] == "diff"]
        self.assertEqual(len(diff_calls), 1, diff_calls)

    def test_merge_branch_into_batches_head_inspect_and_skips_redundant_checks(self) -> None:
        base_sha = _git(self.repo, "rev-parse", "HEAD")
        src_wt = self.tmp / "src_wt"
        _git(self.repo, "worktree", "add", "-q", "-b", "feature", str(src_wt), "HEAD")
        _git(self.repo, "checkout", "-q", "--detach", base_sha)

        (src_wt / "feat.txt").write_text("hello\n", encoding="utf-8")
        _git(src_wt, "add", "feat.txt")
        _git(src_wt, "commit", "-q", "-m", "feat")
        feat_sha = _git(src_wt, "rev-parse", "HEAD")
        feat_tree = _git(src_wt, "rev-parse", "HEAD^{tree}")
        cand = Candidate(
            node=NodeKey("run-1", "task", "T1"),
            cycle=0,
            candidate_id="cand-m1",
            base_sha=base_sha,
            candidate_sha=feat_sha,
            tree_sha=feat_tree,
        )
        intent = git_ops.prepare_merge_intent(src_wt, cand, MergePath.TASK, "feature", "main")

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        wt_root = self.tmp / "merge_wts"
        with patch.object(git_ops, "_run_git", side_effect=spy):
            facts = git_ops.merge_branch_into(
                src_wt,
                "feature",
                "main",
                "merge feature",
                wt_root,
                source_sha=feat_sha,
                intent=intent,
            )
        assert facts is not None
        self.assertEqual(facts.target_tree, feat_tree)
        self.assertEqual(facts.result_sha, facts.target_sha)
        self.assertFalse(any(c and c[0] == "symbolic-ref" for c in calls), calls)
        self.assertFalse(
            any(c and c[:2] == ["rev-parse", "HEAD^{tree}"] for c in calls),
            calls,
        )
        self.assertFalse(
            any(c and c[:3] == ["show", "-s", "--format=%P"] for c in calls),
            calls,
        )
        cached_diffs = [c for c in calls if c and c[:2] == ["diff", "--cached"]]
        self.assertEqual(len(cached_diffs), 1, cached_diffs)

    def test_check_candidate_ref_batches_read_and_skips_duplicate_tree_parse(self) -> None:
        cand = self._make_candidate()
        ref = git_ops.seal_candidate_ref(self.repo, cand)

        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertEqual(git_ops.check_candidate_ref(self.repo, cand), ref)
        # seal_candidate_ref already cached ancestry; only show runs on warm cache.
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0][:3], ["show", "-s", "--format=%H%n%T"])

        # Cold ancestry cache runs show + merge-base, then caches for subsequent calls.
        with git_ops._VERIFIED_ANCESTRY_LOCK:
            git_ops._VERIFIED_ANCESTRY.clear()
        calls.clear()
        with patch.object(git_ops, "_run_git", side_effect=spy):
            self.assertEqual(git_ops.check_candidate_ref(self.repo, cand), ref)
        self.assertEqual(len(calls), 2, calls)
        self.assertEqual(calls[0][:3], ["show", "-s", "--format=%H%n%T"])
        self.assertEqual(calls[1][:2], ["merge-base", "--is-ancestor"])

        # Moved candidate ref raises CandidateRefError(reason="moved").
        _git(self.repo, "update-ref", ref, cand.base_sha)
        with self.assertRaises(git_ops.CandidateRefError) as moved_ctx:
            git_ops.check_candidate_ref(self.repo, cand)
        self.assertEqual(moved_ctx.exception.reason, "moved")

        # Missing candidate ref raises CandidateRefError(reason="missing").
        _git(self.repo, "update-ref", "-d", ref)
        with self.assertRaises(git_ops.CandidateRefError) as missing_ctx:
            git_ops.check_candidate_ref(self.repo, cand)
        self.assertEqual(missing_ctx.exception.reason, "missing")

        # Unusable candidate (non-ancestor base_sha) raises CandidateRefError(reason="unusable").
        from vibebaton.review_repair import candidate_ref

        orphan = Candidate(cand.node, 0, cand.candidate_id, "f" * 40, cand.candidate_sha, cand.tree_sha)
        _git(self.repo, "update-ref", candidate_ref(orphan), orphan.candidate_sha)
        with self.assertRaises(git_ops.CandidateRefError) as unusable_ctx:
            git_ops.check_candidate_ref(self.repo, orphan)
        self.assertEqual(unusable_ctx.exception.reason, "unusable")

    def test_check_ref_format_memoized_and_rejects_invalid_refs(self) -> None:
        git_ops._check_ref_format.cache_clear()
        valid_ref = "refs/heads/feature-memo-test"
        self.assertTrue(git_ops._check_ref_format(valid_ref))
        misses_after_first = git_ops._check_ref_format.cache_info().misses
        self.assertTrue(git_ops._check_ref_format(valid_ref))
        self.assertEqual(git_ops._check_ref_format.cache_info().misses, misses_after_first)
        self.assertGreaterEqual(git_ops._check_ref_format.cache_info().hits, 1)

        with self.assertRaises(git_ops.GitError):
            git_ops._check_merge_refs(self.repo, "refs/heads/bad..name", "refs/heads/main")

    def test_resolve_ref_sha_skips_branch_probe_for_full_sha(self) -> None:
        head_sha = _git(self.repo, "rev-parse", "HEAD")
        original = git_ops._run_git
        calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            resolved = git_ops.resolve_ref_sha(self.repo, head_sha)
        self.assertEqual(resolved, head_sha)
        self.assertEqual(len(calls), 1, calls)
        self.assertNotIn(f"refs/heads/{head_sha}^{{commit}}", calls[0])

    def test_ancestry_cache_still_verifies_live_head_after_warm(self) -> None:
        cand = self._make_candidate()
        self.assertEqual(git_ops.check_sealed_candidate(self.repo, cand), "refs/heads/main")
        # Move HEAD to a new commit; cached ancestry must not hide HEAD movement.
        (self.repo / "work.txt").write_text("v2\n", encoding="utf-8")
        _git(self.repo, "add", "work.txt")
        _git(self.repo, "commit", "-q", "-m", "advance head")
        with self.assertRaisesRegex(git_ops.GitError, "Candidate changed in HEAD, index or worktree"):
            git_ops.check_sealed_candidate(self.repo, cand)

    def test_cleanup_and_windows_robustness_helpers(self) -> None:
        self.assertFalse(hasattr(git_ops, "_git_symlink_entry_escapes"))

        # _rmtree_ignore_readonly removes read-only files cleanly.
        ro_dir = self.tmp / "ro_snap"
        ro_dir.mkdir()
        ro_file = ro_dir / "locked.txt"
        ro_file.write_text("x\n", encoding="utf-8")
        os.chmod(ro_file, 0o444)
        import shutil
        shutil.rmtree(ro_dir, onexc=git_ops._rmtree_ignore_readonly)
        self.assertFalse(ro_dir.exists())

        # _remove_with_retry retries transient winerror 32 on Windows.
        attempts = 0
        target = self.tmp / "retry_target.txt"
        target.write_text("ok\n", encoding="utf-8")

        def flaky_unlink() -> None:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                err = PermissionError("sharing violation")
                err.winerror = 32  # type: ignore[attr-defined]
                raise err
            target.unlink(missing_ok=True)

        with patch.object(git_ops.sys, "platform", "win32"), patch.object(git_ops.time, "sleep"):
            git_ops._remove_with_retry(flaky_unlink, target)
        self.assertEqual(attempts, 3)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()

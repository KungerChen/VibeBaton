"""Focused unit tests for git_ops fast-path caches and ref-precedence contracts."""

from __future__ import annotations

import os
import shutil
import stat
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

    def test_list_worktree_records_fast_matches_git_porcelain(self) -> None:
        wt_branch = self.tmp / "wt_branch"
        wt_detached = self.tmp / "wt_detached"
        wt_locked_reason = self.tmp / "wt_locked_reason"
        wt_locked_empty = self.tmp / "wt_locked_empty"
        _git(self.repo, "worktree", "add", "-q", "-b", "feat", str(wt_branch), self.c1)
        _git(self.repo, "worktree", "add", "-q", "--detach", str(wt_detached), self.c1)
        _git(self.repo, "worktree", "add", "-q", "-b", "locked-r", str(wt_locked_reason), self.c2)
        _git(self.repo, "worktree", "lock", "--reason", "busy", str(wt_locked_reason))
        _git(self.repo, "worktree", "add", "-q", "-b", "locked-e", str(wt_locked_empty), self.c2)
        _git(self.repo, "worktree", "lock", str(wt_locked_empty))

        def git_porcelain(target: Path) -> list[list[str]]:
            out = git_ops._run_git(target, ["worktree", "list", "--porcelain", "-z"]).stdout
            return [rec.split("\0") for rec in out.split("\0\0") if rec]

        expected = git_porcelain(self.repo)
        for query_root in (self.repo, wt_branch):
            with self.subTest(query_root=query_root.name):
                fast = git_ops._list_worktree_records_fast(query_root)
                self.assertIsNotNone(fast)
                assert fast is not None
                self.assertEqual(fast[0], expected[0])
                self.assertEqual(sorted(fast[1:]), sorted(expected[1:]))

        calls: list[list[str]] = []
        original = git_ops._run_git

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            records = git_ops._list_worktree_records(self.repo)
            self.assertEqual(calls, [])
            self.assertEqual(records[0], expected[0])
            self.assertEqual(sorted(records[1:]), sorted(expected[1:]))

        # Env var override -> fast path bails out.
        for key in ("GIT_DIR", "GIT_WORK_TREE"):
            with patch.dict(os.environ, {key: str(self.repo / ".git")}, clear=False):
                self.assertIsNone(git_ops._list_worktree_records_fast(self.repo))

        # Bare repo -> fast path bails out.
        bare = self.tmp / "bare.git"
        bare.mkdir()
        _git(bare, "init", "--bare", "-q")
        self.assertIsNone(git_ops._list_worktree_records_fast(bare))

        # Remove a linked worktree directory -> prunable triggers fallback and matches git output.
        shutil.rmtree(wt_detached)
        self.assertIsNone(git_ops._list_worktree_records_fast(self.repo))
        prunable_records = git_ops._list_worktree_records(self.repo)
        self.assertEqual(prunable_records, git_porcelain(self.repo))
        self.assertTrue(
            any(any(f.startswith("prunable ") for f in rec) for rec in prunable_records[1:])
        )
        _git(self.repo, "worktree", "prune")
        self.assertIsNotNone(git_ops._list_worktree_records_fast(self.repo))

        # Packed-only ref -> fast path bails out, fallback matches git output.
        _git(self.repo, "pack-refs", "--all")
        self.assertIsNone(git_ops._list_worktree_records_fast(self.repo))
        packed_expected = git_porcelain(self.repo)
        with patch.object(git_ops, "_run_git", side_effect=spy):
            calls.clear()
            packed_records = git_ops._list_worktree_records(self.repo)
            self.assertEqual(len(calls), 1)
            self.assertEqual(packed_records, packed_expected)

    def test_writer_snapshot_live_head_fast_path_and_fallback(self) -> None:
        original = git_ops._run_git
        rev_parse_calls: list[list[str]] = []

        def spy(repo: Path, args: list[str], *rest: Any, **kwargs: Any) -> Any:
            if "rev-parse" in args:
                rev_parse_calls.append(list(args))
            return original(repo, args, *rest, **kwargs)

        with patch.object(git_ops, "_run_git", side_effect=spy):
            # Cold cache: 1 combined rev-parse call, which populates _VERIFIED_COMMITS.
            snap1 = git_ops.writer_snapshot(self.repo)
            self.assertEqual(snap1[0], self.c2)
            self.assertEqual(snap1[1], "refs/heads/main")
            self.assertEqual(len(rev_parse_calls), 1)

            # Warm cache: 0 rev-parse calls, identical snapshot.
            snap2 = git_ops.writer_snapshot(self.repo)
            self.assertEqual(snap2, snap1)
            self.assertEqual(len(rev_parse_calls), 1)

            # Detached HEAD: cold -> 1 rev-parse, warm -> 0 rev-parse, branch == "HEAD".
            _git(self.repo, "checkout", "-q", "--detach", self.c1)
            rev_parse_calls.clear()
            snap_det1 = git_ops.writer_snapshot(self.repo)
            self.assertEqual(snap_det1[0], self.c1)
            self.assertEqual(snap_det1[1], "HEAD")
            self.assertEqual(len(rev_parse_calls), 1)

            snap_det2 = git_ops.writer_snapshot(self.repo)
            self.assertEqual(snap_det2, snap_det1)
            self.assertEqual(len(rev_parse_calls), 1)

    def test_squash_in_isolated_worktree_disables_gpgsign_and_sets_identity(self) -> None:
        _git(self.repo, "config", "--unset", "user.name")
        _git(self.repo, "config", "--unset", "user.email")
        _git(self.repo, "config", "commit.gpgsign", "true")
        _git(self.repo, "config", "gpg.program", "nonexistent-gpg-binary-vibebaton")
        env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        with patch.dict(os.environ, env, clear=False):
            sha = git_ops.squash_in_isolated_worktree(self.repo, self.c1, self.c2, self.tmp / "wt-root", "squash msg")
        self.assertEqual(_git(self.repo, "log", "-1", "--format=%s", sha), "squash msg")
        self.assertEqual(_git(self.repo, "show", f"{sha}:a.txt"), "v2")

    def test_create_backup_tag_disables_gpg_signing(self) -> None:
        _git(self.repo, "config", "tag.gpgSign", "true")
        _git(self.repo, "config", "gpg.program", "nonexistent-gpg-binary-vibebaton")
        tag = git_ops.create_backup_tag(self.repo, "run-gpg", "main")
        self.assertEqual(tag, "baton-backup/run-gpg")
        self.assertEqual(git_ops.resolve_ref_sha(self.repo, f"refs/tags/{tag}"), self.c2)

    def test_restore_exact_bytes_permission_error_resilience(self) -> None:
        target = self.repo / "a.txt"
        target.write_bytes(b"line1\nline2\n")
        stashed = git_ops.stash_uncommitted_changes(self.repo, "perm-test")
        assert stashed is not None
        stash_sha = stashed["stash_sha"]

        # Case 1: read-only target is chmodded writable and restored to exact LF bytes.
        snap_root = git_ops._stash_snapshot_dir(self.repo, stash_sha)
        target.write_bytes(b"line1\r\nline2\r\n")
        os.chmod(target, stat.S_IREAD)
        try:
            git_ops._restore_exact_bytes(self.repo, stash_sha)
            self.assertEqual(target.read_bytes(), b"line1\nline2\n")
            self.assertFalse(snap_root.exists())
        finally:
            if target.exists():
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD)

        # Case 2: persistent PermissionError still allows restore_stashed_changes to drop stash.
        target.write_bytes(b"v2\n")
        _git(self.repo, "checkout", "--", "a.txt")
        snap_root.mkdir(parents=True, exist_ok=True)
        (snap_root / "a.txt").write_bytes(b"line1\r\nline2\r\n")
        orig_write_bytes = Path.write_bytes

        def deny_target_write(path_obj: Path, data: bytes) -> int:
            if path_obj.resolve() == target.resolve():
                raise PermissionError("AV locked")
            return orig_write_bytes(path_obj, data)

        with patch.object(Path, "write_bytes", autospec=True, side_effect=deny_target_write):
            res = git_ops.restore_stashed_changes(self.repo, stash_sha)
        self.assertTrue(res["ok"])
        self.assertNotIn("stash_kept", res)
        self.assertEqual(git_ops._stash_entries(self.repo), [])
        self.assertFalse(snap_root.exists())

    def test_restore_stashed_changes_accepts_64_char_sha256(self) -> None:
        with self.assertRaisesRegex(git_ops.GitError, "STASH_NOT_FOUND"):
            git_ops.restore_stashed_changes(self.repo, "a" * 64)
        with self.assertRaisesRegex(git_ops.GitError, "Invalid stash identifier"):
            git_ops.restore_stashed_changes(self.repo, "a" * 65)

    def test_remove_worktree_handles_broken_junction_oserror(self) -> None:
        wt = self.tmp / "wt_broken_junc"
        _git(self.repo, "worktree", "add", "-q", "-b", "broken-junc", str(wt), self.c2)
        broken_shared = wt / "web" / "node_modules"
        orig_is_link = git_ops._is_link_or_reparse
        orig_resolve = Path.resolve

        def fake_is_link(p: Path) -> bool:
            if p == broken_shared:
                return True
            return orig_is_link(p)

        def fake_resolve(p: Path, strict: bool = False) -> Path:
            if p == broken_shared:
                raise OSError("broken junction")
            return orig_resolve(p, strict=strict)

        with patch.object(git_ops, "_is_link_or_reparse", side_effect=fake_is_link), \
             patch.object(Path, "resolve", autospec=True, side_effect=fake_resolve):
            git_ops.remove_worktree(self.repo, wt, branch_name="broken-junc")
        self.assertFalse(wt.exists())


if __name__ == "__main__":
    unittest.main()

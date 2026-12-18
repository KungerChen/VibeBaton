"""Real squash transactions. Persist the intent before apply, then recover from Git."""
import subprocess
import tempfile
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

from vibebaton import git_ops as git, review_repair as rr


class RepairMergeTests(unittest.TestCase):
    def run_git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, encoding="utf8").strip()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.run_git("init", "-q", "-b", "source")
        self.run_git("config", "user.name", "Fixture")
        self.run_git("config", "user.email", "fixture@example.invalid")
        self.run_git("config", "core.autocrlf", "false")
        self.file = self.repo / "page"
        self.original = "old\n2\n3\n4\n5\n6\n7\n8\n"
        self.file.write_text(self.original, encoding="utf8", newline="")
        self.run_git("add", ".")
        self.run_git("commit", "-qm", "base")
        self.base = self.run_git("rev-parse", "HEAD")
        self.run_git("branch", "target")
        self.file.write_text(self.original.replace("old", "new"), encoding="utf8", newline="")
        self.run_git("commit", "-qam", "approved")
        self.sha = self.run_git("rev-parse", "HEAD")
        self.candidate = rr.Candidate(rr.NodeKey("run", "task", "T"), 0, "C",
                                      self.base, self.sha, self.run_git("write-tree"))
        self.args = (self.repo, "source", "target", "deliver", self.root / "trees")

    def advance(self, path, content):
        self.run_git("switch", "-q", "target")
        (self.repo / path).write_text(content, encoding="utf8", newline="")
        self.run_git("add", ".")
        self.run_git("commit", "-qm", "parallel")
        self.run_git("switch", "-q", "source")
        return self.run_git("rev-parse", "target")

    def prepare(self, path=rr.MergePath.TASK):
        node = self.candidate.node if path == rr.MergePath.TASK else rr.NodeKey("run", "milestone", "M")
        return git.prepare_merge_intent(self.repo, replace(self.candidate, node=node), path, "source", "target")

    def apply(self, intent):
        return git.merge_branch_into(*self.args, source_sha=self.sha, intent=intent)

    def test_paths_and_recovery(self):
        before = self.advance("other", "keep")
        for path in rr.MergePath:
            with self.subTest(path=path):
                self.run_git("update-ref", "refs/heads/target", before)
                intent = self.prepare(path)
                self.assertEqual(intent.target_before, before)
                self.assertIsNone(git.read_merge_facts(self.repo, intent))
                facts = self.apply(intent)
                self.assertEqual(facts, git.read_merge_facts(self.repo, intent))
                self.assertEqual(self.apply(intent), facts)
                self.assertEqual(self.run_git("rev-parse", "target"), facts.result_sha)
                self.assertEqual(self.run_git("rev-parse", "target^{tree}"), intent.expected_tree)
                self.assertEqual(self.run_git("rev-parse", "target^"), before)
                self.assertEqual(self.run_git("show", "target:other"), "keep")
                self.assertEqual(self.run_git("show", "target:page"), self.file.read_text().strip())
                self.run_git("update-ref", "refs/heads/target", before)
                with self.assertRaises(git.GitError):
                    self.apply(intent)
                self.assertEqual(self.run_git("rev-parse", "target"), before)

    def test_checked_out_destination_rejected_at_preview_and_apply(self):
        intent = self.prepare()
        other = self.root / "other"
        self.run_git("worktree", "add", "-q", str(other), "target")
        with self.assertRaisesRegex(git.GitError, "checked out"):
            self.prepare()
        with self.assertRaisesRegex(git.GitError, "checked out"):
            self.apply(intent)
        self.assertEqual(self.run_git("rev-parse", "target"), self.base)
        self.run_git("worktree", "remove", str(other))
        self.run_git("switch", "-q", "target")
        self.run_git("worktree", "add", "-q", str(other), "source")
        with self.assertRaisesRegex(git.GitError, "checked out"):
            git.prepare_merge_intent(other, self.candidate, rr.MergePath.TASK, "source", "target")
        self.assertEqual(self.run_git("rev-parse", "target"), self.base)

    def test_changed_inputs(self):
        intent = self.prepare()
        for change in ("tree", "expected", "branch", "disk", "index", "head", "target"):
            with self.subTest(change=change):
                altered = intent
                expected = self.base
                if change == "tree":
                    altered = replace(intent, candidate=replace(self.candidate, tree_sha=self.base))
                elif change == "expected":
                    altered = replace(intent, expected_tree=self.base)
                elif change == "branch":
                    self.run_git("switch", "--detach", "-q")
                elif change in ("disk", "index"):
                    self.file.write_text("tampered")
                    if change == "index":
                        self.run_git("add", ".")
                        self.run_git("restore", "--source=HEAD", "page")
                elif change == "head":
                    self.run_git("commit", "--allow-empty", "-qm", "moved")
                else:
                    expected = self.advance("other", "late")
                with self.assertRaises(git.GitError):
                    self.apply(altered)
                self.assertEqual(self.run_git("rev-parse", "target"), expected)
                self.run_git("switch", "-q", "source")
                self.run_git("reset", "--hard", self.sha)

    def test_same_path_clean_merge_requires_new_review(self):
        before = self.advance("page", self.original.replace("8", "eight"))
        with self.assertRaises(git.MergeRecheckRequired) as caught:
            self.prepare()
        isolated = caught.exception.candidate_sha
        self.assertEqual(self.run_git("rev-parse", isolated + "^"), before)
        self.assertEqual(self.run_git("show", isolated + ":page"), "new\n2\n3\n4\n5\n6\n7\neight")
        self.assertEqual(self.run_git("rev-parse", "target"), before)

    def test_resolver_cannot_publish_a_rewrite(self):
        before = self.advance("page", "conflict")
        with self.assertRaises(git.MergeConflictError) as conflict:
            self.prepare()
        self.assertEqual(conflict.exception.conflicted_files, ["page"])
        self.assertEqual(self.run_git("rev-parse", "target"), before)

        def resolve(directory, files, context):
            (directory / "page").write_text("rewritten")
            return True

        with self.assertRaises(git.MergeRecheckRequired) as caught:
            git.merge_branch_with_resolver(*self.args, resolver=resolve, gate_checker=lambda _: True,
                                           squash_merge=partial(git.merge_branch_into, source_sha=self.sha))
        self.assertEqual(self.run_git("show", caught.exception.candidate_sha + ":page"), "rewritten")
        self.assertEqual(self.run_git("rev-parse", "target"), before)

    def test_scene_receipt_after_reviewer_commit(self):
        intent = self.prepare()
        self.file.write_text("unverified")
        (self.repo / "outside").write_text("unapproved")
        self.run_git("add", ".")
        self.run_git("commit", "-qm", "reviewer edit")
        moved = self.run_git("rev-parse", "source")
        for mode in ("pinned", "intent", "mixed", "legacy"):
            with self.subTest(mode=mode):
                if mode == "legacy":
                    git.merge_branch_into(*self.args, source_sha=self.sha, legacy_scene=True)
                    self.assertEqual(self.run_git("rev-parse", "target^{tree}"), self.candidate.tree_sha)
                    self.assertEqual(self.run_git("rev-parse", "target^"), self.base)
                else:
                    with self.assertRaises(git.GitError):
                        git.merge_branch_into(*self.args, source_sha=self.sha, legacy_scene=mode == "mixed",
                                              intent=None if mode == "pinned" else intent)
                    self.assertEqual(self.run_git("rev-parse", "target"), self.base)
                self.assertEqual(self.run_git("rev-parse", "source"), moved)
                self.assertEqual(self.run_git("for-each-ref", "--format=%(refname)", "refs/vibebaton"), "")

    def test_pinned_linked_checkout(self):
        linked = self.root / "linked"
        self.run_git("switch", "-q", "--detach")
        self.run_git("worktree", "add", "-q", str(linked), "source")
        extra = linked / "unexpected"
        extra.write_text("unreviewed")
        with self.assertRaises(git.GitError):
            git.merge_branch_into(*self.args, source_sha=self.sha)
        self.assertEqual(self.run_git("rev-parse", "target"), self.base)
        extra.unlink()
        git.merge_branch_into(*self.args, source_sha=self.sha)
        self.assertEqual(self.run_git("rev-parse", "target^{tree}"), self.candidate.tree_sha)

    def test_atomic_ref_race(self):
        intent = self.prepare()
        original = git._run_git_bytes
        for branch in ("source", "target"):
            with self.subTest(branch=branch):
                def race(repo, args, **kwargs):
                    if args[:2] == ["update-ref", "--stdin"]:
                        self.run_git("update-ref", "refs/heads/" + branch,
                                     self.base if branch == "source" else self.sha)
                    return original(repo, args, **kwargs)
                with patch.object(git, "_run_git_bytes", race), self.assertRaises(git.GitError):
                    self.apply(intent)
                self.assertEqual(self.run_git("rev-parse", "target"), self.base if branch == "source" else self.sha)
                self.run_git("update-ref", "refs/heads/source", self.sha)
                self.run_git("update-ref", "refs/heads/target", self.base)
                self.assertIsNone(git.read_merge_facts(self.repo, intent))

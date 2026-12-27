"""Offline Git boundary for a repair round. No engine or provider required."""
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from vibebaton import git_ops as git, review_repair as rr
from vibebaton.review_repair import (
    Candidate, NodeKey, OuterScope, RepairBaseline, RepairPath, RepairScope,
    check_repair_delta, validate_repair_receipt,
)
from vibebaton.schemas import SchemaValidationError

FILE = "ui/[id].tsx"
NEW = "ui/回归 case.tsx"


class RepairGitTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, encoding="utf8").strip()

    def write(self, path, data):
        (self.repo / path).write_bytes(data if isinstance(data, bytes) else data.encode())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Repair")
        self.git("config", "user.email", "repair@example.invalid")
        self.git("config", "core.autocrlf", "false")
        (self.repo / "ui").mkdir()
        for path in (FILE, "ui/i.tsx", "ui/d.tsx"):
            self.write(path, path + "\n")
        self.git("add", ".")
        self.git("commit", "-qm", "start")
        base = self.git("rev-parse", "HEAD")
        self.write("earlier", "keep")
        self.git("add", "earlier")
        self.git("commit", "-qm", "delivery")
        self.before = Candidate(NodeKey("run", "task", "T"), 0, "C1", base,
                                self.git("rev-parse", "HEAD"), self.git("write-tree"))
        self.baseline = RepairBaseline(self.before, 1)

    def inputs(self, *entries):
        scope = RepairScope(self.baseline, OuterScope(("ui/**",)), ("B001",),
                            tuple(RepairPath("B001", p, op, "required") for p, op in entries))
        receipt = validate_repair_receipt(dict(candidate_id="C1", repairs=[
            dict(id="B001", action="alternative", reason="fix", files=list(scope.allowed_files),
                 verification="tested")]), scope)
        return scope, receipt

    def commit(self, *entries):
        return git.commit_repair_changes(self.repo, "repair", *self.inputs(*entries), candidate_id="C2")

    def test_ignored_and_restored_files(self):
        (self.repo / ".git/info/exclude").write_text(".baton/\nui/hidden.py\n")
        (self.repo / ".baton").mkdir()
        self.write(FILE, "valid")
        self.write("ui/hidden.py", "left by a build")
        (self.repo / "ui/__pycache__").mkdir()
        self.write("ui/__pycache__/hidden.pyc", "left by a test")
        self.write(".baton/state.sqlite", "unexpected")
        with self.assertRaises(git.GitError):
            self.commit((FILE, "modify"))
        self.assertEqual(self.git("write-tree"), self.before.tree_sha)
        (self.repo / ".baton/state.sqlite").unlink()
        self.write(NEW, "temporary")
        self.write("ui/i.tsx", "temporary")
        entries = ((FILE, "modify"), (NEW, "create"), ("ui/i.tsx", "modify"))
        self.commit(*entries)
        self.write(FILE, "fixed")
        (self.repo / NEW).unlink()
        self.git("restore", "--source", self.before.candidate_sha, "ui/i.tsx")
        scope, _ = self.inputs(*entries)
        _, receipt = self.inputs(entries[0])
        result = git.commit_repair_changes(self.repo, "heal", scope, receipt, candidate_id="C3")
        self.assertEqual([f.path for f in result.files], [FILE])
        self.write("earlier", "unauthorized")
        self.git("commit", "-qam", "extra")
        self.git("restore", "--source", self.before.candidate_sha, "earlier")
        self.git("commit", "-qam", "restore")
        with self.assertRaises(git.GitError):
            git.commit_repair_changes(self.repo, "heal", scope, receipt, candidate_id="C4")

    def test_round_trip(self):
        self.git("mv", "ui/i.tsx", NEW)
        self.git("commit", "-qm", "worker")
        self.git("rm", "ui/d.tsx")
        self.write(FILE, "fix\n")
        self.write("ui/new", "new")
        entries = ((FILE, "modify"), ("ui/i.tsx", "rename"), (NEW, "rename"),
                   ("ui/d.tsx", "delete"), ("ui/new", "create"))
        result = self.commit(*entries)
        self.assertEqual({(p, f.operation) for f in result.files for p in f.paths}, set(entries))
        self.assertIn("earlier", git.delivery_paths(self.repo, result.candidate))
        self.assertEqual(self.git("show", "HEAD:earlier"), "keep")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(git.collect_repair_delta(self.repo, self.baseline, result.candidate), result)
        scope, receipt = self.inputs(*entries)
        self.assertTrue(check_repair_delta(scope, result, receipt).ok)
        for path in ("ui/i.tsx", NEW):
            partial, row = self.inputs(*(e for e in entries if e[0] != path))
            self.assertFalse(check_repair_delta(partial, result, row).ok)

    def test_hidden_changes_never_reset_or_commit(self):
        self.write(FILE, "valid")
        for path in ("ui/i.tsx", "ui/d.tsx", "ui/extra", "earlier"):
            with self.subTest(path=path):
                self.write(path, "outside")
                index = self.git("write-tree")
                with self.assertRaises(git.GitError):
                    self.commit((FILE, "modify"))
                self.assertEqual(self.git("write-tree"), index)
                self.assertEqual(self.git("rev-parse", "HEAD"), self.before.candidate_sha)
                self.assertEqual((self.repo / path).read_text(), "outside")
                if path == "ui/extra":
                    (self.repo / path).unlink()
                else:
                    self.git("restore", path)
        self.write("earlier", "hidden")
        self.git("add", "earlier")
        self.write("earlier", "keep")
        for layer in ("index", "worker"):
            if layer == "worker":
                self.git("commit", "-qm", "worker")
                self.git("add", "earlier")
            with self.subTest(layer=layer), self.assertRaises(git.GitError):
                self.commit((FILE, "modify"))
            self.assertEqual(self.git("show", ":earlier" if layer == "index" else "HEAD:earlier"), "hidden")

    def test_real_hunks_use_changed_functions_and_historical_source(self):
        source = "def other():\n    return 7\n\ndef target():\n" + "".join(
            f"    x{i} = {i}\n" for i in range(500))
        self.write(FILE, source)
        self.git("commit", "-qam", "input")
        before = replace(self.before, candidate_sha=self.git("rev-parse", "HEAD"), tree_sha=self.git("write-tree"))
        self.baseline = RepairBaseline(before, 1)
        after = source
        for i in range(0, 500, 10):
            after = after.replace(f"    x{i} = {i}\n", f"    x{i} = -1\n")
        self.write(FILE, after)
        delta = self.commit((FILE, "modify"))
        _, receipt = self.inputs((FILE, "modify"))
        for line, symbol in ((5, ""), (None, "target")):
            finding = rr.Finding(FILE, "bug", "lookup", "AC-1", "fix", "check", line, symbol)
            issue = rr.Issue("B001", finding, rr.IssueStatus.PENDING_REVIEW, ())
            state = rr.NodeState(before.node, 0, 2, delta.candidate, issues=(issue,))
            material, artifacts = rr.repair_artifacts(state, delta, receipt, None, (),
                                                       candidate_files={"earlier": "keep"})
            self.assertEqual(len(delta.files[0].blocks), 50)
            self.assertEqual(material.suspicious_ids, ())
            self.assertIn("keep", artifacts["F1"])
            request = rr.ReviewRequest("R", delta.candidate, "task", ("B001",), material.refs, no_commands=True)
            ctx = rr.ReviewContext(replace(state, pending=rr.Pending("review", request)), request, "reviewer",
                                   "review", (rr.CriterionRef("AC-1", "hash", 1, "lookup"),), material, {})
            raw = dict(target_id="T", candidate_id="C2", summary="lookup fixed", verdict="PASS",
                       delta_result="related", blocking_issues=[], change_checks=[],
                       issue_checks=[dict(id="B001", result="resolved", evidence="lookup restored", refs=["H1"])])
            self.assertIsInstance(rr.validate_review(raw, ctx), rr.Review)
        self.write(FILE, after.replace("return 7", "return 9"))
        mixed = self.commit((FILE, "modify"))
        for line, symbol in ((5, ""), (None, "target"), (2, ""), (None, "other")):
            current = replace(issue, finding=replace(finding, line=line, symbol=symbol))
            evidence, _ = rr.repair_artifacts(replace(state, issues=(current,)), mixed, receipt, None, ())
            self.assertIn("H1", evidence.suspicious_ids)
            if line == 5 or symbol == "target":
                self.assertEqual(evidence.suspicious_ids, ("H1",))
                request = replace(ctx.request, candidate=mixed.candidate, evidence=evidence.refs)
                checked = replace(ctx.state, issues=(current,), candidate=mixed.candidate,
                                  pending=rr.Pending("review", request))
                mixed_ctx = replace(ctx, request=request, evidence=evidence, state=checked)
                self.assertEqual(rr.validate_review(raw, mixed_ctx).action, "correct")
                explanation = dict(id="H1", issue_ids=["B001"], result="related", evidence="same lookup")
                self.assertIsInstance(rr.validate_review(dict(raw, change_checks=[explanation]), mixed_ctx), rr.Review)

    def test_insert_in_same_named_method_on_other_class(self):
        source = ("class A:\n    def run(self):\n        return 1\n"
                  "class B:\n    def run(self):\n        return 2\n")
        self.write(FILE, source)
        self.git("commit", "-qam", "input")
        before = replace(self.before, candidate_sha=self.git("rev-parse", "HEAD"), tree_sha=self.git("write-tree"))
        self.baseline = RepairBaseline(before, 1)
        self.write(FILE, source.replace("return 2", "self.changed = True\n        return 2"))
        delta = self.commit((FILE, "modify"))
        _, receipt = self.inputs((FILE, "modify"))
        for line, symbol, expected in ((3, "", ("H1",)), (3, "run", ("H1",)), (None, "A.run", ("H1",)),
                                       (6, "", ()), (None, "B.run", ())):
            with self.subTest(line=line, symbol=symbol):
                finding = rr.Finding(FILE, "bug", "lookup", "AC-1", "fix", "check", line, symbol)
                issue = rr.Issue("B001", finding, rr.IssueStatus.PENDING_REVIEW, ())
                state = rr.NodeState(before.node, 0, 2, delta.candidate, issues=(issue,))
                material, _ = rr.repair_artifacts(state, delta, receipt, None, ())
                self.assertEqual(material.suspicious_ids, expected)

    def test_complete_hunks_and_binding(self):
        original = "".join(f"line{i}\n" for i in range(520))
        self.write(FILE, original)
        self.git("commit", "-am", "input")
        self.baseline = RepairBaseline(replace(self.before, candidate_sha=self.git("rev-parse", "HEAD"),
                                               tree_sha=self.git("write-tree")), 1)
        self.write(FILE, "".join("x" * 900 + "\n" if i % 10 == 0 and i < 500 else
                                 "unrelated regression\n" if i == 519 else f"line{i}\n" for i in range(520)))
        result = self.commit((FILE, "modify"))
        blocks = result.files[0].blocks
        self.assertEqual([b.id for b in blocks], [f"H{i}" for i in range(1, 52)])
        self.assertGreater(sum(len(b.content) for b in blocks), 40000)
        self.assertIn("unrelated regression", blocks[-1].content)
        self.assertEqual(len(blocks[-1].digest), 64)
        for invalid in (replace(result.candidate, tree_sha=self.before.tree_sha), self.before):
            with self.assertRaises(git.GitError):
                git.collect_repair_delta(self.repo, self.baseline, invalid)
        self.write(FILE, "after")
        with self.assertRaises(git.GitError):
            git.collect_repair_delta(self.repo, self.baseline, result.candidate)

    def test_binary_and_mode(self):
        self.write(NEW, b"\0binary")
        self.git("add", NEW)
        self.git("update-index", "--chmod=+x", "ui/i.tsx")
        self.git("config", "core.filemode", "false")
        self.git("commit", "-qm", "binary")
        after = replace(self.before, candidate_id="C2", candidate_sha=self.git("rev-parse", "HEAD"),
                        tree_sha=self.git("write-tree"))
        result = git.collect_repair_delta(self.repo, self.baseline, after)
        self.assertFalse(result.complete)
        files = {f.path: f for f in result.files}
        self.assertTrue(files[NEW].binary)
        self.assertIn("GIT binary patch", files[NEW].blocks[0].content)
        self.assertTrue(files["ui/i.tsx"].mode_changed)
        with self.assertRaisesRegex(git.GitError, "binary"):
            self.commit((NEW, "create"), ("ui/i.tsx", "modify"))

    def test_paths_and_operations(self):
        for path in ("../a", "Z:/a", "ui/../a", ".git/config", ".baton/run", "ui/*", "ui/:!x"):
            with self.subTest(path=path), self.assertRaises(SchemaValidationError):
                self.inputs((path, "create"))
        self.write(FILE, "fix")
        for entry in ((FILE, "delete"), ("ui/[ID].tsx", "modify")):
            with self.subTest(entry=entry), self.assertRaises(git.GitError):
                self.commit(entry)
        self.assertEqual(self.git("write-tree"), self.before.tree_sha)

    def test_link_and_preset(self):
        self.write(NEW, "copy")
        git._save_preset_meta(self.repo, dict(copy_files={NEW: "wrong"}))
        with self.assertRaises(git.GitError):
            self.commit((NEW, "create"))
        (self.repo / NEW).unlink()
        git._save_preset_meta(self.repo, {})
        link = self.repo / "ui/link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.repo / "ui")],
                           check=True, capture_output=True)
        else:
            link.symlink_to(self.repo / "ui", target_is_directory=True)
        try:
            with self.assertRaises(git.GitError):
                git.validate_repair_paths(self.repo, self.inputs(("ui/link/a", "create"))[0])
        finally:
            link.rmdir() if os.name == "nt" else link.unlink()

    def test_receipt_and_baseline_before_staging(self):
        self.write(FILE, "fixed")
        scope, receipt = self.inputs((FILE, "modify"), (NEW, "create"))
        for bad in (receipt, replace(receipt, baseline=replace(self.baseline, round=2))):
            with self.subTest(receipt=bad), self.assertRaises(git.GitError):
                git.commit_repair_changes(self.repo, "fix", scope, bad, candidate_id="C2")
            self.assertEqual(self.git("write-tree"), self.before.tree_sha)
        bad = replace(self.before, tree_sha=self.git("rev-parse", "HEAD~^{tree}"))
        self.baseline = RepairBaseline(bad, 1)
        with self.assertRaisesRegex(git.GitError, "tree mismatch"):
            self.commit((FILE, "modify"))
        self.assertEqual(self.git("write-tree"), self.before.tree_sha)

    def test_worker_only_and_hidden_index(self):
        self.write(FILE, "fixed")
        self.git("commit", "-am", "worker")
        head = self.git("rev-parse", "HEAD")
        result = self.commit((FILE, "modify"))
        self.assertEqual(result.candidate.candidate_sha, head)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        for flag in ("assume-unchanged", "skip-worktree"):
            self.git("update-index", "--" + flag, "earlier")
            self.write("earlier", "hidden")
            with self.subTest(flag=flag), self.assertRaisesRegex(git.GitError, "hidden"):
                git.collect_repair_delta(self.repo, self.baseline, result.candidate)
            self.write("earlier", "keep")
            self.git("update-index", "--no-" + flag, "earlier")

    def test_commit_rechecks_actual_tree(self):
        self.write(FILE, "reviewed")
        original = git._run_git

        def inject(repo, args, **kwargs):
            if args[0] == "commit":
                self.write(FILE, "substituted")
                self.git("--literal-pathspecs", "add", FILE)
            return original(repo, args, **kwargs)

        with patch.object(git, "_run_git", side_effect=inject):
            with self.assertRaisesRegex(git.GitError, "tree mismatch"):
                self.commit((FILE, "modify"))
        self.assertEqual(self.git("show", "HEAD:" + FILE), "substituted")
        self.assertEqual(self.git("show", "HEAD:earlier"), "keep")

    def test_case_collision_and_runtime(self):
        scope, _ = self.inputs(("ui/I.tsx", "create"))
        with self.assertRaisesRegex(git.GitError, "collision|canonical"):
            git.validate_repair_paths(self.repo, scope)
        self.write(FILE, "fixed")
        (self.repo / ".baton").mkdir()
        self.write(".baton/run", "metadata")
        with self.assertRaisesRegex(git.GitError, "Protected"):
            self.commit((FILE, "modify"))
        self.assertEqual(self.git("write-tree"), self.before.tree_sha)

    def test_commit_repair_changes_eliminates_redundant_git_subprocesses(self):
        # Warm the immutable baseline cache as a real repair round does prior to commit.
        git._repair_tree(self.repo, self.before)
        self.write(FILE, "optimized\n")
        scope, receipt = self.inputs((FILE, "modify"))

        calls: list[list[str]] = []
        orig_subprocess_run = git.subprocess.run

        def trace_subprocess_run(cmd, *args, **kwargs):
            if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]).lower().endswith(("git", "git.exe")):
                calls.append(list(cmd))
            return orig_subprocess_run(cmd, *args, **kwargs)

        with patch.object(git.subprocess, "run", side_effect=trace_subprocess_run):
            result = git.commit_repair_changes(self.repo, "fix", scope, receipt, candidate_id="C2")

        # Verify exact delta, sources, and ancestry invariants.
        self.assertEqual([(f.path, f.operation) for f in result.files], [(FILE, "modify")])
        self.assertEqual(result.files[0].original, f"{FILE}\n")
        self.assertEqual(result.files[0].revised, "optimized\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), result.candidate.candidate_sha)
        self.assertEqual(self.git("rev-parse", "HEAD^"), self.before.candidate_sha)
        self.assertEqual(self.git("rev-parse", "HEAD^{tree}"), result.candidate.tree_sha)
        self.assertTrue(result.complete)

        # Verify redundant subprocesses are eliminated while TOCTOU write-tree/dirty guards stay intact.
        subcommands = []
        for cmd in calls:
            i = 1
            while i < len(cmd) and cmd[i].startswith("-"):
                i += 2 if cmd[i] in ("-C", "-c") else 1
            subcommands.append(cmd[i] if i < len(cmd) else "")
        self.assertEqual(subcommands.count("merge-base"), 0, calls)
        self.assertEqual(subcommands.count("rev-list"), 0, calls)
        self.assertEqual(subcommands.count("status"), 0, calls)
        self.assertLessEqual(subcommands.count("ls-tree"), 1, calls)
        self.assertLessEqual(subcommands.count("rev-parse"), 1, calls)
        # Expect only 1 repair tree diff (before.tree_sha -> tree), not 3+.
        tree_diffs = [cmd for cmd in calls if "diff" in cmd and "--raw" in cmd]
        self.assertEqual(len(tree_diffs), 1, tree_diffs)
        # TOCTOU write-tree guards across index, preview, pre-stage, post-stage, and post-commit remain.
        self.assertGreaterEqual(subcommands.count("write-tree"), 5, calls)
        self.assertLessEqual(len(calls), 18, f"Unexpectedly many git calls ({len(calls)}): {calls}")

        # Standalone collect_repair_delta reproduces identical files and sources.
        standalone = git.collect_repair_delta(self.repo, self.baseline, result.candidate)
        self.assertEqual(standalone.files, result.files)
        self.assertEqual(standalone.candidate, result.candidate)

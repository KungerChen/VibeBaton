"""Real Git literal paths, repair operations and protected-path matrix."""
import hashlib
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from vibebaton import git_ops as git
from vibebaton.review_repair import (
    Candidate, ChangeBlock, DeltaManifest, ExactGrant, FileDelta, NodeKey, OuterScope,
    RepairBaseline, RepairPath, RepairScope, check_repair_delta, validate_repair_receipt,
)
from vibebaton.schemas import SchemaValidationError

FILE = "ui/[id].tsx"
OTHER = "ui/i.tsx"
CASE = "ui/d.tsx"
UNICODE = "ui/naïve 回归.tsx"
DELETE = "ui/删除 文件.tsx"
OLD = "ui/旧 名.tsx"
NEW = "ui/新 文件.tsx"
EXISTING_TEST = "tests/existing.py"
EXISTING_LOG = "logs/existing.log"
PRIOR = "prior.txt"
RENAME_CONTENT = "rename source\n" * 10
NODE = NodeKey("run", "task", "T1")


class RepairPathsTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", "-c", "core.quotePath=false", *args],
            cwd=self.repo, check=True, capture_output=True, encoding="utf8",
        ).stdout.rstrip("\n")

    def write(self, path, data):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data if isinstance(data, bytes) else data.encode("utf8"))

    def tracked(self, ref="HEAD"):
        return tuple(p for p in self.git("ls-tree", "-r", "--name-only", "-z", ref).split("\0") if p)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        for path, data in (
            (FILE, "broken\n"),
            (OTHER, "i stale\n"),
            (CASE, "d stale\n"),
            (UNICODE, "unicode\n"),
            (DELETE, "delete me\n"),
            (EXISTING_TEST, "existing\n"),
            (EXISTING_LOG, "initial log\n"),
            (OLD, RENAME_CONTENT),
        ):
            self.write(path, data)
        self.git("add", ".")
        self.git("commit", "-qm", "node start")
        self.start = self.git("rev-parse", "HEAD")
        self.write(PRIOR, "already accepted\n")
        self.git("add", ".")
        self.git("commit", "-qm", "repair input")
        self.before = Candidate(NODE, 0, "C1", self.start, self.git("rev-parse", "HEAD"),
                                self.git("rev-parse", "HEAD^{tree}"))
        self.baseline = RepairBaseline(self.before, 1)
        self.git("branch", "target", self.before.candidate_sha)

    def scope(self, entries, *, outer=("ui/**",), issue_id="B001"):
        outer_scope = outer if isinstance(outer, OuterScope) else OuterScope(tuple(outer))
        return RepairScope(
            self.baseline, outer_scope, (issue_id,),
            tuple(RepairPath(issue_id, path, operation, "required") for path, operation in entries),
        )

    def receipt(self, scope, *files, issue_id="B001", action="alternative"):
        return validate_repair_receipt(
            {"candidate_id": scope.baseline.candidate.candidate_id,
             "repairs": [{"id": issue_id, "action": action, "reason": "fix",
                          "files": list(files), "verification": "tested"}]},
            scope,
        )

    def commit(self, scope, *files, candidate_id="C2"):
        return git.commit_repair_changes(
            self.repo, "repair", scope, self.receipt(scope, *files), candidate_id=candidate_id,
        )

    def test_literal_authorization_allows_only_bracketed_file(self):
        scope = self.scope(((FILE, "modify"),), outer=("ui/**",))
        for sibling, original in ((OTHER, b"i stale\n"), (CASE, b"d stale\n")):
            with self.subTest(sibling=sibling):
                with self.assertRaises(SchemaValidationError):
                    self.receipt(scope, sibling)
                self.write(sibling, "changed sibling\n")
                head, index = self.git("rev-parse", "HEAD"), self.git("write-tree")
                with self.assertRaises(git.GitError):
                    self.commit(scope, FILE)
                self.assertEqual((self.git("rev-parse", "HEAD"), self.git("write-tree")), (head, index))
                self.assertEqual((self.repo / sibling).read_bytes(), b"changed sibling\n")
                self.write(sibling, original)
        self.write(FILE, "fixed literal\n")
        result = self.commit(scope, FILE)
        self.assertEqual([(f.path, f.operation, f.source) for f in result.files],
                         [(FILE, "modify", None)])
        self.assertEqual(result.candidate.candidate_id, "C2")
        self.assertEqual(result.candidate.tree_sha, self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(self.git("show", "HEAD:" + OTHER), "i stale")
        self.assertEqual(self.git("show", "HEAD:" + CASE), "d stale")
        self.assertEqual(self.git("show", "HEAD:" + FILE), "fixed literal")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue(check_repair_delta(scope, result, self.receipt(scope, FILE)).ok)
        self.assertEqual(git.collect_repair_delta(self.repo, self.baseline, result.candidate), result)
        delivered = git.delivery_paths(self.repo, result.candidate)
        self.assertIn(FILE, delivered)
        self.assertIn(PRIOR, delivered)

    def test_legacy_plan_globs_and_exact_grants_remain_compatible(self):
        legacy = OuterScope((FILE,))
        self.assertTrue(legacy.permits(self.before, OTHER, "modify"))
        self.assertTrue(legacy.permits(self.before, CASE, "modify"))
        self.assertFalse(legacy.permits(self.before, FILE, "modify"))
        legacy_scope = RepairScope(
            self.baseline, legacy, ("B001",), (RepairPath("B001", OTHER, "modify", "required"),),
        )
        self.assertEqual(legacy_scope.allowed_files, (OTHER,))
        with self.assertRaises(SchemaValidationError):
            RepairScope(self.baseline, legacy, ("B001",), (RepairPath("B001", FILE, "modify", "required"),))
        wildcard = OuterScope(("ui/**", "tests/**"))
        for path in (FILE, OTHER, CASE, "ui/nested/new.tsx", "tests/new.py"):
            with self.subTest(path=path):
                self.assertTrue(wildcard.permits(self.before, path, "create"))
        grant = ExactGrant(self.before.node, self.before.cycle, "tests/new.py", "create", "B001")
        granted = OuterScope(("ui/**",), grants=(grant,))
        self.assertTrue(granted.permits(self.before, "tests/new.py", "create", "B001"))
        for issue in ("", "B002"):
            self.assertFalse(granted.permits(self.before, "tests/new.py", "create", issue))
            with self.assertRaises(SchemaValidationError):
                RepairScope(self.baseline, granted, (issue,), (RepairPath(issue, "tests/new.py", "create", "new"),))
        for path, operation in (("tests/new.py", "modify"), ("tests/other.py", "create")):
            with self.subTest(path=path, operation=operation):
                self.assertFalse(granted.permits(self.before, path, operation, "B001"))
        sibling = replace(self.before, node=replace(self.before.node, target_id="T2"))
        later = replace(self.before, cycle=self.before.cycle + 1)
        self.assertFalse(granted.permits(sibling, "tests/new.py", "create", "B001"))
        self.assertFalse(granted.permits(later, "tests/new.py", "create", "B001"))
        scope = RepairScope(self.baseline, granted, ("B001",), (
            RepairPath("B001", FILE, "modify", "required"),
            RepairPath("B001", "tests/new.py", "create", "approved regression"),
        ))
        self.assertEqual(scope.allowed_files, (FILE, "tests/new.py"))
        with self.assertRaises(SchemaValidationError):
            RepairScope(self.baseline, granted, ("B001",), (
                RepairPath("B001", FILE, "modify", "required"),
                RepairPath("B001", "tests/other.py", "create", "unapproved"),
            ))
        wrong_node = OuterScope(("ui/**",), grants=(replace(grant, node=sibling.node),))
        with self.assertRaises(SchemaValidationError):
            RepairScope(self.baseline, wrong_node, ("B001",),
                        (RepairPath("B001", "tests/new.py", "create", "required"),))

    def test_dependencies_regression_test_log_and_new_files(self):
        new_test = "tests/test_new_regression.py"
        new_log = "logs/repair-new.log"
        new_ui = "ui/new_component.tsx"
        scope = self.scope((
            (FILE, "modify"), (new_test, "create"), (new_log, "create"),
            (new_ui, "create"), (EXISTING_LOG, "modify"),
        ), outer=("ui/**", "tests/**", "logs/**"))
        self.assertTrue(scope.outer.permits(self.before, new_test, "create"))
        self.write(FILE, "fixed with dependencies\n")
        self.write(new_test, "def test_regression():\n    pass\n")
        self.write(new_log, "repair log\n")
        self.write(new_ui, "component\n")
        self.write(EXISTING_LOG, "updated log\n")
        result = self.commit(scope, *scope.allowed_files)
        files = {f.path: f for f in result.files}
        self.assertEqual(set(files), {FILE, new_test, new_log, new_ui, EXISTING_LOG})
        self.assertEqual(files[FILE].operation, "modify")
        self.assertEqual(files[EXISTING_LOG].operation, "modify")
        for path in (new_test, new_log, new_ui):
            self.assertEqual(files[path].operation, "create")
            self.assertIn(path, self.tracked())
        self.assertEqual(self.git("show", "HEAD:" + new_test), "def test_regression():\n    pass")
        self.assertEqual(self.git("show", "HEAD:" + new_log), "repair log")
        self.assertEqual(self.git("show", "HEAD:" + new_ui), "component")
        self.assertEqual(self.git("show", "HEAD:" + EXISTING_LOG), "updated log")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue(check_repair_delta(scope, result, self.receipt(scope, *scope.allowed_files)).ok)

    def test_unauthorized_addition_unrelated_file_and_empty_intersection(self):
        scope = self.scope(((FILE, "modify"),), outer=("ui/**", "tests/**", "logs/**"))
        hidden = "tests/unrelated_new.py"
        self.write(FILE, "fixed\n")
        self.write(hidden, "unrelated\n")
        head, index = self.git("rev-parse", "HEAD"), self.git("write-tree")
        with self.assertRaisesRegex(git.GitError, "Unauthorized"):
            self.commit(scope, FILE)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("write-tree")), (head, index))
        self.assertEqual((self.repo / hidden).read_bytes(), b"unrelated\n")
        (self.repo / hidden).unlink()
        self.write(FILE, "broken\n")
        self.write(EXISTING_TEST, "changed unrelated\n")
        with self.assertRaisesRegex(git.GitError, "Unauthorized"):
            self.commit(scope, FILE)
        self.assertEqual(self.git("show", "HEAD:" + EXISTING_TEST), "existing")
        self.write(EXISTING_TEST, "existing\n")
        with self.assertRaises(SchemaValidationError):
            self.scope((("src/outside.py", "create"),), outer=("ui/**", "tests/**"))
        blank = OuterScope(())
        self.assertFalse(blank.permits(self.before, FILE, "modify"))
        with self.assertRaises(SchemaValidationError):
            RepairScope(self.baseline, blank, ("B001",),
                        (RepairPath("B001", FILE, "modify", "required"),))
        fallback = OuterScope((), delivery_files=(FILE,))
        self.assertTrue(fallback.permits(self.before, FILE, "modify"))
        self.assertFalse(fallback.permits(self.before, "tests/unrelated_new.py", "create"))
        fallback_scope = RepairScope(self.baseline, fallback, ("B001",), (
            RepairPath("B001", FILE, "modify", "required"),
        ))
        self.assertEqual(fallback_scope.allowed_files, (FILE,))
        with self.assertRaises(SchemaValidationError):
            self.scope((("tests/unrelated_new.py", "create"),), outer=("ui/**",))
        after = replace(self.before, candidate_id="C9", candidate_sha="a" * 40, tree_sha="b" * 40)
        manifest = DeltaManifest(self.baseline, after, (
            FileDelta("tests/unrelated_new.py", "create", (ChangeBlock("H1", "patch"),)),
        ), complete=True)
        check = check_repair_delta(scope, manifest, self.receipt(scope, FILE))
        self.assertFalse(check.ok)
        self.assertTrue(any("Unauthorized or undeclared create" in error for error in check.violations))

    def test_delete_operation_requires_declaration(self):
        scope = self.scope(((FILE, "modify"),), outer=("ui/**",))
        (self.repo / DELETE).unlink()
        head, index = self.git("rev-parse", "HEAD"), self.git("write-tree")
        with self.assertRaises(git.GitError):
            self.commit(scope, FILE)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("write-tree")), (head, index))
        self.assertFalse((self.repo / DELETE).exists())
        self.write(DELETE, "delete me\n")
        delete_scope = self.scope(((DELETE, "delete"),), outer=("ui/**",))
        (self.repo / DELETE).unlink()
        result = self.commit(delete_scope, DELETE)
        self.assertEqual([(f.path, f.operation) for f in result.files], [(DELETE, "delete")])
        self.assertNotIn(DELETE, self.tracked())
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue(check_repair_delta(delete_scope, result, self.receipt(delete_scope, DELETE)).ok)

    def test_rename_requires_both_staged_endpoints(self):
        staged_scope = self.scope(((OLD, "rename"), (NEW, "rename")), outer=("ui/**",))
        self.git("mv", OLD, NEW)
        head, index = self.git("rev-parse", "HEAD"), self.git("write-tree")
        for entries in (((OLD, "rename"),), ((NEW, "rename"),)):
            side = self.scope(entries, outer=("ui/**",))
            with self.subTest(entries=entries), self.assertRaises(git.GitError):
                self.commit(side, *(p.path for p in side.paths))
            self.assertEqual((self.git("rev-parse", "HEAD"), self.git("write-tree")), (head, index))
        for declared in ((OLD,), (NEW,)):
            with self.subTest(declared=declared), self.assertRaises(git.GitError):
                git.commit_repair_changes(self.repo, "repair", staged_scope,
                                          self.receipt(staged_scope, *declared), candidate_id="C2")
            self.assertEqual((self.git("rev-parse", "HEAD"), self.git("write-tree")), (head, index))
        result = self.commit(staged_scope, OLD, NEW)
        self.assertEqual(len(result.files), 1)
        renamed = result.files[0]
        self.assertEqual((renamed.path, renamed.source, renamed.operation, renamed.paths),
                         (NEW, OLD, "rename", (OLD, NEW)))
        self.assertIn(NEW, self.tracked())
        self.assertNotIn(OLD, self.tracked())
        self.assertEqual((self.repo / NEW).read_text(encoding="utf8"), RENAME_CONTENT)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue(check_repair_delta(staged_scope, result,
                                           self.receipt(staged_scope, OLD, NEW)).ok)

    def test_rename_from_working_tree_is_literal(self):
        new = "ui/新 文件名 [v2].tsx"
        (self.repo / OLD).rename(self.repo / new)
        head, index = self.git("rev-parse", "HEAD"), self.git("write-tree")
        one_sided = self.scope(((OLD, "rename"),), outer=("ui/**",))
        with self.assertRaises(git.GitError):
            self.commit(one_sided, OLD)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("write-tree")), (head, index))
        self.assertTrue((self.repo / new).exists())
        self.assertFalse((self.repo / OLD).exists())
        scope = self.scope(((OLD, "rename"), (new, "rename")), outer=("ui/**",))
        result = self.commit(scope, OLD, new)
        self.assertEqual([(f.path, f.source, f.operation) for f in result.files],
                         [(new, OLD, "rename")])
        self.assertIn(new, self.tracked())
        self.assertNotIn(OLD, self.tracked())
        self.assertEqual((self.repo / new).read_text(encoding="utf8"), RENAME_CONTENT)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_space_and_non_ascii_paths_are_literal(self):
        space_file = "ui/空格 [id].tsx"
        test_file = "tests/回归 case.py"
        scope = self.scope((
            (UNICODE, "modify"), (space_file, "create"), (test_file, "create"),
        ), outer=("ui/**", "tests/**"))
        self.write(UNICODE, "unicode fixed\n")
        self.write(space_file, "spaced\n")
        self.write(test_file, "def test_unicode():\n    pass\n")
        result = self.commit(scope, *scope.allowed_files)
        self.assertEqual({(f.path, f.operation) for f in result.files}, {
            (UNICODE, "modify"), (space_file, "create"), (test_file, "create"),
        })
        for path in (space_file, test_file):
            self.assertIn(path, self.tracked())
        self.assertEqual(self.git("show", "HEAD:" + space_file), "spaced")
        self.assertEqual(self.git("show", "HEAD:" + test_file), "def test_unicode():\n    pass")
        self.assertEqual(self.git("show", "HEAD:" + OTHER), "i stale")
        self.assertEqual(self.git("show", "HEAD:" + CASE), "d stale")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_case_collision_and_conflicting_paths_rejected(self):
        upper_scope = self.scope((("ui/I.tsx", "create"),), outer=("ui/**",))
        with self.assertRaisesRegex(git.GitError, "collision|canonical"):
            git.validate_repair_paths(self.repo, upper_scope)
        with self.assertRaises(SchemaValidationError):
            self.scope(((OTHER, "modify"), ("ui/I.tsx", "modify")), outer=("ui/**",))
        parent_scope = self.scope(((FILE + "/child.tsx", "create"),), outer=("ui/**",))
        with self.assertRaisesRegex(git.GitError, "parent"):
            git.validate_repair_paths(self.repo, parent_scope)
        dir_scope = self.scope((("ui", "modify"),), outer=("ui/**",))
        with self.assertRaisesRegex(git.GitError, "Expected repair file"):
            git.validate_repair_paths(self.repo, dir_scope)
        for path in ("../x", "ui/../x", "C:/x", "/x", "ui/*", ".git/config", ".baton/db",
                     "ui/CON.tsx", "ui/name."):
            with self.subTest(path=path), self.assertRaises(SchemaValidationError):
                self.scope(((path, "create"),), outer=("**",))

    def test_protected_paths_copy_shared_runtime_and_links(self):
        config = "config/local.json"
        content = b"{}"
        self.write(config, content)
        digest = hashlib.sha256(content).hexdigest()
        git._save_preset_meta(self.repo, {"shared_dirs": ["vendor"], "copy_files": {config: digest}})
        for path, operation in (("vendor/pkg/a.js", "create"), (config, "modify")):
            with self.subTest(path=path):
                scope = self.scope(((path, operation),), outer=("**",))
                with self.assertRaisesRegex(git.GitError, "Protected"):
                    git.validate_repair_paths(self.repo, scope)
        protected = OuterScope(("**",), protected=("ui/private",))
        for path in ("ui/private", "ui/private/file.tsx", "UI/PRIVATE/file.tsx"):
            with self.subTest(protected=path):
                self.assertFalse(protected.permits(self.before, path, "modify"))
        self.assertTrue(protected.permits(self.before, "ui/private2/file.tsx", "modify"))
        for path in (".baton/run", "web/dist/app.js", "ui/__pycache__/x.pyc",
                     "ui/node_modules/pkg/index.js"):
            with self.subTest(ephemeral=path), self.assertRaises(SchemaValidationError):
                self.scope(((path, "create"),), outer=("**",))
        self.write(FILE, "fixed\n")
        self.write(".baton/run", "metadata\n")
        head, index = self.git("rev-parse", "HEAD"), self.git("write-tree")
        with self.assertRaisesRegex(git.GitError, "Protected"):
            self.commit(self.scope(((FILE, "modify"),), outer=("ui/**",)), FILE)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("write-tree")), (head, index))
        self.assertEqual((self.repo / ".baton/run").read_bytes(), b"metadata\n")
        self.write(FILE, "broken\n")
        target = self.root / "outside-target"
        target.mkdir()
        link = self.repo / "ui" / "link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           check=True, capture_output=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        try:
            scope = self.scope((("ui/link/escape.tsx", "create"),), outer=("ui/**",))
            with self.assertRaisesRegex(git.GitError, "link|reparse"):
                git.validate_repair_paths(self.repo, scope)
        finally:
            link.rmdir() if os.name == "nt" else link.unlink()

    def test_staged_authorized_change_commits_once(self):
        self.write(FILE, "staged fixed\n")
        self.git("add", FILE)
        scope = self.scope(((FILE, "modify"),), outer=("ui/**",))
        result = self.commit(scope, FILE)
        self.assertEqual(self.git("rev-parse", "HEAD"), result.candidate.candidate_sha)
        self.assertEqual(self.git("rev-parse", "HEAD^"), self.before.candidate_sha)
        self.assertEqual(self.git("show", "HEAD:" + FILE), "staged fixed")
        self.assertEqual([(f.path, f.operation) for f in result.files], [(FILE, "modify")])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertTrue(check_repair_delta(scope, result, self.receipt(scope, FILE)).ok)

    def test_staged_unauthorized_change_is_detected(self):
        scope = self.scope(((FILE, "modify"),), outer=("ui/**",))
        self.write(FILE, "fixed\n")
        self.write(EXISTING_TEST, "hidden staged\n")
        self.git("add", ".")
        head, index = self.git("rev-parse", "HEAD"), self.git("write-tree")
        status = self.git("status", "--porcelain")
        with self.assertRaises(git.GitError):
            self.commit(scope, FILE)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("write-tree"), index)
        self.assertEqual(self.git("status", "--porcelain"), status)
        self.assertEqual((self.repo / EXISTING_TEST).read_bytes(), b"hidden staged\n")

    def test_worker_self_commit_is_revalidated_without_duplicate(self):
        new_test = "tests/test_self_committed.py"
        self.write(FILE, "fixed by worker\n")
        self.git("add", FILE)
        self.git("commit", "-qm", "worker fix")
        self.write(new_test, "def test_worker():\n    pass\n")
        self.git("add", ".")
        self.git("commit", "-qm", "worker regression")
        self_head = self.git("rev-parse", "HEAD")
        count = self.git("rev-list", "--count", "HEAD")
        scope = self.scope(((FILE, "modify"), (new_test, "create")), outer=("ui/**", "tests/**"))
        result = self.commit(scope, FILE, new_test)
        self.assertEqual(result.candidate.candidate_sha, self_head)
        self.assertEqual(result.candidate.tree_sha, self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(self.git("rev-parse", "HEAD"), self_head)
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), count)
        self.assertEqual(self.git("show", "HEAD:" + PRIOR), "already accepted")
        self.assertEqual({(f.path, f.operation) for f in result.files},
                         {(FILE, "modify"), (new_test, "create")})
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "target"), self.before.candidate_sha)
        self.assertTrue(check_repair_delta(scope, result,
                                           self.receipt(scope, FILE, new_test)).ok)

    def test_worker_self_commit_with_unauthorized_file_is_rejected(self):
        self.write(FILE, "fixed\n")
        self.write(EXISTING_TEST, "unrelated self commit\n")
        self.git("add", ".")
        self.git("commit", "-qm", "worker self commit with extra")
        head = self.git("rev-parse", "HEAD")
        count = self.git("rev-list", "--count", "HEAD")
        target = self.git("rev-parse", "target")
        scope = self.scope(((FILE, "modify"),), outer=("ui/**",))
        with self.assertRaisesRegex(git.GitError, "Unauthorized"):
            self.commit(scope, FILE)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), count)
        self.assertEqual(self.git("rev-parse", "target"), target)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("show", "HEAD:" + EXISTING_TEST), "unrelated self commit")

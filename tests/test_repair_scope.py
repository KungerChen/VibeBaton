"""Golden path for M4 collectors and M5 candidate validation, entirely offline."""
import json
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from vibebaton.review_repair import (
    AcceptedReview, Candidate, ChangeBlock, CommandReceipt, CriterionRef, DeltaManifest, ExactGrant,
    FileDelta, Finding, Issue, IssueStatus, NodeKey, NodeState, OuterScope, RepairBaseline,
    RepairPath, RepairRound, RepairScope, Review, ReviewRequest, ValidationRound, check_repair_delta, repair_worker_input,
    validate_gate_suite, validate_repair_receipt,
)
from vibebaton.schemas import SchemaValidationError, VerdictKind

FILE = "ui/[id].tsx"
TEST = "tests/回归 case.py"
NODE = NodeKey("run", "task", "T1")
BEFORE = Candidate(NODE, 0, "C17", "base", "before", "tree1")
AFTER = replace(BEFORE, candidate_id="C18", candidate_sha="after", tree_sha="tree2")
BASE = RepairBaseline(BEFORE, 1)
PATH = RepairPath("B002", FILE, "modify", "responsible function")
SCOPE = RepairScope(BASE, OuterScope(("ui/**", "tests/**")), ("B002",),
                    (PATH, RepairPath("B002", TEST, "create", "regression")))
ROW = dict(id="B002", action="as_suggested", files=[FILE], reason="fix lookup",
           verification="reproduced and reran lookup test")


def receipt(*rows, scope=SCOPE):
    return validate_repair_receipt(json.dumps(dict(candidate_id="C17", repairs=rows)), scope)


def manifest(*files):
    return DeltaManifest(BASE, AFTER, tuple(files), complete=True)


EDIT = FileDelta(FILE, "modify", (ChangeBlock("H1", "lookup patch"),))


class RepairScopeTests(unittest.TestCase):
    def test_worker_input(self):
        finding = Finding(FILE, "behavior", "wrong preset", "AC13", "fix lookup", "test both", 12)
        issues = (Issue("B001", replace(finding, message="prior"), IssueStatus.RESOLVED, ()),
                  Issue("B002", finding, IssueStatus.OPEN, ()),
                  Issue("B003", replace(finding, message="regression"), IssueStatus.REOPENED, ()))
        request = ReviewRequest("R1", BEFORE, "task", (), ())
        review = Review(request, "reviewer", VerdictKind.MINOR_FIX, "optional optimization",
                        nitpicks=("provider_listed",))
        state = NodeState(NODE, 0, 2, BEFORE, issues=issues, reviews=(AcceptedReview(review, review.verdict),))
        clause = CriterionRef("AC13", "hash", 13, "x" * 4000 + "original criterion")
        scope = replace(SCOPE, issue_ids=("B002", "B003"), paths=(*SCOPE.paths, replace(PATH, issue_id="B003")))
        data = repair_worker_input(state, scope, (clause,), goal="preset", gate_result="failed")
        self.assertEqual([i["id"] for i in data["must_fix"]], ["B002", "B003"])
        self.assertEqual([i["id"] for i in data["must_preserve"]], ["B001"])
        self.assertEqual(data["must_fix"][1]["clause"], asdict(clause))
        self.assertEqual(data["must_fix"][0]["finding"], asdict(finding))
        self.assertNotIn("provider_listed", json.dumps(data))
        self.assertNotIn("optional optimization", json.dumps(data))
        active = RepairRound(1, "R1", BEFORE, scope.issue_ids, scope.allowed_files, "worker", "charged")
        retry = replace(state, rounds=(active,), repairs_used=1)
        self.assertEqual(repair_worker_input(retry, scope, (clause,), goal="preset", gate_result="failed"), data)
        extra = replace(PATH, path="ui/extra.tsx")
        for changed in (replace(scope, baseline=replace(BASE, round=2)),
                        replace(scope, paths=(*scope.paths, extra))):
            with self.assertRaises(SchemaValidationError):
                repair_worker_input(retry, changed, (clause,), goal="preset", gate_result="failed")
        self.assertEqual(retry.repairs_used, 1)
        self.assertEqual(retry.rounds, (active,))
        for s, refs in ((SCOPE, (clause,)), (scope, ())):
            with self.assertRaises(SchemaValidationError):
                repair_worker_input(state, s, refs, goal="preset", gate_result="failed")
        template = (Path(__file__).parents[1] / "src/vibebaton/prompts/repair_v1_worker.md").read_text("utf8")
        example = json.loads(template.split("```json")[1].split("```")[0])
        paths = tuple(replace(PATH, path=p) for p in example["repairs"][0]["files"])
        validate_repair_receipt(example, replace(SCOPE, outer=OuterScope(("**",)), paths=paths))

    def test_exact_intersection(self):
        for path in ("ui/i.tsx", "ui/d.tsx", "ui/[ID].tsx", "ui/other.tsx"):
            with self.subTest(path=path):
                self.assertFalse(check_repair_delta(SCOPE, manifest(replace(EDIT, path=path)), receipt(ROW)).ok)
                with self.assertRaises(SchemaValidationError):
                    receipt(dict(ROW, files=[path]))
        for path in ("../x", "ui/../x", "C:/x", "/x", "ui/*", ".git/config", ".baton/db", "ui/link/x"):
            with self.subTest(path=path), self.assertRaises(SchemaValidationError):
                replace(SCOPE, outer=OuterScope(("**",), protected=("ui/link",)), paths=(replace(PATH, path=path),))
        with self.assertRaises(SchemaValidationError):
            replace(SCOPE, paths=(PATH, replace(PATH, path=FILE.upper())))
        with self.assertRaises(SchemaValidationError):
            replace(SCOPE, paths=(), issue_ids=())
        # Original plan character classes retain their meaning.
        replace(SCOPE, outer=OuterScope((FILE,)), paths=(replace(PATH, path="ui/i.tsx"),))
        grant = ExactGrant(NODE, 0, TEST, "create")
        outer = OuterScope(delivery_files=(FILE,), grants=(grant,))
        replace(SCOPE, outer=outer)
        for wrong in (replace(grant, cycle=1), replace(grant, operation="modify"),
                      replace(grant, node=replace(NODE, target_id="T2"))):
            with self.assertRaises(SchemaValidationError):
                replace(SCOPE, outer=replace(outer, grants=(wrong,)))
        for invalid in (OuterScope(), OuterScope(("ui/**",)), OuterScope((FILE,))):
            with self.assertRaises(SchemaValidationError):
                replace(SCOPE, outer=invalid)

    def test_receipt_is_not_closure(self):
        for rows in ((), (ROW, ROW), (dict(ROW, id="fake"),), (dict(ROW, files=[]),),
                     (dict(ROW, files=[FILE, FILE]),), (dict(ROW, action="resolved"),),
                     (dict(ROW, verification=""),), (dict(ROW, action="alternative", reason=" "),),
                     (dict(ROW, action="blocked", reason=""),)):
            with self.subTest(rows=rows), self.assertRaises(SchemaValidationError):
                receipt(*rows)
        for raw in ("", "{}", '{"candidate_id":"old","candidate_id":"C17","repairs":[]}',
                    dict(candidate_id="C16", repairs=[ROW])):
            with self.assertRaises(SchemaValidationError):
                validate_repair_receipt(raw, SCOPE)
        blocked = receipt(dict(ROW, action="blocked", files=[], reason="needs permission"))
        self.assertFalse(check_repair_delta(SCOPE, manifest(), blocked).ok)
        valid = receipt(dict(ROW, action="alternative", reason="old API must stay compatible"))
        self.assertTrue(check_repair_delta(SCOPE, manifest(EDIT), valid).ok)
        for bad in (manifest(), replace(manifest(EDIT), complete=False),
                    replace(manifest(EDIT), baseline=replace(BASE, round=2)),
                    replace(manifest(EDIT), candidate=replace(AFTER, tree_sha=BEFORE.tree_sha)),
                    manifest(replace(EDIT, operation="delete")), manifest(replace(EDIT, blocks=()))):
            self.assertFalse(check_repair_delta(SCOPE, bad, valid).ok)
        self.assertFalse(check_repair_delta(SCOPE, manifest(EDIT), receipt(dict(ROW, files=[FILE, TEST]))).ok)

    def test_rename_and_suspicion(self):
        new = "ui/新 文件.tsx"
        paths = tuple(replace(PATH, path=p, operation="rename") for p in (FILE, new))
        delta = manifest(FileDelta(new, "rename", EDIT.blocks, source=FILE))
        scope = replace(SCOPE, paths=paths)
        both = receipt(dict(ROW, files=[FILE, new]), scope=scope)
        self.assertTrue(check_repair_delta(scope, delta, both).ok)
        for end in paths:
            partial = replace(scope, paths=(end,))
            one = receipt(dict(ROW, files=[end.path]), scope=partial)
            self.assertFalse(check_repair_delta(partial, delta, one).ok)
            self.assertFalse(check_repair_delta(partial, delta, both).ok)
        blocks = tuple(ChangeBlock(f"H{i}", "x" * 1000) for i in range(1, 51))
        normal = manifest(replace(EDIT, blocks=blocks))
        self.assertEqual(normal.suspicious_ids, ())
        last = ChangeBlock("H51", "provider_listed patch", "different function")
        suspect = manifest(replace(EDIT, blocks=(*blocks, last)))
        self.assertTrue(check_repair_delta(SCOPE, suspect, receipt(ROW)).ok)
        self.assertEqual(suspect.suspicious_ids, ("H51",))
        self.assertNotEqual(last.digest, blocks[0].digest)

    def test_normal_and_conflict_candidates(self):
        conflict = replace(AFTER, candidate_id="C19", candidate_sha="resolved", tree_sha="tree3")
        for candidate in (AFTER, conflict):
            validation = ValidationRound(candidate, "suite", ("test", "test"))
            a = CommandReceipt(validation, 1, 2, "test", "log1", 0)
            b = replace(a, ordinal=2, log_key="log2")
            suite = validate_gate_suite(validation, (a, b), observed=candidate, clean=True)
            self.assertEqual(suite.receipt_ids, ("G1", "G2"))
            self.assertEqual(suite.candidate, candidate)
            self.assertIsNone(validate_gate_suite(replace(validation, commands=()), (), observed=candidate, clean=True))
            for bad in (a, replace(b, total=1), replace(b, command="skip"), replace(b, exit_code=False),
                        replace(b, environment_error=True), replace(b, exit_code=1), replace(b, log_key="log1"),
                        replace(b, validation=replace(validation, gate_suite_id="old")),
                        replace(b, validation=replace(validation, candidate=BEFORE))):
                with self.subTest(bad=bad), self.assertRaises(SchemaValidationError):
                    validate_gate_suite(validation, (a, bad), observed=candidate, clean=True)
            for rows, observed, clean in (((a,), candidate, True), ((a, b), candidate, False),
                                          ((a, b), replace(candidate, candidate_sha="moved"), True)):
                with self.assertRaises(SchemaValidationError):
                    validate_gate_suite(validation, rows, observed=observed, clean=clean)


class GitRepairExample(unittest.TestCase):
    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                               "-c", "commit.gpgsign=false", *args], cwd=self.root, check=True,
                              capture_output=True, encoding="utf8").stdout.rstrip("\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        (self.root / "ui").mkdir()
        (self.root / FILE).write_text("broken\n")
        self.git("add", ".")
        self.git("commit", "-qm", "node start")
        self.start = self.git("rev-parse", "HEAD")
        (self.root / "prior").write_text("already accepted")
        self.git("add", ".")
        self.git("commit", "-qm", "repair input")

    def candidate(self, key):
        return Candidate(NODE, 0, key, self.start, self.git("rev-parse", "HEAD"),
                         self.git("rev-parse", "HEAD^{tree}"))

    def test_git_rename_both_literal_endpoints(self):
        before = self.candidate("C17")
        new = "ui/新 文件.tsx"
        self.git("mv", FILE, new)
        self.git("commit", "-qm", "rename")
        after = self.candidate("C18")
        status = self.git("diff", "-M", "--name-status", "-z", before.candidate_sha, after.candidate_sha)
        kind, source, dest, _ = status.split("\0")
        self.assertEqual((kind, source, dest), ("R100", FILE, new))
        patch = self.git("diff", "-M", before.candidate_sha, after.candidate_sha)
        record = FileDelta(dest, "rename", (ChangeBlock("H1", patch),), source)
        delta = DeltaManifest(RepairBaseline(before, 1), after, (record,), complete=True)
        for names in ((FILE,), (new,), (FILE, new)):
            paths = tuple(replace(PATH, path=p, operation="rename") for p in names)
            scope = replace(SCOPE, baseline=delta.baseline, paths=paths)
            changes = receipt(dict(ROW, files=list(names)), scope=scope)
            result = check_repair_delta(scope, delta, changes)
            self.assertEqual(result.ok, len(names) == 2, result.violations)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_staged_and_self_committed_delta_from_round_input(self):
        before = self.candidate("C17")
        scope = replace(SCOPE, baseline=RepairBaseline(before, 1))
        (self.root / FILE).write_text("fixed\n")
        self.git("add", ".")
        self.git("commit", "-qm", "worker self commit")
        (self.root / "tests").mkdir()
        (self.root / TEST).write_text("regression\n")
        self.git("add", ".")
        staged = self.git("diff", "--cached", "--name-only", "-z", before.candidate_sha)
        self.assertEqual(set(staged.split("\0")[:-1]), {FILE, TEST})
        self.git("commit", "-qm", "seal staged changes")
        after = self.candidate("C18")
        files = []
        for n, path in enumerate(staged.split("\0")[:-1], 1):
            patch = self.git("--literal-pathspecs", "diff", before.candidate_sha, after.candidate_sha, "--", path)
            files.append(FileDelta(path, "create" if path == TEST else "modify", (ChangeBlock(f"H{n}", patch),)))
        delta = DeltaManifest(scope.baseline, after, tuple(files), complete=True)
        both = receipt(dict(ROW, files=[FILE, TEST]), scope=scope)
        head = self.git("status", "--porcelain")
        self.assertEqual(head, "")
        for changes, ok in ((both, True), (receipt(ROW, scope=scope), False),
                            (replace(both, baseline=BASE), False)):
            result = check_repair_delta(scope, delta, changes)
            self.assertEqual(result.ok, ok, result.violations)
            if ok:
                self.assertEqual(set(result.associations), {("B002", FILE), ("B002", TEST)})
        self.assertEqual(self.candidate("C18"), after)
        self.assertEqual(self.git("status", "--porcelain"), head)
        self.assertEqual((self.root / "prior").read_text(), "already accepted")

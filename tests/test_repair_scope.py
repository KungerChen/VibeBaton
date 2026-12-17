"""Golden path for M4 collectors and M5 candidate validation, entirely offline."""
import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.test_engine_poll_and_cleanup import EngineHarness
from tests.test_repair_routing import BACKUP, EXPERT, WORKER, entry, routing
from vibebaton import evidence, gates, git_ops, review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.config import ProviderConfig, RoleConfig
from vibebaton.engine import RepairStopped
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec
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


class ScopedEngineTests(EngineHarness):
    """Real linked worktrees, store, dispatch and gates. Only the provider is scripted."""
    git_command = GitRepairExample.git

    def setUp(self):
        super().setUp()
        self.root = self.repo
        self.git_command("init", "-q")
        self.git_command("config", "user.name", "test")
        self.git_command("config", "user.email", "test@example.invalid")
        (self.root / "ui").mkdir()
        (self.root / FILE).write_text("broken\n")
        self.git_command("add", "ui")
        self.git_command("commit", "-qm", "base")
        self.start = self.git_command("rev-parse", "HEAD")
        self.root = self.repo / ".baton" / "candidate"
        git_ops.create_worktree(self.repo, self.root, "source", self.start)
        self.enterContext(patch("vibebaton.engine.run_gate_suite", gates.run_gate_suite))
        cfg = self.engine.cfg
        cfg.providers.clear()
        for t in (WORKER, BACKUP):
            cfg.providers[t.provider] = ProviderConfig(t.provider, command=["worker", "{model_name}", "{effort}", "{speed}"])
        for t in (WORKER, EXPERT):
            cfg.roles[t.role] = RoleConfig(t.role, t.provider, t.spec)
        cfg.roles["milestone_reviewer"] = RoleConfig("milestone_reviewer", BACKUP.provider, BACKUP.spec)
        models = [entry(t, efforts=("medium", "high")) for t in (WORKER, EXPERT, BACKUP)]
        self.enterContext(patch("vibebaton.model_catalog.get_model_catalog", return_value={"models": models}))
        self.enterContext(patch("vibebaton.panel_ranking.read_scene_ranking", return_value=routing().ranking))

    def start_run(self, command="", *, paths=("ui/**",), milestone=False):
        self.node = NodeKey("run", "milestone", "M1") if milestone else NODE
        self.before = Candidate(self.node, 0, "C17", self.start, self.start, self.git_command("rev-parse", "HEAD^{tree}"))
        self.rfc_path.write_text("## Verification & Acceptance Criteria\n1. Preserve lookup.\n")
        self.store.create_run(self.repo, self.rfc_path, run_id="run")
        task = TaskSpec("T1", "lookup", domain="backend", allowed_paths=list(paths),
                        verify_cmd=command, max_self_heal=1)
        plan = MilestoneSpec("M1", "delivery", tasks=[task], gate_commands=[command]*2 if command else [])
        self.store.register_plan("run", PlanDAG("1", "small", [plan]))
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'",
                         (json.dumps(dict(run_id="run", repair_contract=1)),))
        request = ReviewRequest("R1", self.before, self.node.node_kind, (), ())
        state = NodeState(self.node, 0, 2, self.before, pending=rr.Pending("review", request))
        self.store.commit_repair(self.node, state, expected_revision=None, operation_id="start", request_id=None)
        finding = Finding(FILE, "bug", "wrong preset", "AC-1", "fix lookup", "run test", 1)
        review = Review(request, "reviewer", VerdictKind.MINOR_FIX, "provider_listed", (finding,))
        self.store.commit_repair(self.node, review, expected_revision=0, operation_id="review", request_id="R1")

    def events(self, kind):
        return [evidence._payload(e) for e in self.store.get_events("run", limit=-1) if e["kind"] == kind]

    def run_repair(self, **kwargs):
        return self.engine.run_scoped_repair(self.node, self.root, max_chars=100000, **kwargs)

    def reply(self, **changes):
        row = dict(ROW, id="B001")
        row.update(changes)
        return CLIResult("ok", 0, json.dumps(dict(candidate_id="C17", repairs=[row])), "", 0, [])

    async def test_request_no_dispatch_then_blocked(self):
        self.start_run(paths=())
        for grant in ((), (ExactGrant(NODE, 1, FILE, "modify"),), (ExactGrant(NODE, 0, FILE, "create"),)):
            with self.subTest(grant=grant):
                request = await self.run_repair(grants=grant)
                self.assertEqual(request.missing[0].path, FILE)
                self.assertEqual(self.store.get_repair_state(NODE).repairs_used, 0)
                self.cli.assert_not_called()
        self.cli.return_value = self.reply(action="blocked", files=[])
        with self.assertRaisesRegex(RepairStopped, "blocked"):
            await self.run_repair(grants=(ExactGrant(NODE, 0, FILE, "modify"),))
        self.assertEqual(self.store.get_repair_state(NODE).repairs_used, 1)
        self.assertEqual(self.events("repair_scope_checked")[-1]["result"], "blocked")
        self.assertEqual(self.git_command("rev-parse", "HEAD"), self.start)

    async def test_real_self_heal_and_review_sample(self):
        self.start_run('python -c "from pathlib import Path; assert Path(\'ui/[id].tsx\').read_text().startswith(\'fixed\')"')

        def worker(*args, **kw):
            value = "bad" if self.cli.call_count == 1 else "fixed\n\ndef unrelated(): pass"
            (self.root / FILE).write_text(value + "\n")
            return self.reply()

        self.cli.side_effect = worker
        sample = await self.run_repair()
        self.assertEqual(self.cli.call_count, 2)
        self.assertEqual(self.store.get_task("run", "T1")["self_heal_count"], 1)
        state = self.store.get_repair_state(NODE)
        self.assertEqual((state.repairs_used, state.valid_rejects), (1, 1))
        self.assertEqual(state.issues[0].status, IssueStatus.PENDING_REVIEW)
        self.assertEqual(state.rounds[0].input_candidate, self.before)
        self.assertEqual(len(state.rounds[0].attempts), 2)
        self.assertEqual(sample.evidence.suspicious_ids, ("H1",))
        with self.assertRaises(SchemaValidationError):
            altered = replace(sample, evidence=replace(sample.evidence, suspicious_ids=()))
            altered.indexed_artifacts(self.store.get_events("run", limit=-1))
        self.assertIn("-broken", sample.artifacts["H1"])
        self.assertNotIn("-bad", sample.artifacts["H1"])
        self.assertEqual(self.events("repair_scope_checked")[-1]["result"], "pending_review")
        self.assertEqual([p["passed"] for p in self.events("gate_receipt")], [False, True])
        for call in self.events("role_invoked"):
            prompt = (self.engine._runtime_dir("run") / "prompts" / (call["artifact_key"] + ".md")).read_text("utf8")
            self.assertIn("Preserve lookup.", prompt)
            self.assertIn("B001", prompt)
            self.assertNotIn("provider_listed", prompt)
        self.assertEqual((self.repo / FILE).read_text(), "broken\n")

    async def test_isolated_mutating_gate(self):
        self.start_run('python -c "open(\'unexpected\', \'w\').close()"')
        with self.assertRaises(git_ops.GitError):
            await self.engine.validate_candidate(self.before, self.root)
        self.assertFalse((self.root / "unexpected").exists())
        self.assertEqual(len(self.events("gate_started")), 1)
        self.assertFalse(self.events("gate_receipt"))

    async def test_milestone_does_not_inherit_task_grant(self):
        self.start_run("git status", paths=("tests/**",), milestone=True)
        request = await self.run_repair(grants=(ExactGrant(NODE, 0, FILE, "modify"),))
        self.assertEqual(request.missing[0].path, FILE)
        self.cli.assert_not_called()
        gates_index = await self.engine.validate_candidate(self.before, self.root)
        self.assertEqual(gates_index.suite.receipt_ids, ("G1", "G2"))
        self.assertEqual(len(self.events("gate_receipt")), 2)

    async def test_milestone_heal_charged_to_shared_budget(self):
        self.start_run('python -c "from pathlib import Path; assert Path(\'ui/[id].tsx\').read_text() == \'fixed\'"',
                       milestone=True)

        def worker(*args, **kw):
            (self.root / FILE).write_text("first" if self.cli.call_count == 1 else "fixed")
            return self.reply()

        self.cli.side_effect = worker
        sample = await self.run_repair()
        state = self.store.get_repair_state(self.node)
        self.assertEqual((state.repairs_used, state.valid_rejects), (2, 1))
        self.assertEqual(len(self.events("milestone_fix_round")), 2)
        self.assertEqual(state.rounds[-1].input_candidate, self.before)
        self.assertEqual(sample.evidence.gate_suite.receipt_ids, ("G1", "G2"))
        self.assertEqual([p["passed"] for p in self.events("gate_receipt")], [False, True, True])

    async def test_unrelated_staged_change_stops_before_commit(self):
        self.start_run("git status")

        def worker(*args, **kw):
            (self.root / FILE).write_text("fixed")
            (self.root / "ui/catalog.py").write_text("extra")
            self.git_command("add", "ui/catalog.py")
            return self.reply()

        self.cli.side_effect = worker
        with self.assertRaises(git_ops.GitError):
            await self.run_repair()
        self.assertFalse(self.events("gate_started"))
        self.assertEqual(self.git_command("rev-parse", "HEAD"), self.start)
        self.assertEqual(self.git_command("diff", "--cached", "--name-only"), "ui/catalog.py")
        self.assertEqual(self.events("repair_scope_checked")[-1]["result"], "rejected")
        self.assertEqual(self.store.get_repair_state(NODE).issues[0].status, IssueStatus.OPEN)

    async def test_no_command_no_synthetic_receipt(self):
        self.start_run()
        index = await self.engine.validate_candidate(self.before, self.root)
        self.assertIsNone(index.suite)
        with self.assertRaises(SchemaValidationError):
            await self.engine.validate_candidate(self.before, self.root, require_receipts=True)
        self.assertFalse(self.events("gate_started"))
        self.assertFalse(self.events("gate_receipt"))

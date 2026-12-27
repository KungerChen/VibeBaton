"""Golden path for M4 collectors and M5 candidate validation, entirely offline."""
import atexit
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from tests.test_engine_poll_and_cleanup import EngineHarness
from tests.test_repair_routing import BACKUP, EXPERT, WORKER, entry, routing
from vibebaton import evidence, gates, git_ops, review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.config import FallbackTarget, ProviderConfig, RoleConfig
from vibebaton.diagnosis import DiagnosisError
from vibebaton.engine import RepairStopped
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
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
        milestone = NodeKey(NODE.run_id, "milestone", "M1")
        candidate = replace(BEFORE, node=milestone)
        parent = NodeState(milestone, 0, 2, candidate, issues=issues)
        parent_scope = replace(scope, baseline=replace(BASE, candidate=candidate))
        data = repair_worker_input(parent, parent_scope, (clause,), goal="delivery",
                                   gate_result="failed", children=(state,))
        self.assertEqual([i["id"] for i in data["must_preserve"]], ["B001", "task/T1/B001"])
        for s, refs in ((SCOPE, (clause,)), (scope, ())):
            with self.assertRaises(SchemaValidationError):
                repair_worker_input(state, s, refs, goal="preset", gate_result="failed")
        template = (Path(__file__).parents[1] / "src/vibebaton/prompts/repair_v1_worker.md").read_text("utf8")
        example = json.loads(template.split("```json")[1].split("```")[0])
        paths = tuple(replace(PATH, path=p) for p in example["repairs"][0]["files"])
        fenced_scope = replace(SCOPE, outer=OuterScope(("**",)), paths=paths)
        validate_repair_receipt(example, fenced_scope)
        validate_repair_receipt(f"```json\n{json.dumps(example)}\n```\n", fenced_scope)
        validate_repair_receipt(f"Done. Summary:\n```json\n{json.dumps(example)}\n```\nAll tests passed.", fenced_scope)
        validate_repair_receipt(f"Completed repair:\n{json.dumps(example)}\nVerified.", fenced_scope)
        with self.assertRaises(SchemaValidationError):
            validate_repair_receipt(
                f"```json\n{json.dumps(example)}\n```\n```json\n{json.dumps(example)}\n```",
                fenced_scope,
            )
        with self.assertRaises(SchemaValidationError):
            validate_repair_receipt(f"{json.dumps(example)}\n{json.dumps(example)}", fenced_scope)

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
        grant = ExactGrant(NODE, 0, TEST, "create", "B002")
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
        for fields in (dict(reason="\ud800"), dict(verification="\udfff"), dict(files=["\ud800"]),
                       dict(action="blocked", files=[], reason="\ud800")):
            with self.assertRaisesRegex(SchemaValidationError, "encoding"):
                receipt(dict(ROW, **fields))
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


_SCOPED_TEMPLATE_LOCK = threading.Lock()
_SCOPED_TEMPLATE_DIR: tempfile.TemporaryDirectory[str] | None = None
_SCOPED_TEMPLATE_REPO: Path | None = None
_SCOPED_TEMPLATE_SHA: str = ""


def _get_scoped_template_repo() -> tuple[Path, str]:
    global _SCOPED_TEMPLATE_DIR, _SCOPED_TEMPLATE_REPO, _SCOPED_TEMPLATE_SHA
    with _SCOPED_TEMPLATE_LOCK:
        if _SCOPED_TEMPLATE_REPO is not None and _SCOPED_TEMPLATE_REPO.exists():
            return _SCOPED_TEMPLATE_REPO, _SCOPED_TEMPLATE_SHA
        tmp = tempfile.TemporaryDirectory(prefix="baton-scoped-tpl-")
        atexit.register(tmp.cleanup)
        repo = Path(tmp.name) / "repo"
        repo.mkdir()

        def run_git(*args: str) -> str:
            return subprocess.run(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", *args],
                cwd=repo, check=True, capture_output=True, encoding="utf8",
            ).stdout.rstrip("\n")

        run_git("init", "-q")
        run_git("config", "user.name", "test")
        run_git("config", "user.email", "test@example.invalid")
        (repo / "ui").mkdir()
        (repo / FILE).write_text("broken\n")
        run_git("add", "ui")
        run_git("commit", "-qm", "base")
        sha = run_git("rev-parse", "HEAD")
        _SCOPED_TEMPLATE_DIR = tmp
        _SCOPED_TEMPLATE_REPO = repo
        _SCOPED_TEMPLATE_SHA = sha
        return repo, sha


class ScopedEngineTests(EngineHarness):
    """Real linked worktrees, store, dispatch and gates. Only the provider is scripted."""
    git_command = GitRepairExample.git

    def setUp(self, *, create_candidate_worktree: bool = True, init_git: bool = True):
        super().setUp()
        self.root = self.repo
        if init_git:
            tpl_repo, self.start = _get_scoped_template_repo()
            shutil.copytree(tpl_repo, self.repo, dirs_exist_ok=True)
            if create_candidate_worktree:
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

    def start_run(self, command="", *, paths=("ui/**",), milestone=False, major=False, lean=False, retry_model=None):
        self.node = NodeKey("run", "milestone", "M1") if milestone else NODE
        self.before = Candidate(self.node, 0, "C17", self.start, self.start, self.git_command("rev-parse", "HEAD^{tree}"))
        self.rfc_path.write_text("## Constraints\nKeep API stable.\n## Verification & Acceptance Criteria\n"
                                 "PREAMBLE_FOR_LOOKUP\n1. Preserve lookup.\n"
                                 '```json\n{"value":"REQUIRED_JSON_VALUE"}\n```\n'
                                 "2. " + "x" * 3100 + "Retain aliases.\n")
        self.store.create_run(self.repo, self.rfc_path, run_id="run")
        task = TaskSpec("T1", "lookup", description="Resolve prior names", domain="backend", allowed_paths=list(paths),
                        verify_cmd=command, max_self_heal=1)
        if lean:
            task = replace(task, reviewer_role=None)
        plan = MilestoneSpec("M1", "delivery", tasks=[task], gate_commands=[command]*2 if command else [])
        self.store.register_plan("run", PlanDAG("1", "small", [plan]))
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'",
                         (json.dumps(dict(run_id="run", repair_contract=1)),))
        if retry_model:
            self.store.log_event("run", "failure_retried", payload={"task_ids": ["T1"], "retry_model": retry_model})
            self.before = replace(self.before, cycle=self.store.get_events("run", limit=-1)[-1]["id"])
        request = ReviewRequest("R1", self.before, self.node.node_kind, (), ())
        state = NodeState(self.node, self.before.cycle, 2, self.before, pending=rr.Pending("review", request))
        self.store.commit_repair(self.node, state, expected_revision=None, operation_id="start", request_id=None)
        finding = Finding(FILE, "bug", "wrong preset", "AC-1", "fix lookup", "run test", 1)
        verdict = VerdictKind.MAJOR_REWORK if major else VerdictKind.MINOR_FIX
        review = Review(request, "reviewer", verdict, "provider_listed",
                        (finding, replace(finding, tier="known_limitation", message="Offline lookup only")))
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
        for grant in ((), (ExactGrant(NODE, 1, FILE, "modify", "B001"),), (ExactGrant(NODE, 0, FILE, "create", "B001"),)):
            with self.subTest(grant=grant):
                request = await self.run_repair(grants=grant)
                self.assertEqual(request.missing[0].path, FILE)
                self.assertEqual(self.store.get_repair_state(NODE).repairs_used, 0)
                self.cli.assert_not_called()
        self.assertNotIn(FILE, json.dumps(self.events("repair_scope_checked")))
        self.cli.return_value = self.reply(action="blocked", files=[], reason="PRIVATE")
        with self.assertRaisesRegex(RepairStopped, "blocked"):
            await self.run_repair(grants=(ExactGrant(NODE, 0, FILE, "modify", "B001"),))
        self.assertEqual(self.store.get_repair_state(NODE).repairs_used, 1)
        self.assertEqual(self.events("repair_scope_checked")[-1]["result"], "blocked")
        self.assertNotIn("PRIVATE", json.dumps(self.events("repair_scope_checked")))
        self.assertEqual(self.git_command("rev-parse", "HEAD"), self.start)

    async def test_wrong_checkout_and_invalid_encoding_stop_before_git_or_gate(self):
        self.start_run("git status")
        other = self.repo / "foreign"
        other.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=other, check=True)
        for root in (other, self.repo, self.repo / "ui", self.root / "ui"):
            with self.assertRaises(RepairStopped):
                await self.engine.run_scoped_repair(self.node, root, max_chars=100000)
            self.cli.assert_not_called()
        self.cli.return_value = self.reply(reason="\ud800")
        with self.assertRaisesRegex(SchemaValidationError, "encoding"):
            await self.run_repair()
        self.assertEqual(self.events("repair_scope_checked")[-1]["result"], "rejected")
        self.assertEqual(self.store.get_repair_state(NODE).repairs_used, 1)
        self.assertFalse(self.events("gate_started"))
        self.assertEqual(self.git_command("rev-parse", "HEAD"), self.start)

    async def test_no_command_review_and_private_evidence(self):
        self.start_run()
        secret = "SENSITIVE" * 500
        def worker(*args, **kw):
            (self.root / FILE).write_text("fixed\n")
            return self.reply(reason=secret)
        self.cli.side_effect = worker
        sample = await self.run_repair()
        event = self.events("repair_scope_checked")[-1]
        self.assertNotIn(FILE, json.dumps(event))
        self.assertNotIn("SENSITIVE", json.dumps(event))
        path = self.engine._runtime_dir("run") / (event["evidence_key"] + ".json")
        self.assertIn(secret, path.read_text("utf8"))
        self.assertEqual(json.loads(sample.artifacts["F1"])["code"], "fixed\n")
        self.assertNotIn(secret, sample.artifacts["F1"])
        self.assertEqual(sample.evidence.repair_details["delivery"], (FILE,))
        state = self.store.get_repair_state(NODE)
        state = self.store.commit_repair(NODE, rr.ReviewDispatch(sample.request, None), operation_id="queue",
                                         expected_revision=state.revision, request_id=None)
        ctx = rr.ReviewContext(state, sample.request, "reviewer", "raw",
                               (CriterionRef("AC-1", sample.expected_hash, 1, "Preserve lookup."),),
                               sample.evidence, {})
        raw = dict(target_id="T1", candidate_id=state.candidate.candidate_id, verdict="PASS", summary="fixed",
                   blocking_issues=[], issue_checks=[dict(id="B001", result="resolved", refs=["H1"],
                                                        evidence="H1 restores lookup")],
                   delta_result="related", change_checks=[])
        review = rr.validate_review(raw, ctx)
        self.assertIsInstance(review, Review)
        self.assertFalse(rr.apply_review(state, review).unresolved)
        raw["issue_checks"][0]["refs"] = ["receipt"]
        self.assertIsInstance(rr.validate_review(raw, ctx), rr.ReviewInvalid)
        self.assertFalse(self.events("gate_receipt"))

    async def test_milestone_failed_heal_preserves_initial_charge(self):
        self.start_run('python -c "raise SystemExit(1)"', milestone=True, major=True)

        def worker(*args, **kw):
            if self.cli.call_count == 1:
                (self.root / FILE).write_text("changed")
                return self.reply()
            return CLIResult("error", 1, "", "", 0, [], failure_kind="startup_error")

        self.cli.side_effect = worker
        with self.assertRaises(RepairStopped):
            await self.run_repair()
        state = self.store.get_repair_state(self.node)
        self.assertEqual((state.repairs_used, state.rounds[-1].billing_status), (1, "charged"))
        self.assertEqual(state.rounds[-1].input_candidate, self.before)
        self.assertEqual(len(self.events("milestone_fix_round")), 2)
        self.assertEqual(len(self.events("milestone_fix_round_voided")), 1)
        self.assertEqual([p["model"] for p in self.events("role_invoked")], [replace(EXPERT, effort="high").spec]*2)
        self.assertEqual(sum(bool(p.get("capability_upgrade")) for p in self.events("repair_routing")), 1)

    async def test_milestone_environment_refund(self):
        self.start_run("git status", milestone=True)
        def worker(*args, **kw):
            (self.root / FILE).write_text("fixed")
            return self.reply()
        self.cli.side_effect = worker
        async def environment(commands, **kwargs):
            kwargs["on_command_start"](1, len(commands), commands[0])
            return gates.GateSuiteResult(False, [gates.GateCommandResult(
                commands[0], False, 1, "", "", 0, environment_error="missing")])
        with patch("vibebaton.engine.run_gate_suite", new=environment), self.assertRaises(RepairStopped):
            await self.run_repair()
        self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 0)
        self.assertEqual(len(self.events("milestone_fix_round_voided")), 1)
        self.assertEqual(len(self.events("gate_receipt")), 1)

    async def test_failed_mechanical_call_refunds_only_heal(self):
        self.start_run("python -c \"exit(1)\"")
        def worker(*args, **kw):
            if self.cli.call_count == 1:
                (self.root / FILE).write_text("first")
                return self.reply()
            return CLIResult("auth_failed", 1, "", "", 0, [])
        self.cli.side_effect = worker
        with self.assertRaises(RepairStopped):
            await self.run_repair()
        state = self.store.get_repair_state(NODE)
        self.assertEqual(state.repairs_used, 1)
        self.assertEqual(self.store.get_task("run", "T1")["self_heal_count"], 0)
        call = self.events("role_invoked")[1]
        self.assertFalse(self.store.void_repair_heal(state, call["call_id"], "auth_failed"))
        self.assertEqual(len(self.events("repair_heal_voided")), 1)

    async def test_backup_writer_heals(self):
        self.engine.cfg.roles[WORKER.role].fallback.append(FallbackTarget(BACKUP.provider, BACKUP.spec))
        self.start_run('python -c "assert open(\'ui/[id].tsx\').read() == \'fixed\'"')
        def worker(*args, **kw):
            if self.cli.call_count == 1:
                return CLIResult("error", 1, "", "", 0, [], failure_kind="startup_error")
            (self.root / FILE).write_text("first" if self.cli.call_count == 2 else "fixed")
            return self.reply()
        self.cli.side_effect = worker
        await self.run_repair()
        self.assertEqual([p["provider"] for p in self.events("role_invoked")],
                         [WORKER.provider, BACKUP.provider, BACKUP.provider])
        self.assertFalse(self.events("repair_heal_voided"))

    async def test_real_self_heal_and_review_sample(self):
        self.start_run('python -c "from pathlib import Path; assert Path(\'ui/[id].tsx\').read_text().startswith(\'fixed\')"', major=True)

        self.store.log_event("run", "human_decision", task_id="T1", milestone_id="M1",
                             payload=dict(decision="approve", note="Keep prior format", candidate_sha=self.start,
                                          decision_kind="task_scope_amendment"))
        self.store.log_event("run", "criterion_binding_confirmed",
                             payload=dict(criterion_index=1, criterion_text="Preserve lookup.",
                                          gate_commands=[self.engine._repair_plan(NODE).verify_cmd],
                                          source="human_confirmed"))

        def worker(*args, **kw):
            value = "bad" if self.cli.call_count == 1 else "fixed\n\ndef unrelated(): pass"
            (self.root / FILE).write_text(value + "\n")
            return self.reply()

        self.cli.side_effect = worker
        sample = await self.run_repair()
        self.assertEqual(self.cli.call_count, 2)
        self.assertEqual([p["model"] for p in self.events("role_invoked")], [EXPERT.spec, EXPERT.spec])
        self.assertEqual(len(self.events("task_escalated")), 1)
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
        self.assertNotIn(FILE, json.dumps(self.events("repair_scope_checked")))
        self.assertEqual(len({e["evidence_key"] for e in self.events("repair_scope_checked")}), 2)
        self.assertEqual([p["passed"] for p in self.events("gate_receipt")], [False, True])
        for call in self.events("role_invoked"):
            prompt = (self.engine._runtime_dir("run") / "prompts" / (call["artifact_key"] + ".md")).read_text("utf8")
            for phrase in ("Preserve lookup.", "Retain aliases.", "Keep API stable.", "Resolve prior names",
                           "Offline lookup only", "Keep prior format", "human_confirmed"):
                self.assertIn(phrase, prompt)
            self.assertIn("B001", prompt)
            self.assertNotIn("provider_listed", prompt)
        self.assertEqual((self.repo / FILE).read_text(), "broken\n")

    async def test_sealed_gate_reused_for_review_correction(self):
        self.start_run('python -c "print(123)"')

        def worker(*args, **kw):
            (self.root / FILE).write_text("fixed\n")
            return self.reply()

        self.cli.side_effect = worker
        sample = await self.run_repair()
        state = self.store.get_repair_state(NODE)
        self.store.commit_repair(NODE, rr.ReviewDispatch(sample.request, sample.evidence.gate_suite),
                                 operation_id="queue", expected_revision=state.revision, request_id=None)
        self.git["resolve_ref_sha"].side_effect = git_ops.resolve_ref_sha
        raw = dict(target_id="T1", candidate_id=state.candidate.candidate_id, verdict="PASS", summary="fixed",
                   blocking_issues=[], issue_checks=[dict(id="B001", result="resolved", refs=["H1", "G1"],
                                                        evidence="H1 restores lookup")],
                   delta_result="related", change_checks=[])
        self.cli.side_effect = [CLIResult("ok", 0, json.dumps(reply), "", 0, []) for reply in ({}, raw)]
        result = await self.engine._run_review(
            run_id="run", target_id="T1", task_id="T1", milestone_id="M1", context_title="lookup",
            acceptance_criteria=[], diff_text="", workdir=self.root, artifact_key="review", overrides={},
            reviewer_role="milestone_reviewer", review_sample=sample)
        self.assertEqual(result.verdict, VerdictKind.PASS)
        self.assertEqual([len(self.events(k)) for k in ("gate_started", "gate_receipt", "review_invalid")],
                         [1, 1, 1])
        self.assertEqual(self.cli.call_count, 3)
        final = self.store.get_repair_state(NODE)
        self.assertEqual((final.repairs_used, final.unresolved), (1, ()))
        self.assertEqual(self.git_command("rev-parse", "HEAD"), state.candidate.candidate_sha)

    async def test_isolated_mutating_gate(self):
        self.start_run('python -c "open(\'unexpected\', \'w\').close()"')
        with self.assertRaisesRegex(git_ops.GitError, "unexpected.*gitignore"):
            await self.engine.validate_candidate(self.before, self.root)
        self.assertFalse((self.root / "unexpected").exists())
        self.assertEqual(len(self.events("gate_started")), 1)
        self.assertFalse(self.events("gate_receipt"))

        (self.repo / ".git/info/exclude").write_text(".baton/\nunexpected\n")  # as a build does it
        gates = await self.engine.validate_candidate(self.before, self.root)
        self.assertEqual(gates.suite.receipt_ids, ("G1",))
        self.assertFalse((self.root / "unexpected").exists())

    async def test_history_without_child_ledger(self):
        from vibebaton.config import build_model_catalog

        self.start_run(paths=(), milestone=True, lean=True)
        with self.assertRaisesRegex(SchemaValidationError, "Unverified"):
            self.store.complete_task("run", "M1", "T1", actor="worker", message="delivery", duration_sec=0,
                                     self_heals=0, rejects=0, escalated=False, summary="", commit_sha=self.start)
        self.assertFalse(self.events("task_passed"))

        # Exercise a real lean task. No child review state is expected, but
        # the delivery still requires a registered, checked integration.
        for name in (*self.git, "check_path_whitelist"):
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        self.git_command("branch", "ms", self.start)
        with self.store._connect() as conn:
            conn.execute("UPDATE milestones SET branch_name='ms' WHERE id='M1'")
        self.store.freeze_merge_branches("run", "main", "dev")
        milestone = self.engine._repair_plan(self.node)
        def deliver(*args, **kwargs):
            (Path(kwargs["workdir"]) / FILE).write_text("ordinary delivery")
            return CLIResult("ok", 0, "done", "", 0, [])
        self.cli.side_effect = deliver
        success = await self.engine._execute_task(
            run_id="run", plan=PlanDAG("1","small",[milestone]), milestone_id="M1",
            spec=milestone.tasks[0], milestone_branch="ms", overrides={},
            catalog=build_model_catalog(self.engine.cfg, None))
        self.assertTrue(success, self.store.get_task("run","T1")["last_error"])
        self.git_command("merge","--ff-only","ms")
        sha = self.git_command("rev-parse", "HEAD")
        event, = self.events("task_passed")
        self.assertEqual((event["merge_base_sha"],event["commit_sha"]), (self.start,sha))
        self.assertNotEqual(self.start,sha)
        self.assertEqual(self.git_command("show", sha + ":" + FILE),"ordinary delivery")
        self.assertIsNone(self.store.get_repair_state(NODE))
        initial = self.store.get_repair_state(self.node)
        candidate = replace(initial.candidate, candidate_sha=sha, tree_sha=self.git_command("write-tree"))
        state = replace(initial, pending=None, candidate=replace(candidate, candidate_id="delivered"))
        self.assertEqual(self.engine.repair_scope(state, self.root).allowed_files, (FILE,))
        (self.root / "extra").write_text("independent")
        self.git_command("add", "extra")
        self.git_command("commit", "-qm", "independent")
        state = replace(state, candidate=replace(candidate, candidate_id="mixed",
                                                candidate_sha=self.git_command("rev-parse", "HEAD"),
                                                tree_sha=self.git_command("write-tree")))
        plan = self.engine._repair_plan(self.node)
        plan.tasks.append(TaskSpec("T2", "other", allowed_paths=["docs/**"]))
        with patch.object(self.engine, "_repair_plan", return_value=plan):
            scope = self.engine.repair_scope(state, self.root)
            self.assertEqual(scope.outer.delivery_files, (FILE,))
            self.assertFalse(scope.outer.permits(state.candidate, "extra", "modify"))
            self.assertTrue(scope.outer.permits(state.candidate, "docs/readme.md", "create"))

    async def test_milestone_does_not_inherit_task_grant(self):
        self.start_run("git status", paths=("tests/**",), milestone=True)
        request = await self.run_repair(grants=(ExactGrant(NODE, 0, FILE, "modify", "B001"),))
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

    async def test_exact_grant_never_becomes_unrestricted_delivery(self):
        self.start_run(paths=())
        before = self.store.get_repair_state(NODE)
        grant = ExactGrant(NODE, 0, FILE, "modify", "B001")
        request = self.engine.repair_scope(before, self.root)
        self.assertIsInstance(request, rr.ScopeRequest)
        key = self.store.request_repair_paths(request, "M1")
        digest = self.store.waiting_decision_payloads("run")[key]["repair_paths_digest"]
        self.store.resolve_decision("run", "approve", decision_id=key, expected_policy_version=0,
                                    idempotency_key="modify", repair_paths_digest=digest)
        self.assertEqual(self.store.repair_grants(NODE), (grant,))

        def worker(*args, **kw):
            (self.root / FILE).write_text("fixed")
            return self.reply()
        self.cli.side_effect = worker
        await self.run_repair(grants=(grant,))
        child = self.store.get_repair_state(NODE)
        other = replace(child, issues=(replace(child.issues[0],status=IssueStatus.RESOLVED),
                                       replace(child.issues[0],id="B002",status=IssueStatus.OPEN)))
        for op in ("modify", "delete"):
            with self.subTest(op=op):
                result = self.engine.repair_scope(other, self.root, operations={FILE:op}, grants=(grant,))
                self.assertIsInstance(result, rr.ScopeRequest)
        parent = NodeKey("run","milestone","M1")
        request = NodeState(parent,0,2,replace(child.candidate,node=parent),issues=other.issues)
        self.assertIsInstance(self.engine.repair_scope(request,self.root), rr.ScopeRequest)

        self.store.update_task("run", "T1", status=TaskStatus.FAILED)
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        self.store.update_run_status("run", RunStatus.FAILED)
        branch = self.store.get_milestones("run")[0]["branch_name"]
        self.git_command("-C", str(self.repo), "switch", "-c", branch, self.start)
        (self.repo / FILE).unlink()
        self.git_command("-C", str(self.repo), "commit", "-qam", "delete lookup")
        options = dict(milestone_id="M1", branch_name=branch, baseline_sha=self.start, changed_files=[FILE])
        with self.assertRaises(DiagnosisError) as refused:
            self.store.return_handoff_run("run", handoff_sha=self.git_command("rev-parse", branch), **options)
        self.assertEqual(refused.exception.code, "handoff_unattributed")
        self.assertEqual(self.store.get_repair_state(NODE), child)
        (self.repo / FILE).write_text("manual fix")
        self.git_command("-C", str(self.repo), "add", "--", FILE)
        self.git_command("-C", str(self.repo), "commit", "-qm", "repair lookup")
        retried = self.store.return_handoff_run("run", handoff_sha=self.git_command("rev-parse", branch), **options)
        self.assertEqual(list(retried), ["T1"])

    async def test_empty_squash_has_no_ownership(self):
        self.start_run(paths=("docs/**",), milestone=True)
        (self.root / FILE).write_text("first task")
        self.git_command("commit","-qam","T1")
        sha = self.git_command("rev-parse","HEAD")
        for task in ("T1","T2"):
            self.store.log_event("run","task_passed",task_id=task,milestone_id="M1",
                                 payload={"commit_sha":sha})
        current = self.store.get_repair_state(self.node)
        state = replace(current,pending=None,candidate=replace(current.candidate,candidate_id="C18",candidate_sha=sha,
                                                   tree_sha=self.git_command("write-tree")))
        plan = self.engine._repair_plan(self.node)
        plan.tasks.append(TaskSpec("T2","empty"))
        with patch.object(self.engine,"_repair_plan",return_value=plan):
            self.assertIsInstance(self.engine.repair_scope(state,self.root),rr.ScopeRequest)

    async def test_heal_follows_actual_expert_after_retry_and_preserves_acceptance(self):
        self.start_run('python -c "assert open(\'ui/[id].tsx\').read() == \'fixed\'"',
                       major=True, retry_model=BACKUP.provider + ":" + BACKUP.spec)
        def worker(*args, **kw):
            (self.root / FILE).write_text("bad" if self.cli.call_count == 1 else "fixed")
            return self.reply()
        self.cli.side_effect = worker
        await self.run_repair()
        self.assertEqual([x["model"] for x in self.events("role_invoked")],[EXPERT.spec,EXPERT.spec])
        self.assertEqual(len(self.events("task_escalated")),1)
        self.assertEqual(self.store.get_repair_state(self.node).rounds[0].input_candidate,self.before)
        for call in self.events("role_invoked"):
            prompt = (self.engine._runtime_dir("run")/"prompts"/(call["artifact_key"]+".md")).read_text("utf8")
            self.assertIn("PREAMBLE_FOR_LOOKUP",prompt)
            self.assertIn("REQUIRED_JSON_VALUE",prompt)

    def test_ts_class_methods_have_separate_responsibility(self):
        import difflib
        original = "class Component {\n  other() { return 1; }\n  target() { return 2; }\n}\n"
        for location in (dict(line=3),dict(symbol="target"),dict(symbol="Component.target")):
            finding = Finding(FILE,"logic","wrong","AC-1","fix lookup","test",**location)
            state = NodeState(NODE,0,2,BEFORE,issues=(Issue("B001",finding,IssueStatus.RESOLVED,()),
                                                      Issue("B002",finding,IssueStatus.OPEN,())))
            for unrelated in (False, True):
                revised = original.replace("return 2","return 3")
                if unrelated:
                    revised = revised.replace("return 1","return 4")
                diff = "".join(difflib.unified_diff(original.splitlines(True),revised.splitlines(True)))
                file = FileDelta(FILE, "modify", (ChangeBlock("H1",diff),), original=original, revised=revised)
                index, _ = rr.repair_artifacts(state, manifest(file), receipt(ROW), None, ())
                with self.subTest(location=location,unrelated=unrelated):
                    self.assertEqual(index.suspicious_ids, ("H1",) if unrelated else ())

    def test_real_diff_keeps_both_hunks_in_one_method(self):
        original = ("export class Component {\n  other() { return 1; }\n"
                    "  public async target(): Promise<number> {\n    let count = 1;\n"
                    + "    count++;\n" * 10 + "    return count;\n  }\n}\n")
        (self.root / FILE).write_text(original, encoding="utf8",newline="\n")
        self.git_command("commit","-qam","base component")
        before = self.git_command("rev-parse","HEAD")
        for other in (False, True):
            revised = original.replace("count = 1","count = 2").replace("return count;", "return count + 1;")
            if other:
                revised = revised.replace("return 1;","return 3;")
            (self.root / FILE).write_text(revised,encoding="utf8",newline="\n")
            diff = self.git_command("diff","--unified=0",before,"--")
            blocks = tuple(ChangeBlock(f"H{i}", "@@ "+piece) for i,piece in enumerate(diff.split("\n@@ ")[1:],1))
            self.assertEqual(len(blocks), 2 + int(other))
            finding = Finding(FILE,"logic","wrong","AC-1","fix","test",symbol="Component.target")
            state = NodeState(NODE,0,2,BEFORE,issues=(Issue("B001",finding,IssueStatus.RESOLVED,()),
                                                       Issue("B002",finding,IssueStatus.OPEN,())))
            file = FileDelta(FILE,"modify",blocks,original=original,revised=revised)
            index, _ = rr.repair_artifacts(state,manifest(file),receipt(ROW),None,())
            self.assertEqual(index.suspicious_ids, ("H1",) if other else ())

    async def test_withdrawn_sibling_delivery_cannot_transfer_an_exact_grant(self):
        self.start_run(paths=("docs/**",), milestone=True)
        parent = self.store.get_repair_state(self.node)
        plan = self.engine._repair_plan(self.node)
        plan.tasks.append(TaskSpec("T2","without whitelist"))
        # T1 changed the tracked file under its temporary grant. T2 starts at
        # that tree, also edits it, then withdraws the edit before delivery.
        def revision(value):
            (self.root / FILE).write_text(value)
            self.git_command("commit","-qam",value)
            return self.git_command("rev-parse","HEAD"), self.git_command("write-tree")
        first, tree = revision("T1 exact grant")
        other = NodeKey("run","task","T2")
        new, changed_tree = revision("T2 original")
        origin = Candidate(other,0,"initial",first,new,changed_tree)
        tip, tip_tree = revision("T1 exact grant")
        child_tip = Candidate(other,0,"final",first,tip,tip_tree)
        self.assertNotIn(FILE,git_ops.delivery_paths(self.root,child_tip))
        prior = RepairRound(1,"R1",origin,(),(FILE,),"worker","charged",output_candidate=child_tip)
        child = NodeState(other,0,2,child_tip,rounds=(prior,),repairs_used=1)
        state = replace(parent,pending=None,candidate=replace(parent.candidate,candidate_id="M",
                                                              candidate_sha=first,tree_sha=tree))
        with patch.object(self.engine,"_repair_plan",return_value=plan), patch.object(
                self.store,"get_repair_state",return_value=child):
            for operation in ("modify","delete"):
                with self.subTest(operation=operation):
                    actual = self.engine.repair_scope(state,self.root,operations={FILE:operation})
                    self.assertIsInstance(actual,rr.ScopeRequest)

    def test_regex_braces_do_not_extend_typescript_method_ownership(self):
        import difflib
        for condition in (r"/\{/.test(s)", r"/\\{/.test(s)", r"/[{}]/.test(s)", r"/[}]/.test(s)", "s.length > 0",
                          "s /* { */ .length > 0", r"/\/\{/.test(s)"):
            original = ("class Component {\n  target(s: string) { return "+condition+
                        " ? 1 : 0; }\n  other() { return 2; }\n}\n")
            for location in (dict(line=2),dict(symbol="Component.target")):
                finding = Finding(FILE,"logic","wrong","AC-1","fix","test",**location)
                state = NodeState(NODE,0,2,BEFORE,issues=(Issue("B001",finding,IssueStatus.RESOLVED,()),
                                                          Issue("B002",finding,IssueStatus.OPEN,())))
                for cross in (False,True):
                    revised = original.replace("? 1", "? 3")
                    if cross:
                        revised = revised.replace("return 2", "return 4")
                    diff = "".join(difflib.unified_diff(original.splitlines(True),revised.splitlines(True)))
                    file = FileDelta(FILE,"modify",(ChangeBlock("H1",diff),),original=original,revised=revised)
                    index, _ = rr.repair_artifacts(state,manifest(file),receipt(ROW),None,())
                    with self.subTest(condition=condition,location=location,cross=cross):
                        self.assertEqual(index.suspicious_ids, ("H1",) if cross else ())

    async def test_no_command_no_synthetic_receipt(self):
        self.start_run()
        index = await self.engine.validate_candidate(self.before, self.root)
        self.assertIsNone(index.suite)
        with self.assertRaises(SchemaValidationError):
            await self.engine.validate_candidate(self.before, self.root, require_receipts=True)
        self.assertFalse(self.events("gate_started"))
        self.assertFalse(self.events("gate_receipt"))

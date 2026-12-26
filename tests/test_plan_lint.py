"""Contract tests for the plan lint report and its fixture helpers."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from tests.plan_lint_fixtures import make_plan, touch_files
from vibebaton.plan_lint import _paths_overlap, lint_plan, parallel_overlap, plan_sha256
from vibebaton.schemas import CriterionBinding, PlanDAG


class PlanLintTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_path = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_report_shape_severities_and_counts(self) -> None:
        plan = make_plan([{"tasks": [
            {},
            {"allowed_paths": ["web/package.json"], "verify_cmd": "npm test"},
        ]}])
        report = lint_plan(
            plan, rfc_text="## Acceptance Criteria\n\n1. Record a test receipt.\n",
            repo_path=self.repo_path, confirmed_bindings={}, lean=False,
        )

        self.assertEqual(set(report), {"version", "plan_sha256", "findings", "undetermined", "counts"})
        self.assertEqual(report["version"], 1)
        self.assertEqual(report["plan_sha256"], plan_sha256(plan))
        findings = report["findings"]
        self.assertEqual({finding["severity"] for finding in findings}, {"warning", "info"})
        for finding in findings:
            with self.subTest(check=finding["check"]):
                self.assertEqual(set(finding), {
                    "check", "severity", "milestone_id", "task_id", "criterion_id", "subjects", "detail",
                })
                self.assertIsInstance(finding["subjects"], list)
                self.assertTrue(all(isinstance(subject, str) for subject in finding["subjects"]))
                self.assertIsInstance(finding["detail"], str)
        self.assertEqual(report["undetermined"], [
            {"check": "verify_scope", "task_id": "M1-T02", "reason": "script_or_package_manager"},
        ])
        self.assertEqual(report["counts"], {"warning": 1, "info": 1, "undetermined": 1})
        self.assertEqual(len(findings), report["counts"]["warning"] + report["counts"]["info"])
        self.assertEqual(len(report["undetermined"]), report["counts"]["undetermined"])

    def test_plan_hash_uses_canonical_json(self) -> None:
        plan = make_plan([{"title": "验收", "tasks": [{"allowed_paths": ["src/检查.py"]}]}])
        canonical = json.dumps(plan.to_dict(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        reformatted = json.dumps(plan.to_dict(), indent=4)
        self.assertNotEqual(reformatted, canonical)

        expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.assertEqual(plan_sha256(PlanDAG.from_dict(json.loads(canonical))), expected)
        self.assertEqual(plan_sha256(PlanDAG.from_dict(json.loads(reformatted))), expected)

    def test_plan_hash_changes_when_a_task_scope_grows(self) -> None:
        plan = make_plan([{"tasks": [{"allowed_paths": ["src/check.py"]}]}])
        original = plan_sha256(plan)
        plan.milestones[0].tasks[0].allowed_paths.append("tests/test_check.py")
        self.assertNotEqual(plan_sha256(plan), original)

    def test_empty_scope_warns_per_task_except_in_lean_flow(self) -> None:
        plan = make_plan([{"tasks": [
            {"verify_cmd": "npm test"},
            {"allowed_paths": ["src/check.py"]},
            {"allowed_paths": []},
        ]}])

        for lean, task_ids in ((False, ["M1-T01", "M1-T03"]), (True, [])):
            with self.subTest(lean=lean):
                report = lint_plan(
                    plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=lean,
                )
                self.assertEqual([
                    (row["check"], row["severity"], row["milestone_id"], row["task_id"])
                    for row in report["findings"]
                ], [("empty_scope", "warning", "M1", task_id) for task_id in task_ids])
                self.assertEqual(report["undetermined"], [])

    def test_empty_plan_produces_a_report_even_when_the_rfc_is_missing(self) -> None:
        plan = make_plan([])
        missing_rfc = {"check": "criterion_unscheduled", "task_id": None, "reason": "rfc_missing"}
        for rfc_text, undetermined in (("", []), (None, [missing_rfc])):
            with self.subTest(rfc_text=rfc_text):
                report = lint_plan(
                    plan, rfc_text=rfc_text, repo_path=self.repo_path, confirmed_bindings={}, lean=False,
                )
                self.assertEqual(report["findings"], [])
                self.assertEqual(report["undetermined"], undetermined)
                self.assertEqual(report["counts"], {"warning": 0, "info": 0, "undetermined": len(undetermined)})

    def test_verify_scope_reports_existing_tests_outside_the_whitelist(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py", "tests/test_scoped.py", "tests/folder path/test_cli.py"])
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["tests/test_scope*.py"],
            "verify_cmd": (
                "python -m unittest -v -k smoke tests.test_existing.Case.test_smoke "
                '"tests/folder path/../test_existing.py" '
                'tests/test_scoped.py tests/test_new.py && pytest "tests\\folder path\\test_cli.py"::test_smoke'
            ),
        }]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual(report["undetermined"], [])
        self.assertEqual([
            (row["check"], row["task_id"], row["subjects"]) for row in report["findings"]
        ], [("verify_scope", "M1-T01", ["tests/folder path/test_cli.py", "tests/test_existing.py"])])

    def test_verify_scope_keeps_opaque_and_ambiguous_commands_undetermined(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py", "tests/test_existing/Case.py"])
        cases = {
            "python -m unittest discover -s tests": "discover_command",
            "pytest tests/test_existing.py && bash check.sh": "script_or_package_manager",
            "python -m unittest tests.test_missing": None,
            "python -m unittest tests.test_existing.Case.test_smoke": "ambiguous_module",
        }
        plan = make_plan([{"tasks": [
            {"allowed_paths": [f"src/task{index}.py"], "verify_cmd": command}
            for index, command in enumerate(cases, start=1)
        ]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual(report["findings"], [])
        self.assertEqual(report["undetermined"], [
            {"check": "verify_scope", "task_id": f"M1-T{index:02d}", "reason": reason}
            for index, reason in enumerate(cases.values(), start=1)
            if reason is not None
        ])

    def test_criterion_bindings_prefer_confirmed_commands_and_match_verbatim(self) -> None:
        plan = make_plan([{"gate_commands": ["git diff --stat"], "tasks": [
            {"allowed_paths": ["src/check.py"], "verify_cmd": "git diff --check"},
        ]}])
        plan.criterion_bindings = [
            CriterionBinding("AC-1", 1, "Check changes.", ["unscheduled proposal"], "model_proposed"),
            CriterionBinding("AC-2", 2, "Check output.", ["git  diff --check", "git diff --stat"], "model_proposed"),
        ]
        rfc_text = "## Acceptance Criteria\n\n1. Check changes.\n2. Check output.\n3. Review results.\n"
        confirmed = {(1, "Check changes."): {"gate_commands": ["git diff --check"]}}

        report = lint_plan(plan, rfc_text=rfc_text, repo_path=self.repo_path, confirmed_bindings=confirmed, lean=False)

        self.assertEqual(report["undetermined"], [])
        self.assertEqual([
            (row["check"], row["severity"], row["criterion_id"], row["subjects"]) for row in report["findings"]
        ], [
            ("criterion_unscheduled", "warning", "AC-2", ["git  diff --check"]),
            ("criterion_unbound", "info", "AC-3", []),
        ])

    def test_parallel_overlap_respects_transitive_dependencies_and_aggregates_globs(self) -> None:
        plan = make_plan([
            {"tasks": [
                {"id": "A", "allowed_paths": ["src/*.py", "docs"]},
                {"id": "B", "allowed_paths": ["tests/*.py", "assets/*.json", "docs/guides"]},
                {"id": "C", "allowed_paths": ["README.md"], "depends_on": ["A"]},
                {"id": "D", "allowed_paths": ["src/check.py"], "depends_on": ["C"]},
            ]},
            {"tasks": [
                {"allowed_paths": ["docs", "src/*.py", "vendor/*.py"]},
                {"allowed_paths": ["scripts/*.py", "src/check.py", "vendor/*.py"]},
            ]},
        ])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual([
            (row["check"], row["milestone_id"], row["task_id"], row["subjects"]) for row in report["findings"]
        ], [
            ("parallel_overlap", "M1", "A", ["docs", "docs/guides"]),
            ("parallel_overlap", "M2", "M2-T01", ["src/*.py", "src/check.py", "vendor/*.py"]),
        ])
        self.assertEqual(report["undetermined"], [
            {"check": "parallel_overlap", "task_id": None, "reason": "glob_vs_glob"},
            {"check": "parallel_overlap", "task_id": None, "reason": "glob_vs_glob"},
        ])

    def test_paths_overlap_normalizes_equivalent_paths_and_globs(self) -> None:
        for left, right in (
            ("src\\app.py", "src/app.py"),
            ("src/pkg/", "src/pkg"),
            ("./src/app.py", "src/app.py"),
            ("src\\*.py", "src/app.py"),
            ("./src/*.py", "./src/app.py"),
            ("src\\*.py", "src/*.py"),
        ):
            with self.subTest(overlap=(left, right)):
                self.assertTrue(_paths_overlap(left, right))
                self.assertTrue(_paths_overlap(right, left))

        for left, right in (
            ("src/app.py", "src/app.py.bak"),
            ("src/pkg", "src/pkg2"),
            ("src\\*.py", "tests/app.py"),
        ):
            with self.subTest(disjoint=(left, right)):
                self.assertFalse(_paths_overlap(left, right))
                self.assertFalse(_paths_overlap(right, left))

    def test_parallel_overlap_reports_equivalent_path_spellings_and_ignores_disjoint(self) -> None:
        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src\\app.py", "src/pkg/", "./src/mod.py", "src/only.py"]},
            {"id": "B", "allowed_paths": ["src/app.py", "src/pkg", "src/mod.py", "src/only.py.bak", "src/pkg2"]},
        ]}])

        findings, undetermined = parallel_overlap(plan)

        self.assertEqual(undetermined, [])
        self.assertEqual([
            (row["check"], row["milestone_id"], row["task_id"], row["subjects"]) for row in findings
        ], [(
            "parallel_overlap",
            "M1",
            "A",
            ["./src/mod.py", "src/app.py", "src/mod.py", "src/pkg", "src/pkg/", "src\\app.py"],
        )])


if __name__ == "__main__":
    unittest.main()

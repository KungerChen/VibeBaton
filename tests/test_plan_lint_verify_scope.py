"""Regression and boundary tests for the plan lint verify_scope check."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.plan_lint_fixtures import make_plan, touch_files
from vibebaton.plan_lint import lint_plan, verify_scope
from vibebaton.regression_commands import classify_regression
from vibebaton.schemas import PlanDAG


FIXTURES = Path(__file__).parent / "fixtures" / "plan_lint"


class PlanLintVerifyScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_path = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _lint_fixture(self, *, fixed: bool) -> dict:
        fixture = json.loads((FIXTURES / "run_26e68a.json").read_text(encoding="utf-8"))
        additions = fixture.pop("additional_allowed_paths")
        touch_files(self.repo_path, fixture["existing_files"])
        for milestone in fixture["milestones"]:
            for task in milestone["tasks"]:
                if fixed:
                    task["allowed_paths"].extend(additions.get(task["id"], []))
                self.assertIn(classify_regression(task["verify_cmd"], self.repo_path), ("targeted", "other"))
            full = [cmd for cmd in milestone["gate_commands"] if classify_regression(cmd, self.repo_path) == "full"]
            self.assertEqual(full, [] if milestone["id"] == "M1" else ["python -m unittest discover -s tests"])
        plan = PlanDAG.from_dict(fixture)
        return lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

    def test_run_26e68a_before_fix_reports_ten_tasks(self) -> None:
        report = self._lint_fixture(fixed=False)
        findings = [row for row in report["findings"] if row["check"] == "verify_scope"]
        self.assertCountEqual([row["task_id"] for row in findings], [
            "M1-T01", "M1-T02", "M1-T03", "M1-T04", "M1-T05",
            "M2-T01", "M3-T01", "M3-T02", "M3-T03", "M4-T02",
        ])
        self.assertEqual(
            [row["subjects"] for row in findings if row["task_id"] == "M1-T02"],
            [["tests/test_web_server.py"]],
        )

        npm_tasks = ["M1-T06", "M4-T01", "M4-T03", "M4-T04", "M4-T05", "M4-T06", "M4-T07"]
        self.assertCountEqual([row for row in report["undetermined"] if row["check"] == "verify_scope"], [
            {"check": "verify_scope", "task_id": task_id, "reason": "script_or_package_manager"}
            for task_id in npm_tasks
        ])

    def test_run_26e68a_after_fix_reports_only_stdlib_check(self) -> None:
        report = self._lint_fixture(fixed=True)

        self.assertEqual([
            (row["task_id"], row["subjects"]) for row in report["findings"] if row["check"] == "verify_scope"
        ], [("M1-T01", ["tests/test_stdlib_only.py"])])

    def test_new_test_file_is_ignored(self) -> None:
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["src/check.py"],
            "verify_cmd": "pytest tests/test_new.py",
        }]}])

        self.assertEqual(verify_scope(plan, self.repo_path), ([], []))

    def test_new_dotted_module_does_not_hide_an_existing_file(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py"])
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["src/check.py"],
            "verify_cmd": "python -m unittest tests.test_new tests.test_existing",
        }]}])

        findings, undetermined = verify_scope(plan, self.repo_path)

        self.assertEqual([row["subjects"] for row in findings], [["tests/test_existing.py"]])
        self.assertEqual(undetermined, [])

    def test_existing_file_covered_by_glob_is_allowed(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py"])
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["tests/test_*.py"],
            "verify_cmd": "pytest tests/test_existing.py",
        }]}])

        self.assertEqual(verify_scope(plan, self.repo_path), ([], []))

    def test_discover_command_is_undetermined(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py"])
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["src/check.py"],
            "verify_cmd": "python -m unittest discover -s tests && pytest tests/test_existing.py",
        }]}])

        findings, undetermined = verify_scope(plan, self.repo_path)

        self.assertEqual(findings, [])
        self.assertEqual(undetermined, [
            {"check": "verify_scope", "task_id": "M1-T01", "reason": "discover_command"},
        ])

    def test_npm_command_is_undetermined(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py"])
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["src/check.py"],
            "verify_cmd": "npm test && pytest tests/test_existing.py",
        }]}])

        findings, undetermined = verify_scope(plan, self.repo_path)

        self.assertEqual(findings, [])
        self.assertEqual(undetermined, [
            {"check": "verify_scope", "task_id": "M1-T01", "reason": "script_or_package_manager"},
        ])

    def test_bash_command_is_undetermined(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py"])
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["src/check.py"],
            "verify_cmd": "pytest tests/test_existing.py && bash x.sh",
        }]}])

        findings, undetermined = verify_scope(plan, self.repo_path)

        self.assertEqual(findings, [])
        self.assertEqual(undetermined, [
            {"check": "verify_scope", "task_id": "M1-T01", "reason": "script_or_package_manager"},
        ])

    def test_dotted_id_matching_two_module_paths_is_ambiguous(self) -> None:
        touch_files(self.repo_path, ["tests/test_shared.py", "tests/test_shared/Case.py"])
        plan = make_plan([{"tasks": [{
            "allowed_paths": ["src/check.py"],
            "verify_cmd": "python -m unittest tests.test_shared.Case.test_smoke",
        }]}])

        findings, undetermined = verify_scope(plan, self.repo_path)

        self.assertEqual(findings, [])
        self.assertEqual(undetermined, [
            {"check": "verify_scope", "task_id": "M1-T01", "reason": "ambiguous_module"},
        ])

    def test_empty_allowed_paths_skips_the_check(self) -> None:
        touch_files(self.repo_path, ["tests/test_existing.py"])
        plan = make_plan([{"tasks": [
            {"allowed_paths": [], "verify_cmd": "python -m unittest tests.test_existing"},
            {"allowed_paths": [], "verify_cmd": "npm test"},
        ]}])

        self.assertEqual(verify_scope(plan, self.repo_path), ([], []))


if __name__ == "__main__":
    unittest.main()

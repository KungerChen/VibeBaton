"""Contract tests for parallel_overlap warnings and the lean-flow empty_scope exemption."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.plan_lint_fixtures import make_plan
from vibebaton import engine as engine_module
from vibebaton.plan_lint import _paths_overlap, lint_plan

COMMANDS = ["git ls-files --error-unmatch greeting.txt", "git status --short"]
RFC = (
    "# Add a greeting\n\n"
    "## Goals\n\nAdd greeting.txt with one friendly line.\n\n"
    "## Constraints\n\n- Leave README.md unchanged.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    "1. greeting.txt is committed.\n\n"
    "```bash\n" + "\n".join(COMMANDS) + "\n```\n"
)


class PlanLintOverlapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_path = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_unreachable_tasks_listing_the_same_entry_warn_for_that_pair(self) -> None:
        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src/x.py"]},
            {"id": "B", "allowed_paths": ["src/x.py"]},
            {"id": "C", "allowed_paths": ["tests/test_c.py"], "depends_on": ["A"]},
        ]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual(report["findings"], [{
            "check": "parallel_overlap",
            "severity": "warning",
            "milestone_id": "M1",
            "task_id": "A",
            "criterion_id": None,
            "subjects": ["src/x.py"],
            "detail": "The task's allowed paths overlap with parallel task B.",
        }])
        self.assertEqual(report["undetermined"], [])

    def test_a_dependent_task_sharing_an_entry_does_not_warn(self) -> None:
        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src/x.py"]},
            {"id": "B", "allowed_paths": ["tests/test_b.py"]},
            {"id": "C", "allowed_paths": ["src/x.py"], "depends_on": ["A"]},
        ]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual(report["findings"], [])
        self.assertEqual(report["undetermined"], [])

    def test_the_same_entry_in_another_milestone_does_not_warn(self) -> None:
        plan = make_plan([
            {"tasks": [
                {"id": "A", "allowed_paths": ["src/x.py"]},
                {"id": "B", "allowed_paths": ["tests/test_b.py"]},
                {"id": "C", "allowed_paths": ["tests/test_c.py"], "depends_on": ["A"]},
            ]},
            {"tasks": [
                {"id": "D", "allowed_paths": ["src/x.py"]},
                {"id": "E", "allowed_paths": ["tests/test_e.py"]},
            ]},
        ])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual(report["findings"], [])
        self.assertEqual(report["undetermined"], [])

    def test_a_literal_path_inside_another_tasks_glob_warns(self) -> None:
        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src/*.py"]},
            {"id": "B", "allowed_paths": ["src/y.py"]},
            {"id": "C", "allowed_paths": ["tests/test_c.py"], "depends_on": ["A"]},
        ]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual([
            (row["check"], row["severity"], row["milestone_id"], row["task_id"], row["subjects"])
            for row in report["findings"]
        ], [("parallel_overlap", "warning", "M1", "A", ["src/*.py", "src/y.py"])])
        self.assertEqual(report["undetermined"], [])

    def test_glob_versus_glob_is_one_aggregated_undetermined_row(self) -> None:
        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src/a.py"]},
            {"id": "B", "allowed_paths": ["src/b.py"]},
            {"id": "C", "allowed_paths": ["tests/test_c.py"]},
        ]}])
        baseline = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)
        self.assertEqual(baseline["undetermined"], [])

        # Three mutually unreachable tasks with distinct globs: every task pair is glob-vs-glob.
        plan.milestones[0].tasks[0].allowed_paths = ["src/*.py"]
        plan.milestones[0].tasks[1].allowed_paths = ["src/**/*.py"]
        plan.milestones[0].tasks[2].allowed_paths = ["tests/*.py"]
        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual(report["findings"], [])
        self.assertEqual(report["counts"]["undetermined"], baseline["counts"]["undetermined"] + 1)
        self.assertEqual(report["undetermined"], [
            {"check": "parallel_overlap", "task_id": None, "reason": "glob_vs_glob"},
        ])

    def test_a_literal_directory_prefix_overlaps_its_nested_paths(self) -> None:
        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src/pkg"]},
            {"id": "B", "allowed_paths": ["src/pkg/mod.py"]},
            {"id": "C", "allowed_paths": ["tests/test_c.py"], "depends_on": ["A"]},
        ]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual([
            (row["check"], row["severity"], row["milestone_id"], row["task_id"], row["subjects"])
            for row in report["findings"]
        ], [("parallel_overlap", "warning", "M1", "A", ["src/pkg", "src/pkg/mod.py"])])
        self.assertEqual(report["undetermined"], [])

    def test_a_directory_prefix_overlaps_globs_inside_it(self) -> None:
        self.assertTrue(_paths_overlap("src/foo/", "src/foo/*.py"))
        self.assertTrue(_paths_overlap("src/foo", "src/foo/sub/*.py"))
        self.assertTrue(_paths_overlap("src/foo/*.py", "src/foo/"))
        self.assertFalse(_paths_overlap("src/foo", "src/foobar/*.py"))

        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src/foo/"]},
            {"id": "B", "allowed_paths": ["src/foo/*.py"]},
            {"id": "C", "allowed_paths": ["tests/test_c.py"], "depends_on": ["A"]},
        ]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual([
            (row["check"], row["severity"], row["milestone_id"], row["task_id"], row["subjects"])
            for row in report["findings"]
        ], [("parallel_overlap", "warning", "M1", "A", ["src/foo/", "src/foo/*.py"])])
        self.assertEqual(report["undetermined"], [])

    def test_a_transitive_dependency_sharing_an_entry_does_not_warn(self) -> None:
        plan = make_plan([{"tasks": [
            {"id": "A", "allowed_paths": ["src/x.py"]},
            {"id": "B", "allowed_paths": ["tests/test_b.py"]},
            {"id": "C", "allowed_paths": ["tests/test_c.py"], "depends_on": ["A"]},
            {"id": "D", "allowed_paths": ["src/x.py"], "depends_on": ["C"]},
        ]}])

        report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)

        self.assertEqual(report["findings"], [])
        self.assertEqual(report["undetermined"], [])

    def test_lean_flow_plan_is_exempt_from_empty_scope_but_the_full_flow_is_not(self) -> None:
        plan = engine_module._lean_flow_plan(RFC)

        lean_report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=True)
        self.assertEqual(lean_report["findings"], [])
        self.assertEqual(lean_report["undetermined"], [])

        full_report = lint_plan(plan, rfc_text="", repo_path=self.repo_path, confirmed_bindings={}, lean=False)
        self.assertEqual([
            (row["check"], row["severity"], row["milestone_id"], row["task_id"])
            for row in full_report["findings"]
        ], [("empty_scope", "warning", "M1", "T1")])
        self.assertEqual(full_report["undetermined"], [])


if __name__ == "__main__":
    unittest.main()

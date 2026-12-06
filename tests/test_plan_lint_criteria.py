"""Contract tests for criterion scheduling and binding findings in the plan lint report."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.plan_lint_fixtures import make_plan, touch_files
from vibebaton import evidence
from vibebaton.db import StateStore
from vibebaton.plan_lint import lint_plan
from vibebaton.schemas import CriterionBinding, PlanDAG

TASK_COMMAND = "python -m unittest tests.test_a"
GATE_COMMAND = "python -m unittest tests.test_b"
MISSING_COMMAND = "python -m unittest tests.test_missing"

CRITERION_1 = "The task suite passes."
CRITERION_2 = "The missing suite passes."
CRITERION_3 = "A person reviews the result."
RFC_TEXT = (
    "# Criterion planning\n\n"
    "## Verification & Acceptance Criteria\n\n"
    f"1. {CRITERION_1}\n"
    f"2. {CRITERION_2}\n"
    f"3. {CRITERION_3}\n"
)


def plan_with_proposals(*proposals: tuple[int, str, list[str]]) -> PlanDAG:
    """A plan that schedules the task and gate commands, plus the given criterion proposals."""
    plan = make_plan([{
        "gate_commands": [GATE_COMMAND],
        "tasks": [{"allowed_paths": ["tests/test_a.py"], "verify_cmd": TASK_COMMAND}],
    }])
    plan.criterion_bindings = [
        CriterionBinding(f"AC-{index}", index, text, list(commands), "model_proposed")
        for index, text, commands in proposals
    ]
    return plan


def confirmed_bindings(*bindings: tuple[int, str, list[str]]) -> dict:
    """Confirmed bindings in the shape ``evidence._confirmed_bindings`` produces."""
    return {
        (index, text): {
            "gate_commands": list(commands),
            "source": "human_confirmed",
            "confirmed": True,
            "via": "event",
        }
        for index, text, commands in bindings
    }


class PlanLintCriteriaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        touch_files(self.repo_path, ["tests/test_a.py"])

    def criterion_findings(self, report: dict, *criterion_ids: str) -> list[tuple]:
        return [
            (row["check"], row["severity"], row["criterion_id"], row["subjects"])
            for row in report["findings"]
            if row["check"] in ("criterion_unscheduled", "criterion_unbound")
            and (not criterion_ids or row["criterion_id"] in criterion_ids)
        ]

    def test_three_criteria_yield_one_unscheduled_warning_and_one_unbound_info(self) -> None:
        plan = plan_with_proposals((2, CRITERION_2, [MISSING_COMMAND]))

        report = lint_plan(
            plan, rfc_text=RFC_TEXT, repo_path=self.repo_path,
            confirmed_bindings=confirmed_bindings((1, CRITERION_1, [TASK_COMMAND])), lean=False,
        )

        self.assertEqual(self.criterion_findings(report), [
            ("criterion_unscheduled", "warning", "AC-2", [MISSING_COMMAND]),
            ("criterion_unbound", "info", "AC-3", []),
        ])
        self.assertEqual(report["counts"], {"warning": 1, "info": 1, "undetermined": 0})

    def test_confirmed_binding_takes_precedence_over_the_plan_proposal(self) -> None:
        cases = (
            (TASK_COMMAND, MISSING_COMMAND, []),
            (MISSING_COMMAND, TASK_COMMAND, [
                ("criterion_unscheduled", "warning", "AC-1", [MISSING_COMMAND]),
            ]),
        )
        for confirmed_command, proposed_command, expected in cases:
            with self.subTest(confirmed=confirmed_command, proposed=proposed_command):
                plan = plan_with_proposals((1, CRITERION_1, [proposed_command]))
                report = lint_plan(
                    plan, rfc_text=RFC_TEXT, repo_path=self.repo_path,
                    confirmed_bindings=confirmed_bindings((1, CRITERION_1, [confirmed_command])), lean=False,
                )
                self.assertEqual(self.criterion_findings(report, "AC-1"), expected)

    def test_missing_rfc_has_no_criterion_findings_and_one_rfc_missing_row(self) -> None:
        plan = plan_with_proposals((2, CRITERION_2, [MISSING_COMMAND]))

        report = lint_plan(
            plan, rfc_text=None, repo_path=self.repo_path,
            confirmed_bindings=confirmed_bindings((1, CRITERION_1, [TASK_COMMAND])), lean=False,
        )

        self.assertEqual(report["findings"], [])
        self.assertEqual(report["undetermined"], [
            {"check": "criterion_unscheduled", "task_id": None, "reason": "rfc_missing"},
        ])
        self.assertEqual(report["counts"], {"warning": 0, "info": 0, "undetermined": 1})

    def test_unscheduled_criteria_match_derive_evidence_bound_not_run(self) -> None:
        plan = plan_with_proposals((2, CRITERION_2, [MISSING_COMMAND]))
        report = lint_plan(
            plan, rfc_text=RFC_TEXT, repo_path=self.repo_path,
            confirmed_bindings=confirmed_bindings(
                (1, CRITERION_1, [TASK_COMMAND]),
                (2, CRITERION_2, [MISSING_COMMAND]),
            ),
            lean=False,
        )
        flagged = {
            int(row["criterion_id"].removeprefix("AC-"))
            for row in report["findings"] if row["check"] == "criterion_unscheduled"
        }
        self.assertEqual(flagged, {2})

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        rfc_path = repo / "00_RFC.md"
        rfc_path.write_text(RFC_TEXT, encoding="utf-8")
        store = StateStore(root / "state.sqlite")
        run_id = store.create_run(repo, rfc_path)
        for index, text, command in (
            (1, CRITERION_1, TASK_COMMAND),
            (2, CRITERION_2, MISSING_COMMAND),
        ):
            store.log_event(run_id, "criterion_binding_confirmed", payload={
                "criterion_id": f"AC-{index}",
                "criterion_index": index,
                "criterion_text": text,
                "gate_commands": [command],
                "source": "human_confirmed",
                "confirmed": True,
            })
        for command, scope, target_id in (
            (TASK_COMMAND, "task", "M1-T01"),
            (GATE_COMMAND, "milestone", "M1"),
        ):
            store.log_event(run_id, "gate_receipt", payload={
                "scope": scope,
                "target_id": target_id,
                "command": command,
                "exit_code": 0,
                "passed": True,
                "duration_sec": 0.1,
                "output_tail": "",
            })

        table = evidence.derive_evidence(RFC_TEXT, store.get_events(run_id, limit=-1))

        self.assertEqual([(row["index"], row["state"], row["result"]) for row in table["criteria"]], [
            (1, "receipt", "passed"),
            (2, "bound_not_run", None),
            (3, "not_linked", None),
        ])
        bound_not_run = {row["index"] for row in table["criteria"] if row["state"] == "bound_not_run"}
        self.assertEqual(flagged, bound_not_run)


if __name__ == "__main__":
    unittest.main()

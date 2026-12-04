"""Wave 2 bulk T1 regressions: evidence freshness/citation rules and RFC readiness gates."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

# An editable install can point at the main checkout rather than this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vibebaton import evidence
from vibebaton.rfc_checker import check_rfc_readiness

_LONG_GOAL = "Build a deterministic readiness scorer that never performs file or network I/O."


def event(event_id: int, kind: str, payload: dict | None = None, **columns: object) -> dict:
    return {
        "id": event_id,
        "kind": kind,
        "payload_json": json.dumps(payload or {}),
        "created_at": 100.0 + event_id,
        "actor": "engine",
        "message": "",
        "task_id": None,
        "milestone_id": None,
        **columns,
    }


def receipt(event_id: int, command: str, exit_code: int = 0) -> dict:
    return event(event_id, "gate_receipt", {
        "scope": "run",
        "target_id": "run-1",
        "command": command,
        "exit_code": exit_code,
        "passed": exit_code == 0,
        "duration_sec": 0.1,
        "output_tail": "",
    })


def rfc(acceptance: str, *, constraints: str = "Use only the Python standard library.") -> str:
    return "\n".join((
        "# RFC",
        "",
        "## Goals",
        "",
        _LONG_GOAL,
        "",
        "## Constraints",
        "",
        constraints,
        "",
        "## Acceptance Criteria",
        "",
        acceptance,
        "",
    ))


class ReviewerRoleTests(unittest.TestCase):
    def test_micro_orchestrator_output_does_not_replace_the_worker_deliverable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp)
            (run_dir / "out").mkdir()
            (run_dir / "out" / "T1_exec_1.json").write_text(
                "Implemented the health endpoint.", encoding="utf-8",
            )
            (run_dir / "out" / "T1_review_1.json").write_text(
                json.dumps({"verdict": "PASS", "summary": "Reviewer approval text"}), encoding="utf-8",
            )
            events = [
                event(1, "role_invoked", {"artifact_key": "T1_exec_1"}, actor="critical_executor:gpt", task_id="T1"),
                event(2, "role_completed", {"status": "ok"}, actor="critical_executor:gpt", task_id="T1"),
                event(3, "role_invoked", {"artifact_key": "T1_review_1"}, actor="micro_orchestrator:opus", task_id="T1"),
                event(4, "role_completed", {"status": "ok"}, actor="micro_orchestrator:opus", task_id="T1"),
            ]

            self.assertEqual(
                evidence.task_deliverable_summaries(run_dir, events),
                {"T1": "Implemented the health endpoint."},
            )


class ConfirmedBindingTests(unittest.TestCase):
    def test_confirmed_binding_text_and_commands_are_stripped_before_linking(self) -> None:
        rfc_text = rfc("1. The suite passes via `pytest -q`.")
        events = [
            event(1, "criterion_binding_confirmed", {
                "criterion_index": 1,
                "criterion_text": "The suite passes via `pytest -q`.   ",
                "gate_commands": ["pytest -q   "],
                "source": "human_confirmed",
            }),
            receipt(2, "pytest -q"),
        ]

        row = evidence.derive_evidence(rfc_text, events)["criteria"][0]

        self.assertEqual((row["state"], row["result"], row["source"]), ("receipt", "passed", "binding"))
        self.assertEqual(row["missing_commands"], [])
        self.assertEqual(row["binding"], {
            "gate_commands": ["pytest -q"],
            "source": "human_confirmed",
            "confirmed": True,
            "via": "event",
        })


class CommandCitationTests(unittest.TestCase):
    def test_commands_with_extra_flags_or_extensions_do_not_cite_their_prefix(self) -> None:
        rfc_text = rfc(
            "1. `npm test -- --grep auth` passes.\n"
            "2. `python test.py` passes.\n"
        )
        table = evidence.derive_evidence(rfc_text, [receipt(1, "npm test"), receipt(2, "python test")])

        self.assertEqual(
            [(row["state"], row["result"]) for row in table["criteria"]],
            [("not_linked", None), ("not_linked", None)],
        )
        self.assertEqual(
            [item["command"] for item in table["run_level_receipts"]],
            ["npm test", "python test"],
        )

    def test_inline_backticks_match_exact_commands_or_separated_subcommands(self) -> None:
        rfc_text = rfc(
            "1. Run `npm test && npm run build` successfully.\n"
            "2. Run `pytest -q;vitest run` successfully.\n"
            "3. Run `go test ./... || make test` successfully.\n"
        )
        commands = ("npm test", "npm run build", "pytest -q", "vitest run", "go test ./...", "make test")
        table = evidence.derive_evidence(
            rfc_text, [receipt(index + 1, command) for index, command in enumerate(commands)],
        )

        self.assertEqual([row["state"] for row in table["criteria"]], ["receipt", "receipt", "receipt"])
        self.assertTrue(all(row["result"] == "passed" for row in table["criteria"]))
        self.assertEqual(table["run_level_receipts"], [])

    def test_plain_text_citation_stops_at_a_different_command_token(self) -> None:
        rfc_text = rfc(
            "1. Run npm test from the workspace root.\n"
            "2. Never run npm test -- --grep auth here.\n"
            "3. Do not confuse `python test.py` with the real suite.\n"
        )
        table = evidence.derive_evidence(rfc_text, [receipt(1, "npm test"), receipt(2, "python test")])

        self.assertEqual(
            [(row["state"], row["result"]) for row in table["criteria"]],
            [("receipt", "passed"), ("not_linked", None), ("not_linked", None)],
        )
        self.assertEqual([item["command"] for item in table["run_level_receipts"]], ["python test"])


class HandoffFreshnessTests(unittest.TestCase):
    M1 = [{"id": "M1", "status": "REJECTED", "reviewer_role": "milestone_reviewer"}]
    T1 = [{"id": "T1", "milestone_id": "M1", "status": "RUNNING"}]

    def handoffs(self, events: list[dict], milestones: list[dict] | None = None,
                 tasks: list[dict] | None = None) -> dict[str, dict]:
        return {
            handoff["id"]: handoff
            for handoff in evidence.derive_handoffs(
                events, self.M1 if milestones is None else milestones, self.T1 if tasks is None else tasks,
            )
        }

    def test_a_task_pass_before_a_later_reject_or_retry_is_not_recorded(self) -> None:
        events = [
            event(1, "task_passed", actor="critical_executor:gpt", task_id="T1", milestone_id="M1"),
            event(2, "task_review_rejected", actor="micro_orchestrator", message="MINOR_FIX",
                  task_id="T1", milestone_id="M1"),
            event(3, "role_invoked", {"artifact_key": "T1_exec_2"}, actor="critical_executor:gpt",
                  task_id="T1", milestone_id="M1"),
        ]
        out = self.handoffs(events)["task:T1>milestone:M1"]

        self.assertEqual((out["recorded"], out["event_ids"], out["at"]), (False, [], None))
        self.assertEqual(out["review"]["verdict"], "REJECT")

    def test_a_retry_after_the_only_pass_still_needs_a_new_pass(self) -> None:
        events = [
            event(1, "task_passed", actor="critical_executor:gpt", task_id="T1", milestone_id="M1"),
            event(2, "role_invoked", {"artifact_key": "T1_exec_2"}, actor="critical_executor:gpt",
                  task_id="T1", milestone_id="M1"),
        ]
        out = self.handoffs(events)["task:T1>milestone:M1"]

        self.assertEqual((out["recorded"], out["event_ids"], out["at"], out["review"]), (False, [], None, None))

    def test_a_pass_that_follows_the_latest_review_is_still_recorded(self) -> None:
        events = [
            event(1, "task_review_rejected", actor="micro_orchestrator", task_id="T1", milestone_id="M1"),
            event(2, "role_invoked", {"artifact_key": "T1_exec_2"}, actor="critical_executor:gpt",
                  task_id="T1", milestone_id="M1"),
            event(3, "task_review_passed", actor="micro_orchestrator", message="Looks right",
                  task_id="T1", milestone_id="M1"),
            event(4, "task_passed", actor="critical_executor:gpt", task_id="T1", milestone_id="M1"),
        ]
        out = self.handoffs(events)["task:T1>milestone:M1"]

        self.assertTrue(out["recorded"])
        self.assertEqual(out["event_ids"], [4])
        self.assertEqual(out["review"]["verdict"], "PASS")

    def test_a_milestone_pass_before_a_later_reject_does_not_record_the_final_handoff(self) -> None:
        milestones = [{"id": "M1", "status": "REJECTED", "reviewer_role": "milestone_reviewer"}]
        events = [
            event(1, "milestone_passed", actor="milestone_reviewer", message="merged", milestone_id="M1"),
            event(2, "ready_for_final_gate"),
            event(3, "milestone_rejected", actor="milestone_reviewer", message="Rework", milestone_id="M1"),
        ]
        final = self.handoffs(events, milestones, [])["milestone:M1>final_gate"]

        self.assertEqual((final["recorded"], final["event_ids"], final["at"]), (False, [], None))
        self.assertEqual(final["review"]["verdict"], "REJECT")


class RFCCommandBlockTests(unittest.TestCase):
    def test_comment_and_script_step_blocks_are_not_verification_commands(self) -> None:
        for language, block in (
            ("bash", "# TODO: add a real check"),
            ("", "# TODO: add a real check"),
            ("bash", "cd web"),
            ("bash", "export CI=1"),
            ("bash", "set CI=1"),
        ):
            with self.subTest(language=language or "unlabelled", block=block):
                report = check_rfc_readiness(rfc(f"```{language}\n{block}\n```"))

                self.assertEqual(report["detected_commands"], [])
                self.assertFalse(report["safe_for_overnight"])

    def test_comments_are_skipped_but_real_commands_in_the_same_block_still_count(self) -> None:
        report = check_rfc_readiness(rfc("```bash\n# TODO: quote the check\npytest -q\n```"))

        self.assertEqual(report["detected_commands"], ["pytest"])


class RFCSectionScoringTests(unittest.TestCase):
    def test_empty_section_headings_do_not_earn_section_points(self) -> None:
        text = "\n".join((
            "# RFC",
            "## Goals",
            _LONG_GOAL,
            "## Constraints",
            "",
            "## Acceptance Criteria",
            "",
        ))
        report = check_rfc_readiness(text)

        self.assertEqual(report["missing_sections"], ["constraints", "acceptance"])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["score"], 30)
        self.assertFalse(report["safe_for_overnight"])

    def test_a_fenced_acceptance_body_still_populates_the_section(self) -> None:
        report = check_rfc_readiness(rfc("```bash\npytest -q\n```"))

        self.assertEqual(report["missing_sections"], [])
        self.assertEqual(report["warnings"], ["Acceptance criteria are not numbered."])
        self.assertEqual(report["score"], 95)


class RFCAmbiguityFenceTests(unittest.TestCase):
    def test_ambiguity_markers_inside_a_fence_are_ignored(self) -> None:
        acceptance = "\n".join((
            "1. The checks pass.",
            "",
            "```bash",
            "pytest -q",
            "```",
            "",
            "```python",
            "# TODO: replace the stub",
            "TBD = 'later'",
            "print(TBD)",
            "```",
        ))
        report = check_rfc_readiness(rfc(acceptance))

        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["detected_commands"], ["pytest"])
        self.assertEqual(report["score"], 100)
        self.assertTrue(report["safe_for_overnight"])

    def test_ambiguity_outside_a_fence_still_warns(self) -> None:
        acceptance = "\n".join((
            "1. The checks pass.",
            "",
            "```bash",
            "pytest -q",
            "```",
            "",
            "```text",
            "TBD inside an example",
            "```",
            "",
            "TODO: describe the rollout.",
        ))
        report = check_rfc_readiness(rfc(acceptance))

        self.assertEqual(report["warnings"], ["Ambiguity marker 'TODO' found."])
        self.assertEqual(report["score"], 95)


if __name__ == "__main__":
    unittest.main()

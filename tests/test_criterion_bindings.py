"""Confirmed criterion bindings: the plan contract, the proposal call and the evidence rules.

A binding is a recorded fact only after a person confirms it. These tests pin the four rules of
Goal 1 of the Phase 3 RFC: a planner proposal is never confirmed, a confirmed binding decides a row
before literal citation, every bound command needs a passing latest receipt, and a proposal counts
for nothing until a ``criterion_binding_confirmed`` event exists.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

# An editable install can point at the main checkout rather than this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vibebaton import brainstorm
from vibebaton.config import parse_config_dict
from vibebaton.evidence import acceptance_criteria, derive_evidence
from vibebaton.schemas import CriterionBinding, PlanDAG

CHECK = "python -m unittest discover -s tests"
COMPILE = "python -m compileall -q src"
LINT = "python -m ruff check src"

RFC = (
    "# Criterion bindings\n\n## Goals\n\nAdd a greeting.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    "1. The greeting command passes.\n"
    "2. greeting.txt holds one friendly line.\n"
    "3. The page reads well to a person.\n\n"
    "```bash\n"
    f"{CHECK}\n{COMPILE}\n"
    "```\n"
)
CRITERIA = {row["index"]: row["text"] for row in acceptance_criteria(RFC)}

CITED_RFC = (
    "# Greeting\n\n## Goals\n\nAdd a greeting.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    f"1. `{CHECK}` passes.\n"
    "2. greeting.txt holds one friendly line.\n"
    "3. The page reads well to a person.\n"
)

FILE_RFC = (
    "# Greeting\n\n## Goals\n\nAdd a greeting.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    "1. The import works.\n"
    "2. a.py holds the reader.\n"
    "3. A person reads it.\n"
)

DUPLICATE_RFC = (
    "# Revision\n\n## Goals\n\nRevise the greeting.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    "1. First version.\n"
    "2. Shared step.\n"
    "1. Second version.\n"
    "3. Closing step.\n\n"
    f"```bash\n{CHECK}\n```\n"
)


def event(event_id: int, kind: str, payload: dict | None = None, **columns: object) -> dict:
    return {"id": event_id, "kind": kind, "payload_json": json.dumps(payload or {}),
            "created_at": 100.0 + event_id, "actor": "engine", "message": "",
            "task_id": None, "milestone_id": None, **columns}


def receipt(event_id: int, command: str, exit_code: int) -> dict:
    return event(event_id, "gate_receipt", {
        "scope": "milestone", "target_id": "M1", "command": command, "exit_code": exit_code,
        "passed": exit_code == 0, "duration_sec": 0.5, "output_tail": "out",
    })


def binding_payload(index: int, text: str, commands: list[str], *,
                    source: str = "human_confirmed", confirmed: bool = True) -> dict:
    return {"criterion_id": f"AC-{index}", "criterion_index": index, "criterion_text": text,
            "gate_commands": list(commands), "source": source, "confirmed": confirmed}


def launch_binding(event_id: int, binding: dict) -> dict:
    return event(event_id, "guided_launch_selection",
                 {"criterion_bindings": [binding]})


def confirm_binding(event_id: int, binding: dict) -> dict:
    return event(event_id, "criterion_binding_confirmed", binding)


def plan_binding(index: int, text: str, commands: list[str], *, confirmed: bool = False) -> CriterionBinding:
    return CriterionBinding(
        criterion_id=f"AC-{index}", criterion_index=index, criterion_text=text,
        gate_commands=list(commands), source="model_proposed", confirmed=confirmed,
    )


def plan_dict(**extra: object) -> dict:
    return {
        "rfc_version": "v1.0",
        "complexity_tier": "S",
        "summary": "",
        "milestones": [{
            "id": "M1", "title": "Milestone", "gate_commands": [CHECK],
            "tasks": [{"id": "T1", "title": "Task", "description": "Do it"}],
        }],
        **extra,
    }


class CriterionBindingPlanTests(unittest.TestCase):
    def test_plan_without_criterion_bindings_parses_as_before_and_to_dict_omits_the_key(self) -> None:
        plan = PlanDAG.from_dict(plan_dict())
        self.assertEqual(plan.criterion_bindings, [])
        self.assertNotIn("criterion_bindings", plan.to_dict())
        self.assertEqual(set(plan.to_dict()), {"rfc_version", "complexity_tier", "summary", "milestones"})

        plan = PlanDAG.from_dict(plan_dict(criterion_bindings="not a list"))
        self.assertEqual(plan.criterion_bindings, [])

    def test_planner_proposal_is_forced_unconfirmed_whatever_the_model_wrote(self) -> None:
        plan = PlanDAG.from_dict(plan_dict(criterion_bindings=[{
            "criterion_id": "AC-999",
            "criterion_index": 2,
            "criterion_text": "A person reads it.",
            "gate_commands": [CHECK, "", "  ", COMPILE],
            "source": "human_confirmed",
            "confirmed": True,
        }]))
        self.assertEqual(len(plan.criterion_bindings), 1)
        binding = plan.criterion_bindings[0]
        self.assertEqual(binding.criterion_id, "AC-2")
        self.assertEqual((binding.criterion_index, binding.criterion_text), (2, "A person reads it."))
        self.assertEqual(binding.gate_commands, [CHECK, COMPILE])
        self.assertEqual(binding.source, "model_proposed")
        self.assertFalse(binding.confirmed)

        stored = plan.to_dict()["criterion_bindings"][0]
        self.assertEqual(stored["criterion_id"], "AC-2")
        self.assertEqual(stored["gate_commands"], [CHECK, COMPILE])
        self.assertEqual(stored["source"], "model_proposed")
        self.assertFalse(stored["confirmed"])

    def test_malformed_proposals_are_dropped_and_do_not_fail_the_plan(self) -> None:
        plan = PlanDAG.from_dict(plan_dict(criterion_bindings=[
            {"criterion_index": 1, "criterion_text": "Valid one.", "gate_commands": [CHECK]},
            {"criterion_index": "2", "criterion_text": "String index.", "gate_commands": [CHECK]},
            {"criterion_index": True, "criterion_text": "Boolean index.", "gate_commands": [CHECK]},
            {"criterion_index": 0, "criterion_text": "Zero index.", "gate_commands": [CHECK]},
            {"criterion_index": -1, "criterion_text": "Negative index.", "gate_commands": [CHECK]},
            {"criterion_index": 3, "criterion_text": "   ", "gate_commands": [CHECK]},
            {"criterion_index": 4, "criterion_text": None, "gate_commands": [CHECK]},
            "not an object",
            {"criterion_index": 6, "criterion_text": "Mixed commands.",
             "gate_commands": ["", " ", None, 7, CHECK, ""]},
        ]))
        self.assertEqual([binding.criterion_index for binding in plan.criterion_bindings], [1, 6])
        self.assertEqual(plan.criterion_bindings[1].gate_commands, [CHECK])

    def test_from_plan_dict_builds_the_server_identity_and_drops_bad_rows(self) -> None:
        self.assertIsNone(CriterionBinding.from_plan_dict("not an object"))
        self.assertIsNone(CriterionBinding.from_plan_dict(
            {"criterion_index": "1", "criterion_text": "String index.", "gate_commands": [CHECK]},
        ))
        binding = CriterionBinding.from_plan_dict({
            "criterion_id": "AC-999",
            "criterion_index": 2,
            "criterion_text": "A criterion.",
            "gate_commands": ["", CHECK],
            "source": "human_edited",
            "confirmed": True,
        })
        self.assertIsNotNone(binding)
        assert binding is not None
        self.assertEqual(binding.criterion_id, "AC-2")
        self.assertEqual(binding.source, "model_proposed")
        self.assertFalse(binding.confirmed)
        self.assertEqual(binding.gate_commands, [CHECK])


class ConfirmedBindingEvidenceTests(unittest.TestCase):
    def test_confirmed_binding_passes_only_when_every_bound_command_latest_receipt_is_zero(self) -> None:
        binding = binding_payload(1, CRITERIA[1], [CHECK, COMPILE])
        table = derive_evidence(RFC, [
            launch_binding(1, binding),
            receipt(2, CHECK, 1),
            receipt(3, CHECK, 0),
            receipt(4, COMPILE, 0),
        ])
        row = table["criteria"][0]
        self.assertEqual((row["index"], row["state"], row["result"]), (1, "receipt", "passed"))
        self.assertEqual(row["source"], "binding")
        self.assertEqual(row["binding"], {"gate_commands": [CHECK, COMPILE],
                                          "source": "human_confirmed", "confirmed": True, "via": "launch"})
        self.assertEqual([item["command"] for item in row["receipts"]], [CHECK, CHECK, COMPILE])
        self.assertEqual(row["missing_commands"], [])
        self.assertEqual((table["summary"]["passed"], table["summary"]["failed"],
                          table["summary"]["bound_not_run"]), (1, 0, 0))

    def test_confirmed_binding_fails_when_any_latest_receipt_is_nonzero_even_if_another_is_not_run(self) -> None:
        binding = binding_payload(1, CRITERIA[1], [CHECK, COMPILE, LINT])
        table = derive_evidence(RFC, [
            launch_binding(1, binding),
            receipt(2, CHECK, 0),
            receipt(3, LINT, 2),
        ])
        row = table["criteria"][0]
        self.assertEqual((row["state"], row["result"]), ("receipt", "failed"))
        self.assertEqual(row["missing_commands"], [COMPILE])
        self.assertEqual(table["summary"]["failed"], 1)
        self.assertEqual(table["summary"]["passed"], 0)

    def test_confirmed_binding_leaves_a_receipt_for_the_cited_command_at_run_level(self) -> None:
        criterion = acceptance_criteria(CITED_RFC)[0]
        table = derive_evidence(CITED_RFC, [
            launch_binding(1, binding_payload(criterion["index"], criterion["text"], [COMPILE])),
            receipt(2, CHECK, 1),
            receipt(3, COMPILE, 0),
        ])
        row = table["criteria"][0]
        self.assertEqual((row["source"], row["result"]), ("binding", "passed"))
        self.assertEqual([item["command"] for item in row["receipts"]], [COMPILE])
        self.assertEqual([item["command"] for item in table["run_level_receipts"]], [CHECK])

    def test_bound_command_without_receipt_is_bound_not_run_and_not_counted_as_passed(self) -> None:
        binding = binding_payload(1, CRITERIA[1], [CHECK, COMPILE])
        table = derive_evidence(RFC, [launch_binding(1, binding)])
        row = table["criteria"][0]
        self.assertEqual((row["state"], row["result"]), ("bound_not_run", None))
        self.assertEqual(row["source"], "binding")
        self.assertEqual(row["missing_commands"], [CHECK, COMPILE])
        self.assertEqual((table["summary"]["passed"], table["summary"]["bound_not_run"]), (0, 1))

        cited = derive_evidence(RFC, [
            event(1, "task_changes", {"changed_files": ["greeting.txt"]}, task_id="T1"),
        ])["criteria"][1]
        self.assertEqual((cited["state"], cited["result"]), ("files_only", None))

    def test_proposal_counts_for_nothing_until_confirmed_then_the_event_applies(self) -> None:
        # Even a tampered plan proposal that claims confirmed=True is only a proposal on read.
        proposed = plan_binding(1, CRITERIA[1], [CHECK], confirmed=True)
        table = derive_evidence(RFC, [], plan_bindings=[proposed])
        row = table["criteria"][0]
        self.assertIsNone(row["binding"])
        self.assertEqual(row["proposal"], {"gate_commands": [CHECK], "source": "model_proposed"})
        self.assertEqual((row["state"], row["result"]), ("not_linked", None))
        self.assertEqual((table["summary"]["passed"], table["summary"]["proposals"]), (0, 1))

        confirmed = derive_evidence(
            RFC, [confirm_binding(2, binding_payload(1, CRITERIA[1], [CHECK]))], plan_bindings=[proposed],
        )
        row = confirmed["criteria"][0]
        self.assertEqual(row["binding"]["via"], "event")
        self.assertEqual((row["state"], row["result"]), ("bound_not_run", None))
        self.assertIsNone(row["proposal"])
        self.assertEqual((confirmed["summary"]["passed"], confirmed["summary"]["bound_not_run"]), (0, 1))

        passed = derive_evidence(
            RFC,
            [confirm_binding(2, binding_payload(1, CRITERIA[1], [CHECK])), receipt(3, CHECK, 0)],
            plan_bindings=[proposed],
        )
        self.assertEqual((passed["criteria"][0]["state"], passed["criteria"][0]["result"]), ("receipt", "passed"))
        self.assertEqual(passed["summary"]["passed"], 1)

    def test_confirm_event_overrides_the_launch_binding_for_the_same_criterion(self) -> None:
        table = derive_evidence(RFC, [
            launch_binding(1, binding_payload(1, CRITERIA[1], [CHECK])),
            confirm_binding(2, binding_payload(1, CRITERIA[1], [COMPILE], source="human_edited")),
            receipt(3, CHECK, 0),
            receipt(4, COMPILE, 0),
        ])
        row = table["criteria"][0]
        self.assertEqual(row["binding"]["via"], "event")
        self.assertEqual(row["binding"]["gate_commands"], [COMPILE])
        self.assertEqual(row["binding"]["source"], "human_edited")
        self.assertEqual([item["command"] for item in row["receipts"]], [COMPILE])
        self.assertEqual((row["state"], row["result"]), ("receipt", "passed"))

    def test_binding_whose_text_no_longer_matches_is_ignored_and_citation_rule_applies(self) -> None:
        stale = binding_payload(1, "An older wording.", [CHECK])
        table = derive_evidence(RFC, [
            launch_binding(1, stale),
            confirm_binding(2, stale),
            receipt(3, CHECK, 0),
        ])
        row = table["criteria"][0]
        self.assertIsNone(row["binding"])
        self.assertIsNone(row["proposal"])
        self.assertEqual((row["state"], row["result"], row["source"]), ("not_linked", None, None))

    def test_duplicate_numbers_in_a_child_revision_bind_only_the_matching_text(self) -> None:
        table = derive_evidence(DUPLICATE_RFC, [
            launch_binding(1, binding_payload(1, "Second version.", [CHECK])),
            receipt(2, CHECK, 0),
        ])
        first, _second, revised, _closing = table["criteria"]
        self.assertEqual([row["index"] for row in table["criteria"]], [1, 2, 1, 3])
        self.assertEqual((first["text"], first["state"], first["source"]), ("First version.", "not_linked", None))
        self.assertIsNone(first["binding"])
        self.assertEqual((revised["text"], revised["state"], revised["result"]), ("Second version.", "receipt", "passed"))
        self.assertEqual(revised["binding"]["gate_commands"], [CHECK])
        self.assertEqual(table["summary"]["passed"], 1)

    def test_row_without_binding_behaves_as_phase_2(self) -> None:
        table = derive_evidence(CITED_RFC, [
            event(1, "task_changes", {"changed_files": ["greeting.txt"]}, task_id="T1"),
            receipt(2, CHECK, 0),
        ])
        rows = table["criteria"]
        self.assertEqual([row["state"] for row in rows], ["receipt", "files_only", "not_linked"])
        self.assertEqual([row["result"] for row in rows], ["passed", None, None])
        self.assertEqual([row["source"] for row in rows], ["citation", "citation", None])
        for row in rows:
            self.assertIsNone(row["binding"])
            self.assertIsNone(row["proposal"])
            self.assertEqual(row["missing_commands"], [])
        self.assertEqual((table["summary"]["bound_not_run"], table["summary"]["proposals"]), (0, 0))

    def test_file_tasks_map_each_changed_file_to_its_recording_tasks_and_uncited_files_are_run_level(self) -> None:
        table = derive_evidence(FILE_RFC, [
            event(1, "task_changes", {"changed_files": ["a.py", "b.py"]}, task_id="T1"),
            event(2, "task_changes", {"changed_files": ["b.py", "c.py"]}, task_id="T2"),
            event(3, "task_changes", {"changed_files": ["a.py"]}, task_id="T1"),
        ])
        self.assertEqual(table["file_tasks"], {"a.py": ["T1"], "b.py": ["T1", "T2"], "c.py": ["T2"]})
        self.assertEqual(table["run_level_files"], ["b.py", "c.py"])
        self.assertEqual(table["criteria"][1]["files"], ["a.py"])

    def test_run_before_this_phase_has_no_binding_no_proposal_and_no_new_pass(self) -> None:
        table = derive_evidence(CITED_RFC, [
            event(1, "task_changes", {"changed_files": ["greeting.txt"]}, task_id="T1"),
            event(2, "milestone_passed", milestone_id="M1"),
        ])
        self.assertEqual([row["state"] for row in table["criteria"]], ["not_linked", "files_only", "not_linked"])
        for row in table["criteria"]:
            self.assertIsNone(row["binding"])
            self.assertIsNone(row["proposal"])
            self.assertEqual(row["missing_commands"], [])
        self.assertEqual(table["summary"]["passed"], 0)
        self.assertEqual((table["summary"]["bound_not_run"], table["summary"]["proposals"]), (0, 0))
        self.assertEqual(set(table["criteria"][0]), {
            "index", "text", "state", "result", "receipts", "files",
            "source", "binding", "proposal", "missing_commands",
        })
        for key in ("file_tasks", "run_level_files"):
            self.assertIn(key, table)


class CriterionBindingProposalTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.dict(os.environ, {
            "VIBEBATON_OFFLINE_BRAINSTORM": "",
            "VIBEBATON_BRAINSTORM_OFFLINE": "",
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = parse_config_dict({
            "providers": {"codex_sub": {"type": "cli", "command": ["codex", "exec"]}},
            "roles": {"brainstorm_and_final_gate": {"provider": "codex_sub", "model": "gpt-6.2-sol@high"}},
        })

    def propose(self, rfc: str, reply: object, dispatch=None) -> dict:
        text = reply if isinstance(reply, str) else json.dumps(reply)
        runner = dispatch or (lambda prompt: ("codex_sub", "gpt-6.2-sol@high", text))
        # A caller-supplied dispatch must win; patching the provider path also keeps this test
        # independent of any real CLI if the implementation resolves the provider first.
        with patch.object(brainstorm, "_provider_dispatch", return_value=runner):
            return brainstorm.propose_criterion_bindings(self.cfg, rfc, dispatch=runner)

    def test_proposal_filters_commands_to_rfc_verification_commands(self) -> None:
        result = self.propose(RFC, {"bindings": [
            {"criterion_index": 1, "criterion_text": "model wording", "gate_commands": [CHECK, "rm -rf /", f"  {CHECK}  "]},
            {"criterion_index": 2, "gate_commands": ["rm -rf /"]},
            {"criterion_index": 3, "gate_commands": [COMPILE]},
        ]})
        self.assertEqual(result["status"], "proposed")
        self.assertEqual([row["index"] for row in result["criteria"]], [1, 2, 3])
        self.assertEqual(result["commands"], [CHECK, COMPILE])
        self.assertEqual(result["bindings"], [
            {"criterion_index": 1, "criterion_text": CRITERIA[1], "gate_commands": [CHECK],
             "source": "model_proposed"},
            {"criterion_index": 3, "criterion_text": CRITERIA[3], "gate_commands": [COMPILE],
             "source": "model_proposed"},
        ])
        self.assertIsNone(result["error"])
        self.assertIsInstance(result["model"], (str, type(None)))

    def test_proposal_drops_ambiguous_or_unknown_criterion_numbers(self) -> None:
        result = self.propose(DUPLICATE_RFC, {"bindings": [
            {"criterion_index": 1, "gate_commands": [CHECK]},
            {"criterion_index": 2, "gate_commands": [CHECK]},
            {"criterion_index": 9, "gate_commands": [CHECK]},
        ]})
        self.assertEqual(result["status"], "proposed")
        self.assertEqual(result["bindings"], [{
            "criterion_index": 2, "criterion_text": "Shared step.",
            "gate_commands": [CHECK], "source": "model_proposed",
        }])

    def test_proposal_failure_offline_or_bad_json_returns_empty_bindings_with_criteria_and_commands(self) -> None:
        def dispatch(prompt: str) -> tuple[str, str, str]:
            raise AssertionError("offline mode must not call a model")

        with patch.dict(os.environ, {"VIBEBATON_OFFLINE_BRAINSTORM": "1"}):
            offline = self.propose(RFC, {"bindings": []}, dispatch=dispatch)
        self.assertEqual(offline["status"], "unavailable")
        self.assertEqual(offline["bindings"], [])
        self.assertEqual([row["index"] for row in offline["criteria"]], [1, 2, 3])
        self.assertEqual(offline["commands"], [CHECK, COMPILE])
        self.assertIsNone(offline["model"])

        failed = self.propose(RFC, "not a JSON object")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["bindings"], [])
        self.assertEqual([row["index"] for row in failed["criteria"]], [1, 2, 3])
        self.assertEqual(failed["commands"], [CHECK, COMPILE])
        self.assertTrue(failed["error"])


if __name__ == "__main__":
    unittest.main()

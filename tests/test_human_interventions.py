"""Contract tests and Golden Example for ``vibebaton.interventions``."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from vibebaton.interventions import INTERVENTION_CATEGORIES, count_human_interventions

_FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "human_interventions" / "p14_p17.json"
_UNSET = object()


def _make_event(
    event_id: int,
    kind: str,
    *,
    actor: str = "human",
    task_id: str | None = None,
    milestone_id: str | None = None,
    created_at: float | None = None,
    payload: dict[str, Any] | None | object = _UNSET,
    payload_json: str | None | object = _UNSET,
) -> dict[str, Any]:
    """Build a ``store.get_events``-style event row for unit tests."""
    row: dict[str, Any] = {
        "id": event_id,
        "kind": kind,
        "actor": actor,
        "task_id": task_id,
        "milestone_id": milestone_id,
        "created_at": float(event_id) if created_at is None else created_at,
    }
    if payload is not _UNSET:
        row["payload"] = payload
    if payload_json is not _UNSET:
        row["payload_json"] = payload_json
    elif payload is _UNSET:
        row["payload_json"] = "{}"
    return row


class HumanInterventionsContractTests(unittest.TestCase):
    """Contract tests for ``count_human_interventions``."""

    def test_fixture_p14_to_p17_replays_expected_totals(self) -> None:
        fixture = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))
        runs = fixture["runs"]

        expected = {
            "p14": ("e4dcb6", 8, {"decision": 1, "failure_action": 5, "run_control": 2}),
            "p15": ("9e16dc", 4, {"decision": 3, "failure_action": 1}),
            "p16": ("550a27", 4, {"decision": 4}),
            "p17": ("8c6418", 1, {"decision": 1}),
        }

        for key, (run_suffix, expected_total, non_zero_categories) in expected.items():
            run_entry = runs[key]
            self.assertTrue(run_entry["run_id"].endswith(run_suffix))

            summary = count_human_interventions(run_entry["events"])
            by_category = summary["by_category"]

            self.assertEqual(tuple(by_category.keys()), INTERVENTION_CATEGORIES)
            self.assertEqual(summary["total"], expected_total)
            self.assertEqual(summary["total"], sum(by_category.values()))
            self.assertEqual(summary["required_signoffs"], 1)
            for category in INTERVENTION_CATEGORIES:
                self.assertEqual(by_category[category], non_zero_categories.get(category, 0))

    def test_fixture_p14_to_p17_matches_full_event_replay(self) -> None:
        runs = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))["runs"]
        baseline = _FIXTURE_PATH.with_name("p14_p17.expected.json")
        expected = json.loads(baseline.read_text(encoding="utf-8"))
        self.assertEqual(runs.keys(), expected.keys())
        for key, run in runs.items():
            with self.subTest(run=key):
                self.assertEqual(count_human_interventions(run["events"]), expected[key])

    def test_golden_example_scope_extension_merges_into_decision_across_engine_event(self) -> None:
        """Golden Example: human scope extension -> engine event -> human decision counts as 1 decision."""
        events = [
            _make_event(
                101,
                "task_scope_extended",
                actor="human",
                task_id="M1-T1",
                milestone_id="M1",
                payload_json=json.dumps({"source": "human", "added_paths": ["src/vibebaton/interventions.py"]}),
            ),
            _make_event(
                102,
                "gate_started",
                actor="engine",
                task_id="M1-T1",
                milestone_id="M1",
                payload_json=json.dumps({"scope": "task"}),
            ),
            _make_event(
                103,
                "human_decision",
                actor="human",
                task_id="M1-T1",
                milestone_id="M1",
                payload_json=json.dumps({"decision": "approve", "source": "human"}),
            ),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 0)
        self.assertEqual(summary["required_signoffs"], 0)
        self.assertEqual(tuple(summary["by_category"].keys()), INTERVENTION_CATEGORIES)
        self.assertEqual(summary["total"], sum(summary["by_category"].values()))

    def test_prefers_parsed_payload_over_payload_json_and_sorts_by_id(self) -> None:
        """When both ``payload`` and ``payload_json`` exist, ``payload`` wins; order follows ``id``."""
        events = [
            # Higher created_at but lower id than human_decision, so it still precedes it.
            _make_event(
                10,
                "task_scope_extended",
                actor="human",
                created_at=9999.0,
                payload={"source": "human"},
                payload_json=json.dumps({"source": "auto_apply"}),
            ),
            _make_event(
                20,
                "human_decision",
                actor="human",
                created_at=100.0,
                payload={"decision": "approve", "source": "human"},
                payload_json=json.dumps({"source": "policy_apply"}),
            ),
            # Both payload and payload_json present: payload's source="policy_apply" excludes it.
            _make_event(
                30,
                "human_decision",
                actor="human",
                created_at=200.0,
                payload={"decision": "approve", "source": "policy_apply"},
                payload_json=json.dumps({"decision": "approve", "source": "human"}),
            ),
        ]

        summary = count_human_interventions(list(reversed(events)))

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 0)

    def test_empty_events_and_missing_payload_return_all_six_zero_categories(self) -> None:
        empty_summary = count_human_interventions([])
        self.assertEqual(empty_summary["total"], 0)
        self.assertEqual(empty_summary["required_signoffs"], 0)
        self.assertEqual(
            empty_summary["by_category"],
            {category: 0 for category in INTERVENTION_CATEGORIES},
        )

        # Event omitting both payload and payload_json is treated as empty payload.
        bare_event = _make_event(1, "run_paused", actor="human", payload=_UNSET, payload_json=_UNSET)
        bare_event.pop("payload_json", None)
        bare_summary = count_human_interventions([bare_event])
        self.assertEqual(bare_summary["total"], 1)
        self.assertEqual(bare_summary["by_category"]["run_control"], 1)


class HumanInterventionsRuleTests(unittest.TestCase):
    """Rule-level coverage: categories, pairing, exclusions, sign-offs and windows."""

    def test_human_decision_counts_approve_reject_and_revise(self) -> None:
        events = [
            _make_event(1, "human_decision", payload={"decision": "approve", "source": "human"}),
            _make_event(2, "human_decision", payload={"decision": "reject", "source": "human"}),
            _make_event(3, "human_decision", payload={"decision": "revise", "source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_category"]["decision"], 3)
        self.assertEqual(summary["required_signoffs"], 0)

    def test_failure_retried_counts_once_as_failure_action(self) -> None:
        events = [_make_event(1, "failure_retried", payload={"source": "human"})]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["failure_action"], 1)

    def test_run_control_counts_pause_resume_escalation_and_stop_for_replan(self) -> None:
        events = [
            _make_event(1, "run_paused", payload={"source": "human"}),
            _make_event(2, "run_resumed", payload={"source": "human"}),
            _make_event(3, "manual_escalation", payload={"source": "human"}),
            _make_event(4, "run_stopped_for_replan", payload={"source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["by_category"]["run_control"], 4)

    def test_outcome_events_each_count_once(self) -> None:
        events = [
            _make_event(1, "revision_requested", payload={"source": "human"}),
            _make_event(2, "final_gate_rolled_back", payload={"source": "human"}),
            _make_event(3, "lineage_rolled_back", payload={"source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_category"]["outcome"], 3)

    def test_policy_counts_only_run_baseline_versions_above_one(self) -> None:
        events = [
            _make_event(
                1,
                "approval_policy_updated",
                payload={"scope": "run_baseline", "version": 1, "source": "human"},
            ),
            _make_event(
                2,
                "approval_policy_updated",
                payload={"scope": "run_baseline", "version": 2, "source": "human"},
            ),
            _make_event(
                3,
                "approval_policy_updated",
                payload={"scope": "run_ephemeral", "version": 2, "source": "human"},
            ),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["policy"], 1)

    def test_unmerged_scope_extension_counts_as_scope_extension(self) -> None:
        events = [_make_event(1, "task_scope_extended", payload={"source": "human"})]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 1)

    def test_scope_extension_merges_into_decision_across_tasks(self) -> None:
        events = [
            _make_event(1, "task_scope_extended", task_id="M1-T1", payload={"source": "human"}),
            _make_event(
                2,
                "human_decision",
                task_id="M1-T2",
                payload={"decision": "approve", "source": "human"},
            ),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 0)

    def test_failure_retried_absorbs_applied_scope_extension_and_following_run_resumed(self) -> None:
        events = [
            _make_event(10, "task_scope_extended", task_id="M1-T1", payload={"source": "human"}),
            _make_event(11, "gate_started", actor="engine", task_id="M1-T1"),
            _make_event(
                12,
                "failure_retried",
                task_id="M1-T1",
                payload={"source": "human", "applied": {"scope_extension_event_id": 10}},
            ),
            _make_event(13, "run_resumed", payload={"source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["failure_action"], 1)
        self.assertEqual(summary["by_category"]["run_control"], 0)
        self.assertEqual(summary["by_category"]["scope_extension"], 0)

    def test_retry_owned_scope_extension_is_not_merged_into_decision(self) -> None:
        events = [
            _make_event(10, "task_scope_extended", payload={"source": "human"}),
            _make_event(11, "human_decision", payload={"decision": "approve", "source": "human"}),
            _make_event(
                12,
                "failure_retried",
                payload={"source": "human", "applied": {"scope_extension_event_id": 10}},
            ),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["failure_action"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 0)

    def test_scope_extension_merges_into_decision_across_engine_events(self) -> None:
        events = [
            _make_event(1, "task_scope_extended", payload={"source": "human"}),
            _make_event(2, "gate_started", actor="engine"),
            _make_event(3, "role_completed", actor="tactical_planner:fable@high"),
            _make_event(4, "human_decision", payload={"decision": "approve", "source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 0)

    def test_scope_extension_does_not_merge_across_human_failure_chat_turn(self) -> None:
        events = [
            _make_event(1, "task_scope_extended", payload={"source": "human"}),
            _make_event(2, "failure_chat_turn", payload={"source": "human"}),
            _make_event(3, "human_decision", payload={"decision": "approve", "source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 1)

    def test_consecutive_scope_extensions_only_last_merges_into_decision(self) -> None:
        events = [
            _make_event(1, "task_scope_extended", payload={"source": "human"}),
            _make_event(2, "task_scope_extended", payload={"source": "human"}),
            _make_event(3, "human_decision", payload={"decision": "approve", "source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["scope_extension"], 1)

    def test_excludes_policy_policy_apply_and_auto_apply_sources(self) -> None:
        events = [
            _make_event(1, "human_decision", payload={"decision": "approve", "source": "policy"}),
            _make_event(2, "human_decision", payload={"decision": "approve", "source": "policy_apply"}),
            _make_event(3, "human_decision", payload={"decision": "approve", "source": "auto_apply"}),
            _make_event(4, "failure_retried", payload={"source": "auto_apply"}),
            _make_event(5, "task_scope_extended", payload={"source": "policy_apply"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["by_category"]["decision"], 0)
        self.assertEqual(summary["by_category"]["failure_action"], 0)
        self.assertEqual(summary["by_category"]["scope_extension"], 0)

    def test_excludes_legacy_and_engine_actors(self) -> None:
        events = [
            _make_event(
                1,
                "human_decision",
                actor="L0 (Gemini)",
                payload={"decision": "approve", "source": "human"},
            ),
            _make_event(
                2,
                "human_decision",
                actor="l0_gatekeeper",
                payload={"decision": "approve", "source": "human"},
            ),
            _make_event(
                3,
                "human_decision",
                actor="engine",
                payload={"decision": "approve", "source": "human"},
            ),
            _make_event(4, "run_resumed", actor="engine"),
            _make_event(5, "final_gate_approved", actor="engine"),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["required_signoffs"], 0)

    def test_excludes_legacy_informational_and_automated_recovery_kinds(self) -> None:
        ignored_kinds = (
            "human_resolved",
            "plan_amended",
            "plan_amendment_resolved",
            "milestone_signoff_recorded",
            "criterion_binding_confirmed",
            "failure_chat_turn",
            "waiting_human_decision",
            "task_step_up",
            "task_escalated",
            "role_fallback",
            "milestone_fix_started",
            "milestone_fix_completed",
            "merge_conflict_resolved",
            "auto_approved",
        )
        events = [
            _make_event(index, kind, payload={"source": "human"})
            for index, kind in enumerate(ignored_kinds, start=1)
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["required_signoffs"], 0)
        self.assertEqual(
            summary["by_category"],
            {category: 0 for category in INTERVENTION_CATEGORIES},
        )

    def test_required_signoffs_counts_human_final_gate_and_run_completed(self) -> None:
        events = [
            _make_event(1, "final_gate_approved", payload={"source": "human"}),
            _make_event(2, "run_completed", payload={"source": "human"}),
            _make_event(3, "final_gate_approved", actor="engine"),
            _make_event(4, "run_completed", actor="engine"),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["required_signoffs"], 2)

    def test_operator_events_count_as_human(self) -> None:
        events = [
            _make_event(
                1,
                "human_decision",
                actor="operator",
                payload={"decision": "approve", "source": "human"},
            ),
            _make_event(2, "failure_retried", actor="operator", payload={"source": "human"}),
            _make_event(3, "run_paused", actor="operator", payload={"source": "human"}),
        ]

        summary = count_human_interventions(events)

        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_category"]["decision"], 1)
        self.assertEqual(summary["by_category"]["failure_action"], 1)
        self.assertEqual(summary["by_category"]["run_control"], 1)

    def test_window_before_failure_retried_counts_the_absorbed_group(self) -> None:
        events = [
            _make_event(10, "failure_retried", payload={"source": "human"}),
            _make_event(11, "run_resumed", payload={"source": "human"}),
        ]

        summary = count_human_interventions(events, since_event_id=9)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["failure_action"], 1)
        self.assertEqual(summary["by_category"]["run_control"], 0)

    def test_window_between_retry_and_resume_counts_zero(self) -> None:
        events = [
            _make_event(10, "failure_retried", payload={"source": "human"}),
            _make_event(11, "run_resumed", payload={"source": "human"}),
        ]

        summary = count_human_interventions(events, since_event_id=10)

        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["by_category"]["failure_action"], 0)
        self.assertEqual(summary["by_category"]["run_control"], 0)

    def test_window_filters_required_signoffs_by_event_id(self) -> None:
        events = [
            _make_event(5, "final_gate_approved", payload={"source": "human"}),
            _make_event(6, "run_completed", payload={"source": "human"}),
        ]

        full_summary = count_human_interventions(events)
        windowed_summary = count_human_interventions(events, since_event_id=5)

        self.assertEqual(full_summary["required_signoffs"], 2)
        self.assertEqual(windowed_summary["total"], 0)
        self.assertEqual(windowed_summary["required_signoffs"], 1)

    def test_list_order_does_not_matter_and_payload_wins_over_payload_json(self) -> None:
        events = [
            _make_event(
                10,
                "task_scope_extended",
                created_at=300.0,
                payload={"source": "human"},
                payload_json=json.dumps({"source": "auto_apply"}),
            ),
            _make_event(
                20,
                "human_decision",
                created_at=100.0,
                payload={"decision": "approve", "source": "human"},
                payload_json=json.dumps({"decision": "approve", "source": "policy_apply"}),
            ),
        ]

        sorted_summary = count_human_interventions(events)
        reversed_summary = count_human_interventions(list(reversed(events)))

        self.assertEqual(reversed_summary, sorted_summary)
        self.assertEqual(sorted_summary["total"], 1)
        self.assertEqual(sorted_summary["by_category"]["decision"], 1)
        self.assertEqual(sorted_summary["by_category"]["scope_extension"], 0)

    def test_skips_payload_json_parsing_for_non_human_actors(self) -> None:
        from unittest.mock import patch

        events = [
            _make_event(i, "role_completed", actor="engine", payload_json='{"heavy": true}')
            for i in range(1, 51)
        ]
        events.append(
            _make_event(51, "human_decision", actor="human", payload_json='{"decision": "approve", "source": "human"}')
        )
        with patch("vibebaton.interventions.json.loads", wraps=json.loads) as mock_loads:
            summary = count_human_interventions(events)

        self.assertEqual(mock_loads.call_count, 1)
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["by_category"]["decision"], 1)


if __name__ == "__main__":
    unittest.main()

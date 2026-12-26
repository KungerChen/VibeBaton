"""Phase 11 M4: the morning briefing and the sanitized case export project the failure diagnosis events."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from vibebaton.case_export import export_sanitized_case
from vibebaton.db import StateStore, run_directory
from vibebaton.report import derive_briefing
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec

_SECRET = "sk-fake-diagnosis-export-0123456789"
_RUN_ID = "run-diagnosis-projection"
_SETTING = "diagnosis.auto_apply"

# Every event Phase 12 adds, with the payloads of docs/RFC_STUDIO_WORKBENCH_P12.md (M1 and M2).
_PHASE11_EVENTS: list[tuple[str, str, str | None, str, dict[str, Any]]] = [
    ("failure_diagnosis_started", "engine", None, "Failure diagnosis diagnosis_1 started with agy_sub:gemini-4-carbon@medium",
     {"diagnosis_id": "diagnosis_1", "trigger": "auto", "target": "agy_sub:gemini-4-carbon@medium", "failure_epoch": 0}),
    ("failure_diagnosis_completed", "engine", None, "Failure diagnosis diagnosis_1: deterministic",
     {"diagnosis_id": "diagnosis_1", "category": "deterministic", "heterogeneous": True,
      "recommended_action": {"kind": "retry_with_scope", "task_id": "M1-T1", "add_paths": ["tests/test_api.py"]},
      "root_cause": "A pinned key set", "report_path": "diagnosis/diagnosis_1/report.md", "failure_epoch": 0,
      "superseded": False, "target": "agy_sub:gemini-4-carbon@medium"}),
    ("failure_diagnosis_failed", "human", None, "Failure diagnosis diagnosis_2 failed: provider_error",
     {"diagnosis_id": "diagnosis_2", "reason": "provider_error"}),
    ("failure_diagnosis_skipped", "human", None, "Failure diagnosis skipped: limit_reached",
     {"reason": "limit_reached", "failure_epoch": 0, "trigger": "manual"}),
    ("failure_chat_turn", "human", None, "Diagnosis chat turn 1 on diagnosis_1",
     {"diagnosis_id": "diagnosis_1", "turn": 1, "artifact_key": "diagnosis_1_chat_1"}),
    ("task_scope_extended", "human", "M1-T1", "Extended the allowed paths of M1-T1 by 1 file",
     {"task_id": "M1-T1", "added_paths": ["tests/test_api.py"], "previous_allowed_paths": ["src/api.py"],
      "effective_allowed_paths": ["src/api.py", "tests/test_api.py"], "diagnosis_id": "diagnosis_1",
      "failure_epoch": 0, "actor": "human", "source": "human"}),
    ("failure_retried", "human", None, "Retrying failed run (M1-T1)",
     {"task_ids": ["M1-T1"], "note": None, "note_source": None, "diagnosis_id": "diagnosis_1",
      "idempotency_key": "k-1", "source": "human", "applied": {"scope_extension_event_id": 1}}),
    ("gate_timeout_extended", "engine", None, "Extended the gate timeout to 3600 seconds",
     {"timeout_sec": 3600, "previous_timeout_sec": 1800, "task_ids": ["M1-T1"], "diagnosis_id": "diagnosis_3",
      "actor": "engine", "source": "auto_apply", "setting": _SETTING}),
    ("failure_retried", "engine", None, "Retrying failed run (M1-T1)",
     {"task_ids": ["M1-T1"], "note": "Allow more time", "note_source": "diagnosis", "diagnosis_id": "diagnosis_3",
      "idempotency_key": f"auto:{_RUN_ID}:1", "source": "auto_apply", "setting": _SETTING,
      "applied": {"gate_timeout_event_id": 2}}),
    ("failure_auto_apply_skipped", "engine", None, "Automatic action skipped: repeat_after_auto_apply",
     {"diagnosis_id": "diagnosis_4", "reason": "repeat_after_auto_apply"}),
    # A retry from before Phase 11: no source, so it counts as a person's action.
    ("failure_retried", "human", None, "Retrying failed run (M1-T1)", {"task_ids": ["M1-T1"]}),
]


def _seed(test: unittest.TestCase, *, legacy_export: bool = False) -> tuple[StateStore, Path]:
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    repo = Path(directory.name).resolve()
    rfc = repo / ".baton" / "00_RFC.md"
    rfc.parent.mkdir(parents=True)
    rfc.write_text("# Projection RFC\n", encoding="utf-8")
    store = StateStore(repo / ".baton" / "state.sqlite")
    store.create_run(repo, rfc, run_id=_RUN_ID)
    if legacy_export:
        fx.legacy_sample(store, _RUN_ID)
    store.register_plan(_RUN_ID, PlanDAG(
        rfc_version="v1.0", complexity_tier="S",
        milestones=[MilestoneSpec(id="M1", title="Milestone 1", tasks=[
            TaskSpec(id="M1-T1", title="Task 1", description="Add a key", allowed_paths=["src/api.py"]),
        ])],
    ))
    return store, repo


def _log_phase11(store: StateStore) -> None:
    for kind, actor, task_id, message, payload in _PHASE11_EVENTS:
        store.log_event(_RUN_ID, kind, message=message, actor=actor, task_id=task_id, payload=payload)


class BriefingProjectionTests(unittest.TestCase):
    def test_new_events_have_their_own_counts_and_none_fall_into_other(self) -> None:
        store, _ = _seed(self)
        cursor = {"event_id": max(int(e["id"]) for e in store.get_events(_RUN_ID, limit=-1)), "at": 1.0}
        _log_phase11(store)
        store.update_run_status(_RUN_ID, RunStatus.FAILED)

        [digest] = derive_briefing(store, cursor)["runs"]
        counts = digest["counts"]

        self.assertEqual(counts["other"], 0)
        self.assertEqual(sum(counts.values()), digest["event_count"])
        self.assertEqual(digest["event_count"], len(_PHASE11_EVENTS))
        self.assertEqual(counts["diagnoses"], 1)
        # A person's retries (including one from before Phase 11) and the engine's are counted apart.
        self.assertEqual(counts["failure_actions"], 2)
        self.assertEqual(counts["failure_actions_auto"], 1)
        self.assertEqual(counts["diagnosis_activity"], 7)

    def test_scope_and_timeout_extensions_are_notable(self) -> None:
        store, _ = _seed(self)
        cursor = {"event_id": max(int(e["id"]) for e in store.get_events(_RUN_ID, limit=-1)), "at": 1.0}
        _log_phase11(store)

        [digest] = derive_briefing(store, cursor)["runs"]
        notable = [(item["type"], item["kind"], item["task_id"], item["message"]) for item in digest["notable"]]

        self.assertEqual(notable, [
            ("task_scope_extended", "task_scope_extended", "M1-T1", "Extended the allowed paths of M1-T1 by 1 file"),
            ("gate_timeout_extended", "gate_timeout_extended", None, "Extended the gate timeout to 3600 seconds"),
        ])
        self.assertEqual(digest["notable_total"], 2)


class CaseExportProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.repo = _seed(self, legacy_export=True)
        self.enterContext(patch(
            "vibebaton.credentials.default_credentials_path", return_value=self.repo / "credentials.json",
        ))

    def _write_diagnosis(self) -> None:
        directory = run_directory(self.repo, _RUN_ID) / "diagnosis" / "diagnosis_1"
        directory.mkdir(parents=True)
        (directory / "report.md").write_text(
            f"# Why it failed\n\nThe gate printed `{_SECRET}` from C:\\Users\\caseworker\\keys.txt.\n",
            encoding="utf-8", newline="\n",
        )
        turns = [
            {"role": "user", "content": f"Is {_SECRET} the key?", "model": None, "at": 1.0},
            {"role": "assistant", "content": "It is a leaked token; rotate it.", "model": "agy_sub:gemini-4-carbon", "at": 1.0},
        ]
        (directory / "chat.jsonl").write_text(
            "".join(json.dumps(turn) + "\n" for turn in turns) + "not json\n", encoding="utf-8", newline="\n",
        )

    def test_export_carries_the_sanitized_report_and_chat(self) -> None:
        self._write_diagnosis()
        _log_phase11(self.store)
        baseline = export_sanitized_case(self.store, _RUN_ID, title="Projection")

        serialized = json.dumps(baseline)
        self.assertNotIn(_SECRET, serialized)
        self.assertNotIn("caseworker", serialized)
        self.assertIs(baseline["redaction_report"]["clean"], True)
        self.assertGreaterEqual(baseline["redaction_report"]["secrets_redacted"], 2)
        self.assertEqual(baseline["diagnoses"], [{
            "diagnosis_id": "diagnosis_1",
            "category": "deterministic",
            "target": "agy_sub:gemini-4-carbon@medium",
            "root_cause": "A pinned key set",
            "report_markdown": "# Why it failed\n\nThe gate printed `[REDACTED]` from <home>\\keys.txt.\n",
            "chat": [
                {"role": "user", "content": "Is [REDACTED] the key?"},
                {"role": "assistant", "content": "It is a leaked token; rotate it."},
            ],
        }])

    def test_damaged_chat_row_keeps_the_report_and_other_redacted_rows(self) -> None:
        self._write_diagnosis()
        _log_phase11(self.store)
        path = run_directory(self.repo, _RUN_ID) / "diagnosis" / "diagnosis_1" / "chat.jsonl"
        user, reply, _ = path.read_bytes().splitlines()
        for newline in (b"\n", b"\r\n", b"\r"):
            with self.subTest(newline=newline):
                path.write_bytes(newline.join([user, b'{"content":"\xe6', reply]))
                bundle = export_sanitized_case(self.store, _RUN_ID)
                [entry] = bundle["diagnoses"]
                self.assertIn("Why it failed", entry["report_markdown"])
                self.assertEqual([row["role"] for row in entry["chat"]], ["user", "assistant"])
                self.assertNotIn(_SECRET, json.dumps(bundle))

    def test_trace_maps_diagnosis_events_and_scope_extension(self) -> None:
        self._write_diagnosis()
        _log_phase11(self.store)
        bundle = export_sanitized_case(self.store, _RUN_ID)
        by_message = {event["message"]: event for event in bundle["trace"]}
        worker = next(node["id"] for node in bundle["graph"]["nodes"] if node["type"] == "worker_node")

        for message in (
            "Failure diagnosis diagnosis_1 started with agy_sub:gemini-4-carbon@medium",
            "Failure diagnosis diagnosis_1: deterministic",
            "Failure diagnosis diagnosis_2 failed: provider_error",
            "Failure diagnosis skipped: limit_reached",
        ):
            self.assertEqual((by_message[message]["kind"], by_message[message]["outcome"]), ("node_completed", "info"))
            self.assertEqual(by_message[message]["node_id"], "l0_planner")
        scope = by_message["Extended the allowed paths of M1-T1 by 1 file"]
        self.assertEqual((scope["kind"], scope["outcome"], scope["node_id"]), ("node_completed", "info", worker))

    def test_scope_extension_without_a_task_column_uses_its_payload(self) -> None:
        self.store.log_event(
            _RUN_ID, "task_scope_extended", message="Extended M1-T1", actor="engine",
            payload={"task_id": "M1-T1", "added_paths": ["tests/test_api.py"], "source": "auto_apply"},
        )
        bundle = export_sanitized_case(self.store, _RUN_ID)
        worker = next(node["id"] for node in bundle["graph"]["nodes"] if node["type"] == "worker_node")
        [scope] = [event for event in bundle["trace"] if event["message"] == "Extended M1-T1"]
        self.assertEqual(scope["node_id"], worker)

    def test_without_review_summaries_the_model_text_stays_out(self) -> None:
        self._write_diagnosis()
        _log_phase11(self.store)
        bundle = export_sanitized_case(self.store, _RUN_ID, include_review_summaries=False)
        self.assertEqual(bundle["diagnoses"], [{
            "diagnosis_id": "diagnosis_1", "category": "deterministic", "target": "agy_sub:gemini-4-carbon@medium",
        }])
        self.assertNotIn("leaked token", json.dumps(bundle))

    def test_a_missing_report_and_a_run_without_diagnoses(self) -> None:
        bundle = export_sanitized_case(self.store, _RUN_ID)
        self.assertNotIn("diagnoses", bundle)
        _log_phase11(self.store)
        [entry] = export_sanitized_case(self.store, _RUN_ID)["diagnoses"]
        self.assertEqual((entry["report_markdown"], entry["chat"]), ("", []))


if __name__ == "__main__":
    unittest.main()

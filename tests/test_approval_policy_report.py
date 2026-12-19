"""Acceptance examples for approval-policy reports and exports (RFC criterion 13)."""

from __future__ import annotations

import json

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import DESKPILOT_ADAPTER, events_of_kind
from tests.test_web_server import WebServerTestCase
from vibebaton import report
from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.case_export import export_sanitized_case
from vibebaton.db import StateStore
from vibebaton.evidence import record_gate_receipts
from vibebaton.gates import GateCommandResult
from vibebaton.schemas import DeferredScopeItem, MilestoneSpec, PlanDAG, RunStatus, TaskSpec


_TASKS = tuple(f"M1-T{number:02}" for number in range(1, 26))
_SOURCE_SHA = "a" * 40
_CLOSE_OUT_SHA = "b" * 40
_WORKBOOK_GATE = "python -m scripts.verify_workbook"
_REVIEW = {"verdict": "PASS", "summary": "Workbook assertions cover the deferred requirements."}
_ITEM = DeferredScopeItem(
    "2", "Reject an unexpected workbook calculation mode.", [DESKPILOT_ADAPTER],
    "Verify a manual-calculation workbook against a case that requires auto mode.",
)


class ApprovalPolicyReportTests(WebServerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store: StateStore = self.server.store
        policy = resolve_launch_policy("overnight", "smart_guard", ())
        self.run_id = self.store.create_run(self.repo, self.repo / "RFC.md", approval_policy=policy)
        fx.legacy_sample(self.store, self.run_id)
        self.store.register_plan(self.run_id, PlanDAG("v1", "M", [
            MilestoneSpec("M1", "Workbook", tasks=[TaskSpec(task_id, task_id) for task_id in _TASKS]),
            MilestoneSpec("M2", "Export", tasks=[TaskSpec("M2-T01", "Export workbook")]),
        ]))
        self.store.update_run_status(self.run_id, RunStatus.RUNNING)

    def defer(self, task_id: str) -> str:
        milestone_id = task_id.split("-")[0]
        deferral_id = f"workbook-{task_id}"
        policy = self.store.effective_approval_policy_snapshot(self.run_id)
        assert policy is not None
        self.store.complete_task(
            self.run_id, milestone_id, task_id, actor="bulk_worker", message="Merged case JSON",
            duration_sec=0.0, self_heals=0, rejects=0, escalated=False, summary="",
            scope_deferral={
                "deferral_id": deferral_id, "milestone_id": milestone_id, "source_task_id": task_id,
                "commit_sha": _SOURCE_SHA, "policy_event_id": policy.event_id, "items": [_ITEM.to_dict()],
            },
        )
        return deferral_id

    def record_gate(self, scope: str, target_id: str, milestone_id: str, *, exit_code: int = 0) -> int:
        result = GateCommandResult(_WORKBOOK_GATE, exit_code == 0, exit_code, "Gate fixture", "", 0.01)
        record_gate_receipts(self.store, self.run_id, scope, target_id, [result], milestone_id=milestone_id)
        return self.store.get_events(self.run_id, limit=1)[0]["id"]

    def close_out(self, *deferral_ids: str) -> None:
        self.store.complete_milestone(
            self.run_id, "M1", review=_REVIEW, reviewer="milestone_reviewer", message="Merged workbook assertions",
            deferral_ids=deferral_ids, milestone_commit_sha=_CLOSE_OUT_SHA,
        )

    def cursor(self) -> dict[str, int | float]:
        last, = self.store.get_events(self.run_id, limit=1)
        return {"event_id": last["id"], "at": last["created_at"]}

    def test_counts_distinguish_human_approval_and_policy_handling(self) -> None:
        chosen = self.store.open_decision(self.run_id, "milestone_amendment", "M1", None, _SOURCE_SHA)
        self.store.open_decision(self.run_id, "milestone_amendment", "M2", None, _SOURCE_SHA)
        policy_apply = self.store.open_decision(self.run_id, "task_scope_amendment", "M1", _TASKS[0], _SOURCE_SHA)
        reject = self.store.open_decision(self.run_id, "general", "M1", _TASKS[1], _SOURCE_SHA)
        cursor = self.cursor()

        self.store.resolve_decision(self.run_id, "approve", decision_id=chosen, auto_approve_same_kind=True)
        self.store.resolve_decision(self.run_id, "approve", decision_id=policy_apply, source="policy_apply")
        self.store.resolve_decision(self.run_id, "reject", decision_id=reject)
        first = self.defer("M1-T05")
        second = self.defer("M1-T06")
        self.defer("M2-T01")
        self.record_gate("milestone", "M1", "M1")
        self.close_out(first, second)

        digest, = report.derive_briefing(self.store, cursor)["runs"]
        counts = digest["counts"]
        self.assertEqual({key: counts[key] for key in (
            "scope_deferred", "scope_deferred_resolved", "auto_approved", "policy_updated", "decisions_resolved",
            "plan_lint_warnings", "other",
        )}, {
            "scope_deferred": 3, "scope_deferred_resolved": 1, "auto_approved": 1, "policy_updated": 1,
            "decisions_resolved": 3, "plan_lint_warnings": 0, "other": 0,
        })
        self.assertEqual(sum(counts.values()), digest["event_count"])
        self.assertEqual(digest["open_scope_deferrals"], 1)
        self.assertEqual(digest["human_approvals"], 1)
        self.assertEqual(digest["policy_auto_handled"], 5)

    def test_open_balance_includes_deferrals_before_the_reading_cursor(self) -> None:
        self.defer("M1-T05")
        first_cursor = self.cursor()
        self.store.log_event(self.run_id, "run_resumed")
        digest, = report.derive_briefing(self.store, first_cursor)["runs"]
        for key in ("scope_deferred", "scope_deferred_resolved", "auto_approved", "policy_updated"):
            self.assertEqual(digest["counts"][key], 0, key)
        self.assertEqual(digest["open_scope_deferrals"], 1)

    def test_briefing_detail_replays_all_deferrals_and_links_the_close_out_receipt(self) -> None:
        self.assertEqual(self.send_json("/api/briefing/seen", {})[0], 200)
        for task_id in _TASKS:
            self.store.log_event(self.run_id, "task_escalated", milestone_id="M1", task_id=task_id)
        self.record_gate("milestone", "M1", "M1")
        expected_ids = [self.defer(task_id) for task_id in _TASKS]
        self.record_gate("milestone", "M1", "M1", exit_code=1)
        receipt_id = self.record_gate("milestone", "M1", "M1")
        self.record_gate("task", _TASKS[0], "M1")
        self.record_gate("milestone", "M2", "M2")
        self.close_out(*expected_ids)
        self.record_gate("milestone", "M1", "M1")
        open_id = self.defer("M2-T01")

        status, _, briefing = self.get("/api/briefing")
        self.assertEqual(status, 200)
        digest, = briefing["runs"]
        self.assertGreater(digest["notable_total"], 20)
        self.assertEqual(len(digest["notable"]), 20)
        self.assertEqual(digest["open_scope_deferrals"], 1)

        # Reading the digest leaves the full run history available for the detail query.
        self.assertEqual(self.send_json("/api/briefing/seen", {"run_id": self.run_id})[0], 200)
        self.assertEqual(self.get("/api/briefing")[2]["runs"], [])
        cursor_path = self.credentials_path.with_name("briefing_cursors.json")
        cursor_before = cursor_path.read_bytes()
        events_before = self.store.get_events(self.run_id, limit=-1)
        status, _, detail = self.get(f"/api/briefing?run_id={self.run_id}")
        self.assertEqual(status, 200)
        deferrals = report.list_scope_deferrals(self.store, self.run_id)
        self.assertEqual(detail, {"run_id": self.run_id, "scope_deferrals": deferrals})
        self.assertEqual([item["deferral_id"] for item in deferrals], [*expected_ids, open_id])
        self.assertEqual([item["source_task_id"] for item in deferrals], [*_TASKS, "M2-T01"])
        registrations = events_of_kind(self.store, self.run_id, "scope_deferred")
        close_out, = events_of_kind(self.store, self.run_id, "scope_deferred_resolved")
        for item, event in zip(deferrals, registrations, strict=True):
            closed = event["milestone_id"] == "M1"
            self.assertEqual(item, {
                **event["payload"],
                "event_id": event["id"],
                "criterion_refs": ["2"],
                "resolved_event_id": close_out["id"] if closed else None,
                "milestone_commit_sha": _CLOSE_OUT_SHA if closed else None,
                "gate_receipt_event_id": receipt_id if closed else None,
            })

        status, _, handoffs = self.get(f"/api/runs/{self.run_id}/handoffs")
        self.assertEqual(status, 200)
        receipt, = [item for item in handoffs["receipts"] if item["event_id"] == receipt_id]
        self.assertEqual((receipt["scope"], receipt["target_id"], receipt["exit_code"]), ("milestone", "M1", 0))
        self.assertEqual(receipt["command"], _WORKBOOK_GATE)
        self.assertEqual(cursor_path.read_bytes(), cursor_before)
        self.assertEqual(self.store.get_events(self.run_id, limit=-1), events_before)
        self.assertEqual(self.get("/api/briefing?run_id=missing-run")[0], 404)

    def test_sanitized_case_preserves_approval_policy_event_kinds_and_actors(self) -> None:
        deferral_id = self.defer("M1-T05")
        secret = "case-export-private-fixture-token"
        self.store.log_event(
            self.run_id, "auto_approved", actor="engine", task_id="M1-T06", milestone_id="M1",
            message=f"Policy decision note {secret}", payload={"source": "policy"},
        )
        self.record_gate("milestone", "M1", "M1")
        self.close_out(deferral_id)
        self.store.log_event(self.run_id, "approval_policy_updated", actor=f"engine {secret}")

        bundle = export_sanitized_case(self.store, self.run_id, extra_secrets=[secret])
        policy_events = [event for event in bundle["trace"] if "event_kind" in event]
        self.assertEqual([(event["event_kind"], event["actor"]) for event in policy_events], [
            ("approval_policy_updated", "human"),
            ("scope_deferred", "engine"),
            ("auto_approved", "engine"),
            ("scope_deferred_resolved", "engine"),
            ("approval_policy_updated", "engine [REDACTED]"),
        ])
        self.assertIn("[REDACTED]", policy_events[2]["message"])
        self.assertNotIn(secret, json.dumps(bundle))
        self.assertTrue(bundle["redaction_report"]["clean"])

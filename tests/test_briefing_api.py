"""Red-first unit and HTTP contract tests for Studio Workbench Phase 6 (Milestone 1).

Covers:
1. ``StateStore.get_events_after(after_id, run_ids=...)``
2. ``vibebaton.report.derive_briefing(store, cursor, limit=..., now=...)``
3. ``GET /api/briefing`` and ``POST /api/briefing/seen`` + ``briefing_cursors.json``
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from tests import repair_fixtures as fx
from vibebaton.db import StateStore
from vibebaton.evidence import STUDIO_MILESTONE, record_gate_receipts
from vibebaton.report import derive_inbox, list_scope_deferrals
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import create_server

DEV_ORIGIN = "http://localhost:5173"
EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "baton.example.toml"

EXPECTED_COUNT_KEYS = frozenset(
    {
        "run_completed",
        "run_failed",
        "run_paused",
        "run_resumed",
        "milestones_passed",
        "milestones_rejected",
        "tasks_passed",
        "tasks_failed",
        "tasks_escalated",
        "gate_passed",
        "gate_failed",
        "decisions_resolved",
        "diagnoses",
        "failure_actions",
        "failure_actions_auto",
        "diagnosis_activity",
        "plan_lint_warnings",
        "other",
    }
)

NOTABLE_ITEM_KEYS = frozenset(
    {
        "event_id",
        "type",
        "kind",
        "created_at",
        "milestone_id",
        "task_id",
        "message",
        "exit_code",
    }
)

FORBIDDEN_BILLING_KEYS = frozenset(
    {
        "cost",
        "cost_usd",
        "tokens",
        "billing",
        "total_cost_usd",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
    }
)


def _derive_briefing(
    store: StateStore,
    cursor: dict[str, Any] | None,
    *,
    limit: int = 20,
    now: float | None = None,
) -> dict[str, Any]:
    from vibebaton.report import derive_briefing

    return derive_briefing(store, cursor, limit=limit, now=now)


def _assert_no_billing_keys(obj: Any, *, path: str = "$") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            lowered = str(key).lower()
            if lowered in FORBIDDEN_BILLING_KEYS:
                raise AssertionError(f"Forbidden billing/token key {key!r} found at {path}.{key}")
            _assert_no_billing_keys(value, path=f"{path}.{key}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_billing_keys(item, path=f"{path}[{idx}]")


def _create_isolated_store(test_case: unittest.TestCase) -> tuple[StateStore, Path]:
    tmp = tempfile.TemporaryDirectory()
    test_case.addCleanup(tmp.cleanup)
    repo = Path(tmp.name).resolve()
    rfc_path = repo / ".baton" / "00_RFC.md"
    rfc_path.parent.mkdir(parents=True, exist_ok=True)
    rfc_path.write_text("# Briefing Test RFC\n", encoding="utf-8")
    store = StateStore(repo / ".baton" / "state.sqlite")
    return store, repo


def _create_run_with_plan(
    store: StateStore,
    repo: Path,
    run_id: str,
    *,
    milestone_id: str = "M1",
    task_id: str = "T1",
) -> str:
    rfc_path = repo / ".baton" / "00_RFC.md"
    if not rfc_path.exists():
        rfc_path.parent.mkdir(parents=True, exist_ok=True)
        rfc_path.write_text("# Briefing Test RFC\n", encoding="utf-8")
    store.create_run(repo, rfc_path, run_id=run_id)
    plan = PlanDAG(
        rfc_version="v1.0",
        complexity_tier="S",
        milestones=[
            MilestoneSpec(
                id=milestone_id,
                title="Milestone 1",
                tasks=[TaskSpec(id=task_id, title="Task 1", description="Do work")],
            )
        ],
    )
    store.register_plan(run_id, plan)
    return run_id


def _max_event_id(store: StateStore) -> int:
    with closing(sqlite3.connect(str(store.db_path))) as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
        return int(row[0])


def _set_run_created_at(store: StateStore, run_id: str, created_at: float) -> None:
    with closing(sqlite3.connect(str(store.db_path))) as conn:
        with conn:
            conn.execute("UPDATE runs SET created_at = ? WHERE id = ?", (created_at, run_id))


def _snapshot_run_updated_at(store: StateStore) -> dict[str, float]:
    with closing(sqlite3.connect(str(store.db_path))) as conn:
        rows = conn.execute("SELECT id, updated_at FROM runs ORDER BY id ASC").fetchall()
        return {str(row[0]): float(row[1]) for row in rows}


def _snapshot_event_count(store: StateStore) -> int:
    with closing(sqlite3.connect(str(store.db_path))) as conn:
        row = conn.execute("SELECT COUNT(*) FROM events").fetchone()
        return int(row[0])


class TestStateStoreEventsAfter(unittest.TestCase):
    """Contract tests for StateStore.get_events_after."""

    def test_returns_all_events_after_id_in_ascending_order_without_200_cap(self) -> None:
        store, repo = _create_isolated_store(self)
        _create_run_with_plan(store, repo, "run-a")
        _create_run_with_plan(store, repo, "run-b")
        after_id = _max_event_id(store)

        expected_count = 260
        for idx in range(expected_count):
            rid = "run-a" if idx % 2 == 0 else "run-b"
            store.log_event(rid, "task_passed", task_id="T1", milestone_id="M1", message=f"msg-{idx}")

        rows = store.get_events_after(after_id)
        self.assertEqual(len(rows), expected_count)
        self.assertTrue(all(isinstance(row, dict) for row in rows))
        ids = [row["id"] for row in rows]
        self.assertEqual(ids, sorted(ids))
        self.assertTrue(all(eid > after_id for eid in ids))
        self.assertEqual(rows[0]["message"], "msg-0")
        self.assertEqual(rows[-1]["message"], f"msg-{expected_count - 1}")

        self.assertEqual(store.get_events_after(ids[-1]), [])
        self.assertEqual(store.get_events_after(ids[-1] + 50), [])

        all_rows = store.get_events_after(0)
        self.assertEqual(len(all_rows), _snapshot_event_count(store))

    def test_run_ids_filtering_none_empty_and_non_empty(self) -> None:
        store, repo = _create_isolated_store(self)
        _create_run_with_plan(store, repo, "run-1")
        _create_run_with_plan(store, repo, "run-2")
        _create_run_with_plan(store, repo, "run-3")
        after_id = _max_event_id(store)

        store.log_event("run-1", "task_passed", message="r1")
        store.log_event("run-2", "task_failed", message="r2")
        store.log_event("run-3", "task_escalated", message="r3")

        self.assertEqual(store.get_events_after(after_id, run_ids=[]), [])
        self.assertEqual(store.get_events_after(after_id, run_ids=()), [])

        filtered = store.get_events_after(after_id, run_ids=["run-1", "run-3"])
        self.assertEqual([r["run_id"] for r in filtered], ["run-1", "run-3"])

        single = store.get_events_after(after_id, run_ids=("run-2",))
        self.assertEqual([r["run_id"] for r in single], ["run-2"])

        unfiltered = store.get_events_after(after_id, run_ids=None)
        self.assertEqual([r["run_id"] for r in unfiltered], ["run-1", "run-2", "run-3"])

    def test_read_only_no_schema_or_data_mutation(self) -> None:
        store, repo = _create_isolated_store(self)
        _create_run_with_plan(store, repo, "run-ro")
        store.log_event("run-ro", "task_passed", message="ok")

        with closing(sqlite3.connect(str(store.db_path))) as conn:
            tables_before = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        events_before = _snapshot_event_count(store)
        updated_before = _snapshot_run_updated_at(store)

        rows = store.get_events_after(0, run_ids=["run-ro"])
        self.assertGreaterEqual(len(rows), 1)

        with closing(sqlite3.connect(str(store.db_path))) as conn:
            tables_after = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        self.assertEqual(tables_before, tables_after)
        self.assertEqual(_snapshot_event_count(store), events_before)
        self.assertEqual(_snapshot_run_updated_at(store), updated_before)


class TestDeriveBriefing(unittest.TestCase):
    """Contract tests for vibebaton.report.derive_briefing."""

    def test_none_cursor_returns_empty_briefing_and_respects_limit(self) -> None:
        store, repo = _create_isolated_store(self)
        _create_run_with_plan(store, repo, "run-none-cursor")
        store.update_run_status("run-none-cursor", RunStatus.FAILED, summary="Boom")
        store.log_event("run-none-cursor", "run_failed", message="Boom")

        default_res = _derive_briefing(store, None)
        self.assertEqual(
            default_res,
            {"window": 20, "cursor": None, "has_attention": False, "runs": []},
        )
        custom_res = _derive_briefing(store, None, limit=5, now=12345.0)
        self.assertEqual(
            custom_res,
            {"window": 5, "cursor": None, "has_attention": False, "runs": []},
        )

    def test_pure_function_does_not_mutate_store_or_write_files(self) -> None:
        store, repo = _create_isolated_store(self)
        _create_run_with_plan(store, repo, "run-pure")
        cursor_id = _max_event_id(store)
        store.log_event("run-pure", "task_passed", task_id="T1", milestone_id="M1", message="done")

        non_db_files_before = sorted(
            str(p.relative_to(repo))
            for p in repo.rglob("*")
            if p.is_file() and not p.name.startswith("state.sqlite")
        )
        events_before = _snapshot_event_count(store)
        updated_before = _snapshot_run_updated_at(store)

        res = _derive_briefing(store, {"event_id": cursor_id, "at": 1000.0})
        self.assertEqual(len(res["runs"]), 1)

        non_db_files_after = sorted(
            str(p.relative_to(repo))
            for p in repo.rglob("*")
            if p.is_file() and not p.name.startswith("state.sqlite")
        )
        self.assertEqual(non_db_files_before, non_db_files_after)
        self.assertEqual(_snapshot_event_count(store), events_before)
        self.assertEqual(_snapshot_run_updated_at(store), updated_before)

    def test_exact_counts_for_over_250_events_and_all_13_groups(self) -> None:
        store, repo = _create_isolated_store(self)
        _create_run_with_plan(store, repo, "run-big")
        # Pre-cursor noise that must not be counted.
        store.log_event("run-big", "task_failed", milestone_id="M1", task_id="T1", message="before cursor")
        cursor_id = _max_event_id(store)
        cursor_at = 2000.0

        # Emit events covering all 13 count groups, >250 total events, and >20 notable events.
        events_spec: list[tuple[str, str | None, str | None, str, dict[str, Any] | None]] = [
            # 1. run_completed (2)
            ("run_completed", None, None, "Run done", None),
            ("final_gate_approved", None, None, "Approved", None),
            # 2. run_failed (2)
            ("run_failed", None, None, "Run failed", None),
            ("human_attention_required", None, None, "Att failed", {"category": "failed"}),
            # 3. run_paused (1)
            ("run_paused", None, None, "Paused", None),
            # 4. run_resumed (2)
            ("run_resumed", None, None, "Resumed 1", None),
            ("run_resumed", None, None, "Resumed 2", None),
            # 5. milestones_passed (2)
            ("milestone_passed", "M1", None, "MS passed 1", None),
            ("milestone_passed", "M1", None, "MS passed 2", None),
            # 6. milestones_rejected (2)
            ("milestone_rejected", "M1", None, "MS rejected 1", None),
            ("milestone_rejected", "M1", None, "MS rejected 2", None),
            # 8. tasks_failed (4)
            ("task_failed", "M1", "T1", "Task fail 1", None),
            ("task_failed", "M1", "T1", "Task fail 2", None),
            ("task_failed", "M1", "T1", "Task fail 3", None),
            ("task_failed", "M1", "T1", "Task fail 4", None),
            # 9. tasks_escalated (4)
            ("task_escalated", "M1", "T1", "Esc 1", None),
            ("task_escalated", "M1", "T1", "Esc 2", None),
            ("manual_escalation", "M1", "T1", "Manual esc 1", None),
            ("manual_escalation", "M1", "T1", "Manual esc 2", None),
            # 10. gate_passed (3)
            ("gate_receipt", "M1", "T1", "Gate ok 1", {"exit_code": 0}),
            ("gate_receipt", "M1", "T1", "Gate ok 2", {"exit_code": 0}),
            ("gate_receipt", "M1", "T1", "Gate ok 3", {"exit_code": 0}),
            # 11. gate_failed (10 -> pushes notable_total well above 20!)
            *[
                ("gate_receipt", "M1", "T1", f"Gate fail {i}", {"exit_code": i + 1})
                for i in range(10)
            ],
            # 12. decisions_resolved (6: all 6 kinds)
            ("human_decision", "M1", "T1", "Decision", {"decision": "approve"}),
            ("human_resolved", "M1", "T1", "Resolved", None),
            ("final_gate_rolled_back", None, None, "Rolled back", None),
            ("revision_requested", None, None, "Revision", None),
            ("criterion_binding_confirmed", None, None, "Binding confirmed", None),
            ("lineage_rolled_back", None, None, "Lineage rollback", None),
            # 13. other (non-failed attention, invalid gate_receipt exit_codes, unknown, billing)
            ("human_attention_required", None, None, "Att waiting", {"category": "waiting_human"}),
            ("human_attention_required", None, None, "Att cooldown", {"category": "long_cooldown"}),
            ("human_attention_required", None, None, "Att no cat", {}),
            ("run_exception", None, None, "Unhandled exception", None),
            ("brand_new_unknown_kind", None, None, "Unknown event", None),
            ("gate_receipt", "M1", "T1", "Gate missing exit", {}),
            ("gate_receipt", "M1", "T1", "Gate bool True", {"exit_code": True}),
            ("gate_receipt", "M1", "T1", "Gate bool False", {"exit_code": False}),
            ("gate_receipt", "M1", "T1", "Gate str exit", {"exit_code": "0"}),
            ("gate_receipt", "M1", "T1", "Gate float exit", {"exit_code": 0.0}),
            (
                "role_completed",
                "M1",
                "T1",
                "Role telemetry",
                {"prompt_tokens": 1200, "completion_tokens": 300, "cost_usd": 0.42},
            ),
        ]

        # 7. tasks_passed (230 -> brings total > 265)
        for i in range(230):
            events_spec.append(("task_passed", "M1", "T1", f"Task passed {i}", None))

        for kind, mid, tid, msg, payload in events_spec:
            store.log_event("run-big", kind, milestone_id=mid, task_id=tid, message=msg, payload=payload)

        # Also insert a gate_receipt row with malformed JSON directly to verify it lands in `other`.
        with closing(sqlite3.connect(str(store.db_path))) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO events (run_id, task_id, milestone_id, kind, actor, message, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("run-big", "T1", "M1", "gate_receipt", "engine", "Corrupt json", "{not-json", time.time()),
                )

        store.update_run_status("run-big", RunStatus.RUNNING)

        briefing = _derive_briefing(store, {"event_id": cursor_id, "at": cursor_at})
        _assert_no_billing_keys(briefing)

        self.assertEqual(briefing["window"], 20)
        self.assertEqual(briefing["cursor"], {"event_id": cursor_id, "at": cursor_at})
        self.assertIs(briefing["has_attention"], True)
        self.assertEqual(len(briefing["runs"]), 1)

        run_digest = briefing["runs"][0]
        self.assertEqual(run_digest["run_id"], "run-big")
        self.assertEqual(run_digest["status"], "RUNNING")
        self.assertEqual(run_digest["since"], {"event_id": cursor_id, "at": cursor_at})

        # Verify against direct SQL queries on events.
        with closing(sqlite3.connect(str(store.db_path))) as conn:
            conn.row_factory = sqlite3.Row
            db_rows = conn.execute(
                "SELECT * FROM events WHERE run_id = ? AND id > ? ORDER BY id ASC",
                ("run-big", cursor_id),
            ).fetchall()

        self.assertGreater(len(db_rows), 250)
        self.assertEqual(run_digest["event_count"], len(db_rows))
        self.assertEqual(run_digest["first_event_id"], db_rows[0]["id"])
        self.assertEqual(run_digest["last_event_id"], db_rows[-1]["id"])
        self.assertEqual(run_digest["first_event_at"], float(db_rows[0]["created_at"]))
        self.assertEqual(run_digest["last_event_at"], float(db_rows[-1]["created_at"]))

        counts = run_digest["counts"]
        self.assertEqual(frozenset(counts.keys()), EXPECTED_COUNT_KEYS)
        self.assertEqual(sum(counts.values()), len(db_rows))
        self.assertEqual(
            counts,
            {
                "run_completed": 2,
                "run_failed": 2,
                "run_paused": 1,
                "run_resumed": 2,
                "milestones_passed": 2,
                "milestones_rejected": 2,
                "tasks_passed": 230,
                "tasks_failed": 4,
                "tasks_escalated": 4,
                "gate_passed": 3,
                "gate_failed": 10,
                "decisions_resolved": 6,
                "diagnoses": 0,
                "failure_actions": 0,
                "failure_actions_auto": 0,
                "diagnosis_activity": 0,
                "plan_lint_warnings": 0,
                "other": 12,
            },
        )

        # Notable events: 2 + 2 + 1 + 2 + 4 + 4 + 10 = 25 total, capped at 20.
        self.assertEqual(run_digest["notable_total"], 25)
        notable = run_digest["notable"]
        self.assertEqual(len(notable), 20)
        notable_ids = [item["event_id"] for item in notable]
        self.assertEqual(notable_ids, sorted(notable_ids))
        self.assertEqual(len(set(notable_ids)), 20)

        db_by_id = {row["id"]: dict(row) for row in db_rows}
        for item in notable:
            self.assertEqual(frozenset(item.keys()), NOTABLE_ITEM_KEYS)
            db_row = db_by_id.get(item["event_id"])
            self.assertIsNotNone(db_row, f"Notable event_id {item['event_id']} missing in DB")
            assert db_row is not None
            self.assertEqual(item["kind"], db_row["kind"])
            self.assertEqual(item["created_at"], float(db_row["created_at"]))
            self.assertEqual(item["milestone_id"], db_row["milestone_id"])
            self.assertEqual(item["task_id"], db_row["task_id"])
            expected_msg = "" if item["type"] == "milestone_rejected" else db_row["message"]
            self.assertEqual(item["message"], expected_msg)
            if item["type"] == "gate_failed":
                self.assertEqual(item["kind"], "gate_receipt")
                self.assertIs(type(item["exit_code"]), int)
                self.assertNotEqual(item["exit_code"], 0)
            else:
                self.assertIsNone(item["exit_code"])

        # Also verify notable type mapping specifically when <= 20 notable events exist.
        small_store, small_repo = _create_isolated_store(self)
        _create_run_with_plan(small_store, small_repo, "run-notable-types")
        small_cursor = _max_event_id(small_store)
        small_store.log_event("run-notable-types", "final_gate_approved", message="fg")
        small_store.log_event(
            "run-notable-types",
            "human_attention_required",
            message="att-fail",
            payload={"category": "failed"},
        )
        small_store.log_event("run-notable-types", "run_paused", message="rp")
        small_store.log_event(
            "run-notable-types",
            "milestone_rejected",
            actor="milestone_reviewer:claude-opus-5-5",
            milestone_id="M1",
            message="Model-written review summary that must never appear in briefing",
        )
        small_store.log_event(
            "run-notable-types",
            "task_failed",
            actor="critical_executor:gpt-5.6-sol",
            milestone_id="M1",
            task_id="T1",
            message="Model-written executor note that must never appear in briefing",
        )
        small_store.log_event("run-notable-types", "manual_escalation", milestone_id="M1", task_id="T1", message="me")
        small_store.log_event(
            "run-notable-types",
            "gate_receipt",
            milestone_id="M1",
            task_id="T1",
            message="gf",
            payload={"exit_code": 2},
        )
        small_res = _derive_briefing(small_store, {"event_id": small_cursor, "at": 100.0})
        small_notable = small_res["runs"][0]["notable"]
        self.assertEqual(
            [(item["type"], item["kind"], item["exit_code"], item["message"]) for item in small_notable],
            [
                ("run_completed", "final_gate_approved", None, "fg"),
                ("run_failed", "human_attention_required", None, "att-fail"),
                ("run_paused", "run_paused", None, "rp"),
                ("milestone_rejected", "milestone_rejected", None, ""),
                ("task_failed", "task_failed", None, ""),
                ("task_escalated", "manual_escalation", None, "me"),
                ("gate_failed", "gate_receipt", 2, "gf"),
            ],
        )

    def test_environment_error_gate_receipt_keeps_its_reason_and_omits_the_failure_text(self) -> None:
        store, repo = _create_isolated_store(self)
        _create_run_with_plan(store, repo, "run-gate-environment")
        cursor_id = _max_event_id(store)
        reason = "FileNotFoundError: [WinError 2] The system cannot find the file specified"
        store.log_event(
            "run-gate-environment",
            "gate_receipt",
            milestone_id="M1",
            task_id="T1",
            message="Gate `verify` -> FAIL (exit=127)",
            payload={"exit_code": 127, "environment_error": reason},
        )
        store.log_event(
            "run-gate-environment",
            "gate_receipt",
            milestone_id="M1",
            task_id="T1",
            message="Gate `verify` -> FAIL (exit=127)",
            payload={"exit_code": 127},
        )

        briefing = _derive_briefing(store, {"event_id": cursor_id, "at": 100.0})
        run_digest = briefing["runs"][0]
        environment, failure = run_digest["notable"]
        self.assertEqual((environment["type"], environment["kind"]), ("gate_failed", "gate_receipt"))
        self.assertEqual((environment["exit_code"], environment["environment_error"]), (127, reason))
        self.assertEqual(environment["message"], "")
        self.assertNotIn("environment_error", failure)
        self.assertEqual((failure["type"], failure["exit_code"]), ("gate_failed", 127))
        self.assertIn("FAIL (exit=127)", failure["message"])
        self.assertEqual(run_digest["counts"]["gate_failed"], 2)

    def test_exit_code_zero_failed_gate_receipts_count_as_failed_and_keep_legacy_pass_compat(self) -> None:
        failed_cases = (
            (
                "zero-tests",
                {
                    "command": "python -m unittest",
                    "exit_code": 0,
                    "passed": True,
                    "duration_sec": 0.01,
                    "stdout": "Ran 0 tests in 0.000s\n\nOK",
                    "stderr": "",
                },
                None,
            ),
            (
                "env-error",
                {
                    "command": "python -m unittest",
                    "exit_code": 0,
                    "passed": True,
                    "duration_sec": 0.01,
                    "stdout": "Ran 1 test in 0.010s\n\nOK",
                    "stderr": "",
                    "environment_error": "WSL runner unavailable",
                },
                "WSL runner unavailable",
            ),
            (
                "missing-regression-proof",
                {
                    "command": STUDIO_MILESTONE,
                    "exit_code": 0,
                    "passed": True,
                    "duration_sec": 0.05,
                    "stdout": "Ran 10 tests in 0.050s\n\nOK",
                    "stderr": "",
                },
                None,
            ),
        )
        for label, result, expected_env_error in failed_cases:
            with self.subTest(case=label):
                store, repo = _create_isolated_store(self)
                run_id = _create_run_with_plan(store, repo, f"run-{label}")
                cursor_id = _max_event_id(store)
                record_gate_receipts(store, run_id, "milestone", "M1", [result], milestone_id="M1")

                digest, = _derive_briefing(store, {"event_id": cursor_id, "at": 100.0})["runs"]
                self.assertEqual(digest["counts"]["gate_passed"], 0)
                self.assertEqual(digest["counts"]["gate_failed"], 1)
                self.assertTrue(digest["has_failure"])
                notable, = digest["notable"]
                self.assertEqual((notable["type"], notable["kind"], notable["exit_code"]), ("gate_failed", "gate_receipt", 0))
                if expected_env_error is not None:
                    self.assertEqual(notable.get("environment_error"), expected_env_error)

        with self.subTest(case="normal-pass"):
            store, repo = _create_isolated_store(self)
            run_id = _create_run_with_plan(store, repo, "run-normal-pass")
            cursor_id = _max_event_id(store)
            record_gate_receipts(
                store,
                run_id,
                "milestone",
                "M1",
                [
                    {
                        "command": "python -m unittest",
                        "exit_code": 0,
                        "passed": True,
                        "duration_sec": 0.01,
                        "stdout": "Ran 3 tests in 0.010s\n\nOK",
                        "stderr": "",
                    }
                ],
                milestone_id="M1",
            )
            digest, = _derive_briefing(store, {"event_id": cursor_id, "at": 100.0})["runs"]
            self.assertEqual(digest["counts"]["gate_passed"], 1)
            self.assertEqual(digest["counts"]["gate_failed"], 0)
            self.assertFalse(digest["has_failure"])

        with self.subTest(case="legacy-pass-without-passed-field"):
            store, repo = _create_isolated_store(self)
            run_id = _create_run_with_plan(store, repo, "run-legacy-pass")
            cursor_id = _max_event_id(store)
            store.log_event(
                run_id,
                "gate_receipt",
                milestone_id="M1",
                message="Gate `python -m unittest` -> PASS",
                payload={
                    "scope": "milestone",
                    "target_id": "M1",
                    "command": "python -m unittest",
                    "exit_code": 0,
                },
            )
            digest, = _derive_briefing(store, {"event_id": cursor_id, "at": 100.0})["runs"]
            self.assertEqual(digest["counts"]["gate_passed"], 1)
            self.assertEqual(digest["counts"]["gate_failed"], 0)
            self.assertFalse(digest["has_failure"])

    def test_scope_deferral_ignores_exit_code_zero_failed_gate_receipts_and_accepts_valid_or_legacy(self) -> None:
        def _register_deferral(store: StateStore, run_id: str, deferral_id: str) -> None:
            store.log_event(
                run_id,
                "scope_deferred",
                milestone_id="M1",
                task_id="T1",
                payload={
                    "deferral_id": deferral_id,
                    "milestone_id": "M1",
                    "source_task_id": "T1",
                    "commit_sha": "a" * 40,
                    "items": [{"criterion_ref": "1", "summary": "deferred check"}],
                },
            )

        def _close_deferral(store: StateStore, run_id: str, deferral_id: str) -> None:
            store.log_event(
                run_id,
                "scope_deferred_resolved",
                milestone_id="M1",
                payload={
                    "deferral_ids": [deferral_id],
                    "milestone_commit_sha": "b" * 40,
                },
            )

        failed_cases = (
            (
                "zero-tests",
                {
                    "command": "python -m unittest",
                    "exit_code": 0,
                    "passed": True,
                    "duration_sec": 0.01,
                    "stdout": "Ran 0 tests in 0.000s\n\nOK",
                    "stderr": "",
                },
            ),
            (
                "env-error",
                {
                    "command": "python -m unittest",
                    "exit_code": 0,
                    "passed": True,
                    "duration_sec": 0.01,
                    "stdout": "Ran 1 test in 0.010s\n\nOK",
                    "stderr": "",
                    "environment_error": "WSL runner unavailable",
                },
            ),
            (
                "missing-regression-proof",
                {
                    "command": STUDIO_MILESTONE,
                    "exit_code": 0,
                    "passed": True,
                    "duration_sec": 0.05,
                    "stdout": "Ran 10 tests in 0.050s\n\nOK",
                    "stderr": "",
                },
            ),
        )
        for label, result in failed_cases:
            with self.subTest(case=label):
                store, repo = _create_isolated_store(self)
                run_id = _create_run_with_plan(store, repo, f"run-def-{label}")
                _register_deferral(store, run_id, f"def-{label}")
                record_gate_receipts(store, run_id, "milestone", "M1", [result], milestone_id="M1")
                _close_deferral(store, run_id, f"def-{label}")
                deferral, = list_scope_deferrals(store, run_id)
                self.assertIsNone(deferral["gate_receipt_event_id"])

        with self.subTest(case="normal-pass"):
            store, repo = _create_isolated_store(self)
            run_id = _create_run_with_plan(store, repo, "run-def-normal-pass")
            _register_deferral(store, run_id, "def-normal-pass")
            record_gate_receipts(
                store,
                run_id,
                "milestone",
                "M1",
                [
                    {
                        "command": "python -m unittest",
                        "exit_code": 0,
                        "passed": True,
                        "duration_sec": 0.01,
                        "stdout": "Ran 3 tests in 0.010s\n\nOK",
                        "stderr": "",
                    }
                ],
                milestone_id="M1",
            )
            receipt_id = _max_event_id(store)
            _close_deferral(store, run_id, "def-normal-pass")
            deferral, = list_scope_deferrals(store, run_id)
            self.assertEqual(deferral["gate_receipt_event_id"], receipt_id)

        with self.subTest(case="legacy-pass-without-passed-field"):
            store, repo = _create_isolated_store(self)
            run_id = _create_run_with_plan(store, repo, "run-def-legacy-pass")
            _register_deferral(store, run_id, "def-legacy-pass")
            store.log_event(
                run_id,
                "gate_receipt",
                milestone_id="M1",
                message="Gate `python -m unittest` -> PASS",
                payload={
                    "scope": "milestone",
                    "target_id": "M1",
                    "command": "python -m unittest",
                    "exit_code": 0,
                },
            )
            legacy_receipt_id = _max_event_id(store)
            _close_deferral(store, run_id, "def-legacy-pass")
            deferral, = list_scope_deferrals(store, run_id)
            self.assertEqual(deferral["gate_receipt_event_id"], legacy_receipt_id)

    def test_window_limit_and_excludes_runs_without_new_events(self) -> None:
        store, repo = _create_isolated_store(self)
        for idx, rid in enumerate(("run-old-1", "run-old-2", "run-new-1", "run-new-2")):
            _create_run_with_plan(store, repo, rid)
            _set_run_created_at(store, rid, 1000.0 + idx * 10.0)

        cursor_id = _max_event_id(store)

        # Old runs outside limit=2 get new events; run-new-1 gets NO new events; run-new-2 gets 2 events.
        store.log_event("run-old-1", "task_failed", message="old1")
        store.log_event("run-old-2", "task_failed", message="old2")
        store.log_event("run-new-2", "task_passed", message="new2-a")
        r2_first_new_id = _max_event_id(store)
        store.log_event("run-new-2", "task_passed", message="new2-b")
        r2_last_new_id = _max_event_id(store)

        # Cursor without `runs` key defaults cleanly.
        res = _derive_briefing(store, {"event_id": cursor_id, "at": 1500.0}, limit=2)
        self.assertEqual(res["window"], 2)
        self.assertEqual([r["run_id"] for r in res["runs"]], ["run-new-2"])
        self.assertEqual(res["runs"][0]["event_count"], 2)

        # Per-run override greater than workspace cursor hides earlier events.
        res_override = _derive_briefing(
            store,
            {
                "event_id": cursor_id,
                "at": 1500.0,
                "runs": {"run-new-2": {"event_id": r2_first_new_id, "at": 1600.0}},
            },
            limit=2,
        )
        self.assertEqual([r["run_id"] for r in res_override["runs"]], ["run-new-2"])
        self.assertEqual(res_override["runs"][0]["since"], {"event_id": r2_first_new_id, "at": 1600.0})
        self.assertEqual(res_override["runs"][0]["event_count"], 1)
        self.assertEqual(res_override["runs"][0]["first_event_id"], r2_last_new_id)

        # Per-run override at or beyond last event excludes run completely.
        res_read = _derive_briefing(
            store,
            {
                "event_id": cursor_id,
                "at": 1500.0,
                "runs": {"run-new-2": {"event_id": r2_last_new_id, "at": 1700.0}},
            },
            limit=2,
        )
        self.assertEqual(res_read["runs"], [])
        self.assertIs(res_read["has_attention"], False)

        # Per-run override LOWER than workspace cursor uses workspace cursor.
        res_lower_override = _derive_briefing(
            store,
            {
                "event_id": r2_first_new_id,
                "at": 1800.0,
                "runs": {"run-new-2": {"event_id": cursor_id, "at": 1500.0}},
            },
            limit=2,
        )
        self.assertEqual(res_lower_override["runs"][0]["since"], {"event_id": r2_first_new_id, "at": 1800.0})
        self.assertEqual(res_lower_override["runs"][0]["event_count"], 1)

    def test_waiting_items_target_stage_has_failure_ordering_and_has_attention(self) -> None:
        store, repo = _create_isolated_store(self)
        for idx, rid in enumerate(("run-quiet-low", "run-quiet-high", "run-fail-low", "run-wait-high", "run-completed")):
            _create_run_with_plan(store, repo, rid)
            _set_run_created_at(store, rid, 2000.0 + idx * 10.0)

        cursor_id = _max_event_id(store)

        # run-fail-low: status RUNNING, has task_failed -> has_failure=True, has_waiting=False, target=build
        store.update_run_status("run-fail-low", RunStatus.RUNNING)
        store.log_event("run-fail-low", "task_failed", milestone_id="M1", task_id="T1", message="err")

        # run-wait-high: status READY_FOR_FINAL_GATE -> waiting from inbox (signoff), has_failure=False
        # Simulated pre-contract completion with no reviewed candidate.
        fx.legacy_sample(store, "run-wait-high")
        store.update_run_status("run-wait-high", RunStatus.READY_FOR_FINAL_GATE, summary="Ready")
        store.log_event("run-wait-high", "ready_for_final_gate", message="Ready")

        # run-completed: status COMPLETED, only task_passed after cursor -> target=signoff, has_failure=False
        store.update_run_status("run-completed", RunStatus.COMPLETED, summary="Done")
        store.log_event("run-completed", "task_passed", milestone_id="M1", task_id="T1", message="pass")

        # run-quiet-low & run-quiet-high: only task_passed/milestone_passed (not notable, not waiting)
        store.update_run_status("run-quiet-low", RunStatus.RUNNING)
        store.log_event("run-quiet-low", "task_passed", milestone_id="M1", task_id="T1", message="pass low")
        store.update_run_status("run-quiet-high", RunStatus.RUNNING)
        store.log_event("run-quiet-high", "milestone_passed", milestone_id="M1", message="ms pass high")

        now_ts = time.time()
        inbox_items = derive_inbox(store, limit=20, now=now_ts)["items"]
        briefing = _derive_briefing(store, {"event_id": cursor_id, "at": 2100.0}, limit=20, now=now_ts)
        _assert_no_billing_keys(briefing)

        # Expected ordering: [run-wait-high, run-fail-low] (priority group, sorted by last_event_id desc)
        # followed by [run-quiet-high, run-quiet-low, run-completed] (sorted by last_event_id desc).
        ordered_ids = [r["run_id"] for r in briefing["runs"]]
        self.assertEqual(ordered_ids[:2], ["run-wait-high", "run-fail-low"])
        self.assertEqual(ordered_ids[2:], ["run-quiet-high", "run-quiet-low", "run-completed"])

        by_id = {r["run_id"]: r for r in briefing["runs"]}
        self.assertIs(by_id["run-wait-high"]["has_waiting"], True)
        self.assertIs(by_id["run-wait-high"]["has_failure"], False)
        self.assertEqual(by_id["run-wait-high"]["target"], {"stage": "signoff"})
        self.assertEqual(
            by_id["run-wait-high"]["waiting"],
            [item for item in inbox_items if item["run_id"] == "run-wait-high"],
        )

        self.assertIs(by_id["run-fail-low"]["has_failure"], True)
        self.assertIs(by_id["run-fail-low"]["has_waiting"], False)
        self.assertEqual(by_id["run-fail-low"]["target"], {"stage": "build"})
        self.assertEqual(by_id["run-fail-low"]["waiting"], [])

        self.assertIs(by_id["run-completed"]["has_failure"], False)
        self.assertIs(by_id["run-completed"]["has_waiting"], False)
        self.assertEqual(by_id["run-completed"]["target"], {"stage": "signoff"})

        self.assertIs(by_id["run-quiet-high"]["has_failure"], False)
        self.assertEqual(by_id["run-quiet-high"]["target"], {"stage": "build"})
        self.assertIs(briefing["has_attention"], True)

        # Verify has_attention is False when runs only have non-notable events and no waiting items.
        quiet_store, quiet_repo = _create_isolated_store(self)
        _create_run_with_plan(quiet_store, quiet_repo, "run-only-quiet")
        quiet_store.update_run_status("run-only-quiet", RunStatus.RUNNING)
        quiet_cursor = _max_event_id(quiet_store)
        quiet_store.log_event("run-only-quiet", "task_passed", milestone_id="M1", task_id="T1", message="p")
        quiet_store.log_event("run-only-quiet", "milestone_passed", milestone_id="M1", message="m")
        quiet_store.log_event("run-only-quiet", "unknown_kind", message="o")
        quiet_res = _derive_briefing(quiet_store, {"event_id": quiet_cursor, "at": 100.0})
        self.assertEqual(len(quiet_res["runs"]), 1)
        self.assertEqual(quiet_res["runs"][0]["notable_total"], 0)
        self.assertIs(quiet_res["runs"][0]["has_waiting"], False)
        self.assertIs(quiet_res["has_attention"], False)

        # Verify has_attention is True when notable_total == 0 but has_waiting == True.
        wait_store, wait_repo = _create_isolated_store(self)
        _create_run_with_plan(wait_store, wait_repo, "run-wait-no-notable")
        wait_store.update_run_status("run-wait-no-notable", RunStatus.WAITING_HUMAN, human_prompt="Confirm?")
        wait_cursor = _max_event_id(wait_store)
        wait_store.log_event(
            "run-wait-no-notable",
            "human_attention_required",
            message="Confirm?",
            payload={"category": "waiting_human"},
        )
        wait_res = _derive_briefing(wait_store, {"event_id": wait_cursor, "at": 100.0})
        self.assertEqual(wait_res["runs"][0]["notable_total"], 0)
        self.assertIs(wait_res["runs"][0]["has_waiting"], True)
        self.assertIs(wait_res["has_attention"], True)

        # Verify has_failure is True for FAILED run status even if post-cursor event is `other`,
        # and False when only task_escalated / run_paused occurred on PAUSED run.
        status_store, status_repo = _create_isolated_store(self)
        _create_run_with_plan(status_store, status_repo, "run-status-failed")
        status_store.update_run_status("run-status-failed", RunStatus.FAILED, summary="Failed earlier")
        _create_run_with_plan(status_store, status_repo, "run-paused-escalated")
        status_store.update_run_status("run-paused-escalated", RunStatus.PAUSED, summary="Paused")
        scursor = _max_event_id(status_store)
        status_store.log_event("run-status-failed", "custom_info", message="after fail")
        status_store.log_event("run-paused-escalated", "task_escalated", milestone_id="M1", task_id="T1", message="esc")
        status_store.log_event("run-paused-escalated", "run_paused", message="paused")
        sres = _derive_briefing(status_store, {"event_id": scursor, "at": 100.0})
        sby_id = {r["run_id"]: r for r in sres["runs"]}
        self.assertIs(sby_id["run-status-failed"]["has_failure"], True)
        self.assertIs(sby_id["run-paused-escalated"]["has_failure"], False)


class TestBriefingHttpApi(unittest.TestCase):
    """HTTP integration tests for GET /api/briefing and POST /api/briefing/seen."""

    def _start_server(self) -> tuple[str, Path, Path, StateStore]:
        self.enterContext(patch.dict(os.environ, {"VIBEBATON_DEV_ORIGINS": DEV_ORIGIN}))
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo = Path(temp_dir.name).resolve()
        config_path = repo / ".baton" / "baton.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(EXAMPLE_CONFIG, config_path)
        (repo / ".baton" / "00_RFC.md").write_text("# Briefing API Test RFC\n", encoding="utf-8")

        credentials_dir = tempfile.TemporaryDirectory()
        self.addCleanup(credentials_dir.cleanup)
        credentials_path = Path(credentials_dir.name).resolve() / "credentials.json"

        server: ThreadingHTTPServer = create_server(
            repo,
            port=0,
            credentials_path=credentials_path,
        )
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, timeout=5)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}", repo, credentials_path, server.store

    def _get(self, base: str, path: str) -> tuple[int, dict[str, Any]]:
        request = Request(f"{base}{path}", method="GET")
        try:
            response = urlopen(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw)

    def _post_json(
        self,
        base: str,
        path: str,
        payload: Any,
        *,
        content_type: str = "application/json",
    ) -> tuple[int, dict[str, Any]]:
        data = json.dumps(payload).encode("utf-8") if not isinstance(payload, (bytes, bytearray)) else bytes(payload)
        request = Request(
            f"{base}{path}",
            data=data,
            headers={"Content-Type": content_type, "Origin": DEV_ORIGIN},
            method="POST",
        )
        try:
            response = urlopen(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw)

    def _post_empty_no_content_type(self, base: str, path: str) -> tuple[int, dict[str, Any]]:
        parts = urlsplit(base)
        conn = http.client.HTTPConnection(parts.hostname or "127.0.0.1", parts.port or 80, timeout=30)
        try:
            # Mimics navigator.sendBeacon(url) with empty body and no Content-Type header.
            conn.request("POST", path, body=b"", headers={"Origin": DEV_ORIGIN, "Content-Length": "0"})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_get_briefing_missing_and_corrupt_cursor_files_return_empty_200(self) -> None:
        base, repo, credentials_path, store = self._start_server()
        cursor_path = credentials_path.parent / "briefing_cursors.json"
        _create_run_with_plan(store, repo, "run-corrupt")
        store.log_event("run-corrupt", "task_failed", milestone_id="M1", task_id="T1", message="fail")

        events_before = _snapshot_event_count(store)
        updated_before = _snapshot_run_updated_at(store)

        # 1. Missing cursor file.
        self.assertFalse(cursor_path.exists())
        status, body = self._get(base, "/api/briefing")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"window": 20, "cursor": None, "has_attention": False, "runs": []})
        self.assertFalse(cursor_path.exists())

        # 2. Empty, corrupt JSON, top-level list, and malformed entry cases.
        malformed_contents = [
            "",
            "{not valid json",
            "[]",
            json.dumps({str(repo): "not-an-object"}),
            json.dumps({str(repo): {"event_id": "bad", "at": 100.0}}),
            json.dumps({str(repo): {"event_id": True, "at": 100.0}}),
            json.dumps({str(repo): {"event_id": 1, "at": "bad"}}),
            json.dumps({str(repo): {"event_id": 1}}),
        ]
        for raw_text in malformed_contents:
            with self.subTest(raw_text=raw_text):
                cursor_path.write_text(raw_text, encoding="utf-8")
                status, body = self._get(base, "/api/briefing")
                self.assertEqual(status, 200)
                self.assertEqual(body, {"window": 20, "cursor": None, "has_attention": False, "runs": []})

        self.assertEqual(_snapshot_event_count(store), events_before)
        self.assertEqual(_snapshot_run_updated_at(store), updated_before)

    def test_post_seen_empty_body_and_empty_json_advance_cursor_and_digest_over_250_events(self) -> None:
        base, repo, credentials_path, store = self._start_server()
        cursor_path = credentials_path.parent / "briefing_cursors.json"
        other_ws = str(repo.parent / "other-workspace")
        cursor_path.write_text(
            json.dumps({other_ws: {"event_id": 42, "at": 1234.5, "runs": {"other-run": {"event_id": 40, "at": 1200.0}}}}),
            encoding="utf-8",
        )

        # Empty DB + empty POST with NO Content-Type -> event_id 0.
        t0 = time.time()
        status, body = self._post_empty_no_content_type(base, "/api/briefing/seen")
        t1 = time.time()
        self.assertEqual(status, 200)
        self.assertIsNone(body["run_id"])
        self.assertEqual(body["cursor"]["event_id"], 0)
        self.assertGreaterEqual(body["cursor"]["at"], t0 - 1.0)
        self.assertLessEqual(body["cursor"]["at"], t1 + 1.0)

        # Log run + >250 events after cursor.
        _create_run_with_plan(store, repo, "run-http-big")
        for i in range(255):
            store.log_event("run-http-big", "task_passed", milestone_id="M1", task_id="T1", message=f"ok-{i}")
        store.log_event(
            "run-http-big",
            "role_completed",
            milestone_id="M1",
            task_id="T1",
            message="usage",
            payload={"prompt_tokens": 500, "completion_tokens": 100, "cost_usd": 0.12},
        )
        store.log_event(
            "run-http-big",
            "gate_receipt",
            milestone_id="M1",
            task_id="T1",
            message="gate fail",
            payload={"exit_code": 3},
        )

        status, briefing = self._get(base, "/api/briefing")
        self.assertEqual(status, 200)
        _assert_no_billing_keys(briefing)
        self.assertIs(briefing["has_attention"], True)
        self.assertEqual(len(briefing["runs"]), 1)
        run_digest = briefing["runs"][0]
        self.assertEqual(run_digest["event_count"], 259)  # run_created + plan_registered + 255 + 1 + 1
        self.assertEqual(run_digest["counts"]["tasks_passed"], 255)
        self.assertEqual(run_digest["counts"]["gate_failed"], 1)
        self.assertEqual(run_digest["counts"]["other"], 3)  # run_created + plan_registered + role_completed
        self.assertEqual(run_digest["notable_total"], 1)

        # Mark all as read with {} + application/json.
        newest_id = _max_event_id(store)
        status, seen_body = self._post_json(base, "/api/briefing/seen", {})
        self.assertEqual(status, 200)
        self.assertIsNone(seen_body["run_id"])
        self.assertEqual(seen_body["cursor"]["event_id"], newest_id)

        status, after_briefing = self._get(base, "/api/briefing")
        self.assertEqual(status, 200)
        self.assertEqual(after_briefing["runs"], [])
        self.assertIs(after_briefing["has_attention"], False)
        self.assertEqual(after_briefing["cursor"], seen_body["cursor"])

        # Other workspace entry is preserved on disk.
        disk = json.loads(cursor_path.read_text(encoding="utf-8"))
        self.assertIn(other_ws, disk)
        self.assertEqual(disk[other_ws]["event_id"], 42)

    def test_post_seen_single_run_and_reappearance_on_new_events(self) -> None:
        base, repo, credentials_path, store = self._start_server()
        cursor_path = credentials_path.parent / "briefing_cursors.json"

        _create_run_with_plan(store, repo, "run-1")
        _create_run_with_plan(store, repo, "run-2")
        status, init_seen = self._post_json(base, "/api/briefing/seen", {})
        self.assertEqual(status, 200)
        ws_cursor = init_seen["cursor"]

        store.log_event("run-1", "task_failed", milestone_id="M1", task_id="T1", message="r1 fail")
        store.log_event("run-2", "task_failed", milestone_id="M1", task_id="T1", message="r2 fail")
        newest_before_single = _max_event_id(store)

        status, single_body = self._post_json(base, "/api/briefing/seen", {"run_id": "run-1"})
        self.assertEqual(status, 200)
        self.assertEqual(single_body["run_id"], "run-1")
        self.assertEqual(single_body["cursor"], ws_cursor)

        status, briefing = self._get(base, "/api/briefing")
        self.assertEqual(status, 200)
        self.assertEqual([r["run_id"] for r in briefing["runs"]], ["run-2"])
        self.assertEqual(briefing["cursor"], ws_cursor)

        # New event on run-1 makes it reappear counting only from its per-run cursor.
        store.log_event("run-1", "task_passed", milestone_id="M1", task_id="T1", message="r1 recovered")
        status, briefing2 = self._get(base, "/api/briefing")
        self.assertEqual(status, 200)
        by_id = {r["run_id"]: r for r in briefing2["runs"]}
        self.assertEqual(set(by_id.keys()), {"run-1", "run-2"})
        self.assertEqual(by_id["run-1"]["since"]["event_id"], newest_before_single)
        self.assertEqual(by_id["run-1"]["event_count"], 1)
        self.assertEqual(by_id["run-1"]["counts"]["tasks_passed"], 1)

        # Marking all as read clears per-run overrides for this workspace.
        status, all_body = self._post_json(base, "/api/briefing/seen", {})
        self.assertEqual(status, 200)
        self.assertIsNone(all_body["run_id"])
        disk = json.loads(cursor_path.read_text(encoding="utf-8"))
        self.assertEqual(disk[str(repo)]["runs"], {})

    def test_post_seen_validation_errors_400_404_409(self) -> None:
        base, repo, credentials_path, store = self._start_server()
        cursor_path = credentials_path.parent / "briefing_cursors.json"
        _create_run_with_plan(store, repo, "run-valid")

        # 409 when workspace has no cursor yet (file missing).
        status, _ = self._post_json(base, "/api/briefing/seen", {"run_id": "run-valid"})
        self.assertEqual(status, 409)

        # 409 when file exists only for a different workspace.
        cursor_path.write_text(
            json.dumps({str(repo.parent / "other"): {"event_id": 1, "at": 100.0, "runs": {}}}),
            encoding="utf-8",
        )
        status, _ = self._post_json(base, "/api/briefing/seen", {"run_id": "run-valid"})
        self.assertEqual(status, 409)

        # Create workspace cursor so remaining validation checks run cleanly.
        status, _ = self._post_json(base, "/api/briefing/seen", {})
        self.assertEqual(status, 200)

        url = "/api/briefing/seen"
        workspace = {"path": str(repo), "generation": 1}
        store.log_event("run-valid", "task_passed")
        before = cursor_path.read_bytes()
        for stale in (dict(workspace, path=str(repo.parent)), dict(workspace, generation=2)):
            with self.subTest(stale=stale):
                status, body = self._post_json(base, url, {"expected_workspace": stale})
                self.assertEqual(status, 409, body)
                self.assertEqual(body["code"], "WORKSPACE_CHANGED")
                self.assertEqual(cursor_path.read_bytes(), before)
        for invalid in (str(repo), {"path": str(repo)}, dict(workspace, generation=0), dict(workspace, generation=True)):
            with self.subTest(invalid=invalid):
                status, _ = self._post_json(base, url, {"expected_workspace": invalid})
                self.assertEqual(status, 400)
                self.assertEqual(cursor_path.read_bytes(), before)
        status, body = self._post_json(base, url, {"expected_workspace": workspace})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["cursor"]["event_id"], _max_event_id(store))
        self.assertEqual(json.loads(cursor_path.read_bytes())[str(repo)]["event_id"], _max_event_id(store))

        # 400 for disallowed keys.
        for bad_payload in (
            {"event_id": 5},
            {"at": 123.0},
            {"run_id": "run-valid", "event_id": 5},
            {"run_id": "run-valid", "extra": True},
        ):
            with self.subTest(bad_payload=bad_payload):
                status, _ = self._post_json(base, "/api/briefing/seen", bad_payload)
                self.assertEqual(status, 400)

        # 400 for invalid run_id values.
        for bad_run_id in ("", 123, None, True, [], {}):
            with self.subTest(bad_run_id=bad_run_id):
                status, _ = self._post_json(base, "/api/briefing/seen", {"run_id": bad_run_id})
                self.assertEqual(status, 400)

        # 404 for unknown run_id.
        status, _ = self._post_json(base, "/api/briefing/seen", {"run_id": "run-does-not-exist"})
        self.assertEqual(status, 404)

    def test_post_seen_monotonicity_never_moves_backwards(self) -> None:
        base, repo, credentials_path, store = self._start_server()
        cursor_path = credentials_path.parent / "briefing_cursors.json"
        _create_run_with_plan(store, repo, "run-mono")
        max_id = _max_event_id(store)
        future_at = time.time() + 3600.0
        high_event_id = max_id + 9999

        cursor_path.write_text(
            json.dumps(
                {
                    str(repo): {
                        "event_id": high_event_id,
                        "at": future_at,
                        "runs": {"run-mono": {"event_id": high_event_id + 5, "at": future_at + 10.0}},
                    }
                }
            ),
            encoding="utf-8",
        )

        # Single-run mark-as-read never moves per-run event_id or at backwards.
        status, single_res = self._post_json(base, "/api/briefing/seen", {"run_id": "run-mono"})
        self.assertEqual(status, 200)
        self.assertEqual(single_res["cursor"], {"event_id": high_event_id, "at": future_at})
        disk = json.loads(cursor_path.read_text(encoding="utf-8"))
        self.assertEqual(disk[str(repo)]["runs"]["run-mono"]["event_id"], high_event_id + 5)
        self.assertGreaterEqual(disk[str(repo)]["runs"]["run-mono"]["at"], future_at + 10.0)

        # Workspace mark-as-read never moves workspace event_id, at, or ahead per-run cursor backwards.
        status, ws_res = self._post_json(base, "/api/briefing/seen", {})
        self.assertEqual(status, 200)
        self.assertEqual(ws_res["cursor"]["event_id"], high_event_id)
        self.assertGreaterEqual(ws_res["cursor"]["at"], future_at)
        disk_after_ws = json.loads(cursor_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_after_ws[str(repo)]["runs"]["run-mono"]["event_id"], high_event_id + 5)

        # When event_id advances (DB has higher id) but seeded `at` is in the future, `at` stays >= future_at.
        cursor_path.write_text(
            json.dumps({str(repo): {"event_id": 1, "at": future_at + 500.0, "runs": {}}}),
            encoding="utf-8",
        )
        status, mixed_res = self._post_json(base, "/api/briefing/seen", {})
        self.assertEqual(status, 200)
        self.assertEqual(mixed_res["cursor"]["event_id"], max_id)
        self.assertGreaterEqual(mixed_res["cursor"]["at"], future_at + 500.0)

    def test_cursor_file_location_purity_no_repo_or_db_writes_and_bounded_size(self) -> None:
        base, repo, credentials_path, store = self._start_server()
        cursor_path = credentials_path.parent / "briefing_cursors.json"
        _create_run_with_plan(store, repo, "run-purity")
        store.log_event("run-purity", "task_passed", milestone_id="M1", task_id="T1", message="ok")

        # Seed 55 other workspaces + 55 run cursors in this workspace.
        seeded: dict[str, Any] = {
            str(repo.parent / f"ws-{i:02d}"): {"event_id": i + 1, "at": 1000.0 + i, "runs": {}}
            for i in range(55)
        }
        seeded[str(repo)] = {
            "event_id": 1,
            "at": 1000.0,
            "runs": {f"old-run-{i:02d}": {"event_id": 1, "at": 1000.0 + i} for i in range(55)},
        }
        cursor_path.write_text(json.dumps(seeded), encoding="utf-8")

        non_db_files_before = sorted(
            str(p.relative_to(repo))
            for p in repo.rglob("*")
            if p.is_file() and not p.name.startswith("state.sqlite")
        )
        events_before = _snapshot_event_count(store)
        updated_before = _snapshot_run_updated_at(store)

        # Single-run mark-as-read prunes per-workspace runs to <= 50 while retaining run-purity.
        status, _ = self._post_json(base, "/api/briefing/seen", {"run_id": "run-purity"})
        self.assertEqual(status, 200)
        disk = json.loads(cursor_path.read_text(encoding="utf-8"))
        self.assertLessEqual(len(disk), 50)
        self.assertIn(str(repo), disk)
        self.assertLessEqual(len(disk[str(repo)]["runs"]), 50)
        self.assertIn("run-purity", disk[str(repo)]["runs"])

        # Strict schema purity check on every entry in briefing_cursors.json.
        for ws_key, ws_val in disk.items():
            self.assertIsInstance(ws_key, str)
            self.assertEqual(set(ws_val.keys()), {"event_id", "at", "runs"})
            self.assertIs(type(ws_val["event_id"]), int)
            self.assertIsInstance(ws_val["at"], (int, float))
            self.assertNotIsInstance(ws_val["at"], bool)
            self.assertIsInstance(ws_val["runs"], dict)
            for rid, r_val in ws_val["runs"].items():
                self.assertIsInstance(rid, str)
                self.assertEqual(set(r_val.keys()), {"event_id", "at"})
                self.assertIs(type(r_val["event_id"]), int)
                self.assertIsInstance(r_val["at"], (int, float))
                self.assertNotIsInstance(r_val["at"], bool)

        # Call GET /api/briefing and workspace POST /api/briefing/seen, verify no repo/DB side effects.
        status, _ = self._get(base, "/api/briefing")
        self.assertEqual(status, 200)
        status, _ = self._post_json(base, "/api/briefing/seen", {})
        self.assertEqual(status, 200)

        non_db_files_after = sorted(
            str(p.relative_to(repo))
            for p in repo.rglob("*")
            if p.is_file() and not p.name.startswith("state.sqlite")
        )
        self.assertEqual(non_db_files_before, non_db_files_after)
        self.assertEqual(_snapshot_event_count(store), events_before)
        self.assertEqual(_snapshot_run_updated_at(store), updated_before)

    def test_get_briefing_run_id_rejects_stale_expected_workspace_after_switch(self) -> None:
        base, repo_a, _credentials_path, store_a = self._start_server()
        _create_run_with_plan(store_a, repo_a, "run-1")
        store_a.log_event(
            "run-1",
            "scope_deferred",
            milestone_id="M1",
            task_id="T1",
            payload={
                "deferral_id": "def-a",
                "source_task_id": "T1",
                "target_milestone_id": "M1",
                "summary": "deferral from project A",
                "reason": "scope split A",
                "criterion_refs": ["1"],
            },
        )
        ws_a = {"path": str(repo_a), "generation": 1}

        temp_b = tempfile.TemporaryDirectory()
        self.addCleanup(temp_b.cleanup)
        repo_b = Path(temp_b.name).resolve()
        (repo_b / ".baton").mkdir(parents=True, exist_ok=True)
        shutil.copy2(EXAMPLE_CONFIG, repo_b / ".baton" / "baton.toml")
        (repo_b / ".baton" / "00_RFC.md").write_text("# Project B RFC\n", encoding="utf-8")

        status, ws_b_info = self._post_json(base, "/api/workspace/select", {"path": str(repo_b)})
        self.assertEqual(status, 200, ws_b_info)
        ws_b = {"path": ws_b_info["path"], "generation": ws_b_info["generation"]}

        store_b = StateStore(repo_b / ".baton" / "state.sqlite")
        _create_run_with_plan(store_b, repo_b, "run-1")
        store_b.log_event(
            "run-1",
            "scope_deferred",
            milestone_id="M1",
            task_id="T1",
            payload={
                "deferral_id": "def-b",
                "source_task_id": "T1",
                "target_milestone_id": "M1",
                "summary": "deferral from project B",
                "reason": "scope split B",
                "criterion_refs": ["1"],
            },
        )

        # Stale expected_workspace from project A must be rejected with 409 WORKSPACE_CHANGED.
        stale_query = urlencode({"run_id": "run-1", "expected_workspace": json.dumps(ws_a)})
        status, body = self._get(base, f"/api/briefing?{stale_query}")
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "WORKSPACE_CHANGED")

        # Matching expected_workspace for project B returns project B's deferral.
        fresh_query = urlencode({"run_id": "run-1", "expected_workspace": json.dumps(ws_b)})
        status, body = self._get(base, f"/api/briefing?{fresh_query}")
        self.assertEqual(status, 200, body)
        self.assertEqual([d["deferral_id"] for d in body["scope_deferrals"]], ["def-b"])


if __name__ == "__main__":
    unittest.main()

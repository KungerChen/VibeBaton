"""Regression tests for SQLite composite indexes and query plans in StateStore."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from unittest.mock import patch

from tests import repair_fixtures as fx
from vibebaton import evidence, web_unattended
from vibebaton.approval_policy import ApprovalPolicy
from vibebaton.db import StateStore, _ACTIVE_RUN_STATUSES, _SCHEMA_USER_VERSION
from vibebaton.report import compute_run_telemetry, run_elapsed_sec
from vibebaton.review_repair import NodeKey
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, SchemaValidationError, TaskSpec, TaskStatus
from vibebaton.unattended import SNAPSHOT_EVENT, WIRE
from vibebaton.web_server import _CanvasRequestHandler, _latest_run_snapshot, _run_snapshot


def _explain_details(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> list[str]:
    return [row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()]


class TestDbCompositeIndexes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "state.db"
        self.repo_a = self.root / "repo-a"
        self.repo_b = self.root / "repo-b"
        self.repo_a.mkdir()
        self.repo_b.mkdir()
        (self.repo_a / "RFC.md").write_text("# RFC A\n", encoding="utf-8")
        (self.repo_b / "RFC.md").write_text("# RFC B\n", encoding="utf-8")

    def test_events_run_kind_query_plan(self) -> None:
        StateStore(self.db_path)
        with closing(sqlite3.connect(self.db_path)) as conn:
            for sql, params in (
                ("SELECT * FROM events WHERE run_id = ? AND kind = ? ORDER BY id ASC", ("r1", "run_created")),
                ("SELECT * FROM events WHERE run_id = ? AND kind = ? ORDER BY id DESC LIMIT 1", ("r1", "run_created")),
                ("SELECT * FROM events WHERE run_id = ? AND kind = ? AND id > ? ORDER BY id ASC", ("r1", "run_created", 5)),
            ):
                details = _explain_details(conn, sql, params)
                joined = " | ".join(details)
                self.assertIn("idx_events_run_kind", joined, msg=f"Expected idx_events_run_kind for: {sql} -> {joined}")
                self.assertNotIn("TEMP B-TREE", joined, msg=f"Unexpected TEMP B-TREE for: {sql} -> {joined}")
                self.assertNotIn("SCAN events", joined, msg=f"Unexpected SCAN events for: {sql} -> {joined}")

    def test_runs_repo_created_query_plan_for_scoped_queries(self) -> None:
        StateStore(self.db_path)
        placeholders = ", ".join("?" for _ in _ACTIVE_RUN_STATUSES)
        statuses = tuple(status.value for status in _ACTIVE_RUN_STATUSES)
        repo_a = str(self.repo_a.resolve())
        with closing(sqlite3.connect(self.db_path)) as conn:
            list_details = _explain_details(
                conn,
                "SELECT * FROM runs WHERE repo_path = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (repo_a, 20),
            )
            list_plan = " | ".join(list_details)
            self.assertIn("idx_runs_repo_created", list_plan)
            self.assertNotIn("TEMP B-TREE", list_plan)
            self.assertNotIn("SCAN runs", list_plan)

            active_details = _explain_details(
                conn,
                f"SELECT * FROM runs WHERE repo_path = ? AND archived_at IS NULL AND status IN ({placeholders}) "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (repo_a, *statuses),
            )
            active_plan = " | ".join(active_details)
            self.assertIn("idx_runs_repo_created", active_plan)
            self.assertNotIn("TEMP B-TREE", active_plan)
            self.assertNotIn("SCAN runs", active_plan)

            events_unscoped = " | ".join(
                _explain_details(conn, "SELECT * FROM events WHERE id > ? ORDER BY id ASC", (0,))
            )
            self.assertNotIn("SCAN runs", events_unscoped)
            self.assertNotIn("TEMP B-TREE", events_unscoped)

            events_scoped = " | ".join(
                _explain_details(
                    conn,
                    "SELECT * FROM events WHERE id > ? AND run_id IN (SELECT id FROM runs WHERE repo_path = ?) ORDER BY id ASC",
                    (0, repo_a),
                )
            )
            self.assertIn("idx_runs_repo_created", events_scoped)
            self.assertNotIn("SCAN runs", events_scoped)

    def test_existing_db_receives_indexes_idempotently(self) -> None:
        StateStore(self.db_path)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("DROP INDEX idx_events_run_kind")
            conn.execute("DROP INDEX idx_runs_repo_created")
            existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertNotIn("idx_events_run_kind", existing)
            self.assertNotIn("idx_runs_repo_created", existing)

        StateStore(self.db_path)
        with closing(sqlite3.connect(self.db_path)) as conn:
            created = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertIn("idx_events_run_kind", created)
            self.assertIn("idx_runs_repo_created", created)
            version_after_first_reopen = conn.execute("PRAGMA schema_version").fetchone()[0]

        StateStore(self.db_path)
        with closing(sqlite3.connect(self.db_path)) as conn:
            version_after_second_reopen = conn.execute("PRAGMA schema_version").fetchone()[0]
            self.assertEqual(version_after_second_reopen, version_after_first_reopen)

    def test_list_runs_get_active_run_and_events_after_scoped_and_unscoped(self) -> None:
        unscoped = StateStore(self.db_path)
        scoped_a = StateStore(self.db_path, workspace=self.repo_a)
        scoped_b = StateStore(self.db_path, workspace=self.repo_b)

        repo_a_str = str(self.repo_a.resolve())
        repo_b_str = str(self.repo_b.resolve())
        rfc_a = str((self.repo_a / "RFC.md").resolve())
        rfc_b = str((self.repo_b / "RFC.md").resolve())

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            rows = [
                ("run-a1", repo_a_str, rfc_a, RunStatus.COMPLETED.value, 100.0, 100.0, None),
                ("run-a2", repo_a_str, rfc_a, RunStatus.RUNNING.value, 200.0, 200.0, None),
                ("run-a3", repo_a_str, rfc_a, RunStatus.PAUSED.value, 200.0, 200.0, None),
                ("run-a4", repo_a_str, rfc_a, RunStatus.WAITING_HUMAN.value, 300.0, 300.0, 301.0),
                ("run-b1", repo_b_str, rfc_b, RunStatus.RUNNING.value, 250.0, 250.0, None),
                ("run-b2", repo_b_str, rfc_b, RunStatus.FAILED.value, 400.0, 400.0, None),
            ]
            conn.executemany(
                "INSERT INTO runs (id, repo_path, rfc_path, status, created_at, updated_at, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

        unscoped.log_event("run-a2", "custom_evt", message="from a")
        unscoped.log_event("run-b1", "custom_evt", message="from b")

        # list_runs ordering: created_at DESC, rowid DESC (run-a3 ties with run-a2 at 200.0, higher rowid wins)
        self.assertEqual(
            [r["id"] for r in unscoped.list_runs(limit=10)],
            ["run-b2", "run-a4", "run-b1", "run-a3", "run-a2", "run-a1"],
        )
        self.assertEqual([r["id"] for r in unscoped.list_runs(limit=2)], ["run-b2", "run-a4"])
        self.assertEqual(
            [r["id"] for r in scoped_a.list_runs(limit=10)],
            ["run-a4", "run-a3", "run-a2", "run-a1"],
        )
        self.assertEqual([r["id"] for r in scoped_a.list_runs(limit=2)], ["run-a4", "run-a3"])
        self.assertEqual([r["id"] for r in scoped_b.list_runs(limit=10)], ["run-b2", "run-b1"])

        # get_active_run skips archived and terminal runs, respects created_at DESC, rowid DESC
        self.assertEqual(unscoped.get_active_run()["id"], "run-b1")
        self.assertEqual(scoped_a.get_active_run()["id"], "run-a3")
        self.assertEqual(scoped_b.get_active_run()["id"], "run-b1")

        # get_events_after respects workspace scoping
        self.assertEqual([e["run_id"] for e in unscoped.get_events_after(0)], ["run-a2", "run-b1"])
        self.assertEqual([e["run_id"] for e in scoped_a.get_events_after(0)], ["run-a2"])
        self.assertEqual([e["run_id"] for e in scoped_b.get_events_after(0)], ["run-b1"])

    def test_list_repair_states_matches_get_repair_state_in_single_query(self) -> None:
        store = StateStore(self.db_path)
        run_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-repair-batch")
        nodes = [
            NodeKey(run_id, "task", "M1-T1"),
            NodeKey(run_id, "task", "M1-T2"),
            NodeKey(run_id, "milestone", "M1"),
        ]
        with store._connect() as conn, conn:
            for idx, node in enumerate(nodes, start=1):
                state = fx.awaiting_review(idx, node=node)
                conn.execute(
                    "INSERT INTO review_repair_state(run_id,node_kind,target_id,revision,state_json) "
                    "VALUES (?,?,?,?,?)",
                    (run_id, node.node_kind, node.target_id, state.revision, json.dumps(asdict(state))),
                )

        # Verify single connection and single query on review_repair_state (excluding the contract check's LIMIT 1 probe).
        queries: list[str] = []
        conn_count = 0
        orig_connect = store._connect

        @contextmanager
        def traced_connect():
            nonlocal conn_count
            conn_count += 1
            with orig_connect() as conn:
                conn.set_trace_callback(queries.append)
                try:
                    yield conn
                finally:
                    conn.set_trace_callback(None)

        store._connect = traced_connect  # type: ignore[method-assign]
        try:
            batched = store.list_repair_states(run_id)
        finally:
            store._connect = orig_connect  # type: ignore[method-assign]

        self.assertEqual(conn_count, 1)

        data_queries = [
            q for q in queries
            if "FROM review_repair_state" in q and "LIMIT 1" not in q
        ]
        self.assertEqual(len(data_queries), 1)
        self.assertEqual(set(batched.keys()), {(n.node_kind, n.target_id) for n in nodes})
        for node in nodes:
            self.assertEqual(batched[(node.node_kind, node.target_id)], store.get_repair_state(node))
        self.assertIsNone(batched.get(("task", "M9-T9")))
        self.assertIsNone(store.get_repair_state(NodeKey(run_id, "task", "M9-T9")))

        # Contract violation still raises SchemaValidationError identically.
        with store._connect() as conn, conn:
            conn.execute("UPDATE events SET payload_json='{}' WHERE run_id=? AND kind='run_created'", (run_id,))
        with self.assertRaises(SchemaValidationError):
            store.list_repair_states(run_id)

    def test_get_run_progress_counts_matches_per_run_queries(self) -> None:
        store = StateStore(self.db_path)
        self.assertEqual(store.get_run_progress_counts([]), {})

        r1 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-p1")
        r2 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-p2")
        r3 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-p3")
        store.register_plan(
            r1,
            PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                MilestoneSpec(id="M1", title="M1", tasks=[
                    TaskSpec(id="M1-T1", title="T1"),
                    TaskSpec(id="M1-T2", title="T2"),
                ]),
                MilestoneSpec(id="M2", title="M2", tasks=[
                    TaskSpec(id="M2-T1", title="T3"),
                ]),
            ]),
        )
        store.register_plan(
            r2,
            PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="M1-T1", title="T1")]),
            ]),
        )
        store.update_task(r1, "M1-T1", status=TaskStatus.PASSED)
        store.update_task(r1, "M2-T1", status=TaskStatus.PASSED)
        store.update_task(r2, "M1-T1", status=TaskStatus.PASSED)
        with store._connect() as conn, conn:
            conn.execute("UPDATE milestones SET status = 'PASSED' WHERE run_id = ? AND id = 'M1'", (r1,))
            conn.execute("UPDATE milestones SET status = 'PASSED' WHERE run_id = ? AND id = 'M1'", (r2,))

        counts = store.get_run_progress_counts([r1, r2, r3])
        for rid in (r1, r2, r3):
            ms = store.get_milestones(rid)
            ts = store.get_tasks(rid)
            self.assertEqual(
                counts[rid],
                {
                    "milestones_total": len(ms),
                    "milestones_passed": sum(1 for m in ms if m["status"] == "PASSED"),
                    "tasks_total": len(ts),
                    "tasks_passed": sum(1 for t in ts if t["status"] == "PASSED"),
                },
            )

    def _trace_store(self, store: StateStore) -> tuple[list[int], list[str], object]:
        counts = [0]
        queries: list[str] = []
        orig_connect = store._connect

        @contextmanager
        def traced_connect():
            counts[0] += 1
            with orig_connect() as conn:
                conn.set_trace_callback(queries.append)
                try:
                    yield conn
                finally:
                    conn.set_trace_callback(None)

        store._connect = traced_connect  # type: ignore[method-assign]
        return counts, queries, orig_connect

    def test_stream_probe_single_connection_and_matches_stream_changed(self) -> None:
        store = StateStore(self.db_path, workspace=self.repo_a)
        empty_snap = _latest_run_snapshot(store)
        empty_sig = _CanvasRequestHandler._sse_snapshot_signature(empty_snap)

        counts, queries, orig = self._trace_store(store)
        try:
            self.assertFalse(_CanvasRequestHandler._stream_changed(store, empty_snap, empty_sig))
            self.assertEqual(counts[0], 1)
            self.assertFalse(any("FROM milestones" in q or "FROM tasks" in q or "FROM provider_quotas" in q for q in queries))
        finally:
            store._connect = orig  # type: ignore[method-assign]

        run_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-stream-1")
        store.register_plan(
            run_id,
            PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="M1-T1", title="T1")]),
            ]),
        )
        # Transition from no run -> run exists.
        counts, queries, orig = self._trace_store(store)
        try:
            self.assertTrue(_CanvasRequestHandler._stream_changed(store, empty_snap, empty_sig))
            self.assertEqual(counts[0], 1)
            self.assertFalse(any("FROM events" in q or "FROM milestones" in q for q in queries))
        finally:
            store._connect = orig  # type: ignore[method-assign]

        snap = _latest_run_snapshot(store)
        sig = _CanvasRequestHandler._sse_snapshot_signature(snap)

        # Idle tick opens 1 connection and reports unchanged.
        counts, _, orig = self._trace_store(store)
        try:
            self.assertFalse(_CanvasRequestHandler._stream_changed(store, snap, sig))
            self.assertEqual(counts[0], 1)
        finally:
            store._connect = orig  # type: ignore[method-assign]

        # Task update without new event triggers change in 1 connection.
        store.update_task(run_id, "M1-T1", status=TaskStatus.RUNNING, attempts=1)
        counts, _, orig = self._trace_store(store)
        try:
            self.assertTrue(_CanvasRequestHandler._stream_changed(store, snap, sig))
            self.assertEqual(counts[0], 1)
        finally:
            store._connect = orig  # type: ignore[method-assign]

        snap = _latest_run_snapshot(store)
        sig = _CanvasRequestHandler._sse_snapshot_signature(snap)

        # Milestone status update without new event triggers change.
        with store._connect() as conn, conn:
            conn.execute("UPDATE milestones SET status = 'RUNNING' WHERE run_id = ? AND id = 'M1'", (run_id,))
        self.assertTrue(_CanvasRequestHandler._stream_changed(store, snap, sig))

        snap = _latest_run_snapshot(store)
        sig = _CanvasRequestHandler._sse_snapshot_signature(snap)

        # Quota change and time-based expiration without DB write trigger change.
        store.trigger_provider_cooldown("claude", [60], "429", explicit_wait_sec=60.0)
        self.assertTrue(_CanvasRequestHandler._stream_changed(store, snap, sig))
        snap = _latest_run_snapshot(store)
        sig = _CanvasRequestHandler._sse_snapshot_signature(snap)
        self.assertFalse(_CanvasRequestHandler._stream_changed(store, snap, sig))
        with patch("vibebaton.db.time.time", return_value=snap["quotas"][0]["cooldown_until"] + 5.0):
            self.assertTrue(_CanvasRequestHandler._stream_changed(store, snap, sig))

        # New event short-circuits before reading milestones/tasks/quotas.
        store.log_event(run_id, "custom_tick", message="tick")
        counts, queries, orig = self._trace_store(store)
        try:
            self.assertTrue(_CanvasRequestHandler._stream_changed(store, snap, sig))
            self.assertEqual(counts[0], 1)
            self.assertFalse(any("FROM milestones" in q or "FROM tasks" in q or "FROM provider_quotas" in q for q in queries))
        finally:
            store._connect = orig  # type: ignore[method-assign]

        # Run in another workspace does not disturb scoped probe.
        other_store = StateStore(self.db_path, workspace=self.repo_b)
        other_store.create_run(self.repo_b, self.repo_b / "RFC.md", run_id="run-stream-b")
        snap = _latest_run_snapshot(store)
        sig = _CanvasRequestHandler._sse_snapshot_signature(snap)
        self.assertFalse(_CanvasRequestHandler._stream_changed(store, snap, sig))

    def test_get_decision_states_batched_matches_per_run_in_one_connection(self) -> None:
        store = StateStore(self.db_path, workspace=self.repo_a)
        other = StateStore(self.db_path, workspace=self.repo_b)
        self.assertEqual(store.get_decision_states([]), {})

        p1 = ApprovalPolicy(gates=("final_merge",), preset="default", version=1, scope="run", source="explicit")
        p2 = ApprovalPolicy(gates=("milestone_signoff", "final_merge"), preset="custom", version=2, scope="run", source="explicit")
        r1 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-ds1", approval_policy=p1)
        r2 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-ds2", approval_policy=p2)
        r3 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-ds3")
        rb = other.create_run(self.repo_b, self.repo_b / "RFC.md", run_id="run-ds-other")
        store.update_run_status(r1, RunStatus.RUNNING)
        store.wait_for_plan_signoff(r1, "Approve plan?")
        store.update_run_status(r2, RunStatus.PAUSED)
        store.archive_run(r2, reason="done")

        counts, _, orig = self._trace_store(store)
        try:
            batched = store.get_decision_states([r1, r2, r3, rb, "run-missing", r1])
        finally:
            store._connect = orig  # type: ignore[method-assign]

        self.assertEqual(counts[0], 1)
        self.assertEqual(set(batched.keys()), {r1, r2, r3})
        for rid in (r1, r2, r3, rb, "run-missing"):
            self.assertEqual(batched.get(rid), store.get_decision_state(rid))

    def test_get_last_activity_ts_and_run_elapsed_sec_match_telemetry_without_full_events(self) -> None:
        store = StateStore(self.db_path)
        repo_a = str(self.repo_a.resolve())
        rfc_a = str((self.repo_a / "RFC.md").resolve())

        with store._connect() as conn, conn:
            conn.executemany(
                "INSERT INTO runs (id, repo_path, rfc_path, status, created_at, updated_at, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    ("run-paused-events", repo_a, rfc_a, RunStatus.PAUSED.value, 100.0, 140.0, None),
                    ("run-paused-zero", repo_a, rfc_a, RunStatus.PAUSED.value, 200.0, 235.0, None),
                    ("run-paused-vis-chain", repo_a, rfc_a, RunStatus.PAUSED.value, 300.0, 390.0, None),
                    ("run-paused-vis-legacy", repo_a, rfc_a, RunStatus.PAUSED.value, 400.0, 480.0, 480.0),
                ],
            )
            conn.executemany(
                "INSERT INTO events (run_id, kind, payload_json, created_at) VALUES (?, ?, ?, ?)",
                [
                    ("run-paused-events", "run_created", "{}", 100.0),
                    ("run-paused-events", "task_passed", "{}", 155.0),
                    ("run-paused-events", "run_archived", json.dumps({"previous_updated_at": 140.0}), 180.0),
                    ("run-paused-vis-chain", "run_archived", json.dumps({"previous_updated_at": 325.0}), 360.0),
                    ("run-paused-vis-chain", "run_unarchived", json.dumps({"previous_updated_at": 360.0}), 390.0),
                    ("run-paused-vis-legacy", "run_archived", "{}", 480.0),
                ],
            )

        for rid in ("run-paused-events", "run-paused-zero", "run-paused-vis-chain", "run-paused-vis-legacy"):
            run = store.get_run(rid)
            assert run is not None
            telemetry = compute_run_telemetry(store, rid, run=run)
            with patch.object(store, "get_events", side_effect=AssertionError("get_events should not be called")):
                elapsed = run_elapsed_sec(store, run)
            self.assertEqual(elapsed, telemetry["elapsed_sec"], msg=f"Mismatch for {rid}")

    def test_get_events_by_kinds_uses_index_and_preserves_order(self) -> None:
        store = StateStore(self.db_path)
        run_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-kinds")
        store.log_event(run_id, "gate_started", payload={"log_key": "k1"})
        store.log_event(run_id, "role_invoked", actor="worker:m1", payload={"call_id": "c1"})
        store.log_event(run_id, "other_event", message="skip")
        store.log_event(run_id, "role_completed", actor="worker:m1", payload={"call_id": "c1", "status": "ok"})

        self.assertEqual(store.get_events_by_kinds(run_id, ()), [])
        got = store.get_events_by_kinds(run_id, ("role_invoked", "role_completed"))
        self.assertEqual([e["kind"] for e in got], ["role_invoked", "role_completed"])
        self.assertLess(got[0]["id"], got[1]["id"])

        with closing(sqlite3.connect(self.db_path)) as conn:
            plan_single = " | ".join(
                _explain_details(
                    conn,
                    "SELECT * FROM events WHERE run_id = ? AND kind = ? ORDER BY id ASC",
                    (run_id, "gate_started"),
                )
            )
            plan_multi = " | ".join(
                _explain_details(
                    conn,
                    "SELECT * FROM events WHERE run_id = ? AND kind = ? "
                    "UNION ALL SELECT * FROM events WHERE run_id = ? AND kind = ? ORDER BY id ASC",
                    (run_id, "role_invoked", run_id, "role_completed"),
                )
            )
            self.assertIn("idx_events_run_kind", plan_single)
            self.assertNotIn("SCAN events", plan_single)
            self.assertIn("idx_events_run_kind", plan_multi)
            self.assertNotIn("SCAN events", plan_multi)

    def test_get_last_activity_timestamps_batched_matches_single_in_one_connection(self) -> None:
        store = StateStore(self.db_path)
        repo_a = str(self.repo_a.resolve())
        rfc_a = str((self.repo_a / "RFC.md").resolve())

        counts, _, orig = self._trace_store(store)
        try:
            self.assertEqual(store.get_last_activity_timestamps([]), {})
            self.assertEqual(counts[0], 0)
        finally:
            store._connect = orig  # type: ignore[method-assign]

        with store._connect() as conn, conn:
            conn.executemany(
                "INSERT INTO runs (id, repo_path, rfc_path, status, created_at, updated_at, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    ("run-b-events", repo_a, rfc_a, RunStatus.PAUSED.value, 100.0, 140.0, None),
                    ("run-b-zero", repo_a, rfc_a, RunStatus.PAUSED.value, 200.0, 235.0, None),
                    ("run-b-vis-chain", repo_a, rfc_a, RunStatus.PAUSED.value, 300.0, 390.0, None),
                    ("run-b-vis-legacy", repo_a, rfc_a, RunStatus.PAUSED.value, 400.0, 480.0, 480.0),
                    ("run-b-mid-vis", repo_a, rfc_a, RunStatus.PAUSED.value, 500.0, 560.0, None),
                ],
            )
            conn.executemany(
                "INSERT INTO events (run_id, kind, payload_json, created_at) VALUES (?, ?, ?, ?)",
                [
                    ("run-b-events", "run_created", "{}", 100.0),
                    ("run-b-events", "task_passed", "{}", 155.0),
                    ("run-b-events", "run_archived", json.dumps({"previous_updated_at": 140.0}), 180.0),
                    ("run-b-vis-chain", "run_archived", json.dumps({"previous_updated_at": 325.0}), 360.0),
                    ("run-b-vis-chain", "run_unarchived", json.dumps({"previous_updated_at": 360.0}), 390.0),
                    ("run-b-vis-legacy", "run_archived", "{}", 480.0),
                    # Non-trailing archive whose created_at equals a later previous_updated_at must NOT be unwound.
                    ("run-b-mid-vis", "run_archived", json.dumps({"previous_updated_at": 510.0}), 530.0),
                    ("run-b-mid-vis", "task_passed", "{}", 520.0),
                    ("run-b-mid-vis", "run_unarchived", json.dumps({"previous_updated_at": 530.0}), 560.0),
                ],
            )

        rids = ("run-b-events", "run-b-zero", "run-b-vis-chain", "run-b-vis-legacy", "run-b-mid-vis")
        runs = [r for rid in rids if (r := store.get_run(rid)) is not None]
        counts, _, orig = self._trace_store(store)
        try:
            batched = store.get_last_activity_timestamps([*runs, runs[0]])
        finally:
            store._connect = orig  # type: ignore[method-assign]

        self.assertEqual(counts[0], 1)
        self.assertEqual(set(batched.keys()), set(rids))
        for run in runs:
            rid = run["id"]
            single = store.get_last_activity_ts(run)
            self.assertEqual(batched[rid], single, msg=f"Mismatch for {rid}")
            self.assertEqual(
                run_elapsed_sec(store, run, last_activity_ts=batched[rid]),
                run_elapsed_sec(store, run),
            )

        with closing(sqlite3.connect(self.db_path)) as conn:
            plan = " | ".join(
                _explain_details(
                    conn,
                    "SELECT run_id, id, created_at, payload_json FROM events "
                    "WHERE run_id IN (?, ?) AND kind IN ('run_archived', 'run_unarchived') "
                    "ORDER BY run_id, id DESC",
                    ("run-b-events", "run-b-vis-chain"),
                )
            )
            self.assertIn("idx_events_run_kind", plan)
            self.assertNotIn("SCAN events", plan)

        # _get_runs uses batched activity timestamps without per-run get_last_activity_ts or get_events.
        captured: list[tuple[int, dict[str, object]]] = []
        handler = _CanvasRequestHandler.__new__(_CanvasRequestHandler)
        handler._send_json = lambda code, body: captured.append((code, body))  # type: ignore[method-assign]
        ws = SimpleNamespace(store=store, repo=self.repo_a, loader=None)
        with (
            patch.object(store, "get_last_activity_ts", side_effect=AssertionError("should batch")),
            patch.object(store, "get_events", side_effect=AssertionError("get_events should not be called")),
        ):
            handler._get_runs(ws)  # type: ignore[arg-type]
        self.assertEqual(captured[0][0], 200)
        by_id = {item["id"]: item["elapsed_sec"] for item in captured[0][1]["runs"]}  # type: ignore[index]
        for run in runs:
            self.assertEqual(by_id[run["id"]], run_elapsed_sec(store, run))

    def test_get_run_snapshot_data_single_connection_matches_individual_calls(self) -> None:
        store = StateStore(self.db_path, workspace=self.repo_a)
        other = StateStore(self.db_path, workspace=self.repo_b)

        policy = ApprovalPolicy(gates=("milestone_signoff", "final_merge"), preset="custom", version=2, scope="run", source="explicit")
        run_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-snap-1", approval_policy=policy)
        other_id = other.create_run(self.repo_b, self.repo_b / "RFC.md", run_id="run-snap-other")
        store.register_plan(
            run_id,
            PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                MilestoneSpec(id="M1", title="M1", tasks=[
                    TaskSpec(id="M1-T1", title="T1"),
                    TaskSpec(id="M1-T2", title="T2"),
                ]),
            ]),
        )
        store.update_run_status(run_id, RunStatus.RUNNING)
        store.wait_for_plan_signoff(run_id, "Approve plan?")
        store.trigger_provider_cooldown("claude", [60], "429", explicit_wait_sec=60.0)

        fixed_now = 1_700_000_000.0
        with patch("vibebaton.db.time.time", return_value=fixed_now):
            counts, _, orig = self._trace_store(store)
            try:
                snap_data = store.get_run_snapshot_data(run_id)
                missing_data = store.get_run_snapshot_data("run-does-not-exist")
                other_data = store.get_run_snapshot_data(other_id)
            finally:
                store._connect = orig  # type: ignore[method-assign]

            self.assertEqual(counts[0], 3)
            self.assertIsNotNone(snap_data)
            self.assertIsNone(missing_data)
            self.assertIsNone(other_data)
            assert snap_data is not None

            self.assertEqual(snap_data["run"], store.get_run(run_id))
            self.assertEqual(snap_data["events"], store.get_events(run_id, limit=-1))
            self.assertEqual(snap_data["milestones"], store.get_milestones(run_id))
            self.assertEqual(snap_data["tasks"], store.get_tasks(run_id))
            self.assertEqual(snap_data["decision_state"], store.get_decision_state(run_id))
            self.assertEqual(snap_data["quotas"], store.get_all_quotas())

        # _run_snapshot uses 1 connection for a plain run without open decisions.
        plain_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-snap-plain")
        counts, _, orig = self._trace_store(store)
        try:
            plain_snap = _run_snapshot(store, plain_id)
        finally:
            store._connect = orig  # type: ignore[method-assign]
        self.assertEqual(counts[0], 1)
        self.assertEqual(plain_snap["run"]["id"], plain_id)  # type: ignore[index]

        snap = _run_snapshot(store, run_id)
        self.assertEqual(snap["run"]["id"], run_id)  # type: ignore[index]
        self.assertEqual(len(snap["open_decisions"]), 1)

    def test_narrow_routes_and_unattended_checklist_avoid_full_get_events(self) -> None:
        store = StateStore(self.db_path, workspace=self.repo_a)
        parent_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-narrow-parent")
        child_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-narrow-child")
        store.set_run_lineage(child_id, parent_run_id=parent_id, base_ref="main", start_sha="aaa111")
        store.set_run_result_sha(child_id, "bbb222")

        # Populate parent with unattended checklist-relevant events + unrelated noise.
        store.log_event(parent_id, "custom_noise", message="noise")
        scope_evt = store.log_event(
            parent_id, "task_scope_extended", task_id="M1-T1", milestone_id="M1",
            payload={"task_id": "M1-T1", "added_paths": ["src/extra.py"]},
        )
        store.log_event(
            parent_id, "failure_retried", task_id="M1-T1", milestone_id="M1",
            payload={"source": "auto_apply", "task_ids": ["M1-T1"], "milestone_ids": [],
                     "reason": "scope fix", "applied": {"scope_extension_event_id": scope_evt}},
        )
        store.log_event(
            parent_id, "role_invoked", actor="worker:m1", task_id="M1-T1", milestone_id="M1",
            payload={"call_id": "pc1", "provider": "codex_sub", "model": "m1", "node_kind": "task", "target_id": "M1-T1"},
        )
        store.log_event(
            parent_id, "role_completed", actor="worker:m1", task_id="M1-T1", milestone_id="M1",
            payload={"call_id": "pc1", "provider": "codex_sub", "model": "m1", "status": "ok",
                     "node_kind": "task", "target_id": "M1-T1", "cost_usd": 0.25},
        )
        store.log_event(
            parent_id, "auto_retry_audit", task_id="M1-T1", milestone_id="M1",
            payload={"added_paths": ["src/extra2.py"], "plan_commands_changed": False, "after_sha": "abc", "changes": []},
        )
        store.log_event(
            parent_id, "auto_approved", milestone_id="M1",
            payload={"decision_kind": "milestone_amendment", "reason": "auto"},
        )
        store.log_event(
            parent_id, "unattended_abnormal", payload={"abnormal": True, "outlier": {"before": {}, "after": {}}},
        )

        # Populate child with relay/artifact calls, panel trace events + files, and unattended snapshot marker.
        store.log_event(child_id, "custom_noise", message="ignore")
        store.log_event(
            child_id, "role_invoked", actor="worker:gpt-5", task_id="M1-T1", milestone_id="M1",
            payload={"call_id": "c1", "artifact_key": "art-1"},
        )
        store.log_event(
            child_id, "role_completed", actor="worker:gpt-5", task_id="M1-T1", milestone_id="M1",
            payload={"call_id": "c1", "status": "ok", "duration_sec": 3.5},
        )
        store.log_event(child_id, "panel_started", payload={"members": ["m1"]})
        store.log_event(child_id, "panel_member_completed", payload={"member_id": "m1", "ok": True})
        store.log_event(child_id, "panel_synthesized", payload={})
        with store._connect() as conn, conn:
            conn.execute(
                "INSERT INTO events (run_id, kind, payload_json, created_at) VALUES (?, ?, ?, ?)",
                (child_id, SNAPSHOT_EVENT, "{}", 100.0),
            )

        run_dir = self.repo_a / ".baton" / "runs" / child_id
        (run_dir / "prompts").mkdir(parents=True, exist_ok=True)
        (run_dir / "out").mkdir(parents=True, exist_ok=True)
        (run_dir / "panel").mkdir(parents=True, exist_ok=True)
        (run_dir / "prompts" / "art-1.md").write_text("prompt text", encoding="utf-8")
        (run_dir / "out" / "art-1.json").write_text('{"ok": true}', encoding="utf-8")
        (run_dir / "panel" / "trace.json").write_text(
            json.dumps({"version": 1, "members": [{"member_id": "m1", "ok": True}],
                        "decisions": [], "decisions_status": "valid"}),
            encoding="utf-8",
        )
        (run_dir / "panel" / "m1.md").write_text("member report", encoding="utf-8")

        child_run = store.get_run(child_id)
        assert child_run is not None
        full_child_events = store.get_events(child_id, limit=-1)
        expected_relay = evidence.derive_relay_timeline(full_child_events, run_id=child_id)
        expected_artifact = {"run_id": child_id, **(evidence.read_artifact(run_dir, full_child_events, "art-1") or {})}
        expected_panel = {"run_id": child_id, **evidence.read_panel_trace(run_dir, full_child_events)}
        telemetry_stub = {
            "limit_state": {
                "limits": {f"max_{m}": 10 for m in WIRE.values()},
                "warning": {f"max_{m}": 8 for m in WIRE.values()},
                "usage": {},
            }
        }

        # Compute expected checklist with full ancestor events via get_events.
        with patch.object(store, "get_events_by_kinds", side_effect=lambda rid, _kinds: store.get_events(rid, limit=-1)):
            expected_checklist = web_unattended.checklist(store, child_run, full_child_events, [], telemetry_stub)

        # Now forbid get_events and verify all 4 paths return identical payloads.
        captured: list[tuple[int, dict[str, object]]] = []
        handler = _CanvasRequestHandler.__new__(_CanvasRequestHandler)
        handler._send_json = lambda code, body: captured.append((code, body))  # type: ignore[method-assign]
        ws = SimpleNamespace(store=store, repo=self.repo_a, loader=None)

        with patch.object(store, "get_events", side_effect=AssertionError("get_events should not be called")):
            handler._get_run_relay_timeline(ws, child_id)  # type: ignore[arg-type]
            handler._get_run_artifact(ws, child_id, "art-1")  # type: ignore[arg-type]
            handler._get_run_panel_trace(ws, child_id)  # type: ignore[arg-type]
            actual_checklist = web_unattended.checklist(store, child_run, full_child_events, [], telemetry_stub)

        self.assertEqual(captured[0], (200, expected_relay))
        self.assertEqual(captured[1], (200, expected_artifact))
        self.assertEqual(captured[2], (200, expected_panel))
        self.assertEqual(actual_checklist, expected_checklist)
        self.assertEqual(len(actual_checklist["unattended"]["actions"]), 2)
        self.assertIn("outlier", actual_checklist["unattended"])

    def test_connect_closes_connection_when_initial_pragma_raises(self) -> None:
        store = StateStore(self.db_path)

        class _FailingPragmaConn:
            def __init__(self) -> None:
                self.row_factory: object = None
                self.rolled_back = False
                self.closed = False

            def execute(self, sql: str) -> None:
                if "PRAGMA" in sql:
                    raise sqlite3.OperationalError("database is locked")

            def rollback(self) -> None:
                self.rolled_back = True

            def close(self) -> None:
                self.closed = True

        fake = _FailingPragmaConn()
        with patch("vibebaton.db.sqlite3.connect", return_value=fake):
            with self.assertRaises(sqlite3.OperationalError):
                with store._connect():
                    pass

        self.assertTrue(fake.rolled_back)
        self.assertTrue(fake.closed)

    def test_connect_sets_synchronous_normal(self) -> None:
        store = StateStore(self.db_path)
        with store._connect() as conn:
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 1)

    def test_init_schema_user_version_fast_path_and_legacy_migration(self) -> None:
        store = StateStore(self.db_path)
        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], _SCHEMA_USER_VERSION)

        # Reopening an already-initialized DB hits the fast path without executescript.
        real_connect = sqlite3.connect

        class _NoExecutescriptConn:
            def __init__(self, inner: sqlite3.Connection) -> None:
                self._inner = inner

            def __getattr__(self, name: str) -> object:
                return getattr(self._inner, name)

            def __setattr__(self, name: str, value: object) -> None:
                if name == "_inner":
                    super().__setattr__(name, value)
                else:
                    setattr(self._inner, name, value)

            def executescript(self, _sql: str) -> None:
                raise AssertionError("executescript should be skipped on user_version fast path")

        with patch("vibebaton.db.sqlite3.connect", side_effect=lambda *a, **kw: _NoExecutescriptConn(real_connect(*a, **kw))):
            StateStore(self.db_path)

        # Legacy DB with user_version = 0 runs full schema creation & migrations and stamps user_version.
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("PRAGMA user_version = 0")
            conn.execute("DROP INDEX idx_runs_launch_request_id")

        executescript_calls = 0

        class _CountingConn(_NoExecutescriptConn):
            def executescript(self, sql: str) -> None:
                nonlocal executescript_calls
                executescript_calls += 1
                self._inner.executescript(sql)

        with patch("vibebaton.db.sqlite3.connect", side_effect=lambda *a, **kw: _CountingConn(real_connect(*a, **kw))):
            StateStore(self.db_path)

        self.assertEqual(executescript_calls, 1)
        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], _SCHEMA_USER_VERSION)
            indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertIn("idx_runs_launch_request_id", indexes)
            self.assertIn("idx_milestones_running", indexes)
            self.assertIn("idx_events_run_activity", indexes)
            self.assertIn("idx_runs_parent", indexes)

    def test_init_schema_fast_path_skips_write_lock_for_merge_intent_and_foreign_receipt(self) -> None:
        store = StateStore(self.db_path)
        run_a = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-reconcile-a")
        run_b = store.create_run(self.repo_b, self.repo_b / "RFC.md", run_id="run-reconcile-b")
        store.register_plan(
            run_a,
            PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="M1-T1", title="T1")]),
            ]),
        )

        # Verify needs_reconcile milestone query uses idx_milestones_running and does not SCAN runs.
        with closing(sqlite3.connect(self.db_path)) as conn:
            plan = " | ".join(_explain_details(
                conn,
                "SELECT 1 FROM milestones m WHERE m.status='RUNNING' "
                "AND EXISTS (SELECT 1 FROM runs r WHERE r.id = m.run_id AND r.status='FAILED') "
                "AND NOT EXISTS ("
                "SELECT 1 FROM review_repair_state s WHERE s.run_id = m.run_id "
                "AND s.node_kind='milestone' AND s.target_id = m.id "
                "AND json_extract(s.state_json, '$.merge_intent') IS NOT NULL"
                ") LIMIT 1",
                (),
            ))
            self.assertIn("idx_milestones_running", plan)
            self.assertNotIn("SCAN runs", plan)
            self.assertNotIn("SCAN review_repair_state", plan)

        # Put run_a into FAILED with a RUNNING milestone that has a recorded merge_intent.
        m_node = NodeKey(run_a, "milestone", "M1")
        state_with_intent = fx.awaiting_review(1, node=m_node)
        state_payload = asdict(state_with_intent)
        state_payload["merge_intent"] = {"path": "milestone", "source_sha": "abc123"}
        with store._connect() as conn, conn:
            conn.execute("UPDATE runs SET status = 'FAILED' WHERE id = ?", (run_a,))
            conn.execute("UPDATE milestones SET status = 'RUNNING' WHERE run_id = ? AND id = 'M1'", (run_a,))
            conn.execute(
                "INSERT INTO review_repair_state(run_id, node_kind, target_id, revision, state_json) "
                "VALUES (?, 'milestone', 'M1', ?, ?)",
                (run_a, state_with_intent.revision, json.dumps(state_payload)),
            )

        # Also add a phase_receipt belonging to repo_b.
        with store._connect() as conn, conn:
            conn.execute(
                "INSERT INTO phase_receipts(run_id, call_id, fields_json) VALUES (?, ?, ?)",
                (run_b, "call-b1", json.dumps({"message": "done", "actor": "worker", "payload": {"call_id": "call-b1"}})),
            )

        real_connect = sqlite3.connect

        def open_and_trace(workspace: Path | None) -> list[str]:
            traced: list[str] = []

            def factory(*args: object, **kwargs: object) -> sqlite3.Connection:
                conn = real_connect(*args, **kwargs)
                conn.set_trace_callback(traced.append)
                return conn

            with patch("vibebaton.db.sqlite3.connect", side_effect=factory):
                StateStore(self.db_path, workspace=workspace)
            return traced

        # Opening for repo_a must NOT take BEGIN IMMEDIATE:
        # - run_a's RUNNING milestone has merge_intent so it is excluded
        # - phase_receipts row belongs to repo_b, not repo_a
        queries_a = open_and_trace(self.repo_a)
        self.assertFalse(any("BEGIN IMMEDIATE" in q.upper() for q in queries_a), msg=f"Unexpected write lock: {queries_a}")
        with store._connect() as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM milestones WHERE run_id=? AND id='M1'", (run_a,)).fetchone()[0],
                "RUNNING",
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM phase_receipts WHERE run_id=?", (run_b,)).fetchone()[0],
                1,
            )

        # Opening for repo_b DOES take BEGIN IMMEDIATE and publishes repo_b's receipt.
        queries_b = open_and_trace(self.repo_b)
        self.assertTrue(any("BEGIN IMMEDIATE" in q.upper() for q in queries_b))
        with store._connect() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM phase_receipts WHERE run_id=?", (run_b,)).fetchone()[0],
                0,
            )

    def test_last_activity_queries_use_covering_partial_index(self) -> None:
        store = StateStore(self.db_path)
        r1 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-act-1")
        r2 = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-act-2")
        store.log_event(r1, "task_started", message="start")
        store.log_event(r2, "task_started", message="start")

        with closing(sqlite3.connect(self.db_path)) as conn:
            single_plan = " | ".join(_explain_details(
                conn,
                "SELECT MAX(created_at) FROM events "
                "WHERE run_id = ? AND kind NOT IN ('run_archived', 'run_unarchived')",
                (r1,),
            ))
            self.assertIn("idx_events_run_activity", single_plan)
            self.assertNotIn("SCAN events", single_plan)

            batch_plan = " | ".join(_explain_details(
                conn,
                "SELECT run_id, MAX(created_at) AS max_ts, MAX(id) AS max_id FROM events "
                "WHERE run_id IN (?, ?) AND kind NOT IN ('run_archived', 'run_unarchived') "
                "GROUP BY run_id",
                (r1, r2),
            ))
            self.assertIn("idx_events_run_activity", batch_plan)
            self.assertNotIn("SCAN events", batch_plan)

        run1 = store.get_run(r1)
        run2 = store.get_run(r2)
        assert run1 is not None and run2 is not None
        ts_single = store.get_last_activity_ts(run1)
        ts_batch = store.get_last_activity_timestamps([run1, run2])
        self.assertEqual(ts_batch[r1], ts_single)
        self.assertGreaterEqual(ts_batch[r2], float(run2["created_at"]))

    def test_multi_kind_events_helper_uses_union_all_and_preserves_order_and_limit(self) -> None:
        store = StateStore(self.db_path)
        run_id = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-union-1")
        store.log_event(run_id, "milestone_passed", milestone_id="M1", payload={"seq": 1})
        store.log_event(run_id, "milestone_signoff_recorded", milestone_id="M1", payload={"seq": 2})
        store.log_event(run_id, "human_decision", payload={"decision": "approve"})
        store.log_event(run_id, "daemon_spawned", message="pid=1")

        # Verify EXPLAIN QUERY PLAN for UNION ALL DESC LIMIT 1 uses idx_events_run_kind without TEMP B-TREE.
        with closing(sqlite3.connect(self.db_path)) as conn:
            plan = " | ".join(_explain_details(
                conn,
                "SELECT id, kind, payload_json FROM events WHERE run_id = ? AND kind = ? "
                "UNION ALL "
                "SELECT id, kind, payload_json FROM events WHERE run_id = ? AND kind = ? "
                "ORDER BY id DESC LIMIT 1",
                (run_id, "human_decision", run_id, "daemon_spawned"),
            ))
            self.assertIn("idx_events_run_kind", plan)
            self.assertNotIn("TEMP B-TREE", plan)
            self.assertNotIn("SCAN events", plan)

        # Trace milestone_checkpoint and latest_launch_event_id to confirm UNION ALL is used and shape is exact.
        _, queries, orig = self._trace_store(store)
        try:
            cp = store.milestone_checkpoint(run_id, "M1")
            launch_id = store.latest_launch_event_id(run_id)
        finally:
            store._connect = orig  # type: ignore[method-assign]

        self.assertIsNotNone(cp)
        assert cp is not None
        self.assertEqual(set(cp.keys()), {"kind", "payload_json"})
        self.assertEqual(cp["kind"], "milestone_signoff_recorded")
        self.assertIsNotNone(launch_id)
        event_queries = [q for q in queries if "FROM events" in q]
        self.assertTrue(event_queries)
        for q in event_queries:
            self.assertIn("UNION ALL", q)
            self.assertNotIn("kind IN", q)

    def test_workspace_isolation_get_events_after_and_get_run_progress_counts(self) -> None:
        unscoped = StateStore(self.db_path)
        scoped_a = StateStore(self.db_path, workspace=self.repo_a)
        scoped_b = StateStore(self.db_path, workspace=self.repo_b)

        run_a = unscoped.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-iso-a")
        run_b = unscoped.create_run(self.repo_b, self.repo_b / "RFC.md", run_id="run-iso-b")
        with unscoped._connect() as conn, conn:
            conn.execute("UPDATE runs SET launch_request_id = 'req-a' WHERE id = ?", (run_a,))
            conn.execute("UPDATE runs SET launch_request_id = 'req-b' WHERE id = ?", (run_b,))
        plan = PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
            MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="M1-T1", title="T1")]),
        ])
        unscoped.register_plan(run_a, plan)
        unscoped.register_plan(run_b, plan)
        unscoped.log_event(run_a, "custom_evt", message="a")
        unscoped.log_event(run_b, "custom_evt", message="b")

        # get_events_after with explicit run_ids must still enforce self.workspace.
        self.assertEqual(
            {e["run_id"] for e in scoped_a.get_events_after(0, run_ids=[run_a, run_b])},
            {run_a},
        )
        self.assertEqual(scoped_a.get_events_after(0, run_ids=[run_b]), [])
        self.assertEqual(
            {e["run_id"] for e in scoped_b.get_events_after(0, run_ids=[run_a, run_b])},
            {run_b},
        )
        self.assertEqual(
            {e["run_id"] for e in unscoped.get_events_after(0, run_ids=[run_a, run_b])},
            {run_a, run_b},
        )

        # get_run_progress_counts must filter out foreign-workspace run_ids when workspace is set.
        counts_a = scoped_a.get_run_progress_counts([run_a, run_b])
        self.assertEqual(set(counts_a.keys()), {run_a})
        self.assertEqual(counts_a[run_a]["tasks_total"], 1)
        self.assertEqual(scoped_a.get_run_progress_counts([run_b]), {})
        counts_all = unscoped.get_run_progress_counts([run_a, run_b])
        self.assertEqual(set(counts_all.keys()), {run_a, run_b})

        # get_run_by_launch_request_id remains intentionally unscoped for LAUNCH_KEY_CONFLICT.
        found_b = scoped_a.get_run_by_launch_request_id("req-b")
        self.assertIsNotNone(found_b)
        assert found_b is not None
        self.assertEqual(found_b["id"], run_b)

    def test_runs_parent_index_and_run_repair_states_single_query(self) -> None:
        store = StateStore(self.db_path)
        parent = store.create_run(self.repo_a, self.repo_a / "RFC.md", run_id="run-parent")

        with closing(sqlite3.connect(self.db_path)) as conn:
            plan = " | ".join(_explain_details(
                conn,
                "SELECT id FROM runs WHERE parent_run_id = ? AND status NOT IN (?, ?) ORDER BY id LIMIT 1",
                (parent, "COMPLETED", "SUPERSEDED"),
            ))
            self.assertIn("idx_runs_parent", plan)
            self.assertNotIn("SCAN runs", plan)

        nodes = [
            NodeKey(parent, "milestone", "M1"),
            NodeKey(parent, "task", "M1-T1"),
            NodeKey(parent, "task", "M1-T2"),
        ]
        with store._connect() as conn, conn:
            for idx, node in enumerate(nodes, start=1):
                state = fx.awaiting_review(idx, node=node)
                conn.execute(
                    "INSERT INTO review_repair_state(run_id, node_kind, target_id, revision, state_json) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (parent, node.node_kind, node.target_id, state.revision, json.dumps(asdict(state))),
                )

        queries: list[str] = []
        with store._connect() as conn:
            conn.set_trace_callback(queries.append)
            try:
                states = store._run_repair_states(conn, parent)
            finally:
                conn.set_trace_callback(None)

        repair_queries = [q for q in queries if "FROM review_repair_state" in q]
        self.assertEqual(len(repair_queries), 1, msg=f"Expected single query, got: {repair_queries}")
        self.assertEqual(len(states), 3)
        self.assertEqual({s.node for s in states}, set(nodes))

        # Revision mismatch still raises SchemaValidationError.
        with store._connect() as conn, conn:
            conn.execute(
                "UPDATE review_repair_state SET revision = revision + 99 WHERE run_id = ? AND target_id = 'M1-T1'",
                (parent,),
            )
        with store._connect() as conn:
            with self.assertRaises(SchemaValidationError):
                store._run_repair_states(conn, parent)


if __name__ == "__main__":
    unittest.main()

"""Regression tests for SQLite composite indexes and query plans in StateStore."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

from tests import repair_fixtures as fx
from vibebaton.db import StateStore, _ACTIVE_RUN_STATUSES
from vibebaton.review_repair import NodeKey
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, SchemaValidationError, TaskSpec, TaskStatus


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


if __name__ == "__main__":
    unittest.main()

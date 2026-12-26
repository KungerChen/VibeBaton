"""Unit, REST API, and MCP tests for run archiving and unarchiving."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.test_guided_api import GuidedApiTestCase
from vibebaton.db import ActiveRunError, RunTerminalError, StateStore
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.report import derive_briefing, derive_inbox
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


class RunArchiveTests(GuidedApiTestCase):
    def _write_rfc(self) -> Path:
        rfc_path = self.repo / ".baton" / "00_RFC.md"
        rfc_path.parent.mkdir(parents=True, exist_ok=True)
        rfc_path.write_text("# Archive Test RFC\n", encoding="utf-8")
        return rfc_path

    def _make_run(self, run_id: str, status: RunStatus) -> str:
        rfc_path = self._write_rfc()
        self.store.create_run(self.repo, rfc_path, run_id=run_id)
        if status == RunStatus.READY_FOR_FINAL_GATE:
            fx.legacy_sample(self.store, run_id)
        plan = PlanDAG(
            rfc_version="v1.0",
            complexity_tier="S",
            milestones=[
                MilestoneSpec(
                    id="M1",
                    title="Milestone",
                    tasks=[TaskSpec(id="T1", title="Task", description="Do work")],
                )
            ],
        )
        self.store.register_plan(run_id, plan)
        if status != RunStatus.PENDING:
            self.store.update_run_status(run_id, status, summary=f"Status {status.value}")
        return run_id

    def test_schema_migration_adds_archive_columns_on_existing_db(self) -> None:
        db_path = self.repo / ".baton" / "legacy.sqlite"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                """CREATE TABLE runs (
                    id TEXT PRIMARY KEY,
                    repo_path TEXT NOT NULL,
                    rfc_path TEXT NOT NULL,
                    plan_path TEXT,
                    mode TEXT NOT NULL DEFAULT 'overnight',
                    status TEXT NOT NULL,
                    model_overrides_json TEXT NOT NULL DEFAULT '{}',
                    summary TEXT NOT NULL DEFAULT '',
                    human_prompt TEXT,
                    human_decision TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    finished_at REAL
                )"""
            )
            conn.commit()
        StateStore(db_path, workspace=self.repo)
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
        self.assertIn("archived_at", cols)
        self.assertIn("archive_reason", cols)

    def test_archive_allowed_statuses_idempotent_and_event(self) -> None:
        for index, status in enumerate((
            RunStatus.WAITING_HUMAN,
            RunStatus.PAUSED,
            RunStatus.READY_FOR_FINAL_GATE,
            RunStatus.FAILED,
        ), start=1):
            with self.subTest(status=status):
                rid = f"run-arch-{index}"
                self._make_run(rid, status)
                first = self.store.archive_run(rid, reason="Handled by external agent", actor="human")
                self.assertIsNotNone(first["archived_at"])
                self.assertEqual(first["archive_reason"], "Handled by external agent")
                self.assertEqual(first["status"], status.value)

                second = self.store.archive_run(rid, reason="Ignored second reason", actor="human")
                self.assertEqual(second["archived_at"], first["archived_at"])
                self.assertEqual(second["archive_reason"], "Handled by external agent")

                events = [e for e in self.store.get_events(rid, limit=-1) if e["kind"] == "run_archived"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["message"], "Handled by external agent")

    def test_archive_rejects_running_planning_terminal_and_locked_runs(self) -> None:
        for index, status in enumerate((RunStatus.PENDING, RunStatus.PLANNING, RunStatus.RUNNING), start=1):
            with self.subTest(active_status=status):
                rid = f"run-active-{index}"
                self._make_run(rid, status)
                with self.assertRaises(ActiveRunError):
                    self.store.archive_run(rid)
                self.store.update_run_status(rid, RunStatus.FAILED)

        for index, status in enumerate((RunStatus.COMPLETED, RunStatus.SUPERSEDED), start=1):
            with self.subTest(terminal_status=status):
                rid = f"run-term-{index}"
                self._make_run(rid, RunStatus.PAUSED)
                self.store.update_run_status(rid, status)
                with self.assertRaises(RunTerminalError):
                    self.store.archive_run(rid)

        locked_id = "run-locked-1"
        self._make_run(locked_id, RunStatus.PAUSED)
        import os
        with self.store._connect() as conn:
            conn.execute(
                "INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)",
                (locked_id, f"{os.getpid()}:0:test"),
            )
        try:
            with self.assertRaises(ActiveRunError):
                self.store.archive_run(locked_id)
        finally:
            with self.store._connect() as conn:
                conn.execute("DELETE FROM run_execution_locks WHERE run_id = ?", (locked_id,))

    def test_archive_excludes_inbox_briefing_active_run_and_decisions_and_unarchive_restores(self) -> None:
        rid = self._make_run("run-handoff-1", RunStatus.WAITING_HUMAN)
        self.store.open_decision(rid, "general", "M1", "T1", None, prompt="Need review")
        self.assertEqual(len(self.store.list_open_decisions(rid)), 1)
        self.assertEqual([item["run_id"] for item in derive_inbox(self.store)["items"]], [rid])
        cursor = {"event_id": 0, "at": 0.0}
        self.assertTrue(derive_briefing(self.store, cursor)["has_attention"])
        self.assertEqual(self.store.get_active_run()["id"], rid)

        self.store.archive_run(rid, reason="External agent finished it")
        self.assertEqual(derive_inbox(self.store)["items"], [])
        self.assertFalse(derive_briefing(self.store, cursor)["has_attention"])
        self.assertIsNone(self.store.get_active_run())
        self.assertEqual(self.store.list_open_decisions(rid), [])
        decision_state = self.store.get_decision_state(rid)
        self.assertIsNotNone(decision_state)
        self.assertEqual(decision_state["open_decisions"], [])

        with self.assertRaises(RunTerminalError) as ctx:
            self.store.resume_run(rid)
        self.assertEqual(ctx.exception.status, "ARCHIVED")
        with self.assertRaises(RunTerminalError):
            self.store.pause_run(rid)
        with self.assertRaises(RunTerminalError):
            self.store.resolve_decision(rid, "approve", "ok", require_idle_executor=False)
        for answer in ("approve", "reject", "revise"):
            with self.subTest(answer=answer), self.assertRaises(RunTerminalError):
                self.store.record_human_decision(rid, answer, require_single=True)
        self.assertEqual(self.store.get_run(rid)["status"], RunStatus.WAITING_HUMAN)
        self.assertFalse(any(e["kind"] == "human_decision" for e in self.store.get_events(rid)))

        # New lineage run in same repo succeeds while previous run is archived, and prevents unarchiving conflicting active run.
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET start_sha = 'sha-archived-1' WHERE id = ?", (rid,))
        second = self._make_run("run-handoff-2", RunStatus.RUNNING)
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET start_sha = 'sha-active-2' WHERE id = ?", (second,))
        with self.assertRaises(ActiveRunError):
            self.store.unarchive_run(rid)

        self.store.update_run_status(second, RunStatus.COMPLETED)
        restored = self.store.unarchive_run(rid)
        self.assertIsNone(restored["archived_at"])
        self.assertIsNone(restored["archive_reason"])
        self.assertEqual(len(self.store.list_open_decisions(rid)), 1)
        self.assertEqual([item["run_id"] for item in derive_inbox(self.store)["items"]], [rid])
        self.assertEqual(self.store.get_active_run()["id"], rid)

    def test_rest_api_archive_unarchive_and_guards(self) -> None:
        rid = self._make_run("run-api-arch-1", RunStatus.PAUSED)

        status, body = self._post("/api/runs/missing-run/archive", {})
        self.assertEqual(status, 404)

        status, body = self._post(f"/api/runs/{rid}/archive", {"reason": "Closed externally"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["run_id"], rid)
        self.assertIsNotNone(body["archived_at"])
        self.assertEqual(body["archive_reason"], "Closed externally")

        status, runs_body = self._get("/api/runs")
        self.assertEqual(status, 200)
        matched = next(item for item in runs_body["runs"] if item["id"] == rid)
        self.assertEqual(matched["archived_at"], body["archived_at"])
        self.assertEqual(matched["archive_reason"], "Closed externally")

        status, inbox_body = self._get("/api/inbox")
        self.assertEqual(status, 200)
        self.assertEqual(inbox_body["items"], [])

        # Control rejects archived runs with 409 RUN_STALE.
        status, err_body = self._post(f"/api/runs/{rid}/control", {"action": "resume"})
        self.assertEqual(status, 409)
        self.assertEqual(err_body["code"], "RUN_STALE")

        status, unarch = self._post(f"/api/runs/{rid}/unarchive", {})
        self.assertEqual(status, 200)
        self.assertTrue(unarch["ok"])
        self.assertIsNone(unarch["archived_at"])

        status, inbox_after = self._get("/api/inbox")
        self.assertEqual(status, 200)
        self.assertEqual([item["run_id"] for item in inbox_after["items"]], [rid])

    def test_mcp_baton_control_archive_and_unarchive(self) -> None:
        rid = self._make_run("run-mcp-arch-1", RunStatus.FAILED)
        mcp = VibeBatonMCPServer(default_repo=self.repo)

        resp = mcp.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "baton_control",
                "arguments": {"run_id": rid, "action": "archive", "reason": "Merged by agent"},
            },
        })
        self.assertIsNotNone(resp)
        result = resp["result"]
        self.assertFalse(result["isError"], result)
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["run_id"], rid)
        self.assertEqual(payload["status"], "FAILED")
        self.assertIsNotNone(payload["archived_at"])
        self.assertEqual(payload["archive_reason"], "Merged by agent")
        self.assertEqual(derive_inbox(self.store)["items"], [])

        resp2 = mcp.handle_request({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "baton_control",
                "arguments": {"run_id": rid, "action": "unarchive"},
            },
        })
        self.assertIsNotNone(resp2)
        result2 = resp2["result"]
        self.assertFalse(result2["isError"], result2)
        payload2 = json.loads(result2["content"][0]["text"])
        self.assertIsNone(payload2["archived_at"])
        self.assertEqual([item["run_id"] for item in derive_inbox(self.store)["items"]], [rid])

    def test_mcp_process_speaks_utf8_on_a_chinese_windows_pipe(self) -> None:
        rid = self._make_run("run-mcp-utf8", RunStatus.FAILED)
        reason = "已由人工合并——测试通过 ✓ ✅"
        requests = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "baton_control", "arguments": {"run_id": rid, "action": "archive", "reason": reason},
        }}, ensure_ascii=False).encode("utf-8"), b'{"id": 2, "method": "\xd6\xd0"}',
            b'{"id": 3, "method": "\\ud83d"}', '{"id": 4, "method": "✅"}'.encode("utf-8")]
        done = subprocess.run(
            [sys.executable, "-m", "vibebaton", "mcp", "--repo", str(self.repo)], input=b"\n".join(requests),
            capture_output=True, timeout=60, env={**os.environ, "PYTHONIOENCODING": "gbk:strict"},
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        archived, invalid, surrogate, last = map(json.loads, done.stdout.decode("utf-8").splitlines())
        self.assertEqual(json.loads(archived["result"]["content"][0]["text"])["archive_reason"], reason)
        self.assertEqual(self.store.get_run(rid)["archive_reason"], reason)
        self.assertEqual(invalid["error"]["code"], -32700)
        self.assertEqual(surrogate["error"]["message"], "Method not found: \ud83d")
        self.assertEqual(last["error"]["message"], "Method not found: ✅")


if __name__ == "__main__":
    unittest.main()

"""Tests for shared strictly read-only run queries, 4-state triage, and get_run_facts."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from vibebaton import run_queries
from vibebaton.assistant import TurnState
from vibebaton.assistant_tools import ToolContext, call_tool
from vibebaton.config import parse_config_dict
from vibebaton.db import StateStore
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


def _register_basic_plan(store: StateStore, run_id: str) -> None:
    store.register_plan(
        run_id,
        PlanDAG(
            rfc_version="v1.0",
            complexity_tier="S",
            milestones=[
                MilestoneSpec(
                    id="M1",
                    title="M1",
                    gate_commands=["pytest -q"],
                    tasks=[
                        TaskSpec(
                            id="T1",
                            title="T1",
                            description="First task",
                            allowed_paths=["src/a.py"],
                            verify_cmd="pytest -q",
                        ),
                        TaskSpec(
                            id="T2",
                            title="T2",
                            description="Second task",
                            allowed_paths=["src/b.py"],
                            depends_on=["T1"],
                            verify_cmd="pytest -q",
                        ),
                    ],
                ),
                MilestoneSpec(
                    id="M2",
                    title="M2",
                    gate_commands=["pytest -q"],
                    tasks=[
                        TaskSpec(
                            id="T3",
                            title="T3",
                            description="Third task",
                            allowed_paths=["src/c.py"],
                            verify_cmd="pytest -q",
                        ),
                    ],
                ),
            ],
        ),
    )


class RunQueriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        self.rfc = self.repo / "00_RFC.md"
        self.rfc.write_text("# RFC\n\n## Verification & Acceptance Criteria\n1. AC1 `pytest -q`\n", encoding="utf-8")
        self.cred_path = self.directory / "creds" / "credentials.json"
        self.cred_path.parent.mkdir(parents=True)
        self.cred_path.write_text("{}", encoding="utf-8")
        self.cursor_path = self.cred_path.parent / "briefing_cursors.json"
        self.cursor_bytes = json.dumps(
            {str(self.repo.resolve()): {"event_id": 0, "at": 100.0}}
        ).encode("utf-8")
        self.cursor_path.write_bytes(self.cursor_bytes)

        self.store = StateStore(self.repo / ".baton" / "state.sqlite", workspace=self.repo)
        self.config = parse_config_dict({
            "providers": {"openai_http": {"type": "http"}},
            "roles": {"core": {"provider": "openai_http", "model": "gpt-5"}},
        })
        self.turn = TurnState(workspace_path=self.repo, workspace_generation=1)
        self.context = ToolContext(
            store=self.store,
            repo_root=self.repo,
            config=self.config,
            view={"locale": "zh"},
            turn=self.turn,
            credentials_path=self.cred_path,
        )

    def _create_run(self, run_id: str, status: RunStatus) -> None:
        self.store.create_run(self.repo, self.rfc, mode="overnight", run_id=run_id)
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status.value, run_id))
        _register_basic_plan(self.store, run_id)

    def test_inbox_briefing_triage_strictly_readonly_and_four_states(self) -> None:
        self._create_run("run-dec", RunStatus.RUNNING)
        d1 = self.store.open_decision(
            "run-dec", "task_scope_amendment", "M1", "T1", None, reason="need extra path 1",
        )
        d2 = self.store.open_decision(
            "run-dec", "task_scope_amendment", "M1", "T2", None, reason="need extra path 2",
        )
        self._create_run("run-sign", RunStatus.READY_FOR_FINAL_GATE)
        self._create_run("run-fail", RunStatus.FAILED)
        self._create_run("run-auto", RunStatus.RUNNING)
        self._create_run("run-dead-lock", RunStatus.RUNNING)

        # Seed dead execution locks to verify read-only queries never reap them and classify dead-lock RUNNING as waiting_recovery.
        with self.store._connect() as conn:
            conn.execute(
                "INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)",
                ("run-fail", "pid:999999:dead"),
            )
            conn.execute(
                "INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)",
                ("run-dead-lock", "pid:999998:dead"),
            )

        res = call_tool("get_inbox_and_briefing", self.context, {})
        self.assertTrue(res.ok)
        self.assertIn("inbox", res.data)
        self.assertIn("briefing", res.data)
        self.assertIn("triage", res.data)

        # Cursor file bytes and stale execution lock must be completely untouched.
        self.assertEqual(self.cursor_path.read_bytes(), self.cursor_bytes)
        with self.store._connect() as conn:
            lock_row = conn.execute(
                "SELECT token FROM run_execution_locks WHERE run_id = ?", ("run-fail",)
            ).fetchone()
        self.assertIsNotNone(lock_row)
        self.assertEqual(lock_row[0], "pid:999999:dead")

        by_id = {entry["run_id"]: entry for entry in res.data["triage"]}
        self.assertEqual(by_id["run-dec"]["state"], "waiting_decision")
        self.assertTrue(by_id["run-dec"]["needs_human"])
        # Both open decisions for run-dec must appear (not capped at 1).
        self.assertEqual(by_id["run-dec"]["open_decision_count"], 2)
        self.assertEqual({d["decision_id"] for d in by_id["run-dec"]["open_decisions"]}, {d1, d2})
        self.assertEqual(by_id["run-dec"]["blocked"]["later_milestones"], 1)

        self.assertEqual(by_id["run-sign"]["state"], "ready_for_signoff")
        self.assertTrue(by_id["run-sign"]["needs_human"])

        self.assertEqual(by_id["run-fail"]["state"], "waiting_recovery")
        self.assertTrue(by_id["run-fail"]["needs_human"])
        self.assertIsNone(by_id["run-fail"]["diagnosis_matches_round"])

        self.assertEqual(by_id["run-auto"]["state"], "auto_waiting")
        self.assertFalse(by_id["run-auto"]["needs_human"])
        self.assertEqual(by_id["run-dead-lock"]["state"], "waiting_recovery")
        self.assertTrue(by_id["run-dead-lock"]["needs_human"])

    def test_diagnosis_matches_round_tracks_failure_epoch(self) -> None:
        self._create_run("run-diag", RunStatus.FAILED)
        self.store.log_event(
            "run-diag",
            "failure_diagnosis_started",
            payload={"diagnosis_id": "diag-1", "trigger": "manual", "failure_epoch": 0},
        )
        self.store.log_event(
            "run-diag",
            "failure_diagnosis_completed",
            payload={"diagnosis_id": "diag-1", "category": "test_failure", "root_cause": "boom"},
        )
        snap1 = run_queries.triage_snapshot(self.store, {"event_id": 0, "at": 0.0})
        entry1 = next(item for item in snap1["triage"] if item["run_id"] == "run-diag")
        self.assertEqual(entry1["failure_epoch"], 0)
        self.assertTrue(entry1["diagnosis_matches_round"])

        self.store.log_event("run-diag", "failure_retried", payload={"task_ids": ["T1"]})
        snap2 = run_queries.triage_snapshot(self.store, {"event_id": 0, "at": 0.0})
        entry2 = next(item for item in snap2["triage"] if item["run_id"] == "run-diag")
        self.assertEqual(entry2["failure_epoch"], 1)
        self.assertFalse(entry2["diagnosis_matches_round"])

    def test_get_run_facts_graceful_degradation_and_strips_plan_id(self) -> None:
        self._create_run("run-facts", RunStatus.FAILED)
        self.store.trigger_provider_cooldown(
            "openai_http", [60], "rate limited", explicit_wait_sec=120, quota_kind="window_cooldown",
        )
        self.store.log_event(
            "run-facts",
            "node_model_updated",
            payload={
                "node_kind": "task",
                "target_id": "T1",
                "execute_model": "gpt-5-mini",
                "review_model": None,
            },
        )
        with self.store._connect() as conn:
            event_count_before = conn.execute(
                "SELECT COUNT(*) FROM events WHERE run_id = ?", ("run-facts",)
            ).fetchone()[0]

        res = call_tool("get_run_facts", self.context, {"run_id": "run-facts"})
        self.assertTrue(res.ok)
        self.assertTrue(self.turn.after_repo_read)
        data = res.data
        self.assertEqual(data["run_id"], "run-facts")
        self.assertEqual(data["triage_state"], "waiting_recovery")
        self.assertEqual(data["evidence"]["available"], True)
        self.assertEqual(data["evidence"]["summary"]["criteria"], 1)
        self.assertEqual(len(data["evidence"]["rows"]), 1)
        self.assertIn("AC1", data["evidence"]["rows"][0]["text"])
        self.assertIn("state", data["evidence"]["rows"][0])
        self.assertEqual(data["handoff"]["available"], False)
        self.assertEqual(data["handoff"]["reason"], "not_git_repository")
        self.assertEqual(len(data["quotas"]), 1)
        self.assertEqual(data["quotas"][0]["provider"], "openai_http")
        self.assertTrue(data["quotas"][0]["in_cooldown"])
        self.assertIn("T1", data["node_models"]["tasks"])
        self.assertEqual(data["node_models"]["tasks"]["T1"]["execute_model"], "gpt-5-mini")
        self.assertIn("recovery_preview", data)
        self.assertTrue(data["recovery_preview"]["available"])
        self.assertIn("state", data["recovery_preview"])
        self.assertIn("action", data["recovery_preview"])
        # Read-only preview must never expose a submittable plan_id token.
        self.assertNotIn("plan_id", data["recovery_preview"])

        with self.store._connect() as conn:
            event_count_after = conn.execute(
                "SELECT COUNT(*) FROM events WHERE run_id = ?", ("run-facts",)
            ).fetchone()[0]
            status_after = conn.execute(
                "SELECT status FROM runs WHERE id = ?", ("run-facts",)
            ).fetchone()[0]
        self.assertEqual(event_count_before, event_count_after)
        self.assertEqual(status_after, RunStatus.FAILED.value)

        missing = call_tool("get_run_facts", self.context, {"run_id": "no-such-run"})
        self.assertFalse(missing.ok)


if __name__ == "__main__":
    unittest.main()

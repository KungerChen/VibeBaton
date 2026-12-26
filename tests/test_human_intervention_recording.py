"""MCP run control and stop-for-replan record the human actor on their events."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import mcp_server
from vibebaton.db import StateStore
from vibebaton.interventions import count_human_interventions
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus


class HumanInterventionRecordingTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        rfc = self.repo / "00_RFC.md"
        rfc.write_text("# RFC\n", encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.run_id = self.store.create_run(self.repo, rfc)
        self.mcp = VibeBatonMCPServer(default_repo=self.repo)

    def _latest_event(self) -> dict[str, object]:
        return self.store.get_events(self.run_id)[-1]

    def test_mcp_pause_and_resume_record_human_events(self) -> None:
        self.mcp.dispatch_tool("baton_control", {"run_id": self.run_id, "action": "pause"})
        self.assertEqual(self.store.get_run(self.run_id)["status"], "PAUSED")
        paused = self._latest_event()
        self.assertEqual((paused["kind"], paused["actor"], paused["message"]),
                         ("run_paused", "human", "Run pause requested via MCP"))

        spawned: list[bool] = []

        def spawn(*args: object) -> int:
            spawned.append(self._latest_event()["kind"] == "run_resumed")
            return 4242

        with patch.object(mcp_server, "_spawn_detached_daemon", side_effect=spawn):
            self.mcp.dispatch_tool("baton_control", {"run_id": self.run_id, "action": "resume"})
        self.assertEqual(self.store.get_run(self.run_id)["status"], "RUNNING")
        events = self.store.get_events(self.run_id)
        resumed, started = events[events.index(paused) + 1:]
        self.assertEqual((resumed["kind"], resumed["actor"], resumed["message"]),
                         ("run_resumed", "human", "Run resume requested via MCP"))
        self.assertEqual(spawned, [True])
        self.assertEqual((started["kind"], started["actor"]), ("daemon_spawned", "engine"))
        self.assertIn("pid=4242", started["message"])
        summary = count_human_interventions(events)
        self.assertEqual((summary["by_category"]["run_control"], summary["total"]), (2, 2))

    def test_complete_run_stop_records_human_actor(self) -> None:
        self.store.request_run_stop(self.run_id)
        self.store.complete_run_stop(self.run_id, "0" * 40)
        stopped = self._latest_event()
        self.assertEqual((stopped["kind"], stopped["actor"], stopped["message"]),
                         ("run_stopped_for_replan", "human", "Stopped for replan"))

    def test_interrupt_retry_for_takeover_withdraws_paired_resume_without_touching_normal_retry(self) -> None:
        self.store.register_plan(
            self.run_id,
            PlanDAG("1", "small", [MilestoneSpec("M1", "delivery", tasks=[TaskSpec("T1", "work")])]),
        )

        def fail_run() -> None:
            with self.store._write_transaction() as conn:
                conn.execute("UPDATE tasks SET status = ? WHERE run_id = ?", (TaskStatus.FAILED.value, self.run_id))
                conn.execute("UPDATE milestones SET status = ? WHERE run_id = ?", (TaskStatus.FAILED.value, self.run_id))
                conn.execute("UPDATE runs SET status = ? WHERE id = ?", (RunStatus.FAILED.value, self.run_id))

        # Control: normal retry with resume_message counts as 1 failure_action and 0 run_control.
        fail_run()
        normal_retry = self.store.retry_failed_run(self.run_id, resume_message="Normal retry")
        self.assertIsNotNone(normal_retry.resume_event_id)
        before_summary = count_human_interventions(self.store.get_events(self.run_id, limit=-1))
        self.assertEqual(
            (before_summary["total"], before_summary["by_category"]["failure_action"],
             before_summary["by_category"]["run_control"]),
            (1, 1, 0),
        )

        # Second retry is interrupted before dispatch; its paired run_resumed must also be withdrawn.
        fail_run()
        interrupted_retry = self.store.retry_failed_run(self.run_id, resume_message="Retry blocked by takeover")
        self.assertIsNotNone(interrupted_retry.resume_event_id)
        self.assertTrue(self.store.interrupt_retry_for_takeover(self.run_id, "takeover cleanup failed"))

        events = self.store.get_events(self.run_id, limit=-1)
        after_summary = count_human_interventions(events)
        self.assertEqual(
            (after_summary["total"], after_summary["by_category"]["failure_action"],
             after_summary["by_category"]["run_control"]),
            (1, 1, 0),
        )

        by_id = {e["id"]: e for e in events}
        self.assertEqual(by_id[normal_retry.retry_event_id]["kind"], "failure_retried")
        self.assertEqual(by_id[normal_retry.resume_event_id]["kind"], "run_resumed")
        self.assertEqual(by_id[interrupted_retry.retry_event_id]["kind"], "failure_retry_interrupted")
        self.assertEqual(by_id[interrupted_retry.resume_event_id]["kind"], "run_resume_interrupted")


if __name__ == "__main__":
    unittest.main()

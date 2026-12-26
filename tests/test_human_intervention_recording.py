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


if __name__ == "__main__":
    unittest.main()

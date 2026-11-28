"""CLI and MCP resume/approve wait for an executor that is still leaving the run."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli, mcp_server
from vibebaton.db import ActiveRunError, StateStore
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.schemas import RunStatus


class TestCliMcpExecutorWait(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        rfc = self.repo / "00_RFC.md"
        rfc.write_text("# RFC\n", encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.run_id = self.store.create_run(self.repo, rfc)
        self.token = self.store.claim_run_execution(self.run_id)
        self.seen: list[bool] = []
        self.mcp = VibeBatonMCPServer(default_repo=self.repo)

    def _spawn(self, *args: object) -> int:
        """Record at spawn time whether the old executor still held the run."""
        self.seen.append(self.store.has_run_executor(self.run_id))
        return 4242

    def _release_later(self) -> None:
        timer = threading.Timer(0.4, self.store.release_run_execution, (self.run_id, self.token))
        timer.start()
        self.addCleanup(timer.cancel)

    def _status(self) -> str:
        return self.store.get_run(self.run_id)["status"]

    def _cli_resolve(self) -> int:
        return cli.main(["resolve", "--repo", str(self.repo), "--run-id", self.run_id,
                         "--decision", "approve", "--resume"])

    def test_mcp_resume_waits_for_the_pausing_executor_to_leave(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.PAUSED)
        self._release_later()
        with patch.object(mcp_server, "_spawn_detached_daemon", side_effect=self._spawn):
            result = self.mcp.dispatch_tool("baton_control", {"run_id": self.run_id, "action": "resume"})
        self.assertEqual(result["status"], "RESUMED")
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._status(), "RUNNING")

    def test_mcp_approval_waits_for_the_executor_that_asked_to_leave(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN, human_prompt="Decide")
        self._release_later()
        with patch.object(mcp_server, "_spawn_detached_daemon", side_effect=self._spawn):
            result = self.mcp.dispatch_tool("baton_resolve", {"run_id": self.run_id, "decision": "approve"})
        self.assertEqual(result["resumed_daemon_pid"], 4242)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._status(), "RUNNING")

    def test_cli_approval_waits_for_the_executor_that_asked_to_leave(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN, human_prompt="Decide")
        self._release_later()
        with patch.object(cli, "_spawn_detached_daemon", side_effect=self._spawn):
            self.assertEqual(self._cli_resolve(), 0)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._status(), "RUNNING")

    def test_resume_and_approval_are_refused_while_the_executor_remains(self) -> None:
        with (patch.object(mcp_server, "_EXECUTOR_EXIT_WAIT_SEC", 0.2),
              patch.object(mcp_server, "_spawn_detached_daemon", side_effect=self._spawn),
              patch.object(cli, "_spawn_detached_daemon", side_effect=self._spawn)):
            self.store.update_run_status(self.run_id, RunStatus.PAUSED)
            with self.assertRaises(ActiveRunError):
                self.mcp.dispatch_tool("baton_control", {"run_id": self.run_id, "action": "resume"})
            self.assertEqual(self._status(), "PAUSED")
            self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN, human_prompt="Decide")
            with self.assertRaises(ActiveRunError):
                self.mcp.dispatch_tool("baton_resolve", {"run_id": self.run_id, "decision": "approve"})
            with self.assertRaises(ActiveRunError):
                self._cli_resolve()
            self.assertEqual(self._status(), "WAITING_HUMAN")
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()

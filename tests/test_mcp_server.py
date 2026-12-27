"""Unit tests for MCP server hardening (recursion, limit validation, presets, daemon handles)."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from vibebaton import mcp_server
from vibebaton.mcp_server import VibeBatonMCPServer


def _valid_graph_dict(graph_id: str, name: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "id": graph_id,
        "name": name,
        "nodes": [
            {"id": "entry", "type": "planner_node", "label": "Entry"},
            {"id": "worker", "type": "worker_node", "label": "Worker"},
        ],
        "edges": [
            {"id": "e1", "source": "entry", "target": "worker"},
        ],
    }


def _invalid_graph_dict(graph_id: str, name: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "id": graph_id,
        "name": name,
        "nodes": [
            {"id": "entry", "type": "planner_node", "label": "Entry"},
            {"id": "worker", "type": "worker_node", "label": "Worker"},
            {"id": "gate", "type": "gate_node", "label": "Gate"},
        ],
        "edges": [
            {"id": "start", "source": "entry", "target": "worker"},
            {"id": "check", "source": "worker", "target": "gate"},
            {
                "id": "retry",
                "source": "gate",
                "sourceHandle": "fail",
                "target": "worker",
                "targetHandle": "fix",
            },
        ],
    }


class TestMCPServerHardening(unittest.TestCase):
    def _call_tool(
        self, server: VibeBatonMCPServer, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        resp = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        self.assertIsNotNone(resp)
        return resp["result"]

    def test_serve_stdio_handles_deeply_nested_json_recursion_error(self) -> None:
        deeply_nested = "[" * 20000 + "]" * 20000
        ping_req = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"})
        fake_in = io.StringIO(f"{deeply_nested}\n{ping_req}\n")
        fake_out = io.StringIO()
        server = VibeBatonMCPServer(default_repo=Path("."))

        with patch.object(mcp_server.sys, "stdin", fake_in), patch.object(
            mcp_server.sys, "stdout", fake_out
        ):
            server.serve_stdio()

        lines = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[0]["error"]["message"], "Parse error")
        self.assertEqual(lines[1], {"jsonrpc": "2.0", "id": 7, "result": {}})

    def test_validate_graph_handles_deeply_nested_json_recursion_error(self) -> None:
        server = VibeBatonMCPServer(default_repo=Path("."))
        deeply_nested = "[" * 20000 + "]" * 20000
        result = self._call_tool(server, "baton_validate_graph", {"graph_json": deeply_nested})
        self.assertIs(result["isError"], False)
        payload = json.loads(result["content"][0]["text"])
        self.assertIs(payload["valid"], False)
        self.assertTrue(payload["errors"])

    def test_baton_logs_limit_validation_and_clamping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            server = VibeBatonMCPServer(default_repo=repo)
            fake_store = MagicMock()
            fake_store.get_latest_run.return_value = {"id": "run-1"}
            fake_store.get_events.return_value = []

            with patch.object(server, "_open_store", return_value=fake_store):
                for bad_limit in (-1, 0, True, False, "10", 1.5):
                    with self.subTest(bad_limit=bad_limit):
                        result = self._call_tool(server, "baton_logs", {"limit": bad_limit})
                        self.assertIs(result["isError"], True)
                        self.assertIn("limit", result["content"][0]["text"])

                result_null = self._call_tool(server, "baton_logs", {"limit": None})
                self.assertIs(result_null["isError"], False)
                fake_store.get_events.assert_called_with("run-1", task_id=None, limit=40)

                result_clamped = self._call_tool(server, "baton_logs", {"limit": 10000})
                self.assertIs(result_clamped["isError"], False)
                fake_store.get_events.assert_called_with("run-1", task_id=None, limit=500)

    def test_baton_list_presets_preserves_duplicate_ids_and_handles_toctou_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            presets_folder = repo / "presets_dup"
            presets_folder.mkdir()
            valid_file = presets_folder / "a_valid.baton.json"
            invalid_file = presets_folder / "b_invalid.baton.json"
            valid_file.write_text(
                json.dumps(_valid_graph_dict("dup_id", "Valid Copy")), encoding="utf-8"
            )
            invalid_file.write_text(
                json.dumps(_invalid_graph_dict("dup_id", "Invalid Copy")), encoding="utf-8"
            )

            server = VibeBatonMCPServer(default_repo=repo)
            result = self._call_tool(
                server, "baton_list_presets", {"directory": "presets_dup"}
            )
            self.assertIs(result["isError"], False, result["content"])
            payload = json.loads(result["content"][0]["text"])
            self.assertEqual(payload["count"], 2)
            by_name = {entry["name"]: entry for entry in payload["presets"]}
            self.assertEqual(set(by_name), {"Valid Copy", "Invalid Copy"})
            self.assertIs(by_name["Valid Copy"]["valid"], True)
            self.assertIs(by_name["Invalid Copy"]["valid"], False)
            self.assertTrue(by_name["Invalid Copy"]["errors"])

            # Simulate a preset disappearing between directory scan and read.
            from vibebaton import presets as presets_mod

            real_load = presets_mod._load_graph

            def flaky_load(path: Path) -> Any:
                if path == invalid_file:
                    raise FileNotFoundError(path)
                return real_load(path)

            with patch.object(presets_mod, "_load_graph", side_effect=flaky_load):
                result_race = self._call_tool(
                    server, "baton_list_presets", {"directory": "presets_dup"}
                )
            self.assertIs(result_race["isError"], False, result_race["content"])
            payload_race = json.loads(result_race["content"][0]["text"])
            self.assertEqual(payload_race["count"], 1)
            self.assertEqual(payload_race["presets"][0]["name"], "Valid Copy")

    def test_spawn_detached_daemon_retains_live_and_prunes_exited_handles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            cfg = repo / ".baton" / "baton.toml"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text("", encoding="utf-8")

            exited_proc = MagicMock(pid=1001)
            exited_proc.poll.return_value = 0
            live_proc = MagicMock(pid=1002)
            live_proc.poll.return_value = None

            with (
                patch.object(mcp_server, "_DETACHED_DAEMONS", []),
                patch.object(
                    mcp_server.subprocess, "Popen", side_effect=[exited_proc, live_proc]
                ),
            ):
                pid1 = mcp_server._spawn_detached_daemon(repo, cfg, "run-daemon-1")
                self.assertEqual(pid1, 1001)
                self.assertEqual(mcp_server._DETACHED_DAEMONS, [exited_proc])

                pid2 = mcp_server._spawn_detached_daemon(repo, cfg, "run-daemon-2")
                self.assertEqual(pid2, 1002)
                exited_proc.poll.assert_called_once()
                self.assertEqual(mcp_server._DETACHED_DAEMONS, [live_proc])


if __name__ == "__main__":
    unittest.main()

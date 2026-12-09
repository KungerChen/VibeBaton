"""MCP launch examples for run-scoped approval policy snapshots."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.approval_policy_fixtures import events_of_kind, make_repo_with_policy
from tests.readiness_fixtures import all_ready_host
from vibebaton import mcp_server
from vibebaton.approval_policy import ALLOWED_APPROVAL_GATES, APPROVAL_PRESETS, ApprovalPolicy
from vibebaton.db import StateStore
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.schemas import RunStatus

_UPDATE_EVENT = "approval_policy_updated"
_SMART_GUARD = APPROVAL_PRESETS["smart_guard"]
_FINAL_ONLY = APPROVAL_PRESETS["final_gate_only"]
_INVALID_PRESETS = (
    ("unknown", "Unknown approval preset"),
    (["unknown_gate", "final_merge"], "unknown_gate"),
    (["final_merge", 7], "list of strings"),
    (["milestone_amendment"], "final_merge is mandatory"),
    ("full_auto", "final_merge is mandatory"),
    (None, "approval_preset"),
    (False, "approval_preset"),
    ({"gates": ["final_merge"]}, "approval_preset"),
)


class _ApprovalPolicyMCPCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_repo_with_policy(tmp, None).resolve()
        self.mcp = VibeBatonMCPServer(default_repo=self.repo)
        self.store = StateStore(self.repo / ".baton" / "state.sqlite", workspace=self.repo)
        self.spawn_calls: list[str] = []

    def fake_spawn(self, repo: Path, config_path: Path, run_id: str) -> int:
        self.spawn_calls.append(run_id)
        return 4242

    def call_tool(self, name: str, arguments: dict[str, object]) -> tuple[bool, str]:
        response = self.mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        self.assertIsNotNone(response)
        result = response["result"]
        return result["isError"], result["content"][0]["text"]

    def start(self, **options: object) -> tuple[dict[str, Any], str]:
        with all_ready_host(), patch.object(mcp_server, "_spawn_detached_daemon", side_effect=self.fake_spawn):
            is_error, text = self.call_tool(
                "baton_start", {"rfc_path": ".baton/00_RFC.md", **options},
            )
        self.assertIs(is_error, False, text)
        payload = json.loads(text)
        return payload, payload["run_id"]

    def assert_snapshot(self, run_id: str, gates: tuple[str, ...], preset: str, source: str) -> None:
        policy = ApprovalPolicy(gates, preset, 1, "run_baseline", source)
        (event,) = events_of_kind(self.store, run_id, _UPDATE_EVENT)
        self.assertEqual(event["actor"], "human" if source == "explicit" else "engine")
        self.assertEqual(event["payload"], policy.to_dict())
        self.assertEqual(self.store.effective_approval_policy(run_id), policy)


class ApprovalPolicyMCPLaunchTests(_ApprovalPolicyMCPCase):
    def test_start_without_preset_records_the_project_default_snapshot(self) -> None:
        payload, run_id = self.start()
        self.assertEqual(set(payload), {"run_id", "daemon_pid", "status", "message"})
        self.assertEqual(payload["status"], "STARTED")
        self.assertEqual(payload["daemon_pid"], 4242)
        self.assertEqual(self.spawn_calls, [run_id])
        self.assert_snapshot(run_id, _SMART_GUARD, "smart_guard", "project_default")
        kinds = [event["kind"] for event in self.store.get_events(run_id, limit=-1)]
        self.assertLess(kinds.index(_UPDATE_EVENT), kinds.index("daemon_spawned"))

    def test_interactive_start_without_preset_keeps_the_legacy_default(self) -> None:
        _, run_id = self.start(mode="interactive")
        self.assert_snapshot(run_id, ALLOWED_APPROVAL_GATES, "step_by_step", "legacy_interactive")

    def test_start_records_explicit_presets_and_gate_lists(self) -> None:
        cases = (
            ("smart_guard", _SMART_GUARD, "smart_guard"),
            ("final_gate_only", _FINAL_ONLY, "final_gate_only"),
            (
                ["final_merge", "milestone_signoff", "final_merge"],
                ("milestone_signoff", "final_merge"),
                "custom",
            ),
        )
        previous_run_id: str | None = None
        for raw, gates, preset in cases:
            with self.subTest(approval_preset=raw):
                if previous_run_id is not None:
                    self.store.update_run_status(previous_run_id, RunStatus.COMPLETED)
                payload, run_id = self.start(approval_preset=raw)
                self.assertEqual(payload["status"], "STARTED")
                self.assertEqual(self.store.get_run(run_id)["mode"], "overnight")
                self.assert_snapshot(run_id, gates, preset, "explicit")
                previous_run_id = run_id

    def test_invalid_preset_returns_a_tool_error_and_creates_no_run(self) -> None:
        for raw, message in _INVALID_PRESETS:
            with self.subTest(approval_preset=raw):
                with patch.object(mcp_server, "_spawn_detached_daemon", side_effect=self.fake_spawn):
                    is_error, text = self.call_tool(
                        "baton_start",
                        {"rfc_path": ".baton/00_RFC.md", "approval_preset": raw},
                    )
                self.assertIs(is_error, True, text)
                self.assertTrue(text.startswith("Error: "), text)
                self.assertIn(message, text)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.spawn_calls, [])
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM events").fetchone()[0], 0)

    def test_tool_schema_documents_the_optional_approval_preset(self) -> None:
        response = self.mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertIsNotNone(response)
        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        schema = tools["baton_start"]["inputSchema"]
        preset = schema["properties"]["approval_preset"]
        self.assertEqual(preset["type"], ["string", "array"])
        self.assertEqual(preset["items"], {"type": "string"})
        self.assertIn("preset name", preset["description"])
        self.assertEqual(schema["required"], ["repo_path", "rfc_path"])


if __name__ == "__main__":
    unittest.main()

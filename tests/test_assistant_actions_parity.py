"""Byte-for-byte parity between configuration cards and manual REST edits.

The three project configuration actions execute through the same locked helpers
as their REST routes. Confirm each card over loopback HTTP against one fixture
copy, apply the equivalent manual REST change to an identical second copy, and
compare ``baton.toml`` byte for byte so comments and key order must survive.
"""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import ScriptedModel, ScriptedReply, make_workspace_pair
from tests.http_mock_server import MockChatCompletionsServer
from tests.test_assistant_chat_integration import RUN_B, TASK_B, AssistantChatCase, tool_call
from vibebaton import web_assistant
from vibebaton.assistant_actions import ActionContext, propose
from vibebaton.assistant_actions_config import (
    APPROVAL_POLICY_ACTION, LIMITS_ACTION, ROLE_MODEL_ACTION,
)
from vibebaton.web_server import _CanvasHTTPServer, create_server


class _ActionRestParityTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo_a, self.repo_b = make_workspace_pair(self.root)
        self.assistant = self.server(self.repo_a)
        self.manual = self.server(self.repo_b)
        self.serve(self.assistant)
        self.serve(self.manual)
        self.session = self.assistant.assistant_sessions.create()

    def server(self, repo: Path) -> _CanvasHTTPServer:
        return self.enterContext(create_server(
            repo, port=0, credentials_path=self.root / "credentials.json",
            assistant_config_path=self.root / "assistant_config.json",
            provider_probe=lambda config, **kwargs: {
                "ok": True, "provider": kwargs["provider"], "detail": "Fixture provider is ready",
                "latency_ms": 0.0, "install_hint": "",
            },
        ))

    def serve(self, server: _CanvasHTTPServer) -> None:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

    def request(
        self, server: _CanvasHTTPServer, method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object]]:
        with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)) as client:
            if body is None:
                client.request(method, path)
            else:
                client.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
            with client.getresponse() as response:
                return response.status, json.load(response)

    def assert_card_matches_rest(
        self, action: str, params: dict[str, object],
        method: str, path: str, body: dict[str, object],
    ) -> None:
        before = (self.repo_a / "baton.toml").read_bytes()
        self.assertEqual(before, (self.repo_b / "baton.toml").read_bytes())
        ctx = ActionContext(
            self.assistant, self.session.session_id, "zh", self.assistant.workspace_generation,
        )
        card = propose(action, params, ctx, self.assistant.card_registry, after_repo_read=True)
        status, result = self.request(
            self.assistant, "POST", f"/api/assistant/cards/{card.card_id}/confirm",
        )
        self.assertEqual(status, 200, result)
        self.assertEqual((result["status"], result.get("code")), ("executed", None))

        status, result = self.request(self.manual, method, path, body)
        self.assertEqual(status, 200, result)

        after_a = (self.repo_a / "baton.toml").read_bytes()
        after_b = (self.repo_b / "baton.toml").read_bytes()
        self.assertNotEqual(after_a, before)
        self.assertEqual(after_a, after_b)


class ApprovalPolicyCardParityTests(_ActionRestParityTestCase):
    def test_explicit_gates_match_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            APPROVAL_POLICY_ACTION, {"gates": ["final_merge"]},
            "POST", "/api/config/roles",
            {"policies": {"approval_policy": ["final_merge"]}},
        )

    def test_preset_expansion_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            APPROVAL_POLICY_ACTION, {"preset": "smart_guard"},
            "POST", "/api/config/roles",
            {"policies": {"approval_policy": ["milestone_amendment", "final_merge"]}},
        )


class ProjectLimitsCardParityTests(_ActionRestParityTestCase):
    def test_cleared_invocations_and_float_minutes_match_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            LIMITS_ACTION, {"max_invocations": None, "max_model_minutes": 12},
            "PUT", "/api/config/limits",
            {"max_invocations": 0, "max_model_minutes": 12.0, "max_reported_cost_usd": 5.0},
        )

    def test_partial_cost_edit_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            LIMITS_ACTION, {"max_reported_cost_usd": 9.5},
            "PUT", "/api/config/limits",
            {"max_invocations": 25, "max_model_minutes": 0.0, "max_reported_cost_usd": 9.5},
        )


class RoleModelCardParityTests(_ActionRestParityTestCase):
    def test_effort_normalization_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            ROLE_MODEL_ACTION, {"role": "L0", "model": "gpt-6.2-astra@max"},
            "PUT", "/api/config/roles/L0", {"model": "gpt-6.2-astra@max"},
        )

    def test_provider_change_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            ROLE_MODEL_ACTION, {"role": "L0", "model": "gpt-6.2-sol@high", "provider": "host_native"},
            "PUT", "/api/config/roles/L0", {"model": "gpt-6.2-sol@high", "provider": "host_native"},
        )


class NavigationToolParityTests(AssistantChatCase):
    def test_both_tool_tiers_list_locations_and_open_validated_links(self) -> None:
        self.seed_runs()
        for stream, tier in ((False, "query_on_demand_typewriter"), (True, "query_on_demand_stream")):
            with self.subTest(tier=tier), MockChatCompletionsServer([]) as endpoint:
                self.api_settings(endpoint, stream=stream, tools=True)
                model = ScriptedModel([
                    ScriptedReply(tool_calls=(tool_call("directory", "list_locations"),)),
                    ScriptedReply(tool_calls=(
                        tool_call("task", "open_view", location="run.build.task",
                                  params={"runId": RUN_B, "task": TASK_B}, navigate_now=True),
                        tool_call("pricing", "open_view", route="#/settings/data?dialog=pricing", navigate_now=True),
                    )),
                    "Here are the links.",
                ])
                with patch.object(web_assistant, "chat_completions", side_effect=model.http) as transport:
                    events = self.ask("Open the build task and show me model pricing.")

                self.assertEqual(self.done(events, "Here are the links.")["tier"], tier)
                tools = transport.call_args_list[0].kwargs["tools"]
                query_requirements = {
                    "get_studio_config": [], "get_git_diff": [],
                    "get_live_output": ["run_id"], "get_task_diff": ["run_id", "task_id"],
                    "read_task_file": ["run_id", "task_id", "path"], "get_run_events": ["run_id"],
                    "get_run_artifact": ["run_id", "kind"], "get_run_diff": ["run_id"],
                    "get_run_facts": ["run_id"],
                    "get_inbox_and_briefing": [], "get_guided_blueprint": [],
                    "get_takeover_brief": ["run_id"], "get_project_conventions": [],
                }
                self.assertCountEqual([tool.name for tool in tools], [
                    *query_requirements,
                    "get_studio_context", "list_locations", "list_glossary_terms", "list_runs", "get_run_state",
                    "get_task_detail",
                    "get_gate_log", "get_plan_lint", "get_failure_diagnosis", "get_git_summary",
                    "list_repo_files", "search_repo_code", "read_repo_file", "open_view", "report_boundary", "ask_user",
                    "propose_set_budget_profile", "propose_set_project_approval_policy", "propose_set_project_limits",
                    "propose_set_role_model", "propose_save_memory", "propose_pause_run", "propose_resume_run",
                    "propose_set_run_approval_policy", "propose_resolve_decision", "propose_execute_recovery",
                    "propose_run_role_doctor", "propose_scan_cli_registry",
                    "propose_init_git", "propose_switch_workspace", "propose_suggest_signoff_annotation",
                ])
                schemas = {tool.name: tool.parameters for tool in tools}
                for name, required in query_requirements.items():
                    self.assertIs(schemas[name]["additionalProperties"], False, name)
                    self.assertCountEqual(schemas[name].get("required", []), required, name)
                self.assertEqual(schemas["list_locations"], {
                    "type": "object", "properties": {}, "additionalProperties": False,
                })
                self.assertEqual(schemas["open_view"], {
                    "type": "object", "additionalProperties": False, "properties": {
                        "route": {"type": "string"}, "location": {"type": "string"},
                        "params": {"type": "object", "additionalProperties": {"type": "string"}},
                        "navigate_now": {"type": "boolean"},
                    },
                })

                _, directory_request, navigation_request = model.requests
                assert isinstance(directory_request, tuple) and isinstance(navigation_request, tuple)
                directory = json.loads(directory_request[-1].content or "")
                self.assertTrue(directory["ok"])
                [task_location] = [item for item in directory["data"]["locations"] if item["id"] == "run.build.task"]
                self.assertEqual(task_location["example_route"], "#/run/{runId}/build?task={taskId}")
                task = {"route": f"#/run/{RUN_B}/build?task={TASK_B}", "label": "Build task", "navigate_now": True}
                pricing = {"route": "#/settings/workflow?dialog=pricing", "label": "Model pricing"}
                self.assertEqual([
                    {key: value for key, value in data.items() if key != "session_id"}
                    for event, data in events if event == "navigate"
                ], [task, pricing])
                pricing_reply = json.loads(navigation_request[-1].content or "")
                self.assertTrue(pricing_reply["ok"])
                self.assertEqual(pricing_reply["data"], {**pricing, "navigate_now_ignored": "dialog"})

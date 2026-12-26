"""Golden examples for the Studio directory and its model-facing user payload."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.assistant_fixtures import ScriptedModel
from tests.http_mock_server import MockChatCompletionsServer
from tests.test_assistant_chat_integration import CHAT, RUN_B, AssistantChatCase
from vibebaton import assistant, assistant_tools_run, web_assistant
from vibebaton.assistant_tools import ToolContext, call_tool
from vibebaton.config import parse_config_dict
from vibebaton.db import StateStore
from vibebaton.schemas import RunStatus
from vibebaton.studio_locations import LOCATIONS, format_route


class StudioDirectoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = StateStore(self.repo / "state.sqlite", workspace=self.repo)

    def add_run(self, run_id: str, status: RunStatus, summary: str | None = None) -> None:
        self.store.create_run(self.repo, self.repo / "rfc.md", run_id=run_id)
        if status == RunStatus.READY_FOR_FINAL_GATE:
            fx.legacy_sample(self.store, run_id)
        self.store.update_run_status(run_id, status, summary=summary)

    def test_locations_are_compact_and_use_allowed_templates(self) -> None:
        directory = assistant_tools_run.build_studio_directory(self.store, {})
        self.assertEqual(set(directory), {"locations", "active_runs", "roles", "notes"})
        self.assertTrue(any("navigate_now" in note for note in directory["notes"]))
        self.assertEqual(directory["active_runs"], [])
        locations = directory["locations"]
        self.assertLessEqual(len(json.dumps(locations, separators=(",", ":"))), 7000)
        ids = [location_id for location_id, _ in locations]
        self.assertEqual(ids, [entry["id"] for entry in LOCATIONS if entry["assistant"] == "allowed"])
        self.assertIn(["run.build.task", "#/run/{runId}/build?task={taskId}"], locations)
        self.assertIn(["overlay.glossary.term", "#/blueprint?overlay=glossary&term={termId}"], locations)

    def test_active_runs_are_newest_first_with_compact_summaries_and_canonical_routes(self) -> None:
        newest = "run-newest-施工#%"
        first_line = "进" * 80 + "omitted after 80 characters"
        for run_id, status, summary in (
            ("run-outside-top-five", RunStatus.PENDING, None),
            ("run-planning", RunStatus.PLANNING, "planning"),
            ("run-waiting", RunStatus.WAITING_HUMAN, "first line\r\nsecond line"),
            ("run-paused", RunStatus.PAUSED, "\nsecond line"),
            ("run-running", RunStatus.RUNNING, None),
            (newest, RunStatus.READY_FOR_FINAL_GATE, first_line + "\nsecond line"),
            ("run-completed", RunStatus.COMPLETED, "completed"),
            ("run-failed", RunStatus.FAILED, "failed"),
            ("run-superseded", RunStatus.SUPERSEDED, "superseded"),
        ):
            self.add_run(run_id, status, summary)

        active_runs = assistant_tools_run.build_studio_directory(self.store, {})["active_runs"]
        self.assertEqual(active_runs, [
            {"run_id": newest, "status": "READY_FOR_FINAL_GATE", "summary": first_line[:80],
             "route": format_route("run.signoff", {"runId": newest})},
            {"run_id": "run-running", "status": "RUNNING", "summary": "", "route": "#/run/run-running/build"},
            {"run_id": "run-paused", "status": "PAUSED", "summary": "", "route": "#/run/run-paused/build"},
            {"run_id": "run-waiting", "status": "WAITING_HUMAN", "summary": "first line",
             "route": "#/run/run-waiting/build"},
            {"run_id": "run-planning", "status": "PLANNING", "summary": "planning", "route": "#/run/run-planning/build"},
        ])
        self.assertEqual(active_runs[0]["route"], "#/run/run-newest-%E6%96%BD%E5%B7%A5%23%25/signoff")

    def test_active_runs_are_selected_from_only_the_latest_fifty_workspace_runs(self) -> None:
        self.add_run("run-before-scan-window", RunStatus.RUNNING)
        self.add_run("run-at-scan-window-edge", RunStatus.PENDING)
        for i in range(49):
            self.add_run(f"run-completed-{i}", RunStatus.COMPLETED)
        foreign = self.repo / "foreign-workspace"
        self.store.create_run(foreign, foreign / "rfc.md", run_id="run-foreign")
        runs = assistant_tools_run.build_studio_directory(self.store, {})["active_runs"]
        self.assertEqual([run["run_id"] for run in runs], ["run-at-scan-window-edge"])

    def test_active_summary_redacts_before_truncating_to_eighty_characters(self) -> None:
        prefix = "x" * 69 + " "
        self.add_run("run-with-sensitive-summary", RunStatus.PAUSED, prefix + "sk-fixture-only-token")
        [run] = assistant_tools_run.build_studio_directory(self.store, {})["active_runs"]
        self.assertEqual(run["summary"], prefix + "[REDACTED]")

    def test_run_list_tool_uses_the_canonical_route_for_each_stage(self) -> None:
        self.add_run("run-build-施工#%", RunStatus.RUNNING)
        self.add_run("run-signoff-验收#%", RunStatus.COMPLETED)
        context = ToolContext(store=self.store, repo_root=self.repo, config=parse_config_dict({}), view={})
        result = call_tool("list_runs", context, {})
        self.assertTrue(result.ok, result.data)
        self.assertEqual([run["route"] for run in result.data["runs"]], [
            "#/run/run-build-%E6%96%BD%E5%B7%A5%23%25/build",
            "#/run/run-signoff-%E9%AA%8C%E6%94%B6%23%25/signoff",
        ])


class StudioDirectoryPromptTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.seed_runs()

    def test_only_http_page_tiers_send_the_directory(self) -> None:
        cases = (
            ("page_only", False, False),
            ("page_only_stream", True, False),
            ("query_on_demand_typewriter", False, True),
            ("query_on_demand_stream", True, True),
        )
        question = "Where can I review this run?"
        model = ScriptedModel(["Open the build page."] * len(cases))
        upstream = self.enterContext(MockChatCompletionsServer([]))
        with patch.object(web_assistant, "chat_completions", model.http):
            for tier, stream, tools in cases:
                with self.subTest(tier=tier):
                    self.api_settings(upstream, stream=stream, tools=tools)
                    done = self.done(self.ask(question, view={"run_id": RUN_B}), "Open the build page.")
                    self.assertEqual(done["tier"], tier)
                    request = model.requests[-1]
                    assert isinstance(request, tuple)
                    current = json.loads(request[-1].content or "")
                    if tools:
                        self.assertEqual(current, {
                            "question": question, "current_view": {"run_id": RUN_B, "task_id": None},
                        })
                    else:
                        self.assertEqual(set(current), {"question", "current_view", "current_view_facts", "studio_directory"})
                        self.assertEqual(current["current_view"], {"run_id": RUN_B, "task_id": None})
                        self.assertEqual(current["question"], question)
                        self.assertEqual(current["current_view_facts"]["get_run_state"]["data"]["run"]["run_id"], RUN_B)
                        self.assertEqual(current["studio_directory"]["active_runs"], [{
                            "run_id": RUN_B, "status": "RUNNING", "summary": "beta-record-marker",
                            "route": f"#/run/{RUN_B}/build",
                        }])

    def test_cli_page_tier_sends_the_directory_without_a_selected_run(self) -> None:
        self.cli_stub()
        model = ScriptedModel(["Open Blueprint."])
        with patch.object(assistant, "run_read_only_cli", model.cli):
            done = self.done(self.ask("Where can I start?"), "Open Blueprint.")
        self.assertEqual(done["tier"], "cli_page_only")
        [prompt] = model.requests
        assert isinstance(prompt, str)
        _, payload = prompt.split("\n\nConversation data (JSON):\n", 1)
        [message] = json.loads(payload)
        current = json.loads(message["content"])
        self.assertEqual(set(current), {"question", "studio_directory"})
        self.assertEqual(current["question"], "Where can I start?")
        self.assertIn(["page.blueprint", "#/blueprint"], current["studio_directory"]["locations"])

    def test_temporary_turns_send_the_directory_and_keep_plain_questions_in_history(self) -> None:
        question, follow_up = "Where is Blueprint?", "What can I open next?"
        model = ScriptedModel(["Open Blueprint.", "Open Lab."])
        upstream = self.enterContext(MockChatCompletionsServer([]))
        self.api_settings(upstream)
        with patch.object(web_assistant, "chat_completions", model.http):
            with self.request(CHAT, {"message": question, "mode": "temporary"}) as response:
                done = self.done(self.events(response), "Open Blueprint.")
            self.done(self.ask(follow_up, session_id=done["session_id"]), "Open Lab.")

        first, second = model.requests
        assert isinstance(first, tuple) and isinstance(second, tuple)
        for request, text in ((first, question), (second, follow_up)):
            current = json.loads(request[-1].content or "")
            self.assertEqual(set(current), {"question", "studio_directory"})
            self.assertEqual(current["question"], text)
            self.assertIn(["page.blueprint", "#/blueprint"], current["studio_directory"]["locations"])
        self.assertEqual(second[1].content, question)
        session = self.studio.assistant_sessions.get(done["session_id"])
        assert session is not None
        self.assertEqual(session.mode, "temporary")
        self.assertEqual([message.content for message in session.messages if message.role == "user"], [question, follow_up])


if __name__ == "__main__":
    unittest.main()

"""Studio navigation contracts shared by tool calls and route-only fences."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.assistant_fixtures import WORKSPACE_RUN_IDS, make_workspace_pair, snapshot_side_effects
from vibebaton.assistant import TurnState
from vibebaton.assistant_action_fence import ACTION_FENCE_INFO, FenceStripper
from vibebaton.assistant_tools import ToolContext, ToolResult, call_tool
from vibebaton.assistant_tools_actions import dispatch_fenced_proposal
from vibebaton.config import load_config
from vibebaton.db import StateStore
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec
from vibebaton.studio_locations import format_route


class OpenViewTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo, self.other_repo = make_workspace_pair(root)
        self.running, self.foreign = WORKSPACE_RUN_IDS
        self.store = StateStore(self.repo / ".baton" / "state.sqlite", workspace=self.repo)
        self.failed = self.add_run("failed-run", RunStatus.FAILED)
        self.ready = self.add_run("ready-run", RunStatus.READY_FOR_FINAL_GATE)
        self.completed = self.add_run("completed-run", RunStatus.COMPLETED)
        for run_id, milestone, task in (
            (self.running, "M1", "M1-T01"),
            (self.completed, "M2", "M2-T01"),
        ):
            self.store.register_plan(run_id, PlanDAG("v1.0", "standard", [
                MilestoneSpec(milestone, "Export", tasks=[TaskSpec(task, "Verify invoice export")]),
            ]))
        self.turn = TurnState(self.repo, 1)
        self.context = ToolContext(
            self.store, self.repo, load_config(self.repo / "baton.toml"), {"locale": "en"}, turn=self.turn,
        )

    def add_run(self, run_id: str, status: RunStatus) -> str:
        self.store.create_run(self.repo, self.repo / "README.md", run_id=run_id)
        if status == RunStatus.READY_FOR_FINAL_GATE:
            fx.legacy_sample(self.store, run_id)
        self.store.update_run_status(run_id, status)
        return run_id

    def open_view(self, **arguments: object) -> ToolResult:
        return call_tool("open_view", self.context, arguments)

    def assert_fallback(
        self, arguments: dict[str, object], reason: str, route: str, label: str,
    ) -> None:
        result = self.open_view(**arguments)
        self.assertFalse(result.ok, result.data)
        self.assertEqual(result.data["tool"], "open_view")
        self.assertIn(reason, result.data["reason"])
        self.assertEqual(result.data["fallback_route"], route)
        self.assertEqual(result.data["fallback_label"], label)
        self.assertFalse(self.turn.events)

        # A fallback is directly callable through the same validation path.
        accepted = self.open_view(route=result.data["fallback_route"])
        self.assertTrue(accepted.ok, accepted.data)
        self.assertEqual(self.turn.events.popleft(), ("navigate", {"route": route, "label": label}))
        self.assertFalse(self.turn.events)

    def test_golden_open_view_task_canonicalizes_and_queues_one_event_per_call(self) -> None:
        params = {"runId": self.running, "task": "M1-T01"}
        route = f"#/run/{self.running}/build?task=M1-T01"
        expected = {"route": route, "label": "Build task", "navigate_now": True}
        self.assertEqual(route, format_route("run.build.task", params))
        for arguments in (
            {"location": "run.build.task", "params": params},
            {"route": f"/run/{self.running}/build/?%74ask=%4d1-T01"},
        ):
            with self.subTest(arguments=arguments):
                result = self.open_view(**arguments, navigate_now=True)
                self.assertTrue(result.ok, result.data)
                self.assertEqual(result.data, expected)
                self.assertEqual(list(self.turn.events), [("navigate", expected)])
                self.turn.events.clear()

    def test_route_and_location_agree_on_criterion_term_and_settings_group(self) -> None:
        for location_id, params, route, label in (
            ("run.signoff.criterion", {"runId": self.ready, "criterion": "3"},
             f"#/run/{self.ready}/signoff?criterion=3&section=evidence", "Acceptance criterion"),
            ("overlay.glossary.term", {"page": "page.lab", "term": "gate"},
             "#/lab?term=gate&overlay=glossary", "Glossary term"),
            ("settings.project.roles", {}, "#/settings/project?group=roles", "Roles and models"),
            ("settings.project.roles", {}, "#/settings/roles?group=roles", "Roles and models"),
        ):
            with self.subTest(location=location_id):
                expected = {"route": format_route(location_id, params), "label": label}
                for result in (self.open_view(location=location_id, params=params), self.open_view(route=route)):
                    self.assertTrue(result.ok, result.data)
                    self.assertEqual(result.data, expected)
                self.assertEqual(list(self.turn.events), [("navigate", expected), ("navigate", expected)])
                self.turn.events.clear()

    def test_requires_one_destination_and_string_params_only_with_location(self) -> None:
        for arguments, reason in (
            ({}, "exactly one"),
            ({"route": "#/blueprint", "location": "page.blueprint"}, "exactly one"),
            ({"route": "#/blueprint", "params": {}}, "only with location"),
            ({"route": False}, "Invalid Studio route"),
            ({"location": False}, "location ID"),
            ({"location": "page.blueprint", "params": []}, "string values"),
            ({"location": "page.blueprint", "params": {"group": 1}}, "string values"),
            ({"route": "#/blueprint", "navigate_now": 1}, "boolean"),
            ({"route": "#/blueprint", "label": "Forged"}, "argument"),
        ):
            with self.subTest(arguments=arguments):
                result = self.open_view(**arguments)
                self.assertFalse(result.ok, result.data)
                self.assertIn(reason, result.data["reason"])
                self.assertNotIn("fallback_route", result.data)
        self.assertFalse(self.turn.events)
        self.assertTrue(self.open_view(location="page.blueprint").ok)

    def test_rejects_unrecorded_run_and_falls_back_to_blueprint(self) -> None:
        for run_id in ("missing", self.foreign):
            with self.subTest(run=run_id):
                self.assert_fallback({"route": f"#/run/{run_id}/build?task=M1-T01"},
                                     "not recorded", "#/blueprint", "Blueprint")

    def test_rejects_invalid_run_id_encoding_before_reading_the_store(self) -> None:
        malformed_id = "\ud800"
        with patch("vibebaton.assistant_tools_run._RunEvidenceStore.get_run") as get_run:
            for arguments in (
                {"route": f"#/run/{malformed_id}/build"},
                {"location": "run.build", "params": {"runId": malformed_id}},
            ):
                with self.subTest(arguments=arguments):
                    result = self.open_view(**arguments)
                    self.assertFalse(result.ok, result.data)
                    self.assertIn("malformed runId encoding", result.data["reason"])
                    self.assertFalse(self.turn.events)
            get_run.assert_not_called()

    def test_wrong_stage_falls_back_to_actual_stage_page(self) -> None:
        for run_id, requested, actual, label in (
            (self.running, "signoff", "build", "Build"),
            (self.ready, "build", "signoff", "Sign-off"),
            (self.completed, "build", "signoff", "Sign-off"),
        ):
            with self.subTest(run=run_id):
                self.assert_fallback({"route": f"#/run/{run_id}/{requested}?dock=gates"},
                                     "stage", f"#/run/{run_id}/{actual}", label)

    def test_rejects_tasks_and_milestones_recorded_only_on_another_run(self) -> None:
        build = f"#/run/{self.running}/build"
        self.assert_fallback({"route": f"{build}?task=M2-T01&dock=gates"}, "task", build, "Build")
        self.assert_fallback(
            {"location": "run.build.milestone", "params": {"runId": self.running, "milestone": "M2"}},
            "milestone", build, "Build",
        )
        signoff = f"#/run/{self.completed}/signoff"
        self.assert_fallback({"route": f"{signoff}?task=M1-T01"}, "task", signoff, "Sign-off")
        self.assertTrue(self.open_view(route=f"{build}?milestone=M1").ok)

    def test_failure_panel_requires_failed_status_and_decision_is_valid_on_failed_run(self) -> None:
        build = f"#/run/{self.running}/build"
        self.assert_fallback({"route": f"{build}?panel=failure"}, "FAILED", build, "Build")
        for run_id, panel in ((self.failed, "failure"), (self.failed, "decision"), (self.running, "decision")):
            with self.subTest(run=run_id, panel=panel):
                route = f"#/run/{run_id}/build?panel={panel}"
                result = self.open_view(route=route)
                self.assertTrue(result.ok, result.data)
                self.assertEqual(result.data["route"], route)

    def test_invalid_term_or_criterion_falls_back_to_the_registered_parent(self) -> None:
        for arguments in (
            {"route": "#/lab?overlay=glossary&term=missing"},
            {"location": "overlay.glossary.term", "params": {"page": "page.lab", "term": "missing"}},
        ):
            with self.subTest(arguments=arguments):
                self.assert_fallback(arguments, "term", "#/lab?overlay=glossary", "Glossary")
        matrix = f"#/run/{self.ready}/signoff?section=evidence"
        self.assert_fallback({"route": f"{matrix}&criterion=1000"}, "criterion", matrix, "Evidence matrix")

    def test_rejects_never_and_link_only_locations(self) -> None:
        self.assert_fallback({"location": "settings.project.diagnosis-confirm"}, "never", "#/settings/workflow", "Workflow")
        self.assert_fallback(
            {"location": "run.build.failure.retry-confirm", "params": {"runId": self.failed}},
            "never", f"#/run/{self.failed}/build", "Build",
        )
        self.assert_fallback({"route": "#/settings/data?dialog=reset-confirm"},
                             "dialog", "#/settings/data", "System")
        for arguments in (
            {"route": "#recipe=eyJ2IjoxfQ"},
            {"location": "page.lab.recipe", "params": {"recipeHash": "#recipe=eyJ2IjoxfQ"}},
        ):
            with self.subTest(arguments=arguments):
                self.assert_fallback(arguments, "link_only", "#/lab", "Lab")

    def test_rejects_model_workspace_in_both_spellings(self) -> None:
        build = f"#/run/{self.running}/build"
        for arguments, fallback, label in (
            ({"route": f"{build}?work%73pace=other"}, build, "Build"),
            ({"route": f"{build}?workspace="}, build, "Build"),
            ({"location": "run.build", "params": {"runId": self.running, "workspace": "other"}}, build, "Build"),
            ({"location": "run.build.task", "params": {
                "runId": self.running, "task": "M1-T01", "workspace": "other",
            }}, build, "Build"),
            ({"route": "#/blueprint?workspace=other"}, "#/blueprint", "Blueprint"),
        ):
            with self.subTest(arguments=arguments):
                self.assert_fallback(arguments, "workspace", fallback, label)

    def test_dialogs_drop_navigate_now_and_report_it_only_in_tool_result(self) -> None:
        for arguments, route, label in (
            ({"location": "settings.data.pricing"}, "#/settings/workflow?dialog=pricing", "Model pricing"),
            ({"route": f"#/run/{self.running}/build?overlay=briefing&dock=gates"},
             f"#/run/{self.running}/build?dock=gates&overlay=briefing", "Morning briefing"),
        ):
            with self.subTest(arguments=arguments):
                event = {"route": route, "label": label}
                result = self.open_view(**arguments, navigate_now=True)
                self.assertTrue(result.ok, result.data)
                self.assertEqual(result.data, {**event, "navigate_now_ignored": "dialog"})
                self.assertEqual(self.turn.events.popleft(), ("navigate", event))
                self.assertEqual(self.open_view(**arguments).data, event)
                self.assertEqual(self.turn.events.popleft(), ("navigate", event))

    def test_navigate_now_is_preserved_for_non_dialogs(self) -> None:
        for route in ("#/blueprint", "#/blueprint?overlay=glossary&term=gate",
                      f"#/run/{self.running}/build?dock=gates", "#/settings/project?group=roles"):
            for flag in (True, False):
                with self.subTest(route=route, navigate_now=flag):
                    result = self.open_view(route=route, navigate_now=flag)
                    self.assertTrue(result.ok, result.data)
                    self.assertIs(result.data["navigate_now"], flag)
                    self.assertNotIn("navigate_now_ignored", result.data)
                    self.assertEqual(self.turn.events.popleft(), ("navigate", result.data))

    def test_fence_falls_back_to_a_link_and_keeps_the_hint_for_unknown_pages(self) -> None:
        build = f"#/run/{self.running}/build"
        self.context.view["locale"] = "zh"
        stripper = FenceStripper()
        block = json.dumps({"open_view": f"{build}?task=missing", "navigate_now": True})
        self.assertEqual(stripper.feed(f"```{ACTION_FENCE_INFO}\n{block}\n```\n"), "")
        self.assertEqual(stripper.malformed, 0)
        [proposal] = stripper.blocks()
        self.assertTrue(dispatch_fenced_proposal(self.context, proposal))
        self.assertEqual(list(self.turn.events), [("navigate", {"route": build, "label": "施工"})])
        self.turn.events.clear()

        self.assertFalse(dispatch_fenced_proposal(self.context, {"open_view": "#/settings/unknown"}))
        self.assertFalse(self.turn.events)

    def test_validation_and_fence_leave_workspace_and_executor_lock_untouched(self) -> None:
        build = f"#/run/{self.running}/build"
        lock_token = self.store.claim_run_execution(self.running)
        before = snapshot_side_effects(self.repo), snapshot_side_effects(self.other_repo)
        with patch("vibebaton.db._is_lock_token_alive", return_value=False) as lock_probe:
            self.assertTrue(self.open_view(route=f"{build}?task=M1-T01").ok)
            self.assertFalse(self.open_view(route=f"{build}?panel=failure").ok)
            self.assertTrue(dispatch_fenced_proposal(self.context, {"open_view": f"{build}?milestone=missing"}))
            lock_probe.assert_not_called()
        self.assertEqual((snapshot_side_effects(self.repo), snapshot_side_effects(self.other_repo)), before)
        with closing(sqlite3.connect(self.store.db_path)) as connection:
            self.assertEqual(connection.execute("SELECT run_id, token FROM run_execution_locks").fetchall(),
                             [(self.running, lock_token)])


if __name__ == "__main__":
    unittest.main()

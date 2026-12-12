"""Phase 25 M2: a launch may ask the run to stop once its plan exists, before the first task.

The stop is a ``plan_signoff`` decision opened at most once per run. It is a launch option, not an
approval gate, so the approval presets and gates do not change.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import test_engine_lean_flow as lean_tests
from tests import test_guided_lineage_api as lineage_tests
from tests import test_node_models_engine as node_tests
from tests.lineage_fixtures import LineageFixture
from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase
from vibebaton.approval_policy import ALLOWED_APPROVAL_GATES, APPROVAL_PRESETS
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunStatus

PROMPT = "The plan is ready: 2 milestones, 3 tasks. Adjust node models if needed, then confirm to start."


def plan_signoffs(store: Any, run_id: str) -> list[dict[str, Any]]:
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM run_decisions WHERE run_id = ? AND decision_kind = 'plan_signoff'", (run_id,),
        ).fetchall()
    return [dict(row) for row in rows]


class PlanSignoffEngineTests(node_tests.NodeModelEngineCase):
    """The planner writes the fixture plan; nothing else changes in the Phase 25 engine fixture."""

    def setUp(self) -> None:
        super().setUp()
        self.replies["tactical_planner", ""] = [CLIResult("ok", 0, json.dumps(self.plan.to_dict()), "", 0, [])]

    def choose_pause(self, value: object = True) -> None:
        self.store.log_event(self.run_id, "guided_launch_selection", payload={"pause_after_plan": value})

    def restart_engine(self) -> None:
        self.calls.clear()
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)

    async def test_the_run_waits_with_its_plan_and_starts_with_the_chosen_models(self) -> None:
        self.choose_pause()
        await self.execute(RunStatus.WAITING_HUMAN)

        run = self.store.get_run(self.run_id)
        self.assertEqual(Path(run["plan_path"]).name, "01_PLAN.dag.json")
        self.assertTrue(Path(run["plan_path"]).is_file())
        self.assertEqual(run["human_prompt"], PROMPT)
        self.assertEqual([call.role for call in self.calls], ["tactical_planner"])
        self.assertEqual({task["status"] for task in self.store.get_tasks(self.run_id)}, {"PENDING"})
        self.assertEqual(self.of_kind("task_allocated"), [])
        [decision] = self.store.list_open_decisions(self.run_id)
        self.assertEqual((decision["decision_kind"], decision["milestone_id"], decision["task_id"]),
                         ("plan_signoff", None, None))
        [waiting] = self.of_kind("waiting_human_decision")
        self.assertEqual(waiting["message"], PROMPT)
        [attention] = self.of_kind("human_attention_required")
        self.assertEqual(json.loads(attention["payload_json"])["decision_kind"], "plan_signoff")

        models = {"execute_model": node_tests.MANUAL, "review_model": None}
        self.assertEqual(self.store.record_node_models(self.run_id, "task", "M1-T1", models, message="Chosen"), "recorded")
        self.assertEqual(
            self.store.record_node_models(self.run_id, "milestone", "M1", {"review_model": "selected:reviewer",
                                                                          "fix_model": None}, message="Chosen"),
            "recorded",
        )
        result = self.store.resolve_decision(self.run_id, "approve", decision_id=decision["decision_id"])
        self.assertEqual((result["run_status"], result["should_start_daemon"]), ("RUNNING", True))
        self.restart_engine()
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.targets("M1-T1"), [("bulk_worker", node_tests.MANUAL)])
        self.assertEqual([call.target for call in self.calls if call.role == "milestone_reviewer"][0], "selected:reviewer")
        self.assertEqual(len(plan_signoffs(self.store, self.run_id)), 1)
        self.assertEqual(self.of_kind("waiting_human_decision"), [waiting])

    async def test_a_run_with_a_supplied_plan_also_waits(self) -> None:
        self.use_plan()
        self.choose_pause()
        await self.execute(RunStatus.WAITING_HUMAN)
        self.assertEqual(self.calls, [])
        [decision] = self.store.list_open_decisions(self.run_id)
        self.assertEqual(decision["decision_kind"], "plan_signoff")

    async def test_a_rejected_plan_pauses_and_resuming_starts_without_asking_again(self) -> None:
        self.choose_pause()
        await self.execute(RunStatus.WAITING_HUMAN)
        self.assertEqual(self.store.resolve_decision(self.run_id, "reject")["run_status"], "PAUSED")
        self.assertEqual(self.store.get_run(self.run_id)["status"], "PAUSED")

        self.restart_engine()
        await self.resume()
        self.assertEqual([call.task_id for call in self.calls if call.task_id], ["M1-T1", "M1-T2", "M2-T1"])
        self.assertEqual(len(plan_signoffs(self.store, self.run_id)), 1)
        self.assertEqual(len(self.of_kind("waiting_human_decision")), 1)

    async def test_a_pause_that_arrives_at_the_pause_point_opens_nothing(self) -> None:
        self.choose_pause()
        wait = self.store.wait_for_plan_signoff

        def pause_first(run_id: str, prompt: str) -> str:
            self.store.pause_run(run_id)
            return wait(run_id, prompt)

        with patch.object(self.store, "wait_for_plan_signoff", side_effect=pause_first) as waited:
            await self.execute(RunStatus.PAUSED)
        waited.assert_called_once()
        self.assertEqual(plan_signoffs(self.store, self.run_id), [])
        self.assertEqual([call.role for call in self.calls], ["tactical_planner"])
        self.assertEqual(self.of_kind("task_allocated"), [])
        self.assertEqual({task["status"] for task in self.store.get_tasks(self.run_id)}, {"PENDING"})
        # The engine returned at the pause point: no milestone was started.
        self.assertEqual({milestone["status"] for milestone in self.store.get_milestones(self.run_id)}, {"PENDING"})

    async def test_a_run_launched_with_false_never_asks(self) -> None:
        self.choose_pause(False)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(plan_signoffs(self.store, self.run_id), [])
        self.assertEqual(self.of_kind("waiting_human_decision"), [])

    async def test_a_run_launched_without_the_option_never_asks(self) -> None:
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(plan_signoffs(self.store, self.run_id), [])
        self.assertEqual(self.of_kind("waiting_human_decision"), [])


class LeanFlowPauseTests(unittest.IsolatedAsyncioTestCase):
    # Borrow the lean-flow fixture without inheriting (and rerunning) its tests.
    setUp = lean_tests.LeanFlowTests.setUp
    invoke = lean_tests.LeanFlowTests.invoke
    launch = lean_tests.LeanFlowTests.launch

    async def test_a_lean_run_also_waits_after_its_plan(self) -> None:
        run_id = self.launch(pause_after_plan=True)
        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)
        self.assertEqual(self.calls, [])
        flows = [json.loads(e["payload_json"])["flow"] for e in self.store.get_events(run_id, limit=-1)
                 if e["kind"] == "plan_flow_selected"]
        self.assertEqual(flows, ["lean"])
        [decision] = self.store.list_open_decisions(run_id)
        self.assertEqual(decision["decision_kind"], "plan_signoff")
        self.assertEqual(
            self.store.get_run(run_id)["human_prompt"],
            "The plan is ready: 1 milestone, 1 task. Adjust node models if needed, then confirm to start.",
        )

        self.store.resolve_decision(run_id, "approve")
        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(self.calls, [("critical_executor", "T1_exec_1"), ("milestone_reviewer", "milestone_M1_review_r0")])


class PlanSignoffStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = self.enterContext(LineageFixture())
        self.store = fixture.open_db()
        rfc = fixture.root / "rfc.md"
        rfc.write_text("# Plan signoff\n", encoding="utf-8")
        self.run_id = self.store.create_run(fixture.repo, rfc)
        self.store.update_run_status(self.run_id, RunStatus.RUNNING)

    def state(self) -> tuple[Any, ...]:
        return self.store.get_run(self.run_id), self.store.get_events(self.run_id, limit=-1), plan_signoffs(
            self.store, self.run_id,
        )

    def test_it_opens_once_and_then_reports_the_decision_as_made(self) -> None:
        self.assertEqual(self.store.wait_for_plan_signoff(self.run_id, "Ready."), "opened")
        self.assertEqual(self.store.get_run(self.run_id)["status"], "WAITING_HUMAN")
        before = self.state()
        self.assertEqual(self.store.wait_for_plan_signoff(self.run_id, "Ready."), "decided")
        self.assertEqual(self.state(), before)
        self.store.resolve_decision(self.run_id, "approve")
        self.assertEqual(self.store.wait_for_plan_signoff(self.run_id, "Ready."), "decided")
        self.assertEqual(len(plan_signoffs(self.store, self.run_id)), 1)

    def test_a_paused_or_stopping_run_cannot_wait(self) -> None:
        with self.store._connect() as conn:
            conn.execute("INSERT INTO run_stop_requests (run_id, had_executor) VALUES (?, 1)", (self.run_id,))
        before = self.state()
        self.assertEqual(self.store.wait_for_plan_signoff(self.run_id, "Ready."), "cannot_wait")
        self.assertEqual(self.state(), before)
        with self.store._connect() as conn:
            conn.execute("DELETE FROM run_stop_requests WHERE run_id = ?", (self.run_id,))
        self.store.pause_run(self.run_id)
        before = self.state()
        self.assertEqual(self.store.wait_for_plan_signoff(self.run_id, "Ready."), "cannot_wait")
        self.assertEqual(self.state(), before)

    def test_it_is_not_an_approval_gate_and_has_no_same_kind_approval(self) -> None:
        self.assertNotIn("plan_signoff", ALLOWED_APPROVAL_GATES)
        self.assertFalse(any("plan_signoff" in gates for gates in APPROVAL_PRESETS.values()))
        self.store.wait_for_plan_signoff(self.run_id, "Ready.")
        for options in ({"auto_approve_same_kind": True}, {"source": "policy_apply"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.store.resolve_decision(self.run_id, "approve", **options)
        self.assertEqual(len(self.store.list_open_decisions(self.run_id)), 1)


class PauseAfterPlanLaunchTests(GuidedApiTestCase):
    commit_run = lineage_tests.TestGuidedLineageApi.commit_run
    revise = lineage_tests.TestGuidedLineageApi.revise

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())

    def launch(self, **options: Any) -> str:
        status, body = self._post("/api/runs/start", {"rfc_markdown": "# RFC\n\nImplement the change.\n", **options})
        self.assertEqual(status, 201, body)
        return body["run_id"]

    def selection(self, run_id: str) -> dict[str, Any]:
        [event] = [e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == "guided_launch_selection"]
        return json.loads(event["payload_json"])

    def test_pause_after_plan_must_be_a_boolean(self) -> None:
        for value in ("true", 1, None, [True]):
            with self.subTest(value=value):
                status, body = self._post("/api/runs/start", {"rfc_markdown": "# RFC\n", "pause_after_plan": value})
                self.assertEqual(status, 400, body)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.spawn_calls, [])

    def test_only_true_is_saved_and_no_lineup_is_needed(self) -> None:
        for value, saved in ((True, True), (False, None), (None, None)):
            with self.subTest(value=value):
                run_id = self.launch(**({} if value is None else {"pause_after_plan": value}))
                selection = self.selection(run_id)
                self.assertNotIn("lineup", selection)
                self.assertIs(selection.get("pause_after_plan"), saved)
                self.assertEqual("pause_after_plan" in selection, saved is not None)
                self.store.update_run_status(run_id, RunStatus.FAILED)  # free the repository for the next launch

    def test_a_revision_keeps_the_parent_choice_without_a_lineup(self) -> None:
        parent = self.launch(pause_after_plan=True)
        self.commit_run(parent, "first.txt", "B\n")
        child = self.revise(parent)
        self.assertNotIn("lineup", self.selection(child))
        self.assertIs(self.selection(child)["pause_after_plan"], True)

    def test_a_revision_of_a_run_without_the_choice_has_none(self) -> None:
        parent = self.launch()
        self.commit_run(parent, "first.txt", "B\n")
        self.assertNotIn("pause_after_plan", self.selection(self.revise(parent)))


if __name__ == "__main__":
    unittest.main()

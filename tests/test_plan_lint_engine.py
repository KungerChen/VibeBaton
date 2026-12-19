"""The engine records plan diagnostics before dispatch without gating execution."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from tests.test_engine_lean_flow import PLANNED, RFC, ROLES, ok
from vibebaton import plan_lint
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, ProviderConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import PlanDAG, RunStatus


VERIFY_PATH = "tests/verify_greeting.py"
VERIFY_CMD = f'"{sys.executable}" {VERIFY_PATH}'


class PlanLintEngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.fixture = LineageFixture()
        self.addCleanup(self.fixture.cleanup)
        baton = self.fixture.repo / ".baton"
        baton.mkdir()
        self.rfc = baton / "00_RFC.md"
        self.rfc.write_text(RFC, encoding="utf-8")
        config = self.fixture.root / "config.json"
        config.write_text(json.dumps({
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"fake": {"command": [sys.executable, "-c", "pass", "--model", "{model}"]}},
            "roles": {role: {"provider": "fake", "model": "fake-model"} for role in ROLES},
        }), encoding="utf-8")
        self.store = StateStore(baton / "state.sqlite")
        self.engine = OrchestrationEngine(self.fixture.repo, HotReloadConfig(config), self.store)
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))
        self.enterContext(patch("vibebaton.engine.run_provider_cli", side_effect=self._run_cli))

    async def _run_cli(
        self, _provider: ProviderConfig, *, workdir: Path, extra_env: dict[str, str], **_kwargs: object,
    ) -> CLIResult:
        role = extra_env["VIBEBATON_ROLE"]
        if role == "tactical_planner":
            return ok(json.dumps(PLANNED))
        if role in ("critical_executor", "bulk_worker"):
            (workdir / "greeting.txt").write_text("Hello!\n", encoding="utf-8")
            return ok("done")
        return ok(fx.pass_review(_kwargs["prompt"], "OK"))

    def _write_plan(self, plan: PlanDAG) -> Path:
        path = self.fixture.root / "plan.json"
        path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        return path

    def _events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.store.get_events(run_id, limit=-1) if event["kind"] == kind]

    async def _run_and_check_report(
        self, run_id: str, *, generated: bool, used_planner: bool,
    ) -> dict[str, Any]:
        status = await self.engine.execute_run(run_id)
        run = self.store.get_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, run["summary"])
        reports = self._events(run_id, "plan_lint_reported")
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["actor"], "engine")
        (registered,) = self._events(run_id, "plan_registered")
        self.assertLess(registered["id"], report["id"])
        generated_events = self._events(run_id, "plan_generated")
        self.assertEqual(len(generated_events), int(generated))
        if generated:
            self.assertLess(generated_events[0]["id"], report["id"])
        invocations = self._events(run_id, "role_invoked")
        self.assertEqual(sum(event["actor"].startswith("tactical_planner:") for event in invocations), int(used_planner))
        first_task_call = next(event for event in invocations if event["task_id"] is not None)
        self.assertLess(report["id"], first_task_call["id"])
        payload = json.loads(report["payload_json"])
        saved = PlanDAG.from_dict(json.loads(Path(run["plan_path"]).read_text(encoding="utf-8")))
        self.assertEqual(payload["plan_sha256"], plan_lint.plan_sha256(saved))
        return payload

    async def test_planner_reports_against_the_frozen_rfc_and_confirmed_bindings(self) -> None:
        run_id = self.engine.create_run(self.rfc)
        self.rfc.write_text("# Edited after launch\n", encoding="utf-8")
        self.store.log_event(run_id, "criterion_binding_confirmed", payload={
            "criterion_index": 1, "criterion_text": "greeting.txt is committed.",
            "gate_commands": ["git ls-files --error-unmatch greeting.txt"], "source": "human_confirmed",
        })

        report = await self._run_and_check_report(run_id, generated=True, used_planner=True)

        self.assertEqual(report["counts"], {"warning": 1, "info": 0, "undetermined": 0})
        self.assertEqual([(row["check"], row["criterion_id"], row["subjects"]) for row in report["findings"]], [
            ("criterion_unscheduled", "AC-1", ["git ls-files --error-unmatch greeting.txt"]),
        ])

    async def test_lean_plan_reports_with_the_empty_scope_exemption(self) -> None:
        run_id = self.engine.create_run(self.rfc, guided_launch_selection={"lineup": {"size": "small"}})
        self.store.log_event(run_id, "plan_flow_selected", payload={"flow": "full"})

        report = await self._run_and_check_report(run_id, generated=True, used_planner=False)

        self.assertEqual(report["counts"], {"warning": 0, "info": 1, "undetermined": 0})

    async def test_presupplied_plan_reports_before_dispatch(self) -> None:
        path = self._write_plan(PlanDAG.from_dict(PLANNED))
        run_id = self.engine.create_run(self.rfc, plan_path=path)

        await self._run_and_check_report(run_id, generated=False, used_planner=False)

    async def test_resume_only_writes_another_report_after_a_plan_edit(self) -> None:
        self.fixture.add_commit(VERIFY_PATH, "from pathlib import Path\nassert Path('greeting.txt').is_file()\n",
                                "Add the greeting verification script")
        plan = PlanDAG.from_dict(PLANNED)
        task = plan.milestones[0].tasks[0]
        task.verify_cmd = VERIFY_CMD
        path = self._write_plan(plan)
        run_id = self.engine.create_run(self.rfc, plan_path=path)
        before = await self._run_and_check_report(run_id, generated=False, used_planner=False)
        self.assertEqual([row["subjects"] for row in before["findings"] if row["check"] == "verify_scope"],
                         [[VERIFY_PATH]])

        self.store.pause_run(run_id)
        self.assertEqual(await self.engine.resume_run(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(len(self._events(run_id, "plan_lint_reported")), 1)

        self.store.pause_run(run_id)
        task.allowed_paths.append(VERIFY_PATH)
        self._write_plan(plan)
        self.assertEqual(await self.engine.resume_run(run_id), RunStatus.READY_FOR_FINAL_GATE)

        reports = self._events(run_id, "plan_lint_reported")
        self.assertEqual(len(reports), 2)
        after = json.loads(reports[-1]["payload_json"])
        self.assertNotEqual(after["plan_sha256"], before["plan_sha256"])
        self.assertEqual(after["plan_sha256"], plan_lint.plan_sha256(plan))
        self.assertEqual(after["findings"], [row for row in before["findings"] if row["check"] != "verify_scope"])
        self.assertEqual(len(self._events(run_id, "plan_registered")), 1)
        self.assertEqual(self._events(run_id, "plan_lint_failed"), [])

    async def test_lint_exception_is_reported_and_the_milestone_still_passes(self) -> None:
        run_id = self.engine.create_run(self.rfc)
        error = "lint error " * 100
        with patch.object(plan_lint, "lint_plan", side_effect=RuntimeError(error)) as lint:
            status = await self.engine.execute_run(run_id)

        lint.assert_called_once()
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.store.get_milestones(run_id)[0]["status"], "PASSED")
        self.assertEqual(self._events(run_id, "plan_lint_reported"), [])
        failures = self._events(run_id, "plan_lint_failed")
        self.assertEqual(len(failures), 1)
        failure = failures[0]
        self.assertEqual((failure["actor"], failure["message"]), ("engine", error[:500]))
        first_task_call = next(event for event in self._events(run_id, "role_invoked") if event["task_id"] is not None)
        self.assertLess(failure["id"], first_task_call["id"])

    def test_input_exception_is_reported(self) -> None:
        plan = PlanDAG.from_dict(PLANNED)
        run_id = self.engine.create_run(self.rfc, plan_path=self._write_plan(plan))
        self.store.register_plan(run_id, plan)
        with patch.object(Path, "open", side_effect=PermissionError("snapshot read failed")):
            self.engine._lint_registered_plan(run_id, plan)

        self.assertEqual(self._events(run_id, "plan_lint_reported"), [])
        failures = self._events(run_id, "plan_lint_failed")
        self.assertEqual([(event["actor"], event["message"]) for event in failures], [
            ("engine", "snapshot read failed"),
        ])

    def test_lint_only_appends_the_report_event(self) -> None:
        plan = PlanDAG.from_dict(PLANNED)
        plan.milestones[0].tasks[0].verify_cmd = VERIFY_CMD
        path = self._write_plan(plan)
        run_id = self.engine.create_run(self.rfc, plan_path=path)
        self.store.register_plan(run_id, plan)
        self.store.update_run_status(run_id, RunStatus.RUNNING)
        self.store.log_event(run_id, "limits_in_force", payload={"max_invocations": 2})
        status_before = self.store.get_run(run_id)["status"]
        milestones_before = self.store.get_milestones(run_id)
        tasks_before = self.store.get_tasks(run_id)
        events_before = self.store.get_events(run_id, limit=-1)
        bytes_before, mtime_before = path.read_bytes(), path.stat().st_mtime_ns

        with (
            patch("vibebaton.gates.run_gate_command") as gate,
            patch("asyncio.create_subprocess_exec") as async_exec,
            patch("asyncio.create_subprocess_shell") as async_shell,
            patch("subprocess.Popen") as popen,
            patch.object(self.engine, "_emit_attention") as notify,
        ):
            self.engine._lint_registered_plan(run_id, plan)

        for call in (gate, async_exec, async_shell, popen, notify):
            call.assert_not_called()
        self.assertEqual(self.store.get_run(run_id)["status"], status_before)
        self.assertEqual(self.store.get_milestones(run_id), milestones_before)
        self.assertEqual(self.store.get_tasks(run_id), tasks_before)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (bytes_before, mtime_before))
        events_after = self.store.get_events(run_id, limit=-1)
        self.assertEqual([event["kind"] for event in events_after[len(events_before):]], ["plan_lint_reported"])
        self.assertEqual(compute_run_limit_state(events_after), compute_run_limit_state(events_before))

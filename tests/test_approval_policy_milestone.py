"""DeskPilot acceptance examples for milestone integration and amendment recovery."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import (
    DESKPILOT_ADAPTER,
    DESKPILOT_CASE,
    DESKPILOT_WORKBOOK,
    deskpilot_plan,
    events_of_kind,
    fixture_git,
    make_deskpilot_repo,
    stub_executor,
    stub_reviewer,
)
from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.gates import GateSuiteResult
from vibebaton.notifier import AttentionNotifier
from vibebaton.schemas import RunStatus, TaskStatus


_TASK = "M1-T05"
_MILESTONE = "M1"
_CASE = json.dumps({"worksheet_names": ["Summary"], "calculation_mode": "auto"}) + "\n"
_WORKBOOK_ARGS = ("-m", "scripts.verify_workbook", DESKPILOT_WORKBOOK, DESKPILOT_CASE)
_WORKBOOK_GATE = f'"{sys.executable}" {" ".join(_WORKBOOK_ARGS)}'
_PASS = {"verdict": "PASS", "summary": "The checked requirements are satisfied."}
_AMENDMENT = {"verdict": "PLAN_AMENDMENT", "summary": "The workbook-level assertion needs a correction."}
_MISSING_BEHAVIOR = "Reject a workbook with an unexpected calculation mode."
_VERIFICATION_HINT = "Use the manual calculation workbook with the case expecting auto mode."
_DEFERRED = {
    "criterion_ref": "2",
    "missing_behavior": _MISSING_BEHAVIOR,
    "suggested_paths": [DESKPILOT_ADAPTER],
    "verification_hint": _VERIFICATION_HINT,
}
_SCOPED_PASS = {**_PASS, "deferred_items": [_DEFERRED]}


class DeskPilotMilestoneTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_deskpilot_repo(tmp)
        self.config = self.repo / ".baton" / "baton.toml"
        self.rfc = self.repo / ".baton" / "00_RFC.md"
        self.plan_path = self.repo / ".baton" / "plan.json"
        self.toast = Mock()
        self.webhook = Mock()
        self.notifier = AttentionNotifier(toast_runner=self.toast, http_sender=self.webhook, platform="win32")
        self.config.write_text(self.config.read_text(encoding="utf-8").replace(
            "[notifications]\nenabled = false",
            '[notifications]\nenabled = true\ndesktop_toast = true\nterminal_bell = false\n'
            'webhook_url = "https://notifications.example.invalid/deskpilot"\non_ready_for_final_gate = false',
        ), encoding="utf-8")
        self.open_engine()
        self.worker = stub_executor({DESKPILOT_CASE: _CASE})
        self.roles: dict[str, Callable[..., Awaitable[tuple[CLIResult, str]]]] = {
            "bulk_worker": self.worker, "micro_orchestrator": stub_reviewer(_PASS),
        }

    def open_engine(self) -> None:
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store, notifier=self.notifier)

    def start(self, *, preset: str = "smart_guard", quota: int = 2, defer: bool = False) -> str:
        self.config.write_text(self.config.read_text(encoding="utf-8").replace(
            "[policies]\n", f"[policies]\nmax_review_rejects = {quota}\n",
        ), encoding="utf-8")
        plan = deskpilot_plan()
        milestone, = plan.milestones
        task_gate = milestone.tasks[0].verify_cmd
        assert task_gate is not None
        milestone.gate_commands = [_WORKBOOK_GATE if defer else task_gate]
        if defer:
            self.roles["micro_orchestrator"] = stub_reviewer(_AMENDMENT, _SCOPED_PASS)
        self.plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        # DeskPilot scripts the original milestone verdict and checks the original round identifiers.
        run_id = self.engine.create_run(
            self.rfc, plan_path=self.plan_path, approval_policy=resolve_launch_policy("overnight", preset, ()),
        )
        return fx.legacy_sample(self.store, run_id)

    async def execute(self, run_id: str, *, resume: bool = False) -> RunStatus:
        async def invoke(*, role_name: str, **kwargs: object) -> tuple[CLIResult, str]:
            return await self.roles[role_name](**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            return await (self.engine.resume_run(run_id) if resume else self.engine.execute_run(run_id))

    def events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return events_of_kind(self.store, run_id, kind)

    def milestone(self, run_id: str) -> dict[str, Any]:
        row, = self.store.get_milestones(run_id)
        return row

    def gate_receipts(self, run_id: str) -> list[dict[str, Any]]:
        return [event for event in self.events(run_id, "gate_receipt") if event["payload"]["scope"] == "milestone"]

    def adapter_fix(self) -> dict[str, str]:
        fixture = Path(__file__).parent / "fixtures" / "approval_policy" / "deskpilot" / "integration"
        return {DESKPILOT_ADAPTER: (fixture / "ooxml_adapter.py").read_text(encoding="utf-8")}

    async def test_round_zero_integrates_and_closes_deferral_with_zero_regular_quota(self) -> None:
        run_id = self.start(quota=0, defer=True)
        specialist = stub_executor(self.adapter_fix())

        async def integrate(*, prompt: str, workdir: Path, **kwargs: object) -> tuple[CLIResult, str]:
            deferred, = self.store.open_scope_deferrals(run_id, _MILESTONE)
            started, = self.events(run_id, "scope_deferred_fix_started")
            self.assertEqual(started["payload"]["deferral_ids"], [deferred["deferral_id"]])
            self.assertEqual(self.gate_receipts(run_id), [])
            for text in (_TASK, _MISSING_BEHAVIOR, DESKPILOT_ADAPTER, _VERIFICATION_HINT):
                self.assertIn(text, prompt)
            before = subprocess.run([sys.executable, *_WORKBOOK_ARGS], cwd=workdir, capture_output=True, text=True)
            self.assertEqual(before.returncode, 1, before.stderr)
            self.assertIn("Adapter accepted an unexpected workbook calculation mode.", before.stderr)
            return await specialist(prompt=prompt, workdir=workdir, **kwargs)

        async def review(*, prompt: str, **kwargs: object) -> tuple[CLIResult, str]:
            deferred, = self.store.open_scope_deferrals(run_id, _MILESTONE)
            deferral_id = deferred["deferral_id"]
            gate, = self.gate_receipts(run_id)
            finished, = self.events(run_id, "scope_deferred_fix_finished")
            self.assertLess(finished["id"], gate["id"])
            self.assertEqual(gate["payload"]["exit_code"], 0)
            self.assertIn(deferral_id, prompt)
            self.assertIn("resolved_deferral_ids", prompt)
            return await stub_reviewer({
                **_PASS,
                "summary": f"{deferral_id}: the adapter checks calcMode and the workbook gate passes.",
                "resolved_deferral_ids": [deferral_id],
            })(prompt=prompt, **kwargs)

        self.roles.update(critical_executor=integrate, milestone_reviewer=review)
        status = await self.execute(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        specialist.assert_awaited_once()
        self.assertEqual(self.events(run_id, "milestone_fix_round"), [])
        deferred, = self.events(run_id, "scope_deferred")
        resolved, = self.events(run_id, "scope_deferred_resolved")
        self.assertEqual(resolved["actor"], "engine")
        self.assertEqual(resolved["payload"], {
            "deferral_ids": [deferred["payload"]["deferral_id"]],
            "milestone_commit_sha": fixture_git(self.repo, "rev-parse", self.milestone(run_id)["branch_name"]),
        })
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [])
        self.assertEqual(self.milestone(run_id)["status"], TaskStatus.PASSED)
        passed, = self.events(run_id, "milestone_passed")
        self.assertLess(resolved["id"], passed["id"])
        self.assertEqual(self.events(run_id, "human_decision"), [])
        self.toast.assert_not_called()
        self.webhook.assert_not_called()

    async def test_milestone_without_deferrals_runs_no_round_zero(self) -> None:
        run_id = self.start()
        specialist = stub_executor({})
        self.roles.update(critical_executor=specialist, milestone_reviewer=stub_reviewer(_PASS))
        self.assertEqual(await self.execute(run_id), RunStatus.READY_FOR_FINAL_GATE)
        specialist.assert_not_awaited()
        self.assertEqual(self.events(run_id, "scope_deferred_fix_started"), [])
        self.assertEqual(self.events(run_id, "scope_deferred_resolved"), [])
        gate, = self.gate_receipts(run_id)
        self.assertEqual(gate["payload"]["exit_code"], 0)

    async def test_pass_without_confirmation_keeps_the_deferral_open(self) -> None:
        run_id = self.start(quota=0, defer=True)
        reviewer = stub_reviewer(_PASS)
        self.roles.update(critical_executor=stub_executor(self.adapter_fix()), milestone_reviewer=reviewer)
        self.assertNotEqual(await self.execute(run_id), RunStatus.READY_FOR_FINAL_GATE)
        reviewer.assert_awaited_once()
        self.assertNotEqual(self.milestone(run_id)["status"], TaskStatus.PASSED)
        self.assertEqual(len(self.store.open_scope_deferrals(run_id, _MILESTONE)), 1)
        self.assertEqual(self.events(run_id, "scope_deferred_resolved"), [])

    async def test_failed_workbook_gate_keeps_the_deferral_open(self) -> None:
        run_id = self.start(quota=0, defer=True)
        specialist = stub_executor({})
        reviewer = stub_reviewer(_PASS)
        self.roles.update(critical_executor=specialist, milestone_reviewer=reviewer)
        self.assertEqual(await self.execute(run_id), RunStatus.FAILED)
        specialist.assert_awaited_once()
        reviewer.assert_not_awaited()
        gate, = self.gate_receipts(run_id)
        self.assertEqual(gate["payload"]["exit_code"], 1)
        self.assertEqual(len(self.store.open_scope_deferrals(run_id, _MILESTONE)), 1)
        self.assertEqual(self.events(run_id, "scope_deferred_resolved"), [])

    async def test_restarts_keep_the_deferral_and_do_not_repeat_round_zero(self) -> None:
        run_id = self.start(quota=0, defer=True)

        async def interrupt(**kwargs: object) -> tuple[CLIResult, str]:
            raise asyncio.CancelledError()

        with patch.object(self.engine, "_run_milestone_gate_and_review", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.execute(run_id)
        deferred, = self.store.open_scope_deferrals(run_id, _MILESTONE)
        self.assertEqual(self.events(run_id, "scope_deferred_fix_started"), [])

        self.open_engine()
        specialist = stub_executor(self.adapter_fix())
        self.roles.update(critical_executor=specialist, milestone_reviewer=interrupt)
        with self.assertRaises(asyncio.CancelledError):
            await self.execute(run_id, resume=True)
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [deferred])
        self.assertNotEqual(self.milestone(run_id)["status"], TaskStatus.PASSED)
        branch = self.milestone(run_id)["branch_name"]
        integrated_sha = fixture_git(self.repo, "rev-parse", branch)

        self.open_engine()
        self.roles["milestone_reviewer"] = stub_reviewer({**_PASS, "resolved_deferral_ids": [deferred["deferral_id"]]})
        self.assertEqual(await self.execute(run_id, resume=True), RunStatus.READY_FOR_FINAL_GATE)
        self.worker.assert_awaited_once()
        specialist.assert_awaited_once()
        self.assertEqual(len(self.events(run_id, "scope_deferred_fix_started")), 1)
        self.assertEqual(len(self.events(run_id, "scope_deferred_fix_finished")), 1)
        resolved, = self.events(run_id, "scope_deferred_resolved")
        self.assertEqual(resolved["payload"]["milestone_commit_sha"], integrated_sha)
        self.assertEqual(fixture_git(self.repo, "rev-parse", branch), integrated_sha)

    async def test_open_deferral_without_milestone_gate_waits_before_round_zero(self) -> None:
        run_id = self.start(defer=True)
        with patch.object(self.engine, "_run_milestone_gate_and_review", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.execute(run_id)
        deferred, = self.store.open_scope_deferrals(run_id, _MILESTONE)

        # Recreate a persisted plan from before the gate was required for deferrals.
        plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
        plan["milestones"][0]["gate_commands"] = []
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.open_engine()
        specialist = stub_executor(self.adapter_fix())
        reviewer = stub_reviewer({**_PASS, "resolved_deferral_ids": [deferred["deferral_id"]]})
        self.roles.update(critical_executor=specialist, milestone_reviewer=reviewer)

        self.assertEqual(await self.execute(run_id, resume=True), RunStatus.WAITING_HUMAN)
        self.assert_waiting_for_amendment(run_id)
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [deferred])
        self.assertEqual(self.store.get_task(run_id, _TASK)["status"], TaskStatus.PASSED)
        branch = self.milestone(run_id)["branch_name"]
        self.assertEqual(fixture_git(self.repo, "rev-parse", branch), deferred["commit_sha"])
        self.assertEqual(self.events(run_id, "scope_deferred_fix_started"), [])
        self.assertEqual(self.events(run_id, "scope_deferred_resolved"), [])
        self.assertEqual(self.gate_receipts(run_id), [])
        self.worker.assert_awaited_once()
        specialist.assert_not_awaited()
        reviewer.assert_not_awaited()

        plan["milestones"][0]["gate_commands"] = [_WORKBOOK_GATE]
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.store.record_human_decision(run_id, "approve", note="Verify the deferral with the restored workbook gate.")
        self.assertEqual(await self.execute(run_id, resume=True), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [])
        self.worker.assert_awaited_once()
        specialist.assert_awaited_once()
        reviewer.assert_awaited_once()

    async def test_milestone_gate_without_results_waits_with_deferral_still_open(self) -> None:
        run_id = self.start(defer=True)
        specialist = stub_executor(self.adapter_fix())
        reviewer = stub_reviewer(_PASS)
        self.roles.update(critical_executor=specialist, milestone_reviewer=reviewer)
        run_gates = self.engine._run_gates

        async def skip_milestone_gate(run_id: str, scope: str, *args: Any, **kwargs: Any) -> GateSuiteResult:
            if scope == "milestone":
                return GateSuiteResult(passed=True, results=[])
            return await run_gates(run_id, scope, *args, **kwargs)

        with patch.object(self.engine, "_run_gates", side_effect=skip_milestone_gate):
            self.assertEqual(await self.execute(run_id), RunStatus.WAITING_HUMAN)

        self.assert_waiting_for_amendment(run_id)
        specialist.assert_awaited_once()
        reviewer.assert_not_awaited()
        self.assertEqual(len(self.store.open_scope_deferrals(run_id, _MILESTONE)), 1)
        self.assertEqual(self.events(run_id, "scope_deferred_resolved"), [])
        self.assertEqual(self.events(run_id, "milestone_fix_round"), [])
        self.assertEqual(self.gate_receipts(run_id), [])

    def assert_waiting_for_amendment(self, run_id: str) -> None:
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(self.milestone(run_id)["status"], TaskStatus.WAITING_HUMAN)
        waiting, = [event for event in self.events(run_id, "human_attention_required")
                    if event["payload"]["category"] == "waiting_human"]
        self.assertEqual((waiting["milestone_id"], waiting["task_id"]), (_MILESTONE, None))
        self.assertEqual(waiting["payload"]["decision_kind"], "milestone_amendment")
        amendment, = self.events(run_id, "plan_amendment_requested")
        self.assertEqual(amendment["payload"]["decision_kind"], "milestone_amendment")
        self.toast.assert_called_once()
        self.webhook.assert_called_once()

    async def test_final_gate_only_exhaustion_waits_and_owner_note_resumes_in_place(self) -> None:
        run_id = self.start(preset="final_gate_only", quota=2)
        specialist = stub_executor({"fix.txt": "first fix\n"}, {"fix.txt": "second fix\n"})
        reviewer = stub_reviewer(_AMENDMENT, _AMENDMENT, _AMENDMENT)
        self.roles.update(critical_executor=specialist, milestone_reviewer=reviewer)

        self.assertEqual(await self.execute(run_id), RunStatus.WAITING_HUMAN)
        self.assert_waiting_for_amendment(run_id)
        self.assertEqual(specialist.await_count, 2)
        self.assertEqual(reviewer.await_count, 3)
        self.assertEqual([e["payload"]["round"] for e in self.events(run_id, "milestone_fix_round")], [1, 2])
        branch = self.milestone(run_id)["branch_name"]
        approved_sha = fixture_git(self.repo, "rev-parse", branch)
        self.assertEqual(fixture_git(self.repo, "show", f"{branch}:fix.txt"), "second fix")

        self.open_engine()
        self.assertEqual(await self.execute(run_id), RunStatus.WAITING_HUMAN)
        note = "Keep the existing workbook case and accept the second integration fix."
        self.store.record_human_decision(run_id, "approve", note=note)
        resumed_reviewer = stub_reviewer(_PASS)
        self.roles["milestone_reviewer"] = resumed_reviewer
        self.assertEqual(await self.execute(run_id, resume=True), RunStatus.READY_FOR_FINAL_GATE)
        resumed_reviewer.assert_awaited_once()
        self.assertIn(note, resumed_reviewer.await_args.kwargs["prompt"])
        self.assertEqual(fixture_git(self.repo, "rev-parse", branch), approved_sha)
        self.worker.assert_awaited_once()
        self.assertEqual(specialist.await_count, 2)
        self.toast.assert_called_once()
        self.webhook.assert_called_once()

    async def test_effective_amendment_gate_waits_before_any_remediation(self) -> None:
        run_id = self.start()
        specialist = stub_executor({})
        self.roles.update(critical_executor=specialist, milestone_reviewer=stub_reviewer(_AMENDMENT))
        self.assertEqual(await self.execute(run_id), RunStatus.WAITING_HUMAN)
        self.assert_waiting_for_amendment(run_id)
        specialist.assert_not_awaited()
        self.assertEqual(self.events(run_id, "milestone_fix_round"), [])

    async def test_exhausted_amendment_remediation_with_failing_gate_waits_for_human(self) -> None:
        run_id = self.start(preset="final_gate_only", quota=1)
        specialist = stub_executor({DESKPILOT_CASE: "invalid json\n"})
        reviewer = stub_reviewer(_AMENDMENT)
        self.roles.update(critical_executor=specialist, milestone_reviewer=reviewer)
        self.assertEqual(await self.execute(run_id), RunStatus.WAITING_HUMAN)
        self.assert_waiting_for_amendment(run_id)
        specialist.assert_awaited_once()
        reviewer.assert_awaited_once()
        self.assertEqual([e["payload"]["exit_code"] for e in self.gate_receipts(run_id)], [0, 1])

    async def test_daemon_resume_counts_the_interrupted_regular_fix(self) -> None:
        run_id = self.start(preset="final_gate_only", quota=1)

        async def interrupt_fix(**kwargs: object) -> tuple[CLIResult, str]:
            raise asyncio.CancelledError()

        self.roles.update(
            critical_executor=interrupt_fix,
            milestone_reviewer=stub_reviewer({"verdict": "MINOR_FIX", "summary": "Correct the case contract."}),
        )
        with self.assertRaises(asyncio.CancelledError):
            await self.execute(run_id)
        charged, = self.events(run_id, "milestone_fix_round")
        self.assertEqual(charged["payload"]["round"], 1)

        self.open_engine()
        specialist = stub_executor({})
        self.roles.update(critical_executor=specialist, milestone_reviewer=stub_reviewer(_AMENDMENT))
        self.assertEqual(await self.execute(run_id, resume=True), RunStatus.WAITING_HUMAN)
        self.assert_waiting_for_amendment(run_id)
        specialist.assert_not_awaited()
        self.worker.assert_awaited_once()
        self.assertEqual(self.events(run_id, "milestone_fix_round"), [charged])


if __name__ == "__main__":
    unittest.main()

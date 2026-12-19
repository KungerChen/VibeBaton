"""DeskPilot acceptance examples for task-level approval and scope deferrals."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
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
from vibebaton.notifier import AttentionNotifier
from vibebaton.schemas import DeferredScopeItem, PlanDAG, ReviewVerdict, RunStatus, TaskSpec, TaskStatus, VerdictKind


_TASK = "M1-T05"
_MILESTONE = "M1"
_CASE = json.dumps({"worksheet_names": ["Summary"], "calculation_mode": "auto"}) + "\n"
_AMENDMENT = {"verdict": "PLAN_AMENDMENT", "summary": "The shared adapter ignores workbook calculation mode."}
_DEFERRED = {
    "criterion_ref": "2",
    "missing_behavior": "Reject a workbook with an unexpected calculation mode.",
    "suggested_paths": [DESKPILOT_ADAPTER],
    "verification_hint": "Use the manual calculation workbook with the case expecting auto mode.",
}
_SCOPED_PASS = {"verdict": "PASS", "summary": "The case meets the JSON contract.", "deferred_items": [_DEFERRED]}


class DeskPilotDeferralTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_deskpilot_repo(tmp)
        self.rfc = self.repo / ".baton" / "00_RFC.md"
        self.plan_path = self.repo / ".baton" / "plan.json"
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        config = self.repo / ".baton" / "baton.toml"
        config.write_text(config.read_text(encoding="utf-8").replace(
            "[notifications]\nenabled = false",
            '[notifications]\nenabled = true\ndesktop_toast = true\nterminal_bell = false\n'
            'webhook_url = "https://notifications.example.invalid/deskpilot"\non_ready_for_final_gate = false',
        ), encoding="utf-8")
        self.toast = Mock()
        self.webhook = Mock()
        self.engine = OrchestrationEngine(
            self.repo, HotReloadConfig(config), self.store,
            notifier=AttentionNotifier(toast_runner=self.toast, http_sender=self.webhook, platform="win32"),
        )
        # The milestone integration round is a separate acceptance case.
        self.milestone_review = self.enterContext(patch.object(
            self.engine, "_run_milestone_gate_and_review", return_value=True,
        ))

    def start(self, plan: PlanDAG | None = None, *, preset: str | None = None) -> str:
        self.plan_path.write_text(json.dumps((plan or deskpilot_plan()).to_dict()), encoding="utf-8")
        policy = resolve_launch_policy("overnight", preset, ()) if preset is not None else None
        # This fixture exercises the original PLAN_AMENDMENT and round-zero deferral protocol.
        run_id = self.engine.create_run(self.rfc, plan_path=self.plan_path, approval_policy=policy)
        return fx.legacy_sample(self.store, run_id)

    def events(self, run_id: str, kind: str) -> list[dict]:
        return events_of_kind(self.store, run_id, kind)

    def milestone_head(self, run_id: str) -> str:
        (milestone,) = self.store.get_milestones(run_id)
        return fixture_git(self.repo, "rev-parse", milestone["branch_name"])

    def assert_waiting_for_scope(self, run_id: str, status: RunStatus) -> None:
        self.assertEqual(status, RunStatus.WAITING_HUMAN, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.store.get_task(run_id, _TASK)["status"], TaskStatus.WAITING_HUMAN)
        self.assertEqual(self.milestone_head(run_id), self.store.get_run(run_id)["start_sha"])
        self.assertEqual(self.events(run_id, "scope_deferred"), [])
        self.assertEqual(self.events(run_id, "human_decision"), [])
        amendment, = self.events(run_id, "plan_amendment_requested")
        self.assertEqual(amendment["payload"]["decision_kind"], "task_scope_amendment")
        self.milestone_review.assert_not_awaited()
        self.toast.assert_called_once()
        self.webhook.assert_called_once()

    async def execute(
        self,
        run_id: str,
        *verdicts: Mapping[str, object],
        builds: tuple[Mapping[str, str], ...] = ({DESKPILOT_CASE: _CASE},),
        escalation: Mapping[str, str] | None = None,
    ) -> RunStatus:
        self.worker = stub_executor(*builds)
        self.specialist = stub_executor(escalation if escalation is not None else {DESKPILOT_CASE: _CASE})
        self.reviewer = stub_reviewer(*verdicts)
        start_sha = self.store.get_run(run_id)["start_sha"]

        async def invoke(*, role_name: str, **kwargs: object) -> tuple[CLIResult, str]:
            self.assertEqual(self.milestone_head(run_id), start_sha, f"Premature merge during {role_name}")
            self.assertEqual(self.events(run_id, "scope_deferred"), [])
            return await {
                "bulk_worker": self.worker,
                "critical_executor": self.specialist,
                "micro_orchestrator": self.reviewer,
            }[role_name](**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=invoke):
            return await self.engine.execute_run(run_id)

    async def test_leaf_amendment_merges_only_after_one_policy_signed_review(self) -> None:
        run_id = self.start()
        status = await self.execute(run_id, _AMENDMENT, _SCOPED_PASS)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        policy, = self.events(run_id, "approval_policy_updated")
        self.assertEqual(policy["payload"]["preset"], "smart_guard")
        first, second = [call.kwargs["prompt"] for call in self.reviewer.await_args_list]
        self.assertNotIn("project approval policy", first)
        self.assertIn("project approval policy v1", second)
        self.assertIn(f"policy_event_id={policy['id']}", second)
        self.assertIn(DESKPILOT_CASE, second)
        self.assertIn("deferred_items", second)
        self.assertNotIn("human project owner", second.casefold())

        receipt, = self.events(run_id, "gate_receipt")
        self.assertEqual(receipt["payload"]["exit_code"], 0)
        self.assertIn("JSON syntax OK", receipt["payload"]["output_tail"])
        self.assertTrue(fixture_git(self.repo, "ls-tree", "HEAD", "scripts/verify_json.py").startswith("100755 "))
        scoped_review, = self.events(run_id, "task_scope_review_requested")
        candidate = receipt["payload"]["candidate_sha"]
        self.assertEqual(scoped_review["payload"], {
            "source": "policy", "policy_event_id": policy["id"], "candidate_sha": candidate,
        })
        self.assertTrue(self.engine.latest_gate_receipt_passed(run_id, _TASK, candidate))
        self.assertFalse(self.engine.latest_gate_receipt_passed(run_id, _TASK, self.store.get_run(run_id)["start_sha"]))
        task = self.store.get_task(run_id, _TASK)
        self.assertEqual(task["status"], TaskStatus.PASSED)
        commit_sha = self.milestone_head(run_id)
        self.assertEqual(fixture_git(self.repo, "show", "--format=", "--name-only", commit_sha), DESKPILOT_CASE)
        self.assertEqual(fixture_git(self.repo, "show", f"{commit_sha}:{DESKPILOT_CASE}"), _CASE.strip())
        event, = self.events(run_id, "scope_deferred")
        self.assertEqual(event["actor"], "engine")
        self.assertRegex(event["payload"]["deferral_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(event["payload"], {
            "deferral_id": event["payload"]["deferral_id"], "milestone_id": _MILESTONE, "source_task_id": _TASK,
            "commit_sha": commit_sha, "policy_event_id": policy["id"], "items": [_DEFERRED],
        })
        reopened = StateStore(self.store.db_path)
        self.assertEqual(reopened.open_scope_deferrals(run_id, _MILESTONE), [event["payload"]])
        self.assertEqual(reopened.open_scope_deferrals(run_id, "M2"), [])
        self.assertEqual(self.events(run_id, "human_decision"), [])
        self.assertFalse(any(event["payload"]["category"] == "waiting_human"
                             for event in self.events(run_id, "human_attention_required")))
        self.toast.assert_not_called()
        self.webhook.assert_not_called()

        # The case declares auto mode and the fixture workbook uses manual mode.
        # The old adapter still accepts it because it only compares worksheet names.
        case_path = self.plan_path.parent / "case.json"
        case_path.write_text(fixture_git(self.repo, "show", f"{commit_sha}:{DESKPILOT_CASE}"), encoding="utf-8")
        adapter = subprocess.run(
            [sys.executable, DESKPILOT_ADAPTER, DESKPILOT_WORKBOOK, str(case_path)],
            cwd=self.repo, capture_output=True, text=True, check=False,
        )
        self.assertEqual(adapter.returncode, 0, adapter.stderr)

    async def test_scope_review_minor_fix_reworks_the_candidate_before_a_later_pass(self) -> None:
        run_id = self.start()
        minor_fix = {
            "verdict": "MINOR_FIX",
            "summary": "The case must declare the calculation mode.",
            "blocking_issues": [{"file": DESKPILOT_CASE, "message": "Missing calculation_mode"}],
        }
        status = await self.execute(
            run_id, _AMENDMENT, minor_fix, {"verdict": "PASS"},
            builds=({DESKPILOT_CASE: '{"worksheet_names": ["Summary"]}\n'}, {DESKPILOT_CASE: _CASE}),
        )
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.worker.await_count, 2)
        self.specialist.assert_not_awaited()
        self.assertEqual(self.reviewer.await_count, 3)
        self.assertIn("Missing calculation_mode", self.worker.await_args_list[1].kwargs["prompt"])
        (scope_review,) = self.events(run_id, "task_scope_review_requested")
        first, second = self.events(run_id, "gate_receipt")
        self.assertEqual(first["payload"]["candidate_sha"], scope_review["payload"]["candidate_sha"])
        self.assertNotEqual(first["payload"]["candidate_sha"], second["payload"]["candidate_sha"])
        self.assertEqual(self.store.get_task(run_id, _TASK)["review_reject_count"], 1)
        self.assertEqual(self.events(run_id, "scope_deferred"), [])

    async def test_scope_review_major_rework_charges_a_rejection_and_reviews_the_specialist(self) -> None:
        run_id = self.start()
        status = await self.execute(
            run_id, _AMENDMENT, {"verdict": "MAJOR_REWORK", "summary": "Rebuild the workbook case."},
            {"verdict": "PASS"},
        )
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.specialist.assert_awaited_once()
        self.assertEqual(self.reviewer.await_count, 3)
        task = self.store.get_task(run_id, _TASK)
        self.assertEqual((task["current_role"], task["review_reject_count"]), ("critical_executor", 1))
        self.assertEqual(self.events(run_id, "scope_deferred"), [])

    async def test_exhausted_nonzero_gate_cannot_authorize_a_deferral(self) -> None:
        plan = deskpilot_plan()
        task = plan.milestones[0].tasks[0]
        task.max_self_heal = 0
        task.escalate_role = task.assignee_role
        run_id = self.start(plan)
        status = await self.execute(run_id, _AMENDMENT, builds=({DESKPILOT_CASE: "{\n"},))
        self.assert_waiting_for_scope(run_id, status)
        self.reviewer.assert_awaited_once()
        receipt, = self.events(run_id, "gate_receipt")
        self.assertNotEqual(receipt["payload"]["exit_code"], 0)
        self.assertIn("JSONDecodeError", receipt["payload"]["output_tail"])
        self.assertEqual(self.events(run_id, "task_scope_review_requested"), [])

    async def test_skipped_gate_cannot_authorize_a_deferral(self) -> None:
        plan = deskpilot_plan()
        plan.milestones[0].tasks[0].verify_cmd = "  "
        run_id = self.start(plan)
        self.assert_waiting_for_scope(run_id, await self.execute(run_id, _AMENDMENT))
        self.reviewer.assert_awaited_once()
        self.assertEqual(self.events(run_id, "gate_receipt"), [])
        self.assertEqual(self.events(run_id, "task_scope_review_requested"), [])

    async def test_review_cannot_reuse_the_receipt_after_the_candidate_leaves_the_whitelist(self) -> None:
        run_id = self.start()
        run_review = self.engine._run_review

        async def review_and_change_candidate(*, workdir: Path, **kwargs: object) -> ReviewVerdict:
            verdict = await run_review(workdir=workdir, **kwargs)
            adapter = workdir / DESKPILOT_ADAPTER
            adapter.write_text("# The review must leave this file unchanged.\n", encoding="utf-8")
            fixture_git(workdir, "add", DESKPILOT_ADAPTER)
            fixture_git(workdir, "commit", "-m", "Change adapter outside task scope")
            return verdict

        with patch.object(self.engine, "_run_review", side_effect=review_and_change_candidate):
            status = await self.execute(run_id, _AMENDMENT)
        self.assert_waiting_for_scope(run_id, status)
        self.reviewer.assert_awaited_once()
        receipt, = self.events(run_id, "gate_receipt")
        self.assertEqual(receipt["payload"]["exit_code"], 0)
        self.assertEqual(self.events(run_id, "task_scope_review_requested"), [])

    async def test_non_leaf_amendment_waits_and_never_dispatches_its_dependent(self) -> None:
        plan = deskpilot_plan()
        plan.milestones[0].tasks.append(TaskSpec(
            "M1-T06", "Consume the workbook case", depends_on=[_TASK], assignee_role="critical_executor",
        ))
        run_id = self.start(plan)
        self.assert_waiting_for_scope(run_id, await self.execute(run_id, _AMENDMENT))
        self.reviewer.assert_awaited_once()
        self.specialist.assert_not_awaited()
        dependent = self.store.get_task(run_id, "M1-T06")
        self.assertEqual((dependent["status"], dependent["attempts"]), (TaskStatus.PENDING, 0))

    async def test_required_task_scope_gate_keeps_the_human_decision(self) -> None:
        run_id = self.start(preset="step_by_step")
        self.assert_waiting_for_scope(run_id, await self.execute(run_id, _AMENDMENT))
        self.reviewer.assert_awaited_once()
        self.assertEqual(self.events(run_id, "task_scope_review_requested"), [])

    async def test_gate_escalation_still_requires_the_scope_review(self) -> None:
        plan = deskpilot_plan()
        plan.milestones[0].tasks[0].max_self_heal = 0
        run_id = self.start(plan)
        status = await self.execute(run_id, _AMENDMENT, _SCOPED_PASS, builds=({DESKPILOT_CASE: "{\n"},))
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.specialist.assert_awaited_once()
        self.assertEqual(self.reviewer.await_count, 2)
        self.assertEqual(self.store.get_task(run_id, _TASK)["current_role"], "critical_executor")
        fail, passed = self.events(run_id, "gate_receipt")
        self.assertNotEqual(fail["payload"]["exit_code"], 0)
        self.assertEqual(passed["payload"]["exit_code"], 0)
        self.assertEqual(len(self.store.open_scope_deferrals(run_id, _MILESTONE)), 1)

    async def test_second_amendment_waits_for_human(self) -> None:
        run_id = self.start()
        self.assert_waiting_for_scope(run_id, await self.execute(run_id, _AMENDMENT, _AMENDMENT))
        self.assertEqual(self.reviewer.await_count, 2)

    async def test_pass_cannot_defer_work_that_normalizes_inside_the_whitelist(self) -> None:
        run_id = self.start()
        bad_item = {**_DEFERRED, "suggested_paths": [DESKPILOT_ADAPTER, "tests/cases/../cases/ooxml_workbook.json"]}
        status = await self.execute(run_id, _AMENDMENT, {**_SCOPED_PASS, "deferred_items": [bad_item]})
        self.assert_waiting_for_scope(run_id, status)
        self.assertEqual(self.reviewer.await_count, 2)

    async def test_a_malformed_item_cannot_be_silently_dropped_from_a_policy_pass(self) -> None:
        run_id = self.start()
        status = await self.execute(run_id, _AMENDMENT, {**_SCOPED_PASS, "deferred_items": [_DEFERRED, {}]})
        self.assert_waiting_for_scope(run_id, status)
        self.assertEqual(self.reviewer.await_count, 2)

    async def test_matching_summary_does_not_authorize_empty_structured_paths(self) -> None:
        run_id = self.start()
        item = dict(_DEFERRED, suggested_paths=[])
        statement = f"Scope deferred: 2 | {item['missing_behavior']} | {item['verification_hint']}"
        status = await self.execute(run_id, _AMENDMENT, dict(_SCOPED_PASS, summary=statement, deferred_items=[item]))
        self.assert_waiting_for_scope(run_id, status)
        self.assertEqual(self.events(run_id, "scope_deferred"), [])

    async def test_explicit_deferral_without_paths_closes_the_task_and_can_be_resolved(self) -> None:
        plan = deskpilot_plan()
        plan.milestones[0].tasks[0].verify_cmd = None
        run_id = self.start(plan)
        statement = "Scope deferred: 2 | Reject the wrong calculation mode. | Exercise the manual-mode workbook."
        status = await self.execute(run_id, _AMENDMENT, {"verdict": "PASS", "summary": statement})
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.events(run_id, "gate_receipt"), [])
        deferral, = self.store.open_scope_deferrals(run_id, _MILESTONE)
        self.assertEqual(deferral["items"], [DeferredScopeItem(
            "2", "Reject the wrong calculation mode.", [], "Exercise the manual-mode workbook.",
        ).to_dict()])
        self.store.log_event(run_id, "scope_deferred_resolved", milestone_id=_MILESTONE, payload={
            "deferral_ids": [deferral["deferral_id"]], "milestone_commit_sha": self.milestone_head(run_id),
        })
        self.assertEqual(self.store.open_scope_deferrals(run_id, _MILESTONE), [])


class DeferredScopeContractTests(unittest.TestCase):
    def test_reviewers_can_omit_the_new_field(self) -> None:
        verdict = ReviewVerdict.from_dict({"verdict": "PASS"}, default_target=_TASK)
        self.assertEqual(verdict.verdict, VerdictKind.PASS)
        self.assertEqual(verdict.deferred_items, [])

    def test_valid_items_round_trip_and_optional_malformed_entries_are_ignored(self) -> None:
        item = DeferredScopeItem.from_dict(_DEFERRED)
        self.assertEqual(item.to_dict(), _DEFERRED)
        verdict = ReviewVerdict.from_dict({**_SCOPED_PASS, "deferred_items": [_DEFERRED, None, {"bad": True}]})
        self.assertEqual(verdict.deferred_items, [item])
        self.assertEqual(ReviewVerdict.from_dict(verdict.to_dict()), verdict)

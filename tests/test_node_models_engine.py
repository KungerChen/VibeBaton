"""Phase 25 M1: a user's model choice for one task or milestone, read when the engine starts that node.

The choices are append-only ``node_model_updated`` events. The engine cases run the real scheduler,
Git and SQLite of the Phase 23 fixture with scripted providers that record every call.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from tests import test_handoff_and_retry_model_engine as handoff_tests
from vibebaton import diagnosis
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, ProviderConfig
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunLimitPause, RunStatus, TaskTier

MANUAL = "manual:chosen-model@high"
REVIEWER = "selected:chosen-reviewer"
REASON = "node model set by the user"
FAILING_GATE = "python -c \"from pathlib import Path; assert Path('verified.txt').is_file()\""


def node_event(payload: object = None, *, raw: str | None = None, kind: str = "node_model_updated") -> dict[str, Any]:
    return {"kind": kind, "payload_json": json.dumps(payload) if raw is None else raw}


def verdict(value: str, **extra: Any) -> CLIResult:
    return CLIResult("ok", 0, json.dumps({"verdict": value, "summary": f"Fixture {value}", **extra}), "", 0, [])


class NodeModelsFunctionTests(unittest.TestCase):
    task = {"node_kind": "task", "target_id": "M1-T1"}

    def test_the_latest_event_of_the_same_node_wins(self) -> None:
        events = [
            node_event({**self.task, "execute_model": "a:first", "review_model": "a:review"}),
            node_event({**self.task, "execute_model": "a:second", "review_model": None}),
            node_event({"node_kind": "task", "target_id": "M1-T2", "execute_model": "a:other", "review_model": None}),
            node_event({"node_kind": "milestone", "target_id": "M1-T1", "review_model": "a:ms", "fix_model": "a:fix"}),
            node_event({**self.task, "execute_model": "a:not-a-choice", "review_model": None}, kind="task_allocated"),
        ]
        self.assertEqual(diagnosis.node_models(events, "task", "M1-T1"), diagnosis.NodeModels(execute_model="a:second"))
        self.assertEqual(
            diagnosis.node_models(events, "milestone", "M1-T1"),
            diagnosis.NodeModels(review_model="a:ms", fix_model="a:fix"),
        )
        self.assertEqual(diagnosis.node_models(events, "milestone", "M2"), diagnosis.NodeModels())

    def test_two_nulls_restore_the_defaults(self) -> None:
        events = [
            node_event({"node_kind": "milestone", "target_id": "M2", "review_model": "a:review", "fix_model": "a:fix"}),
            node_event({"node_kind": "milestone", "target_id": "M2", "review_model": None, "fix_model": None}),
        ]
        self.assertEqual(diagnosis.node_models(events, "milestone", "M2"), diagnosis.node_models([], "milestone", "M2"))
        self.assertEqual(diagnosis.node_models(events, "milestone", "M2"), diagnosis.NodeModels())

    def test_malformed_events_are_skipped(self) -> None:
        valid = node_event({**self.task, "execute_model": "a:kept", "review_model": None})
        for raw in (
            "{not json", "[]", '"text"', "null",
            json.dumps({**self.task, "execute_model": 3, "review_model": None}),
            json.dumps({**self.task, "execute_model": None, "review_model": ["a:b"]}),
            json.dumps({**self.task, "execute_model": {"model": "a:b"}, "review_model": None}),
            json.dumps({"node_kind": "task", "target_id": 1, "execute_model": None, "review_model": None}),
            json.dumps({"node_kind": ["task"], "target_id": "M1-T1", "execute_model": None, "review_model": None}),
        ):
            with self.subTest(raw=raw):
                events = [valid, node_event(raw=raw)]
                self.assertEqual(diagnosis.node_models(events, "task", "M1-T1"), diagnosis.NodeModels(execute_model="a:kept"))


class NodeModelEngineCase(handoff_tests.HandoffRunCase, unittest.IsolatedAsyncioTestCase):
    """The Phase 23 run fixture with a reviewer role, scripted replies and a per-call hook."""

    model_overrides = {"critical_executor": "local:critical-lineup", "tactical_planner": "local:planner-lineup"}
    idle: tuple[str, ...] = ()  # nodes whose writers change nothing

    def setUp(self) -> None:
        super().setUp()
        self.config_path = self.repo / "baton.json"
        self.configure_engine()
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        self.calls: list[handoff_tests.ProviderCall] = []
        self.replies: dict[tuple[str, str], list[CLIResult]] = {}
        self.on_call: Callable[[handoff_tests.ProviderCall], None] | None = None
        self.max_calls: int | None = None
        self.enterContext(patch("vibebaton.engine.run_provider_cli", side_effect=self.call_provider))
        self.plan.milestones[0].tasks[1].depends_on = ["M1-T1"]
        for milestone in self.plan.milestones:
            for task in milestone.tasks:
                task.reviewer_role = None
        self.plan.milestones[0].gate_commands = [
            "python -c \"from pathlib import Path; assert Path('RFC.md').is_file()\"",
        ]

    def configure_engine(self, *, max_review_rejects: int = 0) -> None:
        roles = ("tactical_planner", "bulk_worker", "critical_executor", "milestone_reviewer", "micro_orchestrator")
        self.config_path.write_text(json.dumps({
            "daemon": {"worktree_root": self.cfg.daemon.worktree_root, "prevent_sleep_windows": False},
            "notifications": {"enabled": False},
            "diagnosis": {"auto_on_failure": False, "auto_apply": False},
            "pricing": {"auto_sync": False},
            "policies": {"max_review_rejects": max_review_rejects},
            "providers": {name: {} for name in ("local", "scene", "selected", "manual")},
            "roles": {role: {"provider": "local", "model": f"{role}-default"} for role in roles},
        }), encoding="utf-8")

    async def call_provider(
        self, provider: ProviderConfig, *, model: str, prompt: str, extra_env: dict[str, str],
        workdir: Path, prompt_file: Path, **kwargs: Any,
    ) -> CLIResult:
        role, task_id, milestone_id = (
            extra_env["VIBEBATON_ROLE"], extra_env["VIBEBATON_TASK_ID"], extra_env["VIBEBATON_MILESTONE_ID"],
        )
        node = task_id or milestone_id
        if node not in self.idle and ("_exec_" in prompt_file.name or "_fix_" in prompt_file.name):
            (workdir / f"{node}.txt").write_text(f"call {len(self.calls)}", encoding="utf-8")
        call = handoff_tests.ProviderCall(role, f"{provider.name}:{model}", task_id, milestone_id, prompt)
        self.calls.append(call)
        if self.max_calls is not None and len(self.calls) > self.max_calls:
            # A retry loop that never ends must fail the test rather than spin.
            raise AssertionError(f"More than {self.max_calls} provider calls: {self.calls[-3:]}")
        if self.on_call is not None:
            self.on_call(call)
        if scripted := self.replies.get((role, task_id or milestone_id)):
            return scripted.pop(0)
        if role in ("milestone_reviewer", "micro_orchestrator"):
            return verdict("PASS")
        return CLIResult("ok", 0, "", "", 0, [])

    def use_plan(self) -> None:
        plan_path = self.repo / "plan.json"
        plan_path.write_text(json.dumps(self.plan.to_dict()), encoding="utf-8")
        self.store.update_run_status(self.run_id, RunStatus.PENDING, plan_path=str(plan_path))

    def use_scenes(self, table: dict[str, Any]) -> None:
        self.store.log_event(self.run_id, "guided_launch_selection", payload={"scenes": {"version": 1, "table": table}})

    def set_models(self, node_kind: str, target_id: str, **models: str | None) -> None:
        """Append the event PUT /api/runs/{id}/node-models writes for one node's complete choice."""
        if node_kind == "task":
            milestone_id = next(m.id for m in self.plan.milestones for t in m.tasks if t.id == target_id)
            columns: dict[str, str | None] = {"task_id": target_id, "milestone_id": milestone_id}
        else:
            columns = {"task_id": None, "milestone_id": target_id}
        payload = {"node_kind": node_kind, "target_id": target_id}
        payload.update({key: models.get(key) for key in diagnosis.NODE_MODEL_FIELDS[node_kind]})
        self.store.log_event(self.run_id, "node_model_updated", actor="human", payload=payload, **columns)

    async def execute(self, expected: RunStatus) -> None:
        result = await self.engine.execute_run(self.run_id)
        self.assertEqual(result, expected, self.store.get_run(self.run_id)["summary"])

    async def resume(self) -> None:
        self.store.resume_run(self.run_id)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

    def targets(self, task_id: str) -> list[tuple[str, str]]:
        return [(call.role, call.target) for call in self.calls if call.task_id == task_id]

    def of_kind(self, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.events() if event["kind"] == kind]

    def allocation_reasons(self, task_id: str) -> list[str]:
        return [
            json.loads(event["payload_json"])["reason"] for event in self.of_kind("task_allocated")
            if event["task_id"] == task_id
        ]

    def fail_first_task_gate(self, max_self_heal: int) -> None:
        spec = self.plan.milestones[0].tasks[0]
        spec.max_self_heal, spec.verify_cmd = max_self_heal, FAILING_GATE


class TaskExecuteModelTests(NodeModelEngineCase):
    async def test_manual_model_runs_the_task_and_records_why(self) -> None:
        self.use_plan()
        self.set_models("task", "M1-T1", execute_model=MANUAL)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.targets("M1-T1"), [("bulk_worker", MANUAL)])
        [(_, untouched)] = self.targets("M1-T2")
        self.assertNotEqual(untouched, MANUAL)
        [allocation] = [e for e in self.of_kind("task_allocated") if e["task_id"] == "M1-T1"]
        payload = json.loads(allocation["payload_json"])
        self.assertEqual((payload["provider"], payload["model"], payload["reason"]), ("manual", "chosen-model@high", REASON))
        self.assertEqual(allocation["message"], f"Allocated M1-T1 to {MANUAL}")
        self.assertNotIn(REASON, self.allocation_reasons("M1-T2"))

    async def test_manual_model_outranks_scene_lineup_and_pin_until_reset(self) -> None:
        for task in [task for milestone in self.plan.milestones for task in milestone.tasks]:
            task.tier, task.assignee_role, task.domain = TaskTier.CRITICAL, "critical_executor", "backend"
        pinned = self.plan.milestones[0].tasks[1]
        pinned.pinned, pinned.assigned_model = True, "local:pinned"
        self.use_plan()
        self.use_scenes({"backend_core": {"execute": ["scene:normal"]}})
        self.set_models("task", "M1-T1", execute_model=MANUAL)
        self.set_models("task", "M1-T1")
        self.set_models("task", "M1-T2", execute_model="selected:over-the-pin")
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual([(call.task_id, call.target) for call in self.calls if call.task_id], [
            ("M1-T1", "scene:normal"), ("M1-T2", "selected:over-the-pin"), ("M2-T1", "scene:normal"),
        ])
        self.assertEqual(self.allocation_reasons("M1-T2"), [REASON])

    async def test_retry_model_comes_first_and_neither_attempt_steps_up(self) -> None:
        self.fail_first_task_gate(max_self_heal=0)
        self.use_plan()
        self.fail_run()
        retry = "selected:one-retry"
        self.store.retry_failed_run(self.run_id, retry_model=retry, cfg=self.engine.cfg)
        self.set_models("task", "M1-T1", execute_model=MANUAL)
        self.max_calls = 10
        self.store.resume_run(self.run_id)
        await self.execute(RunStatus.FAILED)

        # The retry model takes the first attempt; the role escalation after it keeps the manual model.
        self.assertEqual(self.targets("M1-T1"), [("bulk_worker", retry), ("critical_executor", MANUAL)])
        self.assertEqual(self.of_kind("task_step_up"), [])
        self.assertEqual(self.allocation_reasons("M1-T1"), [f"Retry model selected after failure: {retry}.", REASON])

    async def test_gate_failures_step_up_without_a_manual_model(self) -> None:
        self.fail_first_task_gate(max_self_heal=0)
        self.use_plan()
        await self.execute(RunStatus.FAILED)
        self.assertNotEqual(self.of_kind("task_step_up"), [])

    async def test_manual_model_holds_for_every_attempt_without_step_up(self) -> None:
        self.fail_first_task_gate(max_self_heal=1)
        self.use_plan()
        self.set_models("task", "M1-T1", execute_model=MANUAL)
        self.max_calls = 10
        await self.execute(RunStatus.FAILED)

        self.assertEqual(self.targets("M1-T1"), [("bulk_worker", MANUAL)] * 2 + [("critical_executor", MANUAL)] * 2)
        self.assertEqual(self.of_kind("task_step_up"), [])

    async def test_manual_model_replaces_a_recorded_step_up(self) -> None:
        self.fail_first_task_gate(max_self_heal=0)
        self.use_plan()
        self.fail_run()
        retry = "selected:retry"
        self.store.retry_failed_run(self.run_id, retry_model=retry, cfg=self.engine.cfg)
        invoke = self.engine._invoke_role

        async def pause_before_step_up(**kwargs: Any) -> Any:
            role = kwargs["role_name"]
            if kwargs.get("task_id") == "M1-T1" and kwargs["model_overrides"].get(role) != retry:
                self.store.pause_run(self.run_id)
                raise RunLimitPause()
            return await invoke(**kwargs)

        self.store.resume_run(self.run_id)
        with patch.object(self.engine, "_invoke_role", side_effect=pause_before_step_up):
            await self.execute(RunStatus.PAUSED)
        [step_up] = self.of_kind("task_step_up")
        self.assertNotEqual(json.loads(step_up["payload_json"])["to"], MANUAL)
        self.assertEqual(self.store.get_task(self.run_id, "M1-T1")["status"], "PENDING")

        self.set_models("task", "M1-T1", execute_model=MANUAL)
        self.calls.clear()
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        resumed_invoke = self.engine._invoke_role

        async def pass_gate(**kwargs: Any) -> Any:
            if kwargs.get("task_id") == "M1-T1":
                (kwargs["workdir"] / "verified.txt").touch()
            return await resumed_invoke(**kwargs)

        with patch.object(self.engine, "_invoke_role", side_effect=pass_gate):
            await self.resume()
        self.assertEqual(self.targets("M1-T1"), [("bulk_worker", MANUAL)])

    async def test_a_manual_model_whose_provider_left_the_config_is_ignored(self) -> None:
        self.use_plan()
        self.set_models("task", "M1-T1", execute_model="removed:model@high")
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.targets("M1-T1"), self.targets("M1-T2"))
        self.assertNotIn(REASON, self.allocation_reasons("M1-T1"))


class ReviewModelTests(NodeModelEngineCase):
    def reviews(self, role: str) -> list[tuple[str, str]]:
        return [(call.task_id or call.milestone_id, call.target) for call in self.calls if call.role == role]

    async def test_task_review_model_replaces_the_scene_and_lineup_reviewers(self) -> None:
        for task in self.plan.milestones[0].tasks:
            task.reviewer_role = "micro_orchestrator"
        self.use_plan()
        self.use_scenes({"backend_bulk": {"review": ["scene:reviewer"]}})
        self.set_models("task", "M1-T1", review_model=REVIEWER)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.reviews("micro_orchestrator"), [("M1-T1", REVIEWER), ("M1-T2", "scene:reviewer")])

    async def test_scene_core_review_uses_the_task_review_model(self) -> None:
        for task in self.plan.milestones[0].tasks:
            task.tier, task.assignee_role, task.domain = TaskTier.CRITICAL, "critical_executor", "backend"
        self.use_plan()
        self.use_scenes({"backend_core": {"review": ["scene:reviewer"]}})
        self.set_models("task", "M1-T1", review_model=REVIEWER)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.reviews("micro_orchestrator"), [("M1-T1", REVIEWER), ("M1-T2", "scene:reviewer")])
        self.assertEqual(self.of_kind("task_scene_review_unresolved"), [])

    async def test_a_review_model_does_not_add_a_review(self) -> None:
        self.use_plan()
        self.set_models("task", "M1-T1", execute_model=MANUAL, review_model=REVIEWER)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.reviews("micro_orchestrator"), [])
        self.assertEqual(self.targets("M1-T1"), [("bulk_worker", MANUAL)])

    async def test_a_review_model_does_not_add_a_scene_review(self) -> None:
        task = self.plan.milestones[0].tasks[0]
        task.tier, task.assignee_role, task.domain = TaskTier.CRITICAL, "critical_executor", "backend"
        self.use_plan()
        self.use_scenes({"backend_core": {"execute": ["scene:normal"], "review": []}})
        self.set_models("task", "M1-T1", review_model=REVIEWER)
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.targets("M1-T1"), [("critical_executor", "scene:normal")])
        self.assertEqual(self.reviews("micro_orchestrator"), [])

    async def test_milestone_review_model_applies_from_the_next_review(self) -> None:
        self.configure_engine(max_review_rejects=1)
        self.use_plan()
        self.set_models("milestone", "M1", review_model="selected:first-reviewer")
        self.replies["milestone_reviewer", "M1"] = [verdict("MINOR_FIX")]
        changed: list[str] = []

        def change_during_the_first_review(call: handoff_tests.ProviderCall) -> None:
            if call.role == "milestone_reviewer" and call.milestone_id == "M1" and not changed:
                changed.append(call.target)
                self.set_models("milestone", "M1", review_model="selected:second-reviewer")

        self.on_call = change_during_the_first_review
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.reviews("milestone_reviewer"), [
            ("M1", "selected:first-reviewer"), ("M1", "selected:second-reviewer"),
            ("M2", "local:milestone_reviewer-default"),
        ])

    async def test_milestone_fix_uses_the_fix_model(self) -> None:
        self.configure_engine(max_review_rejects=1)
        self.use_plan()
        self.set_models("milestone", "M1", fix_model="selected:fixer")
        self.replies["milestone_reviewer", "M1"] = [verdict("MINOR_FIX")]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.reviews("critical_executor"), [("M1", "selected:fixer")])
        self.assertEqual(self.reviews("milestone_reviewer")[0], ("M1", "local:milestone_reviewer-default"))

    async def test_milestone_retry_model_outranks_the_fix_model(self) -> None:
        self.configure_engine(max_review_rejects=1)
        self.use_plan()
        for task in self.plan.milestones[0].tasks:
            self.store.update_task(self.run_id, task.id, status="PASSED")
        self.replies["milestone_reviewer", "M1"] = [verdict("MINOR_FIX")]
        self.replies["critical_executor", "M1"] = [CLIResult("error", 1, "", "Fixture provider failed", 0, [])]
        await self.execute(RunStatus.FAILED)
        self.calls.clear()
        retry = "selected:fix-retry"
        self.store.retry_failed_run(self.run_id, retry_model=retry, cfg=self.engine.cfg)
        self.set_models("milestone", "M1", fix_model="selected:fixer")
        await self.resume()

        self.assertEqual(self.reviews("critical_executor"), [("M1", retry)])

    async def test_scope_deferral_integration_uses_the_fix_model(self) -> None:
        self.use_plan()
        deferral_id = "M1-T1:1"
        self.store.complete_task(
            self.run_id, "M1", "M1-T1", actor="local:reviewer", message="Task passed with deferred scope",
            duration_sec=0, self_heals=0, rejects=0, escalated=False, summary="",
            scope_deferral={
                "deferral_id": deferral_id, "task_id": "M1-T1", "criterion_ref": "1",
                "missing_behavior": "Keep the RFC file.", "suggested_paths": ["RFC.md"],
                "verification_hint": "The milestone gate checks RFC.md.",
            },
        )
        self.set_models("milestone", "M1", fix_model="selected:fixer")
        self.replies["milestone_reviewer", "M1"] = [verdict("PASS", resolved_deferral_ids=[deferral_id])]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.reviews("critical_executor"), [("M1", "selected:fixer")])
        [started] = self.of_kind("scope_deferred_fix_started")
        self.assertEqual(json.loads(started["payload_json"])["round"], 0)


class CooldownHotSwitchTests(NodeModelEngineCase):
    def configure_engine(self, *, max_review_rejects: int = 0) -> None:
        roles = ("tactical_planner", "bulk_worker", "critical_executor", "milestone_reviewer", "micro_orchestrator")
        self.config_path.write_text(json.dumps({
            "daemon": {"worktree_root": self.cfg.daemon.worktree_root, "prevent_sleep_windows": False},
            "notifications": {"enabled": False},
            "diagnosis": {"auto_on_failure": False, "auto_apply": False},
            "pricing": {"auto_sync": False},
            "policies": {"max_review_rejects": max_review_rejects, "max_quota_sleep_sec": 60},
            "providers": {name: {} for name in ("local", "scene", "selected", "manual", "claude_sub", "codex_sub")},
            "roles": {role: {"provider": "local", "model": f"{role}-default"} for role in roles},
        }), encoding="utf-8")

    async def test_same_provider_hot_switch_during_cooldown_applies_after_wake(self) -> None:
        self.use_plan()
        self.set_models("task", "M1-T1", execute_model="claude_sub:opus@high")
        self.replies["bulk_worker", "M1-T1"] = [
            CLIResult("rate_limited", 1, "", "rate limited", 0, [], retry_after_sec=0.3, quota_kind="window_cooldown"),
        ]
        orig_wait = self.engine._wait_provider_cooldown
        switched = False
        cooldown_at_second_call: list[float] = []

        async def wait_and_switch(run_id: str, provider: str, remaining: float, **kwargs: Any) -> bool:
            nonlocal switched
            if provider == "claude_sub" and not switched:
                switched = True
                self.set_models("task", "M1-T1", execute_model="claude_sub:sonnet@high")
            return await orig_wait(run_id, provider, remaining, **kwargs)

        def record_cooldown(call: handoff_tests.ProviderCall) -> None:
            if call.task_id == "M1-T1" and switched:
                cooldown_at_second_call.append(self.store.get_provider_cooldown("claude_sub"))

        self.on_call = record_cooldown
        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=wait_and_switch):
            await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertTrue(switched)
        self.assertEqual(cooldown_at_second_call, [0.0])
        self.assertEqual(self.targets("M1-T1"), [
            ("bulk_worker", "claude_sub:opus@high"),
            ("bulk_worker", "claude_sub:sonnet@high"),
        ])

    async def test_no_hot_switch_keeps_original_model_after_cooldown(self) -> None:
        self.use_plan()
        self.set_models("task", "M1-T1", execute_model="claude_sub:opus@high")
        self.replies["bulk_worker", "M1-T1"] = [
            CLIResult("rate_limited", 1, "", "rate limited", 0, [], retry_after_sec=0.15, quota_kind="window_cooldown"),
        ]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(self.targets("M1-T1"), [
            ("bulk_worker", "claude_sub:opus@high"),
            ("bulk_worker", "claude_sub:opus@high"),
        ])

    async def test_cross_provider_hot_switch_wakes_immediately_from_cooldown(self) -> None:
        self.use_plan()
        self.set_models("task", "M1-T1", execute_model="claude_sub:opus@high")
        self.replies["bulk_worker", "M1-T1"] = [
            CLIResult("rate_limited", 1, "", "rate limited", 0, [], retry_after_sec=30.0, quota_kind="window_cooldown"),
        ]
        orig_wait = self.engine._wait_provider_cooldown
        woke_early_results: list[bool] = []
        cooldown_at_second_call: list[float] = []

        async def wait_and_switch(run_id: str, provider: str, remaining: float, **kwargs: Any) -> bool:
            if provider == "claude_sub":
                self.set_models("task", "M1-T1", execute_model="codex_sub:gpt-5@high")
            woke = await orig_wait(run_id, provider, remaining, **kwargs)
            woke_early_results.append(woke)
            return woke

        def record_cooldown(call: handoff_tests.ProviderCall) -> None:
            if call.task_id == "M1-T1" and call.target.startswith("codex_sub:"):
                cooldown_at_second_call.append(self.store.get_provider_cooldown("claude_sub"))

        self.on_call = record_cooldown
        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=wait_and_switch):
            await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(woke_early_results, [True])
        self.assertEqual(len(cooldown_at_second_call), 1)
        self.assertGreater(cooldown_at_second_call[0], 10.0)
        self.assertEqual(self.targets("M1-T1"), [
            ("bulk_worker", "claude_sub:opus@high"),
            ("bulk_worker", "codex_sub:gpt-5@high"),
        ])

    async def test_wait_provider_cooldown_checks_wake_once_before_and_once_per_sleep(self) -> None:
        self.use_plan()
        events: list[str] = []
        cooldowns = iter([0.5, 0.5, 0.0])

        def wake_check() -> bool:
            events.append("wake")
            return False

        async def fake_sleep(sec: float) -> None:
            events.append("sleep")

        with (
            patch("vibebaton.engine.asyncio.sleep", side_effect=fake_sleep),
            patch.object(self.store, "get_provider_cooldown", side_effect=lambda _p: next(cooldowns)),
            patch.object(self.engine, "_check_dispatch_pause"),
        ):
            woke = await self.engine._wait_provider_cooldown(self.run_id, "claude_sub", 1.5, wake_check=wake_check)

        self.assertFalse(woke)
        self.assertEqual(events, ["wake", "sleep", "wake", "sleep", "wake", "sleep", "wake"])

        # Immediate wake before first sleep does not sleep.
        events.clear()
        with patch("vibebaton.engine.asyncio.sleep", side_effect=fake_sleep):
            woke_now = await self.engine._wait_provider_cooldown(
                self.run_id, "claude_sub", 1.5, wake_check=lambda: events.append("wake") or True,
            )
        self.assertTrue(woke_now)
        self.assertEqual(events, ["wake"])

        # Non-positive remaining does not call wake_check or sleep.
        events.clear()
        with patch("vibebaton.engine.asyncio.sleep", side_effect=fake_sleep):
            woke_zero = await self.engine._wait_provider_cooldown(
                self.run_id, "claude_sub", 0.0, wake_check=lambda: events.append("wake") or True,
            )
        self.assertFalse(woke_zero)
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()

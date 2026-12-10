"""Scene routing fixtures and engine contracts, with no real provider calls or cooldown waits."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.test_engine_lean_flow import PLANNER_HEADER, ROLES
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton import scene_mode
from vibebaton.cli_runner import CLIResult, CLIStatus
from vibebaton.config import ProviderConfig
from vibebaton.engine import _SCENE_PLAN_RULES, _SMALL_PROJECT_PLAN_RULES
from vibebaton.schemas import PlanDAG, RunStatus, VerdictKind


PRIMARY = "primary:frontend-model"
BACKUP = "backup:alternate-model"
LINEUP_OVERRIDES = {role: f"lineup:{role}-lineup" for role in ROLES}
SCENE_TABLE = {"frontend_core": {"execute": [PRIMARY, BACKUP], "review": [BACKUP]}}
FRONTEND_RFC = (
    "# Improve the settings page\n\n"
    "Update `web/src/Settings.tsx` and `web/src/settings.css`.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    "```bash\nnpm run build\n```\n"
)


def cli_result(status: CLIStatus = "ok", text: str = "", *, retry_after_sec: float | None = None) -> CLIResult:
    return CLIResult(
        status, 0 if status == "ok" else 1, text, "" if status == "ok" else status, 0, [],
        retry_after_sec=retry_after_sec,
    )


def verdict_result(verdict: str = "PASS") -> CLIResult:
    return cli_result(text=json.dumps({"verdict": verdict, "summary": f"Fixture verdict: {verdict}"}))


class SceneEngineHarness(EngineHarness):
    """Launch with `scenes={"version": 1, "table": ...}` and script replies by role or target."""

    def setUp(self) -> None:
        super().setUp()
        self.calls: list[tuple[str, str, str]] = []
        self.prompts: dict[str, str] = {}
        self.target_results: dict[str, CLIResult] = {}
        self.role_results = {role: verdict_result() for role in ("micro_orchestrator", "milestone_reviewer")}
        self.cli.side_effect = self.call_cli

    def write_config(self, *, poll_interval_sec: float) -> None:
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": poll_interval_sec},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "policies": {"auto_resolve_merge_conflicts": False},
            "providers": {name: {} for name in ("primary", "backup", "lineup", "configured")},
            "roles": {role: {"provider": "configured", "model": f"{role}-default"} for role in ROLES},
        }), encoding="utf-8")

    def launch(
        self, size: str = "medium", *, plan_path: Path | None = None,
        model_overrides: dict[str, str] | None = None, rfc_text: str | None = None, **selection: object,
    ) -> str:
        if rfc_text is not None:
            self.rfc_path.write_text(rfc_text, encoding="utf-8")
        overrides = LINEUP_OVERRIDES if model_overrides is None else model_overrides
        lineup = {
            "size": size, "model_overrides": overrides,
            "roles": {role: target.partition(":")[0] for role, target in overrides.items()},
        }
        run_id = self.store.create_run(self.repo, self.rfc_path, plan_path=plan_path, model_overrides=overrides)
        self.store.log_event(run_id, "guided_launch_selection", payload={"lineup": lineup, **selection})
        return run_id

    async def call_cli(
        self, provider: ProviderConfig, *, model: str, prompt: str, extra_env: dict[str, str], **kwargs: object,
    ) -> CLIResult:
        role = extra_env["VIBEBATON_ROLE"]
        self.calls.append((role, provider.name, model))
        self.prompts[role] = prompt
        target = f"{provider.name}:{model}"
        if target in self.target_results:
            return self.target_results[target]
        return self.role_results.get(role, cli_result())

    def events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.store.get_events(run_id, limit=-1) if event["kind"] == kind]

    def cool_down(self, provider: str) -> None:
        self.store.trigger_provider_cooldown(provider, backoff_schedule=[300], reason="fixture cooldown")


class PreferredTargetTests(SceneEngineHarness):
    async def invoke(self, run_id: str, *preferred: str) -> tuple[CLIResult, str]:
        with patch("vibebaton.engine.asyncio.sleep", side_effect=AssertionError("Unexpected cooldown wait")):
            result = await self.engine._invoke_role(
                run_id, "critical_executor", "Build", self.repo, "T1_exec_1", LINEUP_OVERRIDES,
                task_id="T1", milestone_id="M1", preferred=preferred,
            )
        self.assertEqual(self.events(run_id, "quota_cooldown_wait"), [])
        return result

    def assert_fallbacks(self, run_id: str, *expected: tuple[str, str]) -> None:
        events = self.events(run_id, "scene_fallback")
        self.assertEqual(len(events), len(expected))
        role = "critical_executor"
        for event, (target, reason) in zip(events, expected):
            self.assertEqual((event["actor"], event["task_id"], event["milestone_id"]), (role, "T1", "M1"))
            self.assertEqual(event["message"], f"{target} unavailable ({reason}); trying the next target for {role}")
            self.assertEqual(json.loads(event["payload_json"]), {"role": role, "target": target, "reason": reason})

    async def test_dispatch_skips_cooldown_without_events_and_defaults_to_waiting(self) -> None:
        run_id = self.launch()
        cfg = self.engine.cfg
        self.cool_down("primary")
        before = self.store.get_events(run_id, limit=-1)
        args = (run_id, cfg, "critical_executor", cfg.providers["primary"], "frontend-model", "Build", self.repo, "T1")

        async def expire_cooldown(_seconds: float) -> None:
            self.store.reset_provider_backoff("primary")

        with patch("vibebaton.engine.asyncio.sleep", side_effect=expire_cooldown) as sleep:
            self.assertIsNone(await self.engine._dispatch_provider(*args, record_role=True, skip_on_cooldown=True))
            self.assertEqual(self.store.get_events(run_id, limit=-1), before)
            self.cli.assert_not_called()
            sleep.assert_not_awaited()

            result = await self.engine._dispatch_provider(*args, record_role=True)
            self.assertEqual(result, cli_result())
            sleep.assert_awaited_once()
        self.cli.assert_awaited_once()
        self.assertEqual([e["kind"] for e in self.store.get_events(run_id, limit=-1)[len(before):]], [
            "quota_cooldown_wait", "role_invoked", "role_completed",
        ])

    async def test_preferred_cooldown_uses_backup(self) -> None:
        run_id = self.launch()
        self.cool_down("primary")
        self.assertEqual(await self.invoke(run_id, PRIMARY, BACKUP), (cli_result(), BACKUP))
        self.assertEqual(self.calls, [("critical_executor", "backup", "alternate-model")])
        self.assert_fallbacks(run_id, (PRIMARY, "cooldown"))

    async def test_preferred_cooldown_is_rechecked_after_acquiring_slot(self) -> None:
        run_id = self.launch()
        provider_slot = self.engine._provider_slot

        @asynccontextmanager
        async def slot(provider: ProviderConfig):
            async with provider_slot(provider):
                if provider.name == "primary":
                    self.cool_down("primary")
                yield

        with patch.object(self.engine, "_provider_slot", side_effect=slot):
            self.assertEqual(await self.invoke(run_id, PRIMARY, BACKUP), (cli_result(), BACKUP))
        self.assertEqual(self.calls, [("critical_executor", "backup", "alternate-model")])
        self.assert_fallbacks(run_id, (PRIMARY, "cooldown"))

    async def test_preferred_rate_limit_records_quota_then_immediately_uses_backup(self) -> None:
        run_id = self.launch()
        self.target_results[PRIMARY] = cli_result("rate_limited", retry_after_sec=81)
        self.assertEqual(await self.invoke(run_id, PRIMARY, BACKUP), (cli_result(), BACKUP))
        self.assertGreater(self.store.get_provider_cooldown("primary"), 0)
        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "frontend-model"), ("critical_executor", "backup", "alternate-model"),
        ])
        (quota,) = self.events(run_id, "quota_rate_limited")
        self.assertEqual((quota["actor"], quota["task_id"], quota["milestone_id"]), ("primary", "T1", "M1"))
        self.assertEqual(quota["message"], "primary hit rate limit; cooldown 81.0s")
        self.assertEqual(json.loads(quota["payload_json"]), {"model": "frontend-model", "wait_sec": 81.0})
        self.assert_fallbacks(run_id, (PRIMARY, "rate_limited"))
        self.assertEqual([e["kind"] for e in self.store.get_events(run_id, limit=-1)[-6:]], [
            "role_invoked", "role_completed", "quota_rate_limited", "scene_fallback", "role_invoked", "role_completed",
        ])

    async def test_preferred_auth_failure_uses_backup(self) -> None:
        run_id = self.launch()
        self.target_results[PRIMARY] = cli_result("auth_failed")
        self.assertEqual(await self.invoke(run_id, PRIMARY, BACKUP), (cli_result(), BACKUP))
        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "frontend-model"), ("critical_executor", "backup", "alternate-model"),
        ])
        self.assert_fallbacks(run_id, (PRIMARY, "auth_failed"))

    async def test_unavailable_preferred_targets_use_lineup(self) -> None:
        run_id = self.launch()
        self.target_results[PRIMARY] = cli_result("error")
        lineup = LINEUP_OVERRIDES["critical_executor"]
        self.assertEqual(await self.invoke(run_id, "missing:model", PRIMARY), (cli_result(), lineup))
        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "frontend-model"), ("critical_executor", "lineup", "critical_executor-lineup"),
        ])
        self.assert_fallbacks(run_id, ("missing:model", "provider_missing"), (PRIMARY, "error"))

    async def test_lineup_target_ends_preferred_search(self) -> None:
        run_id = self.launch()
        lineup = LINEUP_OVERRIDES["critical_executor"]
        with patch.object(self.engine, "_dispatch_provider", wraps=self.engine._dispatch_provider) as dispatch:
            self.assertEqual(await self.invoke(run_id, lineup, BACKUP), (cli_result(), lineup))
        self.assertEqual(self.calls, [("critical_executor", "lineup", "critical_executor-lineup")])
        dispatch.assert_awaited_once()
        self.assertFalse(dispatch.await_args.kwargs.get("skip_on_cooldown", False))
        self.assert_fallbacks(run_id)


class ScenePlanTests(SceneEngineHarness):
    def planner_reply(self, *tasks: dict[str, Any]) -> None:
        self.role_results["tactical_planner"] = cli_result(text=json.dumps({
            "rfc_version": "v1", "complexity_tier": "S", "summary": "Planner fixture",
            "milestones": [{"id": "M1", "title": "Build", "tasks": tasks}],
        }))

    async def plan(self, run_id: str) -> PlanDAG:
        run = self.store.get_run(run_id)
        rfc = Path(run["rfc_snapshot_path"]).read_text(encoding="utf-8")
        plan = await self.engine._ensure_plan(run_id, run, rfc, json.loads(run["model_overrides_json"]))
        self.assertIsNotNone(plan)
        return plan

    def plan_file_tasks(self, run_id: str) -> list[dict[str, Any]]:
        plan_path = Path(self.store.get_run(run_id)["plan_path"])
        return [task for m in json.loads(plan_path.read_text(encoding="utf-8"))["milestones"] for task in m["tasks"]]

    def assert_domains(self, run_id: str, message: str, expected: dict[str, dict[str, str]]) -> None:
        (event,) = self.events(run_id, "scene_domains_resolved")
        self.assertEqual((event["actor"], event["message"]), ("engine", message))
        self.assertEqual(json.loads(event["payload_json"]), {"tasks": expected})
        domains = {task_id: item["domain"] for task_id, item in expected.items()}
        self.assertEqual({t["id"]: t["domain"] for t in self.plan_file_tasks(run_id)}, domains)
        self.assertEqual({t["id"]: json.loads(t["spec_json"])["domain"] for t in self.store.get_tasks(run_id)}, domains)

    async def test_scene_table_is_completed_and_invalid_selections_are_ignored(self) -> None:
        run_id = self.launch(scenes={"version": 1, "table": SCENE_TABLE})
        table = self.engine._run_scene_table(run_id)
        self.assertEqual(set(table), set(scene_mode.SCENE_IDS))
        self.assertEqual(table["frontend_core"], SCENE_TABLE["frontend_core"])
        self.assertEqual(table["backend_bulk"], {"execute": [], "review": []})
        for scenes in (None, [], {"version": 1}, {"table": {"frontend_core": {"execute": ["bad"]}}}):
            with self.subTest(scenes=scenes):
                self.assertIsNone(self.engine._run_scene_table(self.launch(scenes=scenes)))

    async def test_scene_planning_prompt_order_and_domain_persistence(self) -> None:
        self.planner_reply(
            {"id": "T1", "title": "Settings page", "allowed_paths": ["web/src/Settings.tsx"]},
            {"id": "T2", "title": "Release notes", "domain": "copy"},
            {"id": "T3", "title": "Update API"},
        )
        run_id = self.launch("small", rfc_text=FRONTEND_RFC, lean_flow=False, scenes={"version": 1, "table": SCENE_TABLE})
        await self.plan(run_id)
        self.assertEqual(self.prompts["tactical_planner"],
                         PLANNER_HEADER + _SMALL_PROJECT_PLAN_RULES + _SCENE_PLAN_RULES + f"# Master RFC\n\n{FRONTEND_RFC}")
        self.assert_domains(run_id, "Task domains: 1 backend, 1 frontend, 1 copy", {
            "T1": {"domain": "frontend", "source": "paths"},
            "T2": {"domain": "copy", "source": "planner"},
            "T3": {"domain": "backend", "source": "default"},
        })

    async def test_scene_lean_plan_infers_frontend_from_rfc_text(self) -> None:
        run_id = self.launch("small", rfc_text=FRONTEND_RFC, scenes={"version": 1, "table": SCENE_TABLE})
        await self.plan(run_id)
        self.cli.assert_not_awaited()
        self.assert_domains(run_id, "Task domains: 0 backend, 1 frontend, 0 copy", {
            "T1": {"domain": "frontend", "source": "text"},
        })

    async def test_restore_keeps_file_domains_without_inference_or_events(self) -> None:
        plan_path = self.repo / "saved-plan.json"
        plan_path.write_text(json.dumps({
            "milestones": [{"id": "M1", "title": "Saved", "tasks": [
                {"id": "T1", "title": "Keep recorded domain", "domain": "copy"},
                {"id": "T2", "title": "Older task", "allowed_paths": ["web/src/Settings.tsx"]},
            ]}],
        }), encoding="utf-8")
        before = plan_path.read_bytes()
        run_id = self.launch(plan_path=plan_path, scenes={"version": 1, "table": SCENE_TABLE})
        plan = await self.plan(run_id)
        self.cli.assert_not_awaited()
        self.assertEqual(self.events(run_id, "scene_domains_resolved"), [])
        self.assertEqual([task.domain for task in plan.milestones[0].tasks], ["copy", None])
        self.assertEqual(plan_path.read_bytes(), before)

    async def test_no_scene_run_preserves_prompt_dispatch_and_allocation(self) -> None:
        self.planner_reply({"id": "T1", "title": "Build", "tier": "critical", "assignee_role": "critical_executor",
                            "reviewer_role": None, "allowed_paths": ["web/src/Settings.tsx"]})
        run_id = self.launch(rfc_text=FRONTEND_RFC)
        with (
            patch.object(self.engine, "_invoke_role", wraps=self.engine._invoke_role) as invoke,
            patch.object(self.engine, "_run_milestone_gate_and_review", return_value=True),
        ):
            status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.prompts["tactical_planner"].encode(), (PLANNER_HEADER + f"# Master RFC\n\n{FRONTEND_RFC}").encode())
        self.assertEqual([call.kwargs.get("preferred", ()) for call in invoke.await_args_list], [(), ()])
        self.assertEqual(self.calls, [
            ("tactical_planner", "lineup", "tactical_planner-lineup"),
            ("critical_executor", "lineup", "critical_executor-lineup"),
        ])
        for kind in ("scene_domains_resolved", "scene_fallback", "task_scene_review_unresolved"):
            self.assertEqual(self.events(run_id, kind), [])
        (allocation,) = self.events(run_id, "task_allocated")
        self.assertEqual(set(json.loads(allocation["payload_json"])), {
            "task_id", "provider", "model", "reason", "budget_profile", "pinned",
        })
        (task,) = self.plan_file_tasks(run_id)
        self.assertNotIn("domain", task)


class SceneReviewTests(SceneEngineHarness):
    async def test_review_forwards_preferred_and_only_explicit_wait_budget(self) -> None:
        run_id = self.launch()
        with patch.object(self.engine, "_invoke_role", wraps=self.engine._invoke_role) as invoke:
            review_args = dict(
                run_id=run_id, reviewer_role="micro_orchestrator", target_id="T1", context_title="Settings page",
                acceptance_criteria=[], diff_text="", workdir=self.repo, artifact_key="T1_review_1",
                overrides=LINEUP_OVERRIDES,
            )
            verdict = await self.engine._run_review(**review_args)
            self.assertEqual(verdict.verdict, VerdictKind.PASS)
            self.assertEqual(invoke.await_args.kwargs["preferred"], ())
            self.assertNotIn("max_rate_limit_waits", invoke.await_args.kwargs)

            verdict = await self.engine._run_review(**review_args, preferred=(BACKUP,), max_rate_limit_waits=0)
            self.assertEqual(verdict.verdict, VerdictKind.PASS)
            self.assertEqual(invoke.await_args.kwargs["preferred"], (BACKUP,))
            self.assertEqual(invoke.await_args.kwargs["max_rate_limit_waits"], 0)
        self.assertEqual(self.calls, [
            ("micro_orchestrator", "lineup", "micro_orchestrator-lineup"),
            ("micro_orchestrator", "backup", "alternate-model"),
        ])

"""Scene routing fixtures and engine contracts, with no real provider calls or cooldown waits."""

from __future__ import annotations

import asyncio
import errno
import json
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from tests.test_engine_lean_flow import PLANNER_HEADER, ROLES
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton import evidence, scene_mode
from vibebaton.cli_runner import CLIResult, CLIStatus, run_provider_cli
from vibebaton.config import HotReloadConfig, ProviderConfig
from vibebaton.engine import OrchestrationEngine, _SCENE_PLAN_RULES, _SMALL_PROJECT_PLAN_RULES
from vibebaton.gates import GateCommandResult, GateSuiteResult
from vibebaton.git_ops import _run_git
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus, TaskTier, VerdictKind


PRIMARY = "primary:frontend-model"
BACKUP = "backup:alternate-model"
LINEUP_OVERRIDES = {role: f"lineup:{role}-lineup" for role in ROLES}
CODEX_FAST = "codex_sub:gpt-6.2-sol@high+fast"
# A Codex command written before the `{speed}` placeholder existed. It is spelled out here: a test that
# reads the checkout's own .baton/baton.toml behaves differently on a machine whose copy was edited.
CODEX_COMMAND_WITHOUT_SPEED = [
    "codex", "exec", "--json", "--model", "{model_name}", "-c", 'model_reasoning_effort="{effort}"',
    "-s", "workspace-write", "-c", 'approval_policy="never"', "-o", "{output_file}", "-",
]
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


def completed_cli_process(stdout: str, *, returncode: int = 0) -> SimpleNamespace:
    output = asyncio.StreamReader()
    output.feed_data(stdout.encode("utf-8"))
    output.feed_eof()
    return SimpleNamespace(
        stdin=None, stdout=output, stderr=None, returncode=returncode,
        wait=AsyncMock(return_value=returncode),
    )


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
        # These scripted replies cover the original scene handoff. Version 1 blocks it in test_repair_engine.
        run_id = self.store.create_run(self.repo, self.rfc_path, plan_path=plan_path, model_overrides=overrides)
        fx.legacy_sample(self.store, run_id)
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

    def configure_cli_commands(self, **commands: list[str]) -> None:
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        for provider, command in commands.items():
            config["providers"].setdefault(provider, {})["command"] = command
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.engine.config_loader.reload(force=True)

    def configure_codex_cli(self, **commands: list[str]) -> None:
        self.configure_cli_commands(codex_sub=CODEX_COMMAND_WITHOUT_SPEED, **commands)

    def assert_relay_calls(self, run_id: str, *expected: tuple[str, str, str]) -> None:
        timeline = evidence.derive_relay_timeline(self.store.get_events(run_id, limit=-1))
        bars = [bar for lane in timeline["lanes"] for bar in lane["bars"]]
        bars.sort(key=lambda bar: bar["event_id"])
        self.assertEqual(
            [(bar["role"], bar["model"], bar["status"]) for bar in bars],
            list(expected),
        )
        self.assertEqual(
            [(bar["task_id"], bar["milestone_id"], bar["open"]) for bar in bars],
            [("T1", "M1", False)] * len(expected),
        )


class PreferredTargetTests(SceneEngineHarness):
    async def invoke(self, run_id: str, *preferred: str) -> tuple[CLIResult, str]:
        result = await asyncio.wait_for(
            self.engine._invoke_role(
                run_id, "critical_executor", "Build", self.repo, "T1_exec_1", LINEUP_OVERRIDES,
                task_id="T1", milestone_id="M1", preferred=preferred,
            ),
            timeout=10,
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

    async def test_unstartable_cli_uses_backup_or_lineup(self) -> None:
        binary = self.repo / "invalid.exe"
        self.configure_cli_commands(
            primary=[str(binary)],
            backup=[sys.executable, "-c", "pass"],
            lineup=[sys.executable, "-c", "pass"],
        )
        invalid_win_exe = OSError(errno.ENOEXEC, "Invalid executable format", str(binary))
        invalid_win_exe.winerror = 193  # type: ignore[attr-defined]
        wrong_win_arch = OSError(errno.EINVAL, "Incompatible executable architecture", str(binary))
        wrong_win_arch.winerror = 216  # type: ignore[attr-defined]
        invalid_posix_exe = OSError(errno.ENOEXEC, "Exec format error", str(binary))
        directory_exe = IsADirectoryError(errno.EISDIR, "Is a directory", str(binary))
        denied_exe = PermissionError(errno.EACCES, "Permission denied", str(binary))
        routes = (((PRIMARY, BACKUP), BACKUP), ((PRIMARY,), LINEUP_OVERRIDES["critical_executor"]))

        for error in (invalid_win_exe, wrong_win_arch, invalid_posix_exe, directory_exe, denied_exe):
            for targets, expected in routes:
                provider = expected.partition(":")[0]
                reply = f"{provider} started"
                with (
                    self.subTest(error=error, targets=targets),
                    patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
                    patch("vibebaton.cli_runner.asyncio.create_subprocess_exec",
                          side_effect=[error, completed_cli_process(reply)]) as spawn,
                ):
                    run_id = self.launch()
                    result, actor = await self.invoke(run_id, *targets)
                    self.assertEqual((result.status, actor), ("ok", expected))
                    self.assertEqual(result.text.strip(), reply)
                    self.assertEqual([
                        call.kwargs["env"]["VIBEBATON_PROVIDER"] for call in spawn.await_args_list
                    ], ["primary", provider])
                    self.assert_fallbacks(run_id, (PRIMARY, "error"))
                    self.assertEqual([
                        json.loads(event["payload_json"])["status"] for event in self.events(run_id, "role_completed")
                    ], ["error", "ok"])

    async def test_unstartable_lineup_reviewer_propagates_without_model_retry(self) -> None:
        role = "micro_orchestrator"
        binary = self.repo / "invalid.exe"
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["roles"][role]["fallback"] = [{"provider": "backup", "model": "alternate-model"}]
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.configure_cli_commands(
            primary=[sys.executable, "-c", "pass"],
            lineup=[str(binary)],
            backup=[sys.executable, "-c", "pass"],
        )
        invalid_win_exe = OSError(errno.ENOEXEC, "Invalid executable format", str(binary))
        invalid_win_exe.winerror = 193  # type: ignore[attr-defined]

        for preferred in ((), (PRIMARY,)):
            with self.subTest(preferred=preferred):
                selection = {"scenes": {"version": 1, "table": {
                    "frontend_core": {"review": list(preferred)},
                }}} if preferred else {}
                run_id = self.launch(**selection)
                before = len(self.store.get_events(run_id, limit=-1))
                startup_outcomes = [completed_cli_process("scene failed", returncode=1)] if preferred else []
                retry = completed_cli_process(verdict_result().text)
                with (
                    patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
                    patch("vibebaton.cli_runner.asyncio.create_subprocess_exec",
                          side_effect=[*startup_outcomes, invalid_win_exe, retry]) as spawn,
                    self.assertRaises(OSError) as raised,
                ):
                    await self.engine._run_review(
                        run_id=run_id, reviewer_role=role, target_id="T1", context_title="Settings page",
                        acceptance_criteria=[], diff_text="", workdir=self.repo, artifact_key="T1_review_1",
                        overrides=LINEUP_OVERRIDES, preferred=preferred,
                    )
                self.assertIs(raised.exception, invalid_win_exe)
                self.assertEqual(
                    [call.kwargs["env"]["VIBEBATON_PROVIDER"] for call in spawn.await_args_list],
                    ["primary", "lineup"] if preferred else ["lineup"],
                )
                expected = ["role_invoked", "role_completed", "scene_fallback"] if preferred else []
                self.assertEqual(
                    [event["kind"] for event in self.store.get_events(run_id, limit=-1)[before:]],
                    [*expected, "role_invoked"],
                )

    async def test_lineup_reviewer_template_error_still_propagates_without_core_recovery(self) -> None:
        self.configure_codex_cli()
        role = "micro_orchestrator"
        overrides = {**LINEUP_OVERRIDES, role: CODEX_FAST}
        run_id = self.launch(model_overrides=overrides)
        with (
            patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
            patch(
                "vibebaton.cli_runner.asyncio.create_subprocess_exec",
                side_effect=AssertionError("the CLI must not start"),  # a bare mock process never ends
            ) as spawn,
            self.assertRaisesRegex(ValueError, r"\{speed\}"),
        ):
            await self.engine._run_review(
                run_id=run_id, reviewer_role=role, target_id="T1", context_title="Settings page",
                acceptance_criteria=[], diff_text="", workdir=self.repo, artifact_key="T1_review_1",
                overrides=overrides,
            )
        spawn.assert_not_awaited()
        self.assertEqual(self.events(run_id, "role_completed"), [])

    async def test_subprocess_value_error_propagates_without_startup_recovery(self) -> None:
        self.configure_cli_commands(lineup=[sys.executable, "-c", "pass"])
        run_id = self.launch()
        startup_error = ValueError("illegal environment variable name")
        with (
            patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
            patch("vibebaton.cli_runner.asyncio.create_subprocess_exec", side_effect=startup_error) as spawn,
            self.assertRaises(ValueError) as raised,
        ):
            await self.invoke(run_id)
        self.assertIs(raised.exception, startup_error)
        spawn.assert_awaited_once()
        self.assertEqual(self.events(run_id, "role_completed"), [])
        self.assert_fallbacks(run_id)

    async def test_subprocess_errors_unrelated_to_the_executable_still_propagate(self) -> None:
        self.configure_cli_commands(primary=[sys.executable, "-c", "pass"])
        for error in (
            OSError(errno.EAGAIN, "Process quota exceeded"),
            OSError(errno.ENOMEM, "Out of memory"),
            OSError(errno.EMFILE, "Too many open files"),
            OSError(errno.ENFILE, "System file table full"),
            PermissionError(errno.EACCES, "cwd denied", str(self.repo)),
            FileNotFoundError(errno.ENOENT, "cwd missing", str(self.repo)),
        ):
            with self.subTest(error=error):
                run_id = self.launch()
                with (
                    patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
                    patch("vibebaton.cli_runner.asyncio.create_subprocess_exec", side_effect=error) as spawn,
                    self.assertRaises(OSError) as raised,
                ):
                    await self.invoke(run_id, PRIMARY, BACKUP)
                self.assertIs(raised.exception, error)
                spawn.assert_awaited_once()
                self.assert_fallbacks(run_id)

    async def test_fallback_artifacts_keep_each_cli_reply(self) -> None:
        self.configure_cli_commands(
            primary=[sys.executable, "-c", "pass"],
            backup=[sys.executable, "-c", "pass"],
        )
        run_id = self.launch()
        with (
            patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
            patch("vibebaton.cli_runner.asyncio.create_subprocess_exec", side_effect=[
                completed_cli_process("primary failed", returncode=1),
                completed_cli_process("backup succeeded"),
            ]),
        ):
            result, actor = await self.invoke(run_id, PRIMARY, BACKUP)
        self.assertEqual((result.status, actor), ("ok", BACKUP))
        events = self.store.get_events(run_id, limit=-1)
        replies = {}
        keys = []
        for call in self.events(run_id, "role_invoked"):
            key = json.loads(call["payload_json"])["artifact_key"]
            keys.append(key)
            artifact = evidence.read_artifact(self.engine._runtime_dir(run_id), events, key)
            self.assertEqual(artifact["prompt"]["text"], "Build")
            replies[call["actor"]] = artifact["output"]["text"].strip()
        self.assertEqual(len(set(keys)), 2)
        self.assertIn("T1_exec_1", keys)
        self.assertEqual(replies, {
            "critical_executor:frontend-model": "primary failed",
            "critical_executor:alternate-model": "backup succeeded",
        })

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

    async def test_scene_lean_plan_infers_frontend_from_rfc_text_and_routes_execution(self) -> None:
        run_id = self.launch("small", rfc_text=FRONTEND_RFC, scenes={"version": 1, "table": SCENE_TABLE})
        with patch.object(self.engine, "_run_milestone_gate_and_review", return_value=True):
            status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.calls, [("critical_executor", "primary", "frontend-model")])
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


class SceneTaskTests(SceneEngineHarness):
    backend_execute = "primary:backend-model"
    core_scenes: scene_mode.SceneTable = {
        "backend_core": {"execute": [backend_execute], "review": [BACKUP]},
    }

    def setUp(self) -> None:
        super().setUp()
        self.core_task = TaskSpec(
            "T1", "Build API", tier=TaskTier.CRITICAL, assignee_role="critical_executor", reviewer_role=None,
        )
        self.git["create_worktree"].side_effect = (
            lambda _repo, workdir, *_args, **_kwargs: workdir.mkdir(parents=True, exist_ok=True)
        )
        self.diff = self.enterContext(patch("vibebaton.engine.get_diff_against", return_value="Fixture diff"))
        self.enterContext(patch.object(self.engine, "_run_milestone_gate_and_review", return_value=True))
        self.sleep = self.enterContext(patch(
            "vibebaton.engine.asyncio.sleep", wraps=asyncio.sleep,
            side_effect=AssertionError("Unexpected cooldown wait"),
        ))

    async def execute(
        self, task: TaskSpec, table: scene_mode.SceneTable | None, *,
        size: str = "medium", model_overrides: dict[str, str] | None = None,
    ) -> str:
        plan_path = self.repo / "task-plan.json"
        plan = PlanDAG("v1", "M", [MilestoneSpec("M1", "Build", tasks=[task])])
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        selection = {"scenes": {"version": 1, "table": table}} if table is not None else {}
        run_id = self.launch(size, plan_path=plan_path, model_overrides=model_overrides, **selection)
        await self.engine.execute_run(run_id)
        return run_id

    def assert_merged(self, run_id: str) -> None:
        run = self.store.get_run(run_id)
        self.assertEqual(run["status"], RunStatus.READY_FOR_FINAL_GATE.value, run["summary"])
        self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.PASSED.value)
        (event,) = self.events(run_id, "task_passed")
        self.assertEqual((event["task_id"], event["milestone_id"]), ("T1", "M1"))
        self.assertEqual(self.store.list_open_decisions(run_id), [])
        self.assertEqual(self.events(run_id, "waiting_human_decision"), [])

    def script_reviews(self, *verdicts: VerdictKind) -> None:
        replies = iter(verdicts)

        async def scripted_cli(
            provider: ProviderConfig, *, model: str, prompt: str, extra_env: dict[str, str], **kwargs: object,
        ) -> CLIResult:
            if extra_env["VIBEBATON_ROLE"] == "micro_orchestrator":
                self.role_results["micro_orchestrator"] = verdict_result(next(replies).value)
            return await self.call_cli(provider, model=model, prompt=prompt, extra_env=extra_env, **kwargs)

        self.cli.side_effect = scripted_cli

    def assert_unresolved(
        self, run_id: str, reason: str, verdict: VerdictKind | None, *, rejects: int = 0,
    ) -> None:
        (event,) = self.events(run_id, "task_scene_review_unresolved")
        task = self.store.get_task(run_id, "T1")
        saved = json.loads(task["last_review_json"]) if verdict is not None else None
        actor = saved["reviewer"] if saved is not None else "engine"
        self.assertEqual((event["actor"], event["task_id"], event["milestone_id"]), (actor, "T1", "M1"))
        self.assertEqual(event["message"], f"Scene review left open ({reason}); the milestone review decides")
        self.assertEqual(json.loads(event["payload_json"]), {
            "reason": reason, "verdict": verdict.value if verdict is not None else None,
            "summary": saved["summary"] if saved is not None else None, "review_reject_count": rejects,
        })
        if saved is not None:
            self.assertEqual(saved["verdict"], verdict.value)
        self.assertEqual(task["review_reject_count"], rejects)
        self.assert_merged(run_id)

    async def test_frontend_bulk_allocation_keeps_message_format_and_describes_scene(self) -> None:
        task = TaskSpec("T1", "Settings page", domain="frontend", reviewer_role=None)
        table = {"frontend_bulk": {"execute": [PRIMARY, BACKUP], "review": []}}

        run_id = await self.execute(task, table)

        self.assertEqual(self.calls, [("bulk_worker", "primary", "frontend-model")])
        (allocation,) = self.events(run_id, "task_allocated")
        self.assertEqual(allocation["message"], f"Allocated T1 to {PRIMARY}")
        self.assertEqual(json.loads(allocation["payload_json"]), {
            "task_id": "T1", "provider": "primary", "model": "frontend-model", "budget_profile": "balanced",
            "reason": f"Scene frontend_bulk: {PRIMARY}; the lineup is the fallback.",
            "pinned": False, "scene": "frontend_bulk", "domain": "frontend",
        })
        self.assert_merged(run_id)

    async def test_execution_error_falls_back_to_lineup(self) -> None:
        task = TaskSpec("T1", "Settings page", domain="frontend", reviewer_role=None)
        self.target_results[PRIMARY] = cli_result("error")

        run_id = await self.execute(task, {"frontend_bulk": {"execute": [PRIMARY]}})

        self.assertEqual(self.calls, [
            ("bulk_worker", "primary", "frontend-model"), ("bulk_worker", "lineup", "bulk_worker-lineup"),
        ])
        (fallback,) = self.events(run_id, "scene_fallback")
        self.assertEqual(json.loads(fallback["payload_json"]), {"role": "bulk_worker", "target": PRIMARY, "reason": "error"})
        self.assertEqual(self.events(run_id, "task_exec_error"), [])
        self.assert_merged(run_id)

    async def test_scene_executor_startup_errors_use_backup_or_lineup(self) -> None:
        self.sleep.side_effect = None  # Let the real CLI runner poll the completed fixture process.
        binary = self.repo / "admin.exe"
        command = [sys.executable, "-c", "pass"]
        self.configure_cli_commands(primary=[str(binary)], backup=command, lineup=command)

        elevation_error = OSError(errno.EINVAL, "The requested operation requires elevation", str(binary))
        elevation_error.winerror = 740  # type: ignore[attr-defined]
        busy_error = OSError(errno.ETXTBSY, "Text file busy", str(binary))
        routes = (([self.backend_execute, BACKUP], BACKUP), ([self.backend_execute], LINEUP_OVERRIDES["critical_executor"]))
        for startup_error in (elevation_error, busy_error):
            for targets, target in routes:
                provider, _, model = target.partition(":")
                with (
                    self.subTest(error=startup_error, target=target),
                    patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
                    patch("vibebaton.cli_runner.asyncio.create_subprocess_exec",
                          side_effect=[startup_error, completed_cli_process("built")]) as spawn,
                ):
                    run_id = await self.execute(self.core_task, {"backend_core": {"execute": targets}})
                    self.assert_merged(run_id)
                    self.assertEqual(
                        [call.kwargs["env"]["VIBEBATON_PROVIDER"] for call in spawn.await_args_list],
                        ["primary", provider],
                    )
                    (fallback,) = self.events(run_id, "scene_fallback")
                    self.assertEqual(json.loads(fallback["payload_json"]), {
                        "role": "critical_executor", "target": self.backend_execute, "reason": "error",
                    })
                    self.assert_relay_calls(
                        run_id, ("critical_executor", "backend-model", "error"), ("critical_executor", model, "ok"),
                    )

    async def test_invalid_provider_environment_falls_back_for_execution_and_core_review(self) -> None:
        self.sleep.side_effect = None  # Let the CLI runner poll the completed fixture processes.
        command = [sys.executable, "-c", "pass"]
        real_spawn = asyncio.create_subprocess_exec
        invalid_key = "INVALID=NAME"
        build_role = "critical_executor"
        review_role = "micro_orchestrator"

        async def spawn_cli(*args: str, env: dict[str, str], **kwargs: Any) -> asyncio.subprocess.Process | SimpleNamespace:
            if invalid_key in env:
                return await real_spawn(*args, env=env, **kwargs)
            if env["VIBEBATON_ROLE"] == build_role:
                return completed_cli_process("built")
            return completed_cli_process(verdict_result().text)

        for failed_provider, failed_role, failed_target in (
            ("primary", build_role, self.backend_execute),
            ("backup", review_role, BACKUP),
        ):
            with self.subTest(role=failed_role):
                config = json.loads(self.config_path.read_text(encoding="utf-8"))
                for provider in ("primary", "backup", "lineup"):
                    config["providers"][provider] = {
                        "command": command,
                        "env": {invalid_key: "fixture"} if provider == failed_provider else {},
                    }
                self.config_path.write_text(json.dumps(config), encoding="utf-8")
                self.engine.config_loader.reload(force=True)

                with (
                    patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
                    patch("vibebaton.cli_runner.asyncio.create_subprocess_exec", side_effect=spawn_cli) as spawn,
                ):
                    run_id = await self.execute(self.core_task, self.core_scenes)

                self.assert_merged(run_id)
                (fallback,) = self.events(run_id, "scene_fallback")
                self.assertEqual(json.loads(fallback["payload_json"]), {
                    "role": failed_role, "target": failed_target, "reason": "error",
                })
                build_target = LINEUP_OVERRIDES[build_role] if failed_role == build_role else self.backend_execute
                review_target = LINEUP_OVERRIDES[review_role] if failed_role == review_role else BACKUP
                expected_calls = [(build_role, build_target, "ok"), (review_role, review_target, "ok")]
                expected_calls.insert(0 if failed_role == build_role else 1, (failed_role, failed_target, "error"))
                self.assertEqual(
                    [(env["VIBEBATON_ROLE"], f'{env["VIBEBATON_PROVIDER"]}:{env["VIBEBATON_MODEL"]}')
                     for env in (call.kwargs["env"] for call in spawn.await_args_list)],
                    [(role, target) for role, target, _ in expected_calls],
                )
                self.assert_relay_calls(run_id, *[
                    (role, target.partition(":")[2], status) for role, target, status in expected_calls
                ])
                (review,) = self.events(run_id, "task_review_passed")
                self.assertEqual(review["actor"], review_target)

    async def test_default_codex_target_without_speed_placeholder_uses_backup_or_lineup(self) -> None:
        self.sleep.side_effect = None  # Let the real CLI runner poll the completed fixture process.
        self.configure_codex_cli(
            backup=[sys.executable, "-c", "pass"],
            lineup=[sys.executable, "-c", "pass"],
        )
        primary = CODEX_FAST
        for targets, provider in (([primary, BACKUP], "backup"), ([primary], "lineup")):
            with self.subTest(provider=provider):
                with (
                    patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
                    patch("vibebaton.cli_runner.asyncio.create_subprocess_exec",
                          return_value=completed_cli_process("built")) as spawn,
                ):
                    run_id = await self.execute(self.core_task, {"backend_core": {"execute": targets}})
                self.assert_merged(run_id)
                spawn.assert_awaited_once()
                self.assertEqual(spawn.await_args.kwargs["env"]["VIBEBATON_PROVIDER"], provider)
                (fallback,) = self.events(run_id, "scene_fallback")
                self.assertEqual(json.loads(fallback["payload_json"]), {
                    "role": "critical_executor", "target": primary, "reason": "error",
                })
                completed = [json.loads(event["payload_json"]) for event in self.events(run_id, "role_completed")]
                self.assertEqual(
                    [(event["provider"], event["status"]) for event in completed],
                    [("codex_sub", "error"), (provider, "ok")],
                )
                self.assertEqual(self.events(run_id, "quota_cooldown_wait"), [])

    async def test_missing_provider_allocates_next_configured_target_or_lineup(self) -> None:
        task = TaskSpec("T1", "Settings page", domain="frontend", reviewer_role=None)
        missing = "missing:frontend-model"
        for targets, provider, model in (
            ([missing, BACKUP], "backup", "alternate-model"),
            ([missing], "lineup", "bulk_worker-lineup"),
        ):
            with self.subTest(targets=targets):
                self.calls.clear()
                run_id = await self.execute(task, {"frontend_bulk": {"execute": targets}})

                self.assertEqual(self.calls, [("bulk_worker", provider, model)])
                (allocation,) = self.events(run_id, "task_allocated")
                payload = json.loads(allocation["payload_json"])
                self.assertEqual((payload["provider"], payload["model"]), (provider, model))
                self.assertEqual(allocation["message"], f"Allocated T1 to {provider}:{model}")
                (fallback,) = self.events(run_id, "scene_fallback")
                self.assertEqual(json.loads(fallback["payload_json"]), {
                    "role": "bulk_worker", "target": missing, "reason": "provider_missing",
                })
                self.assert_merged(run_id)

    async def test_execution_error_falls_back_to_resolved_pin_without_role_override(self) -> None:
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["roles"]["bulk_worker"]["fallback"] = [{"provider": "lineup", "model": "pinned-model"}]
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.engine.config_loader.reload(force=True)
        task = TaskSpec(
            "T1", "Settings page", domain="frontend", reviewer_role=None,
            assigned_model="lineup:pinned-model", pinned=True,
        )
        self.target_results[PRIMARY] = cli_result("error")

        run_id = await self.execute(task, {"frontend_bulk": {"execute": [PRIMARY]}}, model_overrides={})

        self.assertEqual(self.calls, [
            ("bulk_worker", "primary", "frontend-model"), ("bulk_worker", "lineup", "pinned-model"),
        ])
        self.assertEqual(len(self.events(run_id, "scene_fallback")), 1)
        self.assert_merged(run_id)

    async def test_unoverridden_role_uses_config_default_and_does_not_step_up(self) -> None:
        task = TaskSpec(
            "T1", "Settings page", domain="frontend", reviewer_role=None, verify_cmd="verify", max_self_heal=1,
        )
        table = {"frontend_bulk": {"execute": [PRIMARY]}, "frontend_core": {"execute": [BACKUP]}}
        overrides = {role: target for role, target in LINEUP_OVERRIDES.items() if role != "bulk_worker"}
        self.target_results[PRIMARY] = cli_result("error")
        passing = GateSuiteResult(True, [])
        failing = GateSuiteResult(False, [])
        with (
            patch("vibebaton.engine.run_gate_suite", side_effect=[failing, failing, passing]),
            patch("vibebaton.engine.compute_step_up_target", return_value=("configured", "higher-effort")) as step_up,
        ):
            run_id = await self.execute(task, table, model_overrides=overrides)

        self.assertEqual(self.calls, [
            ("bulk_worker", "primary", "frontend-model"), ("bulk_worker", "configured", "bulk_worker-default"),
            ("bulk_worker", "primary", "frontend-model"), ("bulk_worker", "configured", "bulk_worker-default"),
            ("critical_executor", "backup", "alternate-model"),
        ])
        self.assertEqual(len(self.events(run_id, "mechanical_gate_caught")), 2)
        self.assertEqual(len(self.events(run_id, "task_escalated")), 1)
        self.assertEqual(self.events(run_id, "task_step_up"), [])
        step_up.assert_not_called()
        allocations = [json.loads(e["payload_json"]) for e in self.events(run_id, "task_allocated")]
        self.assertEqual([p["scene"] for p in allocations], ["frontend_bulk", "frontend_bulk", "frontend_core"])
        self.assert_merged(run_id)

    async def test_bulk_review_prefers_scene_and_falls_back_to_lineup_on_error(self) -> None:
        task = TaskSpec("T1", "Settings page", domain="frontend")
        table = {"frontend_bulk": {"execute": [PRIMARY], "review": [BACKUP]}}
        preferred_calls = [("bulk_worker", "primary", "frontend-model"), ("micro_orchestrator", "backup", "alternate-model")]
        for result, expected in (
            (verdict_result(), preferred_calls),
            (cli_result("error"), preferred_calls + [("micro_orchestrator", "lineup", "micro_orchestrator-lineup")]),
        ):
            with self.subTest(status=result.status):
                self.calls.clear()
                self.target_results[BACKUP] = result
                run_id = await self.execute(task, table)

                self.assertEqual(self.calls, expected)
                fallbacks = [json.loads(e["payload_json"]) for e in self.events(run_id, "scene_fallback")]
                self.assertEqual(fallbacks, [] if result.status == "ok" else [
                    {"role": "micro_orchestrator", "target": BACKUP, "reason": "error"},
                ])
                (passed,) = self.events(run_id, "task_review_passed")
                self.assertEqual(passed["actor"], ":".join(expected[-1][1:]))
                self.assert_merged(run_id)

    async def test_backend_core_pass_uses_scene_execution_and_scene_review_artifact(self) -> None:
        run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "backend-model"), ("micro_orchestrator", "backup", "alternate-model"),
        ])
        for call in self.cli.await_args_list:
            self.assertNotIn("recover_startup_errors", call.kwargs)
        (allocation,) = self.events(run_id, "task_allocated")
        payload = json.loads(allocation["payload_json"])
        self.assertEqual((payload["scene"], payload["domain"]), ("backend_core", "backend"))
        worker, reviewer = self.events(run_id, "role_invoked")
        self.assertEqual(json.loads(worker["payload_json"])["artifact_key"], "T1_exec_1")
        self.assertEqual(json.loads(reviewer["payload_json"])["artifact_key"], "T1_scene_review_1")
        (passed,) = self.events(run_id, "task_review_passed")
        self.assertEqual((passed["actor"], passed["message"]), (BACKUP, "Fixture verdict: PASS"))
        self.diff.assert_called_once()
        self.assertIn("Fixture diff", self.prompts["micro_orchestrator"])
        self.assert_merged(run_id)

    async def test_core_minor_fix_retries_twice_then_merges(self) -> None:
        self.core_task.max_review_rejects = 2
        self.target_results[BACKUP] = verdict_result("MINOR_FIX")

        run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "backend-model"), ("micro_orchestrator", "backup", "alternate-model"),
        ] * 3)
        self.assertEqual([e["message"] for e in self.events(run_id, "task_review_rejected")], [
            "MINOR_FIX (#1): Fixture verdict: MINOR_FIX", "MINOR_FIX (#2): Fixture verdict: MINOR_FIX",
        ])
        self.assertIn("Reviewer requested MINOR_FIX. Address every blocking_issue:", self.prompts["critical_executor"])
        self.assertEqual(self.events(run_id, "task_escalated"), [])
        self.assert_unresolved(run_id, "rejects_exhausted", VerdictKind.MINOR_FIX, rejects=2)

    async def test_core_major_rework_retries_with_the_same_executor(self) -> None:
        self.script_reviews(VerdictKind.MAJOR_REWORK, VerdictKind.PASS)

        run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "backend-model"), ("micro_orchestrator", "backup", "alternate-model"),
        ] * 2)
        self.assertIn("Reviewer requested MAJOR_REWORK. Address every blocking_issue:", self.prompts["critical_executor"])
        (rejected,) = self.events(run_id, "task_review_rejected")
        self.assertEqual(rejected["message"], "MAJOR_REWORK (#1): Fixture verdict: MAJOR_REWORK")
        self.assertEqual(len(self.events(run_id, "task_review_passed")), 1)
        self.assertEqual(self.events(run_id, "task_escalated"), [])
        self.assert_merged(run_id)

    async def test_core_plan_amendment_merges_without_a_human_decision(self) -> None:
        self.target_results[BACKUP] = verdict_result("PLAN_AMENDMENT")

        run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.events(run_id, "plan_amendment_requested"), [])
        self.assert_unresolved(run_id, "plan_amendment", VerdictKind.PLAN_AMENDMENT)

    async def test_malformed_core_review_merges_on_the_first_attempt(self) -> None:
        self.target_results[BACKUP] = cli_result(text="invalid JSON")

        run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual([role for role, _, _ in self.calls], ["critical_executor", "micro_orchestrator"])
        self.assertEqual(self.events(run_id, "task_review_rejected"), [])
        self.assert_unresolved(run_id, "malformed_review", VerdictKind.MINOR_FIX)

    async def test_valid_core_rejection_can_start_with_the_parse_error_summary(self) -> None:
        summary = "Reviewer returned malformed JSON in the worker's output."
        replies = iter([cli_result(text=json.dumps({"verdict": "MINOR_FIX", "summary": summary})), verdict_result()])

        async def scripted_cli(provider: ProviderConfig, *, model: str, **kwargs: Any) -> CLIResult:
            if provider.name == "backup":
                self.target_results[BACKUP] = next(replies)
            return await self.call_cli(provider, model=model, **kwargs)

        self.cli.side_effect = scripted_cli
        run_id = await self.execute(self.core_task, self.core_scenes)

        (rejected,) = self.events(run_id, "task_review_rejected")
        self.assertEqual(rejected["message"], f"MINOR_FIX (#1): {summary}")
        self.assertEqual(len(self.events(run_id, "task_review_passed")), 1)
        self.assertEqual(self.events(run_id, "task_scene_review_unresolved"), [])
        self.assertEqual(self.store.get_task(run_id, "T1")["attempts"], 2)
        self.assert_merged(run_id)

    async def test_rate_limited_core_reviewers_merge_without_waiting(self) -> None:
        self.target_results[BACKUP] = cli_result("rate_limited", retry_after_sec=81)
        self.target_results[LINEUP_OVERRIDES["micro_orchestrator"]] = cli_result("rate_limited", retry_after_sec=81)

        run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "backend-model"), ("micro_orchestrator", "backup", "alternate-model"),
            ("micro_orchestrator", "lineup", "micro_orchestrator-lineup"),
        ])
        self.assertEqual(len(self.events(run_id, "quota_rate_limited")), 2)
        self.assertEqual(self.events(run_id, "quota_cooldown_wait"), [])
        self.assert_unresolved(run_id, "reviewer_unavailable", None)

    async def test_core_review_with_expired_logins_merges_without_a_human_decision(self) -> None:
        self.target_results[BACKUP] = cli_result("auth_failed")
        self.target_results[LINEUP_OVERRIDES["micro_orchestrator"]] = cli_result("auth_failed")

        run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual(self.calls, [
            ("critical_executor", "primary", "backend-model"), ("micro_orchestrator", "backup", "alternate-model"),
            ("micro_orchestrator", "lineup", "micro_orchestrator-lineup"),
        ])
        (fallback,) = self.events(run_id, "scene_fallback")
        self.assertEqual(json.loads(fallback["payload_json"])["reason"], "auth_failed")
        self.assert_unresolved(run_id, "reviewer_unavailable", None)

    async def test_core_review_with_unstartable_lineup_merges_the_verified_candidate(self) -> None:
        self.sleep.side_effect = None  # Let the real CLI runner poll the completed fixture processes.
        binary = self.repo / "invalid.exe"
        command = [sys.executable, "-c", "pass"]
        self.configure_cli_commands(primary=command, backup=command, lineup=[str(binary)])
        self.core_task.verify_cmd = "verify"
        passed_gate = GateSuiteResult(True, [GateCommandResult("verify", True, 0, "", "", 0.1)])
        startup_error = OSError(errno.ENOEXEC, "Invalid executable format", str(binary))
        startup_error.winerror = 193  # type: ignore[attr-defined]

        with (
            patch("vibebaton.engine.run_gate_suite", return_value=passed_gate),
            patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
            patch("vibebaton.cli_runner.asyncio.create_subprocess_exec", side_effect=[
                completed_cli_process("built"),
                completed_cli_process("scene reviewer failed", returncode=1),
                startup_error,
            ]) as spawn,
        ):
            run_id = await self.execute(self.core_task, self.core_scenes)

        self.assert_unresolved(run_id, "reviewer_unavailable", None)
        self.assertEqual(
            [(call.kwargs["env"]["VIBEBATON_ROLE"], call.kwargs["env"]["VIBEBATON_PROVIDER"])
             for call in spawn.await_args_list],
            [("critical_executor", "primary"), ("micro_orchestrator", "backup"), ("micro_orchestrator", "lineup")],
        )
        (fallback,) = self.events(run_id, "scene_fallback")
        self.assertEqual(json.loads(fallback["payload_json"]), {
            "role": "micro_orchestrator", "target": BACKUP, "reason": "error",
        })
        self.assert_relay_calls(
            run_id, ("critical_executor", "backend-model", "ok"),
            ("micro_orchestrator", "alternate-model", "error"),
            ("micro_orchestrator", "micro_orchestrator-lineup", "error"),
        )
        (receipt,) = self.events(run_id, "gate_receipt")
        payload = json.loads(receipt["payload_json"])
        self.assertTrue(payload["passed"])
        candidate_sha = payload["candidate_sha"]
        self.assertEqual(self.diff.call_args.kwargs["head_ref"], candidate_sha)
        self.assertEqual(self.git["merge_branch_into"].call_args.kwargs["source_sha"], candidate_sha)

    async def test_core_review_with_codex_template_error_merges_or_uses_lineup_fallback(self) -> None:
        self.sleep.side_effect = None  # Let the real CLI runner poll the completed fixture processes.
        command = [sys.executable, "-c", "pass"]
        self.configure_codex_cli(primary=command, backup=command, lineup=command)
        role = "micro_orchestrator"
        overrides = {**LINEUP_OVERRIDES, role: CODEX_FAST}
        self.core_task.verify_cmd = "verify"
        passed_gate = GateSuiteResult(True, [GateCommandResult("verify", True, 0, "", "", 0.1)])

        for with_fallback in (False, True):
            with self.subTest(with_fallback=with_fallback):
                config = json.loads(self.config_path.read_text(encoding="utf-8"))
                config["roles"][role]["fallback"] = (
                    [{"provider": "lineup", "model": "lineup-reviewer"}] if with_fallback else []
                )
                self.config_path.write_text(json.dumps(config), encoding="utf-8")
                self.engine.config_loader.reload(force=True)
                replies = [completed_cli_process("built"), completed_cli_process("scene reviewer failed", returncode=1)]
                expected_providers = ["primary", "backup"]
                expected_calls = [
                    ("critical_executor", "backend-model", "ok"), (role, "alternate-model", "error"),
                    (role, CODEX_FAST.partition(":")[2], "error"),
                ]
                if with_fallback:
                    replies.append(completed_cli_process(verdict_result().text))
                    expected_providers.append("lineup")
                    expected_calls.append((role, "lineup-reviewer", "ok"))
                with (
                    patch("vibebaton.engine.run_gate_suite", return_value=passed_gate),
                    patch("vibebaton.engine.run_provider_cli", new=run_provider_cli),
                    patch("vibebaton.cli_runner.asyncio.create_subprocess_exec", side_effect=replies) as spawn,
                ):
                    run_id = await self.execute(self.core_task, self.core_scenes, model_overrides=overrides)

                self.assertEqual(
                    [call.kwargs["env"]["VIBEBATON_PROVIDER"] for call in spawn.await_args_list], expected_providers,
                )
                (fallback,) = self.events(run_id, "scene_fallback")
                self.assertEqual(json.loads(fallback["payload_json"]), {
                    "role": role, "target": BACKUP, "reason": "error",
                })
                self.assert_relay_calls(run_id, *expected_calls)
                if with_fallback:
                    (passed,) = self.events(run_id, "task_review_passed")
                    self.assertEqual(passed["actor"], "lineup:lineup-reviewer")
                    self.assertEqual(self.events(run_id, "task_scene_review_unresolved"), [])
                    self.assert_merged(run_id)
                else:
                    self.assert_unresolved(run_id, "reviewer_unavailable", None)
                (receipt,) = self.events(run_id, "gate_receipt")
                candidate_sha = json.loads(receipt["payload_json"])["candidate_sha"]
                self.assertEqual(self.diff.call_args.kwargs["head_ref"], candidate_sha)
                self.assertEqual(self.git["merge_branch_into"].call_args.kwargs["source_sha"], candidate_sha)

    async def test_core_review_rejection_restores_the_self_heal_budget(self) -> None:
        self.core_task.verify_cmd = "verify"
        self.core_task.max_self_heal = 1
        self.script_reviews(VerdictKind.MINOR_FIX, VerdictKind.PASS)
        passing = GateSuiteResult(True, [])
        failing = GateSuiteResult(False, [])

        with patch("vibebaton.engine.run_gate_suite", side_effect=[failing, passing, failing, passing]):
            run_id = await self.execute(self.core_task, self.core_scenes)

        self.assertEqual([role for role, _, _ in self.calls], [
            "critical_executor", "critical_executor", "micro_orchestrator",
        ] * 2)
        self.assertEqual(len(self.events(run_id, "mechanical_gate_caught")), 2)
        self.assertEqual(len(self.events(run_id, "task_review_rejected")), 1)
        self.assertEqual(self.store.get_task(run_id, "T1")["self_heal_count"], 1)
        self.assert_merged(run_id)

    async def test_core_review_is_skipped_for_small_runs_and_empty_review_slots(self) -> None:
        for size, table in (
            ("small", self.core_scenes),
            ("medium", {"backend_core": {"execute": [self.backend_execute], "review": []}}),
        ):
            with self.subTest(size=size):
                self.calls.clear()
                run_id = await self.execute(self.core_task, table, size=size)

                self.assertEqual(self.calls, [("critical_executor", "primary", "backend-model")])
                self.diff.assert_not_called()
                self.assert_merged(run_id)

    async def test_core_without_scenes_keeps_allocation_payload_and_has_no_task_review(self) -> None:
        run_id = await self.execute(self.core_task, None)

        self.assertEqual(self.calls, [("critical_executor", "lineup", "critical_executor-lineup")])
        (allocation,) = self.events(run_id, "task_allocated")
        self.assertEqual(set(json.loads(allocation["payload_json"])), {
            "task_id", "provider", "model", "reason", "budget_profile", "pinned",
        })
        self.diff.assert_not_called()
        self.assert_merged(run_id)

    async def test_core_review_handles_hot_reload_role_removal_and_host_native_lineup(self) -> None:
        # 1. micro_orchestrator removed during task execution -> core review skipped cleanly and merged.
        original_cli = self.cli.side_effect

        async def remove_role_during_build(provider: Any, **kwargs: Any) -> CLIResult:
            res = await original_cli(provider, **kwargs)
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "critical_executor":
                config = json.loads(self.config_path.read_text(encoding="utf-8"))
                config["roles"].pop("micro_orchestrator", None)
                self.config_path.write_text(json.dumps(config), encoding="utf-8")
                self.engine.config_loader.reload(force=True)
            return res

        self.cli.side_effect = remove_role_during_build
        run_id = await self.execute(self.core_task, self.core_scenes)
        self.assertEqual(self.calls, [("critical_executor", "primary", "backend-model")])
        self.assert_merged(run_id)

        # 2. Lineup reviewer switched to host_native during build -> preferred scene reviewer still runs,
        # and if preferred fails, core review records reviewer_unavailable and merges.
        for scene_succeeds in (True, False):
            with self.subTest(scene_succeeds=scene_succeeds):
                self.write_config(poll_interval_sec=0.05)
                self.engine.config_loader.reload(force=True)
                self.calls.clear()

                async def retire_lineup_during_build(provider: Any, **kwargs: Any) -> CLIResult:
                    role = kwargs["extra_env"]["VIBEBATON_ROLE"]
                    self.calls.append((role, provider.name, kwargs["model"]))
                    if role == "critical_executor":
                        config = json.loads(self.config_path.read_text(encoding="utf-8"))
                        config["roles"]["micro_orchestrator"]["provider"] = "host_native"
                        config["providers"].pop("lineup", None)
                        self.config_path.write_text(json.dumps(config), encoding="utf-8")
                        self.engine.config_loader.reload(force=True)
                        return CLIResult("ok", 0, "built", "", 0.01, ["cli"])
                    if scene_succeeds:
                        return verdict_result()
                    return CLIResult("error", 1, "", "scene reviewer failed", 0.01, ["cli"])

                self.cli.side_effect = retire_lineup_during_build
                run_id = await self.execute(self.core_task, self.core_scenes)
                self.assertEqual(self.calls, [
                    ("critical_executor", "primary", "backend-model"),
                    ("micro_orchestrator", "backup", "alternate-model"),
                ])
                if scene_succeeds:
                    self.assertEqual(len(self.events(run_id, "task_review_passed")), 1)
                    self.assert_merged(run_id)
                else:
                    self.assert_unresolved(run_id, "reviewer_unavailable", None)


class CoreReviewMergeTests(unittest.IsolatedAsyncioTestCase):
    async def test_core_review_merges_only_the_commit_bound_to_the_gate_receipt(self) -> None:
        for verdict in ("PASS", "PLAN_AMENDMENT"):
            with self.subTest(verdict=verdict), LineageFixture() as fixture:
                config = fixture.root / "config.json"
                config.write_text(json.dumps({
                    "notifications": {"enabled": False},
                    "policies": {"auto_resolve_merge_conflicts": verdict == "PASS"},
                    "providers": {"worker": {}, "reviewer": {}},
                    "roles": {
                        "critical_executor": {"provider": "worker", "model": "worker-model"},
                        "micro_orchestrator": {"provider": "worker", "model": "lineup-review-model"},
                    },
                }), encoding="utf-8")
                store = fixture.open_db()
                engine = OrchestrationEngine(fixture.repo, HotReloadConfig(config), store)
                rfc = fixture.root / "rfc.md"
                rfc.write_text("# Build\n", encoding="utf-8")
                # The worker callback emits the original scene verdict and transfers an unresolved review.
                run_id = store.create_run(fixture.repo, rfc)
                fx.legacy_sample(store, run_id)
                store.log_event(run_id, "guided_launch_selection", payload={
                    "lineup": {"size": "medium"},
                    "scenes": {"version": 1, "table": {"backend_core": {"review": ["reviewer:scene-model"]}}},
                })
                verify = f'"{sys.executable}" -c "from pathlib import Path; assert Path(\'result.txt\').read_text() == \'verified\'"'
                task = TaskSpec(
                    "T1", "Build", tier=TaskTier.CRITICAL, assignee_role="critical_executor", reviewer_role=None,
                    allowed_paths=["result.txt"], verify_cmd=verify,
                )
                plan = PlanDAG("v1", "M", [MilestoneSpec("M1", "Build", tasks=[task])])
                store.register_plan(run_id, plan)
                fixture.git("branch", "milestone")
                reviewed = []

                async def cli(provider: ProviderConfig, *, workdir: Path, prompt: str, **kwargs: Any) -> CLIResult:
                    if provider.name == "worker":
                        (workdir / "result.txt").write_text("verified", encoding="utf-8")
                        return cli_result()
                    self.assertIn("+verified", prompt)
                    reviewed.append(_run_git(workdir, ["rev-parse", "HEAD"]).stdout.strip())
                    (workdir / "result.txt").write_text("unverified", encoding="utf-8")
                    (workdir / "outside.txt").write_text("outside allowed_paths", encoding="utf-8")
                    _run_git(workdir, ["add", "--", "result.txt", "outside.txt"])
                    _run_git(workdir, ["commit", "-m", "Reviewer's extra commit"])
                    return verdict_result(verdict)

                with patch("vibebaton.engine.run_provider_cli", side_effect=cli):
                    passed = await engine._execute_task(
                        run_id=run_id, plan=plan, milestone_id="M1", spec=task,
                        milestone_branch="milestone", overrides={}, catalog=[],
                    )

                self.assertTrue(passed, store.get_task(run_id, "T1")["last_error"])
                (receipt,) = [
                    json.loads(event["payload_json"]) for event in store.get_events(run_id, limit=-1)
                    if event["kind"] == "gate_receipt"
                ]
                self.assertTrue(receipt["passed"])
                self.assertEqual(reviewed, [receipt["candidate_sha"]])
                self.assertEqual(fixture.git("show", "milestone:result.txt"), "verified")
                self.assertNotIn("outside.txt", fixture.git("ls-tree", "--name-only", "milestone").splitlines())
                self.assertEqual(store.list_open_decisions(run_id), [])

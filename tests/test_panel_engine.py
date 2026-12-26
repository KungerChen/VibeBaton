"""Engine/CLI/REST wiring for ``mode="panel"``: 00_PANEL runs before 01_PLAN and feeds the planner."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from vibebaton import cli
from tests import repair_fixtures as fx
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunStatus

from tests.test_workflow_recommend import example_scan
from tests.test_web_server import WebServerTestCase


MASTER_SPEC = "MASTER-SPEC-MARKER: ship the calculator with a friendly error message."
PLAN = {
    "rfc_version": "v1.0",
    "complexity_tier": "S",
    "summary": "Single milestone plan",
    "milestones": [{
        "id": "M1",
        "title": "Core",
        "tasks": [{"id": "T-1", "title": "Implement core", "allowed_paths": ["src/core.py"]}],
    }],
}


def _ok(text: str) -> CLIResult:
    return CLIResult(
        status="ok", exit_code=0, stdout=text, stderr="", duration_sec=0.01, command=["fake"],
        prompt_tokens=10, completion_tokens=5, cost_usd=0.001,
    )


class PanelEngineTestCase(unittest.TestCase):
    """A real git repo + config; every provider call goes through a recording fake."""

    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        for args in (["init", "-b", "main"], ["config", "user.email", "ci@vibebaton.local"],
                     ["config", "user.name", "VibeBaton CI"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.repo, check=True, capture_output=True)

        baton = self.repo / ".baton"
        baton.mkdir()
        self.rfc = baton / "00_RFC.md"
        self.rfc.write_text("# RFC\nBuild a calculator.\n", encoding="utf-8")
        provider = {"max_concurrency": 2, "command": [sys.executable, "-c", "pass"], "prompt_via": "stdin"}
        cfg = {
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"claude_sub": provider, "codex_sub": provider},
            "roles": {
                "tactical_planner": {"provider": "claude_sub", "model": "opus@high"},
                "milestone_reviewer": {"provider": "claude_sub", "model": "sonnet@high"},
                "micro_orchestrator": {"provider": "codex_sub", "model": "gpt-5.5-mini"},
                "critical_executor": {"provider": "codex_sub", "model": "gpt-5.5"},
                "bulk_worker": {"provider": "codex_sub", "model": "gpt-5.5-mini"},
            },
        }
        cfg_path = baton / "config.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        self.store = StateStore(baton / "state.sqlite")
        self.engine = OrchestrationEngine(repo_path=self.repo, config_loader=HotReloadConfig(cfg_path), store=self.store)
        self.calls: list[tuple[str, str]] = []  # (VIBEBATON_ROLE, prompt)

    async def _fake_invoke(self, provider: Any, **kwargs: Any) -> CLIResult:
        role = kwargs["extra_env"]["VIBEBATON_ROLE"]
        self.calls.append((role, kwargs["prompt"]))
        if role == "tactical_planner":
            return _ok(json.dumps(PLAN))
        if role == "panel_synthesizer":
            return _ok(MASTER_SPEC)
        return _ok(f"# {role} report")

    def _planned_run(self, mode: str) -> str:
        # _resume stubs milestone execution, so this sample has no delivery evidence.
        run_id = self.store.create_run(repo_path=self.repo, rfc_path=self.rfc, mode=mode)
        return fx.legacy_sample(self.store, run_id)

    def _execute(self, mode: str) -> tuple[str, RunStatus]:
        run_id = self._planned_run(mode)
        return run_id, self._resume(run_id)

    def _resume(self, run_id: str) -> RunStatus:
        with patch("vibebaton.engine.invoke_provider", side_effect=self._fake_invoke), \
                patch.object(OrchestrationEngine, "_execute_milestone", AsyncMock(return_value=True)):
            return asyncio.run(self.engine.execute_run(run_id))

    def _kinds(self, run_id: str) -> list[str]:
        return [e["kind"] for e in self.store.get_events(run_id, limit=-1)]

    def _planner_prompts(self) -> list[str]:
        return [prompt for role, prompt in self.calls if role == "tactical_planner"]


class TestPanelEngine(PanelEngineTestCase):
    def test_panel_run_executes_panel_then_plan_with_master_spec(self) -> None:
        run_id, status = self._execute("panel")
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)

        kinds = self._kinds(run_id)
        first = {kind: kinds.index(kind) for kind in (
            "panel_started", "panel_member_completed", "panel_synthesized", "stage_completed", "plan_generated",
        )}
        last_member = len(kinds) - 1 - kinds[::-1].index("panel_member_completed")
        self.assertLess(first["panel_started"], first["panel_member_completed"])
        self.assertLess(last_member, first["panel_synthesized"])
        self.assertLess(first["panel_synthesized"], first["stage_completed"])
        self.assertLess(first["stage_completed"], first["plan_generated"])
        self.assertLess(first["panel_synthesized"], kinds.index("role_invoked"))  # first planner call

        stage = next(e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == "stage_completed")
        self.assertEqual(json.loads(stage["payload_json"])["stage"], "00_PANEL")

        # Default panel (no [panel] section): three specialists, then the synthesizer, then the planner.
        roles = [role for role, _ in self.calls]
        self.assertEqual(sorted(roles[:3]), ["panel_safety", "panel_ux", "panel_visual"])
        self.assertEqual(roles[3:], ["panel_synthesizer", "tactical_planner"])
        planner_prompt = self._planner_prompts()[0]
        self.assertIn("# Panel Master Spec", planner_prompt)
        self.assertIn(MASTER_SPEC, planner_prompt)
        self.assertIn("Build a calculator.", planner_prompt)
        master_spec = self.repo / ".baton" / "runs" / run_id / "panel" / "master_spec.md"
        self.assertEqual(master_spec.read_text(encoding="utf-8"), MASTER_SPEC)

    def test_resume_with_existing_master_spec_skips_panel(self) -> None:
        run_id = self._planned_run("panel")
        panel_dir = self.repo / ".baton" / "runs" / run_id / "panel"
        panel_dir.mkdir(parents=True)
        (panel_dir / "master_spec.md").write_text("SAVED-SPEC from an earlier attempt", encoding="utf-8")

        self.assertEqual(self._resume(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertFalse([k for k in self._kinds(run_id) if k.startswith("panel_") or k == "stage_completed"])
        self.assertEqual([role for role, _ in self.calls], ["tactical_planner"])
        self.assertIn("SAVED-SPEC from an earlier attempt", self._planner_prompts()[0])

    def test_completed_panel_run_resume_emits_no_new_panel_events(self) -> None:
        run_id, _ = self._execute("panel")
        before = self._kinds(run_id).count("panel_started")
        self.calls.clear()
        self._resume(run_id)
        self.assertEqual(self._kinds(run_id).count("panel_started"), before)
        self.assertFalse([role for role, _ in self.calls if role.startswith("panel_")])

    def test_panel_failure_fails_the_run(self) -> None:
        async def failing(provider: Any, **kwargs: Any) -> CLIResult:
            self.calls.append((kwargs["extra_env"]["VIBEBATON_ROLE"], kwargs["prompt"]))
            return CLIResult(status="error", exit_code=1, stdout="", stderr="boom", duration_sec=0.0, command=["x"])

        self._fake_invoke = failing  # type: ignore[method-assign]
        run_id, status = self._execute("panel")
        self.assertEqual(status, RunStatus.FAILED)
        self.assertIn("run_exception", self._kinds(run_id))
        self.assertEqual(self._planner_prompts(), [])

    def test_overnight_and_interactive_runs_have_no_panel_stage(self) -> None:
        for mode in ("overnight", "interactive"):
            with self.subTest(mode=mode):
                self.calls.clear()
                run_id, status = self._execute(mode)
                self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
                kinds = self._kinds(run_id)
                self.assertFalse([k for k in kinds if k.startswith("panel_") or k == "stage_completed"])
                self.assertEqual([role for role, _ in self.calls], ["tactical_planner"])
                self.assertNotIn("# Panel Master Spec", self._planner_prompts()[0])
                self.assertFalse((self.repo / ".baton" / "runs" / run_id / "panel").exists())


class TestPanelReadOnlyLaunch(PanelEngineTestCase):
    def _use_write_capable_commands(self) -> None:
        cfg_path = self.repo / ".baton" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["providers"]["claude_sub"]["command"] = ["claude", "-p", "--dangerously-skip-permissions"]
        cfg["providers"]["codex_sub"]["command"] = ["codex", "exec", "-s", "workspace-write"]
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        self.engine = OrchestrationEngine(repo_path=self.repo, config_loader=HotReloadConfig(cfg_path), store=self.store)

    def test_specialists_and_synthesizer_run_read_only_without_cross_review(self) -> None:
        self._use_write_capable_commands()
        commands: dict[str, list[str]] = {}
        inner = self._fake_invoke

        async def recording(provider: Any, **kwargs: Any) -> CLIResult:
            commands[kwargs["extra_env"]["VIBEBATON_ROLE"]] = list(provider.command)
            return await inner(provider, **kwargs)

        self._fake_invoke = recording  # type: ignore[method-assign]
        _, status = self._execute("panel")
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
        panel_roles = sorted(role for role in commands if role.startswith("panel_"))
        self.assertEqual(panel_roles, ["panel_safety", "panel_synthesizer", "panel_ux", "panel_visual"])
        for role in panel_roles:
            command = commands[role]
            self.assertNotIn("--dangerously-skip-permissions", command, role)
            self.assertNotIn("workspace-write", command, role)
            self.assertTrue("plan" in command or "read-only" in command, (role, command))

    def test_fallback_targets_get_their_own_read_only_flags(self) -> None:
        self._use_write_capable_commands()
        run_id = self.store.create_run(repo_path=self.repo, rfc_path=self.rfc, mode="panel")
        launched: list[list[str]] = []

        async def dispatch(_run_id: str, _cfg: Any, _key: str, provider: Any, *args: Any, **kwargs: Any) -> CLIResult:
            launched.append(list(provider.command))
            if provider.name == "claude_sub":
                return CLIResult(status="error", exit_code=1, stdout="", stderr="", duration_sec=0.0, command=["x"])
            return _ok("report")

        from vibebaton.config import FallbackTarget
        with patch.object(self.engine, "_dispatch_provider", side_effect=dispatch):
            asyncio.run(self.engine._invoke_panel_provider(
                run_id, provider="codex_sub", model="m", prompt="p", artifact_key="panel_x",
                fallback=[FallbackTarget("claude_sub", "m")], cwd=self.repo,
                read_only_flags=["--sandbox", "read-only"],
            ))
        self.assertEqual(launched, [["codex", "exec", "--sandbox", "read-only"]])

        launched.clear()

        async def rate_limited_then_ok(_run_id: str, _cfg: Any, _key: str, provider: Any, *args: Any, **kwargs: Any) -> CLIResult:
            launched.append(list(provider.command))
            if provider.name == "codex_sub":
                return CLIResult(status="rate_limited", exit_code=1, stdout="", stderr="", duration_sec=0.0, command=["x"])
            return _ok("report")

        with patch.object(self.engine, "_dispatch_provider", side_effect=rate_limited_then_ok):
            asyncio.run(self.engine._invoke_panel_provider(
                run_id, provider="codex_sub", model="m", prompt="p", artifact_key="panel_x",
                fallback=[FallbackTarget("claude_sub", "m")], cwd=self.repo,
                read_only_flags=["--sandbox", "read-only"],
            ))
        self.assertEqual(launched[1], ["claude", "--permission-mode", "plan", "-p"])
        self.assertEqual(self.store.get_provider_quota("codex_sub")["quota_kind"], "window_cooldown")


class TestRecordedPanel(PanelEngineTestCase):
    PLAN = {
        "source": "auto", "ranking_as_of": "2026-11-23",
        "synthesizer_provider": "codex_sub", "synthesizer_model": "gpt-5.5-mini",
        "members": [
            {"id": "ux_copy", "perspective": "UX & Copy", "provider": "claude_sub", "model": "opus@medium",
             "prompt_file": "prompts/panel_specialist.md", "fallback": [{"provider": "codex_sub", "model": "gpt-5.5"}]},
            {"id": "source_safety", "perspective": "Source & Safety", "provider": "codex_sub", "model": "gpt-5.5",
             "prompt_file": "prompts/panel_specialist.md", "fallback": []},
        ],
    }

    def _panel_events(self, run_id: str) -> list[dict[str, Any]]:
        return [json.loads(e["payload_json"]) for e in self.store.get_events(run_id, limit=-1)
                if e["kind"] in ("panel_member_completed", "panel_synthesized")]

    def test_the_engine_runs_the_panel_the_launch_recorded(self) -> None:
        run_id = self._planned_run("panel")
        self.store.log_event(run_id, "guided_launch_selection", payload={"panel": self.PLAN})
        self.assertEqual(self._resume(run_id), RunStatus.READY_FOR_FINAL_GATE)
        events = self._panel_events(run_id)
        members = sorted((e["member_id"], e["provider"], e["model"]) for e in events if "member_id" in e)
        self.assertEqual(members, [("source_safety", "codex_sub", "gpt-5.5"), ("ux_copy", "claude_sub", "opus@medium")])
        synthesized = next(e for e in events if "member_id" not in e)
        self.assertEqual((synthesized["provider"], synthesized["model"]), ("codex_sub", "gpt-5.5-mini"))

    def test_a_malformed_record_falls_back_to_the_config(self) -> None:
        run_id = self._planned_run("panel")
        self.store.log_event(run_id, "guided_launch_selection", payload={"panel": {"members": "nonsense"}})
        self.assertEqual(self._resume(run_id), RunStatus.READY_FOR_FINAL_GATE)
        members = sorted(e["member_id"] for e in self._panel_events(run_id) if "member_id" in e)
        self.assertEqual(members, ["safety", "ux", "visual"])


class TestPanelCli(unittest.TestCase):
    def test_run_parser_accepts_panel_mode(self) -> None:
        parser = cli.build_parser()
        for mode in ("panel", "interactive", "overnight"):
            with self.subTest(mode=mode):
                self.assertEqual(parser.parse_args(["run", "--rfc", "x.md", "--mode", mode]).mode, mode)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["run", "--rfc", "x.md", "--mode", "bogus"])


class TestPanelRunApi(WebServerTestCase):
    def test_start_accepts_panel_mode(self) -> None:
        with patch("vibebaton.cli_registry.scan_host_clis", return_value=example_scan(("claude", "codex"))):
            status, _, result = self.send_json("/api/runs/start", {"rfc_markdown": "# RFC\n\nPanel.\n", "mode": "panel"})
        self.assertEqual(status, 201, result)
        _, _, snapshot = self.get(f"/api/runs/{result['run_id']}")
        self.assertEqual(snapshot["run"]["mode"], "panel")
        # The launch records the panel it checked, so the engine runs the specialists the card listed.
        recorded = [json.loads(e["payload_json"]) for e in self.server.store.get_events(result["run_id"], limit=-1)
                    if e["kind"] == "guided_launch_selection"]
        self.assertEqual(len(recorded), 1)
        panel = recorded[0]["panel"]
        self.assertEqual(len(panel["members"]), 3)
        self.assertTrue({m["provider"] for m in panel["members"]} <= {"claude_sub", "codex_sub"})
        self.assertTrue(panel["synthesizer_provider"] and panel["synthesizer_model"])

    def test_start_rejects_unknown_mode(self) -> None:
        status, _, body = self.send_json("/api/runs/start", {"rfc_markdown": "# RFC\n", "mode": "bogus"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "mode must be overnight, interactive or panel")
        self.assertEqual(self.spawn_calls, [])


if __name__ == "__main__":
    unittest.main()

"""Unknown role names in an accepted plan fall back to the defaults instead of failing at execution."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import PlanDAG, RunStatus

RFC = "# Tiny\n\n## Goals\n\nAdd two files.\n\n## Verification & Acceptance Criteria\n1. The planned files exist.\n\n```bash\ngit status --short\n```\n"
ROLES = (
    "tactical_planner", "bulk_worker", "critical_executor", "micro_orchestrator",
    "milestone_reviewer", "brainstorm_and_final_gate",
)
WORKERS = ("bulk_worker", "critical_executor")


def plan(*, unknown: bool) -> dict:
    """A one-milestone plan; ``unknown`` swaps every role field for a model-like name."""
    def role(name: str | None, bad: str) -> str | None:
        return bad if unknown else name

    return {
        "rfc_version": "v1", "complexity_tier": "S", "summary": "Fixture",
        "milestones": [{
            "id": "M1", "title": "Milestone", "reviewer_role": role("milestone_reviewer", "claude_opus"),
            "gate_commands": ["git status --short"],
            "tasks": [
                {"id": "T1", "title": "Routine", "tier": "routine",
                 "assignee_role": role("bulk_worker", "deepseek_worker"),
                 "reviewer_role": role("micro_orchestrator", "codex_reviewer"),
                 "allowed_paths": ["one.txt"], "verify_cmd": "git status --short"},
                {"id": "T2", "title": "Critical", "tier": "critical",
                 "assignee_role": role("critical_executor", "claude"),
                 "reviewer_role": role(None, "claude_opus"),
                 "escalate_role": role("critical_executor", "gpt"),
                 "allowed_paths": ["two.txt"], "verify_cmd": "git status --short"},
            ],
        }],
    }


NORMALIZED = [
    "Milestone M1 reviewer_role: unknown role 'claude_opus' replaced with milestone_reviewer",
    "Task T1 assignee_role: unknown role 'deepseek_worker' replaced with bulk_worker",
    "Task T1 reviewer_role: unknown role 'codex_reviewer' replaced with micro_orchestrator",
    "Task T2 assignee_role: unknown role 'claude' replaced with critical_executor",
    "Task T2 reviewer_role: unknown role 'claude_opus' replaced with null",
    "Task T2 escalate_role: unknown role 'gpt' replaced with critical_executor",
]


def ok(text: str) -> CLIResult:
    return CLIResult(status="ok", exit_code=0, stdout=text, stderr="", duration_sec=0, command=["fake"])


class NormalizeRolesUnitTests(unittest.TestCase):
    def test_unknown_names_take_the_tier_defaults(self) -> None:
        parsed = PlanDAG.from_dict(plan(unknown=True))
        changes = parsed.normalize_roles(ROLES)
        self.assertEqual(len(changes), 6)
        milestone = parsed.milestones[0]
        t1, t2 = milestone.tasks
        self.assertEqual(milestone.reviewer_role, "milestone_reviewer")
        self.assertEqual((t1.assignee_role, t1.reviewer_role, t1.escalate_role),
                         ("bulk_worker", "micro_orchestrator", "critical_executor"))
        self.assertEqual((t2.assignee_role, t2.reviewer_role, t2.escalate_role),
                         ("critical_executor", None, "critical_executor"))

    def test_known_names_and_null_reviewer_are_kept(self) -> None:
        raw = plan(unknown=False)
        raw["milestones"][0]["tasks"][0]["reviewer_role"] = "milestone_reviewer"  # known, though not the default
        parsed = PlanDAG.from_dict(raw)
        self.assertEqual(parsed.normalize_roles(ROLES), [])
        self.assertEqual(parsed.to_dict(), PlanDAG.from_dict(raw).to_dict())
        self.assertIsNone(parsed.milestones[0].tasks[1].reviewer_role)

    def test_a_default_missing_from_the_config_is_not_substituted(self) -> None:
        parsed = PlanDAG.from_dict(plan(unknown=True))
        changes = parsed.normalize_roles(("bulk_worker",))
        self.assertEqual(parsed.milestones[0].reviewer_role, "claude_opus")
        self.assertEqual(parsed.milestones[0].tasks[0].assignee_role, "bulk_worker")
        self.assertEqual(parsed.milestones[0].tasks[0].reviewer_role, "codex_reviewer")
        self.assertEqual(parsed.milestones[0].tasks[1].reviewer_role, None)
        self.assertEqual([(owner, name) for owner, name, _, _ in changes],
                         [("Task T1", "assignee_role"), ("Task T2", "reviewer_role")])


class PlanRoleNormalizationEngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.fixture = LineageFixture()
        self.addCleanup(self.fixture.cleanup)
        self.repo = self.fixture.repo
        baton = self.repo / ".baton"
        baton.mkdir()
        self.rfc = baton / "00_RFC.md"
        self.rfc.write_text(RFC, encoding="utf-8")
        config = self.fixture.root / "config.json"
        config.write_text(json.dumps({
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "policies": {"auto_resolve_merge_conflicts": False},
            "providers": {"fake": {"command": [sys.executable, "-c", "pass", "--model", "{model}"]}},
            "roles": {role: {"provider": "fake", "model": "fake-model"} for role in ROLES},
        }), encoding="utf-8")
        self.store = StateStore(baton / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(config), self.store)
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))
        self.roles: list[str] = []
        self.planned = plan(unknown=True)

    async def invoke(
        self, provider: object, *, prompt_file: Path, workdir: Path, prompt: str,
        extra_env: dict[str, str], **kwargs: object,
    ) -> CLIResult:
        role = extra_env["VIBEBATON_ROLE"]
        if role not in self.engine.cfg.roles:
            raise KeyError(f"Unknown role '{role}'. Available roles: {sorted(self.engine.cfg.roles)}")
        self.roles.append(role)
        if role == "tactical_planner":
            return ok(json.dumps(self.planned))
        if role in WORKERS:
            key = prompt_file.stem
            name = "one.txt" if "T1" in key else "two.txt"
            (workdir / name).write_text(f"{role}\n", encoding="utf-8")
            return ok("done")
        return ok(fx.pass_review(prompt, "OK"))

    async def execute(self, run_id: str) -> None:
        with patch("vibebaton.engine.run_provider_cli", side_effect=self.invoke):
            status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])

    def normalized_messages(self, run_id: str) -> list[str]:
        return [event["message"] for event in self.store.get_events(run_id, limit=-1)
                if event["kind"] == "plan_role_normalized"]

    def assert_ran_with_defaults(self) -> None:
        self.assertEqual(sorted(set(self.roles) - {"tactical_planner"}),
                         ["bulk_worker", "critical_executor", "micro_orchestrator", "milestone_reviewer"])

    async def test_planner_output_with_a_model_name_reviewer_runs_to_the_final_gate(self) -> None:
        run_id = self.engine.create_run(self.rfc)
        await self.execute(run_id)
        self.assert_ran_with_defaults()
        self.assertEqual(self.normalized_messages(run_id), NORMALIZED)
        saved = json.loads(Path(self.store.get_run(run_id)["plan_path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["milestones"][0]["reviewer_role"], "milestone_reviewer")
        self.assertEqual([t["assignee_role"] for t in saved["milestones"][0]["tasks"]],
                         ["bulk_worker", "critical_executor"])

    async def test_replan_revision_normalizes_and_a_valid_plan_logs_nothing(self) -> None:
        self.planned = plan(unknown=False)
        first = self.engine.create_run(self.rfc)
        await self.execute(first)
        self.assertEqual(self.normalized_messages(first), [])
        self.planned = plan(unknown=True)
        self.roles.clear()
        second = self.engine.create_run(self.rfc, parent_run_id=first)
        await self.execute(second)
        self.assert_ran_with_defaults()
        self.assertEqual(self.normalized_messages(second), NORMALIZED)

    async def test_supplied_plan_file_is_normalized_but_left_as_written(self) -> None:
        plan_file = self.fixture.root / "edited_plan.json"
        original = json.dumps(plan(unknown=True), indent=2)
        plan_file.write_text(original, encoding="utf-8")
        run_id = self.engine.create_run(self.rfc, plan_path=plan_file)
        await self.execute(run_id)
        self.assertNotIn("tactical_planner", self.roles)
        self.assert_ran_with_defaults()
        self.assertEqual(self.normalized_messages(run_id), NORMALIZED)
        self.assertEqual(plan_file.read_text(encoding="utf-8"), original)
        stored = {row["id"]: json.loads(row["spec_json"]) for row in self.store.get_tasks(run_id)}
        self.assertEqual(stored["T2"]["assignee_role"], "critical_executor")


if __name__ == "__main__":
    unittest.main()

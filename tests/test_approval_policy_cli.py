"""CLI launch examples for run-scoped approval policy snapshots."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.approval_policy_fixtures import events_of_kind, make_repo_with_policy
from vibebaton import cli
from vibebaton.approval_policy import ALLOWED_APPROVAL_GATES, APPROVAL_PRESETS, ApprovalPolicy
from vibebaton.config import approval_policy_of, load_config
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunStatus

_UPDATE_EVENT = "approval_policy_updated"
_LEGACY_GATES = ("rfc_signoff", "plan_amendment", "final_merge")
_MIGRATED_GATES = ("task_scope_amendment", "milestone_amendment", "final_merge")
_SMART_GUARD = APPROVAL_PRESETS["smart_guard"]
_INVALID_PRESETS = (
    ("full_auto", "Approval preset 'full_auto' is disabled. final_merge is mandatory this phase."),
    ("unknown_gate", "Unknown approval gates ['unknown_gate']."),
    ("unknown_gate,final_merge", "Unknown approval gates ['unknown_gate']."),
    ("milestone_amendment", "final_merge is mandatory this phase."),
    ("final_merge,", "Unknown approval gates ['']."),
)


class ApprovalPolicyCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_repo_with_policy(tmp, None).resolve()
        self.config_path = self.repo / ".baton" / "baton.toml"
        self.db_path = self.repo / ".baton" / "state.sqlite"

        async def execute(run_id: str) -> RunStatus:
            store = self.store
            (event,) = events_of_kind(store, run_id, _UPDATE_EVENT)
            self.assertEqual(event["payload"]["version"], 1)
            store.update_run_status(run_id, RunStatus.COMPLETED)
            return RunStatus.COMPLETED

        self.execute = self.enterContext(
            patch.object(OrchestrationEngine, "execute_run", new=AsyncMock(side_effect=execute))
        )

    @property
    def store(self) -> StateStore:
        return StateStore(self.db_path, workspace=self.repo)

    def run_cli(self, *options: str, command: str = "start") -> tuple[int, str]:
        stderr = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = cli.main([
                command, "--repo", str(self.repo), "--rfc", ".baton/00_RFC.md", *options,
            ])
        return code, stderr.getvalue()

    def latest_run_id(self) -> str:
        run = self.store.get_latest_run()
        self.assertIsNotNone(run)
        return run["id"]

    def assert_snapshot(self, run_id: str, gates: tuple[str, ...], preset: str, source: str) -> None:
        policy = ApprovalPolicy(gates, preset, 1, "run_baseline", source)
        (event,) = events_of_kind(self.store, run_id, _UPDATE_EVENT)
        self.assertEqual(event["actor"], "human" if source == "explicit" else "engine")
        self.assertEqual(event["payload"], policy.to_dict())
        self.assertEqual(self.store.effective_approval_policy(run_id), policy)

    def test_init_creates_a_smart_guard_project_config(self) -> None:
        new_repo = self.repo.parent / "new-project"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["init", "--repo", str(new_repo)]), 0)

        with self.assertNoLogs("vibebaton.approval_policy", level="WARNING"):
            config = load_config(new_repo / ".baton" / "baton.toml")
        self.assertEqual(approval_policy_of(config.policies), {"gates": list(_SMART_GUARD), "preset": "smart_guard"})

    def test_launch_modes_snapshot_omitted_explicit_and_legacy_interactive_policies(self) -> None:
        cases = (
            ((), _SMART_GUARD, "smart_guard", "project_default"),
            (("--mode", "interactive"), ALLOWED_APPROVAL_GATES, "step_by_step", "legacy_interactive"),
            (("--approval-preset", "step_by_step"), ALLOWED_APPROVAL_GATES, "step_by_step", "explicit"),
            (("--approval-preset", "smart_guard"), _SMART_GUARD, "smart_guard", "explicit"),
            (("--mode", "interactive", "--approval-preset", "final_gate_only"),
             ("final_merge",), "final_gate_only", "explicit"),
            (("--approval-preset", "final_merge"), ("final_merge",), "final_gate_only", "explicit"),
            (("--approval-preset", "final_merge, milestone_signoff, final_merge"),
             ("milestone_signoff", "final_merge"), "custom", "explicit"),
        )
        for options, gates, preset, source in cases:
            with self.subTest(options=options):
                code, stderr = self.run_cli(*options)
                self.assertEqual(code, 0, stderr)
                self.assert_snapshot(self.latest_run_id(), gates, preset, source)

    def test_legacy_project_gates_migrate_into_the_baseline(self) -> None:
        config = self.config_path.read_text(encoding="utf-8")
        self.config_path.write_text(
            config.replace("[policies]\n", f"[policies]\nrequire_human_approval_at = {json.dumps(_LEGACY_GATES)}\n", 1),
            encoding="utf-8",
        )
        code, stderr = self.run_cli(command="run")
        self.assertEqual(code, 0, stderr)
        self.assert_snapshot(self.latest_run_id(), _MIGRATED_GATES, "custom", "project_default")

    def test_detached_launch_records_policy_before_spawning_daemon(self) -> None:
        def spawn(repo: Path, config_path: Path, run_id: str) -> int:
            self.assert_snapshot(run_id, ("final_merge",), "final_gate_only", "explicit")
            return 123

        with patch.object(cli, "_spawn_detached_daemon", side_effect=spawn) as spawner:
            code, stderr = self.run_cli("--detach", "--approval-preset", "final_gate_only", command="run")
        self.assertEqual(code, 0, stderr)
        spawner.assert_called_once_with(self.repo, self.config_path, self.latest_run_id())
        self.execute.assert_not_awaited()

    def test_invalid_policy_exits_non_zero_before_run_creation(self) -> None:
        for raw, message in _INVALID_PRESETS:
            with self.subTest(approval_preset=raw):
                code, stderr = self.run_cli("--approval-preset", raw)
                self.assertNotEqual(code, 0)
                self.assertEqual(stderr.strip(), message)
        self.assertFalse(self.db_path.exists())
        self.assertFalse((self.repo / ".baton" / "runs").exists())
        self.execute.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()

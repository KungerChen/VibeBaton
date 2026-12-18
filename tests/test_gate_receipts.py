"""Every gate command the engine runs leaves one `gate_receipt` event.

Real engine and real git; only the model's answers are made up. A receipt says which gate ran the
command (task check or milestone gate here; the merge and final-approval gates are covered next to
their own tests), for which target, and how it exited.
"""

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
from vibebaton.evidence import derive_evidence, gate_receipts
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.schemas import PlanDAG, RunStatus, TaskStatus

HAS_FILE = "git ls-files --error-unmatch greeting.txt"
CLEAN = "git status --short"
# A task check runs in the task worktree before the change is committed, so it looks at the file itself.
EXISTS = f'"{sys.executable}" -c "import os, sys; sys.exit(not os.path.exists(\'greeting.txt\'))"'
RFC = (
    "# Add a greeting\n\n"
    "## Goals\n\nAdd greeting.txt with one friendly line.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    f"1. greeting.txt is committed: `{HAS_FILE}` exits with 0.\n"
    "2. The greeting reads well.\n\n"
    f"```bash\n{HAS_FILE}\n{CLEAN}\n```\n"
)
ROLES = ("tactical_planner", "critical_executor", "bulk_worker", "micro_orchestrator", "milestone_reviewer",
         "brainstorm_and_final_gate")


def ok(text: str) -> CLIResult:
    return CLIResult(status="ok", exit_code=0, stdout=text, stderr="", duration_sec=0, command=["fake"])


class GateReceiptEngineTests(unittest.IsolatedAsyncioTestCase):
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
        self.enterContext(patch("vibebaton.engine.run_provider_cli", side_effect=self.invoke))
        self.enterContext(patch.object(self.engine, "_invoke_role", wraps=self.engine._invoke_role))
        self.builds_on = "T1_exec_1"  # the call that writes greeting.txt

    async def invoke(
        self, provider: object, *, prompt_file: Path, workdir: Path, prompt: str,
        extra_env: dict[str, str], **kwargs: object,
    ) -> CLIResult:
        role, key = extra_env["VIBEBATON_ROLE"], prompt_file.stem
        if role == "critical_executor":
            if key == self.builds_on:
                (workdir / "greeting.txt").write_text("Hello!\n", encoding="utf-8")
            return ok("done")
        review = (fx.pass_review(prompt) if '"candidate_id"' in prompt
                  else json.dumps({"verdict": "PASS", "summary": "OK"}))
        return ok(review)

    def receipts(self, run_id: str) -> list[dict]:
        return gate_receipts(self.store.get_events(run_id, limit=-1))

    def lean_run(self) -> str:
        run_id = self.engine.create_run(self.rfc, mode="overnight")
        lineup = {"roles": {}, "model_overrides": {}, "size": "small"}
        self.store.log_event(run_id, "guided_launch_selection", payload={"lineup": lineup, "preset": None})
        return run_id

    async def test_manual_task_escalation_survives_dispatch_and_preserves_attempt_numbers(self) -> None:
        plan = PlanDAG.from_dict({"milestones": [{"id": "M1", "title": "Work", "tasks": [
            {"id": "T1", "title": "Finish work", "reviewer_role": None}]}]})
        saved = self.fixture.root / "input.json"
        saved.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        run_id = self.engine.create_run(self.rfc, plan_path=saved)
        # Manual escalation here asserts the legacy no-review sequence.
        fx.legacy_sample(self.store, run_id)
        self.store.register_plan(run_id, plan)
        self.store.update_task(run_id, "T1", attempts=2)
        control = VibeBatonMCPServer(default_repo=self.repo, explicit_config=self.engine.config_loader.path)
        args = {"action": "escalate_task", "run_id": run_id, "task_id": "T1"}
        self.assertEqual(control.dispatch_tool("baton_control", args)["escalated_to"], "critical_executor")
        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)
        calls = [call.kwargs for call in self.engine._invoke_role.await_args_list if call.kwargs.get("task_id") == "T1"]
        self.assertEqual([(call["role_name"], call["artifact_key"]) for call in calls], [("critical_executor", "T1_exec_3")])
        self.store.update_run_status(run_id, RunStatus.COMPLETED)
        with self.assertRaises(ValueError):
            control.dispatch_tool("baton_control", args)
        self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.PASSED)

    async def test_milestone_gate_commands_leave_one_receipt_each(self) -> None:
        run_id = self.lean_run()
        status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        receipts = self.receipts(run_id)
        self.assertEqual([(r["scope"], r["target_id"], r["command"], r["exit_code"], r["passed"]) for r in receipts], [
            ("milestone", "M1", HAS_FILE, 0, True), ("milestone", "M1", CLEAN, 0, True),
        ])
        self.assertTrue(all(r["duration_sec"] >= 0 for r in receipts))
        rows = [event for event in self.store.get_events(run_id, limit=-1) if event["kind"] == "gate_receipt"]
        self.assertEqual({row["milestone_id"] for row in rows}, {"M1"})
        self.assertEqual([row["id"] for row in rows], [r["event_id"] for r in receipts])

        table = derive_evidence(RFC, self.store.get_events(run_id, limit=-1))
        self.assertEqual([(row["state"], row["result"]) for row in table["criteria"]],
                         [("receipt", "passed"), ("not_linked", None)])
        self.assertEqual([r["command"] for r in table["run_level_receipts"]], [CLEAN])

    async def test_a_failing_gate_command_leaves_a_failed_receipt_and_the_suite_stops_there(self) -> None:
        self.builds_on = "milestone_M1_fix_r1"  # the first build misses the file; the fix round adds it
        run_id = self.lean_run()
        # This replay builds on the legacy milestone_M1_fix_r1 call.
        fx.legacy_sample(self.store, run_id)
        status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        receipts = self.receipts(run_id)
        self.assertEqual([(r["command"], r["passed"]) for r in receipts],
                         [(HAS_FILE, False), (HAS_FILE, True), (CLEAN, True)])
        failed = receipts[0]
        self.assertNotEqual(failed["exit_code"], 0)
        self.assertIn("greeting.txt", failed["output_tail"])
        # The criterion that cites the command shows its latest recorded result, with both receipts behind it.
        row = derive_evidence(RFC, self.store.get_events(run_id, limit=-1))["criteria"][0]
        self.assertEqual((row["result"], len(row["receipts"])), ("passed", 2))

    async def test_a_task_check_leaves_a_task_receipt(self) -> None:
        await self._check_task_receipt(legacy=True, writes_output=True)

    async def test_v1_task_receipt_belongs_to_the_verified_candidate(self) -> None:
        await self._check_task_receipt(legacy=False, writes_output=False)

    async def test_v1_writes_during_verification_cannot_earn_a_passing_receipt(self) -> None:
        await self._check_task_receipt(legacy=False, writes_output=True)

    async def _check_task_receipt(self, *, legacy: bool, writes_output: bool) -> None:
        command = EXISTS + (" && echo diagnostics > verify-output.txt" if writes_output else "")
        plan = {
            "rfc_version": "v1", "complexity_tier": "S", "summary": "Planned",
            "milestones": [{"id": "M1", "title": "Planned", "gate_commands": [], "tasks": [
                {"id": "M1T1", "title": "Write the greeting", "reviewer_role": None, "assignee_role": "critical_executor",
                 "allowed_paths": ["greeting.txt"], "verify_cmd": command},
            ]}],
        }
        plan_file = self.fixture.root / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        self.builds_on = "M1T1_exec_1"
        run_id = self.engine.create_run(self.rfc, mode="overnight", plan_path=plan_file)
        if legacy:
            fx.legacy_sample(self.store, run_id)
        status = await self.engine.execute_run(run_id)
        if writes_output and not legacy:
            self.assertEqual(status, RunStatus.FAILED)
            task = self.store.get_task(run_id, "M1T1")
            self.assertEqual(task["status"], TaskStatus.FAILED)
            self.assertIn("Candidate changed", task["last_error"])
            self.assertFalse(any(r["passed"] for r in self.receipts(run_id)))
            (milestone,) = self.store.get_milestones(run_id)
            self.assertEqual(self.fixture.git("rev-parse", milestone["branch_name"]), self.fixture.initial_sha)
            self.assertEqual(self.fixture.git("rev-parse", "main"), self.fixture.initial_sha)
            return
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual([(r["scope"], r["target_id"], r["command"], r["passed"]) for r in self.receipts(run_id)],
                         [("task", "M1T1", command, True)])
        head = self.store.get_run(run_id)["result_sha"]
        files = self.fixture.git("diff", "--name-only", self.fixture.initial_sha, head).splitlines()
        self.assertEqual(files, ["greeting.txt"])
        (row,) = [event for event in self.store.get_events(run_id, limit=-1) if event["kind"] == "gate_receipt"]
        self.assertEqual((row["task_id"], row["milestone_id"]), ("M1T1", "M1"))

    async def test_a_plan_without_gate_commands_leaves_no_receipt_and_nothing_passes(self) -> None:
        plan = {
            "rfc_version": "v1", "complexity_tier": "S", "summary": "Planned",
            "milestones": [{"id": "M1", "title": "Planned", "gate_commands": [], "tasks": [
                {"id": "M1T1", "title": "Write the greeting", "reviewer_role": None, "assignee_role": "critical_executor",
                 "allowed_paths": ["greeting.txt"]},
            ]}],
        }
        plan_file = self.fixture.root / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        self.builds_on = "M1T1_exec_1"
        run_id = self.engine.create_run(self.rfc, mode="overnight", plan_path=plan_file)
        status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.receipts(run_id), [])
        table = derive_evidence(RFC, self.store.get_events(run_id, limit=-1))
        self.assertEqual(table["summary"]["passed"], 0)
        # The run changed greeting.txt, and criterion 1 names that file: neutral, never passed.
        self.assertEqual([(row["state"], row["result"]) for row in table["criteria"]],
                         [("files_only", None), ("not_linked", None)])


if __name__ == "__main__":
    unittest.main()

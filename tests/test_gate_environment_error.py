"""Gate startup failures, their receipts, and retry through human approval."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host
from tests.test_engine_poll_and_cleanup import EngineHarness
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton.db import StateStore
from vibebaton.diagnosis import failure_facts, failure_signals
from vibebaton.evidence import derive_evidence, gate_receipts, receipt_payload, record_gate_receipts
from vibebaton.gates import GateCommandResult, GateSuiteResult, run_gate_command, run_gate_suite
from vibebaton.git_ops import MergeConflictError, MergeResult
from vibebaton.schemas import MilestoneSpec, PlanDAG, ReviewVerdict, RunStatus, TaskSpec, TaskStatus, VerdictKind
from vibebaton.web_server import _open_decision_payloads


CHECK = "python check.py"
LINT = "python lint.py"
STARTUP_ERROR = "FileNotFoundError: missing working directory"
RFC = (
    "# Checks\n\n"
    "## Verification & Acceptance Criteria\n\n"
    f"1. `{CHECK}` and `{LINT}` pass.\n"
)


def _result(command: str, exit_code: int, environment_error: str | None = None) -> GateCommandResult:
    return GateCommandResult(command, exit_code == 0, exit_code, "", "", 0.5, environment_error=environment_error)


def _receipt_event(event_id: int, result: GateCommandResult) -> dict[str, Any]:
    return {
        "id": event_id,
        "kind": "gate_receipt",
        "created_at": 100.0 + event_id,
        "payload_json": json.dumps(receipt_payload("task", "T1", result)),
    }


class GateEnvironmentErrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.workdir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    async def test_missing_working_directory_is_an_environment_error(self) -> None:
        suite = await run_gate_suite([CHECK], self.workdir / "missing")

        self.assertFalse(suite.passed)
        result, = suite.results
        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 127)
        self.assertTrue(result.environment_error)
        self.assertEqual(suite.environment_error, result.environment_error)

    async def test_startup_os_errors_are_classified_for_both_subprocess_paths(self) -> None:
        command = "test -f check.py"
        for spawn_name, bash_path in (("create_subprocess_shell", None), ("create_subprocess_exec", "bash.exe")):
            for error_type, exit_code in (
                (FileNotFoundError, 127), (PermissionError, 126), (NotADirectoryError, 127), (OSError, 127),
            ):
                error = error_type("could not start subprocess")
                with (
                    self.subTest(spawn=spawn_name, error=error_type.__name__),
                    patch("vibebaton.gates.sys", SimpleNamespace(platform="win32")),
                    patch("vibebaton.gates._find_windows_posix_bash", return_value=bash_path),
                    patch(f"vibebaton.gates.asyncio.{spawn_name}", side_effect=error) as spawn,
                ):
                    result = await run_gate_command(command, self.workdir)
                    spawn.assert_awaited_once()
                    self.assertEqual(result.command, command)
                    self.assertFalse(result.passed)
                    self.assertEqual(result.exit_code, exit_code)
                    self.assertEqual(result.environment_error, f"{error_type.__name__}: {error}")

    async def test_missing_program_inside_the_shell_is_an_ordinary_failure(self) -> None:
        result = await run_gate_command("definitely-missing-tool --x", self.workdir)

        self.assertFalse(result.passed)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIsNone(result.environment_error)

    async def test_timeout_keeps_exit_code_124(self) -> None:
        command = f'"{sys.executable}" -c "import time; time.sleep(2)"'
        result = await run_gate_command(command, self.workdir, timeout_sec=1)

        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 124)
        self.assertIsNone(result.environment_error)

    async def test_cancellation_during_startup_propagates(self) -> None:
        with patch("vibebaton.gates.asyncio.create_subprocess_shell", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await run_gate_command(CHECK, self.workdir)

    async def test_os_error_after_startup_propagates(self) -> None:
        process = SimpleNamespace(stdout=None, stderr=None, wait=AsyncMock(side_effect=OSError("wait failed")))
        with patch("vibebaton.gates.asyncio.create_subprocess_shell", return_value=process):
            with self.assertRaisesRegex(OSError, "wait failed"):
                await run_gate_command(CHECK, self.workdir)

    def test_suite_environment_error_uses_only_the_last_result(self) -> None:
        startup_failure = _result(CHECK, 127, STARTUP_ERROR)
        ordinary_failure = _result(LINT, 1)

        self.assertIsNone(GateSuiteResult(True, []).environment_error)
        self.assertIsNone(GateSuiteResult(False, [startup_failure, ordinary_failure]).environment_error)


class GateEnvironmentEvidenceTests(unittest.TestCase):
    def test_receipt_payload_omits_an_unset_environment_error(self) -> None:
        result = _result(CHECK, 127)
        for value in (result, asdict(result)):
            with self.subTest(result_type=type(value).__name__):
                self.assertNotIn("environment_error", receipt_payload("task", "T1", value))

    def test_environment_error_is_a_receipt_and_counts_in_summary(self) -> None:
        table = derive_evidence(RFC, [_receipt_event(1, _result(CHECK, 127, STARTUP_ERROR))])

        row, = table["criteria"]
        self.assertEqual((row["state"], row["result"]), ("receipt", "environment_error"))
        receipt, = row["receipts"]
        self.assertEqual(receipt["environment_error"], STARTUP_ERROR)
        self.assertEqual(receipt["exit_code"], 127)
        self.assertFalse(receipt["passed"])
        self.assertEqual(table["summary"]["environment_error"], 1)
        self.assertEqual(table["summary"]["failed"], 0)
        self.assertEqual(table["summary"]["passed"], 0)

    def test_ordinary_failure_outranks_an_environment_error_on_the_same_criterion(self) -> None:
        table = derive_evidence(RFC, [
            _receipt_event(1, _result(LINT, 127)),
            _receipt_event(2, _result(CHECK, 127, STARTUP_ERROR)),
        ])

        row, = table["criteria"]
        self.assertEqual((row["state"], row["result"]), ("receipt", "failed"))
        self.assertEqual(table["summary"]["environment_error"], 0)

    def test_only_the_latest_receipt_for_a_command_affects_the_result(self) -> None:
        events = [
            _receipt_event(1, _result(CHECK, 127)),
            _receipt_event(2, _result(CHECK, 127, STARTUP_ERROR)),
        ]
        self.assertEqual(derive_evidence(RFC, events)["criteria"][0]["result"], "environment_error")

        events.append(_receipt_event(3, _result(CHECK, 0)))
        table = derive_evidence(RFC, events)
        self.assertEqual(table["criteria"][0]["result"], "passed")
        self.assertEqual([r["event_id"] for r in table["criteria"][0]["receipts"]], [1, 2, 3])

    def test_diagnosis_ignores_startup_errors_when_counting_repeated_failures(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = StateStore(repo / "state.sqlite")
        run_id = store.create_run(repo, repo / "rfc.md")
        task = TaskSpec("T1", "Run check", verify_cmd=CHECK)
        store.register_plan(run_id, PlanDAG("v1", "S", [MilestoneSpec("M1", "Checks", tasks=[task])]))
        store.update_task(run_id, "T1", status=TaskStatus.FAILED)
        startup_failure = _result(CHECK, 127, STARTUP_ERROR)
        ordinary_failure = _result(CHECK, 127)

        record_gate_receipts(store, run_id, "task", "T1", [startup_failure, ordinary_failure])
        self.assertFalse(failure_signals(failure_facts(store, run_id))["repeated_gate_failure"])

        permission_failure = _result(CHECK, 126, "PermissionError: launch denied")
        record_gate_receipts(store, run_id, "task", "T1", [ordinary_failure, permission_failure])
        self.assertTrue(failure_signals(failure_facts(store, run_id))["repeated_gate_failure"])


class GateEnvironmentEngineTests(EngineHarness):
    def write_config(self, *, poll_interval_sec: float) -> None:
        super().write_config(poll_interval_sec=poll_interval_sec)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["policies"].update(
            auto_resolve_merge_conflicts=True, max_self_heal_attempts=2, max_review_rejects=2,
            require_human_approval_at=["final_merge"],
        )
        config["roles"]["critical_executor"] = {"provider": "worker", "model": "flash@low"}
        self.config_path.write_text(json.dumps(config), encoding="utf-8")

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch("vibebaton.engine.get_diff_against", return_value=""))
        self.review = self.enterContext(patch.object(
            self.engine, "_run_review", return_value=ReviewVerdict("M1", "reviewer", VerdictKind.PASS, "OK"),
        ))

    async def test_gate_environment_errors_wait_at_their_scope_and_resume_after_approval(self) -> None:
        for scope, task_id in (("task", "T1"), ("milestone", None), ("merge", "T1"), ("merge", None)):
            with self.subTest(scope=scope, task_id=task_id):
                await self._assert_gate_pause_and_resume(scope, task_id)

    async def test_merge_gate_voids_an_interrupted_milestone_fix(self) -> None:
        self.review.side_effect = [
            ReviewVerdict("M1", "reviewer", VerdictKind.MINOR_FIX, "Adjust the result"),
            self.review.return_value,
        ]

        run_id = await self._assert_gate_pause_and_resume("merge", None, during_fix=True)

        fix_rounds = [
            (event["kind"], json.loads(event["payload_json"])["round"])
            for event in self.store.get_events(run_id, limit=-1)
            if event["kind"] in ("milestone_fix_round", "milestone_fix_round_voided")
        ]
        self.assertEqual(fix_rounds, [("milestone_fix_round", 1), ("milestone_fix_round_voided", 1)])
        self.assertEqual(self.review.await_args.kwargs["artifact_key"], "milestone_M1_review_r0")

    async def _assert_gate_pause_and_resume(
        self, scope: str, task_id: str | None, *, during_fix: bool = False,
    ) -> str:
        task = TaskSpec("T1", "Check the result", reviewer_role=None, verify_cmd=CHECK)
        plan = PlanDAG("v1", "S", [MilestoneSpec("M1", "Checks", gate_commands=[CHECK, LINT], tasks=[task])])
        plan_path = self.repo / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        run_id = self.store.create_run(self.repo, self.rfc_path, plan_path=plan_path)
        # The harness fabricates task results, review verdicts and merge outcomes.
        fx.legacy_sample(self.store, run_id)
        self.store.register_plan(run_id, plan)
        self.store.update_task(
            run_id, "T1", status=TaskStatus.PENDING if task_id else TaskStatus.PASSED,
            attempts=2, self_heal_count=1,
        )
        before = self.store.get_task(run_id, "T1")
        command = CHECK if task_id else LINT
        merge_worktree = self.repo / "merge-check"
        environment_ready = False

        async def run_suite(commands: list[str], *, workdir: Path, **_: Any) -> GateSuiteResult:
            results = [_result(cmd, 0) for cmd in commands]
            if not environment_ready and commands[-1] == command and (workdir == merge_worktree) == (scope == "merge"):
                results[-1] = _result(command, 127, STARTUP_ERROR)
                return GateSuiteResult(False, results)
            return GateSuiteResult(True, results)

        def merge(
            repo: Path, source: str, target: str, *_: Any,
            gate_checker: Callable[[Path], bool] | None = None, **_kwargs: Any,
        ) -> MergeResult:
            if scope == "merge" and gate_checker is not None:
                # Git checks the staged resolution and wraps gate-checker exceptions.
                try:
                    passed = gate_checker(merge_worktree)
                except Exception as exc:
                    raise MergeConflictError(source, target, ["result.txt"], reason="gate checker failed") from exc
                if not passed:
                    raise MergeConflictError(source, target, ["result.txt"], reason="gate rejected resolution")
            return {"merged": True, "conflicts": [], "resolved_by_ai": False}

        with (
            patch("vibebaton.engine.run_gate_suite", side_effect=run_suite) as gates,
            patch("vibebaton.engine.merge_branch_with_resolver", side_effect=merge),
        ):
            status = await self.engine.execute_run(run_id)

            self.assertEqual(status, RunStatus.WAITING_HUMAN, self.store.get_run(run_id)["summary"])
            parked = self.store.get_task(run_id, "T1")
            self.assertEqual(parked["status"], TaskStatus.WAITING_HUMAN if task_id else TaskStatus.PASSED)
            for field in ("self_heal_count", "escalated", "review_reject_count"):
                self.assertEqual(parked[field], before[field], field)
            events = self.store.get_events(run_id, limit=-1)
            forbidden = {
                "mechanical_gate_caught", "task_escalated", "milestone_gate_failed", "milestone_fix_applied",
                "merge_conflict_detected", "merge_conflict_resolved", "merge_conflict_failed", "git_error",
            }
            if not during_fix:
                forbidden.update(("milestone_fix_round", "milestone_fix_round_voided"))
            self.assertEqual(forbidden.intersection(event["kind"] for event in events), set())
            blocked, = [event for event in events if event["kind"] == "gate_environment_error"]
            self.assertEqual((blocked["task_id"], blocked["milestone_id"]), (task_id, "M1"))
            attention, = [event for event in events if event["kind"] == "human_attention_required"]
            decision, = _open_decision_payloads(self.store, self.store.list_open_decisions(run_id))
            self.assertEqual((decision["decision_kind"], decision["task_id"], decision["milestone_id"]),
                             ("general", task_id, "M1"))
            details = {"reason": "gate_environment_error", "command": command, "environment_error": STARTUP_ERROR}
            for payload in (json.loads(blocked["payload_json"]), json.loads(attention["payload_json"]), decision):
                self.assertEqual({key: payload[key] for key in details}, details)
            receipt, = [item for item in gate_receipts(events) if item.get("environment_error")]
            self.assertEqual((receipt["scope"], receipt["command"], receipt["environment_error"]),
                             (scope, command, STARTUP_ERROR))

            gate_calls_before = gates.await_count
            review_calls_before = self.review.await_count
            worker_calls_before = self.cli.await_count
            resolved = self.store.resolve_decision(run_id, "approve", decision_id=decision["decision_id"])
            self.assertEqual(resolved["run_status"], RunStatus.RUNNING)
            environment_ready = True

            status = await self.engine.execute_run(run_id)

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
        self.assertEqual(self.store.list_open_decisions(run_id), [])
        self.assertGreater(gates.await_count, gate_calls_before)
        self.assertEqual(self.review.await_count, review_calls_before + 1)
        self.assertEqual(self.cli.await_count, worker_calls_before + (1 if task_id else 0))
        after = self.store.get_task(run_id, "T1")
        for field in ("self_heal_count", "escalated", "review_reject_count"):
            self.assertEqual(after[field], before[field], field)
        events = self.store.get_events(run_id, limit=-1)
        self.assertEqual(forbidden.intersection(event["kind"] for event in events), set())
        return run_id


class FinalGateEnvironmentTests(GuidedApiTestCase):
    def test_final_approval_records_the_startup_failure_receipt(self) -> None:
        with all_ready_host():
            status, body = self._post("/api/runs/start", {"rfc_markdown": RFC})
        self.assertEqual(status, 201, body)
        run_id = fx.legacy_sample(self.store, body["run_id"])
        self.store.register_plan(run_id, PlanDAG("v1", "S", [
            MilestoneSpec("M1", "Checks", tasks=[TaskSpec("T1", "Check", verify_cmd=CHECK)]),
        ]))
        _git(self.repo, "checkout", "-q", f"baton/runs/{run_id}")
        (self.repo / "feature.txt").write_text("run\n", encoding="utf-8")
        _git(self.repo, "add", "feature.txt")
        _git(self.repo, "commit", "-qm", "Implement the feature")
        self.store.set_run_result_sha(run_id, _git(self.repo, "rev-parse", "HEAD"))
        self.store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE)
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "commit", "--allow-empty", "-qm", "Advance main before approval")
        main_head = _git(self.repo, "rev-parse", "HEAD")
        failure = _result(CHECK, 127, STARTUP_ERROR)

        with patch("vibebaton.web_server.run_gate_suite", return_value=GateSuiteResult(False, [failure])):
            status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})

        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "GATE_EXECUTION_FAILED", body)
        self.assertEqual(body["gates"], [asdict(failure)])
        receipt, = gate_receipts(self.store.get_events(run_id, limit=-1))
        self.assertEqual((receipt["scope"], receipt["target_id"], receipt["command"]), ("final", run_id, CHECK))
        self.assertEqual((receipt["exit_code"], receipt["passed"], receipt["environment_error"]),
                         (127, False, STARTUP_ERROR))
        self.assertEqual(_git(self.repo, "rev-parse", "main"), main_head)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.READY_FOR_FINAL_GATE)


if __name__ == "__main__":
    unittest.main()

"""Gate failure feedback: readable excerpts and out-of-scope failing-test diagnosis."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import DEFAULT, patch

from tests import repair_fixtures as fx
from tests.process_tree_probe import require_process_tree_kill
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.gates import GateCommandResult, GateSuiteResult, out_of_scope_failing_tests, run_gate_command
from vibebaton.git_ops import WhitelistCheckResult
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


_ACCESS = '127.0.0.1 - - [04/Dec/2026 19:00:51] "POST /api/graph/validate HTTP/1.1" 200 -'
_VERIFY = "python -m unittest tests.test_approval_policy_web tests.test_web_server"


def _failure_block(test: str, module: str, filler: int) -> str:
    return (
        "======================================================================\n"
        f"FAIL: {test} ({module}.{test})\n"
        "----------------------------------------------------------------------\n"
        "Traceback (most recent call last):\n"
        f'  File "D:\\repo\\{module.rsplit(".", 1)[0].replace(".", chr(92))}.py", line 120, in {test}\n'
        "    self.assertEqual(set(body), expected)\n"
        '  File "D:\\repo\\src\\vibebaton\\web_server.py", line 900, in _json\n'
        "    return payload\n"
        "AssertionError: Items in the first set but not the second:\n"
        + "".join(f"'approval_policy_{i}'\n" for i in range(filler))
    )


def _incident_stderr() -> str:
    """Three unittest failures interleaved with http.server access-log noise."""
    blocks = [
        _failure_block("test_role_config_keys", "tests.test_web_server.TestRoleConfigApi", 40),
        _failure_block("test_event_sequence", "tests.test_web_server.TestRunEvents", 20),
        _failure_block("test_policy_saved", "tests.test_approval_policy_web.TestApprovalPolicyApi", 5),
    ]
    noise = "\n".join([_ACCESS] * 15)
    return (
        "..F.\n" + noise + "\n" + blocks[0] + noise + "\n" + blocks[1] + blocks[2]
        + "----------------------------------------------------------------------\n"
        "Ran 42 tests in 3.210s\n\nFAILED (failures=3)"
    )


def _failed_suite(stderr: str, command: str = _VERIFY, stdout: str = "") -> GateSuiteResult:
    return GateSuiteResult(False, [GateCommandResult(command, False, 1, stdout, stderr, 1.5)])


class SummaryTextTests(unittest.TestCase):
    def test_access_log_lines_are_dropped_and_other_lines_kept(self) -> None:
        stderr = "\n".join([
            _ACCESS,
            '::1 - - [04/Dec/2026 19:00:52] "GET /api/runs?limit=5 HTTP/1.0" 404 123',
            "code 404, message File not found",
            "AssertionError: 127.0.0.1 - - looks like a log but is not",
        ])

        text = _failed_suite(stderr).summary_text()

        self.assertNotIn("POST /api/graph/validate", text)
        self.assertNotIn("GET /api/runs", text)
        self.assertIn("code 404, message File not found", text)
        self.assertIn("AssertionError: 127.0.0.1 - - looks like a log but is not", text)

    def test_incident_failure_block_survives_intact_within_default_budget(self) -> None:
        stderr = _incident_stderr()
        without_noise = "\n".join(line for line in stderr.splitlines() if line != _ACCESS)
        failures = without_noise[without_noise.index("=" * 70):]
        self.assertGreater(len(failures), 2500)

        text = _failed_suite(stderr).summary_text()

        self.assertLessEqual(len(text), 8000)
        self.assertTrue(text.startswith(f"### Gate `{_VERIFY}` -> FAIL (exit=1) (1.50s)\n\nSTDERR:\n"))
        self.assertIn(failures, text)
        self.assertEqual(text.count("FAIL: "), 3)
        self.assertNotIn(_ACCESS, text)

    def test_one_stream_uses_budget_the_other_does_not_need(self) -> None:
        stdout = "short stdout"
        stderr = "".join(f"line {i:04d}\n" for i in range(600)).strip()  # ~6000 chars

        text = _failed_suite(stderr, stdout=stdout).summary_text()

        self.assertIn("STDOUT:\nshort stdout", text)
        self.assertIn(stderr, text)

    def test_trimming_drops_oldest_output_and_keeps_the_end(self) -> None:
        stdout = "".join(f"out {i:05d}\n" for i in range(3000)).strip()
        stderr = "".join(f"err {i:05d}\n" for i in range(3000)) + "FAILED (failures=1)"

        text = _failed_suite(stderr, stdout=stdout).summary_text()

        self.assertEqual(len(text), 8000)
        self.assertTrue(text.startswith("### Gate `"))
        self.assertTrue(text.endswith("err 02999\nFAILED (failures=1)"))
        self.assertIn("out 02999", text)
        self.assertNotIn("err 00000", text)
        self.assertNotIn("out 00000", text)
        self.assertLess(abs(text.count("out ") - text.count("err ")), 3)

    def test_passing_gates_list_headers_only(self) -> None:
        suite = GateSuiteResult(True, [GateCommandResult("npm test", True, 0, "noise", "noise", 0.25)])

        self.assertEqual(suite.summary_text(), "### Gate `npm test` -> PASS (0.25s)")


class OutOfScopeFailingTestsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for rel in ("tests/test_web_server.py", "tests/test_approval_policy_web.py", "src/vibebaton/web_server.py"):
            (self.workdir / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.workdir / rel).write_text("", encoding="utf-8")
        self.allowed = [
            "src/vibebaton/db.py", "src/vibebaton/engine.py", "src/vibebaton/web_server.py",
            "tests/test_approval_policy_web.py",
        ]

    def test_incident_reports_only_the_failing_test_file_outside_allowed_paths(self) -> None:
        found = out_of_scope_failing_tests(_failed_suite(_incident_stderr()), self.workdir, self.allowed)

        self.assertEqual(found, ["tests/test_web_server.py"])

    def test_test_file_matched_by_glob_is_in_scope(self) -> None:
        found = out_of_scope_failing_tests(_failed_suite(_incident_stderr()), self.workdir, ["src/**", "tests/*"])

        self.assertEqual(found, [])

    def test_empty_whitelist_means_no_restriction(self) -> None:
        self.assertEqual(out_of_scope_failing_tests(_failed_suite(_incident_stderr()), self.workdir, []), [])

    def test_legacy_unittest_header_and_error_form(self) -> None:
        stderr = "ERROR: test_x (tests.test_web_server.TestX)\nFAIL: setUpClass (tests.test_web_server.TestY)\n"

        found = out_of_scope_failing_tests(_failed_suite(stderr), self.workdir, self.allowed)

        self.assertEqual(found, ["tests/test_web_server.py"])

    def test_discover_start_directory_resolves_bare_module_names(self) -> None:
        stderr = "FAIL: test_x (test_web_server.TestRoleConfigApi.test_x)\n"

        found = out_of_scope_failing_tests(
            _failed_suite(stderr, command="python -m unittest discover -s tests"), self.workdir, self.allowed,
        )
        unresolved = out_of_scope_failing_tests(_failed_suite(stderr), self.workdir, self.allowed)

        self.assertEqual(found, ["tests/test_web_server.py"])
        self.assertEqual(unresolved, [])

    def test_test_files_outside_workdir_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as other:
            (Path(other) / "test_web_server.py").write_text("", encoding="utf-8")
            outside = Path(other).as_posix()
            suites = (
                _failed_suite("FAIL: test_x (test_web_server.T.test_x)\n",
                              command=f"python -m unittest discover -s {outside}"),
                _failed_suite("", command="pytest", stdout=f"FAILED {outside}/test_web_server.py::test_x\n"),
            )
            for suite in suites:
                with self.subTest(command=suite.results[0].command):
                    self.assertEqual(out_of_scope_failing_tests(suite, self.workdir, self.allowed), [])

    def test_pytest_summary_lines(self) -> None:
        stdout = (
            "FAILED tests/test_web_server.py::TestRoleConfigApi::test_x - AssertionError\n"
            "ERROR tests/test_web_server.py - ImportError\n"
            "FAILED tests/test_approval_policy_web.py::test_policy\n"
            "FAILED tests/test_missing.py::test_gone\n"
        )

        found = out_of_scope_failing_tests(
            _failed_suite("", command="pytest", stdout=stdout), self.workdir, self.allowed,
        )

        self.assertEqual(found, ["tests/test_web_server.py"])

    def test_missing_modules_and_traceback_frames_are_ignored(self) -> None:
        stderr = (
            "FAIL: test_x (tests.test_deleted.TestX.test_x)\n"
            "ERROR: test_web_server (unittest.loader._FailedTest.test_web_server)\n"
            '  File "src/vibebaton/engine.py", line 1, in run\n'
        )

        self.assertEqual(out_of_scope_failing_tests(_failed_suite(stderr), self.workdir, ["docs/*"]), [])

    def test_result_is_capped(self) -> None:
        for i in range(15):
            (self.workdir / "tests" / f"test_m{i:02d}.py").write_text("", encoding="utf-8")
        stderr = "".join(f"FAIL: test_x (tests.test_m{i:02d}.T.test_x)\n" for i in range(15))

        found = out_of_scope_failing_tests(_failed_suite(stderr), self.workdir, self.allowed)

        self.assertEqual(found, [f"tests/test_m{i:02d}.py" for i in range(10)])


class GateTimeoutOutputTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_keeps_partial_output(self) -> None:
        require_process_tree_kill(self)
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "hang.py").write_text(
                "import sys, time\nprint('test_hangs_here ... started', flush=True)\n"
                "print('stderr progress', file=sys.stderr, flush=True)\ntime.sleep(30)\n",
                encoding="utf-8",
            )

            result = await run_gate_command(f'"{sys.executable}" hang.py', workdir, timeout_sec=2)

        self.assertEqual(result.exit_code, 124)
        self.assertFalse(result.passed)
        self.assertIn("test_hangs_here ... started", result.stdout)
        self.assertIn("stderr progress", result.stderr)
        self.assertTrue(result.stderr.endswith("Gate command timed out after 2s"))


class TaskGateScopeDiagnosisTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config_path = self.repo / "baton.json"
        config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"worker": {}},
            "roles": {"bulk_worker": {"provider": "worker", "model": "flash@low"}},
        }), encoding="utf-8")
        self.rfc_path = self.repo / "rfc.md"
        self.rfc_path.write_text("# Gate feedback test", encoding="utf-8")
        self.store = StateStore(self.repo / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(config_path), self.store)
        git_ops = self.enterContext(patch.multiple(
            "vibebaton.engine", ensure_git_ready=DEFAULT, ensure_branch=DEFAULT,
            create_worktree=DEFAULT, remove_worktree=DEFAULT,
            commit_worktree_changes=DEFAULT, merge_branch_into=DEFAULT,
        ))
        git_ops["ensure_git_ready"].return_value = "main"
        self.enterContext(patch(
            "vibebaton.engine.check_path_whitelist", return_value=WhitelistCheckResult(True, [], []),
        ))
        self.enterContext(patch.object(self.engine, "_run_milestone_gate_and_review", return_value=True))
        self.cli = self.enterContext(patch(
            "vibebaton.engine.run_provider_cli", return_value=CLIResult("ok", 0, "", "", 0, []),
        ))
        self.gates = self.enterContext(patch("vibebaton.engine.run_gate_suite"))

    async def _run_task(self, task: TaskSpec) -> tuple[str, RunStatus]:
        plan_path = self.repo / "plan.json"
        plan = PlanDAG("v1", "M", [MilestoneSpec("M1", "Gate feedback", tasks=[task])])
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        run_id = self.store.create_run(self.repo, self.rfc_path, plan_path=plan_path)
        fx.legacy_sample(self.store, run_id)
        return run_id, await self.engine.execute_run(run_id)

    def _failing_gate(self, commands: list[str], *, workdir: Path, timeout_sec: int = 1800, on_command_start: object = None) -> GateSuiteResult:
        for rel in ("tests/test_web_server.py", "tests/test_approval_policy_web.py"):
            (workdir / rel).parent.mkdir(parents=True, exist_ok=True)
            (workdir / rel).write_text("", encoding="utf-8")
        return _failed_suite(_incident_stderr(), command=commands[0])

    def _task(self, allowed_paths: list[str]) -> TaskSpec:
        return TaskSpec(
            "T1", "Approval policy API", reviewer_role=None, verify_cmd=_VERIFY, max_self_heal=1,
            escalate_role="bulk_worker", pinned=True, assigned_model="flash@low", allowed_paths=allowed_paths,
        )

    async def test_out_of_scope_failing_tests_reach_feedback_event_and_last_error(self) -> None:
        self.gates.side_effect = self._failing_gate

        run_id, status = await self._run_task(self._task(["src/**", "tests/test_approval_policy_web.py"]))

        self.assertEqual(status, RunStatus.FAILED)
        prompts = [call.kwargs["prompt"] for call in self.cli.await_args_list]
        self.assertEqual(len(prompts), 2)
        self.assertNotIn("outside this task's allowed_paths", prompts[0])
        self.assertIn(
            "The failing tests are in file(s) outside this task's allowed_paths and cannot be edited: "
            "tests/test_web_server.py.",
            prompts[1],
        )
        caught = [json.loads(e["payload_json"]) for e in self.store.get_events(run_id)
                  if e["kind"] == "mechanical_gate_caught"]
        self.assertEqual(caught, [
            {"command": _VERIFY, "out_of_scope_tests": ["tests/test_web_server.py"]},
        ] * 2)
        last_error = self.store.get_task(run_id, "T1")["last_error"]
        self.assertLessEqual(len(last_error), 1000)
        self.assertTrue(last_error.startswith(
            "Failing tests live outside this task's allowed_paths: tests/test_web_server.py. "
            "The plan must add them to the task's allowed_paths, or the task must stay compatible with them.\n"
            f"### Gate `{_VERIFY}` -> FAIL"
        ))

    async def test_in_scope_failures_keep_the_existing_feedback(self) -> None:
        self.gates.side_effect = self._failing_gate

        run_id, status = await self._run_task(self._task(["src/**", "tests/**"]))

        self.assertEqual(status, RunStatus.FAILED)
        self.assertNotIn("outside this task's allowed_paths", self.cli.await_args_list[1].kwargs["prompt"])
        caught = [json.loads(e["payload_json"]) for e in self.store.get_events(run_id)
                  if e["kind"] == "mechanical_gate_caught"]
        self.assertEqual(caught, [{"command": _VERIFY}] * 2)
        self.assertTrue(self.store.get_task(run_id, "T1")["last_error"].startswith(f"### Gate `{_VERIFY}` -> FAIL"))


if __name__ == "__main__":
    unittest.main()

"""Small real process and worktree fixtures for the full regression queue."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import regression_lock as slots
from vibebaton.gates import read_gate_live_log, run_gate_command
from vibebaton.regression_commands import classify_regression, parallel_options

_COMMAND = "python scripts/run_tests_parallel.py --keep-going --metrics-dir private-path"
_SRC = Path(__file__).resolve().parents[1] / "src"
_WORKER = """
import os, time
from pathlib import Path
from vibebaton.regression_lock import full_run_slot
with full_run_slot(Path.cwd(), os.environ.copy(), lambda msg: print(msg, flush=True)) as waited:
    print(f'waited {waited}', flush=True)
    if os.environ.get('HOLD_FOR_TEST'):
        time.sleep(90)
"""


class RegressionSlotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.base / "repo"
        self.live = self.base / "gate.log"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def test_only_direct_full_runs_reserve_admission(self) -> None:
        with patch.object(slots, "has_regression_runner", return_value=True), self.assertRaisesRegex(
            OSError, "cannot supply a Studio receipt",
        ):
            slots._full_run_root(slots.STUDIO_MILESTONE.replace("--milestone", "--standalone --ref other"),
                                 self.repo, in_studio=True)
        for command in (
            slots.STUDIO_MILESTONE,
            'python -I -B -X utf8 "D:/other branch/scripts/run_wsl_regression.py" --milestone',
            _COMMAND, r'py -3.11 .\Scripts\RUN_TESTS_PARALLEL.py -j8 --no-retry',
            f'"{sys.executable}" -X utf8 -B scripts/run_tests_parallel.py -j 8 --heavy-jobs=2',
            'python scripts/run_tests_parallel.py --heavy-jobs 4 --metrics-dir "a b"',
            r'python -X utf8 -B scripts\run_tests_parallel.py --metrics-dir="C:\my logs" --no-retry',
        ):
            self.assertEqual(slots._full_run_root(command, self.repo), self.repo.resolve(), command)
        for command in (
            slots.STUDIO_MILESTONE + " test_one", slots.STUDIO_MILESTONE + " && echo done",
            slots.STUDIO_MILESTONE.replace("--milestone", "--standalone"),
            _COMMAND + " test_one", _COMMAND + " tests/test_a.py", "echo " + _COMMAND,
            'python -c "print(\'scripts/run_tests_parallel.py\')"', _COMMAND + " && echo done",
            r'python scripts\run_tests_parallel.py --metrics-dir="C:\my logs" test_one',
            r'python scripts\run_tests_parallel.py --root="my repo" && echo done',
            _COMMAND + ' --other="not an option"', _COMMAND + " -j test_one",
            _COMMAND + ' --root="unfinished',
        ):
            self.assertIsNone(slots._full_run_root(command, self.repo), command)
        self.assertEqual(slots._full_run_root(_COMMAND + " --root ..", self.repo), self.base.resolve())
        quoted = r'py -3.11 scripts\run_tests_parallel.py --root="..\my repo\checkout" --metrics-dir="a b"'
        self.assertEqual(slots._full_run_root(quoted, self.repo), (self.base / "my repo" / "checkout").resolve())

    def test_aliases_do_not_turn_targeted_runs_into_full_suites(self) -> None:
        tests = self.repo / "tests"
        tests.mkdir()
        for module in ("test_a", "test_b"):
            (tests / f"{module}.py").touch()
        old = _COMMAND + " test_a tests/test_b.py"
        self.assertEqual(parallel_options(old), ["--keep-going", "--metrics-dir", "private-path"])
        examples = {
            "full": [old, "python -m unittest", "python -m unittest tests", "python -m unittest discover -s tests -p 'test_*.py'",
                     "pytest -q ./tests/", "python -m unittest tests.test_a tests.test_b", "pytest tests/*.py",
                     "python -m pytest tests/test_a.py tests/test_b.py", "python -m scripts.run_tests_parallel"],
            "targeted": [_COMMAND + " test_a", "python -m unittest discover -s tests -p test_a.py",
                         "python -m unittest tests.test_a.T.test_f", "pytest tests -k word", "pytest --collect-only",
                         "pytest -x -c pytest.ini tests/test_a.py", "pytest -m smoke",
                         "pytest tests/test_a.py::test_a tests/test_b.py::test_b"],
            "reject": ["pytest && echo done", "echo ok; python -m unittest", "cmd /c " + _COMMAND,
                       "pytest -c pyproject.toml", "pytest -x", "python -m unittest discover --durations 5",
                       'bash -lc "pytest tests"', "python -m pytest --maxfail=1 tests"],
            "other": ["echo pytest", 'python -c "print(1)"', "git status"],
        }
        for intent, commands in examples.items():
            for cmd in commands:
                self.assertEqual(classify_regression(cmd, self.repo), intent, cmd)
        self.assertEqual(classify_regression("pytest test_*.py", tests), "full")
        self.assertIsNone(slots._full_run_root(old, self.repo))
        with patch.object(slots, "has_regression_runner", return_value=True):
            self.assertEqual(slots._full_run_root(old, self.repo), self.repo.resolve())

    async def _wait_for_queue(self, task: asyncio.Task) -> None:
        async with asyncio.timeout(20):
            while "queued" not in read_gate_live_log(self.live)["text"]:
                if task.done():
                    self.fail(str(task.result()))
                await asyncio.sleep(0.02)

    async def test_linked_checkout_queues_outside_gate_budget_then_executes_once(self) -> None:
        linked = self.base / "linked"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "--orphan", "-b", "fixture",
                        str(linked)], check=True, capture_output=True)
        self.assertEqual(slots.regression_state_dir(self.repo), slots.regression_state_dir(linked))
        # Substitute a tiny child at the launch boundary. It uses the same slot API as the runner.
        launches = []

        async def launch(command, **kwargs):
            launches.append(command)
            kwargs["env"]["PYTHONPATH"] = str(_SRC)
            return await asyncio.create_subprocess_exec(sys.executable, "-c", _WORKER, **kwargs)

        with patch("asyncio.create_subprocess_shell", launch):
            with slots.full_run_slot(linked, {}, self.fail_if_queued):
                task = asyncio.create_task(run_gate_command(_COMMAND, self.repo, timeout_sec=2, live_log=self.live))
                await self._wait_for_queue(task)
                queued_at = time.monotonic()
                await asyncio.sleep(2.05)
                self.assertEqual(launches, [])
                self.assertFalse(task.done())
            result = await asyncio.wait_for(task, 15)
        self.assertTrue(result.passed, result.stderr)
        self.assertEqual(launches, [_COMMAND])
        self.assertGreaterEqual(float(result.stdout.split("waited ")[1]), 2)
        self.assertGreaterEqual(time.monotonic() - queued_at - result.duration_sec, 2)
        log = read_gate_live_log(self.live)
        self.assertEqual(log["exit_code"], 0)
        self.assertNotIn("private-path", log["text"])

    def fail_if_queued(self, message: str) -> None:
        self.assertNotIn("queued", message)

    async def test_cancelled_waiter_does_not_start_or_unlock_another_run(self) -> None:
        env = {}
        with slots.full_run_slot(self.repo, env, self.fail_if_queued):
            with self.assertRaisesRegex(OSError, "Recursive"):
                with slots.full_run_slot(self.repo, env.copy(), self.fail_if_queued):
                    self.fail("recursive full run started")
            with patch("asyncio.create_subprocess_shell") as launch:
                task = asyncio.create_task(run_gate_command(_COMMAND, self.repo, live_log=self.live))
                await self._wait_for_queue(task)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                launch.assert_not_called()
            self.assertEqual(read_gate_live_log(self.live)["exit_code"], -1)
            with self.assertRaisesRegex(AssertionError, "queued"):
                with slots.full_run_slot(self.repo, {}, self.fail_if_queued):
                    self.fail("slot released early")
        env[slots._GATE_SLOT] = f"{slots._key(slots.regression_state_dir(self.repo))}:invalid"
        with slots.full_run_slot(self.repo, env, self.fail_if_queued):
            pass

    async def test_orphan_runner_still_excludes_competitors_until_killed(self) -> None:
        env = dict(os.environ, HOLD_FOR_TEST="1", PYTHONPATH=str(_SRC))
        proc = None
        try:
            async with slots.gate_run_slot(_COMMAND, self.repo, env, self.fail_if_queued):
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-c", _WORKER, env=env, cwd=self.repo, stdout=asyncio.subprocess.PIPE,
                )
                line = await asyncio.wait_for(proc.stdout.readline(), 15)
                self.assertIn(b"starting", line)
            launch = self.enterContext(patch("asyncio.create_subprocess_shell", side_effect=FileNotFoundError()))
            task = asyncio.create_task(run_gate_command(_COMMAND, self.repo, live_log=self.live))
            await self._wait_for_queue(task)
            other = self.base / "other"
            subprocess.run(["git", "init", "-q", str(other)], check=True)
            async with slots.gate_run_slot(_COMMAND, other, {}, self.fail_if_queued):
                pass
            async with slots.gate_run_slot(_COMMAND + " test_one", self.repo, {}, self.fail_if_queued):
                pass
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
        # Admission must resume and a launch failure must still fail the gate.
        result = await asyncio.wait_for(task, 15)
        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 127)
        launch.assert_awaited_once()
        self.assertIn("starting", read_gate_live_log(self.live)["text"])

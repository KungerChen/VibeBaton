"""Small real process and worktree fixtures for the full regression queue."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import evidence, regression_lock as slots, regression_proof as proof
from vibebaton.gates import read_gate_live_log, run_gate_command
from vibebaton.regression_commands import classify_regression, parallel_options, targeted_modules
from tests.test_evidence import event
from tests.test_wsl_regression import gate_database, passing_attempts, runner, SHA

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
    def init_repo(self, name: str) -> Path:
        repo = self.base / name
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def setUp(self) -> None:
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.init_repo("repo")
        self.live = self.base / "gate.log"

    @staticmethod
    def targeted_plan(jobs=14, **fields):
        return dict(selection="targeted", fallback_reason=None, diagnostic=False, tree="a"*40, native_head=SHA,
                    executor=runner.executors(),
                    options=dict(j=jobs, heavy_jobs=jobs, no_retry=False, keep_going=False, metrics_dir=None), **fields)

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

    def modules(self, *names: str) -> Path:
        tests = self.repo / "tests"
        tests.mkdir()
        for module in names:
            (tests / f"{module}.py").touch()
        return tests

    def test_aliases_do_not_turn_targeted_runs_into_full_suites(self) -> None:
        tests = self.modules("test_a", "test_b")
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
                self.assertEqual(targeted_modules(cmd, self.repo), ["test_a.py"] if cmd == _COMMAND + " test_a" else [], cmd)
        self.assertEqual(classify_regression("pytest test_*.py", tests), "full")
        (tests / "test_a.py").write_text("def test_function(): pass\n")
        self.assertEqual(targeted_modules("pytest tests/test_a.py", self.repo), [])
        with self.assertRaises(OSError):
            slots.managed_gate_root(slots.FULL_COMMAND + " --root .. test_a", self.repo, "task")
        self.assertIsNone(slots._full_run_root(old, self.repo))
        with patch.object(slots, "has_regression_runner", return_value=True):
            self.assertEqual(slots._full_run_root(old, self.repo), self.repo.resolve())

    async def test_exact_modules_have_a_private_ticket_without_admission(self) -> None:
        self.modules("test_a", "test_b", "test_c")
        command = _COMMAND + r" -j2 --no-retry tests\test_b.py test_a test_b"
        expected = ["test_b.py", "test_a.py"]
        for cmd in (command, "python -m unittest tests.test_b tests.test_a",
                    "pytest -q tests/test_b.py tests/test_a.py"):
            self.assertEqual(targeted_modules(cmd, self.repo), expected)
        for cmd in (command + " && echo OK", command + " --root ..", "pytest tests/test_a.py -k case",
                    "pytest tests/test_a.py::T", "python -m unittest tests.test_a.T", command + " test_c"):
            self.assertEqual(targeted_modules(cmd, self.repo), [])
        env = {slots.STUDIO_GATE: "foreign", slots._GATE_SLOT: "stale"}
        self.enterContext(slots.regression_source(gate_db=self.base / "db", scope="task"))
        async with slots.gate_run_slot(command, self.repo, env, self.fail):
            self.assertNotIn(slots.STUDIO_GATE, env)
        self.enterContext(patch.object(slots, "has_regression_runner", return_value=True))
        self.enterContext(patch.object(slots, "probe_git", return_value=subprocess.CompletedProcess([], 0, "a"*40)))
        self.enterContext(patch("vibebaton.studio_settings.regression_settings", return_value={"enabled": False}))
        tickets = set()
        for _ in range(2):
            expected_registration = slots.register_targeted(self.live.stem)
            async with slots.gate_run_slot(command, self.repo, env, self.fail, live_log=self.live):
                self.assertNotIn(slots._GATE_SLOT, env)
                context = json.loads(env[slots.STUDIO_GATE])
                self.assertEqual(context["ticket"], expected_registration["ticket"])
                self.assertEqual((context["modules"], context["command"], context["enabled"]), (expected, command, False))
                tickets.add(context["ticket"])
            self.assertNotIn(slots.STUDIO_GATE, env)
        self.assertEqual(len(tickets), 2)

    def test_targeted_gate_requires_the_registered_task_and_open_event(self):
        root = self.repo.resolve()
        command = slots.FULL_COMMAND + " test_a"
        gate = dict(log_key="key", scope="task", target_id="T", command=command, index=1, total=1)
        db = root / "events.db"
        context = dict(root=str(root), command=command, sha=SHA, db=str(db), integrated=None,
                       log=str(root / ".baton/runs/run/gates/key.log"), modules=["test_a.py"], ticket="a"*32)
        self.enterContext(patch.dict(os.environ, {slots.STUDIO_GATE: json.dumps(context)}))
        self.enterContext(patch.object(Path, "cwd", return_value=root))
        with gate_database(db, root, "M", 1, gate) as conn:
            spec = json.dumps(dict(verify_cmd=command))
            conn.execute("INSERT INTO tasks VALUES ('run','T','M',?)", (spec,))
            active = runner.current_studio_gate(SHA)
            self.assertEqual((active["mode"], active["gate"], active["ticket"]), ("targeted", 1, context["ticket"]))
            for task, registered in (("other", spec), ("T", "{}")):
                conn.execute("UPDATE events SET task_id=?", (task,))
                conn.execute("UPDATE tasks SET spec_json=?", (registered,))
                with self.subTest(task=task), self.assertRaisesRegex(RuntimeError, "task command registration"):
                    runner.current_studio_gate(SHA)
            conn.execute("UPDATE tasks SET spec_json=?", (spec,))
            conn.execute("INSERT INTO events SELECT 2,run_id,milestone_id,task_id,'gate_receipt',payload_json FROM events")
            with self.assertRaisesRegex(RuntimeError, "closed"):
                runner.current_studio_gate(SHA)

    def test_targeted_windows_plan_is_exact_and_fallback_needs_a_reason(self):
        module = "test_a.py"
        modules = set(runner.NATIVE) | {module}
        context = dict(root=self.repo, modules=sorted(modules), command=slots.FULL_COMMAND + " -j2 test_a", sha=SHA)
        plan = self.targeted_plan(2, candidate=SHA, linux=[module], native=runner.NATIVE, wsl_unavailable=runner.NATIVE)
        guest = dict(candidate=SHA, source_tree=plan["tree"], mode="modules", modules=["test_a"], gate=None,
                     clean=True, removed=True, runs=[dict(rc=0, remaining=[], lingering=[])])
        matrix = {module + "::T.test_a": dict(wsl=["skip", "Windows"], windows=["ok"])}
        files = {"linux/results.json": guest, "wsl-coverage.json": dict(not_scheduled=runner.NATIVE, skipped=matrix),
                 "native-plan.json": dict(modules=sorted(modules), supplemental=[module])}
        (self.base / "linux").mkdir()
        for name, data in files.items():
            runner.write(self.base / name, data)
        report = dict(selection="targeted", fallback_reason=None, backend="wsl2", wsl_modules=1,
                      windows_modules=len(modules), hashes={name: runner.digest(self.base / name) for name in files})
        sides = proof._platforms(self.base, plan, report, modules, matrix, True)
        self.assertEqual(sides["windows"][1], modules)
        for change in (dict(linux=[]), dict(native={}), dict(linux=sorted(modules)), dict(tree="b"*40)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                proof._platforms(self.base, dict(plan, **change), report, modules, matrix, True)
        report["backend"] = "windows-fallback"
        for reason in (None, "arbitrary", "WSL2 supports at most 20 workers."):
            report["fallback_reason"] = plan["fallback_reason"] = reason
            with self.assertRaisesRegex(ValueError, "unexplained"):
                proof._target_plan(context, plan, report)
        report["fallback_reason"] = plan["fallback_reason"] = "WSL2 preflight unavailable (offline)."
        with patch.object(proof, "probe_git", return_value=subprocess.CompletedProcess([], 0, plan["tree"])):
            proof._target_plan(context, plan, report)
            cli = "run_wsl_regression.py"
            for change, message in ((dict(executor=plan["executor"] | {cli: "stale"}), "executor"),
                                    (dict(executor={cli: plan["executor"][cli]}), "executor"),
                                    (dict(options=dict(plan["options"], j=1)), "options"),
                                    (dict(options=dict(plan["options"], metrics_dir="other")), "options"),
                                    (dict(native_head="b"*40), "tree")):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                    proof._target_plan(context, dict(plan, **change), report)

    def test_targeted_recovery_rebuilds_scope_and_checks_the_evidence(self):
        self.modules("test_a", "test_b")
        self.enterContext(patch.object(evidence, "has_regression_runner", return_value=True))
        self.enterContext(patch.object(proof, "sys", platform="linux"))

        def git(root, verb, *args):
            output = "a"*40 if verb == "rev-parse" else "tests/test_a.py\ntests/test_b.py\n"
            return subprocess.CompletedProcess([], 0, output)

        self.enterContext(patch.object(proof, "probe_git", side_effect=git))
        command = slots.FULL_COMMAND + " test_a"
        candidate = evidence.Candidate(evidence.NodeKey("run", "task", "T"), 0, "c", SHA, SHA, SHA)
        validation = evidence.ValidationRound(candidate, "suite", (command,))
        meta = dict(evidence._gate_metadata(validation, 1), checkout="checkout")
        start = event(1, "gate_started", dict(meta, source="source"), run_id="run", task_id="T")
        receipt = dict(meta, passed=True, exit_code=0, receipt_id="G1", output_tail="OK")

        def recover(workdir):
            end = event(2, "gate_receipt", receipt, run_id="run", task_id="T")
            return evidence._index_gate_events(validation, [start, end], workdir).suite.passed

        self.assertTrue(recover(None))  # Historical display predates targeted receipts.
        with self.assertRaises(evidence.SchemaValidationError):
            recover(self.repo)
        ticket, name = "b"*32, "test_a.py"
        context = dict(root=self.repo, sha=SHA, command=command, modules=[name], enabled=True, ticket=ticket,
                       integrated=None, index=1, log=Path("run/gates") / (meta["log_key"] + ".log"))
        gate = dict(mode="targeted", gate=1, command=command, run="run", ticket=ticket, index=1,
                    candidate=SHA, suite="suite", log_key=meta["log_key"])
        plan = self.targeted_plan(gate=gate, mode="targeted", candidate=SHA, backend="native",
                                  enabled=True, source_ref=None, expected=[name])
        folder = slots.regression_state_dir(self.repo) / "wsl-runs" / f"{SHA[:12]}-{ticket}"
        folder.mkdir(parents=True)
        rows, observations = passing_attempts([name], jobs=14, heavy_jobs=14, no_retry=False, keep_going=False)
        matrix = {name + "::x": dict(native=["ok"], result="passed")}
        files = {"plan.json": plan, "cases.json": matrix, "measurements.json": rows, "observations.json": observations}
        for file, data in files.items():
            runner.write(folder / file, data)
        report = dict(plan, event=1, modules=1, tests=1, totals={"passed": 1}, failures={}, exit_code=0,
                      native_modules=1, not_executed={}, subsystems={"native": rows[-1]},
                      hashes={file: runner.digest(folder / file) for file in files})
        runner.write(folder / "report.json", report)
        result = proof.verify_regression(context)
        receipt.update(regression_required=True, regression=result, output_tail="VB-REGRESSION " + result["sha256"])
        registration = dict(ticket=ticket, enabled=True)
        for invalid in (None, dict(registration, ticket="c"*32), dict(registration, enabled=False)):
            start["payload_json"] = json.dumps(dict(meta, source="source", regression_required=True, targeted=invalid))
            with self.assertRaises(evidence.SchemaValidationError):
                recover(self.repo)
        start["payload_json"] = json.dumps(dict(meta, source="source", regression_required=True, targeted=registration))
        self.assertTrue(recover(self.repo))
        for change in (dict(modules=["test_b.py"]), dict(command=slots.FULL_COMMAND), dict(integrated=SHA)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                proof.verify_regression(dict(context, **change))
        (folder / "cases.json").write_text("{}")
        with self.assertRaisesRegex(evidence.SchemaValidationError, "changed cases"):
            recover(self.repo)

    async def _queued_gate(self, timeout_sec: int = 1800) -> asyncio.Task:
        task = asyncio.create_task(run_gate_command(_COMMAND, self.repo, timeout_sec=timeout_sec, live_log=self.live))
        async with asyncio.timeout(20):
            while "queued" not in read_gate_live_log(self.live)["text"]:
                if task.done():
                    self.fail(str(task.result()))
                await asyncio.sleep(0.02)
        return task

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
                task = await self._queued_gate(2)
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
                task = await self._queued_gate()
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
            task = await self._queued_gate()
            other = self.init_repo("other")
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

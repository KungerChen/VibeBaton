"""Windows gate and CLI job ownership, fallback and cleanup using only fixture children."""

from __future__ import annotations

import asyncio
import ctypes
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_assistant_cli import _watch_process
from vibebaton import assistant_cli, cli_runner, gates
from vibebaton._windows_job import _WindowsJob
from vibebaton.assistant_transport import CancelToken
from vibebaton.config import ProviderConfig


@unittest.skipUnless(sys.platform == "win32", "Windows process jobs")
class GateProcessCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.command = f'"{sys.executable}" worker.py'
        self.log = self.root / "gate.log"
        (self.root / "worker.py").write_text(
            """import os, time
from pathlib import Path
Path("pid.tmp").write_text(str(os.getpid()))
Path("pid.tmp").replace("ready")
print("running", flush=True)
deadline = time.monotonic() + 15
while not Path("release").exists():
    if time.monotonic() > deadline:
        raise TimeoutError
    time.sleep(0.01)
Path("finished").touch()
""", encoding="utf-8",
        )

    def track_job(self, owner=gates, *, require_assignment: bool = True) -> _WindowsJob:
        if not hasattr(ctypes.WinDLL("ntdll"), "NtResumeProcess"):
            self.skipTest("Host lacks NtResumeProcess")
        try:
            job = _WindowsJob()
        except OSError as exc:
            if exc.winerror in (5, 50, 120):
                self.skipTest(f"Host does not permit job creation: {exc}")
            raise
        if require_assignment:
            assign = job._kernel.AssignProcessToJobObject

            def require_job(handle, process):
                assigned = assign(handle, process)
                if not assigned:
                    error = ctypes.get_last_error()
                    if error in (5, 50, 120):
                        self.skipTest(f"Host does not permit child job assignment (WinError {error})")
                    self.fail(f"AssignProcessToJobObject failed with WinError {error}")
                return assigned

            self.enterContext(patch.object(job._kernel, "AssignProcessToJobObject", require_job))
        self.enterContext(patch.object(owner, "_WindowsJob", return_value=job))
        close = self.enterContext(patch.object(job._kernel, "CloseHandle", wraps=job._kernel.CloseHandle))
        self.addCleanup(close.assert_called_once_with, job._handle)
        return job

    def track_children(self, *, direct: bool = False) -> list[asyncio.subprocess.Process]:
        shells = []
        create = asyncio.create_subprocess_shell

        async def launch(command, **kwargs):
            # Fallback tests use a direct child so they work even where taskkill is denied.
            proc = await (asyncio.create_subprocess_exec(sys.executable, "worker.py", **kwargs)
                          if direct else create(command, **kwargs))
            shells.append(proc)
            return proc

        self.enterContext(patch.object(asyncio, "create_subprocess_shell", launch))
        return shells

    async def wait_until_ready(self, gate: asyncio.Task | None = None) -> int:
        ready = self.root / "ready"
        async with asyncio.timeout(10):
            while not ready.exists():
                if gate is not None and gate.done():
                    self.fail(str(gate.result()))
                await asyncio.sleep(0.02)
        return int(ready.read_text())

    async def run_cli(self, script: str, **kwargs) -> cli_runner.CLIResult:
        return await cli_runner.run_provider_cli(
            ProviderConfig("fixture", command=[sys.executable, script], prompt_via="stdin"),
            model="fixture", prompt="a" * 1_000_000, workdir=self.root,
            prompt_file=self.root / "prompt.txt", output_file=self.root / "response.txt", **kwargs,
        )

    async def test_cli_cancellation_after_root_exit_stops_descendant_with_inherited_pipes(self) -> None:
        self.track_job(cli_runner)
        (self.root / "launch.py").write_text(
            'import subprocess, sys\nsubprocess.Popen([sys.executable, "worker.py"], close_fds=False)\n',
            encoding="utf-8",
        )
        children = []
        spawn = asyncio.create_subprocess_exec

        async def collect(*args, **kwargs):
            proc = await spawn(*args, **kwargs)
            children.append(proc)
            return proc

        with patch.object(asyncio, "create_subprocess_exec", collect), patch.object(cli_runner, "_taskkill") as kill:
            task = asyncio.create_task(self.run_cli("launch.py"))
            try:
                pid = await self.wait_until_ready(task)
                async with asyncio.timeout(10):
                    while children[0].returncode is None:
                        await asyncio.sleep(0.02)
                with _watch_process(pid) as alive:
                    self.assertTrue(alive())
                    self.assertTrue(task.cancel())
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertFalse(alive())
                    kill.assert_not_called()
            finally:
                (self.root / "release").touch()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_stalled_cli_terminates_its_job_while_stdin_is_blocked(self) -> None:
        job = self.track_job(cli_runner)
        with patch.object(job, "terminate", wraps=job.terminate) as stop, patch.object(cli_runner, "_taskkill") as kill:
            result = await self.run_cli("worker.py", default_stall_timeout=1, default_hard_timeout=20)
        self.assertEqual(result.status, "stalled")
        self.assertIn("running", result.stdout)
        stop.assert_called_once_with()
        kill.assert_not_called()

    async def test_cli_without_job_api_starts_once_with_no_window(self) -> None:
        (self.root / "echo.py").write_text("import sys; print(len(sys.stdin.read()))", encoding="utf-8")
        with (
            patch.object(cli_runner, "_WindowsJob", side_effect=OSError("jobs unavailable")),
            patch.object(asyncio, "create_subprocess_exec", wraps=asyncio.create_subprocess_exec) as launch,
        ):
            result = await self.run_cli("echo.py")
        self.assertEqual(result.status, "ok", result.stderr)
        self.assertEqual(result.stdout.strip(), "1000000")
        launch.assert_awaited_once()
        self.assertEqual(launch.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    async def test_assistant_alone_starts_and_releases_its_job(self) -> None:
        job = self.track_job(assistant_cli)
        with (
            patch.object(cli_runner, "_WindowsJob", side_effect=AssertionError("nested job")),
            patch.object(job, "start", wraps=job.start) as start,
        ):
            result = await assistant_cli._invoke_cancellable(
                ProviderConfig("fixture", command=[sys.executable, "-c", "print('done')"], prompt_via="stdin"),
                model="fixture", effort=None, prompt="hello", cancel=CancelToken(), cwd=self.root,
                prompt_file=self.root / "prompt.txt", output_file=self.root / "response.txt",
            )
        self.assertEqual(result.status, "ok", result.stderr)
        self.assertEqual(result.stdout.strip(), "done")
        start.assert_called_once()

    def write_background_service(self) -> None:
        (self.root / "launch.py").write_text(
            """import subprocess, sys
subprocess.Popen([sys.executable, "worker.py"], stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
""", encoding="utf-8",
        )

    async def test_cli_cancel_after_process_and_pipes_finish_stops_background_service(self) -> None:
        self.track_job(cli_runner)
        self.write_background_service()
        drained = asyncio.Event()
        hold = asyncio.Event()
        gather, sleep, wait = asyncio.gather, asyncio.sleep, asyncio.wait

        def observe(*args, **kwargs):
            finished = gather(*args, **kwargs)
            if asyncio.current_task() is task:
                finished.add_done_callback(lambda _: drained.set())
            return finished

        async def hold_wait(fs, *args, **kwargs):
            if asyncio.current_task() is task:
                await hold.wait()
            return await wait(fs, *args, **kwargs)

        with patch.object(asyncio, "gather", observe), patch.object(asyncio, "wait", hold_wait):
            task = asyncio.create_task(self.run_cli("launch.py"))
            try:
                pid = await self.wait_until_ready(task)
                await asyncio.wait_for(drained.wait(), 10)
                with _watch_process(pid) as alive:
                    self.assertTrue(alive())
                    self.assertTrue(task.cancel())
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    # TerminateJobObject can return just before the final process handle signals.
                    async with asyncio.timeout(0.5):
                        while alive():
                            await sleep(0.01)
                    self.assertFalse((self.root / "finished").exists())
            finally:
                task.cancel()
                await gather(task, return_exceptions=True)
                (self.root / "release").touch()

    async def test_cli_normal_exit_preserves_background_service(self) -> None:
        self.track_job(cli_runner)
        self.write_background_service()
        try:
            result = await self.run_cli("launch.py")
            self.assertEqual(result.status, "ok", result.stderr)
            with _watch_process(await self.wait_until_ready()) as alive:
                self.assertTrue(alive())
                (self.root / "release").touch()
                async with asyncio.timeout(10):
                    while alive():
                        await asyncio.sleep(0.02)
                self.assertTrue((self.root / "finished").exists())
        finally:
            (self.root / "release").touch()

    async def test_normal_exit_releases_handle_and_leaves_background_service_running(self) -> None:
        self.track_job()
        self.write_background_service()
        gate = asyncio.create_task(gates.run_gate_command(f'"{sys.executable}" launch.py', self.root))
        try:
            result = await asyncio.wait_for(gate, 10)
            self.assertTrue(result.passed, result.stderr)
            # The service may still be starting when the shell exits.
            with _watch_process(await self.wait_until_ready()) as alive:
                self.assertTrue(alive())
                (self.root / "release").touch()
                async with asyncio.timeout(10):
                    while alive():
                        await asyncio.sleep(0.02)
                self.assertTrue((self.root / "finished").exists())
        finally:
            (self.root / "release").touch()

    async def test_cancel_after_shell_exit_terminates_pipe_owner_without_taskkill(self) -> None:
        self.track_job()
        (self.root / "launch.py").write_text(
            'import subprocess, sys\nsubprocess.Popen([sys.executable, "worker.py"], close_fds=False)\n',
            encoding="utf-8",
        )
        shells = self.track_children()
        with patch.object(cli_runner, "_taskkill") as kill:
            gate = asyncio.create_task(gates.run_gate_command(
                f'"{sys.executable}" launch.py', self.root, live_log=self.log,
            ))
            try:
                pid = await self.wait_until_ready(gate)
                async with asyncio.timeout(10):
                    while shells[0].returncode is None:
                        await asyncio.sleep(0.02)
                with _watch_process(pid) as alive:
                    self.assertTrue(alive())
                    self.assertTrue(gate.cancel())
                    with self.assertRaises(asyncio.CancelledError):
                        await gate
                    self.assertFalse(alive())
                    kill.assert_not_called()
                    self.assertEqual(gates.read_gate_live_log(self.log)["exit_code"], -1)
            finally:
                (self.root / "release").touch()
                gate.cancel()
                await asyncio.gather(gate, return_exceptions=True)

    async def test_assignment_denied_resumes_once_then_falls_back_on_cancellation(self) -> None:
        job = self.track_job(require_assignment=False)
        self.enterContext(patch.object(job._kernel, "AssignProcessToJobObject", return_value=0))
        children = self.track_children(direct=True)
        with patch.object(cli_runner, "_taskkill", side_effect=lambda pid, timeout: children[0].kill() or True) as kill:
            gate = asyncio.create_task(gates.run_gate_command(self.command, self.root))
            try:
                pid = await self.wait_until_ready(gate)
                gate.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await gate
                child, = children
                self.assertEqual(child.pid, pid)
                self.assertIsNotNone(child.returncode)
                kill.assert_called_once_with(pid, timeout=0.75)
            finally:
                (self.root / "release").touch()
                gate.cancel()
                await asyncio.gather(gate, return_exceptions=True)

    async def test_job_termination_failure_falls_back_and_preserves_timeout(self) -> None:
        job = self.track_job()
        children = self.track_children(direct=True)
        with (
            patch.object(job._kernel, "TerminateJobObject", return_value=0) as terminate,
            patch.object(cli_runner, "_taskkill", side_effect=lambda pid, timeout: children[0].kill() or True) as kill,
        ):
            result = await gates.run_gate_command(self.command, self.root, timeout_sec=0, live_log=self.log)
        child, = children
        terminate.assert_called_once_with(job._handle, 1)
        kill.assert_called_once_with(child.pid, timeout=0.75)
        self.assertIsNotNone(child.returncode)
        self.assertEqual(result.exit_code, 124)
        self.assertIn("timed out", result.stderr)
        self.assertEqual(gates.read_gate_live_log(self.log)["exit_code"], 124)

    async def test_exited_windows_root_skips_taskkill_and_bounds_pipe_wait(self) -> None:
        from unittest.mock import Mock

        proc = Mock(pid=1234, returncode=0, stdin=None)
        pending = asyncio.get_running_loop().create_future()
        with patch.object(cli_runner, "_taskkill") as kill, self.assertLogs(cli_runner.__name__, level="WARNING"):
            await cli_runner.terminate_and_reap_process(proc, pending, 0.01)
        kill.assert_not_called()
        proc.kill.assert_not_called()
        proc._transport.close.assert_called_once_with()
        self.assertTrue(pending.cancelled())

    def test_kill_process_tree_passes_timeout_and_swallows_taskkill_errors(self) -> None:
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess("taskkill", 0)) as run:
            cli_runner.kill_process_tree(1234)
        self.assertEqual(run.call_args.kwargs.get("timeout"), cli_runner._TASKKILL_TIMEOUT_SEC)

        for err in (
            subprocess.TimeoutExpired("taskkill", cli_runner._TASKKILL_TIMEOUT_SEC),
            FileNotFoundError("taskkill"),
            OSError("access denied"),
        ):
            with self.subTest(err=type(err).__name__), patch.object(subprocess, "run", side_effect=err):
                cli_runner.kill_process_tree(1234)

    async def test_missing_taskkill_keeps_cancellation_and_reaps_direct_child(self) -> None:
        children = self.track_children(direct=True)
        with (
            patch.object(gates, "_WindowsJob", side_effect=OSError("jobs unavailable")),
            patch.object(subprocess, "run", side_effect=FileNotFoundError("taskkill")) as run,
            self.assertLogs(cli_runner.__name__, level="WARNING") as log,
        ):
            gate = asyncio.create_task(gates.run_gate_command(self.command, self.root, live_log=self.log))
            try:
                pid = await self.wait_until_ready(gate)
                with _watch_process(pid) as alive:
                    gate.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await gate
                    self.assertFalse(alive())
                self.assertEqual(run.call_args.args[0], [cli_runner.windows_system_binary("taskkill"), "/T", "/F", "/PID", str(pid)])
                self.assertIsNotNone(children[0].returncode)
                self.assertEqual(gates.read_gate_live_log(self.log)["exit_code"], -1)
            finally:
                (self.root / "release").touch()
                gate.cancel()
                await asyncio.gather(gate, return_exceptions=True)
        self.assertIn("Descendant termination could not be verified", log.output[0])

    async def test_taskkill_timeout_keeps_124_and_reaps_direct_child(self) -> None:
        children = self.track_children(direct=True)
        with (
            patch.object(gates, "_WindowsJob", side_effect=OSError("jobs unavailable")),
            patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("taskkill", 0.75)) as run,
            self.assertLogs(cli_runner.__name__, level="WARNING"),
        ):
            result = await gates.run_gate_command(self.command, self.root, timeout_sec=0, live_log=self.log)
        child, = children
        self.assertEqual(run.call_args.kwargs["timeout"], 0.75)
        self.assertEqual(run.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertIsNotNone(child.returncode)
        self.assertTrue(child.stdout.at_eof())
        self.assertTrue(child.stderr.at_eof())
        self.assertEqual(result.exit_code, 124)
        self.assertEqual(gates.read_gate_live_log(self.log)["exit_code"], 124)

    async def test_taskkill_denied_preserves_original_stream_error(self) -> None:
        children = self.track_children(direct=True)
        with (
            patch.object(gates, "_WindowsJob", side_effect=OSError("jobs unavailable")),
            patch.object(subprocess, "run", return_value=subprocess.CompletedProcess("taskkill", 1)),
            patch.object(gates._LiveLog, "write", side_effect=OSError("fixture log failure")),
            self.assertLogs(cli_runner.__name__, level="WARNING"),
        ):
            with self.assertRaisesRegex(OSError, "fixture log failure"):
                await gates.run_gate_command(self.command, self.root, timeout_sec=10, live_log=self.log)
        child, = children
        self.assertIsNotNone(child.returncode)
        self.assertEqual(gates.read_gate_live_log(self.log)["exit_code"], -1)

    async def test_missing_job_api_starts_unsuspended_once(self) -> None:
        with (
            patch.object(gates, "_WindowsJob", side_effect=AttributeError("NtResumeProcess")),
            patch.object(asyncio, "create_subprocess_shell", wraps=asyncio.create_subprocess_shell) as launch,
        ):
            result = await gates.run_gate_command("echo ok", self.root, timeout_sec=5)
        self.assertEqual(result.stdout.strip(), "ok")
        self.assertTrue(result.passed)
        launch.assert_awaited_once()
        self.assertEqual(launch.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    async def test_resume_failure_reaps_suspended_shell_and_reports_startup_failure(self) -> None:
        job = self.track_job()
        shells = self.track_children()
        with patch.object(job, "_resume", return_value=-1):
            result = await gates.run_gate_command(self.command, self.root, live_log=self.log)
        shell, = shells
        self.assertIsNotNone(shell.returncode)
        self.assertEqual(result.exit_code, 127)
        self.assertIn("NTSTATUS", result.environment_error)
        self.assertEqual(gates.read_gate_live_log(self.log)["exit_code"], 127)
        self.assertFalse((self.root / "ready").exists())

    async def test_cancellation_while_asyncio_connects_pipes_reaps_suspended_shell(self) -> None:
        from asyncio import windows_utils

        job = self.track_job(require_assignment=False)
        popen = windows_utils.Popen
        children = []

        def cancel_at_spawn(*args, **kwargs):
            child = popen(*args, **kwargs)
            children.append(child)
            asyncio.current_task().cancel()
            return child

        with patch.object(windows_utils, "Popen", cancel_at_spawn), patch.object(job, "start") as start:
            gate = asyncio.create_task(gates.run_gate_command(self.command, self.root))
            try:
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(gate, 10)
                child, = children
                self.assertIsNotNone(child.poll())
                start.assert_not_called()
                self.assertFalse((self.root / "ready").exists())
            finally:
                for child in children:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()

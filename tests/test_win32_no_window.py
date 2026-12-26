"""Regression tests ensuring Windows background daemons and subprocesses never flash visible console windows."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from vibebaton import cli_runner, gates, git_ops, mcp_server
from vibebaton.config import ProviderConfig

FAKE_NO_WINDOW = 0x08000000
FAKE_NEW_GROUP = 0x00000200
FAKE_DETACHED = 0x00000008


class Win32NoWindowTests(unittest.TestCase):
    def test_spawn_detached_daemon_uses_create_no_window_not_detached_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            cfg = repo / ".baton" / "baton.toml"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text("", encoding="utf-8")
            fake_proc = MagicMock(pid=43210)
            with (
                patch.dict(os.environ, {"PYTHONPATH": "support-src"}),
                patch.object(mcp_server.sys, "platform", "win32"),
                patch.object(mcp_server.subprocess, "CREATE_NO_WINDOW", FAKE_NO_WINDOW, create=True),
                patch.object(mcp_server.subprocess, "CREATE_NEW_PROCESS_GROUP", FAKE_NEW_GROUP, create=True),
                patch.object(mcp_server.subprocess, "DETACHED_PROCESS", FAKE_DETACHED, create=True),
                patch.object(mcp_server.subprocess, "Popen", return_value=fake_proc) as popen,
            ):
                pid = mcp_server._spawn_detached_daemon(repo, cfg, "run-win32-test")

            self.assertEqual(pid, 43210)
            flags = popen.call_args.kwargs.get("creationflags", 0)
            self.assertTrue(flags & FAKE_NO_WINDOW)
            self.assertTrue(flags & FAKE_NEW_GROUP)
            self.assertFalse(flags & FAKE_DETACHED)
            argv = popen.call_args.args[0]
            self.assertEqual(argv[1:4], ["-P", "-m", "vibebaton"])
            child_path = popen.call_args.kwargs["env"]["PYTHONPATH"].split(os.pathsep)
            self.assertEqual(Path(child_path[0]), Path(mcp_server.__file__).resolve().parents[1])
            self.assertEqual(Path(child_path[1]), (Path.cwd() / "support-src").resolve())

    def _git_spawn_options(self, *, has_console: bool) -> list[dict[str, object]]:
        """Keyword arguments of the spawn call made by each Git runner on Windows."""
        completed = subprocess.CompletedProcess(["git", "status"], 0, stdout="", stderr="")
        raw = subprocess.CompletedProcess(["git", "status"], 0, stdout=b"", stderr=b"")
        spawned = []
        with (
            patch.object(git_ops.sys, "platform", "win32"),
            patch.object(git_ops.subprocess, "CREATE_NO_WINDOW", FAKE_NO_WINDOW, create=True),
            patch.object(git_ops, "_process_has_console", return_value=has_console),
        ):
            with patch.object(git_ops.subprocess, "run", return_value=completed) as run_mock:
                git_ops._run_git(Path("."), ["status"])
                spawned.append(run_mock.call_args.kwargs)
                git_ops.probe_git(Path("."), "status")
                spawned.append(run_mock.call_args.kwargs)
            with patch.object(git_ops.subprocess, "run", return_value=raw) as run_mock:
                git_ops._run_git_bytes(Path("."), ["status"])
                spawned.append(run_mock.call_args.kwargs)
        return spawned

    def test_noninteractive_git_does_not_inherit_the_hosts_input_pipe(self) -> None:
        for options in self._git_spawn_options(has_console=True):
            self.assertEqual(options["stdin"], subprocess.DEVNULL)

    def test_git_asks_for_a_hidden_console_when_the_process_has_none(self) -> None:
        # Without it Windows opens a visible console window for every Git call.
        for options in self._git_spawn_options(has_console=False):
            self.assertEqual(options.get("creationflags"), FAKE_NO_WINDOW)

    def test_git_shares_the_console_the_process_already_has(self) -> None:
        # A hidden console of its own would start one more process (conhost.exe) for every Git call.
        for options in self._git_spawn_options(has_console=True):
            self.assertNotIn("creationflags", options)

    def test_gate_and_cli_runner_pass_create_no_window_on_win32(self) -> None:
        fake_proc = MagicMock()
        fake_proc.returncode = None
        fake_proc.stdin = None
        fake_proc.stdout = AsyncMock()
        fake_proc.stdout.read = AsyncMock(return_value=b"")
        fake_proc.stdout.readline = AsyncMock(return_value=b"")
        fake_proc.stderr = AsyncMock()
        fake_proc.stderr.read = AsyncMock(return_value=b"")
        fake_proc.stderr.readline = AsyncMock(return_value=b"")
        fake_proc.communicate = AsyncMock(return_value=(b"ok\n", b""))
        async def wait_for_exit():
            fake_proc.returncode = 0
            return 0

        fake_proc.wait = wait_for_exit

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            with (
                patch.object(gates.sys, "platform", "win32"),
                patch.object(subprocess, "CREATE_NO_WINDOW", FAKE_NO_WINDOW, create=True),
                patch.object(gates, "_looks_like_posix_shell", return_value=False),
                patch.object(gates, "_WindowsJob") as job,
                patch.object(gates.asyncio, "create_subprocess_shell", AsyncMock(return_value=fake_proc)) as shell_mock,
            ):
                asyncio.run(gates.run_gate_command("python -V", workdir))
            flags = shell_mock.call_args.kwargs.get("creationflags", 0)
            self.assertTrue(flags & FAKE_NO_WINDOW)
            self.assertEqual(flags, FAKE_NO_WINDOW | 0x00000004)  # CREATE_SUSPENDED
            job.return_value.start.assert_called_once_with(fake_proc._transport, allow_unassigned=True)
            job.return_value.release.assert_called_once_with()

            provider = ProviderConfig(
                name="stub",
                command=["python", "-V"],
                prompt_via="arg",
            )
            fake_proc.returncode = None
            with (
                patch.object(cli_runner.sys, "platform", "win32"),
                patch.object(cli_runner, "_WindowsJob") as cli_job,
                patch.object(cli_runner.subprocess, "CREATE_NO_WINDOW", FAKE_NO_WINDOW, create=True),
                patch.object(cli_runner.asyncio, "create_subprocess_exec", AsyncMock(return_value=fake_proc)) as exec_mock,
            ):
                asyncio.run(
                    cli_runner.run_provider_cli(
                        provider,
                        model="test",
                        prompt="hi",
                        workdir=workdir,
                        prompt_file=workdir / "p.md",
                        output_file=workdir / "o.txt",
                    )
                )
            self.assertEqual(exec_mock.call_args.kwargs.get("creationflags"), FAKE_NO_WINDOW | 0x00000004)
            cli_job.return_value.start.assert_called_once_with(fake_proc._transport, allow_unassigned=True)
            cli_job.return_value.release.assert_called_once_with()
            cli_job.return_value.terminate.assert_not_called()


if __name__ == "__main__":
    unittest.main()

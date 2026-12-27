"""Targeted unit tests for Windows CWD executable-hijacking hardening and Git timeouts."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from vibebaton import (
    assistant_cli,
    assistant_takeover,
    assistant_tools_repo,
    assistant_tools_run,
    cli_registry,
    cli_runner,
    credentials,
    gates,
    git_ops,
    model_catalog,
    notifier,
    web_server,
)
from vibebaton.config import ProviderConfig


class ResolveGitAndTimeoutsTests(unittest.TestCase):
    def test_resolve_git_executable_posix_returns_bare_git(self) -> None:
        with patch.object(git_ops.os, "name", "posix"):
            self.assertEqual(git_ops.resolve_git_executable(), "git")

    def test_resolve_git_executable_windows_uses_cwd_free_lookup(self) -> None:
        fake_git = r"C:\Program Files\Git\cmd\git.exe"
        with (
            patch.object(git_ops.os, "name", "nt"),
            patch.object(cli_runner, "_which_without_curdir", return_value=fake_git) as which_mock,
        ):
            self.assertEqual(git_ops.resolve_git_executable(), fake_git)
        which_mock.assert_called_once_with("git")

    def test_resolve_git_executable_windows_raises_when_missing(self) -> None:
        with (
            patch.object(git_ops.os, "name", "nt"),
            patch.object(cli_runner, "_which_without_curdir", return_value=None),
        ):
            with self.assertRaisesRegex(FileNotFoundError, "git executable not found on PATH"):
                git_ops.resolve_git_executable()

    def test_run_git_and_bytes_pass_timeout_and_wrap_timeout_expired(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            with (
                patch.object(git_ops, "resolve_git_executable", return_value="/abs/git"),
                patch.object(
                    git_ops.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired(cmd=["/abs/git", "status"], timeout=300.0),
                ) as run_mock,
            ):
                with self.assertRaisesRegex(git_ops.GitError, "timed out"):
                    git_ops._run_git(repo, ["status"])
                self.assertEqual(run_mock.call_args.args[0], ["/abs/git", "status"])
                self.assertEqual(run_mock.call_args.kwargs["timeout"], 300.0)

            with (
                patch.object(git_ops, "resolve_git_executable", return_value="/abs/git"),
                patch.object(
                    git_ops.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired(cmd=["/abs/git", "ls-files"], timeout=300.0),
                ) as run_mock,
            ):
                with self.assertRaisesRegex(git_ops.GitError, "timed out"):
                    git_ops._run_git_bytes(repo, ["ls-files"])
                self.assertEqual(run_mock.call_args.args[0], ["/abs/git", "ls-files"])
                self.assertEqual(run_mock.call_args.kwargs["timeout"], 300.0)

    def test_check_ref_format_uses_resolved_git_and_timeout(self) -> None:
        git_ops._check_ref_format.cache_clear()
        try:
            with (
                patch.object(git_ops, "resolve_git_executable", return_value="/abs/git"),
                patch.object(
                    git_ops.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired(cmd=["/abs/git", "check-ref-format"], timeout=30.0),
                ) as run_mock,
            ):
                with self.assertRaisesRegex(git_ops.GitError, "timed out"):
                    git_ops._check_ref_format("refs/heads/timeout-test-branch")
                self.assertEqual(
                    run_mock.call_args.args[0],
                    ["/abs/git", "check-ref-format", "refs/heads/timeout-test-branch"],
                )
                self.assertEqual(run_mock.call_args.kwargs["timeout"], git_ops.GIT_TIMEOUT_SEC)
        finally:
            git_ops._check_ref_format.cache_clear()

    def test_assistant_git_helpers_use_resolved_git_executable(self) -> None:
        completed = subprocess.CompletedProcess([], 0, "main\n", "")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (
                patch.object(assistant_takeover, "resolve_git_executable", return_value="/abs/git"),
                patch.object(assistant_takeover.subprocess, "run", return_value=completed) as run_mock,
            ):
                self.assertEqual(assistant_takeover._git(root, "status"), "main\n")
                self.assertEqual(run_mock.call_args.args[0][0], "/abs/git")

            with (
                patch.object(assistant_tools_repo, "resolve_git_executable", return_value="/abs/git"),
                patch.object(assistant_tools_repo.subprocess, "run", return_value=completed) as run_mock,
            ):
                assistant_tools_repo._run_git(root, "status")
                self.assertEqual(run_mock.call_args.args[0][0], "/abs/git")

            with (
                patch.object(assistant_tools_run, "resolve_git_executable", return_value="/abs/git"),
                patch.object(assistant_tools_run.subprocess, "run", return_value=completed) as run_mock,
            ):
                assistant_tools_run._run_git(root, "status")
                self.assertEqual(run_mock.call_args.args[0][0], "/abs/git")


class CwdSafeWhichTests(unittest.TestCase):
    def test_model_catalog_probes_route_default_which_through_cwd_free_lookup_on_windows(self) -> None:
        missing_cache = Path(__file__).with_name("no-such-codex-cache.json")
        with (
            patch.object(model_catalog.os, "name", "nt"),
            patch.object(cli_runner, "_which_without_curdir", return_value=None) as which_mock,
            patch.object(cli_runner, "resolve_cli_binary", return_value=None),
        ):
            self.assertEqual(model_catalog.probe_cli_models(codex_cache_path=missing_cache), {})
            self.assertEqual(model_catalog.probe_cli_declared_efforts(), {})
        looked_up = [call.args[0] for call in which_mock.call_args_list]
        self.assertEqual(looked_up, ["agy", "gemini", "claude"])

    def test_model_catalog_probes_preserve_custom_which_on_windows(self) -> None:
        missing_cache = Path(__file__).with_name("no-such-codex-cache.json")
        calls: list[str] = []

        def custom_which(name: str) -> str | None:
            calls.append(name)
            return None

        with (
            patch.object(model_catalog.os, "name", "nt"),
            patch.object(cli_runner, "_which_without_curdir", side_effect=AssertionError("must not bypass fake")),
        ):
            self.assertEqual(model_catalog.probe_cli_models(which=custom_which, codex_cache_path=missing_cache), {})
            self.assertEqual(model_catalog.probe_cli_declared_efforts(which=custom_which), {})
        self.assertEqual(calls, ["agy", "gemini", "claude"])

    def test_gates_find_windows_posix_bash_uses_cwd_free_which(self) -> None:
        with (
            patch.object(gates, "_which_without_curdir", return_value=None) as which_mock,
            patch.dict(os.environ, {"ProgramFiles": "", "ProgramFiles(x86)": "", "LOCALAPPDATA": ""}, clear=False),
            patch.object(shutil, "which", side_effect=AssertionError("must not call shutil.which")),
        ):
            self.assertIsNone(gates._find_windows_posix_bash())
        self.assertEqual([call.args[0] for call in which_mock.call_args_list], ["git", "bash"])


class BareNameFallbackEliminationTests(unittest.TestCase):
    def test_cli_runner_does_not_spawn_unresolved_bare_name_on_windows(self) -> None:
        provider = ProviderConfig(name="codex_sub", type="cli", command=["missing_cli_tool", "--flag"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (
                patch.object(cli_runner.os, "name", "nt"),
                patch.object(cli_runner, "resolve_cli_binary", return_value=None),
                patch.object(cli_runner, "_start_cli_process", side_effect=AssertionError("must not spawn")) as spawn,
            ):
                result = asyncio.run(
                    cli_runner.run_provider_cli(
                        provider=provider,
                        model="gpt-5",
                        prompt="hello",
                        workdir=root,
                        prompt_file=root / "prompt.txt",
                        output_file=root / "out.txt",
                    )
                )
        spawn.assert_not_called()
        self.assertEqual(result.status, "error")
        self.assertEqual(result.exit_code, 127)
        self.assertEqual(result.failure_kind, "startup_error")
        self.assertIn("missing_cli_tool", result.stderr)

    def test_credentials_check_cli_does_not_spawn_unresolved_bare_name_on_windows(self) -> None:
        provider = ProviderConfig(name="local_cli", type="cli", command=["missing_cli_tool"])
        with (
            patch.object(credentials.os, "name", "nt"),
            patch.object(credentials, "resolve_cli_binary", return_value=None),
            patch.object(credentials.subprocess, "run", side_effect=AssertionError("must not spawn")) as run_mock,
        ):
            ok, detail = credentials._check_cli(provider, 1.0)
        run_mock.assert_not_called()
        self.assertFalse(ok)
        self.assertEqual(detail, "Provider CLI was not found.")

    def test_cli_registry_install_does_not_spawn_unresolved_bare_name_on_windows(self) -> None:
        with (
            patch.object(cli_registry.os, "name", "nt"),
            patch.object(cli_registry, "resolve_cli_binary", return_value=None),
            patch.object(cli_registry.subprocess, "run", side_effect=AssertionError("must not spawn")) as run_mock,
        ):
            result = cli_registry._run_install_recipe("demo", ["npm", "install", "-g", "demo"], 30.0)
        run_mock.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["returncode"], -1)
        self.assertIn("not found on PATH", result["output"])


class WindowsSystemBinaryResolutionTests(unittest.TestCase):
    def test_windows_system_binary_resolves_via_systemroot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sysroot = Path(td)
            taskkill = sysroot / "System32" / "taskkill.exe"
            powershell = sysroot / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            explorer = sysroot / "explorer.exe"
            for exe in (taskkill, powershell, explorer):
                exe.parent.mkdir(parents=True, exist_ok=True)
                exe.write_bytes(b"")

            with (
                patch.object(cli_runner.os, "name", "nt"),
                patch.dict(os.environ, {"SystemRoot": str(sysroot)}, clear=False),
            ):
                self.assertEqual(cli_runner.windows_system_binary("taskkill"), str(taskkill))
                self.assertEqual(cli_runner.windows_system_binary("powershell"), str(powershell))
                self.assertEqual(cli_runner.windows_system_binary("powershell.exe"), str(powershell))
                self.assertEqual(cli_runner.windows_system_binary("explorer"), str(explorer))

    def test_windows_system_binary_falls_back_when_file_absent_or_posix(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with (
                patch.object(cli_runner.os, "name", "nt"),
                patch.dict(os.environ, {"SystemRoot": td}, clear=False),
            ):
                self.assertEqual(cli_runner.windows_system_binary("taskkill"), "taskkill")
                self.assertEqual(cli_runner.windows_system_binary("powershell.exe"), "powershell.exe")
                self.assertEqual(cli_runner.windows_system_binary("explorer"), "explorer")

        with patch.object(cli_runner.os, "name", "posix"):
            self.assertEqual(cli_runner.windows_system_binary("taskkill"), "taskkill")

    def test_callers_use_resolved_system_binaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sysroot = Path(td)
            taskkill = sysroot / "System32" / "taskkill.exe"
            powershell = sysroot / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            explorer = sysroot / "explorer.exe"
            for exe in (taskkill, powershell, explorer):
                exe.parent.mkdir(parents=True, exist_ok=True)
                exe.write_bytes(b"")

            with (
                patch.object(cli_runner.os, "name", "nt"),
                patch.dict(os.environ, {"SystemRoot": str(sysroot)}, clear=False),
            ):
                # cli_runner._taskkill
                with patch.object(
                    cli_runner.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
                ) as run_mock:
                    cli_runner._taskkill(1234, timeout=1.0)
                    self.assertEqual(run_mock.call_args.args[0][0], str(taskkill))

                # assistant_cli._stop_process (job branch)
                fake_child = MagicMock()
                fake_child.get_returncode.return_value = None
                fake_child.get_pid.return_value = 5678
                fake_job = MagicMock()
                with (
                    patch.object(assistant_cli.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run_mock,
                    patch.object(assistant_cli.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
                ):
                    assistant_cli._stop_process(fake_child, fake_job)
                    self.assertEqual(run_mock.call_args.args[0][0], str(taskkill))

                # notifier._start_windows_toast
                with patch.object(notifier.subprocess, "Popen") as popen_mock:
                    self.assertTrue(notifier._start_windows_toast("Title", "Body"))
                    self.assertEqual(popen_mock.call_args.args[0][0], str(powershell))

                # web_server._open_local_path
                target = sysroot / "demo.bat"
                target.write_text("echo hi", encoding="utf-8")
                with (
                    patch.object(web_server.sys, "platform", "win32"),
                    patch.object(web_server.subprocess, "Popen") as popen_mock,
                ):
                    web_server._open_local_path(target, reveal=True)
                    self.assertEqual(popen_mock.call_args.args[0], [str(explorer), f"/select,{target}"])


if __name__ == "__main__":
    unittest.main()

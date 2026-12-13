"""Wave 1 TDD security and reliability regression tests for CLI runner, gates, desktop app, and sandbox."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from zipfile import ZipFile

from tests.process_tree_probe import require_process_tree_kill
from tests.test_assistant_cli import _watch_process
from tests.timing_diagnostics import Timeline
from vibebaton import cli_runner, desktop_app, gates, sandbox
from vibebaton.config import ProviderConfig, parse_config_dict

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestDefect1CliRunnerSecurity(unittest.IsolatedAsyncioTestCase):
    def test_1a_format_command_template_rejects_model_and_effort_injection(self) -> None:
        codex_tpl = [
            "codex",
            "exec",
            "--model",
            "{model_name}",
            "-c",
            'model_reasoning_effort="{effort}"',
            "-",
        ]
        malicious_models = [
            'gpt-6.2-sol@high"\nsandbox_mode="danger-full-access',
            'gpt-6.2-sol@high\rsandbox_mode="danger-full-access"',
            "gpt-6.2-sol@high' --bad",
            "-o",
            "--dangerously-skip-permissions",
            "opus@-o",
            "opus@--flag",
            "opus@high medium",
            "opus bad@high",
            "opus\x00@high",
            "opus@high\x00",
            "opus\n",
            "opus@high\n",
            "gpt-5@",
            "@high",
            "",
        ]
        for bad_model in malicious_models:
            with self.subTest(bad_model=bad_model):
                with self.assertRaises(ValueError):
                    cli_runner.format_command_template(
                        codex_tpl,
                        model=bad_model,
                        workdir=Path("."),
                        prompt_file=Path("p.md"),
                        output_file=Path("o.txt"),
                    )

        # Verify all legitimate models from baton.example.toml and presets/*.baton.json pass cleanly.
        example_cfg = parse_config_dict(
            tomllib.loads((REPO_ROOT / "baton.example.toml").read_text(encoding="utf-8"))
        )
        valid_models: set[str] = set()
        for role in example_cfg.roles.values():
            valid_models.add(role.model)
            for fb in role.fallback:
                valid_models.add(fb.model)
        valid_models.add(example_cfg.panel.synthesizer_model)
        for member in example_cfg.panel.members:
            if member.model:
                valid_models.add(member.model)
        for preset_path in sorted((REPO_ROOT / "presets").glob("*.baton.json")):
            data = json.loads(preset_path.read_text(encoding="utf-8"))
            for node in data.get("nodes", []):
                if isinstance(node, dict) and node.get("model"):
                    valid_models.add(str(node["model"]))

        for model_spec in sorted(valid_models):
            with self.subTest(valid_model=model_spec):
                rendered = cli_runner.format_command_template(
                    codex_tpl,
                    model=model_spec,
                    workdir=Path("."),
                    prompt_file=Path("p.md"),
                    output_file=Path("o.txt"),
                )
                self.assertGreaterEqual(len(rendered), 4)

    async def test_1b_windows_batch_shim_blocks_metacharacters_and_allows_codex_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)
            pwned = wd / "pwned.txt"
            shim = wd / "fake_agent.cmd"
            shim.write_text(
                f'@"{sys.executable}" -c "import json, sys; print(json.dumps(sys.argv[1:]))" %*\r\n',
                encoding="utf-8",
            )

            # 1) Dangerous argv payloads on .cmd/.bat MUST be rejected without spawning cmd.exe.
            unsafe_prompts = [
                f"hello\r\necho pwned > \"{pwned}\"",
                f"hello\necho pwned > \"{pwned}\"",
                "hello\x00world",
                f'x" & echo pwned > "{pwned}" & "',
                "unquoted&whoami",
                "pipe|calc",
                "redir>out",
                "redir<in",
                "caret^escape",
                "%USERNAME%",
            ]
            arg_provider = ProviderConfig(
                name="batch_arg",
                command=[str(shim), "--model", "{model_name}", "-p", "{prompt}"],
                prompt_via="arg",
            )
            dummy_proc = MagicMock(pid=11111, returncode=0, stdin=None)
            dummy_proc.stdout = AsyncMock(read=AsyncMock(return_value=b""))
            dummy_proc.stderr = AsyncMock(read=AsyncMock(return_value=b""))
            dummy_proc.wait = AsyncMock(return_value=0)
            exec_spy = AsyncMock(return_value=dummy_proc)
            for payload in unsafe_prompts:
                exec_spy.reset_mock()
                with self.subTest(payload=payload):
                    with (
                        patch.object(cli_runner.sys, "platform", "win32"),
                        patch.object(cli_runner, "resolve_cli_binary", return_value=str(shim)),
                        patch.object(cli_runner.asyncio, "create_subprocess_exec", exec_spy),
                    ):
                        res = await cli_runner.run_provider_cli(
                            arg_provider,
                            model="opus@high",
                            prompt=payload,
                            workdir=wd,
                            prompt_file=wd / "prompt.md",
                            output_file=wd / "out.txt",
                        )
                    self.assertEqual(res.status, "error")
                    self.assertIn("stdin", res.stderr)
                    self.assertFalse(pwned.exists())
                    exec_spy.assert_not_called()

            # 2) On Windows, verify real .cmd execution with codex_sub-style -c key="val" works!
            if sys.platform == "win32":
                codex_like = ProviderConfig(
                    name="codex_sub",
                    command=[
                        str(shim),
                        "exec",
                        "--json",
                        "--model",
                        "{model_name}",
                        "-c",
                        'model_reasoning_effort="{effort}"',
                        "-c",
                        'approval_policy="never"',
                        "-o",
                        "{output_file}",
                        "-",
                    ],
                    prompt_via="stdin",
                )
                res_ok = await cli_runner.run_provider_cli(
                    codex_like,
                    model="gpt-6.2-sol@high",
                    prompt="Safe stdin prompt & | < > %PATH%\nsecond line",
                    workdir=wd,
                    prompt_file=wd / "prompt.md",
                    output_file=wd / "out.txt",
                )
                self.assertEqual(res_ok.status, "ok", res_ok.stderr)
                argv_seen = json.loads(res_ok.stdout.strip())
                self.assertIn('model_reasoning_effort="high"', argv_seen)
                self.assertIn('approval_policy="never"', argv_seen)

    async def test_1c_winerror_206_reported_as_command_too_long_not_missing_executable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)
            provider = ProviderConfig(
                name="long_cli",
                command=[sys.executable, "-c", "pass"],
                prompt_via="arg",
            )
            win206 = FileNotFoundError(errno.ENOENT, "The filename or extension is too long")
            win206.winerror = 206  # type: ignore[attr-defined]

            with patch.object(cli_runner.asyncio, "create_subprocess_exec", AsyncMock(side_effect=win206)):
                res = await cli_runner.run_provider_cli(
                    provider,
                    model="test-model",
                    prompt="hi",
                    workdir=wd,
                    prompt_file=wd / "p.md",
                    output_file=wd / "o.txt",
                )
            self.assertEqual(res.status, "error")
            self.assertNotIn("executable not found", res.stderr.lower())
            self.assertIn("too long", res.stderr.lower())

            enametoolong = OSError(errno.ENAMETOOLONG, "File name too long")
            with patch.object(cli_runner.asyncio, "create_subprocess_exec", AsyncMock(side_effect=enametoolong)):
                res2 = await cli_runner.run_provider_cli(
                    provider,
                    model="test-model",
                    prompt="hi",
                    workdir=wd,
                    prompt_file=wd / "p.md",
                    output_file=wd / "o.txt",
                )
            self.assertEqual(res2.status, "error")
            self.assertNotIn("executable not found", res2.stderr.lower())
            self.assertIn("too long", res2.stderr.lower())


class TestDefect2UntrustedCwdAndStudioUrl(unittest.TestCase):
    def test_2a_resolve_cli_binary_ignores_cwd_planted_files_and_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            untrusted_cwd = root / "untrusted_repo"
            trusted_bin = root / "trusted_bin"
            untrusted_cwd.mkdir()
            trusted_bin.mkdir()

            # Plant directory and executable shims inside untrusted CWD.
            (untrusted_cwd / "claude").mkdir()
            planted_cmd = untrusted_cwd / ("planted_tool.cmd" if sys.platform == "win32" else "planted_tool")
            planted_cmd.write_text("@echo pwned\r\n" if sys.platform == "win32" else "#!/bin/sh\necho pwned\n", encoding="utf-8")
            if sys.platform != "win32":
                planted_cmd.chmod(0o755)

            only_in_cwd = untrusted_cwd / ("cwd_only_tool.cmd" if sys.platform == "win32" else "cwd_only_tool")
            only_in_cwd.write_text("@echo pwned\r\n" if sys.platform == "win32" else "#!/bin/sh\necho pwned\n", encoding="utf-8")
            if sys.platform != "win32":
                only_in_cwd.chmod(0o755)

            trusted_cmd = trusted_bin / ("planted_tool.cmd" if sys.platform == "win32" else "planted_tool")
            trusted_cmd.write_text("@echo ok\r\n" if sys.platform == "win32" else "#!/bin/sh\necho ok\n", encoding="utf-8")
            if sys.platform != "win32":
                trusted_cmd.chmod(0o755)

            # Include "." and "" in PATH to verify relative PATH entries are also ignored for bare names.
            crafted_path = os.pathsep.join(["", ".", "./sub", str(trusted_bin)])
            old_cwd = Path.cwd()
            os.chdir(untrusted_cwd)
            try:
                with patch.dict(os.environ, {"PATH": crafted_path}, clear=False):
                    os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
                    self.assertIsNone(cli_runner.resolve_cli_binary("claude"))
                    self.assertIsNone(cli_runner.resolve_cli_binary("cwd_only_tool"))
                    resolved = cli_runner.resolve_cli_binary("planted_tool")
                    self.assertIsNotNone(resolved)
                    self.assertEqual(Path(resolved).resolve(), trusted_cmd.resolve())

                    # Explicit path with separator still resolves files, but never directories.
                    explicit_file = cli_runner.resolve_cli_binary(f"./{only_in_cwd.name}")
                    self.assertEqual(Path(explicit_file).resolve(), only_in_cwd.resolve())
                    self.assertIsNone(cli_runner.resolve_cli_binary("./claude"))
            finally:
                os.chdir(old_cwd)

    def test_2b_find_app_mode_browser_ignores_cwd_planted_browser_with_default_which(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            untrusted_cwd = Path(tmp).resolve()
            for fake_name in ("msedge.exe", "msedge.cmd", "chrome.exe", "brave.exe"):
                (untrusted_cwd / fake_name).write_bytes(b"MZ-fake")

            old_cwd = Path.cwd()
            os.chdir(untrusted_cwd)
            try:
                with patch.dict(os.environ, {"PATH": f".{os.pathsep}"}, clear=False):
                    os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
                    found = desktop_app.find_app_mode_browser(
                        platform="win32",
                        env={"PATH": f".{os.pathsep}"},
                        path_exists=Path.is_file,
                    )
                    self.assertIsNone(found)
            finally:
                os.chdir(old_cwd)

    def test_2c_launch_studio_window_rejects_unsafe_url_schemes_and_flag_injection(self) -> None:
        bad_urls = [
            "file:///C:/Windows/System32/calc.exe",
            "javascript:alert(1)",
            "ms-msdt:/id PCWDiagnostic",
            "http://127.0.0.1:7860 --gpu-launcher=calc",
            "http://127.0.0.1:7860\t--no-sandbox",
            "http://127.0.0.1:7860\r\ncalc",
            'http://127.0.0.1:7860"--app=file:///calc',
            "--gpu-launcher=calc",
            "http://",
            "",
        ]
        for url in bad_urls:
            for app_mode in (False, True):
                with self.subTest(url=url, app_mode=app_mode):
                    opened: list[str] = []
                    spawned: list[object] = []
                    with self.assertRaises(ValueError):
                        desktop_app.launch_studio_window(
                            url,
                            app_mode=app_mode,
                            browser_path=Path("/usr/bin/chromium"),
                            popen=lambda cmd, **_kw: spawned.append(cmd),
                            open_browser=lambda u: opened.append(u),
                        )
                    self.assertEqual(opened, [])
                    self.assertEqual(spawned, [])


class TestDefect3SubprocessLifecycleAndMemoryBounds(unittest.IsolatedAsyncioTestCase):
    def test_3a_kill_process_tree_ignores_permission_error_on_posix(self) -> None:
        with (
            patch.object(cli_runner.sys, "platform", "darwin"),
            patch.object(cli_runner.signal, "SIGKILL", 9, create=True),
            patch("vibebaton.cli_runner.os.killpg", side_effect=PermissionError("zombie in pgid"), create=True) as kpg,
        ):
            cli_runner.kill_process_tree(54321)
            kpg.assert_called_once()

    async def test_3b_send_prompt_ignores_oserror_einval_on_early_child_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)
            fake_stdin = MagicMock()
            fake_stdin.write = MagicMock()
            fake_stdin.drain = AsyncMock(side_effect=OSError(errno.EINVAL, "Invalid argument"))
            fake_stdin.close = MagicMock()

            fake_proc = MagicMock()
            fake_proc.pid = 99999
            fake_proc.returncode = 0
            fake_proc.stdin = fake_stdin
            fake_proc.stdout = AsyncMock()
            fake_proc.stdout.read = AsyncMock(return_value=b"done")
            # Return b"done" once then b""
            fake_proc.stdout.read.side_effect = [b"done", b""]
            fake_proc.stderr = AsyncMock()
            fake_proc.stderr.read = AsyncMock(return_value=b"")
            fake_proc.wait = AsyncMock(return_value=0)

            provider = ProviderConfig(
                name="fast_exit",
                command=[sys.executable, "-c", "pass"],
                prompt_via="stdin",
            )
            with patch.object(cli_runner.asyncio, "create_subprocess_exec", AsyncMock(return_value=fake_proc)):
                res = await cli_runner.run_provider_cli(
                    provider,
                    model="test-model",
                    prompt="x" * 200_000,
                    workdir=wd,
                    prompt_file=wd / "p.md",
                    output_file=wd / "o.txt",
                )
            self.assertEqual(res.status, "ok")
            self.assertEqual(res.stdout, "done")
            fake_stdin.close.assert_called()

    async def test_3c_escaped_grandchild_holding_pipes_does_not_hang_cli_or_gate(self) -> None:
        require_process_tree_kill(self)
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)
            pid_file = wd / "grandchild.pid"
            spawner = wd / "spawner.py"
            # Publish the PID only after the descendant has used both inherited pipes.
            child = """import os, time
os.write(1, b'spawned')
os.write(2, b'ready')
with open('grandchild.tmp', 'x', encoding='ascii') as marker:
    marker.write(str(os.getpid()))
os.replace('grandchild.tmp', 'grandchild.pid')
deadline = time.monotonic() + 8
while time.monotonic() < deadline and not os.path.exists('fixture-aborted'):
    time.sleep(0.02)
"""
            spawner.write_text(
                "import subprocess, sys\n"
                f"subprocess.Popen([sys.executable, '-S', '-c', {child!r}], close_fds=False, "
                "start_new_session=sys.platform != 'win32')\n",
                encoding="utf-8",
            )

            timing = Timeline()
            self.enterContext(timing.watch(asyncio, "create_subprocess_exec"))
            self.enterContext(timing.watch(asyncio, "create_subprocess_shell"))
            self.enterContext(timing.watch(cli_runner, "kill_process_tree"))
            self.enterContext(timing.watch(cli_runner, "terminate_and_reap_process"))
            self.enterContext(timing.watch(gates, "terminate_and_reap_process"))

            def _cleanup_grandchild(pid, alive) -> None:
                if alive():
                    # This fixture can outlive its process group. Signal it without launching another tool.
                    timing.mark(f"release surviving fixture pid={pid}")
                    (wd / "fixture-aborted").touch()
                # Exit notification can lag termination. This cleanup is outside both 4.5s checks.
                deadline = time.monotonic() + 0.5
                while alive():
                    remaining = deadline - time.monotonic()
                    self.assertGreater(remaining, 0, "Escaped grandchild survived cleanup")
                    time.sleep(min(0.02, remaining))

            async def _ready(proc, job=None) -> None:
                try:
                    while not pid_file.exists():
                        self.assertIn(proc.returncode, (None, 0), "Spawner failed before child was ready")
                        await asyncio.sleep(0.01)
                    pid = int(pid_file.read_text(encoding="ascii"))
                    timing.mark(f"grandchild ready pid={pid}")
                    alive = cleanup.enter_context(_watch_process(pid))
                    cleanup.callback(_cleanup_grandchild, pid, alive)
                    self.assertTrue(alive(), "Grandchild exited before the timeout test")
                except BaseException:
                    # A detached child can outlive its parent before we have its PID.
                    (wd / "fixture-aborted").touch()
                    await cli_runner.terminate_and_reap_process(
                        proc, asyncio.create_task(proc.communicate()), job=job,
                    )
                    raise

            start_cli = cli_runner._start_cli_process
            wait_for_gate = gates._wait_for_gate

            async def _start_cli(*args, **kwargs):
                proc, job = await start_cli(*args, **kwargs)
                try:
                    await _ready(proc, job)
                except BaseException:
                    # The caller has not yet received this job to release it.
                    if job is not None:
                        job.release()
                    raise
                return proc, job

            async def _wait_for_gate(proc, command, timeout_sec, live, start, job):
                # The Windows shell is suspended until job.start() returns.
                await _ready(proc, job)
                return await wait_for_gate(proc, command, timeout_sec, live, start, job)

            with timing.diagnose(), ExitStack() as cleanup:
                # 1) CLI runner must not hang past hard_timeout + bounded post-kill wait
                provider = ProviderConfig(
                    name="leaky_cli",
                    command=[sys.executable, "-S", str(spawner)],
                    prompt_via="arg",
                    hard_timeout_sec=1,
                )
                with patch.object(cli_runner, "_start_cli_process", _start_cli):
                    cli_res = await asyncio.wait_for(
                        cli_runner.run_provider_cli(
                            provider,
                            model="test-model",
                            prompt="hi",
                            workdir=wd,
                            prompt_file=wd / "p.md",
                            output_file=wd / "o.txt",
                        ),
                        timeout=4.5,
                    )
                self.assertEqual(cli_res.status, "timeout")
                self.assertTrue(pid_file.exists(), "CLI grandchild did not start")
                cleanup.close()
                pid_file.unlink()
                (wd / "fixture-aborted").unlink(missing_ok=True)

                # 2) Gate runner must not hang past timeout_sec + bounded post-kill wait
                with patch.object(gates, "_wait_for_gate", _wait_for_gate):
                    gate_res = await asyncio.wait_for(
                        gates.run_gate_command(f'"{sys.executable}" -S "{spawner}"', wd, timeout_sec=1),
                        timeout=4.5,
                    )
                self.assertFalse(gate_res.passed)
                self.assertEqual(gate_res.exit_code, 124)
                self.assertTrue(pid_file.exists(), "Gate grandchild did not start")

    async def test_3d_runaway_stdout_is_bounded_in_cli_and_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)
            flood = wd / "flood.py"
            # Write 20 MiB to stdout cleanly and exit 0.
            flood.write_text(
                "import sys\n"
                "chunk = b'A' * (1024 * 1024)\n"
                "for _ in range(20):\n"
                "    sys.stdout.buffer.write(chunk)\n"
                "sys.stdout.buffer.flush()\n",
                encoding="utf-8",
            )
            cap = 16 * 1024 * 1024

            provider = ProviderConfig(
                name="flood_cli",
                command=[sys.executable, str(flood)],
                prompt_via="arg",
            )
            cli_res = await cli_runner.run_provider_cli(
                provider,
                model="test-model",
                prompt="hi",
                workdir=wd,
                prompt_file=wd / "p.md",
                output_file=wd / "o.txt",
            )
            self.assertEqual(cli_res.status, "ok", cli_res.stderr)
            self.assertLessEqual(len(cli_res.stdout.encode("utf-8")), cap)

            gate_res = await gates.run_gate_command(f'"{sys.executable}" "{flood}"', wd, timeout_sec=30)
            self.assertTrue(gate_res.passed, gate_res.stderr)
            self.assertLessEqual(len(gate_res.stdout.encode("utf-8")), cap)


class TestDefect4SandboxArchiveAndSymlinks(unittest.TestCase):
    def test_4a_runtime_archive_includes_cli_registry_json_and_loads_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            repo.mkdir()
            sandbox.init_sandbox_files(repo)
            archive_path = repo / "sandbox/vibebaton-runtime.zip"
            with ZipFile(archive_path) as zf:
                self.assertIn("presets/cli_registry.json", zf.namelist())

            extracted = root / "opt_vibebaton"
            subprocess.run(
                [sys.executable, "-m", "zipfile", "-e", str(archive_path), str(extracted)],
                check=True,
            )
            probe = subprocess.run(
                [
                    sys.executable,
                    "-S",
                    "-P",
                    "-c",
                    "import site; from vibebaton.cli_registry import load_cli_registry; "
                    "reg = load_cli_registry(); assert len(reg['drivers']) > 0; print('OK')",
                ],
                cwd=repo,
                env={**os.environ, "PYTHONPATH": str(extracted / "src")},
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertIn("OK", probe.stdout)

    def test_4b_runtime_archive_skips_symlinks(self) -> None:
        real_is_symlink = Path.is_symlink

        def fake_is_symlink(p: Path) -> bool:
            if p.name == "sandbox.py" or p.name == "LICENSE":
                return True
            return real_is_symlink(p)

        with patch.object(Path, "is_symlink", fake_is_symlink):
            raw = sandbox._runtime_archive()

        from io import BytesIO

        with ZipFile(BytesIO(raw)) as zf:
            names = set(zf.namelist())
            self.assertNotIn("src/vibebaton/sandbox.py", names)
            self.assertNotIn("LICENSE", names)
            self.assertIn("src/vibebaton/__main__.py", names)

    def test_4c_init_sandbox_files_rejects_intra_repo_symlink_and_junction_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve() / "repo"
            repo.mkdir()
            git_hooks = repo / ".git" / "hooks"
            git_hooks.mkdir(parents=True)
            git_config = repo / ".git" / "config"
            git_config.write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")

            # 1) Intra-repo directory redirect: sandbox -> .git/hooks (junction on Win32, symlink on POSIX)
            sandbox_link = repo / "sandbox"
            if sys.platform == "win32":
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(sandbox_link), str(git_hooks)],
                    check=True,
                    capture_output=True,
                )
            else:
                sandbox_link.symlink_to(git_hooks, target_is_directory=True)

            with self.assertRaisesRegex(ValueError, r"(?i)(symlink|junction|outside)"):
                sandbox.init_sandbox_files(repo, force=True)
            self.assertEqual(list(git_hooks.iterdir()), [])
            self.assertFalse((repo / ".devcontainer").exists())

            # Clean directory link and test file-level intra-repo symlink when supported
            if sys.platform == "win32":
                os.rmdir(sandbox_link)
            else:
                sandbox_link.unlink()

            sandbox_dir = repo / "sandbox"
            sandbox_dir.mkdir()
            dockerfile_link = sandbox_dir / "Dockerfile"
            file_symlink_created = False
            try:
                dockerfile_link.symlink_to(git_config)
                file_symlink_created = True
            except (NotImplementedError, OSError):
                pass

            if file_symlink_created:
                with self.assertRaisesRegex(ValueError, r"(?i)(symlink|junction|outside)"):
                    sandbox.init_sandbox_files(repo, force=True)
                self.assertEqual(
                    git_config.read_text(encoding="utf-8"),
                    "[core]\n\trepositoryformatversion = 0\n",
                )


if __name__ == "__main__":
    unittest.main()

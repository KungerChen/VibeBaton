"""Integration coverage for shell commands loaded from milestone plans."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from tests.process_tree_probe import require_process_tree_kill
from tests.test_assistant_cli import _watch_process
from tests.timing_diagnostics import Timeline
from vibebaton import cli_runner, gates
from vibebaton.gates import (
    _decode_process_output,
    _find_windows_posix_bash,
    _looks_like_posix_shell,
    _normalize_windows_cmd_executables,
    run_gate_command,
)


_REPO = Path(__file__).resolve().parents[1]


class GateCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_gate_stops_its_worker(self) -> None:
        require_process_tree_kill(self)
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "worker.py").write_text(
                """import os
import time
from pathlib import Path

def publish(name, value):
    tmp = Path(name + ".tmp")
    tmp.write_text(value, encoding="ascii")
    tmp.replace(name)

publish("started", f"{os.getpid()} {time.monotonic_ns()}")
deadline = time.monotonic() + 10
while not Path("release").exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("parent did not release worker")
    time.sleep(0.005)
time.sleep(1)
publish("finished", str(time.monotonic_ns()))
""",
                encoding="utf-8",
            )
            timing = Timeline()
            with (timing.diagnose(), timing.watch(cli_runner, "kill_process_tree"),
                  timing.watch(gates, "terminate_and_reap_process")):
                gate = asyncio.create_task(run_gate_command(f'"{sys.executable}" worker.py', workdir))
                cancel_deadline = None
                try:
                    started = workdir / "started"
                    async with asyncio.timeout(10):
                        while not started.exists():
                            if gate.done():
                                self.fail(str(gate.result()))
                            await asyncio.sleep(0.02)
                    pid, ready_ns = map(int, started.read_text(encoding="ascii").split())
                    timing.mark(f"worker pid={pid} ready_ns={ready_ns}")
                    with _watch_process(pid) as alive:
                        self.assertTrue(alive())
                        cancel_ns = time.monotonic_ns()
                        cancel_deadline = cancel_ns / 1e9 + 4.5
                        self.assertTrue(gate.cancel())
                        timing.mark(f"cancel_requested_ns={cancel_ns}")
                        # Start the original one-second write window only once cancellation is queued.
                        (workdir / "release").touch()
                        # A blocked event loop may resume after the timer, so check elapsed time too.
                        await asyncio.wait({gate}, timeout=max(0, cancel_deadline - time.monotonic()))
                        returned_ns = time.monotonic_ns()
                        timing.mark(f"cancel_wait_end_ns={returned_ns} done={gate.done()} alive={alive()}")
                        self.assertTrue(gate.done(), "Gate cancellation did not finish within 4.5s")
                        with self.assertRaises(asyncio.CancelledError):
                            gate.result()
                        self.assertLessEqual((returned_ns - cancel_ns) / 1e9, 4.5, "Gate cancellation exceeded 4.5s")
                        await asyncio.sleep(1.1)
                        finished = workdir / "finished"
                        if finished.exists():
                            timing.mark(f"finished_ns={int(finished.read_text(encoding='ascii'))}")
                        self.assertFalse(finished.exists())
                        self.assertFalse(alive(), "Gate worker survived cancellation")
                finally:
                    if not gate.done():
                        gate.cancel()
                        remaining = 4.5 if cancel_deadline is None else max(0, cancel_deadline - time.monotonic())
                        await asyncio.wait({gate}, timeout=remaining)


@unittest.skipUnless(sys.platform == "win32", "Requires cmd.exe")
class WindowsPythonGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_gate_validates_the_golden_case_graph(self) -> None:
        command = (
            r'cmd /c "set PYTHONPATH=src&& set PYTHONUTF8=1&& '
            r'set VIBEBATON_DISABLE_PRICING_SYNC=1&& python -c \"'
            "import json,pathlib,sys; sys.path.insert(0,'src'); "
            "from vibebaton.graph_schema import WorkflowGraph, validate_graph; "
            "b=json.loads(pathlib.Path('tests/fixtures/golden_case_bundle.json').read_text(encoding='utf-8')); "
            "r=validate_graph(WorkflowGraph.from_dict(b['graph'])); assert r.valid, r.errors; "
            "print('golden graph valid for both validators')"
            r'\""'
        )

        result = await run_gate_command(command, _REPO, timeout_sec=30)

        self.assertEqual(result.command, command)
        self.assertTrue(result.passed, result.stderr)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout.strip(), "golden graph valid for both validators")

    async def test_saved_gate_reports_the_python_assertion(self) -> None:
        command = (
            r'cmd /c "set VIBEBATON_TEST_GATE=invalid&& python -c \"'
            "import os; assert os.environ['VIBEBATON_TEST_GATE'] == 'valid', 'invalid graph && trace'"
            r'\""'
        )

        result = await run_gate_command(command, _REPO, timeout_sec=30)

        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("AssertionError: invalid graph && trace", result.stderr)

    def test_named_golden_case_gate_runs_on_windows_shell(self) -> None:
        command = (
            'cmd /c "set PYTHONPATH=src&& set PYTHONUTF8=1&& '
            'set VIBEBATON_DISABLE_PRICING_SYNC=1&& '
            'python -m unittest tests.test_case_export.CaseExportTests.test_golden_fixture -v"'
        )
        # Exercise the host shell without relying on the legacy command rewrite.
        result = subprocess.run(
            command,
            shell=True,
            cwd=_REPO,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("test_golden_fixture", result.stderr)
        self.assertIn("Ran 1 test", result.stderr)

    @unittest.skipUnless(_find_windows_posix_bash() is not None, "Requires Git Bash on Windows")
    async def test_posix_if_fi_gate_runs_under_git_bash(self) -> None:
        command = (
            '(git status --short || ls -la) && '
            '(if [ -f package.json ]; then npm test --if-present; '
            'elif [ -f pyproject.toml ]; then python -m unittest discover; '
            'else echo "Smoke check passed"; fi)'
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = await run_gate_command(command, Path(tmp), timeout_sec=30)

        self.assertTrue(result.passed, f"stderr={result.stderr!r} stdout={result.stdout!r}")
        self.assertEqual(result.exit_code, 0)
        self.assertIn("Smoke check passed", result.stdout)

    @unittest.skipUnless(_find_windows_posix_bash() is not None, "Requires Git Bash on Windows")
    async def test_posix_test_z_command_substitution_runs_under_git_bash(self) -> None:
        command = 'test -z "$(printf "" | grep -v -E "^keep")"'
        with tempfile.TemporaryDirectory() as tmp:
            result = await run_gate_command(command, Path(tmp), timeout_sec=30)

        self.assertTrue(result.passed, f"stderr={result.stderr!r} stdout={result.stdout!r}")
        self.assertEqual(result.exit_code, 0)

    async def test_forward_slash_relative_executable_runs_under_cmd_exe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            script = workdir / ".venv_sim" / "Scripts" / "run.cmd"
            script.parent.mkdir(parents=True)
            script.write_text("@echo off\necho WIN_FORWARD_OK %1\n", encoding="utf-8")
            (workdir / "工具").mkdir()
            (workdir / "工具/run.cmd").write_bytes(script.read_bytes())
            bin_dir = workdir / "web/node_modules/.bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "check.cmd").write_bytes(script.read_bytes())
            for command in (
                ".venv_sim/Scripts/run.cmd tests/sub",
                r".\.venv_sim/Scripts/run.cmd tests/sub",
                "工具/run.cmd tests/sub",
                r"if exist 工具\run.cmd 工具/run.cmd tests/sub",
                'if not exist "missing file" .venv_sim/Scripts/run.cmd tests/sub',
                "cd web && node_modules/.bin/check tests/sub",
                r'echo "web\" >NUL && web/node_modules/.bin/check.cmd tests/sub',
            ):
                with self.subTest(command=command):
                    result = await run_gate_command(command, workdir, timeout_sec=30)
                    self.assertEqual(result.command, command)
                    self.assertTrue(result.passed, result.stderr)
                    self.assertEqual(result.exit_code, 0)
                    self.assertEqual(result.stdout.strip(), "WIN_FORWARD_OK tests/sub")

    async def test_cmd_switches_escaped_arguments_and_inline_literals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "tools").mkdir()
            (workdir / "tools/a.cmd").touch()
            (workdir / "dir").mkdir()
            (workdir / "dir/b.cmd").write_bytes(b"@echo off\r\necho explicit script\r\n")
            for command, expected in (
                ("dir/b tools | findstr /x /l a.cmd", "a.cmd"),
                ("./dir/b.cmd", "explicit script"),
                ('python -c "import sys; print(*sys.argv[1:])" ^& tests/sub', "& tests/sub"),
                ('python -c "import sys; print(*sys.argv[1:])" ^| tools/a.cmd', "| tools/a.cmd"),
                ("echo step ^| grep test", "step | grep test"),
                ("echo hidden >/dev/null && python -c \"print('x>/dev/null')\"", "x>/dev/null"),
                ('cmd /c echo "x>/dev/null"', '"x>/dev/null"'),
                ("cmd /c echo hidden >/dev/null", ""),
                ("python -c \"print('$(printf hit)')\"", "$(printf hit)"),
            ):
                with self.subTest(command=command):
                    result = await run_gate_command(command, workdir, timeout_sec=30)
                    self.assertEqual(result.command, command)
                    self.assertTrue(result.passed, result.stderr)
                    self.assertEqual(result.stdout.strip(), expected)

    def test_utf8_mode_decodes_local_and_utf8_gate_errors_in_receipts_and_live_logs(self) -> None:
        # Exercise the interpreter setting used by Studio, including on non-Chinese Windows hosts.
        probe = """
import asyncio, locale, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, 'src')
from vibebaton.evidence import receipt_payload
from vibebaton.gates import read_gate_live_log, run_gate_command

sys.stdout.reconfigure(encoding='utf-8')
workdir = Path(sys.argv[1])
with patch.object(locale, 'getencoding', return_value='cp936'):
    for codec in ('cp936', 'utf-8'):
        log = workdir / (codec + '.log')
        command = f'"{sys.executable}" emit.py {codec}'
        result = asyncio.run(run_gate_command(command, workdir, timeout_sec=20, live_log=log))
        receipt = receipt_payload('milestone', 'M1', result)
        print(receipt['exit_code'], receipt['output_tail'], read_gate_live_log(log)['text'].strip())
"""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "emit.py").write_text(
                "import sys\nsys.stderr.buffer.write('此时不应有 -f。'.encode(sys.argv[1]))\nsys.exit(1)\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", probe, tmp],
                cwd=_REPO, capture_output=True, encoding="utf-8", timeout=60,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["1 此时不应有 -f。 此时不应有 -f。"] * 2)


class PosixGateDetectionAndDecodingTests(unittest.TestCase):
    def test_looks_like_posix_shell_classification(self) -> None:
        posix_commands = [
            '(git status --short || ls -la) && (if [ -f package.json ]; then npm test --if-present; elif [ -f pyproject.toml ]; then python -m unittest discover; else echo "Smoke check passed"; fi)',
            'test -z "$(git status --porcelain --untracked-files=all | grep -v -E \'^(\\\\?\\\\?|A |M ) (ledger/|package\\\\.json$)\')"',
            "FOO=bar python -c \"import os; print(os.environ['FOO'])\"",
            "git status --short | grep -q main",
            "echo $(printf hit)",
            'git -c "gate.test=$(printf hit)" config --get gate.test',
        ]
        for cmd in posix_commands:
            with self.subTest(posix=cmd):
                self.assertTrue(_looks_like_posix_shell(cmd))

        cross_platform_commands = [
            "python -m unittest discover -s tests",
            "npm test",
            "node --test ledger/test/integration.test.js",
            "git status --short",
            'cmd /c "set A=1&& python -c \\"print(1)\\""',
            'powershell -Command "Write-Output ok"',
            "python -c \"print('$(printf hit)')\"",
            'node -e "console.log(\'$(printf hit)\')"',
            'echo step ^| grep test',
        ]
        for cmd in cross_platform_commands:
            with self.subTest(cross_platform=cmd):
                self.assertFalse(_looks_like_posix_shell(cmd))

    def test_decode_process_output_utf8_and_windows_locale_fallback(self) -> None:
        for codec, text in (("cp936", "此时不应有 -f。"), ("cp1252", "café")):
            with (
                self.subTest(codec=codec),
                patch("vibebaton.gates.sys.platform", "win32"),
                patch("vibebaton.gates.locale.getencoding", return_value=codec),
            ):
                self.assertEqual(_decode_process_output(text.encode("utf-8")), text)
                self.assertEqual(_decode_process_output(text.encode(codec)), text)

    def test_extensionless_executable_is_checked_in_the_gate_worktree_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            worktree = Path(tmp) / "worktree"
            worktree.mkdir()
            Path("tools").mkdir()
            Path("tools/check.cmd").touch()
            command = "tools/check tests/sub"
            self.assertEqual(_normalize_windows_cmd_executables(command, worktree), command)
            Path("tools").rename(worktree / "tools")
            self.assertEqual(_normalize_windows_cmd_executables(command, worktree), r"tools\check tests/sub")

    def test_normalize_windows_cmd_executables(self) -> None:
        self.assertEqual(
            _normalize_windows_cmd_executables(".venv/Scripts/python.exe -m unittest discover -s tests/sub -v"),
            r".venv\Scripts\python.exe -m unittest discover -s tests/sub -v",
        )
        self.assertEqual(
            _normalize_windows_cmd_executables("a/b.exe && ./c/d.cmd"),
            r"a\b.exe && .\c\d.cmd",
        )
        self.assertEqual(
            _normalize_windows_cmd_executables('".venv/Scripts/python.exe" -m unittest discover -s tests/sub'),
            r'".venv\Scripts\python.exe" -m unittest discover -s tests/sub',
        )
        self.assertEqual(
            _normalize_windows_cmd_executables('cmd /c ".venv/Scripts/python.exe -V"'),
            'cmd /c ".venv/Scripts/python.exe -V"',
        )
        self.assertEqual(
            _normalize_windows_cmd_executables("python -c \"print('https://a/b')\""),
            "python -c \"print('https://a/b')\"",
        )
        for unchanged in (
            "dir/b tools",
            "echo value ^& tools/a.cmd",
            'powershell -Command "Write-Output tools/a.cmd"',
            'pwsh -Command "Write-Output x>/dev/null"',
        ):
            with self.subTest(unchanged=unchanged):
                self.assertEqual(_normalize_windows_cmd_executables(unchanged), unchanged)

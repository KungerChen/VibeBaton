"""Contract tests for the cancellable read-only CLI round (``vibebaton.assistant_cli``)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING
from unittest.mock import patch

from tests.assistant_fixtures import write_stub_cli
from vibebaton import assistant, assistant_cli, assistant_config, cli_registry, cli_runner, quota_parser, rfc_format
from vibebaton.assistant_cli import ReadOnlyCliResult, run_read_only_cli
from vibebaton.assistant_config import AssistantConfig, CliConfig
from vibebaton.assistant_transport import CancelToken
from vibebaton.config import ProviderConfig

if TYPE_CHECKING:
    from tests.test_assistant_chat_integration import AssistantChatCase


def _write_launcher(directory: Path, script: Path, name: str = "codex") -> Path:
    """A stub CLI named like a supported tool, forwarding to a Python script."""
    if os.name == "nt":
        launcher = directory / f"{name}.cmd"
        launcher.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        launcher = directory / name
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
    return launcher


@contextmanager
def _watch_process(pid: int) -> Iterator[Callable[[], bool]]:
    if os.name == "nt":
        import _winapi

        # Keep a handle to this exact process. Shell process listings may be
        # denied even when the test can wait on its own subprocesses.
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
        try:
            yield lambda: _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
        finally:
            _winapi.CloseHandle(handle)
    else:
        def alive() -> bool:
            status = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(pid)],
                capture_output=True, check=False, timeout=0.5,
            )
            # A killed descendant can briefly remain as a zombie until reaped.
            return status.returncode == 0 and not status.stdout.lstrip().startswith(b"Z")

        yield alive


@contextmanager
def _chat_case() -> Iterator[AssistantChatCase]:
    """Build the shared chat fixture on demand; importing it at module scope would be circular."""
    from tests.test_assistant_chat_integration import AssistantChatCase

    case = AssistantChatCase()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


class TestAssistantCli(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.record = self.directory / "record.json"
        quota_parser.clear_passive_quota_snapshots()
        self.addCleanup(quota_parser.clear_passive_quota_snapshots)

    def _provider(self, tool: str = "codex") -> ProviderConfig:
        driver = next(driver for driver in cli_registry.load_cli_registry()["drivers"] if driver["id"] == tool)
        return ProviderConfig(
            driver["provider_ids"][0],
            command=driver["command_template"],
            env={"VIBEBATON_TEST_RECORD": str(self.record)},
            model_pricing={"test-model": {"input_per_1m": 2, "output_per_1m": 4, "cached_input_per_1m": 1}},
        )

    def _register_stub(self, script: Path, tool: str = "codex") -> ProviderConfig:
        provider = self._provider(tool)
        binary = provider.command[0]
        launcher = _write_launcher(self.directory, script, binary)
        self.enterContext(patch.object(
            cli_runner, "resolve_cli_binary", side_effect=lambda name: str(launcher) if name == binary else None,
        ))
        return provider

    def test_runs_in_a_temporary_directory_with_read_only_args_and_usage(self) -> None:
        script = self.directory / "stub_usage.py"
        script.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "sys.stdin.read()\n"
            "Path(os.environ['VIBEBATON_TEST_RECORD']).write_text(json.dumps({\n"
            "    'argv': sys.argv[1:], 'cwd': os.getcwd(),\n"
            "}), encoding='utf-8')\n"
            "for event in (\n"
            "    {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'Hello **Markdown**'}},\n"
            "    {'type': 'turn.completed', 'usage': {\n"
            "        'input_tokens': 1000, 'cached_input_tokens': 200, 'output_tokens': 300,\n"
            "    }},\n"
            "):\n"
            "    print(json.dumps(event), flush=True)\n",
            encoding="utf-8",
        )
        provider = self._register_stub(script)
        original_command = provider.command.copy()
        result = run_read_only_cli(
            provider, "test-model", "max", "Respond", CancelToken(),
            cwd_factory=lambda root: root / "custom",
        )

        self.assertIs(assistant_cli._READ_ONLY_CLI_ARGS, rfc_format._READ_ONLY_CLI_ARGS)
        self.assertEqual(
            result,
            ReadOnlyCliResult(
                model="test-model@max",
                text="Hello **Markdown**",
                usage={
                    "prompt_tokens": 1000, "completion_tokens": 300,
                    "cached_tokens": 200, "cost_usd": 0.003,
                },
                cancelled=False,
            ),
        )
        self.assertEqual(provider.command, original_command)

        recorded = json.loads(self.record.read_text(encoding="utf-8"))
        self.assertEqual(recorded["argv"][:3], ["exec", "--skip-git-repo-check", "--ephemeral"])
        self.assertEqual(recorded["argv"][recorded["argv"].index("--model") + 1], "test-model")
        self.assertEqual(recorded["argv"][recorded["argv"].index("-s") + 1], "read-only")
        cwd = Path(recorded["cwd"])
        self.assertEqual(cwd.name, "custom")
        self.assertTrue(cwd.parent.name.startswith("vibebaton-assistant-"))
        self.assertFalse(cwd.exists(), "the temporary working directory must be removed")

    def test_successful_claude_call_writes_passive_window_snapshot_without_changing_result(self) -> None:
        events = [
            {"type": "rate_limit_event", "rate_limit_info": {
                "status": "allowed", "rateLimitType": "five_hour",
                "resetsAt": 1897063000, "utilization": 0.3,
            }},
            {"type": "rate_limit_event", "rate_limit_info": {
                "status": "allowed", "rateLimitType": "seven_day",
                "resetsAt": 1897657600, "utilization": 25,
            }},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "PRIVATE_REPLY"},
            ]}},
            {"type": "result", "is_error": False, "result": "PRIVATE_REPLY",
             "usage": {"input_tokens": 3, "output_tokens": 2}},
        ]
        script = self.directory / "stub_claude_passive.py"
        script.write_text(
            "import json, sys\nsys.stdin.read()\n"
            f"for event in {events!r}:\n    print(json.dumps(event), flush=True)\n",
            encoding="utf-8",
        )
        provider = self._register_stub(script, "claude")
        result = run_read_only_cli(provider, "test-model", None, "Respond", None)

        self.assertEqual(result.text, "PRIVATE_REPLY")
        self.assertFalse(result.cancelled)
        snapshot = quota_parser.get_passive_quota_snapshot("claude_sub")
        assert snapshot is not None
        self.assertEqual(snapshot["provider"], "claude_sub")
        self.assertIsInstance(snapshot["fetched_at"], int)
        self.assertEqual(snapshot["windows"], [
            {"window": "5h", "remaining_percent": 70.0, "reset_at": 1897063000},
            {"window": "weekly", "remaining_percent": 75.0, "reset_at": 1897657600},
        ])
        self.assertNotIn("PRIVATE_REPLY", json.dumps(snapshot))

        quota_parser.clear_passive_quota_snapshots()
        with patch.object(quota_parser, "record_passive_quota_windows", side_effect=RuntimeError("boom")):
            again = run_read_only_cli(provider, "test-model", None, "Respond", None)
        self.assertEqual(again, result)
        self.assertIsNone(quota_parser.get_passive_quota_snapshot("claude_sub"))

    def test_successful_codex_call_writes_passive_window_snapshot(self) -> None:
        events = [
            {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "primary": {"used_percent": 25, "window_minutes": 300, "resets_at": 1897063000},
                "secondary": {"used_percent": 10, "window_minutes": 10080, "resets_at": 1897657600},
            }}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "PRIVATE_CODEX_REPLY"}},
            {"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 2}},
        ]
        script = self.directory / "stub_codex_passive.py"
        script.write_text(
            "import json, sys\nsys.stdin.read()\n"
            f"for event in {events!r}:\n    print(json.dumps(event), flush=True)\n",
            encoding="utf-8",
        )
        provider = self._register_stub(script, "codex")
        result = run_read_only_cli(provider, "test-model", None, "Respond", None)

        self.assertEqual(result.text, "PRIVATE_CODEX_REPLY")
        snapshot = quota_parser.get_passive_quota_snapshot("codex_sub")
        assert snapshot is not None
        self.assertEqual(snapshot["windows"], [
            {"window": "5h", "remaining_percent": 75.0, "reset_at": 1897063000},
            {"window": "weekly", "remaining_percent": 90.0, "reset_at": 1897657600},
        ])

    def test_failed_call_does_not_write_passive_window_snapshot(self) -> None:
        events = [
            {"type": "rate_limit_event", "rate_limit_info": {
                "status": "rejected", "rateLimitType": "five_hour",
                "resetsAt": 1897063000, "utilization": 1.0,
            }},
            {"type": "result", "is_error": True, "result": "Rate limit reached"},
        ]
        script = self.directory / "stub_claude_failed.py"
        script.write_text(
            "import json, sys\nsys.stdin.read()\n"
            f"for event in {events!r}:\n    print(json.dumps(event), flush=True)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        provider = self._register_stub(script, "claude")
        with self.assertRaises(RuntimeError):
            run_read_only_cli(provider, "test-model", None, "Respond", None)
        self.assertIsNone(quota_parser.get_passive_quota_snapshot("claude_sub"))

    def test_zero_usage_is_reported_but_missing_usage_stays_unknown(self) -> None:
        script = self.directory / "stub_zero_usage.py"
        script.write_text(
            "import json, os, sys\n"
            "sys.stdin.read()\n"
            "print(json.dumps({'type': 'item.completed',\n"
            "                  'item': {'type': 'agent_message', 'text': 'Zero'}}), flush=True)\n"
            "if os.environ['VIBEBATON_TEST_USAGE'] == 'reported':\n"
            "    print(json.dumps({'type': 'turn.completed', 'usage': {\n"
            "        'input_tokens': 0, 'cached_input_tokens': 0, 'output_tokens': 0,\n"
            "    }}), flush=True)\n",
            encoding="utf-8",
        )
        provider = self._register_stub(script)
        cases = {
            "reported": {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "cost_usd": None},
            "missing": None,
        }
        for case, expected in cases.items():
            with self.subTest(case=case):
                provider.env["VIBEBATON_TEST_USAGE"] = case
                result = run_read_only_cli(provider, "test-model", None, "Respond", None)
                self.assertEqual(result.text, "Zero")
                self.assertEqual(result.usage, expected)

    def test_cli_text_streams_without_echoes_or_duplicate_terminal_answers(self) -> None:
        cases = {
            "codex": [
                {"type":"item.started", "item":{"type":"command_execution", "command":"private"}},
                {"type":"item.completed", "item":{"type":"agent_message", "text":"完成"}},
                {"type":"turn.completed"},
            ],
            "claude": [
                {"type":"user", "message":{"content":"private"}},
                {"type":"assistant", "message":{"content":[{"type":"thinking","text":"private"},
                    {"type":"text","text":"完成"}]}},
                {"type":"result", "result":"完成", "usage":{"input_tokens":4,"output_tokens":2}},
            ],
            "gemini": [
                {"type":"init", "model":"gemini"},
                {"type":"message", "role":"user", "content":"private"},
                {"type":"message", "role":"assistant", "content":"完", "delta":True},
                {"type":"message", "role":"assistant", "content":"成", "delta":True},
                {"type":"result", "status":"success", "stats":{"input_tokens":4,"output_tokens":2}},
            ],
            "agy": [
                {"event":"step_update", "step_update":{"step_type":"tool","text_delta":"private"}},
                {"event":"step_update", "step_update":{"step_type":"agent_response","text_delta":"完成"}},
                {"event":"result", "result":{"status":"SUCCESS", "response":"完成"}},
            ],
        }
        for tool, events in cases.items():
            with self.subTest(tool=tool), ExitStack() as stack:
                script = self.directory / f"{tool}_stream.py"
                script.write_text(
                    "import sys\nsys.stdin.read()\n"
                    "if sys.argv[1:].count('--output-format') and 'stream-json' not in sys.argv: sys.exit(7)\n"
                    f"for line in {list(map(json.dumps, events))!r}: print(line, flush=True)\n", encoding="utf8",
                )
                binary = self._provider(tool).command[0]
                launcher = _write_launcher(self.directory, script, binary)
                stack.enter_context(patch.object(cli_runner, "resolve_cli_binary", return_value=str(launcher)))
                # The stub is a batch launcher. The native tools accept quoted read-only settings.
                stack.enter_context(patch.object(cli_runner, "_windows_batch_arg_error", return_value=None))
                deltas: list[str] = []
                result = run_read_only_cli(self._provider(tool), "test-model", None, "Respond", None,
                                           on_delta=deltas.append)
                self.assertEqual("".join(deltas), "完成")
                self.assertEqual(result.text, "完成")
                if tool in ("claude", "gemini"):
                    self.assertEqual(result.usage["prompt_tokens"], 4)

    def test_antigravity_stream_yields_the_markdown_reply(self) -> None:
        script = self.directory / "stub_agy.py"
        script.write_text(
            "import json, sys\n"
            "sys.stdin.read()\n"
            "for event in (\n"
            "    {'event': 'init', 'session_id': 'stub'},\n"
            "    {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '**ok**'}},\n"
            "):\n"
            "    print(json.dumps(event), flush=True)\n",
            encoding="utf-8",
        )
        provider = self._register_stub(script, "agy")
        # Agy ships a native executable. Its fixed settings JSON does not pass
        # the Windows batch-argument guard used by this test's .cmd launcher.
        with patch.object(cli_runner, "_windows_batch_arg_error", return_value=None):
            result = run_read_only_cli(provider, "test-model", None, "Respond", None)
        self.assertEqual(result.text, "**ok**")

    def test_cwd_factory_cannot_escape_the_temporary_directory(self) -> None:
        with patch.object(assistant_cli, "invoke_provider") as invoke:
            with self.assertRaisesRegex(ValueError, "outside the temporary workspace"):
                run_read_only_cli(
                    self._provider(), "test-model", None, "Respond", None,
                    cwd_factory=lambda root: self.directory,
                )
        invoke.assert_not_called()
        self.assertTrue(self.directory.is_dir())

    def test_pre_cancelled_round_never_invokes_the_cli(self) -> None:
        token = CancelToken()
        token.cancel()
        with patch.object(assistant_cli, "invoke_provider") as invoke:
            result = run_read_only_cli(self._provider(), "test-model", None, "Respond", token)
        invoke.assert_not_called()
        self.assertEqual(result, ReadOnlyCliResult("test-model", "", None, True))

    def test_cancellation_terminates_the_stub_process_tree_within_two_seconds(self) -> None:
        script = self.directory / "stub_slow.py"
        script.write_text(
            dedent("""\
                import json
                import os
                import subprocess
                import sys
                import time
                from pathlib import Path

                sys.stdin.read()
                record = Path(os.environ['VIBEBATON_TEST_RECORD'])
                with subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)']) as child:
                    ready = record.with_suffix('.tmp')
                    ready.write_text(json.dumps([os.getpid(), child.pid]), encoding='utf-8')
                    ready.replace(record)
                    time.sleep(8)
                    print('finished', flush=True)
                """),
            encoding="utf-8",
        )
        provider = self._register_stub(script)
        token = CancelToken()
        outcome: Future[tuple[ReadOnlyCliResult, float]] = Future()
        parse_output = self.enterContext(patch.object(
            cli_runner, "parse_cli_output_and_usage", side_effect=AssertionError("Parsed a cancelled CLI reply"),
        ))

        def run() -> None:
            try:
                result = run_read_only_cli(provider, "test-model", None, "Respond", token)
            except BaseException as exc:
                outcome.set_exception(exc)
            else:
                outcome.set_result((result, time.monotonic()))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 9.0)
        self.addCleanup(token.cancel)

        start_deadline = time.monotonic() + 5.0
        while not self.record.exists() and not outcome.done() and time.monotonic() < start_deadline:
            time.sleep(0.02)
        if outcome.done():
            self.fail(f"The CLI returned before cancellation: {outcome.result()}")
        self.assertTrue(self.record.exists(), "the stub CLI never started")

        with ExitStack() as watchers:
            pids = json.loads(self.record.read_text(encoding="utf-8"))
            running = [watchers.enter_context(_watch_process(pid)) for pid in pids]
            self.assertTrue(all(alive() for alive in running))
            cancel_deadline = time.monotonic() + 2.0
            token.cancel()
            while any(alive() for alive in running):
                remaining = cancel_deadline - time.monotonic()
                self.assertGreater(remaining, 0, "the stub CLI or its child survived cancellation")
                time.sleep(min(0.02, remaining))
            self.assertLessEqual(time.monotonic(), cancel_deadline, "the stub process tree exited too late")
            result, returned_at = outcome.result(timeout=max(0.0, cancel_deadline - time.monotonic()))

        self.assertEqual(result, ReadOnlyCliResult("test-model", "", None, True))
        self.assertLessEqual(returned_at, cancel_deadline)
        parse_output.assert_not_called()

    def test_opencode_read_only_provider_normalizes_binary_and_uses_plan_agent(self) -> None:
        for exe in ("opencode", r"C:\Users\A\AppData\Local\Programs\ai.opencode.desktop\opencode-cli.exe"):
            with self.subTest(exe=exe):
                provider = ProviderConfig(
                    "opencode_cli",
                    command=[exe, "run", "--auto", "--model", "{opencode_model}", "--format", "json", "--thinking", "--archived"],
                    prompt_via="stdin",
                )
                read_only, tool = assistant_cli._read_only_provider(provider)
                self.assertEqual(tool, "opencode")
                self.assertEqual(read_only.prompt_via, "stdin")
                self.assertEqual(read_only.command[0], exe)
                self.assertEqual(
                    read_only.command[1:],
                    ["run", "--agent", "plan", "--model", "{opencode_model}", "--format", "json", "--thinking", "--archived"],
                )
                self.assertNotIn("--auto", read_only.command)

    def test_opencode_cli_streams_reasoning_text_and_usage(self) -> None:
        script = self.directory / "stub_opencode.py"
        script.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "_ = sys.stdin.read()\n"
            "Path(os.environ['VIBEBATON_TEST_RECORD']).write_text(json.dumps({'argv': sys.argv[1:]}), encoding='utf-8')\n"
            "events = [\n"
            "    {'type': 'step_start', 'part': {'type': 'step-start'}},\n"
            "    {'type': 'reasoning', 'part': {'type': 'reasoning', 'text': 'Check files first.'}},\n"
            "    {'type': 'text', 'part': {'type': 'text', 'text': 'Hello '}},\n"
            "    {'type': 'text', 'part': {'type': 'text', 'text': 'OpenCode'}},\n"
            "]\n"
            "usage_mode = os.environ.get('VIBEBATON_TEST_USAGE', 'reported')\n"
            "if usage_mode == 'reported':\n"
            "    events.append({'type': 'step_finish', 'part': {\n"
            "        'type': 'step-finish',\n"
            "        'tokens': {'input': 1000, 'output': 40, 'reasoning': 60, 'cache': {'read': 250, 'write': 0}},\n"
            "    }})\n"
            "elif usage_mode == 'zero':\n"
            "    events.append({'type': 'step_finish', 'part': {\n"
            "        'type': 'step-finish',\n"
            "        'tokens': {'input': 0, 'output': 0, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}},\n"
            "    }})\n"
            "for row in events:\n"
            "    print(json.dumps(row), flush=True)\n",
            encoding="utf-8",
        )
        provider = self._register_stub(script, tool="opencode")
        deltas: list[str] = []
        thinking_deltas: list[str] = []
        result = run_read_only_cli(
            provider,
            "deepseek-v4.1-flash",
            "max",
            "Say hello",
            CancelToken(),
            on_delta=deltas.append,
            on_thinking_delta=thinking_deltas.append,
        )
        self.assertEqual(thinking_deltas, ["Check files first."])
        self.assertEqual(deltas, ["Hello ", "OpenCode"])
        self.assertEqual(result.thinking, "Check files first.")
        self.assertEqual(result.text, "Hello OpenCode")
        self.assertIsNotNone(result.usage)
        assert result.usage is not None
        self.assertEqual(result.usage["prompt_tokens"], 1250)
        self.assertEqual(result.usage["completion_tokens"], 100)
        self.assertEqual(result.usage["cached_tokens"], 250)
        recorded = json.loads(self.record.read_text(encoding="utf-8"))
        self.assertIn("--agent", recorded["argv"])
        self.assertEqual(recorded["argv"][recorded["argv"].index("--agent") + 1], "plan")
        self.assertNotIn("--auto", recorded["argv"])

        provider.env["VIBEBATON_TEST_USAGE"] = "zero"
        zero_res = run_read_only_cli(provider, "deepseek-v4.1-flash", None, "Say hello", None)
        self.assertEqual(zero_res.thinking, "Check files first.")
        self.assertEqual(zero_res.text, "Hello OpenCode")
        self.assertIsNotNone(zero_res.usage)
        assert zero_res.usage is not None
        self.assertEqual(zero_res.usage["prompt_tokens"], 0)
        self.assertEqual(zero_res.usage["completion_tokens"], 0)
        self.assertEqual(zero_res.usage["cached_tokens"], 0)

        provider.env["VIBEBATON_TEST_USAGE"] = "missing"
        missing_res = run_read_only_cli(provider, "deepseek-v4.1-flash", None, "Say hello", None)
        self.assertEqual(missing_res.thinking, "Check files first.")
        self.assertEqual(missing_res.text, "Hello OpenCode")
        self.assertIsNone(missing_res.usage)


class TestAssistantCliSession(unittest.TestCase):
    def test_ledger_rows_match_stub_calls_across_a_multi_question_session(self) -> None:
        from tests.test_assistant_chat_integration import ALPHA_COMMAND, RUN_A, RUN_B, TASK_A

        with _chat_case() as case:
            case.seed_runs()
            calls = case.root / "cli.jsonl"
            launcher = write_stub_cli(case.root / "bin", calls_path=calls)
            case.project_config.write_text(
                '[providers.codex_sub]\ncommand = ["codex", "workspace-write"]\n'
                '[roles.fixture]\nprovider = "codex_sub"\nmodel = "fixture-cli@high"\n',
                encoding="utf-8",
            )
            for module in (cli_registry, cli_runner):
                self.enterContext(patch.object(
                    module, "resolve_cli_binary",
                    side_effect=lambda name: str(launcher) if name == "codex" else None,
                ))
            assistant_config.save(AssistantConfig(
                mode="cli", cli=CliConfig("codex_sub", "fixture-cli", "high"),
            ), case.settings)

            original_run = assistant.run_read_only_cli
            proposal_pending = True

            def run_with_fenced_proposal(provider, model, effort, prompt, cancel, **kwargs):
                nonlocal proposal_pending
                # The fixture answers from prefetched facts; wrap one turn to exercise the
                # fenced proposal channel without changing the shared stub.
                if "request-proposal-7f3a" not in prompt and kwargs.get("on_delta"):
                    # A proposal in a draft that is absent from the final result must not emit a card.
                    kwargs["on_delta"]('draft only\n```vibebaton-action\n'
                                       '{"action":"set_budget_profile","params":{"profile":"eco"}}\n```\n')
                result = original_run(provider, model, effort, prompt, cancel, **kwargs)
                if proposal_pending and "request-proposal-7f3a" in prompt:
                    proposal_pending = False
                    result = ReadOnlyCliResult(
                        result.model,
                        "```vibebaton-action\n"
                        '{"action": "set_budget_profile", "params": {"profile": "eco"}}\n'
                        "```\n" + result.text,
                        result.usage,
                        result.cancelled,
                    )
                return result

            questions = (
                ("Why did this run stop?", {"run_id": RUN_A, "task_id": TASK_A}),
                ("request-proposal-7f3a: preview the budget change", {"run_id": RUN_A, "task_id": TASK_A}),
                ("What about the other run?", {"run_id": RUN_B}),
            )
            session_id = None
            with patch.object(assistant, "run_read_only_cli", new=run_with_fenced_proposal):
                for index, (question, view) in enumerate(questions):
                    events = case.ask(question, view=view, session_id=session_id)
                    event, done = events[-1]
                    self.assertEqual(event, "done", events)
                    self.assertFalse(done["stopped"])
                    session_id = done["session_id"]
                    self.assertEqual(len(case.usage_rows()), len(calls.read_text(encoding="utf-8").splitlines()))
                    self.assertTrue(all(row["channel"] == "cli" for row in case.usage_rows()))
                    self.assertNotIn(question.encode("utf-8"), case.ledger.read_bytes())
                    if index == 0:
                        self.assertNotIn("draft only", done["text"])
                        self.assertIn(f"```sh\n{ALPHA_COMMAND}\n```", done["text"])
                        self.assertFalse(any(kind == "card" for kind, _ in events))
                    elif index == 1:
                        [card] = [body for kind, body in events if kind == "card"]
                        self.assertEqual(card["action"], "set_budget_profile")
                        self.assertNotIn("vibebaton-action", done["text"])
                    else:
                        self.assertIn(RUN_B, done["text"])
                        self.assertNotIn(RUN_A, done["text"])
                        self.assertNotIn(ALPHA_COMMAND, done["text"])

    def test_dsh_cli_streams_thinking_and_text_and_respects_show_thinking_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "fake_dsh.py"
            script.write_text(
                "import json, sys\n"
                "_ = sys.stdin.read()\n"
                "for row in [\n"
                "    {'type': 'status', 'phase': 'turn_start'},\n"
                "    {'type': 'thinking', 'text': 'Check the numbers first.'},\n"
                "    {'type': 'text', 'text': 'The answer is 2.'},\n"
                "    {'type': 'status', 'phase': 'step_end', 'usage': {'inputTokens': 5, 'outputTokens': 7}},\n"
                "    {'type': 'final', 'text': 'The answer is 2.'},\n"
                "]:\n"
                "    print(json.dumps(row), flush=True)\n",
                encoding="utf-8",
            )
            launcher = root / ("dsh.cmd" if sys.platform == "win32" else "dsh")
            if sys.platform == "win32":
                launcher.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
            else:
                launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
                launcher.chmod(0o755)

            provider = ProviderConfig(name="dsh_deepseek", type="cli", command=[str(launcher)])
            deltas: list[str] = []
            thinking_deltas: list[str] = []
            cli_result = assistant_cli.run_read_only_cli(
                provider,
                "deepseek-flash",
                "low",
                "1+1?",
                CancelToken(),
                on_delta=deltas.append,
                on_thinking_delta=thinking_deltas.append,
            )
            self.assertEqual(thinking_deltas, ["Check the numbers first."])
            self.assertEqual(deltas, ["The answer is 2."])
            self.assertEqual(cli_result.thinking, "Check the numbers first.")
            self.assertEqual(cli_result.text, "The answer is 2.")

        with _chat_case() as case:
            case.seed_runs()
            case.project_config.write_text(
                '[providers.dsh_deepseek]\ncommand = ["dsh", "--profile", "headless", "--patch", '
                '"{package_root}/presets/dsh-headless-deepseek.patch.yml", "--json", '
                '"--permission-mode", "workspace-write", "--approval-policy", "never", "-"]\n',
                encoding="utf-8",
            )
            with tempfile.TemporaryDirectory() as tmp2:
                root2 = Path(tmp2)
                script2 = root2 / "fake_dsh2.py"
                script2.write_text(
                    "import json, sys\n"
                    "_ = sys.stdin.read()\n"
                    "for row in [\n"
                    "    {'type': 'thinking', 'text': 'Reasoning line.'},\n"
                    "    {'type': 'text', 'text': 'Final answer.'},\n"
                    "    {'type': 'final', 'text': 'Final answer.'},\n"
                    "]:\n"
                    "    print(json.dumps(row), flush=True)\n",
                    encoding="utf-8",
                )
                launcher2 = root2 / ("dsh.cmd" if sys.platform == "win32" else "dsh")
                if sys.platform == "win32":
                    launcher2.write_text(f'@echo off\n"{sys.executable}" "{script2}" %*\n', encoding="utf-8")
                else:
                    launcher2.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script2}" "$@"\n', encoding="utf-8")
                    launcher2.chmod(0o755)
                for module in (cli_registry, cli_runner):
                    self.enterContext(patch.object(
                        module, "resolve_cli_binary",
                        side_effect=lambda name, path=str(launcher2): path if name == "dsh" else None,
                    ))
                self.enterContext(patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test-dsh-key"}))

                assistant_config.save(AssistantConfig(
                    mode="cli", cli=CliConfig("dsh_deepseek", "deepseek-flash", "low"), show_thinking=False,
                ), case.settings)
                events_off = case.ask("Hi")
                self.assertFalse(any(kind == "thinking_delta" for kind, _ in events_off))
                self.assertNotIn("thinking", events_off[-1][1])

                assistant_config.save(AssistantConfig(
                    mode="cli", cli=CliConfig("dsh_deepseek", "deepseek-flash", "low"), show_thinking=True,
                ), case.settings)
                events_on = case.ask("Hi again")
                self.assertEqual(
                    [data["text"] for kind, data in events_on if kind == "thinking_delta"],
                    ["Reasoning line."],
                )
                self.assertEqual(events_on[-1][0], "done")
                self.assertEqual(events_on[-1][1]["thinking"], "Reasoning line.")
                self.assertEqual(events_on[-1][1]["text"], "Final answer.")

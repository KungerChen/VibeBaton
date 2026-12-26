"""Regression tests for stream-json CLI rate-limit filtering, tail capture, and failure excerpts."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli_runner
from vibebaton.cli_runner import CLIResult, _TailBuffer, run_provider_cli
from vibebaton.config import ProviderConfig


_CLAUDE_RATE_LIMIT_REGEX = r"(rate.?limit|usage.?limit|429|try again|overloaded|credit balance)"


def _printing_child(stdout: bytes, *, stderr: bytes = b"", exit_code: int = 1) -> list[str]:
    script = (
        "import sys\n"
        f"sys.stdout.buffer.write({stdout!r})\n"
        f"sys.stderr.buffer.write({stderr!r})\n"
        f"sys.exit({exit_code})\n"
    )
    return [sys.executable, "-c", script]


def _jsonl(*events: dict[str, object]) -> bytes:
    return "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events).encode("utf-8")


class StreamJsonRateLimitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    async def _run(
        self, stdout: bytes, *, stderr: bytes = b"", exit_code: int = 1,
        meter_cli: bool = False, rate_limit_regex: str = _CLAUDE_RATE_LIMIT_REGEX,
    ) -> CLIResult:
        provider = ProviderConfig(
            name="claude_sub",
            type="cli",
            command=_printing_child(stdout, stderr=stderr, exit_code=exit_code),
            prompt_via="arg",
            rate_limit_regex=rate_limit_regex,
        )
        return await run_provider_cli(
            provider,
            model="claude-sonnet-4-6",
            prompt="hello",
            workdir=self.root,
            prompt_file=self.root / "prompt.md",
            output_file=self.root / "out.json",
            meter_cli=meter_cli,
        )

    async def test_allowed_rate_limit_event_and_tool_echo_do_not_trigger_rate_limited(self) -> None:
        stdout = _jsonl(
            {"type": "system", "subtype": "init", "session_id": "s1", "tools": ["Read"]},
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "content": "rate_limit 429 inside repo file"}],
                },
            },
            {
                "type": "rate_limit_event",
                "rate_limit_info": {"status": "allowed", "resetsAt": 1775869200},
            },
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": "SyntaxError in module foo.py",
            },
        )
        res = await self._run(stdout, exit_code=1)
        self.assertEqual(res.status, "error")
        self.assertIsNone(res.retry_after_sec)

    async def test_metered_stream_keeps_service_reset_without_billing_from_tool_output(self) -> None:
        reset = int(time.time()) + 7200
        for state in ("allowed", "rejected"):
            stdout = _jsonl(
                {"type": "tool_result", "content": "insufficient_quota in an example"},
                {"type": "rate_limit_event", "rate_limit_info": {"status": state, "resetsAt": reset}},
                {"type": "result", "is_error": True, "result": "429 try again in 15 seconds"},
            )
            with self.subTest(state=state):
                result = await self._run(stdout, meter_cli=True)
                self.assertEqual((result.status, result.quota_kind), ("rate_limited", "window_cooldown"))
                self.assertEqual(result.retry_after_sec, 15)
                self.assertEqual(result.reset_at, reset if state == "rejected" else None)

    async def test_metered_stream_distinguishes_billing_from_error_metadata(self) -> None:
        for error, expected in (
            ({"code": "insufficient_quota"}, ("rate_limited", "billing_exhausted")),
            ({"spend_control_reached": True}, ("rate_limited", "billing_exhausted")),
            ({"spend_control_reached": False, "message": "429 temporary"}, ("rate_limited", "window_cooldown")),
            ({"message": "network unavailable", "request_id": "req-429", "usage": {"input_tokens": 429}},
             ("error", "")),
        ):
            with self.subTest(error=error):
                stdout = _jsonl({"type": "turn.failed", "error": error})
                result = await self._run(stdout, meter_cli=True)
                self.assertEqual((result.status, result.quota_kind), expected)
        benign = _jsonl(
            {"type": "tool_result", "error": {"message": "insufficient_quota"}},
            {"event": "result", "result": {"status": "SUCCESS", "message": "quota exceeded"}},
        )
        self.assertEqual((await self._run(benign, meter_cli=True)).status, "error")
        part = _jsonl({"type": "error", "part": {"error": {"message": "capacity exhausted"}}})
        limited = await self._run(part, meter_cli=True, rate_limit_regex="^capacity exhausted$")
        self.assertEqual((limited.status, limited.quota_kind), ("rate_limited", "window_cooldown"))

    async def test_actual_stream_rate_limit_and_auth_failures_still_classify(self) -> None:
        limited_stdout = _jsonl(
            {"type": "system", "subtype": "init"},
            {
                "type": "rate_limit_event",
                "rate_limit_info": {"status": "allowed"},
            },
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": "429 rate_limit_error: Please try again in 15 seconds",
            },
        )
        billing_stdout = _jsonl(
            {"type": "system", "subtype": "init"},
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": "Credit balance is too low (insufficient_quota)",
            },
        )
        auth_stdout = _jsonl(
            {"type": "system", "subtype": "init"},
            {"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "Error: 401 Unauthorized"},
        )
        for meter_cli, exit_code in ((False, 1), (False, 0), (True, 0)):
            with self.subTest(meter_cli=meter_cli, exit_code=exit_code):
                limited = await self._run(limited_stdout, exit_code=exit_code, meter_cli=meter_cli)
                self.assertEqual(limited.status, "rate_limited")
                self.assertEqual(limited.retry_after_sec, 15.0)
                billing = await self._run(billing_stdout, exit_code=exit_code, meter_cli=meter_cli)
                self.assertEqual((billing.status, billing.quota_kind), ("rate_limited", "billing_exhausted"))
                auth_failed = await self._run(auth_stdout, exit_code=exit_code, meter_cli=meter_cli)
                self.assertEqual(auth_failed.status, "auth_failed")

    async def test_successful_stream_reply_with_error_keywords_stays_ok(self) -> None:
        stdout = _jsonl(
            {"type": "system", "subtype": "init"},
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "Explained HTTP 429 rate_limit_error, insufficient_quota, credit balance, and 401 Unauthorized.",
            },
        )
        for meter_cli in (False, True):
            with self.subTest(meter_cli=meter_cli):
                res = await self._run(stdout, exit_code=0, meter_cli=meter_cli)
                self.assertEqual(res.status, "ok")
                self.assertEqual(res.quota_kind, "")
                self.assertIsNone(res.retry_after_sec)

    async def test_metered_auth_uses_only_failed_service_diagnostics(self) -> None:
        auth = "401 Unauthorized"
        for frame, expected in (
            ({"type": "turn.failed", "error": {"message": auth}}, "auth_failed"),
            ({"type": "error", "error": {"message": auth}}, "auth_failed"),
            ({"type": "result", "is_error": True, "message": auth}, "auth_failed"),
            ({"type": "error", "error": {"message": "bad request", "request_id": "req-401"}}, "error"),
        ):
            with self.subTest(frame=frame):
                stdout = _jsonl(
                    {"type": "tool_result", "error": {"message": auth}},
                    {"type": "result", "is_error": False, "result": auth},
                    frame,
                )
                self.assertEqual((await self._run(stdout, meter_cli=True)).status, expected)
        success = _jsonl({"type": "result", "is_error": False, "result": auth})
        self.assertEqual((await self._run(success, exit_code=0, meter_cli=True)).status, "ok")


class TailCaptureBufferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_tail_buffer_aligns_multibyte_utf8_on_truncation(self) -> None:
        buf = _TailBuffer(limit=16)
        buf.append("前缀".encode("utf-8") + b"-" * 10 + "结尾OK".encode("utf-8"))
        decoded = buf.decode()
        self.assertTrue(decoded.endswith("结尾OK"))
        self.assertLessEqual(len(decoded.encode("utf-8")), 16)
        self.assertNotIn("\ufffd", decoded)

    async def test_long_stream_retains_final_result_and_usage_under_capture_cap(self) -> None:
        cap = 4096
        filler_event = json.dumps({
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": "x" * 600}]},
        })
        final_event = json.dumps({
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "FINAL STREAM RESULT",
            "usage": {
                "input_tokens": 120,
                "cache_creation_input_tokens": 30,
                "cache_read_input_tokens": 50,
                "output_tokens": 25,
            },
        })
        script = (
            "import sys\n"
            f"line = {filler_event!r} + '\\n'\n"
            "for _ in range(20):\n"
            "    sys.stdout.write(line)\n"
            f"sys.stdout.write({final_event!r} + '\\n')\n"
            "sys.stdout.flush()\n"
        )
        provider = ProviderConfig(
            name="claude_sub",
            type="cli",
            command=[sys.executable, "-c", script, "--output-format", "stream-json"],
            prompt_via="arg",
        )
        with patch.object(cli_runner, "MAX_CAPTURE_BYTES", cap):
            res = await run_provider_cli(
                provider,
                model="claude-sonnet-4-6",
                prompt="hi",
                workdir=self.root,
                prompt_file=self.root / "prompt.md",
                output_file=self.root / "out.json",
            )
        self.assertEqual(res.status, "ok")
        self.assertLessEqual(len(res.stdout.encode("utf-8")), cap)
        self.assertEqual(res.text, "FINAL STREAM RESULT")
        self.assertEqual((res.prompt_tokens, res.completion_tokens, res.cached_tokens), (200, 25, 50))


class FailureExcerptTests(unittest.TestCase):
    def test_extracts_tail_errors_from_claude_agy_and_codex_streams(self) -> None:
        long_init = json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": "D:/repo",
            "tools": [f"Tool{i}" for i in range(60)],
        })

        claude_res = CLIResult(
            status="error",
            exit_code=1,
            stdout=long_init + "\n" + json.dumps({
                "type": "result",
                "is_error": True,
                "result": "Claude API failure: invalid schema",
            }) + "\n",
            stderr="",
            duration_sec=1.0,
            command=["claude"],
        )
        self.assertEqual(claude_res.failure_excerpt(300), "Claude API failure: invalid schema")

        agy_res = CLIResult(
            status="error",
            exit_code=1,
            stdout=_jsonl(
                {"event": "init", "init": {"conversation_id": "c1", "extra": "y" * 600}},
                {"event": "result", "result": {"status": "ERROR", "error": "AGY execution failed cleanly"}},
            ).decode("utf-8"),
            stderr="",
            duration_sec=1.0,
            command=["agy"],
        )
        self.assertEqual(agy_res.failure_excerpt(300), "AGY execution failed cleanly")

        codex_res = CLIResult(
            status="error",
            exit_code=1,
            stdout=_jsonl(
                {"type": "thread.started", "thread_id": "t1"},
                {"type": "turn.failed", "error": {"message": "Codex sandbox command timed out"}},
            ).decode("utf-8"),
            stderr="",
            duration_sec=1.0,
            command=["codex"],
        )
        self.assertEqual(codex_res.failure_excerpt(300), "Codex sandbox command timed out")

    def test_preserves_stderr_priority_and_plain_text_stdout(self) -> None:
        with_stderr = CLIResult("error", 1, "raw stdout", "stderr reason", 0.1, [])
        self.assertEqual(with_stderr.failure_excerpt(200), "stderr reason")

        plain_stdout = CLIResult("error", 1, "Plain compiler error\nLine 2", "", 0.1, [])
        self.assertEqual(plain_stdout.failure_excerpt(200), "Plain compiler error\nLine 2")


if __name__ == "__main__":
    unittest.main()

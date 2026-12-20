"""Streaming must preserve the final answer and provider billing, including in review mode."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from vibebaton import cli_runner
from vibebaton.cli_output import parse_cli_output_and_usage
from vibebaton.config import ProviderConfig
from vibebaton.live_output import read_chunk, render_line


class LiveModesTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdout_tee_uses_verbose_claude_without_changing_stored_template(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            child = root / "claude_fixture.py"
            child.write_text("""
import sys
sys.stdin.read()
if sys.argv[-3:] == ['--output-format', 'stream-json', '--verbose']:
    print('{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"Checking"}]}}', flush=True)
print('{"type":"result","subtype":"success","result":"signed","usage":{"input_tokens":5,"output_tokens":3}}')
""", encoding="utf8")
            original = ["claude.exe", str(child), "-p", "--permission-mode", "plan",
                        "--model", "{model_name}", "--effort", "{effort}", "--output-format", "json"]
            provider = ProviderConfig(name="claude_sub", command=original.copy(), prompt_via="stdin")
            live = root / "live.log"
            for path in (live, None):
                with patch.object(cli_runner, "resolve_cli_binary", return_value=sys.executable), \
                        patch.dict(os.environ, VIBEBATON_DISABLE_PRICING_SYNC="1"):
                    result = await cli_runner.run_provider_cli(
                        provider, model="claude-fable-5-2@medium", prompt="review", workdir=root,
                        prompt_file=root / "prompt", output_file=root / "output", review_startup=True, live_file=path,
                    )
                self.assertEqual((result.status, result.parsed_text), ("ok", "signed"), result.stderr)
                self.assertEqual((result.prompt_tokens, result.completion_tokens), (5, 3))
                self.assertEqual(provider.command, original)
                self.assertIn("plan", result.command)
                self.assertIn("medium", result.command)
                self.assertEqual("--verbose" in result.command, path is not None)
            self.assertEqual(read_chunk(live, 0, finished=False, raw=False)["text"], "Checking\n[done]\n")

    def test_claude_task_notice_never_supplies_or_masks_a_verdict(self):
        answer = json.dumps({"verdict": "MINOR_FIX", "summary": "missing settings"})
        result = {"type": "result", "subtype": "success", "result": answer,
                  "usage": {"input_tokens": 51, "output_tokens": 7, "cache_read_input_tokens": 31}}

        def review(*events):
            return parse_cli_output_and_usage(
                "\n".join(map(json.dumps, events)), "", None, provider_type="cli", provider_name="claude_sub",
                command=["claude", "-p", "--output-format", "stream-json", "--verbose"], review=True,
            )

        for subtype in ("task_notification", "task_summary"):
            notice = dict(type="system", subtype=subtype, summary='{"verdict": "PASS"}')
            expected = review(result)
            self.assertEqual(review(notice, result), expected)
            self.assertEqual(review(result, notice), expected)
            self.assertEqual(expected.text, answer)
            self.assertFalse(review(notice).text)
            for extra in (dict(verdict="PASS"), dict(target_id="M5"), dict(review_id="x"), dict(blocking_issues=[])):
                self.assertNotEqual(review(notice | extra, result).text, answer)
        self.assertNotEqual(review(dict(type="system", subtype="other", summary="PASS"), result).text, answer)

    def test_only_a_completed_claude_retry_can_recover_the_same_review(self):
        retry = dict(type="system", subtype="api_retry", error="authentication_failed",
                     attempt=1, max_retries=10, retry_delay_ms=593, error_status=401, session_id="review", uuid="a")
        verdict = json.dumps({"verdict": "MINOR_FIX", "summary": "repair required"})
        done = dict(type="result", subtype="success", is_error=False, session_id="review", result=verdict)

        def parse(*records, driver="claude", truncated=False):
            return parse_cli_output_and_usage(
                "\n".join(map(json.dumps, records)), "", None, review=True, truncated=truncated,
                provider_type="cli", provider_name=driver, command=([driver, "--output-format", "stream-json"]
                                                                 if driver == "claude" else [driver]),
            )

        self.assertEqual(parse(retry, done), parse(done))
        self.assertEqual(parse(retry, retry | {"attempt": 2}, done).text, verdict)
        for stream in ((retry,), (done, retry), (retry, done, done), (retry, done, {"type": "usage"}),
                       (retry, done | {"session_id": "another"}), (retry, done | {"is_error": True}),
                       (retry, done | {"subtype": "error"}), (retry, {"type": "error"}, done),
                       (retry | {"subtype": "other"}, done), (retry | {"status": "failed"}, done),
                       (retry | {"attempt": 0}, done), (retry | {"summary": verdict}, done)):
            with self.subTest(stream=stream):
                self.assertNotEqual(parse(*stream).text, verdict)
        self.assertNotEqual(parse(retry, done, truncated=True).text, verdict)
        self.assertNotEqual(parse(retry, done, driver="codex").text, verdict)
        self.assertNotEqual(parse(retry, done, driver="wrapper").text, verdict)

    def test_cli_modes_are_idempotent_and_do_not_edit_prompts_or_wrappers(self):
        for template, expected in (
            ([r"C:\Apps\claude.exe", "-p", "--output-format=json"], ["--output-format=stream-json", "--verbose"]),
            (["agy", "--output-format", "json", "-p", "{prompt}"], ["--output-format", "stream-json", "-p", "{prompt}"]),
            (["gemini.cmd", "-o", "json", "-p", "."], ["-o", "stream-json", "-p", "."]),
            (["claude", "-p", "--verbose", "--output-format", "stream-json"], ["--verbose", "--output-format", "stream-json"]),
            (["codex", "exec", "-"], ["exec", "--json", "-"]),
            (["dsh", "--profile", "headless", "-"], ["--json", "--profile", "headless", "-"]),
            (["opencode", "run", "--model", "{opencode_model}"], ["run", "--format", "json", "--model", "{opencode_model}"]),
        ):
            with self.subTest(template=template):
                cmd = cli_runner._live_command(template.copy())
                self.assertEqual(cmd[-len(expected):], expected)
                self.assertEqual(cli_runner._live_command(cmd.copy()), cmd)
        for template in (
            ["python", "custom.py", "--output-format", "json"], ["codex", "login"],
            ["opencode", "auth"], ["claude", "config"], ["dsh", "models"],
            ["claude-dev", "-p", "--output-format", "json"],
            ["opencode", "run", "--format", "json", "--", "--format", "default"],
        ):
            self.assertEqual(cli_runner._live_command(template.copy()), template)
        cmd = cli_runner._live_command(["claude", "-p", "--", "--output-format", "json"])
        self.assertEqual(cmd[-3:], ["--", "--output-format", "json"])
        self.assertIn("stream-json", cmd[:-3])

    def test_gemini_body_only_after_last_tool_and_aggregate_usage_only_once(self):
        events = [
            dict(type="init", model="gemini", session_id="opaque"),
            dict(type="message", role="user", content="private"),
            dict(type="message", role="assistant", content="checking", delta=True),
            dict(type="tool_use", tool_name="read_file", parameters={"path": "private"}),
            dict(type="tool_result", status="success", output="private"),
            dict(type="message", role="assistant", content="fi", delta=True),
            dict(type="message", role="assistant", content="nal", delta=True),
            dict(type="result", status="success", stats=dict(input_tokens=40, cached=25, output_tokens=3,
                 models={"x": {"input_tokens": 40, "cached": 25, "output_tokens": 3}})),
        ]

        def parse(records, review):
            return parse_cli_output_and_usage("\n".join(map(json.dumps, records)), "", None,
                command=["gemini", "-o", "stream-json"], provider_type="cli", provider_name="gemini", review=review)

        for review in (False, True):
            result = parse(events, review)
            self.assertEqual((result.text, result.prompt_tokens, result.cached_tokens, result.completion_tokens),
                             ("final", 40, 25, 3))
            warning = {"type": "error", "severity": "warning", "message": "nonfatal"}
            self.assertEqual(parse(events[:2] + [warning] + events[2:], review).text, "final")
            for bad in (events[:-1], events + [events[-1]], [dict(type="result", status="error")],
                        events[:-1] + [dict(type="result", status="error")],
                        events[:5] + [events[-1]], events + [events[5]], events[:3] + [events[3], events[-1]]):
                with self.subTest(review=review, bad=bad[-1]):
                    self.assertFalse(parse(bad, review).text)
        display = "".join(render_line(json.dumps(event)) for event in events)
        self.assertIn("final", display)
        self.assertIn("> read_file", display)
        self.assertNotIn("private", display)
        self.assertNotIn("[done]", render_line('{"type":"result","status":"error"}'))

    def test_registered_drivers_keep_live_output_when_examples_change(self):
        from vibebaton.cli_registry import load_cli_registry

        checks = {
            "claude": ("--output-format", "stream-json", "--verbose"), "codex": ("--json",),
            "dsh": ("--json",), "gemini": ("--output-format", "stream-json"),
            "agy": ("--output-format", "stream-json"), "opencode": ("--format", "json"),
            "qwen": ("--output-format", "stream-json"), "aider": ("--stream",), "copilot": ("--stream=on",),
        }
        drivers = load_cli_registry()["drivers"]
        self.assertLessEqual(set(checks), {d["id"] for d in drivers})
        for driver in drivers:
            name = driver["id"]
            with self.subTest(driver=name):
                argv = cli_runner._live_command(driver["command_template"])
                for flag in checks[name]:
                    self.assertIn(flag, argv)
                self.assertEqual(cli_runner._live_command(argv), argv)

    def test_nested_messages_show_only_assistant_text_and_tool_names(self):
        for role, expected in (("assistant", "public\n"), ("user", ""), ("tool", "")):
            event = dict(type="message", message=dict(role=role, content=[
                dict(type="text", text="public"), dict(type="thinking", text="private")]))
            self.assertEqual(render_line(json.dumps(event)), expected)
        self.assertEqual(render_line('{"type":"tool_call","name":"read","arguments":{"x":"private"}}'), "> read\n")
        self.assertEqual(render_line('{"type":"tool_result","content":"private"}'), "")

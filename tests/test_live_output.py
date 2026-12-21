"""Live output of a running model call (Phase 26 M1): the tee, the engine wiring and the reader.

    cli_runner.run_provider_cli(..., live_file=path)   stdout is appended to ``path`` as it arrives
    engine._dispatch_provider                          names ``<run_dir>/live/<artifact_key>.log``
    live_output.render_line / read_chunk               readable text from a byte offset

Child processes are stand-ins started with ``sys.executable``; no model CLI runs. The stand-ins
wait for a file the test creates, so no case depends on how fast the machine is.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.process_tree_probe import require_process_tree_kill
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton import cli_runner, gate_log_io, live_output
from vibebaton.cli_runner import CLIResult, invoke_provider, run_provider_cli
from vibebaton.config import ProviderConfig
from vibebaton.live_output import LONG_LINE_NOTICE, read_chunk, render_line

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "live_output"
WAIT_SEC = 60.0


def jsonl(*events: object) -> str:
    return "".join(json.dumps(event) + "\n" for event in events)


def render_all(lines: list[str]) -> str:
    return "".join(render_line(line) for line in lines)


# --------------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------------

# Constructed from the event shapes written in the Phase 26 RFC ("可读整理"). These are NOT captured
# CLI output; the captured samples are the two fixture files loaded by RealSampleTests below.
CLAUDE_FINAL_SENTENCE = "The note says hello."
CLAUDE_EVENTS_FROM_SPEC: list[dict[str, Any]] = [
    {"type": "system", "subtype": "init", "session_id": "s-1", "tools": ["Read"], "model": "claude-test"},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "note.txt"}},
    ]}},
    {"type": "system", "subtype": "task_summary", "detail": "Reading note.txt"},
    {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "hello"},
    ]}},
    {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "The file holds one word."},
        {"type": "text", "text": CLAUDE_FINAL_SENTENCE},
    ]}},
    {"type": "result", "subtype": "success", "is_error": False, "result": CLAUDE_FINAL_SENTENCE,
     "usage": {"input_tokens": 10, "output_tokens": 5}},
]
AGY_DELTAS = ["The note ", "says ", "hello."]
AGY_EVENTS_FROM_SPEC: list[dict[str, Any]] = [
    {"event": "init", "init": {"conversation_id": "c-1", "model": "agy-test"}},
    {"event": "step_update", "step_update": {
        "step_type": "tool", "state": "ACTIVE", "tool_name": "read_file",
        "tool_info": {"parameters": {"path": "note.txt"}},
    }},
    {"event": "step_update", "step_update": {
        "step_type": "tool", "state": "DONE", "tool_name": "read_file",
        "tool_info": {"parameters": {"path": "note.txt"}},
    }},
    {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE"}},
    {"event": "step_update", "step_update": {
        "step_type": "agent_response", "state": "ACTIVE", "text_delta": AGY_DELTAS[0]}},
    {"event": "step_update", "step_update": {
        "step_type": "agent_response", "state": "ACTIVE", "text_delta": AGY_DELTAS[1]}},
    {"event": "step_update", "step_update": {
        "step_type": "agent_response", "state": "DONE", "text_delta": AGY_DELTAS[2]}},
    {"event": "result", "result": {"status": "SUCCESS", "response": "The note says hello.",
                                   "usage": {"input_tokens": 10, "output_tokens": 5}}},
]


class RenderLineTests(unittest.TestCase):
    def test_claude_rules_constructed_from_spec(self) -> None:
        rendered = render_all([json.dumps(event) for event in CLAUDE_EVENTS_FROM_SPEC])
        self.assertEqual(rendered, (
            '> Read {"file_path":"note.txt"}\n'
            "· Reading note.txt\n"
            "The note says hello.\n"
            "[done]\n"
        ))

    def test_claude_details_constructed_from_spec(self) -> None:
        def claude(event: dict[str, Any]) -> str:
            return render_line(json.dumps(event))

        long_input = {"command": "x" * 600}
        line = claude({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": long_input}]}})
        compact = json.dumps(long_input, separators=(",", ":"))
        self.assertEqual(line, f"> Bash {compact[:480]}\n")
        # Write / Edit tools summarize file path and line counts instead of dumping source JSON.
        self.assertEqual(
            claude({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Write", "input": {"file_path": "src/app.py", "content": "a\nb\nc\n"}}]}}),
            "> Write src/app.py (3 lines)\n",
        )
        self.assertEqual(
            claude({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "input": {
                    "file_path": "src/app.py", "old_string": "a\nb", "new_string": "a\nb\nc\nd"}}]}}),
            "> Edit src/app.py (-2/+4 lines)\n",
        )
        self.assertEqual(
            claude({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "MultiEdit", "input": {
                    "file_path": "src/app.py", "edits": [{"old_string": "a", "new_string": "b"}, {"old_string": "c", "new_string": "d"}]}}]}}),
            "> MultiEdit src/app.py (2 edits)\n",
        )
        # Non-ASCII input stays readable rather than escaped.
        self.assertEqual(
            claude({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": "笔记.txt"}}]}}),
            '> Read {"file_path":"笔记.txt"}\n',
        )
        # Blocks are shown in order; a text block may span lines.
        self.assertEqual(
            claude({"type": "assistant", "message": {"content": [
                {"type": "text", "text": "First.\nSecond."},
                {"type": "tool_use", "name": "Glob", "input": {}},
                {"type": "server_tool_use", "name": "hidden"},
            ]}}),
            "First.\nSecond.\n> Glob {}\n",
        )
        self.assertEqual(claude({"type": "result", "is_error": True, "result": "E" * 600}), f"[error] {'E' * 500}\n")
        self.assertEqual(claude({"type": "result", "is_error": False, "result": "ignored"}), "[done]\n")
        self.assertEqual(claude({"type": "result"}), "[done]\n")
        for hidden in (
            {"type": "system", "subtype": "init", "detail": "not a summary"},
            {"type": "system", "subtype": "task_summary", "detail": ""},
            {"type": "system", "subtype": "task_summary"},
            {"type": "user", "message": {"content": [{"type": "text", "text": "tool output"}]}, "text": "no"},
            {"type": "rate_limit_event", "message": "rate limit info is not model output"},
        ):
            with self.subTest(hidden=hidden):
                self.assertEqual(claude(hidden), "")

    def test_agy_rules_constructed_from_spec(self) -> None:
        rendered = render_all([json.dumps(event) for event in AGY_EVENTS_FROM_SPEC])
        self.assertEqual(rendered, (
            '> read_file {"path":"note.txt"}\n'
            "The note says hello.\n"
            "[done]\n"
        ))
        self.assertFalse(rendered.startswith("\n"))
        sentence = rendered.splitlines()[1]
        self.assertEqual(sentence, "".join(AGY_DELTAS))

    def test_agy_details_constructed_from_spec(self) -> None:
        def step(**fields: Any) -> str:
            return render_line(json.dumps({"event": "step_update", "step_update": fields}))

        # A delta never ends the line by itself; only DONE does.
        self.assertEqual(step(step_type="agent_response", state="ACTIVE", text_delta="half"), "half")
        self.assertEqual(step(step_type="agent_response", state="DONE", text_delta="end"), "end\n")
        self.assertEqual(step(step_type="agent_response", state="DONE", text_delta="end\n"), "end\n")
        self.assertEqual(step(step_type="agent_response", state="DONE", text_delta=""), "\n")
        self.assertEqual(step(step_type="agent_response", state="DONE"), "")
        params = {"path": "p" * 300, "content": "line1\nline2\n"}
        self.assertEqual(
            step(step_type="tool", state="ACTIVE", tool_name="write_file", tool_info={"parameters": params}),
            f"> write_file {'p' * 300} (2 lines)\n",
        )
        long_grep = {"query": "q" * 600}
        compact_grep = json.dumps(long_grep, separators=(",", ":"))
        self.assertEqual(
            step(step_type="tool", state="ACTIVE", tool_name="grep_search", tool_info={"parameters": long_grep}),
            f"> grep_search {compact_grep[:480]}\n",
        )
        for state in ("DONE", "PENDING", "ERROR", None):
            with self.subTest(state=state):
                self.assertEqual(
                    step(step_type="tool", state=state, tool_name="write_file", tool_info={"parameters": {}}), "")
        self.assertEqual(step(step_type="planning", state="ACTIVE", text_delta="not a reply"), "")
        self.assertEqual(render_line(json.dumps({"event": "init", "init": {"text": "hidden"}, "text": "hidden"})), "")
        self.assertEqual(render_line(json.dumps({"event": "result", "result": {"status": "SUCCESS"}})), "[done]\n")
        self.assertEqual(render_line(json.dumps({"event": "result", "result": {"status": "MAX_TURNS"}})),
                         "[error] MAX_TURNS\n")

    def test_codex_rules(self) -> None:
        def codex(kind: str, **fields: Any) -> str:
            return render_line(json.dumps({"type": kind, **fields}))

        def item(kind: str, **fields: Any) -> str:
            return codex(kind, item=fields)

        cases = {
            "command start": (item("item.started", type="command_execution", command="pytest -q"), "> pytest -q\n"),
            "long command": (item("item.started", type="command_execution", command="c" * 400), f"> {'c' * 300}\n"),
            "agent message": (item("item.completed", type="agent_message", text="Done.\nTwo lines."),
                              "Done.\nTwo lines.\n"),
            "reasoning": (item("item.completed", type="reasoning", text="r" * 400), f"· {'r' * 300}\n"),
            "non-zero exit": (item("item.completed", type="command_execution", command="pytest", exit_code=2),
                              "  exit 2\n"),
            "negative exit": (item("item.completed", type="command_execution", exit_code=-9), "  exit -9\n"),
            "zero exit": (item("item.completed", type="command_execution", command="pytest", exit_code=0), ""),
            "no exit code": (item("item.completed", type="command_execution", command="pytest"), ""),
            "file change": (item("item.completed", type="file_change", changes=[
                {"path": "src/a.py", "kind": "update"}, {"path": "src/b.py", "kind": "add"}]),
                "> edit src/a.py, src/b.py\n"),
            "mcp tool": (item("item.completed", type="mcp_tool_call", server="docs", tool="search"), "> docs.search\n"),
            "web search": (item("item.completed", type="web_search", query="python tee stdout"),
                           "> search python tee stdout\n"),
            "error item": (item("item.completed", type="error", message="m" * 600), f"[error] {'m' * 500}\n"),
            "top-level error": (codex("error", message="stream disconnected"), "[error] stream disconnected\n"),
            "turn failed": (codex("turn.failed", error={"message": "boom"}), "[failed]\n"),
            "thread started": (codex("thread.started", thread_id="t-1", text="hidden"), ""),
            "turn started": (codex("turn.started"), ""),
            "turn completed": (codex("turn.completed", usage={"input_tokens": 1, "output_tokens": 2}), ""),
            "item updated": (item("item.updated", type="agent_message", text="partial"), ""),
            "started message": (item("item.started", type="agent_message", text="not yet"), ""),
            "completed command start": (item("item.started", type="reasoning", text="hidden"), ""),
            "unknown item": (item("item.completed", type="todo_list", text="hidden"), ""),
        }
        for name, (rendered, expected) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(rendered, expected)

    def test_codex_benign_config_warnings_are_filtered_without_hiding_real_errors(self) -> None:
        warnings = (
            "Codex is ignoring 1 unrecognized configuration setting. Check for typos or deprecated settings.\n"
            "  user (C:\\Users\\A\\.codex\\config.toml): `computer_use.windows.always_allowed_app_ids` is ignored.",
            "Codex is ignoring 2 unrecognized configuration settings. Check for typos or deprecated settings.",
        )
        for msg in warnings:
            with self.subTest(msg=msg):
                self.assertEqual(render_line(json.dumps({"type": "error", "message": msg})), "")

        self.assertEqual(
            render_line(json.dumps({"type": "error", "message": "stream disconnected"})),
            "[error] stream disconnected\n",
        )

    def test_opencode_progress_renders_full_activity(self) -> None:
        def render(kind, **fields):
            return render_line(json.dumps({"type": kind, **fields}))

        self.assertEqual(render("text", part={"type": "text", "text": "ok"}), "ok\n")
        self.assertEqual(render("text", part={"text": "x" * 2010}), "x" * 2010 + "\n")
        self.assertEqual(render("text", text="legacy"), "legacy\n")
        self.assertEqual(render("reasoning", part={"type": "reasoning", "text": "thinking step"}),
                         "· thinking step\n")
        state = {"status": "completed", "input": {"command": "ls"}, "output": "output text"}
        self.assertEqual(render("tool_use", part={"type": "tool", "tool": "read", "state": state}),
                         '> read [completed] {"command":"ls"}\noutput text\n')
        self.assertEqual(render("tool_use", part={"tool": "shell", "state": {"status": "error", "error": "boom"}}),
                         "> shell [error]\n[error] boom\n")
        self.assertEqual(render("tool_use", part={"tool": "shell", "state": {"status": "error"}}),
                         "> shell [error]\n")
        self.assertEqual(render("error", error={"name": "APIError", "data": {"message": "rate limit"}}),
                         "[error] APIError: rate limit\n")
        self.assertEqual(render("error", error={"name": "APIError", "data": {"headers": "private"}}),
                         "[error] APIError\n")
        self.assertEqual(render("background_wait", jobs=[{"title": "build"}, {"title": "test"}]),
                         "[waiting] background jobs (2): build, test\n")
        self.assertEqual(render("background_wait", jobs=[{"kind": "shell"}, {"kind": "shell"}]),
                         "[waiting] background jobs: 2\n")
        self.assertEqual(render("step_finish", part={"tokens": {"input": 42}}), "")
        for bad in (None, 123, [], {}, {"tool": 5}, {"tool": "read", "state": []}):
            with self.subTest(bad=bad):
                self.assertEqual(render("tool_use", part=bad), "")
                self.assertEqual(render("text", part=bad), "")
                self.assertEqual(render("background_wait", jobs=bad), "")

    def test_each_event_belongs_to_one_tool(self) -> None:
        # A top-level error is Codex's, so its message carries the marker instead of the generic rule.
        self.assertEqual(render_line('{"type":"error","message":"quota exceeded"}'), "[error] quota exceeded\n")
        self.assertEqual(render_line('{"type":"error"}'), "")
        # An unrecognised event falls through: the generic rule shows its text.
        self.assertEqual(render_line('{"type":"message","text":"plain words"}'), "plain words\n")
        self.assertEqual(render_line('{"type":"stream_event","delta":"x","content":"shown first"}'), "shown first\n")
        self.assertEqual(render_line('{"type":"tool_call","name":"no text field"}'), "")
        # AGY is decided first, by "event".
        self.assertEqual(render_line('{"event":"result","type":"assistant","result":{"status":"SUCCESS"}}'), "[done]\n")
        self.assertEqual(render_line('{"event":"other","text":"generic"}'), "generic\n")
        self.assertEqual(render_line('{"event":["init"],"type":["error"],"message":"generic"}'), "generic\n")

    def test_generic_rule_takes_the_first_string_field(self) -> None:
        self.assertEqual(render_line('{"delta":"d","content":"c","message":"m","text":"t"}'), "t\n")
        self.assertEqual(render_line('{"delta":"d","content":"c","message":"m"}'), "m\n")
        self.assertEqual(render_line('{"delta":"d","content":"c","message":{"text":"nested"}}'), "c\n")
        self.assertEqual(render_line('{"delta":"d","text":null}'), "d\n")
        self.assertEqual(render_line(json.dumps({"text": "t" * 2500})), "t" * 2000 + "\n")
        self.assertEqual(render_line('{"usage":{"input_tokens":1}}'), "")
        self.assertEqual(render_line("{}"), "")

    def test_plain_lines_are_kept_and_other_json_is_dropped(self) -> None:
        self.assertEqual(render_line("Working on it..."), "Working on it...\n")
        self.assertEqual(render_line("{not json"), "{not json\n")
        self.assertEqual(render_line(""), "\n")
        self.assertEqual(render_line("p" * 2500), "p" * 2000 + "\n")
        for line in ("[1, 2, 3]", "[]", "42", "-1.5e3", "true", "null", '"a JSON string"'):
            with self.subTest(line=line):
                self.assertEqual(render_line(line), "")

    def test_wrong_field_types_never_raise(self) -> None:
        wrong: list[Any] = [None, 7, 1.5, True, "text", ["list"], {"k": "v"}, [], {}]
        events: list[dict[str, Any]] = []
        for value in wrong:
            events += [
                {"type": "assistant", "message": value},
                {"type": "assistant", "message": {"content": value}},
                {"type": "assistant", "message": {"content": [value]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": value}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": value, "input": value}]}},
                {"type": "assistant", "message": {"content": [{"type": value}]}},
                {"type": "system", "subtype": "task_summary", "detail": value},
                {"type": "system", "subtype": value, "detail": "d"},
                {"type": "result", "is_error": True, "result": value},
                {"type": "result", "is_error": value},
                {"type": value, "text": value},
                {"event": "step_update", "step_update": value},
                {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": value}},
                {"event": "step_update", "step_update": {"step_type": "agent_response", "state": value, "text_delta": "d"}},
                {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": value}},
                {"event": "step_update", "step_update": {
                    "step_type": "tool", "state": "ACTIVE", "tool_name": "t", "tool_info": value}},
                {"event": "step_update", "step_update": {"step_type": value, "state": value}},
                {"event": "result", "result": value},
                {"event": "result", "result": {"status": value}},
                {"event": "init", "init": value},
                {"event": value, "type": value},
                {"type": "item.started", "item": value},
                {"type": "item.started", "item": {"type": "command_execution", "command": value}},
                {"type": "item.completed", "item": value},
                {"type": "item.completed", "item": {"type": value}},
                {"type": "item.completed", "item": {"type": "agent_message", "text": value}},
                {"type": "item.completed", "item": {"type": "reasoning", "text": value}},
                {"type": "item.completed", "item": {"type": "command_execution", "exit_code": value}},
                {"type": "item.completed", "item": {"type": "file_change", "changes": value}},
                {"type": "item.completed", "item": {"type": "file_change", "changes": [value, {"path": value}]}},
                {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": value, "tool": "t"}},
                {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "s", "tool": value}},
                {"type": "item.completed", "item": {"type": "web_search", "query": value}},
                {"type": "item.completed", "item": {"type": "error", "message": value}},
                {"type": "error", "message": value},
                {"type": "turn.failed", "error": value},
                {"text": value, "message": value, "content": value, "delta": value},
            ]
        for event in events:
            with self.subTest(event=event):
                self.assertIsInstance(render_line(json.dumps(event)), str)

        # The named cases of the acceptance list show nothing at all.
        for event in (
            {"type": "assistant", "message": {"content": "not a list"}},
            {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": 5}},
            {"event": "step_update", "step_update": "not an object"},
            {"type": "item.completed", "item": {"type": "command_execution", "exit_code": True}},
            {"type": "item.completed", "item": {"type": "command_execution", "exit_code": "1"}},
            {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": 3}, "x"]}},
            {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "t"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read"}]}},
        ):
            with self.subTest(silent=event):
                self.assertEqual(render_line(json.dumps(event)), "")

    def test_modules_stay_pure(self) -> None:
        tree = ast.parse(Path(live_output.__file__).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module or "")
                imported.update(alias.name for alias in node.names)
        self.assertFalse({name for name in imported if "subprocess" in name or "web_server" in name}, imported)
        self.assertEqual(live_output.MAX_LIVE_OUTPUT_BYTES, 16 * 1024 * 1024)
        self.assertEqual(live_output.READ_WINDOW_BYTES, 256 * 1024)
        self.assertEqual(cli_runner.MAX_LIVE_OUTPUT_BYTES, live_output.MAX_LIVE_OUTPUT_BYTES)


class RealSampleTests(unittest.TestCase):
    """Acceptance 3, first bullet: the two samples captured from the real CLIs on the owner's machine.

    The samples are not part of every checkout. Each case skips while its file is absent and runs
    unchanged once the file is copied to ``tests/fixtures/live_output/``.
    """

    def sample(self, name: str) -> list[str]:
        path = FIXTURES / name
        if not path.is_file():
            self.skipTest(
                f"real CLI sample tests/fixtures/live_output/{name} is not in this checkout; "
                "copy it from the owner's machine"
            )
        # splitlines also takes the CRLF endings a Windows checkout may give the file.
        return [line for line in path.read_bytes().decode("utf-8").splitlines() if line.strip()]

    def test_claude_stream_sample(self) -> None:
        lines = self.sample("claude_stream.jsonl")
        texts = [
            block["text"]
            for event in map(json.loads, lines) if event.get("type") == "assistant"
            for block in event["message"]["content"] if block.get("type") == "text"
        ]
        self.assertTrue(texts, "the sample holds no assistant text")
        rendered = render_all(lines)
        shown = rendered.splitlines()
        self.assertEqual(len(shown), 4, shown)
        self.assertTrue(shown[0].startswith("> Read "), shown[0])
        self.assertEqual(shown[1], "· Reading note.txt")
        self.assertEqual(shown[2], texts[-1])
        self.assertEqual(shown[3], "[done]")
        self.assertTrue(rendered.endswith("[done]\n"))

    def test_agy_stream_sample(self) -> None:
        lines = self.sample("agy_stream.jsonl")
        deltas = [
            event["step_update"]["text_delta"]
            for event in map(json.loads, lines)
            if event.get("event") == "step_update" and isinstance(event["step_update"].get("text_delta"), str)
        ]
        self.assertGreater(len(deltas), 1, "the sample's reply does not arrive in several deltas")
        sentence = "".join(deltas).rstrip("\n")
        self.assertNotIn("\n", sentence)
        rendered = render_all(lines)
        self.assertFalse(rendered.startswith("\n"), "the reply starts with an empty line")
        shown = rendered.splitlines()
        self.assertEqual(len(shown), 3, shown)
        self.assertTrue(shown[0].startswith("> read_file "), shown[0])
        self.assertEqual(shown[1], sentence)
        self.assertEqual(shown[2], "[done]")


# --------------------------------------------------------------------------------------------
# Reading from an offset
# --------------------------------------------------------------------------------------------

class ReadChunkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "live" / "call.log"
        self.path.parent.mkdir()

    def write(self, data: bytes) -> None:
        self.path.write_bytes(data)

    def read(self, offset: int = 0, *, finished: bool = False, raw: bool = False, **kwargs: Any) -> dict[str, Any]:
        chunk = read_chunk(self.path, offset, finished=finished, raw=raw, **kwargs)
        self.assertEqual(set(chunk), {"available", "offset", "text", "eof", "reset", "capped"})
        return chunk

    def read_all(self, *, finished: bool, raw: bool = False, limit: int, max_reads: int = 10_000) -> str:
        """Follow the returned offsets until eof, the way a polling client does."""
        text, offset = "", 0
        for _ in range(max_reads):
            chunk = self.read(offset, finished=finished, raw=raw, limit=limit)
            self.assertTrue(chunk["available"])
            self.assertGreaterEqual(chunk["offset"], offset)
            text += chunk["text"]
            if chunk["eof"]:
                return text
            self.assertGreater(chunk["offset"], offset, "a read that is not at the end must move forward")
            offset = chunk["offset"]
        raise AssertionError(f"no eof after {max_reads} reads")

    def test_partial_last_line_waits_until_the_call_finished(self) -> None:
        self.write(b"one\ntwo\nthr")
        chunk = self.read()
        self.assertEqual(chunk, {"available": True, "offset": 8, "text": "one\ntwo\n", "eof": False,
                                 "reset": False, "capped": False})
        # The next read starts at the head of the partial line and still holds it back.
        self.assertEqual(self.read(8), {**chunk, "text": ""})
        with self.path.open("ab") as stream:
            stream.write(b"ee\nfo")
        self.assertEqual(self.read(8)["text"], "three\n")
        self.assertEqual(self.read(8)["offset"], 14)
        done = self.read(14, finished=True)
        self.assertEqual((done["text"], done["offset"], done["eof"]), ("fo\n", 16, True))
        whole = self.read(0, finished=True)
        self.assertEqual((whole["text"], whole["offset"], whole["eof"]), ("one\ntwo\nthree\nfo\n", 16, True))

    def test_empty_file_and_a_running_file_with_only_a_partial_line(self) -> None:
        self.write(b"")
        for finished in (False, True):
            with self.subTest(finished=finished):
                self.assertEqual(self.read(finished=finished), {
                    "available": True, "offset": 0, "text": "", "eof": True, "reset": False, "capped": False})
        self.write(b'{"type":"item.completed","item":{"type":"agent_mess')
        self.assertEqual(self.read(), {
            "available": True, "offset": 0, "text": "", "eof": False, "reset": False, "capped": False})
        self.assertEqual(self.read(finished=True)["offset"], self.path.stat().st_size)

    def test_a_multibyte_character_on_the_window_edge_is_not_split(self) -> None:
        first, second = "ab\n", "你好，世界\n"
        self.write((first + second).encode("utf-8"))
        # The window ends inside the first three-byte character of the second line.
        chunk = self.read(limit=len(first) + 1)
        self.assertEqual((chunk["text"], chunk["offset"]), (first, len(first)))
        text = self.read_all(finished=True, limit=len(second.encode("utf-8")))
        self.assertEqual(text, first + second)
        self.assertNotIn("�", text)
        # Invalid bytes are replaced, never raised.
        self.write(b"ok\n\xff\xfe broken\n")
        self.assertEqual(self.read()["text"], "ok\n�� broken\n")

    def test_offset_past_the_end_restarts_from_zero(self) -> None:
        self.write(b"new call\n")
        chunk = self.read(5_000)
        self.assertEqual(chunk, {"available": True, "offset": 9, "text": "new call\n", "eof": True,
                                 "reset": True, "capped": False})
        self.assertFalse(self.read(9)["reset"])
        # Still at 0 with nothing shown when the new file has no complete line yet.
        self.write(b"par")
        self.assertEqual(self.read(5_000), {"available": True, "offset": 0, "text": "", "eof": False,
                                            "reset": True, "capped": False})

    def test_a_line_longer_than_the_window_is_skipped_once(self) -> None:
        long_line = b"x" * 100 + b"\n"
        self.write(b"short\n" + long_line + b"after\n")
        first = self.read(limit=16)
        self.assertEqual((first["text"], first["offset"]), ("short\n", 6))
        skipped = self.read(6, limit=16)
        self.assertEqual((skipped["text"], skipped["offset"], skipped["eof"]),
                         (LONG_LINE_NOTICE, 6 + len(long_line), False))
        self.assertEqual(LONG_LINE_NOTICE, "[line longer than 256 KiB skipped]\n")
        rest = self.read(skipped["offset"], limit=16)
        self.assertEqual((rest["text"], rest["offset"], rest["eof"]), ("after\n", 6 + len(long_line) + 6, True))
        self.assertEqual(self.read_all(finished=False, limit=16), "short\n" + LONG_LINE_NOTICE + "after\n")

    def test_an_unfinished_long_line_waits_while_the_call_runs(self) -> None:
        self.write(b"head\n" + b"y" * 200)
        self.assertEqual(self.read(limit=16)["offset"], 5)
        waiting = self.read(5, limit=16)
        self.assertEqual(waiting, {"available": True, "offset": 5, "text": "", "eof": False,
                                   "reset": False, "capped": False})
        done = self.read(5, limit=16, finished=True)
        self.assertEqual((done["text"], done["offset"], done["eof"]), (LONG_LINE_NOTICE, 205, True))
        # Once the line ends, the reader moves past it.
        with self.path.open("ab") as stream:
            stream.write(b"\ntail\n")
        moved = self.read(5, limit=16)
        self.assertEqual((moved["text"], moved["offset"]), (LONG_LINE_NOTICE, 206))
        self.assertEqual(self.read(206, limit=16)["text"], "tail\n")

    def test_default_window_is_256_kib(self) -> None:
        line = b"z" * 1023 + b"\n"
        self.write(line * 300)  # 300 KiB of complete lines
        chunk = self.read()
        self.assertEqual(chunk["offset"], 262_144)
        self.assertEqual(len(chunk["text"]), 262_144)
        self.assertFalse(chunk["eof"])
        self.assertEqual(self.read(chunk["offset"])["offset"], 300 * 1024)

    def test_raw_mode_and_crlf(self) -> None:
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": "Hello"}}
        data = json.dumps(event).encode() + b"\r\nplain text\r\n" + b"w" * 2500 + b"\n"
        self.write(data)
        rendered = self.read()
        self.assertEqual(rendered["text"], "Hello\nplain text\n" + "w" * 2000 + "\n")
        raw = self.read(raw=True)
        self.assertEqual(raw["text"], json.dumps(event) + "\nplain text\n" + "w" * 2000 + "\n")
        self.assertNotIn("\r", rendered["text"] + raw["text"])
        self.assertEqual(raw["offset"], rendered["offset"])
        self.assertEqual(raw["offset"], len(data))

    def test_following_offsets_gives_the_same_text_as_one_read(self) -> None:
        events = [json.dumps(event) for event in CLAUDE_EVENTS_FROM_SPEC + AGY_EVENTS_FROM_SPEC]
        lines = events + ["plain line", "带中文的一行", json.dumps({"text": "generic"}), "last line without newline"]
        data = "\r\n".join(lines).encode("utf-8")
        self.write(data)
        longest = max(len(line.encode("utf-8")) for line in lines) + 2
        for raw in (False, True):
            whole = self.read(finished=True, raw=raw, limit=len(data) + 1)
            self.assertTrue(whole["eof"])
            self.assertEqual(whole["offset"], len(data))
            for limit in (longest, longest + 7, 4096):
                with self.subTest(raw=raw, limit=limit):
                    self.assertEqual(self.read_all(finished=True, raw=raw, limit=limit), whole["text"])
        rendered = self.read(finished=True, limit=len(data) + 1)["text"]
        self.assertIn("The note says hello.\n[done]\n", rendered)
        self.assertTrue(rendered.endswith("generic\nlast line without newline\n"))

    def test_capped_follows_the_file_size(self) -> None:
        self.write(b"12345\n")
        with patch.object(live_output, "MAX_LIVE_OUTPUT_BYTES", 6):
            self.assertTrue(self.read()["capped"])
        with patch.object(live_output, "MAX_LIVE_OUTPUT_BYTES", 7):
            self.assertFalse(self.read()["capped"])

    def test_unreadable_files_are_unavailable(self) -> None:
        unavailable = {"available": False, "offset": 12, "text": "", "eof": True, "reset": False, "capped": False}
        self.assertEqual(self.read(12), unavailable)  # no file
        self.write(b"content\n")
        try:
            os.link(self.path, self.root / "second-name.log")
        except OSError:
            pass  # a file system without hard links; the API test names the skip
        else:
            self.assertEqual(self.read(12), unavailable)  # two names for one file
            (self.root / "second-name.log").unlink()
        self.assertTrue(self.read()["available"])
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(self.read(12), unavailable)  # a directory
        self.path.rmdir()
        target = self.root / "elsewhere.log"
        target.write_bytes(b"secret\n")
        try:
            self.path.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"this system cannot create a symbolic link: {exc}")
        self.assertEqual(self.read(12), unavailable)  # never follows a link


# --------------------------------------------------------------------------------------------
# The tee in run_provider_cli
# --------------------------------------------------------------------------------------------

# A stand-in CLI: reads the prompt, prints two lines, reports that it did, then waits for the test
# to create the "gate" file before it prints the rest. It gives up by itself after two minutes.
PAUSING_CHILD = r"""
import os, sys, time
from pathlib import Path
sys.stdin.read()
out = sys.stdout.buffer
out.write(b"first line\nsecond line\n")
out.flush()
sys.stderr.write("STDERR-MARKER progress note\n")
sys.stderr.flush()
Path(os.environ["LIVE_TEST_READY"]).touch()
gate = Path(os.environ["LIVE_TEST_GATE"])
deadline = time.monotonic() + 120
while not gate.exists():
    if time.monotonic() > deadline:
        sys.exit(3)
    time.sleep(0.02)
out.write(os.environ.get("LIVE_TEST_TAIL", "third line\n").encode("utf-8"))
out.flush()
sys.exit(int(os.environ.get("LIVE_TEST_EXIT", "0")))
"""

CODEX_STREAM = jsonl(
    {"type": "thread.started", "thread_id": "t-1"},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "All done."}},
    {"type": "turn.completed", "usage": {"input_tokens": 1200, "cached_input_tokens": 200, "output_tokens": 300}},
)
PRICING = {"stand-in": {"input_per_1m": 2.0, "output_per_1m": 3.0, "cached_input_per_1m": 0.4}}


def printing_child(stdout: bytes, *, stderr: bytes = b"", exit_code: int = 0) -> list[str]:
    """A stand-in CLI that prints fixed bytes and exits."""
    script = (
        "import sys\nsys.stdin.read()\n"
        f"sys.stderr.buffer.write({stderr!r})\nsys.stderr.flush()\n"
        f"sys.stdout.buffer.write({stdout!r})\nsys.stdout.flush()\nsys.exit({exit_code})"
    )
    return [sys.executable, "-c", script]


class _SkewedClock:
    """``time`` for cli_runner alone: the test moves the runner's clock forward without waiting."""

    def __init__(self) -> None:
        self.skew = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.skew

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class _FailingLiveFile:
    """A live file whose second write fails, like a disk that fills up."""

    def __init__(self, real: Any, *, max_writes: int = 4) -> None:
        self.real, self.writes, self.max_writes, self.closed = real, 0, max_writes, False

    def fileno(self) -> int:
        return self.real.fileno()

    def write(self, data: bytes) -> int:
        self.writes += 1
        if self.writes > self.max_writes:
            raise AssertionError(f"the tee kept writing after its failure ({self.writes} writes)")
        if self.writes >= 2:
            raise OSError(28, "No space left on device")
        return self.real.write(data)

    def flush(self) -> None:
        self.real.flush()

    def close(self) -> None:
        self.closed = True
        self.real.close()


class LiveTeeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, {"VIBEBATON_DISABLE_PRICING_SYNC": "1"}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.live = self.root / "run" / "live" / "T1_exec_1.log"
        self.ready, self.gate = self.root / "ready", self.root / "gate"

    def pausing_provider(self, **env: str) -> ProviderConfig:
        return ProviderConfig(
            name="stand_in", command=[sys.executable, "-c", PAUSING_CHILD], prompt_via="stdin",
            env={"LIVE_TEST_READY": str(self.ready), "LIVE_TEST_GATE": str(self.gate), **env},
        )

    async def run_cli(self, provider: ProviderConfig, **kwargs: Any) -> CLIResult:
        return await run_provider_cli(
            provider, model="stand-in", prompt="Do the work", workdir=self.root,
            prompt_file=self.root / "prompt.md", output_file=self.root / "output.json", **kwargs,
        )

    async def wait_for(self, condition: Any, what: str, call: asyncio.Task[CLIResult]) -> None:
        deadline = time.monotonic() + WAIT_SEC
        while not condition():
            if call.done():
                self.fail(f"the call ended while waiting for {what}: {call.result()}")
            if time.monotonic() > deadline:
                self.fail(f"timed out waiting for {what}")
            await asyncio.sleep(0.02)

    @staticmethod
    def comparable(result: CLIResult) -> CLIResult:
        return dataclasses.replace(result, duration_sec=0.0)

    async def test_lines_reach_the_file_before_the_child_exits(self) -> None:
        call = asyncio.create_task(self.run_cli(self.pausing_provider(), live_file=self.live))
        try:
            await self.wait_for(self.ready.exists, "the child's first lines", call)
            await self.wait_for(
                lambda: self.live.is_file() and self.live.read_bytes() == b"first line\nsecond line\n",
                "the first lines in the live file", call,
            )
            # The child cannot have exited: it is still waiting for the gate file.
            self.assertFalse(call.done())
            # A second process can read the file while the runner holds it open for appending.
            chunk = read_chunk(self.live, 0, finished=False, raw=False)
            self.assertEqual((chunk["text"], chunk["offset"]), ("first line\nsecond line\n", 23))
        finally:
            self.gate.touch()
        result = await asyncio.wait_for(call, WAIT_SEC)
        self.assertEqual((result.status, result.exit_code), ("ok", 0))
        self.assertEqual(result.stdout, "first line\nsecond line\nthird line\n")
        self.assertEqual(self.live.read_bytes(), result.stdout.encode("utf-8"))

    async def test_result_is_the_same_with_and_without_the_tee(self) -> None:
        provider = ProviderConfig(
            name="codex_stand_in", type="codex", prompt_via="stdin", model_pricing=PRICING,
            command=printing_child(CODEX_STREAM.encode("utf-8"), stderr=b"warming up\n"),
        )
        plain = await self.run_cli(provider)
        teed = await self.run_cli(provider, live_file=self.live)
        self.assertEqual(self.comparable(teed), self.comparable(plain))
        self.assertEqual((plain.status, plain.exit_code, plain.text), ("ok", 0, "All done."))
        self.assertEqual((plain.prompt_tokens, plain.completion_tokens, plain.cached_tokens), (1200, 300, 200))
        self.assertIsNotNone(plain.cost_usd)
        self.assertEqual(self.live.read_bytes(), CODEX_STREAM.encode("utf-8"))

    async def test_rate_limit_classification_is_the_same(self) -> None:
        for stdout, stderr in (
            (b"Error: rate limit exceeded, retry after 30 seconds\n", b""),
            (b"partial answer\n", b"429 Too Many Requests\n"),
        ):
            with self.subTest(stdout=stdout):
                provider = ProviderConfig(
                    name="limited", prompt_via="stdin", command=printing_child(stdout, stderr=stderr, exit_code=1),
                )
                plain = await self.run_cli(provider)
                teed = await self.run_cli(provider, live_file=self.live)
                self.assertEqual(plain.status, "rate_limited")
                self.assertEqual(self.comparable(teed), self.comparable(plain))
                self.assertEqual(self.live.read_bytes(), stdout)
                self.live.unlink()
        # A failing call that never mentions a limit stays a plain error in both cases.
        provider = ProviderConfig(name="failing", prompt_via="stdin", command=printing_child(b"boom\n", exit_code=2))
        plain = await self.run_cli(provider)
        teed = await self.run_cli(provider, live_file=self.live)
        self.assertEqual((plain.status, plain.exit_code), ("error", 2))
        self.assertEqual(self.comparable(teed), self.comparable(plain))

    async def test_parent_directory_that_cannot_be_created_is_ignored(self) -> None:
        provider = ProviderConfig(name="stand_in", prompt_via="stdin", command=printing_child(b"answer\n"))
        plain = await self.run_cli(provider)
        blocker = self.root / "blocker"
        blocker.write_text("a file where the directory should be", encoding="utf-8")
        for live in (blocker / "live" / "call.log", blocker / "call.log"):
            with self.subTest(live=live):
                teed = await self.run_cli(provider, live_file=live)
                self.assertEqual(self.comparable(teed), self.comparable(plain))
        self.assertEqual(blocker.read_text(encoding="utf-8"), "a file where the directory should be")

    async def test_path_that_cannot_be_opened_is_ignored(self) -> None:
        provider = ProviderConfig(name="stand_in", prompt_via="stdin", command=printing_child(b"answer\n"))
        plain = await self.run_cli(provider)
        self.live.mkdir(parents=True)  # a directory where the file should be
        teed = await self.run_cli(provider, live_file=self.live)
        self.assertEqual(self.comparable(teed), self.comparable(plain))
        self.assertEqual(list(self.live.iterdir()), [])
        self.live.rmdir()
        # A file with a second name is refused the same way and left untouched.
        self.live.write_bytes(b"other content\n")
        try:
            os.link(self.live, self.root / "second-name.log")
        except OSError as exc:
            self.skipTest(f"this file system cannot create a hard link: {exc}")
        teed = await self.run_cli(provider, live_file=self.live)
        self.assertEqual(self.comparable(teed), self.comparable(plain))
        self.assertEqual(self.live.read_bytes(), b"other content\n")

    async def test_write_that_starts_failing_is_ignored(self) -> None:
        # Four pipe reads at least: the runner reads 4096 bytes at a time.
        output = b"".join(b"%07d\n" % number for number in range(2048))
        provider = ProviderConfig(name="stand_in", prompt_via="stdin", command=printing_child(output))
        plain = await self.run_cli(provider)
        opened: list[_FailingLiveFile] = []

        def failing_open(path: Path, mode: str) -> _FailingLiveFile:
            opened.append(_FailingLiveFile(gate_log_io.open_gate_log(path, mode)))
            return opened[-1]

        with patch.object(cli_runner, "open_gate_log", side_effect=failing_open):
            teed = await self.run_cli(provider, live_file=self.live)
        self.assertEqual(self.comparable(teed), self.comparable(plain))
        self.assertEqual(teed.stdout.encode("utf-8"), output)
        self.assertEqual(len(opened), 1)
        # One good write, the failing one, and nothing after it.
        self.assertEqual(opened[0].writes, 2)
        self.assertTrue(opened[0].closed)
        self.assertTrue(output.startswith(self.live.read_bytes()))
        self.assertLess(self.live.stat().st_size, len(output))

    async def test_file_stops_at_the_limit_and_the_result_stays_complete(self) -> None:
        output = b"".join(b"%07d\n" % number for number in range(2048))
        provider = ProviderConfig(name="stand_in", prompt_via="stdin", command=printing_child(output))
        plain = await self.run_cli(provider)
        with patch.object(cli_runner, "MAX_LIVE_OUTPUT_BYTES", 5000):
            teed = await self.run_cli(provider, live_file=self.live)
        self.assertEqual(self.comparable(teed), self.comparable(plain))
        self.assertEqual(teed.stdout.encode("utf-8"), output)
        self.assertEqual(self.live.read_bytes(), output[:5000])

    async def test_limit_counts_what_the_file_already_holds(self) -> None:
        self.live.parent.mkdir(parents=True)
        self.live.write_bytes(b"s" * 4000)  # left by an earlier call the engine could not delete
        provider = ProviderConfig(name="stand_in", prompt_via="stdin", command=printing_child(b"n" * 3000))
        with patch.object(cli_runner, "MAX_LIVE_OUTPUT_BYTES", 5000):
            result = await self.run_cli(provider, live_file=self.live)
        self.assertEqual(result.stdout, "n" * 3000)
        self.assertEqual(self.live.read_bytes(), b"s" * 4000 + b"n" * 1000)

    async def test_stderr_is_not_written(self) -> None:
        call = asyncio.create_task(self.run_cli(self.pausing_provider(), live_file=self.live))
        try:
            await self.wait_for(self.ready.exists, "the child's first lines", call)
        finally:
            self.gate.touch()
        result = await asyncio.wait_for(call, WAIT_SEC)
        self.assertIn("STDERR-MARKER", result.stderr)
        self.assertNotIn(b"STDERR-MARKER", self.live.read_bytes())
        self.assertEqual(self.live.read_bytes(), b"first line\nsecond line\nthird line\n")

    async def test_timed_out_call_keeps_its_output_and_closes_the_file(self) -> None:
        require_process_tree_kill(self)
        for live_file in (self.live, None):
            with self.subTest(live_file=live_file):
                self.ready.unlink(missing_ok=True)
                clock = _SkewedClock()
                handles: list[Any] = []

                def recording_open(path: Path, mode: str) -> Any:
                    handles.append(gate_log_io.open_gate_log(path, mode))
                    return handles[-1]

                with patch.object(cli_runner, "time", clock), \
                        patch.object(cli_runner, "open_gate_log", side_effect=recording_open):
                    kwargs = {} if live_file is None else {"live_file": live_file}
                    call = asyncio.create_task(self.run_cli(
                        self.pausing_provider(), default_stall_timeout=100_000, default_hard_timeout=1_000, **kwargs))
                    await self.wait_for(self.ready.exists, "the child's first lines", call)
                    if live_file is not None:
                        await self.wait_for(
                            lambda: self.live.is_file() and self.live.stat().st_size == 23, "the live file", call)
                    self.assertFalse(call.done())
                    # The runner now sees the hard timeout passed; the child never gets its gate.
                    clock.skew = 5_000.0
                    result = await asyncio.wait_for(call, WAIT_SEC)
                self.assertEqual(result.status, "timeout")
                self.assertEqual(result.stdout, "first line\nsecond line\n")
                if live_file is None:
                    self.assertEqual(handles, [])
                    continue
                self.assertEqual(self.live.read_bytes(), b"first line\nsecond line\n")
                self.assertEqual([handle.closed for handle in handles], [True])
                self.live.unlink()
                self.assertFalse(self.live.exists())

    async def test_cancelled_call_closes_the_file(self) -> None:
        require_process_tree_kill(self)
        handles: list[Any] = []

        def recording_open(path: Path, mode: str) -> Any:
            handles.append(gate_log_io.open_gate_log(path, mode))
            return handles[-1]

        with patch.object(cli_runner, "open_gate_log", side_effect=recording_open):
            call = asyncio.create_task(self.run_cli(self.pausing_provider(), live_file=self.live))
            await self.wait_for(self.ready.exists, "the child's first lines", call)
            await self.wait_for(
                lambda: self.live.is_file() and self.live.stat().st_size == 23, "the live file", call)
            call.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(call, WAIT_SEC)
        self.assertEqual([handle.closed for handle in handles], [True])
        self.assertEqual(self.live.read_bytes(), b"first line\nsecond line\n")
        self.live.unlink()

    async def test_invoke_provider_passes_live_file_to_cli_only(self) -> None:
        seen: list[dict[str, Any]] = []

        async def executor(provider: ProviderConfig, **kwargs: Any) -> CLIResult:
            seen.append(kwargs)
            if len(seen) > 2:
                raise AssertionError("more calls than the test makes")
            return CLIResult("ok", 0, "", "", 0, [])

        cli = ProviderConfig(name="stand_in", command=["stand-in"])
        common = {"prompt": "p", "model": "m", "effort": None, "output_file": self.root / "o.json", "cwd": self.root,
                  "prompt_file": self.root / "p.md", "cli_executor": executor}
        await invoke_provider(cli, **common, live_file=self.live)
        self.assertEqual(seen[-1]["live_file"], self.live)
        # Without the argument an executor receives exactly what it received before this phase.
        await invoke_provider(cli, **common)
        self.assertNotIn("live_file", seen[-1])

        http = ProviderConfig(name="gateway", type="http")
        transport = AsyncMock(return_value=CLIResult("ok", 0, "reply", "", 0, []))
        with patch("vibebaton.http_provider.run_http_provider", transport):
            await invoke_provider(http, **common, live_file=self.live)
        transport.assert_awaited_once()
        self.assertNotIn("live_file", transport.await_args.kwargs)
        self.assertEqual(len(seen), 2)
        self.assertFalse(self.live.exists())


# --------------------------------------------------------------------------------------------
# Engine wiring
# --------------------------------------------------------------------------------------------

OK = CLIResult("ok", 0, "reply", "", 0, [])
FAILED = CLIResult("error", 1, "partial", "boom", 0, [])


class _ScriptedCli:
    """Stands in for ``run_provider_cli``: tees like the real runner, then returns the next result."""

    def __init__(self, *results: CLIResult) -> None:
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []
        self.stale: list[bool | None] = []

    async def run(self, provider: ProviderConfig, **kwargs: Any) -> CLIResult:
        self.calls.append(kwargs)
        if not self.results:
            raise AssertionError(f"unexpected provider call number {len(self.calls)}")
        live_file = kwargs.get("live_file")
        self.stale.append(None if live_file is None else live_file.exists())
        if live_file is not None:
            live_file.parent.mkdir(parents=True, exist_ok=True)
            with live_file.open("ab") as stream:
                stream.write(f"output of call {len(self.calls)}\n".encode())
        return self.results.pop(0)


class LiveEngineWiringTests(EngineHarness):
    def write_config(self, *, poll_interval_sec: float) -> None:
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": poll_interval_sec},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {
                "worker": {},
                "gateway": {"type": "http", "base_url": "http://127.0.0.1:9/v1", "api_key_env": "LIVE_TEST_KEY"},
            },
            "roles": {"bulk_worker": {"provider": "worker", "model": "flash@low"}},
        }), encoding="utf-8")

    def setUp(self) -> None:
        super().setUp()
        self.run_id = self.store.create_run(self.repo, self.rfc_path)
        # Direct CLI/HTTP wiring in EngineHarness has no Git checkout or authorized writer.
        fx.legacy_sample(self.store, self.run_id)
        self.live_dir = self.engine._runtime_dir(self.run_id) / "live"
        self.http = self.enterContext(patch("vibebaton.http_provider.run_http_provider", AsyncMock(return_value=OK)))
        self.at_event: list[tuple[str, bool]] = []
        real_log_event = self.store.log_event

        def log_event(run_id: str, kind: str, *args: Any, **kwargs: Any) -> None:
            if kind in ("role_invoked", "role_completed"):
                self.at_event.append((kind, self.live().exists()))
            real_log_event(run_id, kind, *args, **kwargs)

        self.key = "T1_exec_1"
        self.enterContext(patch.object(self.store, "log_event", side_effect=log_event))

    async def dispatch(self, provider: str = "worker", key: str | None = None, **kwargs: Any) -> CLIResult | None:
        cfg = self.engine.cfg
        self.key = key or self.key
        return await self.engine._dispatch_provider(
            self.run_id, cfg, "bulk_worker", cfg.providers[provider], "flash@low", "Build", self.repo,
            self.key, record_role=True, task_id="T1", milestone_id="M1", **kwargs,
        )

    def live(self, key: str | None = None) -> Path:
        return self.live_dir / f"{key or self.key}.log"

    async def test_cli_call_gets_the_live_file_and_http_does_not(self) -> None:
        cli = _ScriptedCli(OK)
        self.cli.side_effect = cli.run
        self.assertEqual(await self.dispatch(), OK)
        self.assertEqual(cli.calls[0]["live_file"], self.live())
        self.assertEqual(self.live().parent.parent, self.engine._runtime_dir(self.run_id))

        self.assertEqual(await self.dispatch("gateway", "T1_review_1"), OK)
        self.http.assert_awaited_once()
        self.assertNotIn("live_file", self.http.await_args.kwargs)
        self.assertEqual(len(cli.calls), 1)
        self.assertFalse(self.live("T1_review_1").exists())

    async def test_file_goes_after_success_and_stays_after_failure(self) -> None:
        cli = _ScriptedCli(OK, FAILED, CLIResult("rate_limited", 1, "", "429", 0, []))
        self.cli.side_effect = cli.run
        await self.dispatch(key="T1_exec_1")
        self.assertFalse(self.live("T1_exec_1").exists())
        # The file is removed only after role_completed is recorded.
        self.assertEqual(self.at_event, [("role_invoked", False), ("role_completed", True)])

        await self.dispatch(key="T1_exec_2")
        self.assertEqual(self.live("T1_exec_2").read_bytes(), b"output of call 2\n")
        await self.dispatch(key="T1_exec_3")
        self.assertEqual(self.live("T1_exec_3").read_bytes(), b"output of call 3\n")

    async def test_redispatch_of_a_key_starts_without_the_old_file(self) -> None:
        cli = _ScriptedCli(FAILED, FAILED)
        self.cli.side_effect = cli.run
        await self.dispatch()
        self.assertEqual(self.live().read_bytes(), b"output of call 1\n")
        self.at_event.clear()

        await self.dispatch()
        # Gone before role_invoked was recorded, so the new call never owns the old output.
        self.assertEqual(self.at_event, [("role_invoked", False), ("role_completed", True)])
        self.assertEqual(cli.stale, [False, False])
        self.assertEqual(self.live().read_bytes(), b"output of call 2\n")

    async def test_redispatch_through_http_also_removes_the_old_file(self) -> None:
        cli = _ScriptedCli(FAILED)
        self.cli.side_effect = cli.run
        await self.dispatch()
        self.assertTrue(self.live().exists())
        self.at_event.clear()

        stale_at_http_call: list[bool] = []

        async def http_call(provider: ProviderConfig, **kwargs: Any) -> CLIResult:
            stale_at_http_call.append(self.live().exists())
            return CLIResult("error", 1, "", "gateway down", 0, [])

        self.http.side_effect = http_call
        await self.dispatch("gateway")
        self.assertEqual(stale_at_http_call, [False])
        self.assertEqual(self.at_event, [("role_invoked", False), ("role_completed", False)])
        self.assertFalse(self.live().exists())

    async def test_stale_path_that_cannot_be_removed_does_not_stop_the_call(self) -> None:
        self.live().mkdir(parents=True)  # unlink cannot remove a directory
        cli_calls: list[Path] = []

        async def executor(provider: ProviderConfig, **kwargs: Any) -> CLIResult:
            cli_calls.append(kwargs["live_file"])
            if len(cli_calls) > 1:
                raise AssertionError("more calls than the test makes")
            return OK

        self.cli.side_effect = executor
        self.assertEqual(await self.dispatch(), OK)
        self.assertEqual(cli_calls, [self.live()])
        self.assertTrue(self.live().is_dir())

    async def test_unrecorded_call_still_cleans_up(self) -> None:
        cli = _ScriptedCli(OK)
        self.cli.side_effect = cli.run
        cfg = self.engine.cfg
        await self.engine._dispatch_provider(
            self.run_id, cfg, "panel_member", cfg.providers["worker"], "flash@low", "Review", self.repo,
            "panel_member_1", record_role=False,
        )
        self.assertEqual(cli.calls[0]["live_file"], self.live("panel_member_1"))
        self.assertFalse(self.live("panel_member_1").exists())
        self.assertEqual(self.at_event, [])

    async def test_real_runner_writes_and_the_engine_cleans_up(self) -> None:
        """End to end with the real runner and a stand-in child: a failed call keeps its output."""
        def configure(exit_code: int) -> None:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            config["providers"]["worker"] = {
                "command": printing_child(b"line one\nline two\n", stderr=b"noise\n", exit_code=exit_code),
                "prompt_via": "stdin",
            }
            self.config_path.write_text(json.dumps(config), encoding="utf-8")
            self.engine.config_loader.reload(force=True)

        with patch("vibebaton.engine.run_provider_cli", cli_runner.run_provider_cli):
            configure(exit_code=1)
            failed = await self.dispatch()
            self.assertEqual((failed.status, failed.stdout), ("error", "line one\nline two\n"))
            self.assertEqual(self.live().read_bytes(), b"line one\nline two\n")

            configure(exit_code=0)
            self.at_event.clear()
            passed = await self.dispatch()
            self.assertEqual((passed.status, passed.stdout), ("ok", "line one\nline two\n"))
            self.assertEqual(self.at_event, [("role_invoked", False), ("role_completed", True)])
            self.assertFalse(self.live().exists())
        kinds = [event["kind"] for event in self.store.get_events(self.run_id, limit=-1)
                 if event["kind"].startswith("role_")]
        self.assertEqual(kinds, ["role_invoked", "role_completed"] * 2)


if __name__ == "__main__":
    unittest.main()

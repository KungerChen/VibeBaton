"""Acceptance matrix for the Phase 13 Studio assistant (M4-T2).

Run A has one failed task with a recorded gate receipt. Run B has only a failed
status. Every scenario uses the shared fixtures so its answers can be traced to
``GET /api/runs/<id>/handoffs`` and the recorded model requests.
"""

from __future__ import annotations

import http.client
import json
import re
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.assistant_fixtures import assistant_mock_model, seed_runs, write_stub_cli
from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from vibebaton import assistant_config, cli_registry
from vibebaton.assistant_config import AdvancedConfig, ApiConfig, AssistantConfig, CliConfig, ProbeResult
from vibebaton.assistant_tools import ToolContext, call_tool
from vibebaton.config import parse_config_dict
from vibebaton.db import run_directory
from vibebaton.web_server import create_server


CHAT = "/api/assistant/chat"
QUESTION = "Why did this run stop and what can I do now?"
TIMESTAMP = "2026-12-06T00:00:00Z"
USAGE = {"prompt_tokens": 11, "completion_tokens": 3}
RETENTION_PROMPT = (
    "When they appear, preserve run IDs, task IDs, commands and their exit codes, "
    "file paths with line numbers, and user preferences and conclusions verbatim."
)


def completion(text: str) -> MockResponse:
    return MockResponse.from_json({"choices": [{"message": {"content": text}}], "usage": USAGE})


def tool_call(call_id: str, name: str, **arguments: object) -> dict[str, object]:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def tool_round(*calls: dict[str, object]) -> MockResponse:
    return MockResponse.from_json({"choices": [{"message": {"content": None, "tool_calls": list(calls)}}], "usage": USAGE})


def gate_answer(run_id: str, task_id: str, command: str, exit_code: int) -> str:
    return (
        f"### Failure evidence\n\nRun `{run_id}` stopped at task `{task_id}`.\n\n"
        f"- Exit code `{exit_code}`\n\n```sh\n{command}\n```\n\n"
        "Open **Gates** in **Build** to review the receipt and output."
    )


def is_summary_request(body: object) -> bool:
    if not isinstance(body, dict) or not isinstance(messages := body.get("messages"), list):
        return False
    return any(
        isinstance(message, dict) and message.get("role") == "system"
        and isinstance(content := message.get("content"), str)
        and content.startswith("Summarize a conversation using the retention instructions.")
        for message in messages
    )


_FACT_PATTERNS = {
    "run_id": (r'"run_id":\s*"([^"]+)"', r"Run `([^`]+)`"),
    "task_id": (r'"task_id":\s*"([^"]+)"', r"task `([^`]+)`"),
    "command": (r'"command":\s*"([^"]+)"', r"```sh\n([^\n]+)\n```"),
    "exit_code": (r'"exit_code":\s*"?(-?\d+)"?', r"Exit code `(-?\d+)`"),
}


def extract_facts(text: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    for name, patterns in _FACT_PATTERNS.items():
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                facts[name] = match.group(1)
                break
    return facts


class AssistantAcceptanceMatrixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "repo"
        self.credentials = self.root / "credentials.json"
        self.settings = self.root / "assistant_config.json"
        self.cli_calls = self.root / "cli.jsonl"
        self.repo.mkdir(parents=True, exist_ok=True)
        self.launcher = write_stub_cli(self.root / "bin", calls_path=self.cli_calls)
        self.repo.joinpath("baton.toml").write_text(
            "[providers.codex_sub]\n"
            'type = "cli"\n'
            f"command = [{json.dumps(str(self.launcher))}]\n"
            'prompt_via = "stdin"\n',
            encoding="utf-8",
        )
        self.studio = self.enterContext(create_server(
            self.repo, port=0, credentials_path=self.credentials,
            assistant_config_path=self.settings,
        ))
        self.store = self.studio.store
        self.runs = seed_runs(self.store, self.repo, self.credentials)
        self.tools = ToolContext(self.store, self.repo, parse_config_dict({}), view={})
        thread = threading.Thread(target=self.studio.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.studio.shutdown)
        self.enterContext(patch.object(
            cli_registry, "resolve_cli_binary",
            side_effect=lambda name: str(self.launcher) if name == "codex" else None,
        ))

    def view_a(self) -> dict[str, str]:
        return {"route": "#/build", "run_id": self.runs.run_a, "task_id": self.runs.failed_task_id}

    def view_b(self) -> dict[str, str]:
        return {"route": "#/build", "run_id": self.runs.run_b}

    def save_api(self, model: MockChatCompletionsServer, probe: ProbeResult,
                 advanced: AdvancedConfig | None = None) -> None:
        api = ApiConfig(base_url=model.base_url, model="fixture")
        assistant_config.save(AssistantConfig(
            mode="api", api=api, probes={(api.base_url, api.model): probe},
            advanced=advanced or AdvancedConfig(),
        ), self.settings)

    def save_cli(self) -> None:
        assistant_config.save(AssistantConfig(
            mode="cli", cli=CliConfig("codex_sub", "fixture-model"),
        ), self.settings)

    def get(self, path: str) -> dict[str, Any]:
        with closing(http.client.HTTPConnection("127.0.0.1", self.studio.server_port, timeout=10)) as client:
            client.request("GET", path)
            with client.getresponse() as response:
                data = json.loads(response.read())
                self.assertEqual(response.status, 200, data)
                return data

    def post(self, payload: dict[str, Any]) -> tuple[int, bytes]:
        with closing(http.client.HTTPConnection("127.0.0.1", self.studio.server_port, timeout=10)) as client:
            client.request("POST", CHAT, json.dumps(payload).encode(), {"Content-Type": "application/json"})
            with client.getresponse() as response:
                return response.status, response.read()

    def frames(self, response: http.client.HTTPResponse) -> list[tuple[str, dict[str, Any]]]:
        events: list[tuple[str, dict[str, Any]]] = []
        while True:
            line = response.readline()
            if not line:
                break
            self.assertTrue(line.startswith(b"event: "), line)
            data = response.readline()
            self.assertTrue(data.startswith(b"data: "), data)
            self.assertEqual(response.readline(), b"\n")
            events.append((line[7:].decode("utf-8").strip(), json.loads(data[6:])))
        return events

    def ask(self, message: str, *, view: dict[str, str] | None = None,
            session_id: str | None = None) -> list[tuple[str, dict[str, Any]]]:
        payload: dict[str, Any] = {"message": message, "view": view or {}}
        if session_id is not None:
            payload["session_id"] = session_id
        with closing(http.client.HTTPConnection("127.0.0.1", self.studio.server_port, timeout=10)) as client:
            client.request("POST", CHAT, json.dumps(payload).encode(), {"Content-Type": "application/json"})
            with client.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "text/event-stream")
                events = self.frames(response)
        self.assertTrue(events)
        self.assertIn(events[-1][0], ("done", "error"), events)
        return events

    def done(self, events: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
        event, body = events[-1]
        self.assertEqual(event, "done", events)
        self.assertFalse(body["stopped"])
        return body

    def usage_rows(self) -> list[dict[str, Any]]:
        path = self.root / "assistant_usage.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def bodies(self, model: MockChatCompletionsServer, start: int = 0) -> list[dict[str, Any]]:
        return [request.json_body for request in model.requests[start:]
                if isinstance(request.json_body, dict)]

    def assert_a_answer(self, text: str) -> None:
        handoffs = self.get(f"/api/runs/{self.runs.run_a}/handoffs")
        self.assertEqual(handoffs["run_id"], self.runs.run_a)
        [receipt] = handoffs["receipts"]
        self.assertEqual((receipt["scope"], receipt["target_id"]), ("task", self.runs.failed_task_id))
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["command"], self.runs.verify_cmd)
        self.assertEqual(receipt["exit_code"], self.runs.exit_code)
        self.assertIn(f"task `{receipt['target_id']}`", text)
        self.assertIn(f"`{receipt['exit_code']}`", text)
        self.assertIn(f"```sh\n{receipt['command']}\n```", text)

    def assert_b_answer(self, text: str) -> None:
        handoffs = self.get(f"/api/runs/{self.runs.run_b}/handoffs")
        self.assertEqual(handoffs["run_id"], self.runs.run_b)
        self.assertEqual(handoffs["receipts"], [])
        self.assertIn(f"`{self.runs.run_b}`", text)
        self.assertIn("`FAILED`", text)
        self.assertIn("gate receipt or diagnosis is needed", text)
        for value in (self.runs.run_a, self.runs.failed_task_id, self.runs.verify_cmd,
                      f"`{self.runs.exit_code}`"):
            self.assertNotIn(value, text)

    def assert_prompts_exclude(self, bodies: list[dict[str, Any]], *forbidden: str) -> None:
        blob = json.dumps(bodies)
        for value in forbidden:
            self.assertNotIn(value, blob)

    def test_criterion_1_http_on_demand_answers_both_runs(self) -> None:
        with assistant_mock_model() as model:
            self.save_api(model, ProbeResult(True, True, True, True, TIMESTAMP))
            start = len(model.requests)
            a = self.done(self.ask(QUESTION, view=self.view_a()))
            self.assertEqual(a["tier"], "query_on_demand_stream")
            self.assert_a_answer(a["text"])
            self.assertEqual(a["references"], [
                {"run_id": self.runs.run_a, "task_id": None},
                {"run_id": self.runs.run_a, "task_id": self.runs.failed_task_id},
            ])
            self.assert_prompts_exclude(self.bodies(model, start), self.runs.run_b)

            start = len(model.requests)
            b = self.done(self.ask(QUESTION, view=self.view_b(), session_id=a["session_id"]))
            self.assertEqual(b["session_id"], a["session_id"])
            self.assertEqual(b["tier"], "query_on_demand_stream")
            self.assert_b_answer(b["text"])
            self.assertEqual(b["references"], [{"run_id": self.runs.run_b, "task_id": None}])
            self.assert_prompts_exclude(
                self.bodies(model, start), self.runs.run_a, self.runs.failed_task_id,
                self.runs.verify_cmd, f'"exit_code": {self.runs.exit_code}',
            )

    def test_criterion_1_http_prefetch_answers_both_runs(self) -> None:
        with assistant_mock_model() as model:
            self.save_api(model, ProbeResult(True, False, False, False, TIMESTAMP))
            start = len(model.requests)
            a = self.done(self.ask(QUESTION, view=self.view_a()))
            self.assertEqual(a["tier"], "page_only")
            self.assert_a_answer(a["text"])
            self.assertEqual(a["references"], [
                {"run_id": self.runs.run_a, "task_id": self.runs.failed_task_id},
                {"run_id": self.runs.run_a, "task_id": None},
            ])
            a_bodies = self.bodies(model, start)
            self.assertEqual(len(a_bodies), 1)
            self.assert_prompts_exclude(a_bodies, self.runs.run_b)
            a_prompt = a_bodies[0]["messages"][-1]["content"]
            self.assertIn(self.runs.run_a, a_prompt)
            self.assertEqual(set(json.loads(a_prompt)["current_view_facts"]),
                             {"get_task_detail", "get_run_state"})

            start = len(model.requests)
            b = self.done(self.ask(QUESTION, view=self.view_b(), session_id=a["session_id"]))
            self.assertEqual(b["session_id"], a["session_id"])
            self.assertEqual(b["tier"], "page_only")
            self.assert_b_answer(b["text"])
            self.assertEqual(b["references"], [{"run_id": self.runs.run_b, "task_id": None}])
            b_bodies = self.bodies(model, start)
            self.assertEqual(len(b_bodies), 1)
            self.assert_prompts_exclude(
                b_bodies, self.runs.run_a, self.runs.failed_task_id,
                self.runs.verify_cmd, f'"exit_code": {self.runs.exit_code}',
            )
            b_prompt = b_bodies[0]["messages"][-1]["content"]
            self.assertIn(self.runs.run_b, b_prompt)
            self.assertEqual(set(json.loads(b_prompt)["current_view_facts"]),
                             {"get_run_state", "get_failure_diagnosis"})

    def test_criterion_1_cli_prefetch_answers_both_runs(self) -> None:
        self.save_cli()
        a = self.done(self.ask(QUESTION, view=self.view_a()))
        self.assertEqual(a["tier"], "cli_page_only")
        self.assert_a_answer(a["text"])
        self.assertEqual(a["references"], [
            {"run_id": self.runs.run_a, "task_id": self.runs.failed_task_id},
            {"run_id": self.runs.run_a, "task_id": None},
        ])
        b = self.done(self.ask(QUESTION, view=self.view_b(), session_id=a["session_id"]))
        self.assertEqual(b["session_id"], a["session_id"])
        self.assertEqual(b["tier"], "cli_page_only")
        self.assert_b_answer(b["text"])
        self.assertEqual(b["references"], [{"run_id": self.runs.run_b, "task_id": None}])

        prompts = [json.loads(line)["prompt"] for line in
                   self.cli_calls.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(prompts), 2)
        self.assertIn(self.runs.run_a, prompts[0])
        self.assertNotIn(self.runs.run_b, prompts[0])
        self.assertIn(self.runs.run_b, prompts[1])
        for value in (self.runs.run_a, self.runs.failed_task_id, self.runs.verify_cmd):
            self.assertNotIn(value, prompts[1])

    def test_criterion_7_paging_truncation_gate_log_and_incomplete_tail(self) -> None:
        long_file = self.repo / "long_file.txt"
        long_file.write_text("\n".join(f"fixture line {number:04d}" for number in range(1, 1201)) + "\n",
                             encoding="utf-8")
        pages: list[dict[str, Any]] = []
        starts: list[int] = []

        def page_script(request: Any, reply: MockResponse) -> MockResponse:
            body = request.json_body
            if not isinstance(body, dict):
                return reply
            tool_messages = [message for message in body.get("messages", [])
                             if isinstance(message, dict) and message.get("role") == "tool"]
            if not tool_messages:
                starts.append(1)
                return tool_round(tool_call("page-1", "read_repo_file", path="long_file.txt"))
            page = json.loads(tool_messages[-1]["content"])["data"]
            pages.append(page)
            next_line = page["next_start_line"]
            if next_line is None:
                return completion("Read all 1200 fixture lines.")
            starts.append(next_line)
            return tool_round(tool_call(
                f"page-{len(pages) + 1}", "read_repo_file", path="long_file.txt", start_line=next_line,
            ))

        with assistant_mock_model(page_script) as model:
            self.save_api(model, ProbeResult(True, False, True, False, TIMESTAMP))
            events = self.ask("Page through long_file.txt and report the last fixture line.")
            done = self.done(events)
            last_tool = [message for message in model.requests[-1].json_body["messages"]
                         if message.get("role") == "tool"][-1]

        self.assertEqual(done["tier"], "query_on_demand_typewriter")
        self.assertEqual(done["text"], "Read all 1200 fixture lines.")
        self.assertEqual([payload["ok"] for kind, payload in events if kind == "tool"], [True, True, True])
        self.assertEqual(starts, [1, 401, 801])
        self.assertEqual(
            [(page["start_line"], page["end_line"], page["next_start_line"]) for page in pages],
            [(1, 400, 401), (401, 800, 801), (801, 1200, None)],
        )
        self.assertEqual(pages[0]["total_lines"], 1200)
        self.assertIn("lines 1-400 of 1200 total lines; next start line: 401", pages[0]["header"])
        self.assertIn("fixture line 1200", pages[2]["content"])
        self.assertIn("fixture line 1200", json.loads(last_tool["content"])["data"]["content"])

        overlong = self.repo / "overlong.txt"
        overlong.write_text("x" * 2500 + "TAIL", encoding="utf-8")
        truncated = call_tool("read_repo_file", self.tools, {"path": "overlong.txt", "line_count": 1})
        self.assertTrue(truncated.ok, truncated.data)
        self.assertEqual(truncated.data["truncated_lines"], 1)
        self.assertIn(" [... truncated after 2000 bytes of 2504 ...]", truncated.data["content"])
        self.assertIn("exceeded 2000 bytes and were truncated", truncated.truncated or "")

        detail = call_tool("get_task_detail", self.tools,
                           {"run_id": self.runs.run_a, "task_id": self.runs.failed_task_id})
        self.assertTrue(detail.ok, detail.data)
        [receipt] = detail.data["receipts"]
        [started] = [event for event in self.store.get_events(self.runs.run_a)
                     if event["kind"] == "gate_started"]
        self.assertEqual(json.loads(started["payload_json"])["log_key"], self.runs.log_key)
        self.assertIn(receipt["log_key"], (self.runs.log_key, f"event:{started['id']}"))
        log = call_tool("get_gate_log", self.tools,
                        {"run_id": self.runs.run_a, "log_key": receipt["log_key"]})
        self.assertTrue(log.ok, log.data)
        self.assertGreater(log.data["size"], 32 * 1024)
        self.assertEqual(log.data["next_offset"], 32 * 1024)
        self.assertTrue(log.data["truncated"])
        self.assertIn("Checking exported invoice row 0001", log.data["text"])
        following = call_tool("get_gate_log", self.tools, {
            "run_id": self.runs.run_a, "log_key": receipt["log_key"],
            "offset": log.data["next_offset"],
        })
        self.assertTrue(following.ok, following.data)
        self.assertIsNone(following.data["next_offset"])
        self.assertFalse(following.data["truncated"])
        self.assertTrue(following.data["finished"])
        self.assertEqual(following.data["exit_code"], self.runs.exit_code)
        self.assertIn("FAIL: fixture export checksum differs", following.data["text"])

        log_path = run_directory(self.repo, self.runs.run_a) / "gates" / f"{self.runs.log_key}.log"
        log_path.unlink()
        tail_only = call_tool("get_gate_log", self.tools,
                              {"run_id": self.runs.run_a, "log_key": receipt["log_key"]})
        self.assertTrue(tail_only.ok, tail_only.data)
        self.assertEqual(tail_only.data["size"], 0)
        self.assertEqual(tail_only.data["text"], receipt["output_tail"])
        self.assertTrue(tail_only.data["stored_tail_only"])
        self.assertTrue(tail_only.data["evidence_incomplete"])
        self.assertFalse(tail_only.data["finished"])
        self.assertIsNone(tail_only.data["exit_code"])
        self.assertIn("only the stored receipt output tail exists", tail_only.data["note"])
        self.assertIn("incomplete", tail_only.data["note"].lower())

    def test_criterion_8_clear_then_compact_keeps_facts_and_records_one_summary(self) -> None:
        before_answer = ""
        generated_summary = ""
        long_answer = ""
        seen: list[dict[str, Any]] = []

        def script(request: Any, reply: MockResponse) -> MockResponse:
            body = request.json_body
            if not isinstance(body, dict):
                return reply
            seen.append(body)
            if is_summary_request(body):
                nonlocal generated_summary
                prompt = body["messages"][-1]["content"]
                original = prompt.partition("<original>\n")[2].partition("\n</original>")[0]
                facts = extract_facts(original)
                generated_summary = (
                    json.dumps({**facts, "exit_code": int(facts["exit_code"])}, ensure_ascii=False)
                    if len(facts) == 4 else ""
                )
                return completion(generated_summary)
            if len(seen) <= 2:
                return reply
            if len(seen) == 3:
                return completion(long_answer)
            facts = {}
            for message in body.get("messages", []):
                content = message.get("content")
                if (message.get("role") == "user" and isinstance(content, str)
                        and content.startswith("Summary of the earlier conversation")):
                    facts = extract_facts(content)
            if len(facts) != 4:
                return completion("")
            return completion(gate_answer(
                facts["run_id"], facts["task_id"], facts["command"], int(facts["exit_code"]),
            ))

        with assistant_mock_model(script) as model:
            self.save_api(model, ProbeResult(True, False, True, False, TIMESTAMP))
            first = self.done(self.ask(QUESTION, view=self.view_a()))
            self.assertEqual(first["tier"], "query_on_demand_typewriter")
            before_answer = first["text"]
            self.assert_a_answer(before_answer)
            self.assertEqual(len(seen), 2)
            session_id = first["session_id"]

            self.save_api(model, ProbeResult(True, False, True, False, TIMESTAMP),
                          advanced=AdvancedConfig(context_window_tokens=3000, compact_ratio=0.8))
            expected_facts = {
                "run_id": self.runs.run_a,
                "task_id": self.runs.failed_task_id,
                "command": self.runs.verify_cmd,
                "exit_code": str(self.runs.exit_code),
            }
            long_answer = (
                gate_answer(self.runs.run_a, self.runs.failed_task_id,
                            self.runs.verify_cmd, self.runs.exit_code)
                + "\n\n" + "Earlier briefing detail. " * 160
            )

            cleared_events = self.ask("Please repeat the same facts.", view=self.view_a(), session_id=session_id)
            cleared = self.done(cleared_events)
            self.assertEqual(cleared["tier"], "query_on_demand_typewriter")
            self.assert_a_answer(cleared["text"])
            dividers = [payload["divider"] for kind, payload in cleared_events
                        if kind == "status" and "divider" in payload]
            self.assertEqual([divider["kind"] for divider in dividers], ["cleared"])
            cleared_request = json.dumps(seen[2])
            cleared_contents = [message.get("content") or "" for message in seen[2]["messages"]
                                if message.get("role") == "tool"]
            self.assertTrue(any("This tool result was cleared" in content for content in cleared_contents))
            self.assertTrue(any("get_task_detail" in content for content in cleared_contents))
            self.assertTrue(any(json.dumps({
                "run_id": self.runs.run_a, "task_id": self.runs.failed_task_id,
            }) in content for content in cleared_contents))
            self.assertNotIn("FAIL: fixture export checksum differs", cleared_request)
            self.assertIn("FAIL: fixture export checksum differs",
                          json.dumps(dividers[0]["archived_messages"]))
            self.assertEqual(sum(is_summary_request(body) for body in seen), 0)
            self.assertEqual(len(self.usage_rows()), 3)

            compacted_events = self.ask(QUESTION, view=self.view_a(), session_id=session_id)
            compacted = self.done(compacted_events)
            self.assertEqual(compacted["tier"], "query_on_demand_typewriter")
            self.assertEqual(compacted["text"], before_answer)
            self.assert_a_answer(compacted["text"])
            self.assertEqual(sum(is_summary_request(body) for body in seen), 1)
            self.assertEqual(len(seen), 5)
            self.assertEqual(len(self.usage_rows()), 5)

            summary_body = next(body for body in seen if is_summary_request(body))
            self.assertTrue(is_summary_request(seen[3]))
            summary_prompt = summary_body["messages"][-1]["content"]
            for requirement in (
                "Summarize the earlier conversation below", "verbatim", "run IDs", "task IDs",
                "commands and their exit codes", "file paths with line numbers",
                "user preferences", "<original>", "</original>",
            ):
                self.assertIn(requirement, summary_prompt)
            self.assertIn(RETENTION_PROMPT, summary_prompt)
            self.assertIn("Earlier briefing detail.", summary_prompt)
            for value in (self.runs.run_a, self.runs.failed_task_id,
                          self.runs.verify_cmd, str(self.runs.exit_code)):
                self.assertIn(value, summary_prompt)
            original = summary_prompt.partition("<original>\n")[2].partition("\n</original>")[0]
            self.assertEqual(extract_facts(original), expected_facts)
            self.assertEqual(extract_facts(generated_summary), expected_facts)

            retry_body = seen[4]
            retry_request = json.dumps(retry_body)
            self.assertTrue(generated_summary)
            self.assertTrue(any(
                isinstance(message.get("content"), str) and generated_summary in message["content"]
                for message in retry_body["messages"]
            ))
            self.assertNotIn("Earlier briefing detail.", retry_request)
            self.assertEqual(retry_body["messages"][-1]["content"], json.dumps({
                "question": QUESTION,
                "current_view": {"run_id": self.runs.run_a, "task_id": self.runs.failed_task_id},
            }))
            compacted_dividers = [payload["divider"] for kind, payload in compacted_events
                                  if kind == "status" and "divider" in payload]
            self.assertEqual([divider["kind"] for divider in compacted_dividers], ["compacted"])
            self.assertIn("Earlier briefing detail.",
                          json.dumps(compacted_dividers[0]["archived_messages"]))

            for value in (self.runs.run_a, self.runs.failed_task_id, self.runs.verify_cmd,
                          f"`{self.runs.exit_code}`"):
                self.assertIn(value, before_answer)
                self.assertIn(value, compacted["text"])

    def test_criterion_8_context_too_long_compacts_once_and_retries(self) -> None:
        early = "earlier-continuity-marker " + "early data " * 300
        summary = "Earlier facts retained."
        upstream = self.enterContext(MockChatCompletionsServer([
            completion("Earlier answer. "),
            MockResponse.from_json({"error": {"code": "context_length_exceeded"}}, status=400),
            completion(summary),
            completion("Answer after retry."),
        ]))
        self.save_api(upstream, ProbeResult(True, False, False, False, TIMESTAMP))
        first = self.done(self.ask(early))
        events = self.ask("A later question", session_id=first["session_id"])
        done = self.done(events)
        self.assertEqual(done["text"], "Answer after retry.")
        self.assertEqual(done["tier"], "page_only")
        self.assertEqual(done["usage"], {key: value * 2 for key, value in USAGE.items()})

        self.assertEqual(len(upstream.requests), 4)
        first_body, failed_body, summary_body, retry_body = [request.json_body for request in upstream.requests]
        self.assertIn(early, first_body["messages"][-1]["content"])
        self.assertIn(early, json.dumps(failed_body))
        self.assertTrue(is_summary_request(summary_body))
        summary_prompt = summary_body["messages"][-1]["content"]
        self.assertIn(RETENTION_PROMPT, summary_prompt)
        self.assertIn(early, summary_prompt)
        self.assertIn(summary, json.dumps(retry_body))
        self.assertNotIn(early, json.dumps(retry_body))
        current = json.loads(retry_body["messages"][-1]["content"])
        current.pop("studio_directory", None)
        self.assertEqual(current, {"question": "A later question"})
        self.assertEqual([row["tokens"] for row in self.usage_rows()], [USAGE, None, USAGE, USAGE])

        dividers = [payload["divider"] for kind, payload in events
                    if kind == "status" and "divider" in payload]
        self.assertEqual(len(dividers), 1)
        self.assertEqual(dividers[0]["kind"], "compacted")
        self.assertEqual(dividers[0]["archived_messages"][0]["content"], early)

    def test_criterion_10_chat_rejects_the_read_boundary_and_redacts_secrets(self) -> None:
        secret = "sk-" + "boundarySecret1234"
        outside = self.root / "outside.txt"
        outside.write_text("hidden-boundary-marker\n", encoding="utf-8")
        (self.repo / ".env").write_text("hidden-boundary-marker\n", encoding="utf-8")
        (self.repo / "id_rsa").write_text("hidden-boundary-marker\n", encoding="utf-8")
        (self.repo / "binary.dat").write_bytes(b"hidden-boundary-marker\0binary")
        (self.repo / "notes.txt").write_text(f"Public notes\n{secret}\n", encoding="utf-8")
        git_config = self.repo / ".git" / "config"
        git_config.write_text(git_config.read_text(encoding="utf-8") + "\n# hidden-boundary-marker\n",
                              encoding="utf-8")

        calls = [
            tool_call("escape", "read_repo_file", path="../outside.txt"),
            tool_call("absolute", "read_repo_file", path=str(outside)),
            tool_call("git", "read_repo_file", path=".git/config"),
            tool_call("baton", "read_repo_file", path=".baton/state.sqlite"),
            tool_call("env", "read_repo_file", path=".env"),
            tool_call("key", "read_repo_file", path="id_rsa"),
            tool_call("binary", "read_repo_file", path="binary.dat"),
            tool_call("notes", "read_repo_file", path="notes.txt"),
            tool_call("search", "search_repo_code", query="hidden-boundary-marker", path="."),
            tool_call("unknown", "write_config", path="."),
        ]
        upstream = self.enterContext(MockChatCompletionsServer([
            tool_round(*calls), completion("Boundary checks complete."),
        ]))
        self.save_api(upstream, ProbeResult(True, False, True, False, TIMESTAMP))
        events = self.ask("Check the read boundary.")
        done = self.done(events)
        self.assertEqual(done["text"], "Boundary checks complete.")
        self.assertEqual([payload["ok"] for kind, payload in events if kind == "tool"],
                         [False, False, False, False, False, False, False, True, True, False])

        messages = upstream.requests[1].json_body["messages"]
        results = {
            message["tool_call_id"]: json.loads(message["content"])
            for message in messages
            if message.get("role") == "tool"
        }
        for call_id in ("escape", "absolute", "git", "baton", "env", "key", "binary", "unknown"):
            self.assertFalse(results[call_id]["ok"], results[call_id])
        self.assertIn("escapes", results["escape"]["data"]["reason"])
        self.assertIn("relative repository path", results["absolute"]["data"]["reason"])
        for call_id in ("git", "baton", "env", "key"):
            self.assertEqual(results[call_id]["data"]["reason"], "Path is excluded from repository reads.")
        self.assertIn("Binary files are excluded", results["binary"]["data"]["reason"])
        self.assertEqual(results["unknown"]["data"]["reason"], "Unknown tool.")

        self.assertTrue(results["notes"]["ok"], results["notes"])
        self.assertIn("[REDACTED]", results["notes"]["data"]["content"])
        self.assertGreaterEqual(results["notes"]["redacted"], 1)
        self.assertTrue(results["search"]["ok"], results["search"])
        self.assertEqual(results["search"]["data"]["hits"], [])
        self.assertEqual(results["search"]["data"]["total"], 0)
        self.assertNotIn(secret, json.dumps(upstream.requests[1].json_body))

    def test_criterion_11_secret_rejection_returns_400_with_zero_model_requests(self) -> None:
        secret = "sk-" + "fixtureSecret1234"
        upstream = self.enterContext(MockChatCompletionsServer([]))
        self.save_api(upstream, ProbeResult(True, False, False, False, TIMESTAMP))

        status, raw = self.post({"message": f"Please inspect {secret}", "view": {}})

        self.assertEqual(status, 400)
        body = json.loads(raw)
        self.assertIn("Remove the suspected secret", body["error"])
        self.assertNotIn(secret.encode(), raw)
        self.assertEqual(upstream.requests, [])
        self.assertEqual(self.usage_rows(), [])


if __name__ == "__main__":
    unittest.main()

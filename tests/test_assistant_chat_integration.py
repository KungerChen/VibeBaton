"""Golden example for the assistant chat SSE contract over real loopback HTTP."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from tests.test_assistant_cli import _watch_process, _write_launcher
from vibebaton import assistant_config, cli_registry, cli_runner, credentials
from vibebaton.assistant_config import AdvancedConfig, ApiConfig, AssistantConfig, AssistantMode, CliConfig, ProbeResult
from vibebaton.assistant_tools import AssistantView
from vibebaton.assistant_transport import ToolCall
from vibebaton.evidence import receipt_payload
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import create_server


CHAT = "/api/assistant/chat"
RUN_A, TASK_A = "run-fixture-alpha", "T-alpha"
RUN_B, TASK_B = "run-fixture-beta", "T-beta"
ALPHA_COMMAND = "python -m unittest check_alpha_receipt"
VIEW_A: AssistantView = {"route": "#/build", "run_id": RUN_A, "task_id": TASK_A, "locale": "en"}
USAGE = {"prompt_tokens": 11, "completion_tokens": 3}
Event = tuple[str, dict[str, Any]]


def completion(text: str, *, delay_sec: float = 0.0) -> MockResponse:
    return MockResponse.from_json(
        {"choices": [{"message": {"content": text}}], "usage": USAGE}, delay_sec=delay_sec,
    )


def delta(**payload: object) -> dict[str, object]:
    return {"choices": [{"delta": payload}]}


def tool_call(call_id: str, name: str, **arguments: object) -> ToolCall:
    return ToolCall(call_id, name, json.dumps(arguments))


def tool_round(*calls: ToolCall) -> MockResponse:
    return MockResponse.from_json({"choices": [{"message": {"content": None, "tool_calls": [
        {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
        for call in calls
    ]}}], "usage": USAGE})


def fragmented_tools(calls: Sequence[ToolCall]) -> list[dict[str, object]]:
    chunks: list[dict[str, object]] = []
    for start, end in ((0, 6), (6, 12), (12, None)):
        fragments = []
        for index, call in enumerate(calls):
            fragment: dict[str, Any] = {"index": index, "function": {"arguments": call.arguments[start:end]}}
            if start == 0:
                fragment["id"] = call.id
                fragment["function"]["name"] = call.name
            fragments.append(fragment)
        chunks.append(delta(tool_calls=fragments))
    return chunks


class AssistantChatCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "workspace"
        self.repo.mkdir()
        self.project_config = self.repo / "baton.toml"
        self.project_config.write_text("", encoding="utf-8")
        self.home = self.root / "home"
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)
        self.local = self.home / ".vibebaton"
        self.settings = self.local / "assistant_config.json"
        self.ledger = self.local / "assistant_usage.jsonl"
        self.start_studio()

    def start_studio(self) -> None:
        self.studio = create_server(self.repo, port=0)
        server = self.studio
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

    def seed_runs(self) -> None:
        source = self.repo / "README.md"
        source.write_text("# fixture repository\nworkspace-document-marker\n", encoding="utf-8")
        store = self.studio.store
        for run, task, status, summary in (
            (RUN_A, TASK_A, RunStatus.FAILED, "alpha-record-marker"),
            (RUN_B, TASK_B, RunStatus.RUNNING, "beta-record-marker"),
        ):
            store.create_run(self.repo, source, run_id=run)
            task_spec = TaskSpec(task, f"Check {task}", verify_cmd=ALPHA_COMMAND if task == TASK_A else "check_beta")
            store.register_plan(run, PlanDAG("v1", "Fixture", [MilestoneSpec("M1", "Fixture", tasks=[task_spec])]))
            store.update_run_status(run, status, summary=summary)
        store.update_task(RUN_A, TASK_A, status=TaskStatus.FAILED, attempts=1, last_error="Alpha gate failed")
        store.log_event(RUN_A, "role_invoked", actor="fixture", task_id=TASK_A)
        store.log_event(RUN_A, "gate_receipt", task_id=TASK_A, payload=receipt_payload("task", TASK_A, {
            "command": ALPHA_COMMAND, "exit_code": 17, "stdout": "", "stderr": "Fixture assertion failed", "duration_sec": 0.1,
        }))

    def api_settings(
        self, endpoint: MockChatCompletionsServer, *, stream: bool = False, tools: bool = False,
        mode: AssistantMode = "api", advanced: AdvancedConfig | None = None,
    ) -> AssistantConfig:
        api = ApiConfig(base_url=endpoint.base_url, model="model-fixture")
        probe = ProbeResult(True, stream, tools, stream and tools, "2026-12-06T00:00:00Z")
        config = AssistantConfig(mode=mode, api=api, probes={(api.base_url, api.model): probe},
                                 advanced=advanced or AdvancedConfig())
        assistant_config.save(config, self.settings)
        return config

    def cli_stub(self, *, default: bool = False) -> Path:
        record = self.root / "cli-receipt.json"
        script = self.root / "stub_cli.py"
        script.write_text(
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "if sys.argv[1:2] != ['exec']:\n"
            "    print('fixture ready')\n"
            "    raise SystemExit(0)\n"
            "prompt = sys.stdin.read()\n"
            "receipt = {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'pid': os.getpid(),\n"
            f"    'viewed': {RUN_A!r} in prompt and {ALPHA_COMMAND!r} in prompt, 'other': {RUN_B!r} in prompt}}\n"
            f"record = Path({str(record)!r})\n"
            "pending = record.with_suffix('.tmp')\n"
            "pending.write_text(json.dumps(receipt), encoding='utf-8')\n"
            "pending.replace(record)\n"
            "if 'Wait for stop' in prompt:\n"
            "    time.sleep(30)\n"
            "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'CLI answer'}}))\n"
            "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 8, 'output_tokens': 2}}))\n",
            encoding="utf-8",
        )
        launcher = _write_launcher(self.root, script)
        for module in (cli_registry, cli_runner):
            self.enterContext(patch.object(module, "resolve_cli_binary", side_effect=lambda name: (
                str(launcher) if name == "codex" else None
            )))
        self.project_config.write_text(
            '[providers.codex_sub]\ncommand = ["codex", "workspace-write"]\n'
            '[roles.fixture]\nprovider = "codex_sub"\nmodel = "fixture-cli@high"\n', encoding="utf-8",
        )
        assistant_config.save(AssistantConfig(
            mode="default" if default else "cli", cli=CliConfig("codex_sub", "fixture-cli", "high"),
        ), self.settings)
        return record

    @contextmanager
    def request(self, path: str, payload: dict[str, Any]) -> Iterator[http.client.HTTPResponse]:
        port = self.studio.server_address[1]
        origin = f"http://127.0.0.1:{port}"
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=8)) as client:
            client.request("POST", path, json.dumps(payload).encode(), {
                "Content-Type": "application/json", "Origin": origin,
            })
            with client.getresponse() as response:
                yield response

    def get(self, path: str) -> tuple[int, dict[str, Any]]:
        port = self.studio.server_address[1]
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=8)) as client:
            client.request("GET", path)
            with client.getresponse() as response:
                return response.status, json.loads(response.read() or b"{}")

    def frame(self, response: http.client.HTTPResponse) -> Event | None:
        line = response.readline()
        if not line:
            return None
        data = response.readline()
        self.assertTrue(line.startswith(b"event: "), line)
        self.assertTrue(data.startswith(b"data: "), data)
        self.assertEqual(response.readline(), b"\n")
        return line[7:].decode().strip(), json.loads(data[6:])

    def events(self, response: http.client.HTTPResponse) -> list[Event]:
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers.get_content_type(), "text/event-stream")
        self.assertIn("http://127.0.0.1:", response.headers["Access-Control-Allow-Origin"])
        events = []
        while (frame := self.frame(response)) is not None:
            events.append(frame)
        self.assertTrue(events)
        self.assertIn(events[-1][0], ("done", "error"), events)
        return events

    def ask(self, message: str, *, view: AssistantView | None = None, session_id: str | None = None) -> list[Event]:
        with self.request(CHAT, {"message": message, "view": view or {}, "session_id": session_id}) as response:
            return self.events(response)

    def done(self, events: list[Event], text: str) -> dict[str, Any]:
        event, body = events[-1]
        self.assertEqual(event, "done", events)
        self.assertEqual(body["text"], text)
        self.assertFalse(body["stopped"])
        self.assertEqual(events[0][0], "status")
        self.assertTrue(all(payload["session_id"] == body["session_id"] for _, payload in events))
        self.assertEqual("".join(payload["text"] for kind, payload in events if kind == "delta"), text)
        return body

    def usage_rows(self) -> list[dict[str, Any]]:
        return [json.loads(row) for row in self.ledger.read_bytes().splitlines()] if self.ledger.exists() else []

    def until(self, condition: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(condition())

    def stop_chat(self, session_id: str) -> None:
        with self.request(f"{CHAT}/{session_id}/stop", {}) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.load(response), {"stopped": True, "session_id": session_id})


class AssistantChatIntegrationTests(AssistantChatCase):
    def test_streaming_tools_round_trip_two_calls_and_citations(self) -> None:
        self.seed_runs()
        calls = [tool_call("state", "get_run_state", run_id=RUN_A),
                 tool_call("receipt", "get_task_detail", run_id=RUN_A, task_id=TASK_A)]
        proof = f"Records show {RUN_A}/{TASK_A}: `{ALPHA_COMMAND}` exited 17."
        upstream = self.enterContext(MockChatCompletionsServer([
            MockResponse(sse_chunks=[delta(content="Checking. "), *fragmented_tools(calls)]),
            MockResponse(sse_chunks=[delta(content=proof[:20]), delta(content=proof[20:]), {"usage": USAGE}]),
        ]))
        self.api_settings(upstream, stream=True, tools=True)
        events = self.ask("What failed in the selected task?", view=VIEW_A)
        done = self.done(events, "Checking. " + proof)
        self.assertEqual(done["tier"], "query_on_demand_stream")
        self.assertEqual(done["usage"], USAGE)
        self.assertEqual(done["references"], [{"run_id": RUN_A, "task_id": None}, {"run_id": RUN_A, "task_id": TASK_A}])
        self.assertEqual([p["text"] for kind, p in events if kind == "delta"], ["Checking. ", proof[:20], proof[20:]])
        self.assertEqual([{k: v for k, v in p.items() if k != "session_id"} for kind, p in events if kind == "tool"], [
            {"name": "get_run_state", "ok": True}, {"name": "get_task_detail", "ok": True},
        ])
        first, second = [request.json_body for request in upstream.requests]
        self.assertTrue(first["stream"])
        self.assertIn("read_repo_file", {item["function"]["name"] for item in first["tools"]})
        self.assertEqual(json.loads(first["messages"][-1]["content"])["current_view"], {"run_id": RUN_A, "task_id": TASK_A})
        query, state, receipt = second["messages"][-3:]
        self.assertEqual([call["function"]["arguments"] for call in query["tool_calls"]], [call.arguments for call in calls])
        self.assertEqual([state["tool_call_id"], receipt["tool_call_id"]], ["state", "receipt"])
        self.assertEqual(json.loads(state["content"])["data"]["run"]["status"], "FAILED")
        [gate] = json.loads(receipt["content"])["data"]["receipts"]
        self.assertEqual((gate["command"], gate["exit_code"]), (ALPHA_COMMAND, 17))
        self.assertEqual(len(self.usage_rows()), 2)

    def test_tool_cap_finishes_without_tools_and_the_next_question_is_accepted(self) -> None:
        calls = [tool_call(f"studio-{i}", "get_studio_context") for i in range(4)]
        upstream = self.enterContext(MockChatCompletionsServer([
            tool_round(calls[0]), tool_round(*calls[1:]), completion("Found the workspace. Run details are missing."),
            completion("A new answer."),
        ]))
        self.api_settings(upstream, tools=True, advanced=AdvancedConfig(tool_call_cap=3))
        events = self.ask("Check the workspace and summarize the evidence")
        done = self.done(events, "Found the workspace. Run details are missing.")
        self.assertEqual(sum(kind == "tool" for kind, _ in events), 3)
        final = upstream.requests[2].json_body
        self.assertNotIn("tools", final)
        self.assertIn("what you could not verify", final["messages"][0]["content"])
        self.assertFalse(json.loads(final["messages"][-1]["content"])["ok"])
        self.assertEqual(final["messages"][-1]["tool_call_id"], calls[-1].id)
        self.assertNotIn("continue", done)
        self.done(self.ask("New question", session_id=done["session_id"]), "A new answer.")
        self.assertEqual(len(upstream.requests), 4)

    def test_prefetch_scopes_prompt_across_selections_in_the_same_session(self) -> None:
        self.seed_runs()
        foreign = self.root / "other-workspace"
        self.studio.store.create_run(foreign, self.repo / "README.md", run_id="foreign-run-marker")
        responses = [f"{RUN_A} exited 17.", f"{RUN_B} is running.", "Diagnosis read.", "General answer.",
                     "Invalid task.", "Foreign run."]
        upstream = self.enterContext(MockChatCompletionsServer(map(completion, responses)))
        self.api_settings(upstream)
        selections: list[AssistantView] = [
            VIEW_A, {"run_id": RUN_B}, {"run_id": RUN_A}, {}, {"run_id": RUN_A, "task_id": TASK_B},
            {"run_id": "foreign-run-marker"},
        ]
        session_id = None
        for idx, (view, reply) in enumerate(zip(selections, responses, strict=True)):
            done = self.done(self.ask(f"Question {idx}", view=view, session_id=session_id), reply)
            self.assertEqual(done["tier"], "page_only")
            if session_id is not None:
                self.assertEqual(done["session_id"], session_id)
            session_id = done["session_id"]

        bodies = [request.json_body for request in upstream.requests]
        for body in bodies:
            self.assertNotIn("tools", body)
        a, b, failed, *unselected = [body["messages"][-1]["content"] for body in bodies]
        facts = json.loads(a)["current_view_facts"]
        self.assertEqual(set(facts), {"get_task_detail", "get_run_state"})
        self.assertEqual(facts["get_task_detail"]["data"]["receipts"][0]["exit_code"], 17)
        self.assertIn(ALPHA_COMMAND, a)
        self.assertNotIn(RUN_B, json.dumps(bodies[0]))
        self.assertEqual(set(json.loads(b)["current_view_facts"]), {"get_run_state"})
        self.assertIn("beta-record-marker", b)
        for earlier in (RUN_A, TASK_A, ALPHA_COMMAND, "alpha-record-marker"):
            self.assertNotIn(earlier, json.dumps(bodies[1]))
        self.assertEqual(set(json.loads(failed)["current_view_facts"]), {"get_run_state", "get_failure_diagnosis"})
        self.assertNotIn(RUN_B, json.dumps(bodies[2]))
        self.assertEqual(unselected, ["Question 3", "Question 4", "Question 5"])
        for body in bodies[3:]:
            for marker in (RUN_A, TASK_A, RUN_B, TASK_B, "foreign-run-marker", "workspace-document-marker", str(self.repo)):
                self.assertNotIn(marker, json.dumps(body))

    def test_default_prefers_a_probed_api_without_an_implicit_probe(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([completion("Verified API.")]))
        self.api_settings(upstream, mode="default")
        with patch.object(cli_registry, "scan_host_clis", side_effect=AssertionError("unexpected CLI scan")):
            done = self.done(self.ask("Default channel?"), "Verified API.")
        self.assertEqual(done["tier"], "page_only")
        self.assertEqual(len(upstream.requests), 1)

    def test_default_considers_probed_named_providers_in_model_list_order(self) -> None:
        first = self.enterContext(MockChatCompletionsServer([completion("First verified provider.")]))
        second = self.enterContext(MockChatCompletionsServer([]))
        self.project_config.write_text(
            f'[providers.first]\ntype = "http"\nbase_url = "{first.base_url}"\napi_key_env = ""\n'
            f'[providers.second]\ntype = "http"\nbase_url = "{second.base_url}"\napi_key_env = ""\n'
            '[roles.first]\nprovider = "first"\nmodel = "fixture-first"\n'
            '[roles.second]\nprovider = "second"\nmodel = "fixture-second"\n', encoding="utf-8",
        )
        probe = ProbeResult(True, False, False, False, "2026-12-06T00:00:00Z")
        assistant_config.save(AssistantConfig(
            mode="default", api=ApiConfig(source="second", model="fixture-second"),
            probes={(second.base_url, "fixture-second"): probe, (first.base_url, "fixture-first"): probe},
        ), self.settings)
        self.done(self.ask("Choose a ready provider"), "First verified provider.")
        self.assertEqual([request.json_body["model"] for request in first.requests], ["fixture-first"])
        self.assertEqual(second.requests, [])
        self.assertEqual([row["provider"] for row in self.usage_rows()], ["first"])

    def test_cli_default_fallback_uses_read_only_flags_and_current_view(self) -> None:
        self.seed_runs()
        record = self.cli_stub(default=True)
        done = self.done(self.ask("What failed?", view=VIEW_A), "CLI answer")
        self.assertEqual(done["tier"], "cli_page_only")
        self.assertEqual(done["usage"], {"prompt_tokens": 8, "completion_tokens": 2})
        receipt = json.loads(record.read_bytes())
        self.assertTrue(receipt["viewed"])
        self.assertFalse(receipt["other"])
        self.assertIn("--ephemeral", receipt["argv"])
        self.assertIn("read-only", receipt["argv"])
        self.assertNotIn("workspace-write", receipt["argv"])
        cwd = Path(receipt["cwd"])
        self.assertFalse(cwd.is_relative_to(self.repo))
        self.assertFalse(cwd.exists())
        [row] = self.usage_rows()
        self.assertEqual((row["channel"], row["provider"], row["model"]), ("cli", "codex_sub", "fixture-cli@high"))

    def test_context_error_compacts_and_retries_once_with_separate_usage_rows(self) -> None:
        early_text = "original-continuity-marker " + "early data " * 300
        summary = "Remember the earlier continuity marker."
        upstream = self.enterContext(MockChatCompletionsServer([
            completion("Earlier answer."),
            MockResponse.from_json({"error": {"code": "context_length_exceeded"}}, status=400),
            completion(summary), completion("Answer after retry."),
        ]))
        self.api_settings(upstream)
        session_id = self.done(self.ask(early_text), "Earlier answer.")["session_id"]
        events = self.ask("A later question", session_id=session_id)
        done = self.done(events, "Answer after retry.")
        self.assertEqual(done["usage"], {key: value * 2 for key, value in USAGE.items()})
        _, failing_request, summary_request, retry = [request.json_body for request in upstream.requests]
        self.assertIn(early_text, failing_request["messages"][1]["content"])
        self.assertIn(early_text, summary_request["messages"][-1]["content"])
        self.assertIn("commands and their exit codes", summary_request["messages"][-1]["content"])
        self.assertIn(summary, retry["messages"][1]["content"])
        self.assertEqual(retry["messages"][-1]["content"], "A later question")
        self.assertNotIn(early_text, json.dumps(retry))
        [divider] = [payload["divider"] for kind, payload in events if kind == "status" and "divider" in payload]
        self.assertEqual(divider["kind"], "compacted")
        self.assertEqual(divider["archived_messages"][0]["content"], early_text)
        self.assertEqual([row["tokens"] for row in self.usage_rows()], [USAGE, None, USAGE, USAGE])

    def test_context_threshold_compacts_before_sending_and_reuses_the_summary(self) -> None:
        early_text = "A long first question. " * 50
        upstream = self.enterContext(MockChatCompletionsServer([
            completion("A first answer. " * 40), completion("Earlier question condensed."),
            completion("Second answer."), completion("Third answer."),
        ]))
        self.api_settings(upstream, advanced=AdvancedConfig(context_window_tokens=1500, compact_ratio=0.8))
        session_id = self.done(self.ask(early_text), "A first answer. " * 40)["session_id"]
        self.done(self.ask("Second question", session_id=session_id), "Second answer.")
        self.done(self.ask("Third question", session_id=session_id), "Third answer.")
        self.assertEqual(len(upstream.requests), 4)
        self.assertIn(early_text, upstream.requests[1].json_body["messages"][-1]["content"])
        third = upstream.requests[3].json_body
        self.assertNotIn(early_text, json.dumps(third))
        self.assertIn("Earlier question condensed.", json.dumps(third))

    def test_stop_disconnects_http_stream_and_plain_http_before_two_seconds(self) -> None:
        for streamed in (True, False):
            with self.subTest(streamed=streamed):
                usage_before = len(self.usage_rows())
                if streamed:
                    before_waiting = [MockResponse(sse_chunks=fragmented_tools([
                        tool_call("before-stop", "get_studio_context"),
                    ]))]
                    waiting = MockResponse(sse_chunks=[delta(content="Partial"), delta(content=" too late")],
                                           chunk_delay_sec=15)
                    following = MockResponse(sse_chunks=[delta(content="Ready again.")])
                else:
                    before_waiting = []
                    waiting = completion("Too late", delay_sec=15)
                    following = completion("Ready again.")
                waiting_index = len(before_waiting)
                with MockChatCompletionsServer([*before_waiting, waiting, following]) as upstream:
                    self.api_settings(upstream, stream=streamed, tools=True)
                    with self.request(CHAT, {"message": "Wait for stop"}) as response:
                        event, status = self.frame(response)
                        self.assertEqual(event, "status")
                        session_id = status["session_id"]
                        self.until(lambda: len(upstream.requests) > waiting_index)
                        if streamed:
                            self.assertEqual([self.frame(response)[0] for _ in range(4)], ["status", "status", "tool", "delta"])
                        with self.request(CHAT, {"session_id": session_id, "message": "Overlap"}) as conflict:
                            self.assertEqual((conflict.status, json.load(conflict)["code"]), (409, "SESSION_BUSY"))
                        started = time.monotonic()
                        self.stop_chat(session_id)
                        stopped = self.events(response)[-1]
                        self.assertEqual((stopped[0], stopped[1]["stopped"]), ("done", True))
                        self.assertEqual(stopped[1]["text"], "Partial" if streamed else "")
                        request = upstream.requests[waiting_index]
                        self.assertTrue(request.wait(max(0, 2 - (time.monotonic() - started))))
                        self.assertLess(time.monotonic() - started, 2)
                        self.assertTrue(request.client_disconnected)
                    self.assertTrue(self.usage_rows()[-1]["stopped"])
                    self.assertEqual(len(self.usage_rows()) - usage_before, len(upstream.requests))
                    self.assertEqual(len(upstream.requests), waiting_index + 1)
                    self.done(self.ask("Ask again", session_id=session_id), "Ready again.")
                    self.assertFalse(self.usage_rows()[-1]["stopped"])

    def test_stop_terminates_the_cli_before_two_seconds_and_keeps_session_usable(self) -> None:
        record = self.cli_stub()
        with self.request(CHAT, {"message": "Wait for stop"}) as response:
            _, status = self.frame(response)
            session_id = status["session_id"]
            self.until(record.exists)
            receipt = json.loads(record.read_bytes())
            with _watch_process(receipt["pid"]) as alive:
                self.assertTrue(alive())
                started = time.monotonic()
                self.stop_chat(session_id)
                event, result = self.events(response)[-1]
                self.assertEqual((event, result["stopped"]), ("done", True))
                self.assertFalse(alive())
                self.assertLess(time.monotonic() - started, 2)
            self.assertFalse(Path(receipt["cwd"]).exists())
        self.assertTrue(self.usage_rows()[-1]["stopped"])
        self.done(self.ask("Ask again", session_id=session_id), "CLI answer")
        self.assertFalse(self.usage_rows()[-1]["stopped"])

    def test_thirty_idle_turns_and_a_followup_have_no_tool_or_compaction_events(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer(completion("Hello!") for _ in range(31)))
        self.api_settings(upstream, tools=True)
        session_id = None
        for index in range(31):
            events = self.ask(f"A small question {index}", session_id=session_id)
            done = self.done(events, "Hello!")
            session_id = done["session_id"]
            self.assertEqual([kind for kind, _ in events], ["status", "status", "delta", "done"])
        self.assertEqual(len(upstream.requests), 31)
        self.assertEqual(len(upstream.requests[-1].json_body["messages"]), 62)
        self.assertEqual(len(self.usage_rows()), 31)

    def test_secret_and_oversize_questions_get_400_before_the_model_is_called(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([]))
        self.api_settings(upstream, advanced=AdvancedConfig(max_message_chars=50))
        literal = "fixture-private-local-secret"
        credentials.save_credentials({"VIBEBATON_ASSISTANT_API_KEY": literal})
        for message in ("sk-fixtureabcdefghijklmn", literal, "x" * 51):
            with self.subTest(message=message), self.request(CHAT, {"message": message}) as response:
                self.assertEqual(response.status, 400)
                self.assertNotIn(message.encode(), response.read())
        self.assertEqual(upstream.requests, [])
        self.assertEqual(self.usage_rows(), [])

    def test_unknown_and_invalid_tool_arguments_get_structured_rejections(self) -> None:
        unknown = tool_call("unregistered", "unknown_fixture_tool")
        broken = ToolCall("bad-json", "get_run_state", '{"run_id":')
        upstream = self.enterContext(MockChatCompletionsServer([
            tool_round(unknown, broken), completion("Those reads could not be completed."),
        ]))
        self.api_settings(upstream, tools=True)
        events = self.ask("Try the fixture tools")
        self.done(events, "Those reads could not be completed.")
        self.assertEqual([body["ok"] for event, body in events if event == "tool"], [False, False])
        for message, call, reason in zip(upstream.requests[1].json_body["messages"][-2:], (unknown, broken),
                                         ("Unknown tool.", "Tool arguments must be valid JSON."), strict=True):
            self.assertEqual(message["tool_call_id"], call.id)
            self.assertEqual(json.loads(message["content"]), {
                "ok": False, "data": {"tool": call.name, "reason": reason}, "redacted": 0, "truncated": None,
            })

    def test_terminal_model_error_is_sanitized_and_releases_the_session(self) -> None:
        secret = "sk-fixtureabcdefghijklmn"
        upstream = self.enterContext(MockChatCompletionsServer([
            MockResponse.from_json({"error": f"echoed model credential {secret}"}, status=401), completion("Recovered"),
        ]))
        self.api_settings(upstream)
        events = self.ask("Trigger a model error")
        self.assertEqual(events[-1][0], "error")
        self.assertIn("401", events[-1][1]["error"])
        self.assertNotIn(secret, json.dumps(events))
        self.done(self.ask("Retry", session_id=events[-1][1]["session_id"]), "Recovered")
        self.assertEqual([row["tokens"] for row in self.usage_rows()], [None, USAGE])


class AssistantModelsRouteTests(AssistantChatCase):
    """GET /api/assistant/models follows the chat readiness and survives model discovery failures."""

    MODELS = "/api/assistant/models"
    DSH_WORKSPACE_READINESS = [
        {"provider_id": "dsh_opencode", "kind": "cli", "provider_ready": True, "credential_ready": True},
        {"provider_id": "workspace_http", "kind": "http", "provider_ready": True, "credential_ready": False},
    ]

    def ready_dsh(self) -> None:
        """Make the host scan report a locally configured DSH without an OPENCODE_API_KEY."""
        self.enterContext(patch.object(
            cli_registry, "resolve_cli_binary",
            side_effect=lambda name: f"/fake/bin/{name}" if name in {"node", "dsh"} else None,
        ))
        self.enterContext(patch.object(cli_registry, "_probe", return_value=(0, "dsh 9.9.9")))
        self.project_config.write_text(
            '[providers.dsh_opencode]\ncommand = ["dsh", "--profile", "headless"]\n'
            '[providers.workspace_http]\ntype = "http"\nbase_url = "https://workspace.example/v1"\n'
            'api_key_env = "OPENAI_API_KEY"\n', encoding="utf-8",
        )

    def test_dsh_ready_from_local_profile_without_opencode_key_is_listed(self) -> None:
        self.assertNotIn("OPENCODE_API_KEY", os.environ)
        self.ready_dsh()

        status, body = self.get(self.MODELS)

        self.assertEqual(status, 200, body)
        [dsh] = [cli for cli in body["clis"] if cli["name"] == "dsh_opencode"]
        self.assertEqual(dsh["tool"], "dsh")
        self.assertTrue(dsh["args"])
        self.assertNotIn("OPENCODE_API_KEY", json.dumps(body))
        self.assertEqual(body["readiness"], self.DSH_WORKSPACE_READINESS)

    def test_offline_readiness_includes_unavailable_workspace_providers(self) -> None:
        self.project_config.write_text(
            '[providers.claude_sub]\ncommand = ["claude", "-p"]\n'
            '[providers.codex_sub]\ncommand = ["codex", "exec"]\n'
            '[providers.workspace_http]\ntype = "http"\nbase_url = "https://workspace.example/v1"\n'
            'api_key_env = "OPENAI_API_KEY"\n', encoding="utf-8",
        )
        scan: cli_registry.CliScanResult = {
            "drivers": [{
                "id": "codex", "status": "installed_unauthenticated", "binary_path": "/fake/bin/codex",
                "version": "1.0", "prereq_missing": [], "reason_en": "Sign in to Codex", "reason_zh": "",
            }],
            "http_api_keys_present": [], "scanned_at": 123.0,
        }
        with patch.object(cli_registry, "scan_host_clis", return_value=scan) as scan_host:
            status, body = self.get(self.MODELS)

        self.assertEqual(status, 200, body)
        self.assertEqual(body["clis"], [])
        self.assertEqual(body["readiness"], [
            {"provider_id": "claude_sub", "kind": "cli", "provider_ready": False, "credential_ready": False},
            {"provider_id": "codex_sub", "kind": "cli", "provider_ready": True, "credential_ready": False},
            {"provider_id": "workspace_http", "kind": "http", "provider_ready": True, "credential_ready": False},
        ])
        scan_host.assert_called_once()

    def test_custom_endpoint_401_keeps_workspace_providers_and_ready_clis(self) -> None:
        self.ready_dsh()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(upstream.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(upstream.shutdown)
        assistant_config.save(AssistantConfig(mode="api", api=ApiConfig(
            base_url=f"http://127.0.0.1:{upstream.server_port}/v1", model="fixture-model",
        )), self.settings)

        status, body = self.get(self.MODELS)

        self.assertEqual(status, 502, body)
        self.assertIn("HTTP 401", body["error"])
        self.assertIn("workspace_http", [provider["name"] for provider in body["providers"]])
        self.assertIn("dsh_opencode", [cli["name"] for cli in body["clis"]])
        self.assertEqual(body["readiness"], self.DSH_WORKSPACE_READINESS)
        self.assertEqual(body["models"], [])
        self.assertTrue(body["allow_manual"])

    def test_invalid_saved_endpoint_keeps_local_options_and_reports_400(self) -> None:
        self.ready_dsh()
        assistant_config.save(AssistantConfig(mode="api", api=ApiConfig(
            base_url="http://localhost:bad/v1", model="fixture-model",
        )), self.settings)

        status, body = self.get(self.MODELS)

        self.assertEqual(status, 400, body)
        self.assertIn("API base URL", body["error"])
        self.assertIn("workspace_http", [provider["name"] for provider in body["providers"]])
        self.assertIn("dsh_opencode", [cli["name"] for cli in body["clis"]])
        self.assertEqual(body["readiness"], self.DSH_WORKSPACE_READINESS)
        self.assertEqual(body["models"], [])
        self.assertTrue(body["allow_manual"])


class AssistantUsageRouteTests(AssistantChatCase):
    """GET /api/assistant/usage aggregates the local ledger and never returns message text."""

    URL = "/api/assistant/usage"
    ZERO = {"calls": 0, "tokens": 0, "reported_cost_usd": 0.0, "unreported_calls": 0}

    def test_usage_summary_counts_calls_tokens_cost_and_unreported_without_text(self) -> None:
        self.local.mkdir(parents=True, exist_ok=True)
        rows = [
            {"tokens": {"prompt_tokens": 10, "completion_tokens": 5}, "reported_cost_usd": 0.25,
             "stopped": False, "message": "fixture-private-message-marker"},
            {"tokens": None, "reported_cost_usd": None, "stopped": True},
            {"tokens": {"prompt_tokens": 2, "completion_tokens": 3}, "reported_cost_usd": 0.0},
            {"tokens": {"prompt_tokens": 4, "completion_tokens": 1}, "reported_cost_usd": 0.5},
            {"tokens": {"prompt_tokens": 1, "completion_tokens": 0}},
        ]
        self.ledger.write_text(
            "\n".join([*(json.dumps(row) for row in rows), "{broken", '["not an object"]']) + "\n",
            encoding="utf-8",
        )

        status, body = self.get(self.URL)

        self.assertEqual(status, 200, body)
        self.assertEqual(body, {
            "calls": 5,
            "tokens": 26,
            "reported_cost_usd": 0.75,
            "unreported_calls": 2,
        })
        self.assertNotIn("fixture-private-message-marker", json.dumps(body))

    def test_usage_summary_reads_the_rotation_backup_and_defaults_to_zero(self) -> None:
        status, body = self.get(self.URL)
        self.assertEqual((status, body), (200, self.ZERO))

        self.local.mkdir(parents=True, exist_ok=True)
        self.ledger.write_text(json.dumps({
            "tokens": {"prompt_tokens": 2, "completion_tokens": 1}, "reported_cost_usd": None,
        }) + "\n", encoding="utf-8")
        self.ledger.with_name("assistant_usage.jsonl.1").write_text(json.dumps({
            "tokens": {"prompt_tokens": 1, "completion_tokens": 1}, "reported_cost_usd": 1.0,
        }) + "\n", encoding="utf-8")

        status, body = self.get(self.URL)

        self.assertEqual(status, 200, body)
        self.assertEqual(body, {
            "calls": 2,
            "tokens": 5,
            "reported_cost_usd": 1.0,
            "unreported_calls": 1,
        })

"""Golden example for the assistant chat SSE contract over real loopback HTTP."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.parse
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.assistant_fixtures import ScriptedModel, ScriptedReply
from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from tests.test_assistant_cli import _watch_process, _write_launcher
import vibebaton.assistant as assistant_module
from vibebaton import assistant_config, cli_registry, cli_runner, credentials, web_assistant, web_server
from vibebaton.assistant_boundaries import BOUNDARY_CREDENTIALS
from vibebaton.assistant_config import AdvancedConfig, ApiConfig, AssistantConfig, AssistantMode, CliConfig, ProbeResult
from vibebaton.assistant_memory import MemoryStore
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
            "header, separator, serialized = prompt.partition('\\n\\nConversation data (JSON):\\n')\n"
            "messages = json.loads(serialized)\n"
            "current = json.loads(messages[-1]['content'])\n"
            "current.pop('studio_directory', None)\n"
            "messages[-1]['content'] = json.dumps(current)\n"
            "scoped_prompt = header + separator + json.dumps(messages)\n"
            "receipt = {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'pid': os.getpid(),\n"
            f"    'viewed': {RUN_A!r} in scoped_prompt and {ALPHA_COMMAND!r} in scoped_prompt,\n"
            f"    'other': {RUN_B!r} in scoped_prompt}}\n"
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
    def test_project_log_records_redacted_turn_and_subsequent_confirmation(self) -> None:
        self.seed_runs()
        secret = "fixture-literally-configured-log-secret"
        credentials.save_credentials({"VIBEBATON_ASSISTANT_API_KEY": secret}, self.studio.credentials_path)
        upstream = self.enterContext(MockChatCompletionsServer([
            MockResponse(sse_chunks=fragmented_tools([
                tool_call("read", "get_run_state", run_id=RUN_A),
                tool_call("budget", "propose_set_budget_profile", profile="eco"),
                tool_call("boundary", "report_boundary", code=BOUNDARY_CREDENTIALS),
            ])),
            MockResponse(sse_chunks=[delta(content=f"Preview ready: {secret[:12]}"), delta(content=secret[12:])]),
        ]))
        self.api_settings(upstream, stream=True, tools=True)
        logs = MemoryStore(self.repo)
        question = "Preview a budget change and show the credentials boundary"
        write_sse = web_server._CanvasRequestHandler._write_sse
        records_at_done: list[int] = []

        def observe_terminal_log(handler: web_server._CanvasRequestHandler, event: str, data: dict[str, Any]) -> None:
            if event == "done":
                records_at_done.append(len(logs.read_session(data["session_id"])))
            write_sse(handler, event, data)

        with patch.object(web_server._CanvasRequestHandler, "_write_sse", observe_terminal_log):
            events = self.ask(question)
        session_id = self.done(events, f"Preview ready: {secret}")["session_id"]
        self.assertEqual(records_at_done, [4])
        [card] = [payload for kind, payload in events if kind == "card"]
        card_id = card["card_id"]
        preview = {
            "card_id": card_id, "action": "set_budget_profile", "scope": "project", "status": "pending",
            "rows": [{"label": "Budget profile", "before": "balanced", "after": "eco"}],
        }
        records = logs.read_session(session_id)
        self.assertEqual(self.get(f"/api/assistant/logs/{session_id}"), (200, records))
        self.assertEqual([{k: v for k, v in record.items() if k not in ("id", "at")} for record in records], [
            {"role": "user", "text": question},
            {"role": "assistant", "text": "Preview ready: [REDACTED]"},
            {"role": "card", "card": preview},
            {"role": "boundary", "code": BOUNDARY_CREDENTIALS, "route": "#/settings/providers"},
        ])
        self.assertEqual(len({record["id"] for record in records}), 4)
        self.assertIn("alpha-record-marker", json.dumps(upstream.requests[1].json_body))
        log_file = logs.directory / "logs" / f"{session_id}.jsonl"
        raw = log_file.read_text(encoding="utf-8")
        self.assertNotIn("alpha-record-marker", raw)
        self.assertNotIn(secret, raw)
        self.assertTrue(all("log_error" not in data for _, data in events))

        with self.request(f"/api/assistant/cards/{card_id}/confirm", {}) as response:
            result = json.load(response)
            self.assertEqual(response.status, 200, result)
            self.assertEqual(result["status"], "executed")
        *original, outcome = logs.read_session(session_id)
        self.assertEqual(original, records)
        self.assertEqual(outcome["role"], "card")
        self.assertEqual(outcome["card"], {**preview, "status": "executed"})

    def test_log_keeps_navigation_in_the_workspace_that_started_the_answer(self) -> None:
        source_secret = "https://fixture.invalid/source-log-secret"
        target_secret = "https://fixture.invalid/target-log-secret"
        self.project_config.write_text(f'[notifications]\nwebhook_url = "{source_secret}"\n', encoding="utf-8")
        target = self.root / "second-workspace"
        target.mkdir()
        (target / "baton.toml").write_text(f'[notifications]\nwebhook_url = "{target_secret}"\n', encoding="utf-8")
        release = threading.Event()
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("nav", "open_view", route="#/blueprint"),), wait_for=release),
            f"Open Blueprint. Fixture values: {source_secret} and {target_secret}.",
        ])
        upstream = self.enterContext(MockChatCompletionsServer([]))
        self.api_settings(upstream, stream=True, tools=True)
        with (patch.object(web_assistant, "chat_completions", model.http),
              self.request(CHAT, {"message": "Where can I open Blueprint?"}) as response):
            event, start = self.frame(response)
            self.assertEqual(event, "status")
            try:
                self.assertTrue(model.started.wait(5))
                with self.request("/api/workspace/select", {"path": str(target)}) as selection:
                    payload = json.load(selection)
                    self.assertEqual(selection.status, 200, payload)
            finally:
                release.set()
            events = self.events(response)
        done = events[-1][1]
        self.assertEqual((events[-1][0], done["workspace"]), ("done", start["workspace"]))
        session_id = done["session_id"]
        records = MemoryStore(self.repo).read_session(session_id)
        self.assertEqual([record["role"] for record in records], ["user", "assistant", "navigate"])
        self.assertEqual(records[1]["text"], "Open Blueprint. Fixture values: [REDACTED] and [REDACTED].")
        self.assertEqual(records[-1]["route"], "#/blueprint")
        self.assertEqual(MemoryStore(target).read_session(session_id), [])

    def test_temporary_chat_keeps_navigation_out_of_project_logs(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([
            tool_round(tool_call("nav", "open_view", route="#/blueprint")), completion("Open Blueprint."),
        ]))
        self.api_settings(upstream, tools=True)
        with self.request(CHAT, {"message": "Find Blueprint", "mode": "temporary"}) as response:
            events = self.events(response)
        self.done(events, "Open Blueprint.")
        self.assertIn("navigate", [event for event, _ in events])
        self.assertFalse(MemoryStore(self.repo).directory.exists())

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
            current = json.loads(body["messages"][-1]["content"])
            current.pop("studio_directory", None)
            body["messages"][-1]["content"] = json.dumps(current, ensure_ascii=False)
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
        self.assertEqual([json.loads(item) for item in unselected], [{"question": f"Question {idx}"} for idx in (3, 4, 5)])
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

    def test_cli_answers_use_the_assistant_timeout_not_the_build_role_timeouts(self) -> None:
        self.seed_runs()
        self.cli_stub(default=True)
        seen: list[tuple[int | None, int | None]] = []
        original = assistant_module.run_read_only_cli

        def spy(provider, *args, **kwargs):  # type: ignore[no-untyped-def]
            seen.append((provider.stall_timeout_sec, provider.hard_timeout_sec))
            return original(provider, *args, **kwargs)

        with patch.object(assistant_module, "run_read_only_cli", side_effect=spy):
            self.done(self.ask("What failed?", view=VIEW_A), "CLI answer")
        limit = assistant_module.ASSISTANT_CLI_TIMEOUT_SEC
        self.assertEqual(seen, [(limit, limit)])

    def test_rate_limited_chat_forwards_provider_retry_after_without_provider_body(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([MockResponse.from_json(
            {"error": {"message": "internal-provider-detail"}}, status=429, headers={"Retry-After": "15"},
        )]))
        self.api_settings(upstream)
        terminal, payload = self.ask("Test quota")[-1]
        self.assertEqual(terminal, "error")
        self.assertEqual(payload["provider"], "custom")
        self.assertEqual(payload["retry_after_sec"], 15)
        self.assertNotIn("internal-provider-detail", json.dumps(payload))

    def test_multi_step_telemetry_separates_context_usage_and_costs(self) -> None:
        self.seed_runs()
        self.studio.store.log_event(RUN_A, "milestone_rejected", milestone_id="M1")
        first_usage = {"prompt_tokens": 90, "completion_tokens": 6,
                       "prompt_tokens_details": {"cached_tokens": 20}}
        final_usage = {"prompt_tokens": 120, "completion_tokens": 10,
                       "prompt_tokens_details": {"cached_tokens": 40}}
        upstream = self.enterContext(MockChatCompletionsServer([
            MockResponse(sse_chunks=fragmented_tools([
                tool_call("run", "get_run_state", run_id=RUN_A),
            ]) + [{"usage": first_usage}]),
            MockResponse(sse_chunks=[
                delta(content="Run "), delta(content="reviewed."), {"usage": final_usage},
            ], chunk_delay_sec=0.01),
            MockResponse(sse_chunks=[delta(content="Done."), {"usage": {
                **final_usage, "billed_cost_usd": 0.012,
            }}]),
        ]))
        api = ApiConfig(base_url=upstream.base_url, model="kimi-k2.5")
        probe = ProbeResult(True, True, True, True, "2026-12-06T00:00:00Z")
        assistant_config.save(AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}), self.settings)

        first = self.done(self.ask("What happened?", view=VIEW_A), "Run reviewed.")
        current = first["telemetry"]
        self.assertEqual(current["context_prompt_tokens"], 120)
        self.assertEqual(current["context_source"], "provider")
        self.assertEqual(current["total_input_tokens"], 210)
        self.assertEqual(current["cached_tokens"], 60)
        self.assertEqual(current["output_tokens"], 16)
        self.assertEqual(current["steps"], 2)
        self.assertIsNotNone(current["ttft_ms"])
        self.assertGreater(current["tps"], 0)
        self.assertIsNotNone(current["tool_ms"])
        self.assertGreater(current["context_parts"]["tools"], 0)
        self.assertAlmostEqual(current["turn_cost_usd"], 0.000144)
        self.assertAlmostEqual(current["cache_savings_usd"], 0.000030)
        self.assertEqual(current["cost_source"], "api_estimate")
        self.assertIn("Why was M1 sent back?", first["suggestions"])

        second = self.done(self.ask("And now?", session_id=first["session_id"], view=VIEW_A), "Done.")
        cost = second["telemetry"]
        self.assertEqual(cost["cost_source"], "billed")
        self.assertEqual(cost["turn_cost_usd"], 0.012)
        self.assertAlmostEqual(cost["session_cost_usd"], 0.012144)
        self.assertAlmostEqual(cost["total_cost_usd"], 0.012144)
        self.assertEqual(cost["total_cost_source"], "api_estimate")
        status, history = self.get(f"{CHAT}/{first['session_id']}/telemetry")
        self.assertEqual(status, 200)
        self.assertEqual(history["turns"], [current, cost])

    def test_telemetry_enforces_expected_workspace_query_parameter(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([completion("Ready.")]))
        self.api_settings(upstream)
        session_id = self.done(self.ask("Ping"), "Ready.")["session_id"]

        valid = urllib.parse.urlencode({
            "expected_workspace": json.dumps({
                "path": str(self.studio.repo_path), "generation": self.studio.workspace_generation,
            }),
        })
        status, body = self.get(f"{CHAT}/{session_id}/telemetry?{valid}")
        self.assertEqual(status, 200, body)
        self.assertEqual(len(body["turns"]), 1)

        stale = urllib.parse.urlencode({
            "expected_workspace": json.dumps({
                "path": str(self.studio.repo_path), "generation": self.studio.workspace_generation + 1,
            }),
        })
        status, body = self.get(f"{CHAT}/{session_id}/telemetry?{stale}")
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "WORKSPACE_CHANGED")

        invalid = urllib.parse.urlencode({"expected_workspace": "{not-json"})
        status, body = self.get(f"{CHAT}/{session_id}/telemetry?{invalid}")
        self.assertEqual(status, 400, body)

    def test_manual_compaction_preserves_archived_text_and_can_only_run_once_per_turn(self) -> None:
        original = "Recoverable early evidence. " * 50
        upstream = self.enterContext(MockChatCompletionsServer([
            completion("Initial answer."), completion("Recent answer."),
            completion("Early evidence retained in summary."), completion("Uses the summary."),
        ]))
        self.api_settings(upstream)
        session_id = self.done(self.ask(original), "Initial answer.")["session_id"]
        latest = self.done(self.ask("Recent question.", session_id=session_id), "Recent answer.")

        with self.request(f"{CHAT}/{session_id}/compact", {}) as response:
            self.assertEqual(response.status, 200)
            payload = json.load(response)
        self.assertEqual(payload["divider"]["kind"], "compacted")
        self.assertEqual(payload["divider"]["archived_messages"][0]["content"], original)
        self.assertEqual(payload["retained_turns"], 1)
        self.assertGreater(payload["released_tokens"], 0)
        self.assertEqual(payload["before_tokens"], latest["telemetry"]["context_prompt_tokens"])
        self.assertEqual(payload["before_tokens"] - payload["after_tokens"], payload["released_tokens"])
        self.assertEqual(payload["telemetry"]["context_prompt_tokens"], payload["after_tokens"])
        with self.request(f"{CHAT}/{session_id}/compact", {}) as response:
            self.assertEqual(response.status, 200)
            self.assertIsNone(json.load(response)["divider"])

        self.done(self.ask("Continue with context.", session_id=session_id), "Uses the summary.")
        self.assertEqual(len(upstream.requests), 4)
        prompt = json.dumps(upstream.requests[-1].json_body)
        self.assertIn("Early evidence retained in summary.", prompt)
        self.assertNotIn(original, prompt)
        code, history = self.get(f"{CHAT}/{session_id}/telemetry")
        self.assertEqual(code, 200)
        self.assertEqual(history["compaction"]["released_tokens"], payload["released_tokens"])
        self.assertNotIn(original, json.dumps(history))
        session = self.studio.assistant_sessions.get(session_id)
        assert session is not None
        archived = assistant_module.session_telemetry(session, include_archives=True)
        self.assertEqual(archived["compaction"]["divider"]["archived_messages"][0]["content"], original)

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
        self.assertEqual(done["telemetry"]["context_prompt_tokens"], USAGE["prompt_tokens"])
        self.assertEqual(done["telemetry"]["total_input_tokens"], 2 * USAGE["prompt_tokens"])
        self.assertEqual(done["telemetry"]["steps"], 3)
        self.assertIn("compacting", [payload.get("phase") for name, payload in events if name == "status"])
        _, failing_request, summary_request, retry = [request.json_body for request in upstream.requests]
        self.assertIn(early_text, failing_request["messages"][1]["content"])
        self.assertIn(early_text, summary_request["messages"][-1]["content"])
        self.assertIn("commands and their exit codes", summary_request["messages"][-1]["content"])
        self.assertIn(summary, retry["messages"][1]["content"])
        current = json.loads(retry["messages"][-1]["content"])
        current.pop("studio_directory", None)
        self.assertEqual(current, {"question": "A later question"})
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
        # The 4,784-token threshold sits between the first request (about 4,620) and the second (about 4,950).
        # The compacted third request (about 4,100) stays well below it, so small prompt additions do not matter.
        self.api_settings(upstream, advanced=AdvancedConfig(context_window_tokens=5980, compact_ratio=0.8))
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
                        records = MemoryStore(self.repo).read_session(session_id)
                        expected = [("user", "Wait for stop")]
                        if streamed:
                            expected.append(("assistant", "Partial"))
                        self.assertEqual([(record["role"], record["text"]) for record in records], expected)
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
        self.assertTrue(all("log_error" not in data for _, data in events))
        records = MemoryStore(self.repo).read_session(events[-1][1]["session_id"])
        self.assertEqual([(record["role"], record["text"]) for record in records], [("user", "Trigger a model error")])
        self.done(self.ask("Retry", session_id=events[-1][1]["session_id"]), "Recovered")
        self.assertEqual([row["tokens"] for row in self.usage_rows()], [None, USAGE])

    def test_log_write_failure_only_marks_the_terminal_event(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([
            completion("Answer delivered."), MockResponse.from_json({"error": "Fixture rejected"}, status=401),
            completion("Next answer."),
        ]))
        self.api_settings(upstream)
        with patch.object(MemoryStore, "append_records", side_effect=OSError("private filesystem detail")) as append:
            done = self.ask("A successful question")
            error = self.ask("A failing question")
            self.assertEqual(append.call_count, 2)
        self.done(done, "Answer delivered.")
        self.assertEqual((error[-1][0], error[-1][1]["code"]), ("error", "MODEL_ERROR"))
        for events in (done, error):
            self.assertEqual([kind for kind, data in events if "log_error" in data], [events[-1][0]])
            self.assertNotIn("private filesystem detail", json.dumps(events))
        next_turn = self.ask("Try again", session_id=done[-1][1]["session_id"])
        self.done(next_turn, "Next answer.")
        self.assertTrue(all("log_error" not in data for _, data in next_turn))

    def test_error_without_text_keeps_only_the_user_record_after_emitting_a_card(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([
            tool_round(tool_call("budget", "propose_set_budget_profile", profile="eco")),
            MockResponse.from_json({"error": "Fixture rejected"}, status=401),
        ]))
        self.api_settings(upstream, tools=True)
        question = "Preview a budget change"
        events = self.ask(question)
        self.assertIn("card", [event for event, _ in events])
        self.assertNotIn("delta", [event for event, _ in events])
        event, error = events[-1]
        self.assertEqual(event, "error")
        [record] = MemoryStore(self.repo).read_session(error["session_id"])
        self.assertEqual((record["role"], record["text"]), ("user", question))


class AssistantModelsRouteTests(AssistantChatCase):
    """GET /api/assistant/models follows the chat readiness and survives model discovery failures."""

    MODELS = "/api/assistant/models"
    DSH_WORKSPACE_READINESS = [
        {"provider_id": "dsh_opencode", "kind": "cli", "provider_ready": True, "credential_ready": True},
        {"provider_id": "workspace_http", "kind": "http", "provider_ready": True, "credential_ready": False},
    ]

    def ready_dsh(self) -> None:
        """Make the host scan report a locally configured DSH without an OPENCODE_API_KEY."""
        # The local DSH profile holds the key: it is registered under refs in DSH's own credential file.
        dsh_credentials = Path(self.enterContext(tempfile.TemporaryDirectory())) / ".credentials.yaml"
        dsh_credentials.write_text("refs:\n  OPENCODE_API_KEY:\n    source: keychain\n", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {"VIBEBATON_DSH_CREDENTIALS": str(dsh_credentials)}))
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

    # HTTP discovery must not start the developer's installed CLI tools.
    @patch.object(cli_registry, "resolve_cli_binary", new=lambda binary: None)
    def test_auto_discovers_builtin_http_providers_from_credentials_and_env(self) -> None:
        secret_openai = "sk-openai-fixture-secret-value-123"
        secret_deepseek = "sk-deepseek-fixture-secret-value-456"
        credentials.save_credentials(
            {"OPENAI_API_KEY": secret_openai, "ANTHROPIC_API_KEY": "sk-ant-fixture-secret-789"},
            credentials_path=self.local / "credentials.json",
        )
        self.enterContext(patch.dict(os.environ, {"DEEPSEEK_API_KEY": secret_deepseek}))

        status, body = self.get(self.MODELS)

        self.assertEqual(status, 200, body)
        providers = body["providers"]
        by_name = {item["name"]: item for item in providers}
        self.assertIn("openai_http", by_name)
        self.assertIn("anthropic_http", by_name)
        self.assertIn("deepseek_http", by_name)
        self.assertIn("opencode_http", by_name)
        self.assertNotIn("gemini_http", by_name)

        self.assertTrue(by_name["openai_http"]["configured"])
        self.assertTrue(by_name["anthropic_http"]["configured"])
        self.assertTrue(by_name["deepseek_http"]["configured"])
        self.assertFalse(by_name["opencode_http"]["configured"])

        # Configured providers must be ordered before unconfigured ones.
        configured_indices = [idx for idx, item in enumerate(providers) if item["configured"]]
        unconfigured_indices = [idx for idx, item in enumerate(providers) if not item["configured"]]
        self.assertTrue(configured_indices and unconfigured_indices)
        self.assertLess(max(configured_indices), min(unconfigured_indices))

        # Every discovered provider has non-empty model choices from the catalog.
        self.assertTrue(by_name["openai_http"]["models"])
        self.assertTrue(by_name["anthropic_http"]["models"])
        self.assertTrue(by_name["deepseek_http"]["models"])

        # Neither key names nor secret values appear in the JSON payload.
        serialized = json.dumps(body)
        for forbidden in (
            secret_openai, secret_deepseek, "sk-ant-fixture-secret-789",
            "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY",
        ):
            self.assertNotIn(forbidden, serialized)

    @patch.object(cli_registry, "resolve_cli_binary", new=lambda binary: None)
    def test_builtin_http_provider_respects_baton_toml_override(self) -> None:
        self.project_config.write_text(
            '[providers.openai_http]\n'
            'type = "http"\n'
            'base_url = "https://proxy.example/v1"\n'
            'api_key_env = "OPENAI_API_KEY"\n',
            encoding="utf-8",
        )
        credentials.save_credentials(
            {"OPENAI_API_KEY": "sk-openai-proxy-fixture"},
            credentials_path=self.local / "credentials.json",
        )
        status, body = self.get(self.MODELS)
        self.assertEqual(status, 200, body)
        openai_entries = [p for p in body["providers"] if p["name"] == "openai_http"]
        self.assertEqual(len(openai_entries), 1)
        self.assertEqual(openai_entries[0]["base_url"], "https://proxy.example/v1")
        self.assertTrue(openai_entries[0]["configured"])


class AssistantUsageRouteTests(AssistantChatCase):
    """GET /api/assistant/usage aggregates the local ledger and never returns message text."""

    URL = "/api/assistant/usage"
    ZERO = {"calls": 0, "tokens": 0, "reported_cost_usd": 0.0, "unreported_calls": 0, "models": []}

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
            "models": [{"provider": "", "model": "", "calls": 5, "input_tokens": 17, "output_tokens": 9,
                        "reported_cost_usd": 0.75, "unreported_calls": 2}],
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
        self.assertEqual({key: value for key, value in body.items() if key != "models"}, {
            "calls": 2,
            "tokens": 5,
            "reported_cost_usd": 1.0,
            "unreported_calls": 1,
        })

    def test_usage_is_split_by_model_across_projects_and_can_be_limited_to_recent_days(self) -> None:
        self.local.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)

        def row(days_ago: int, model: str, tokens: int, project: str) -> str:
            return json.dumps({
                "time": (now - timedelta(days=days_ago)).isoformat(), "provider": "openai_http", "model": model,
                "tokens": {"prompt_tokens": tokens, "completion_tokens": 1}, "reported_cost_usd": 0.1, "workspace": project,
            })

        self.ledger.write_text("\n".join([
            row(0, "small", 10, "a"), row(1, "large", 100, "a"), row(2, "large", 100, "b"), row(40, "old", 500, "a"),
        ]) + "\n", encoding="utf-8")

        status, body = self.get(self.URL)
        self.assertEqual(status, 200, body)
        self.assertEqual([(entry["model"], entry["calls"], entry["input_tokens"]) for entry in body["models"]],
                         [("old", 1, 500), ("large", 2, 200), ("small", 1, 10)])
        status, body = self.get(self.URL + "?days=7")
        self.assertEqual([entry["model"] for entry in body["models"]], ["large", "small"])
        self.assertEqual((body["calls"], body["tokens"], body["reported_cost_usd"]), (3, 213, 0.3))
        for days in ("0", "-1", "week", "9" * 4301):
            with self.subTest(days=days[:16]):
                self.assertEqual(self.get(f"{self.URL}?days={days}")[0], 400)

    def test_usage_can_be_limited_to_a_range_that_includes_its_start_and_not_its_end(self) -> None:
        self.local.mkdir(parents=True, exist_ok=True)
        since, until = 1_796_000_000, 1_796_086_400

        def row(model: str, time: object) -> str:
            return json.dumps({"time": time, "provider": "openai_http", "model": model,
                               "tokens": {"prompt_tokens": 1, "completion_tokens": 1}, "reported_cost_usd": 0.1})

        def at(second: float) -> str:
            return datetime.fromtimestamp(second, timezone(timedelta(hours=8))).isoformat()

        self.ledger.write_text("\n".join([
            row("before", at(since - 0.001)), row("first", at(since)), row("last", at(until - 0.001)), row("after", at(until)),
            row("no-time", None), row("bad-time", "yesterday"),
        ]) + "\n", encoding="utf-8")

        status, body = self.get(f"{self.URL}?since={since}&until={until}")
        self.assertEqual(status, 200, body)
        self.assertEqual([entry["model"] for entry in body["models"]], ["first", "last"])
        self.assertEqual((body["calls"], body["tokens"], body["reported_cost_usd"]), (2, 4, 0.2))
        self.assertEqual(self.get(self.URL)[1]["calls"], 6)
        for query in (
            f"since={since}", f"until={until}", f"days=7&since={since}&until={until}", f"since={until}&until={since}",
            f"since={since}&until={since}", f"since=today&until={until}", f"since=nan&until={until}", f"since={since}&until=inf",
            f"since=-1&until={until}", f"since={since}&until=1e12",
        ):
            with self.subTest(query=query):
                self.assertEqual(self.get(f"{self.URL}?{query}")[0], 400)


class PersonaPreviewTests(AssistantChatCase):
    """POST /api/assistant/profile/preview sends one short request and saves nothing but its usage."""

    URL = "/api/assistant/profile/preview"
    PROFILE = {"name": "Mira", "avatar": "default", "personality": "Speak like a calm sailor"}

    def test_the_unsaved_persona_reaches_the_current_model_once(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([
            MockResponse(sse_chunks=[delta(content="Steady: the yen amount was cut off.")]),
        ]))
        self.api_settings(upstream, stream=True, tools=True)
        with self.request(self.URL, {"profile": self.PROFILE, "locale": "en"}) as response:
            body = json.load(response)
        self.assertEqual(body["text"], "Steady: the yen amount was cut off.")
        self.assertTrue(body["model"])
        [sent] = upstream.requests
        messages = sent.json_body["messages"]
        self.assertIn("calm sailor", messages[0]["content"])
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertEqual(len(self.usage_rows()), 1)
        self.assertFalse((self.local / "assistant_profile.json").exists())

    def test_without_a_ready_model_or_with_a_bad_persona_nothing_is_sent(self) -> None:
        # An endpoint that was never checked is not ready, and an explicit choice never falls back to another tool.
        assistant_config.save(AssistantConfig(mode="api", api=ApiConfig(base_url="http://127.0.0.1:1", model="x")), self.settings)
        for body, status in (({"profile": {**self.PROFILE, "personality": ""}}, 400), ({"profile": self.PROFILE}, 502)):
            with self.subTest(status=status), self.request(self.URL, body) as response:
                self.assertEqual(response.status, status)
        self.assertEqual(self.usage_rows(), [])

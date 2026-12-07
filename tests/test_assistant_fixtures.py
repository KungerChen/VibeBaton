"""Golden examples for the Studio assistant acceptance fixtures."""

from __future__ import annotations

import http.client
import json
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from tests.assistant_fixtures import (
    WORKSPACE_FAST_MODEL, WORKSPACE_MODEL, WORKSPACE_RUN_IDS, ScriptedModel, ScriptedReply,
    assistant_mock_model, make_workspace_pair, seed_runs, snapshot_side_effects, write_stub_cli,
)
from vibebaton.assistant_cli import run_read_only_cli
from vibebaton.assistant_tools import REGISTRY, ToolContext, call_tool
from vibebaton.assistant_transport import ChatMessage, ToolCall, ToolSpec, TransportResult, chat_completions
from vibebaton.config import ProviderConfig, parse_config_dict
from vibebaton.evidence import OUTPUT_TAIL_CHARS
from vibebaton.model_catalog import get_model_catalog
from vibebaton.web_server import create_server


class AssistantFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "repo"
        credentials = self.root / "credentials.json"
        self.studio = self.enterContext(create_server(
            self.repo, port=0, credentials_path=credentials,
            assistant_config_path=self.root / "assistant_config.json",
        ))
        self.store = self.studio.store
        self.runs = seed_runs(self.store, self.repo, credentials)
        self.tools = ToolContext(self.store, self.repo, parse_config_dict({}), view={})
        thread = threading.Thread(target=self.studio.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.studio.shutdown)

    def get(self, path: str) -> dict[str, Any]:
        with closing(http.client.HTTPConnection("127.0.0.1", self.studio.server_port, timeout=5)) as client:
            client.request("GET", path)
            with client.getresponse() as response:
                data = json.loads(response.read())
                self.assertEqual(response.status, 200, data)
                return data

    def test_a_has_one_failed_task_with_a_handoff_receipt_and_a_pageable_log(self) -> None:
        a = self.runs
        [task] = self.store.get_tasks(a.run_a)
        self.assertEqual(self.store.get_run(a.run_a)["status"], "FAILED")
        self.assertEqual((task["id"], task["status"]), (a.failed_task_id, "FAILED"))
        self.assertEqual(json.loads(task["spec_json"])["verify_cmd"], a.verify_cmd)

        handoffs = self.get(f"/api/runs/{a.run_a}/handoffs")
        self.assertEqual(handoffs["run_id"], a.run_a)
        [receipt] = handoffs["receipts"]
        self.assertEqual((receipt["scope"], receipt["target_id"]), ("task", a.failed_task_id))
        self.assertFalse(receipt["passed"])
        self.assertEqual(receipt["command"], a.verify_cmd)
        self.assertEqual(receipt["exit_code"], a.exit_code)
        self.assertNotEqual(receipt["exit_code"], 0)
        self.assertIn(receipt, [gate for handoff in handoffs["handoffs"] for gate in handoff["receipts"]])

        detail = call_tool("get_task_detail", self.tools, {"run_id": a.run_a, "task_id": a.failed_task_id})
        self.assertTrue(detail.ok, detail.data)
        [tool_receipt] = detail.data["receipts"]
        fields = ("command", "exit_code", "duration_sec", "output_tail")
        self.assertEqual({key: tool_receipt[key] for key in fields}, {key: receipt[key] for key in fields})
        [started] = [event for event in self.store.get_events(a.run_a) if event["kind"] == "gate_started"]
        self.assertEqual(json.loads(started["payload_json"])["log_key"], a.log_key)
        self.assertIn(tool_receipt["log_key"], (a.log_key, f"event:{started['id']}"))
        log = self.get(f"/api/runs/{a.run_a}/gate-logs/{a.log_key}")
        self.assertGreater(log["size"], 32 * 1024)
        self.assertTrue(log["finished"])
        self.assertEqual(log["exit_code"], a.exit_code)
        self.assertEqual(log["text"].strip()[-OUTPUT_TAIL_CHARS:], receipt["output_tail"])

        args = {"run_id": a.run_a, "log_key": tool_receipt["log_key"]}
        first = call_tool("get_gate_log", self.tools, args)
        self.assertTrue(first.ok, first.data)
        self.assertEqual(first.data["next_offset"], 32 * 1024)
        following = call_tool("get_gate_log", self.tools, {**args, "offset": first.data["next_offset"]})
        self.assertTrue(following.ok, following.data)
        self.assertIsNone(following.data["next_offset"])
        self.assertIn("Checking exported invoice row 0001", first.data["text"])
        self.assertIn("FAIL: fixture export checksum differs", following.data["text"])

        git = subprocess.run(["git", "--no-optional-locks", "-C", str(self.repo), "status", "--porcelain"],
                             check=True, capture_output=True, timeout=15)
        self.assertEqual(git.stdout, b"")

    def test_b_has_only_failed_status(self) -> None:
        run_id = self.runs.run_b
        handoffs = self.get(f"/api/runs/{run_id}/handoffs")
        self.assertEqual(handoffs["run_id"], run_id)
        self.assertEqual(handoffs["receipts"], [])
        for handoff in handoffs["handoffs"]:
            self.assertFalse(handoff["recorded"])
            self.assertEqual(handoff["receipts"], [])
        diagnosis = self.get(f"/api/runs/{run_id}/diagnosis")
        self.assertEqual(diagnosis["facts"]["run"]["status"], "FAILED")
        self.assertEqual(diagnosis["facts"]["run"]["summary"], "")
        self.assertEqual(diagnosis["facts"]["tasks"], [])
        self.assertEqual(diagnosis["facts"]["milestones"], [])
        self.assertEqual(diagnosis["diagnoses"], [])

    def test_tool_model_targets_the_view_and_reads_the_current_tool_receipt(self) -> None:
        runs = self.runs
        names = ("get_run_state", "get_task_detail", "get_failure_diagnosis")
        tools = [REGISTRY[name] for name in names]
        user = ChatMessage("user", json.dumps({
            "question": f"Why did this run stop? I also remember {runs.run_b}.",
            "current_view": {"run_id": runs.run_a, "task_id": runs.failed_task_id},
        }))
        state = call_tool("get_run_state", self.tools, {"run_id": runs.run_a})
        reported_task, command, code = "M9-T03", "python -m unittest check_updated_receipt", 53
        detail = {"ok": True, "data": {
            "run_id": runs.run_a, "task_id": reported_task, "spec": {"verify_cmd": runs.verify_cmd},
            "receipts": [{"command": command, "exit_code": code}],
        }}

        with assistant_mock_model() as model:
            def complete(messages: list[ChatMessage]) -> TransportResult:
                return chat_completions(base_url=model.base_url, model="fixture", messages=messages,
                                        tools=tools, stream=True, timeout_sec=5)

            unselected = complete([ChatMessage("user", f"Tell me about {runs.run_a}")])
            self.assertEqual(unselected.tool_calls, [])
            result = complete([user])
            state_call, detail_call = result.tool_calls
            self.assertEqual([(call.name, json.loads(call.arguments)) for call in result.tool_calls], [
                ("get_run_state", {"run_id": runs.run_a}),
                ("get_task_detail", {"run_id": runs.run_a, "task_id": runs.failed_task_id}),
            ])
            history = [
                user, ChatMessage("assistant", tool_calls=result.tool_calls),
                ChatMessage("tool", json.dumps(asdict(state)), tool_call_id=state_call.id),
                ChatMessage("tool", json.dumps(detail), tool_call_id=detail_call.id),
            ]
            answer = complete(history)

            history.extend([ChatMessage("assistant", answer.text), ChatMessage("user", json.dumps({
                "question": "Why did this one stop?", "current_view": {"run_id": runs.run_b},
            }))])
            result = complete(history)
            self.assertEqual([(call.name, json.loads(call.arguments)) for call in result.tool_calls], [
                ("get_run_state", {"run_id": runs.run_b}),
                ("get_failure_diagnosis", {"run_id": runs.run_b}),
            ])
            history.append(ChatMessage("assistant", tool_calls=result.tool_calls))
            for call in result.tool_calls:
                data = call_tool(call.name, self.tools, json.loads(call.arguments))
                history.append(ChatMessage("tool", json.dumps(asdict(data)), tool_call_id=call.id))
            answer_b = complete(history)

        self.assertEqual(answer.tool_calls, [])
        for value in (runs.run_a, reported_task, command, f"Exit code `{code}`"):
            self.assertIn(value, answer.text)
        for value in (runs.run_b, runs.failed_task_id, runs.verify_cmd, f"Exit code `{runs.exit_code}`"):
            self.assertNotIn(value, answer.text)
        self.assertEqual(answer_b.tool_calls, [])
        self.assertIn(runs.run_b, answer_b.text)
        self.assertIn("`FAILED`", answer_b.text)
        self.assertIn("gate receipt or diagnosis is needed", answer_b.text)
        for value in (runs.run_a, reported_task, command, f"Exit code `{code}`"):
            self.assertNotIn(value, answer_b.text)

    def test_http_and_cli_prefetch_echo_the_current_prompt_facts(self) -> None:
        runs = self.runs
        args = {"run_id": runs.run_a, "task_id": runs.failed_task_id}
        fields = (
            (runs.run_a, "get_task_detail", args),
            (runs.run_b, "get_failure_diagnosis", {"run_id": runs.run_b}),
        )
        calls = self.root / "cli.jsonl"
        launcher = write_stub_cli(self.root / "bin", calls_path=calls)
        provider = ProviderConfig("codex_sub", command=[str(launcher)])
        expected_prompts = []
        with assistant_mock_model() as model:
            for run_id, tool, tool_args in fields:
                with self.subTest(run=run_id):
                    facts = {
                        "get_run_state": asdict(call_tool("get_run_state", self.tools, {"run_id": run_id})),
                        tool: asdict(call_tool(tool, self.tools, tool_args)),
                    }
                    user = ChatMessage("user", json.dumps({
                        "question": "Why did this run stop?", "current_view_facts": facts,
                    }))
                    http = chat_completions(base_url=model.base_url, model="fixture", messages=[user], timeout_sec=5)
                    prompt = "Read the current view.\n\nConversation data (JSON):\n" + json.dumps([asdict(user)])
                    expected_prompts.append(prompt)
                    cli = run_read_only_cli(provider, "fixture", None, prompt, None)
                    self.assertEqual(http.tool_calls, [])
                    self.assertEqual(cli.text, http.text)
                    self.assertIn(run_id, http.text)
                    values = (runs.failed_task_id, runs.verify_cmd, f"Exit code `{runs.exit_code}`")
                    if run_id == runs.run_a:
                        for value in values:
                            self.assertIn(value, http.text)
                        self.assertIn(f"```sh\n{runs.verify_cmd}\n```", http.text)
                        self.assertNotIn(runs.run_b, http.text)
                    else:
                        self.assertIn("`FAILED`", http.text)
                        self.assertIn("gate receipt or diagnosis is needed", http.text)
                        for value in (runs.run_a, *values):
                            self.assertNotIn(value, http.text)
        self.assertEqual([json.loads(line)["prompt"] for line in calls.read_text(encoding="utf-8").splitlines()],
                         expected_prompts)


class AssistantActionFixtureTests(unittest.TestCase):
    def test_two_clean_workspaces_with_a_fixed_catalog_and_isolated_runs(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo_a, repo_b = make_workspace_pair(root)
        a, b = snapshot_side_effects(repo_a), snapshot_side_effects(repo_b)
        self.assertEqual(a.baton_toml, b.baton_toml)
        self.assertEqual((a.git_status, b.git_status), (b"", b""))
        for repo, run_id, snapshot in zip((repo_a, repo_b), WORKSPACE_RUN_IDS, (a, b)):
            with self.subTest(repo=repo.name):
                self.assertEqual(snapshot.run_states, ((run_id, "RUNNING"),))
                self.assertTrue(snapshot.events)
                self.assertIn("state.sqlite", snapshot.baton_files)
                self.assertIn(f"runs/{run_id}/00_RFC.md", snapshot.baton_files)
                self.assertEqual(snapshot_side_effects(repo), snapshot)
                with closing(sqlite3.connect(repo / ".baton" / "state.sqlite")) as connection:
                    self.assertEqual(connection.execute("SELECT start_sha FROM runs").fetchall(), [(None,)])
                    self.assertEqual(connection.execute("SELECT * FROM run_execution_locks").fetchall(), [])
        models = get_model_catalog(cache_path=root / "model_catalog_cache.json")["models"]
        codex = {model["id"]: model for model in models if "codex_sub" in model["providers"]}
        self.assertEqual(set(codex), {WORKSPACE_MODEL, WORKSPACE_FAST_MODEL})
        self.assertEqual(codex[WORKSPACE_FAST_MODEL]["provider_speeds"]["codex_sub"], ["fast"])

    def test_scripted_model_replays_tool_calls_prefetch_deltas_and_cli_text(self) -> None:
        messages = [ChatMessage("user", "Use the eco budget profile.")]
        call = ToolCall("proposal-1", "propose_set_budget_profile", '{"profile":"eco"}')
        release = threading.Event()
        model = ScriptedModel([
            ScriptedReply(tool_calls=(call,), wait_for=release),
            ScriptedReply(text=("A card", " is ready.")),
            "The CLI card is ready.",
        ])
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(model.http, messages=messages, tools=[ToolSpec(call.name)])
            try:
                self.assertTrue(model.started.wait(5))
                self.assertEqual(model.requests, [tuple(messages)])
                self.assertFalse(pending.done())
            finally:
                release.set()
            tool_reply = pending.result(timeout=5)
        self.assertEqual(tool_reply.tool_calls, [call])

        deltas: list[str] = []
        prefetch = model.http(messages=messages, on_delta=deltas.append)
        self.assertEqual(prefetch.text, "A card is ready.")
        self.assertEqual(deltas, ["A card", " is ready."])
        cli = model.cli(ProviderConfig("codex_sub"), WORKSPACE_MODEL, None, "Read the current view.", None)
        self.assertEqual(cli.text, "The CLI card is ready.")
        self.assertEqual(model.requests, [tuple(messages), tuple(messages), "Read the current view."])
        with self.assertRaisesRegex(AssertionError, "unexpected call"):
            model.http(messages=messages)

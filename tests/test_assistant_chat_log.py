"""Acceptance coverage for Studio assistant chat log contents and workspace ownership."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.assistant_fixtures import (
    WORKSPACE_RUN_IDS, ScriptedModel, ScriptedReply, make_workspace_pair,
)
from tests.test_assistant_chat_integration import CHAT, AssistantChatCase, tool_call
from vibebaton import assistant_config, credentials, web_assistant, web_server
from vibebaton.assistant_boundaries import BOUNDARY_CREDENTIALS
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult
from vibebaton.assistant_memory import MemoryStore
from vibebaton.assistant_transport import TransportError, TransportResult
from vibebaton.config import BatonConfig
from vibebaton.credentials import ProbeResult as CredentialsProbeResult
from vibebaton.schemas import RunStatus


def _ready_provider(config: BatonConfig, /, **kwargs: object) -> CredentialsProbeResult:
    return {
        "ok": True, "provider": "codex_sub", "detail": "Fixture provider is ready",
        "latency_ms": 0.0, "install_hint": "",
    }


class AssistantChatLogTests(AssistantChatCase):
    """Two project workspaces; each keeps its own assistant memory and chat logs."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)
        self.repo_a, self.repo_b = make_workspace_pair(self.root)
        self.repo = self.repo_a
        self.run_a, self.run_b = WORKSPACE_RUN_IDS
        self.settings = self.root / "assistant_config.json"
        self.credentials = self.root / "credentials.json"
        self.studio = web_server.create_server(
            self.repo_a, port=0, credentials_path=self.credentials,
            assistant_config_path=self.settings, provider_probe=_ready_provider,
        )
        thread = threading.Thread(
            target=self.studio.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True,
        )
        thread.start()
        self.addCleanup(self.studio.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.studio.shutdown)
        self.configure_model()

    def configure_model(self, *, stream: bool = False, tools: bool = True) -> None:
        api = ApiConfig(base_url="http://127.0.0.1:1", model="fixture-log-model")
        probe = ProbeResult(True, stream, tools, stream and tools, "2026-12-06T00:00:00Z")
        assistant_config.save(
            AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}),
            self.settings,
        )

    def post_json(self, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        with self.request(path, body if body is not None else {}) as response:
            return response.status, json.load(response)

    def select(self, repo: Path) -> tuple[int, Any]:
        return self.post_json("/api/workspace/select", {"path": str(repo)})

    def memory_contents(self) -> list[str]:
        status, body = self.get("/api/assistant/memory")
        self.assertEqual(status, 200, body)
        return [item["content"] for item in body["items"]]

    def log_summary(self) -> list[tuple[str, int]]:
        status, body = self.get("/api/assistant/logs")
        self.assertEqual(status, 200, body)
        return [(session["session_id"], session["message_count"]) for session in body]

    def test_project_turn_logs_four_roles_without_tool_results_and_appends_confirm_state(self) -> None:
        marker = "tool-result-only-marker-7f2c"
        self.studio.store.update_run_status(self.run_a, RunStatus.RUNNING, summary=marker)
        secret = "sk-" + "chatLogFixtureSecret1234"
        question = "Check the run, preview the budget and show the credentials boundary"
        answer = f"Preview ready. Key {secret} is still in use."
        model = ScriptedModel([
            ScriptedReply(tool_calls=(
                tool_call("state", "get_run_state", run_id=self.run_a),
                tool_call("budget", "propose_set_budget_profile", profile="eco"),
                tool_call("boundary", "report_boundary", code=BOUNDARY_CREDENTIALS),
            )),
            answer,
        ])
        write_sse = web_server._CanvasRequestHandler._write_sse
        records_at_done: list[int] = []

        def observe_terminal_log(
            handler: web_server._CanvasRequestHandler, event: str, data: dict[str, Any],
        ) -> None:
            if event == "done":
                records_at_done.append(len(MemoryStore(self.repo_a).read_session(data["session_id"])))
            write_sse(handler, event, data)

        with (patch.object(web_server._CanvasRequestHandler, "_write_sse", observe_terminal_log),
              patch.object(web_assistant, "chat_completions", model.http)):
            events = self.ask(question)
        done = self.done(events, answer)
        session_id = done["session_id"]
        self.assertEqual(records_at_done, [4])

        self.assertEqual(len(model.requests), 2)
        request = model.requests[-1]
        assert isinstance(request, tuple)
        [tool_reply] = [message for message in request
                        if message.role == "tool" and message.tool_call_id == "state"]
        self.assertIn(marker, tool_reply.content or "")

        logs = MemoryStore(self.repo_a)
        records = logs.read_session(session_id)
        self.assertEqual(len({record["id"] for record in records}), 4)
        card = next(payload for kind, payload in events if kind == "card")
        boundary = next(payload for kind, payload in events if kind == "boundary")
        preview = {field: card[field] for field in ("card_id", "action", "scope", "rows", "status")}
        self.assertEqual([{key: value for key, value in record.items() if key not in ("id", "at")}
                          for record in records], [
            {"role": "user", "text": question},
            {"role": "assistant", "text": "Preview ready. Key [REDACTED] is still in use."},
            {"role": "card", "card": preview},
            {"role": "boundary", "code": BOUNDARY_CREDENTIALS, "route": boundary["entry_route"]},
        ])
        log_file = logs.directory / "logs" / f"{session_id}.jsonl"
        raw = log_file.read_text(encoding="utf-8")
        self.assertNotIn(marker, raw)
        self.assertNotIn(secret, raw)
        self.assertNotIn("Confirmation card generated", raw)
        self.assertIn("[REDACTED]", raw)

        status, result = self.post_json(f"/api/assistant/cards/{card['card_id']}/confirm")
        self.assertEqual((status, result["status"]), (200, "executed"))
        *original, outcome = logs.read_session(session_id)
        self.assertEqual(original, records)
        self.assertEqual(outcome["role"], "card")
        self.assertEqual(outcome["card"], {**preview, "status": "executed"})

    def test_stopped_answer_keeps_only_the_text_produced_before_the_stop(self) -> None:
        self.configure_model(stream=True, tools=True)
        session = self.studio.assistant_sessions.create()
        partial = "Partial answer produced before the stop."
        started, release = threading.Event(), threading.Event()

        def transport(*, on_delta: Any = None, **kwargs: Any) -> TransportResult:
            assert on_delta is not None
            on_delta(partial)
            started.set()
            if not release.wait(10):
                raise TimeoutError("The test did not release the stopped reply")
            return TransportResult(text=partial, cancelled=True)

        with patch.object(web_assistant, "chat_completions", side_effect=transport):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.ask, "Wait for stop", session_id=session.session_id)
                try:
                    self.assertTrue(started.wait(5), "The answer never reached the model")
                    self.stop_chat(session.session_id)
                finally:
                    release.set()
                events = pending.result(timeout=15)

        event, done = events[-1]
        self.assertEqual((event, done["stopped"], done["text"]), ("done", True, partial))
        records = MemoryStore(self.repo_a).read_session(session.session_id)
        self.assertEqual([(record["role"], record["text"]) for record in records], [
            ("user", "Wait for stop"),
            ("assistant", partial),
        ])

    def test_error_without_text_keeps_only_the_user_record(self) -> None:
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("budget", "propose_set_budget_profile", profile="eco"),)),
        ])

        def transport(**kwargs: Any) -> TransportResult:
            if model.requests:
                raise TransportError("The fixture model dropped the second reply")
            return model.http(**kwargs)

        question = "Preview a budget change before failing"
        with patch.object(web_assistant, "chat_completions", side_effect=transport):
            events = self.ask(question)

        self.assertIn("card", [kind for kind, _ in events])
        self.assertNotIn("delta", [kind for kind, _ in events])
        event, error = events[-1]
        self.assertEqual((event, error["code"]), ("error", "MODEL_ERROR"))
        self.assertNotIn("log_error", error)
        records = MemoryStore(self.repo_a).read_session(error["session_id"])
        self.assertEqual([(record["role"], record["text"]) for record in records], [("user", question)])

    def test_log_write_failure_only_marks_the_terminal_event(self) -> None:
        model = ScriptedModel(["Answer delivered.", "Next answer."])

        def transport(**kwargs: Any) -> TransportResult:
            if model.requests:
                raise TransportError("The fixture model rejected the question")
            return model.http(**kwargs)

        with patch.object(MemoryStore, "append_records", side_effect=OSError("private filesystem detail")) as append:
            with patch.object(web_assistant, "chat_completions", side_effect=transport):
                delivered = self.ask("A successful question")
                rejected = self.ask("A failing question")
            self.assertEqual(append.call_count, 2)

        self.done(delivered, "Answer delivered.")
        self.assertEqual([kind for kind, data in delivered if "log_error" in data], ["done"])
        self.assertEqual((rejected[-1][0], rejected[-1][1]["code"]), ("error", "MODEL_ERROR"))
        self.assertEqual([kind for kind, data in rejected if "log_error" in data], ["error"])
        self.assertNotIn("private filesystem detail", json.dumps(delivered + rejected))

        with patch.object(web_assistant, "chat_completions", model.http):
            next_turn = self.ask("Try again", session_id=delivered[-1][1]["session_id"])
        self.done(next_turn, "Next answer.")
        self.assertEqual([kind for kind, data in next_turn if "log_error" in data], [])
        records = MemoryStore(self.repo_a).read_session(delivered[-1][1]["session_id"])
        self.assertEqual([(record["role"], record["text"]) for record in records], [
            ("user", "Try again"),
            ("assistant", "Next answer."),
        ])

    def test_answer_started_in_a_logs_in_a_after_a_switch_to_b(self) -> None:
        baseline_model = ScriptedModel(["Baseline answer in B."])
        with patch.object(web_assistant, "chat_completions", baseline_model.http):
            status, switched = self.select(self.repo_b)
            self.assertEqual((status, switched["generation"]), (200, 2))
            baseline = self.done(self.ask("Baseline question in B"), "Baseline answer in B.")
            status, switched = self.select(self.repo_a)
            self.assertEqual((status, switched["generation"]), (200, 3))
        logs_b = self.repo_b / ".baton" / "assistant" / "logs"
        before_b = {path.name: path.read_bytes() for path in logs_b.glob("*.jsonl")}
        self.assertEqual(list(before_b), [f"{baseline['session_id']}.jsonl"])

        release = threading.Event()
        model = ScriptedModel([
            ScriptedReply("Answer from the source workspace.", wait_for=release),
        ])
        with (patch.object(web_assistant, "chat_completions", model.http),
              self.request(CHAT, {"message": "Where is this answered?", "view": {}}) as response):
            event, start = self.frame(response)
            self.assertEqual(event, "status")
            source, session_id = start["workspace"], start["session_id"]
            self.assertEqual(source, {"path": str(self.repo_a), "generation": 3})
            try:
                self.assertTrue(model.started.wait(5), "The answer never reached the model")
                status, switched = self.select(self.repo_b)
                self.assertEqual((status, switched["path"], switched["generation"]),
                                 (200, str(self.repo_b), 4))
            finally:
                release.set()
            events = self.events(response)

        done = self.done(events, "Answer from the source workspace.")
        self.assertEqual(done["workspace"], source)
        self.assertEqual([(record["role"], record["text"])
                          for record in MemoryStore(self.repo_a).read_session(session_id)], [
            ("user", "Where is this answered?"),
            ("assistant", "Answer from the source workspace."),
        ])
        after_b = {path.name: path.read_bytes() for path in logs_b.glob("*.jsonl")}
        self.assertEqual(after_b, before_b)
        self.assertEqual([entry["session_id"] for entry in MemoryStore(self.repo_b).list_sessions()],
                         [baseline["session_id"]])

    def test_question_after_switch_injects_only_the_target_projects_memory(self) -> None:
        MemoryStore(self.repo_a).add_item("alpha-memory-marker")
        MemoryStore(self.repo_b).add_item("beta-memory-marker")
        model = ScriptedModel(["B memory acknowledged."])
        with patch.object(web_assistant, "chat_completions", model.http):
            status, switched = self.select(self.repo_b)
            self.assertEqual((status, switched["generation"]), (200, 2))
            self.done(self.ask("What do you remember?"), "B memory acknowledged.")

        self.assertEqual(self.memory_contents(), ["beta-memory-marker"])
        request = model.requests[-1]
        assert isinstance(request, tuple)
        self.assertIn("beta-memory-marker", request[0].content or "")
        serialized = json.dumps([message.content for message in request])
        self.assertNotIn("alpha-memory-marker", serialized)

    def test_returning_to_a_lists_only_as_memory_and_logs(self) -> None:
        MemoryStore(self.repo_a).add_item("alpha-memory-marker")
        MemoryStore(self.repo_b).add_item("beta-memory-marker")
        model = ScriptedModel([
            "Answer from A.", "Answer from B.", "Answer from A again.",
        ])
        with patch.object(web_assistant, "chat_completions", model.http):
            first = self.done(self.ask("First question"), "Answer from A.")
            session_id = first["session_id"]
            self.assertEqual(self.memory_contents(), ["alpha-memory-marker"])
            self.assertEqual(self.log_summary(), [(session_id, 2)])

            status, switched = self.select(self.repo_b)
            self.assertEqual((status, switched["generation"]), (200, 2))
            self.assertEqual(self.memory_contents(), ["beta-memory-marker"])
            self.assertEqual(self.log_summary(), [])
            second = self.done(
                self.ask("Second question", session_id=session_id), "Answer from B.",
            )
            self.assertEqual(self.log_summary(), [(session_id, 2)])

            status, switched = self.select(self.repo_a)
            self.assertEqual((status, switched["generation"]), (200, 3))
            third = self.done(
                self.ask("Third question", session_id=session_id), "Answer from A again.",
            )

        self.assertEqual((second["workspace"], third["workspace"]), (
            {"path": str(self.repo_b), "generation": 2},
            {"path": str(self.repo_a), "generation": 3},
        ))
        self.assertEqual(self.memory_contents(), ["alpha-memory-marker"])
        self.assertEqual(self.log_summary(), [(session_id, 4)])
        self.assertEqual([record["role"] for record in MemoryStore(self.repo_a).read_session(session_id)],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual([record["role"] for record in MemoryStore(self.repo_b).read_session(session_id)],
                         ["user", "assistant"])
        prompts = [request[0].content or "" for request in model.requests if isinstance(request, tuple)]
        self.assertEqual([
            ("alpha-memory-marker" in prompt, "beta-memory-marker" in prompt) for prompt in prompts
        ], [(True, False), (False, True), (True, False)])


if __name__ == "__main__":
    unittest.main()

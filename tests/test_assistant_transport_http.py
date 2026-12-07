"""HTTP Chat Completions transport: message bodies, SSE assembly, and cancellation."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch

from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from vibebaton.assistant_transport import (
    CancelToken,
    ChatMessage,
    ContextTooLongError,
    ToolCall,
    ToolSpec,
    TransportError,
    TransportResult,
    chat_completions,
)


def _delta(**fields: object) -> dict[str, object]:
    return {"choices": [{"index": 0, "delta": fields}]}


def _finish(reason: str) -> dict[str, object]:
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}


def _tool_fragment(
    index: int,
    *,
    call_id: str | None = None,
    name: str | None = None,
    arguments: str | None = None,
) -> dict[str, object]:
    item: dict[str, object] = {"index": index, "type": "function"}
    if call_id is not None:
        item["id"] = call_id
    function: dict[str, object] = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    if function:
        item["function"] = function
    return item


class TestChatCompletionsHTTP(unittest.TestCase):
    def test_non_stream_sends_multi_turn_tools_and_reads_usage(self) -> None:
        response = {
            "choices": [{
                "index": 0,
                "message": {
                    "content": "Run A is still running.",
                    "tool_calls": [{
                        "id": "call_reply",
                        "type": "function",
                        "function": {"name": "get_run_state", "arguments": '{"run_id":"A"}'},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 120, "completion_tokens": 18},
        }
        messages = [
            ChatMessage(role="system", content="Be concise."),
            ChatMessage(role="user", content="Check run A."),
            ChatMessage(
                role="assistant",
                content=None,
                tool_calls=[ToolCall(id="call_lookup", name="get_run_state", arguments='{"run_id":"A"}')],
            ),
            ChatMessage(role="tool", content='{"status":"running"}', tool_call_id="call_lookup"),
        ]
        parameters = {"type": "object", "properties": {"run_id": {"type": "string"}}}

        with MockChatCompletionsServer([MockResponse.from_json(response)]) as server:
            result = chat_completions(
                base_url=f"{server.base_url}/v1",
                api_key="sk-transport-secret",
                model="assistant",
                messages=messages,
                tools=[ToolSpec(name="get_run_state", description="Read one run.", parameters=parameters)],
                effort="low",
                headers={"X-Client": "studio"},
            )
            (request,) = server.requests

        self.assertFalse(result.cancelled)
        self.assertEqual(result.text, "Run A is still running.")
        self.assertEqual(result.tool_calls, [
            ToolCall(id="call_reply", name="get_run_state", arguments='{"run_id":"A"}'),
        ])
        self.assertEqual(result.usage, {"prompt_tokens": 120, "completion_tokens": 18})
        self.assertEqual(result.finish_reason, "tool_calls")

        self.assertEqual(request.path, "/v1/chat/completions")
        headers = {key.lower(): value for key, value in request.headers.items()}
        self.assertEqual(headers["authorization"], "Bearer sk-transport-secret")
        self.assertEqual(headers["x-client"], "studio")
        self.assertEqual(headers["content-type"], "application/json")
        body = json.loads(request.body)
        self.assertEqual(body["model"], "assistant")
        self.assertEqual(body["messages"], [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Check run A."},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_lookup",
                    "type": "function",
                    "function": {"name": "get_run_state", "arguments": '{"run_id":"A"}'},
                }],
            },
            {"role": "tool", "content": '{"status":"running"}', "tool_call_id": "call_lookup"},
        ])
        self.assertEqual(body["tools"], [{
            "type": "function",
            "function": {
                "name": "get_run_state",
                "description": "Read one run.",
                "parameters": parameters,
            },
        }])
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertNotIn("stream", body)

    def test_non_stream_omits_optional_fields_and_missing_usage_is_none(self) -> None:
        response = {
            "choices": [
                {"index": 0, "message": {"content": "Hello."}, "finish_reason": "stop"},
            ],
        }
        with MockChatCompletionsServer([MockResponse.from_json(response)]) as server:
            result = chat_completions(
                base_url=server.base_url,
                api_key="sk-transport-secret",
                model="assistant",
                messages=[ChatMessage(role="user", content="Hi")],
                timeout_sec=5.0,
            )
            body = json.loads(server.requests[0].body)

        self.assertEqual(result.text, "Hello.")
        self.assertIsNone(result.usage)
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(body, {
            "model": "assistant",
            "messages": [{"role": "user", "content": "Hi"}],
        })

    def test_stream_joins_text_fragments_and_reports_each_delta(self) -> None:
        script = MockResponse(sse_chunks=[
            _delta(content="Vibe"),
            _delta(content="Baton "),
            _delta(content="works."),
            _finish("stop"),
            "data: [DONE]",
            _delta(content="past the end"),
        ])
        deltas: list[str] = []
        with MockChatCompletionsServer([script]) as server:
            result = chat_completions(
                base_url=server.base_url,
                api_key="sk-transport-secret",
                model="assistant",
                messages=[ChatMessage(role="user", content="Say hello.")],
                stream=True,
                on_delta=deltas.append,
            )
            (request,) = server.requests

        self.assertFalse(result.cancelled)
        self.assertEqual(deltas, ["Vibe", "Baton ", "works."])
        self.assertEqual(result.text, "VibeBaton works.")
        self.assertEqual(result.finish_reason, "stop")
        self.assertIsNone(result.usage)
        body = json.loads(request.body)
        self.assertTrue(body["stream"])
        headers = {key.lower(): value for key, value in request.headers.items()}
        self.assertEqual(headers["accept"], "text/event-stream")

    def test_stream_reassembles_three_argument_fragments_for_two_tool_calls(self) -> None:
        script = MockResponse(sse_chunks=[
            _delta(tool_calls=[
                _tool_fragment(1, call_id="call_b", name="list_tasks", arguments='{"milestone":'),
                _tool_fragment(0, call_id="call_a", name="lookup_run", arguments='{"run_'),
            ]),
            _delta(tool_calls=[_tool_fragment(1, arguments='"M1"')]),
            _delta(tool_calls=[_tool_fragment(0, arguments='id":"A","include_')]),
            _delta(tool_calls=[
                _tool_fragment(0, arguments='logs":true}'),
                _tool_fragment(1, arguments=',"status":"failed"}'),
            ]),
            _finish("tool_calls"),
        ])
        with MockChatCompletionsServer([script]) as server:
            result = chat_completions(
                base_url=server.base_url,
                api_key="sk-transport-secret",
                model="assistant",
                messages=[ChatMessage(role="user", content="Check the run.")],
                stream=True,
            )

        self.assertFalse(result.cancelled)
        self.assertEqual(result.text, "")
        self.assertEqual([call.id for call in result.tool_calls], ["call_a", "call_b"])
        self.assertEqual([call.name for call in result.tool_calls], ["lookup_run", "list_tasks"])
        self.assertEqual(json.loads(result.tool_calls[0].arguments), {
            "run_id": "A", "include_logs": True,
        })
        self.assertEqual(json.loads(result.tool_calls[1].arguments), {
            "milestone": "M1", "status": "failed",
        })
        self.assertEqual(result.finish_reason, "tool_calls")

    def test_stream_reads_usage_from_a_choices_free_chunk(self) -> None:
        script = MockResponse(sse_chunks=[
            _delta(content="Hi"),
            {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 4}},
        ])
        with MockChatCompletionsServer([script]) as server:
            result = chat_completions(
                base_url=server.base_url,
                api_key="sk-transport-secret",
                model="assistant",
                messages=[ChatMessage(role="user", content="Hi")],
                stream=True,
            )

        self.assertEqual(result.text, "Hi")
        self.assertEqual(result.usage, {"prompt_tokens": 9, "completion_tokens": 4})

    def test_cancel_mid_stream_returns_partial_result_and_disconnects(self) -> None:
        script = MockResponse(
            sse_chunks=[
                _delta(content="fragment 0 ", tool_calls=[
                    _tool_fragment(0, call_id="call_a", name="lookup_run", arguments='{"run_'),
                ]),
                _delta(content="fragment 1 "),
            ],
            chunk_delay_sec=5.0,
        )
        token = CancelToken()
        reading_next_chunk = threading.Event()
        deltas: list[str] = []
        outcome: list[TransportResult] = []
        errors: list[Exception] = []
        read_line = http.client.HTTPResponse.readline
        line_count = 0

        def observe_read(response: http.client.HTTPResponse, limit: int = -1) -> bytes:
            nonlocal line_count
            line_count += 1
            # The first SSE frame contains the data line and a blank separator.
            if line_count == 3:
                reading_next_chunk.set()
            return read_line(response, limit)

        def run() -> None:
            try:
                outcome.append(chat_completions(
                    base_url=server.base_url,
                    api_key="sk-cancel-secret",
                    model="assistant",
                    messages=[ChatMessage(role="user", content="Count.")],
                    stream=True,
                    cancel=token,
                    on_delta=deltas.append,
                    timeout_sec=10.0,
                ))
            except Exception as exc:
                errors.append(exc)

        with (
            MockChatCompletionsServer([script]) as server,
            patch.object(http.client.HTTPResponse, "readline", observe_read),
        ):
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            try:
                self.assertTrue(reading_next_chunk.wait(2.0))
                deadline = time.monotonic() + 2.0
                token.cancel()
                thread.join(max(0.0, deadline - time.monotonic()))
                self.assertFalse(thread.is_alive(), "cancellation did not unblock the reading thread")
                (record,) = server.requests
                self.assertTrue(record.wait(max(0.0, deadline - time.monotonic())))
                self.assertTrue(record.client_disconnected)
                self.assertLess(time.monotonic(), deadline)
            finally:
                token.cancel()

        self.assertEqual(errors, [])
        self.assertEqual(len(outcome), 1)
        self.assertTrue(outcome[0].cancelled)
        self.assertEqual(deltas, ["fragment 0 "])
        self.assertEqual(outcome[0].text, "fragment 0 ")
        self.assertEqual(outcome[0].tool_calls, [])

    def test_already_cancelled_turn_skips_the_request(self) -> None:
        token = CancelToken()
        token.cancel()
        with MockChatCompletionsServer([]) as server:
            result = chat_completions(
                base_url=server.base_url,
                model="assistant",
                messages=[ChatMessage(role="user", content="Hi")],
                cancel_token=token,
            )
            self.assertEqual(server.requests, [])
        self.assertEqual(result, TransportResult(cancelled=True))

    def test_authentication_failures_report_redacted_reasons(self) -> None:
        secret = "sk-transport-auth-secret"
        full_url = "https://gateway.example.test/v1/chat/completions"
        body = json.dumps({
            "error": {"message": f"rejected {secret} for {full_url}"},
        }).encode("utf-8")
        responses = [
            MockResponse(status=401, body=body, headers={"Content-Type": "application/json"}),
            MockResponse(status=403, body=body, headers={"Content-Type": "application/json"}),
        ]
        with MockChatCompletionsServer(responses) as server:
            for response in responses:
                with self.subTest(status=response.status):
                    with self.assertRaises(TransportError) as raised:
                        chat_completions(
                            base_url=server.base_url,
                            api_key=secret,
                            model="assistant",
                            messages=[ChatMessage(role="user", content="Hi")],
                        )
                    reason = str(raised.exception)
                    self.assertIn(str(response.status), reason)
                    self.assertNotIn(secret, reason)
                    self.assertNotIn(full_url, reason)
                    self.assertNotIn(server.base_url, reason)

    def test_connection_refused_reports_a_redacted_reason(self) -> None:
        secret = "sk-transport-network-secret"
        # Reserve the port without listening. Windows can take about two seconds
        # to return a refusal, so allow the OS to reply before the timeout.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            refused_url = f"http://127.0.0.1:{probe.getsockname()[1]}"
            with self.assertRaises(TransportError) as refused:
                chat_completions(
                    base_url=refused_url,
                    api_key=secret,
                    model="assistant",
                    messages=[ChatMessage(role="user", content="Hi")],
                    timeout_sec=5.0,
                )
        reason = str(refused.exception)
        self.assertIn("refused", reason.lower())
        self.assertNotIn(secret, reason)
        self.assertNotIn(refused_url, reason)

    def test_timeout_reports_a_redacted_reason(self) -> None:
        secret = "sk-transport-network-secret"
        with MockChatCompletionsServer([
            MockResponse.from_json({"ok": True}, delay_sec=10.0),
        ]) as server:
            started = time.monotonic()
            with self.assertRaises(TransportError) as timed_out:
                chat_completions(
                    base_url=server.base_url,
                    api_key=secret,
                    model="assistant",
                    messages=[ChatMessage(role="user", content="Hi")],
                    timeout=0.2,
                )
            elapsed = time.monotonic() - started
            timed_out_url = server.base_url
        reason = str(timed_out.exception)
        self.assertIn("timed out", reason)
        self.assertNotIn(secret, reason)
        self.assertNotIn(timed_out_url, reason)
        self.assertLess(elapsed, 2.0)

    def test_quota_and_context_length_errors_are_distinct_and_redacted(self) -> None:
        secret = "sk-transport-quota-secret"
        quota = MockResponse(
            status=429,
            body=json.dumps({
                "error": {"code": "insufficient_quota", "message": f"{secret} exhausted"},
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        context = MockResponse(
            status=400,
            body=json.dumps({
                "error": {
                    "code": "context_length_exceeded",
                    "message": f"Request rejected for {secret}",
                },
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with MockChatCompletionsServer([quota, context]) as server:
            with self.assertRaises(TransportError) as limited:
                chat_completions(
                    base_url=server.base_url,
                    api_key=secret,
                    model="assistant",
                    messages=[ChatMessage(role="user", content="Hi")],
                )
            self.assertNotIsInstance(limited.exception, ContextTooLongError)
            self.assertIn("429", str(limited.exception))
            self.assertNotIn(secret, str(limited.exception))

            with self.assertRaises(ContextTooLongError) as raised:
                chat_completions(
                    base_url=server.base_url,
                    api_key=secret,
                    model="assistant",
                    messages=[ChatMessage(role="user", content="Hi")],
                )
            self.assertIsInstance(raised.exception, TransportError)
            self.assertIn("context", str(raised.exception).lower())
            self.assertNotIn(secret, str(raised.exception))

    def test_stream_context_length_error_is_typed_and_redacted(self) -> None:
        secret = "sk-transport-context-secret"
        endpoint = "https://gateway.example.test/private"
        script = MockResponse(sse_chunks=[{
            "error": {"message": f"The maximum context length for {endpoint} with {secret} is 8192 tokens"},
        }])
        with MockChatCompletionsServer([script]) as server:
            with self.assertRaises(ContextTooLongError) as raised:
                chat_completions(
                    base_url=server.base_url,
                    api_key=secret,
                    model="assistant",
                    messages=[ChatMessage(role="user", content="Hi")],
                    stream=True,
                )
        self.assertEqual(raised.exception.reason, "The conversation exceeded the model's context window")
        self.assertNotIn(secret, str(raised.exception))
        self.assertNotIn(endpoint, str(raised.exception))

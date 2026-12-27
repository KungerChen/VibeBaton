"""HTTP Chat Completions transport: message bodies, SSE assembly, and cancellation."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    close_idle_connections,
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
            {"choices": [], "usage": {
                "prompt_tokens": 9, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 5},
            }},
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
        self.assertEqual(result.usage, {"prompt_tokens": 9, "completion_tokens": 4, "cached_tokens": 5})
        self.assertEqual(server.requests[0].json_body["stream_options"], {"include_usage": True})

    def test_stream_retries_without_usage_options_if_the_provider_rejects_them(self) -> None:
        script = MockResponse.from_json({"error": {"message": "stream_options is unsupported"}}, status=400)
        with MockChatCompletionsServer([script, MockResponse(sse_chunks=[_delta(content="Hello")])]) as server:
            result = chat_completions(
                base_url=server.base_url, model="assistant", messages=[ChatMessage(role="user", content="Hi")],
                stream=True,
            )

        self.assertEqual(result.text, "Hello")
        self.assertIsNone(result.usage)
        self.assertEqual(server.requests[0].json_body["stream_options"], {"include_usage": True})
        self.assertNotIn("stream_options", server.requests[1].json_body)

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

    def test_anthropic_exceed_context_limit_is_typed_and_plain_400_is_not(self) -> None:
        secret = "sk-ant-context-secret"
        exceed_limit = MockResponse(
            status=400,
            body=json.dumps({
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "message": (
                        "input length and `max_tokens` exceed context limit: "
                        f"175000 + 32000 > 200000, decrease input length or `max_tokens` and try again ({secret})"
                    ),
                },
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        plain_400 = MockResponse(
            status=400,
            body=json.dumps({
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "message": f"max_tokens: Field required ({secret})",
                },
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with MockChatCompletionsServer([exceed_limit, plain_400]) as server:
            with self.assertRaises(ContextTooLongError) as raised:
                chat_completions(
                    base_url=server.base_url,
                    api_key=secret,
                    model="claude-sonnet-4-6",
                    messages=[ChatMessage(role="user", content="Hi")],
                )
            self.assertEqual(raised.exception.reason, "The conversation exceeded the model's context window")
            self.assertNotIn(secret, str(raised.exception))

            with self.assertRaises(TransportError) as plain:
                chat_completions(
                    base_url=server.base_url,
                    api_key=secret,
                    model="claude-sonnet-4-6",
                    messages=[ChatMessage(role="user", content="Hi")],
                )
            self.assertNotIsInstance(plain.exception, ContextTooLongError)
            self.assertIn("400", str(plain.exception))
            self.assertNotIn(secret, str(plain.exception))


class _FakeHTTPSResponse:
    def __init__(self, *, status: int = 200, body: bytes = b"") -> None:
        self.status = status
        self._stream = memoryview(body)
        self._pos = 0

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            chunk = bytes(self._stream[self._pos:])
            self._pos = len(self._stream)
            return chunk
        chunk = bytes(self._stream[self._pos:self._pos + n])
        self._pos += len(chunk)
        return chunk

    def readline(self) -> bytes:
        if self._pos >= len(self._stream):
            return b""
        buf = bytes(self._stream[self._pos:])
        idx = buf.find(b"\n")
        if idx < 0:
            self._pos = len(self._stream)
            return buf
        line = buf[:idx + 1]
        self._pos += len(line)
        return line

    def __enter__(self) -> _FakeHTTPSResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestAnthropicMessagesTransport(unittest.TestCase):
    def _fake_connection_factory(self, recorded: list[dict[str, object]], response: _FakeHTTPSResponse):
        class _FakeConn:
            default_port = 443

            def __init__(self, host: str, port: int, timeout: float = 0) -> None:
                self.host = host
                self.port = port
                self.timeout = timeout
                self.sock = None

            def connect(self) -> None:
                return None

            def request(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> None:
                recorded.append({
                    "host": self.host,
                    "port": self.port,
                    "method": method,
                    "path": path,
                    "body": body,
                    "headers": dict(headers or {}),
                })

            def getresponse(self) -> _FakeHTTPSResponse:
                return response

            def close(self) -> None:
                return None

        return _FakeConn

    def test_non_stream_messages_api_coalesces_tool_results_and_sends_output_config(self) -> None:
        recorded: list[dict[str, object]] = []
        reply = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "secret chain"},
                {"type": "text", "text": "Checking now."},
                {"type": "tool_use", "id": "toolu_next", "name": "list_runs", "input": {"limit": 5}},
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 60, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 40, "output_tokens": 15},
        }
        messages = [
            ChatMessage(role="system", content="System rule 1."),
            ChatMessage(role="system", content="System rule 2."),
            ChatMessage(role="user", content="Compare runs A and B."),
            ChatMessage(
                role="assistant",
                content=None,
                tool_calls=[
                    ToolCall(id="toolu_1", name="get_run_state", arguments='{"run_id":"A"}'),
                    ToolCall(id="toolu_2", name="get_run_state", arguments='{"run_id":"B"}'),
                ],
            ),
            ChatMessage(role="tool", content='{"run":"A"}', tool_call_id="toolu_1"),
            ChatMessage(role="tool", content='{"run":"B"}', tool_call_id="toolu_2"),
        ]
        params = {"type": "object", "properties": {"limit": {"type": "integer"}}}
        fake_cls = self._fake_connection_factory(recorded, _FakeHTTPSResponse(body=json.dumps(reply).encode("utf-8")))

        with patch("http.client.HTTPSConnection", fake_cls):
            result = chat_completions(
                base_url="https://api.anthropic.com/v1",
                api_key="sk-ant-api03-secret",
                model="claude-sonnet-4-6",
                messages=messages,
                tools=[ToolSpec(name="list_runs", description="List runs.", parameters=params)],
                effort="high",
            )

        self.assertEqual(len(recorded), 1)
        req = recorded[0]
        self.assertEqual((req["host"], req["method"], req["path"]), ("api.anthropic.com", "POST", "/v1/messages"))
        req_headers = req["headers"]
        self.assertEqual(req_headers["x-api-key"], "sk-ant-api03-secret")
        self.assertEqual(req_headers["anthropic-version"], "2023-06-01")
        self.assertNotIn("authorization", req_headers)

        body = json.loads(req["body"])
        self.assertEqual(body["system"], "System rule 1.\n\nSystem rule 2.")
        self.assertEqual(body["output_config"], {"effort": "high"})
        self.assertNotIn("reasoning_effort", body)
        self.assertEqual(body["tools"], [{"name": "list_runs", "description": "List runs.", "input_schema": params}])
        self.assertEqual(len(body["messages"]), 3)
        self.assertEqual(body["messages"][1]["role"], "assistant")
        self.assertEqual(body["messages"][1]["content"], [
            {"type": "tool_use", "id": "toolu_1", "name": "get_run_state", "input": {"run_id": "A"}},
            {"type": "tool_use", "id": "toolu_2", "name": "get_run_state", "input": {"run_id": "B"}},
        ])
        self.assertEqual(body["messages"][2], {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "toolu_1", "content": '{"run":"A"}'},
                {"type": "tool_result", "tool_use_id": "toolu_2", "content": '{"run":"B"}'},
            ],
        })

        self.assertEqual(result.text, "Checking now.")
        self.assertEqual(result.tool_calls, [ToolCall(id="toolu_next", name="list_runs", arguments='{"limit":5}')])
        self.assertEqual(result.usage, {
            "prompt_tokens": 120, "completion_tokens": 15, "cached_tokens": 40, "cache_creation_tokens": 20,
        })
        self.assertEqual(result.finish_reason, "tool_calls")

    def test_streaming_messages_api_reads_text_tool_use_and_usage(self) -> None:
        sse_frames = [
            ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 25, "cache_read_input_tokens": 100, "output_tokens": 0}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "pondering"}}),
            ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hello "}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "world."}}),
            ("content_block_start", {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_stream", "name": "probe_echo", "input": {}}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"value":'}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '"ok"}'}}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 33}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        wire = "".join(f"event: {ev}\ndata: {json.dumps(data)}\n\n" for ev, data in sse_frames).encode("utf-8")
        recorded: list[dict[str, object]] = []
        deltas: list[str] = []
        fake_cls = self._fake_connection_factory(recorded, _FakeHTTPSResponse(body=wire))

        with patch("http.client.HTTPSConnection", fake_cls):
            result = chat_completions(
                base_url="https://api.anthropic.com/v1",
                api_key="sk-ant-api03-secret",
                model="claude-sonnet-4-6",
                messages=[ChatMessage(role="user", content="Hi")],
                effort="max",
                stream=True,
                on_delta=deltas.append,
            )

        self.assertEqual(deltas, ["Hello ", "world."])
        self.assertEqual(result.text, "Hello world.")
        self.assertEqual(result.tool_calls, [ToolCall(id="toolu_stream", name="probe_echo", arguments='{"value":"ok"}')])
        self.assertEqual(result.usage, {
            "prompt_tokens": 125, "completion_tokens": 33, "cached_tokens": 100, "cache_creation_tokens": 0,
        })
        self.assertEqual(result.finish_reason, "tool_calls")

    def test_custom_models_uses_anthropic_headers_for_api_anthropic(self) -> None:
        from vibebaton.assistant_config import ApiConfig
        from vibebaton.web_assistant import _custom_models

        recorded: list[dict[str, object]] = []
        body = json.dumps({"data": [{"id": "claude-sonnet-4-6"}]}).encode("utf-8")
        fake_cls = self._fake_connection_factory(recorded, _FakeHTTPSResponse(body=body))

        with patch("http.client.HTTPSConnection", fake_cls):
            models = _custom_models(ApiConfig(base_url="https://api.anthropic.com/v1", model="claude-sonnet-4-6"), "sk-ant-api03-key")

        self.assertEqual(models, [{"id": "claude-sonnet-4-6", "label": "claude-sonnet-4-6", "efforts": []}])
        self.assertEqual(recorded[0]["headers"]["x-api-key"], "sk-ant-api03-key")
        self.assertEqual(recorded[0]["headers"]["anthropic-version"], "2023-06-01")
        self.assertNotIn("authorization", recorded[0]["headers"])

    def test_openai_compatible_stream_and_completion_extract_reasoning_content(self) -> None:
        sse_wire = (
            'data: {"choices":[{"delta":{"reasoning_content":"step 1 "}}]}\n\n'
            'data: {"choices":[{"delta":{"reasoning_content":"step 2"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"Answer."},"finish_reason":"stop"}]}\n\n'
            'data: [DONE]\n\n'
        ).encode("utf-8")
        plain_body = json.dumps({
            "choices": [{
                "message": {"role": "assistant", "content": "Done.", "reasoning_content": "quiet thought"},
                "finish_reason": "stop",
            }],
        }).encode("utf-8")
        thinking_deltas: list[str] = []
        text_deltas: list[str] = []

        with MockChatCompletionsServer([
            MockResponse(status=200, body=sse_wire, headers={"Content-Type": "text/event-stream"}),
            MockResponse.from_json(json.loads(plain_body)),
        ]) as server:
            streamed = chat_completions(
                base_url=server.base_url,
                api_key="sk-test",
                model="deepseek-reasoner",
                messages=[ChatMessage(role="user", content="Hi")],
                stream=True,
                on_delta=text_deltas.append,
                on_thinking_delta=thinking_deltas.append,
            )
            plain = chat_completions(
                base_url=server.base_url,
                api_key="sk-test",
                model="deepseek-reasoner",
                messages=[ChatMessage(role="user", content="Hi")],
                stream=False,
            )

        self.assertEqual(thinking_deltas, ["step 1 ", "step 2"])
        self.assertEqual(text_deltas, ["Answer."])
        self.assertEqual(streamed.thinking, "step 1 step 2")
        self.assertEqual(streamed.text, "Answer.")
        self.assertEqual(plain.thinking, "quiet thought")
        self.assertEqual(plain.text, "Done.")

    def _start_keep_alive_server(self, handler_factory):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_factory)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(close_idle_connections)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        return f"http://127.0.0.1:{port}/v1"

    def test_keep_alive_reuses_connection_for_completion_and_sse_stream(self) -> None:
        close_idle_connections()
        connections_seen: list[int] = []
        client_ports: list[int] = []

        class _KeepAliveHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def setup(self) -> None:
                super().setup()
                connections_seen.append(self.client_address[1])

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                client_ports.append(self.client_address[1])
                if payload.get("stream"):
                    chunk1 = b'data: {"choices":[{"delta":{"content":"hi "}}]}\n\n'
                    chunk2 = b'data: {"choices":[{"delta":{"content":"stream"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in (chunk1, chunk2):
                        self.wfile.write(f"{len(part):x}\r\n".encode("ascii") + part + b"\r\n")
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                else:
                    body = json.dumps({
                        "choices": [{"message": {"role": "assistant", "content": "hi plain"}, "finish_reason": "stop"}],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()

        base_url = self._start_keep_alive_server(_KeepAliveHandler)
        r1 = chat_completions(base_url=base_url, model="m", messages=[ChatMessage(role="user", content="1")], stream=False)
        r2 = chat_completions(base_url=base_url, model="m", messages=[ChatMessage(role="user", content="2")], stream=True)
        r3 = chat_completions(base_url=base_url, model="m", messages=[ChatMessage(role="user", content="3")], stream=False)

        self.assertEqual(r1.text, "hi plain")
        self.assertEqual(r2.text, "hi stream")
        self.assertEqual(r3.text, "hi plain")
        self.assertEqual(len(client_ports), 3)
        self.assertEqual(len(set(client_ports)), 1)
        self.assertEqual(len(connections_seen), 1)

    def test_keep_alive_retries_once_when_reused_connection_is_stale(self) -> None:
        close_idle_connections()
        connections_seen: list[int] = []
        requests_handled = 0

        class _StaleAfterFirstHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def setup(self) -> None:
                super().setup()
                connections_seen.append(self.client_address[1])

            def do_POST(self) -> None:
                nonlocal requests_handled
                requests_handled += 1
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                body = json.dumps({
                    "choices": [{"message": {"role": "assistant", "content": f"ok-{requests_handled}"}, "finish_reason": "stop"}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                if requests_handled == 1:
                    # Drop socket silently without sending Connection: close so client keeps it pooled.
                    self.close_connection = True

        base_url = self._start_keep_alive_server(_StaleAfterFirstHandler)
        r1 = chat_completions(base_url=base_url, model="m", messages=[ChatMessage(role="user", content="1")], stream=False)
        time.sleep(0.05)
        r2 = chat_completions(base_url=base_url, model="m", messages=[ChatMessage(role="user", content="2")], stream=False)

        self.assertEqual(r1.text, "ok-1")
        self.assertEqual(r2.text, "ok-2")
        self.assertEqual(len(connections_seen), 2)

    def test_keep_alive_respects_connection_close_header(self) -> None:
        close_idle_connections()
        connections_seen: list[int] = []

        class _CloseHeaderHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def setup(self) -> None:
                super().setup()
                connections_seen.append(self.client_address[1])

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                body = json.dumps({
                    "choices": [{"message": {"role": "assistant", "content": "closed"}, "finish_reason": "stop"}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

        base_url = self._start_keep_alive_server(_CloseHeaderHandler)
        r1 = chat_completions(base_url=base_url, model="m", messages=[ChatMessage(role="user", content="1")], stream=False)
        r2 = chat_completions(base_url=base_url, model="m", messages=[ChatMessage(role="user", content="2")], stream=False)

        self.assertEqual(r1.text, "closed")
        self.assertEqual(r2.text, "closed")
        self.assertEqual(len(connections_seen), 2)

    def test_stream_enforces_max_response_bytes_per_line_and_cumulatively(self) -> None:
        import io
        from unittest.mock import patch
        from vibebaton import assistant_transport

        class _CappedStreamResponse:
            def __init__(self, payload: bytes) -> None:
                self._buf = io.BytesIO(payload)
                self.limits: list[int] = []

            def readline(self, limit: int = -1) -> bytes:
                self.limits.append(limit)
                return self._buf.readline(limit)

        # Single oversized line without a newline is bounded by readline(remaining + 1).
        oversized_line = _CappedStreamResponse(b"data: " + b"x" * 200)
        with patch.object(assistant_transport, "_MAX_RESPONSE_BYTES", 64):
            with self.assertRaisesRegex(TransportError, "exceeded the size limit"):
                assistant_transport._read_stream(oversized_line, None, None)  # type: ignore[arg-type]
        self.assertEqual(oversized_line.limits, [65])

        # Cumulative multi-line SSE payload exceeding the cap raises TransportError.
        line = b'data: {"choices":[{"delta":{"content":"a"}}]}\n'
        cumulative = _CappedStreamResponse(line * 3)
        with patch.object(assistant_transport, "_MAX_RESPONSE_BYTES", len(line) * 2):
            with self.assertRaisesRegex(TransportError, "exceeded the size limit"):
                assistant_transport._read_stream(cumulative, None, None)  # type: ignore[arg-type]
        self.assertEqual(cumulative.limits, [len(line) * 2 + 1, len(line) + 1, 1])

        # Exact limit succeeds when followed by EOF.
        exact = _CappedStreamResponse(line * 2)
        with patch.object(assistant_transport, "_MAX_RESPONSE_BYTES", len(line) * 2):
            result = assistant_transport._read_stream(exact, None, None)  # type: ignore[arg-type]
        self.assertEqual(result.text, "aa")


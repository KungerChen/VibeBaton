"""Tests for OpenAI Responses API streaming and non-streaming protocol handling."""

from __future__ import annotations

import json
import unittest

from vibebaton import openai_responses
from vibebaton.assistant_transport import ContextTooLongError, ToolCall, TransportError


class _DummyResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body
        self._pos = 0

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            chunk = self._body[self._pos:]
            self._pos = len(self._body)
            return chunk
        chunk = self._body[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def readline(self) -> bytes:
        if self._pos >= len(self._body):
            return b""
        idx = self._body.find(b"\n", self._pos)
        if idx < 0:
            chunk = self._body[self._pos:]
            self._pos = len(self._body)
            return chunk
        chunk = self._body[self._pos:idx + 1]
        self._pos = idx + 1
        return chunk


def _sse_bytes(events: list[dict[str, object]]) -> bytes:
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode("utf-8")


class TestOpenAIResponsesStreamErrors(unittest.TestCase):
    def test_stream_response_failed_server_error_raises_transport_error(self) -> None:
        secret = "sk-responses-secret-key"
        wire = _sse_bytes([
            {
                "type": "response.failed",
                "response": {
                    "id": "resp_1",
                    "status": "failed",
                    "error": {
                        "code": "server_error",
                        "message": f"Backend crashed for {secret}",
                    },
                },
            },
        ])
        with self.assertRaises(TransportError) as raised:
            openai_responses.read_responses_stream(_DummyResponse(wire), None, None)
        self.assertNotIsInstance(raised.exception, ContextTooLongError)
        self.assertNotIn(secret, str(raised.exception))

    def test_stream_response_failed_context_length_raises_context_too_long(self) -> None:
        wire = _sse_bytes([
            {
                "type": "response.failed",
                "response": {
                    "id": "resp_2",
                    "status": "failed",
                    "error": {
                        "code": "context_length_exceeded",
                        "message": "Your input exceeds the context window of this model.",
                    },
                },
            },
        ])
        with self.assertRaises(ContextTooLongError):
            openai_responses.read_responses_stream(_DummyResponse(wire), None, None)

    def test_stream_response_failed_after_partial_text_still_raises(self) -> None:
        wire = _sse_bytes([
            {"type": "response.output_text.delta", "delta": "Partial answer "},
            {"type": "response.output_text.delta", "delta": "before crash"},
            {
                "type": "response.failed",
                "response": {
                    "id": "resp_3",
                    "status": "failed",
                    "error": {"code": "server_error", "message": "Stream aborted"},
                },
            },
        ])
        deltas: list[str] = []
        with self.assertRaises(TransportError):
            openai_responses.read_responses_stream(_DummyResponse(wire), None, deltas.append)
        self.assertEqual(deltas, ["Partial answer ", "before crash"])

    def test_stream_flat_error_event_raises_typed_error(self) -> None:
        wire = _sse_bytes([
            {
                "type": "error",
                "code": "context_length_exceeded",
                "message": "Input is too long for this model.",
            },
        ])
        with self.assertRaises(ContextTooLongError):
            openai_responses.read_responses_stream(_DummyResponse(wire), None, None)

    def test_stream_response_incomplete_max_output_tokens_maps_to_length(self) -> None:
        wire = _sse_bytes([
            {"type": "response.output_text.delta", "delta": "Truncated output"},
            {
                "type": "response.incomplete",
                "response": {
                    "id": "resp_4",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "usage": {
                        "input_tokens": 50,
                        "output_tokens": 100,
                        "billed_cost_usd": 0.0125,
                    },
                },
            },
        ])
        result = openai_responses.read_responses_stream(_DummyResponse(wire), None, None)
        self.assertEqual(result.text, "Truncated output")
        self.assertEqual(result.finish_reason, "length")
        self.assertEqual(result.usage, {"prompt_tokens": 50, "completion_tokens": 100})
        self.assertEqual(result.billed_cost_usd, 0.0125)


class TestOpenAIResponsesNonStreamAndControls(unittest.TestCase):
    def test_non_stream_failed_status_raises(self) -> None:
        server_err = json.dumps({
            "status": "failed",
            "error": {"code": "server_error", "message": "Internal failure"},
        }).encode("utf-8")
        with self.assertRaises(TransportError) as raised:
            openai_responses.read_responses_completion(_DummyResponse(server_err), None)
        self.assertNotIsInstance(raised.exception, ContextTooLongError)

        ctx_err = json.dumps({
            "status": "failed",
            "error": {"code": "context_length_exceeded", "message": "Too many tokens"},
        }).encode("utf-8")
        with self.assertRaises(ContextTooLongError):
            openai_responses.read_responses_completion(_DummyResponse(ctx_err), None)

        failed_without_error = json.dumps({
            "status": "failed",
            "error": None,
            "output_text": "partial text",
        }).encode("utf-8")
        with self.assertRaises(TransportError):
            openai_responses.read_responses_completion(_DummyResponse(failed_without_error), None)

    def test_non_stream_incomplete_max_output_tokens_maps_to_length(self) -> None:
        body = json.dumps({
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output_text": "Cut off",
            "usage": {"input_tokens": 20, "output_tokens": 64},
        }).encode("utf-8")
        result = openai_responses.read_responses_completion(_DummyResponse(body), None)
        self.assertEqual(result.text, "Cut off")
        self.assertEqual(result.finish_reason, "length")
        self.assertEqual(result.usage, {"prompt_tokens": 20, "completion_tokens": 64})

    def test_http_parser_rejects_failed_status_even_with_partial_output(self) -> None:
        for payload in (
            {"status": "failed", "error": {"code": "server_error"}, "output_text": "partial"},
            {"status": "failed", "error": None, "output_text": "partial"},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                openai_responses.parse_responses_completion_for_http(
                    json.dumps(payload).encode("utf-8"), review=False,
                )

    def test_normal_stream_text_and_tool_calls_unaffected(self) -> None:
        text_wire = _sse_bytes([
            {"type": "response.output_text.delta", "delta": "Hello "},
            {"type": "response.output_text.delta", "delta": "world!"},
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "error": None,
                    "usage": {
                        "input_tokens": 12,
                        "output_tokens": 6,
                        "input_tokens_details": {"cached_tokens": 4},
                        "billed_cost_usd": 0.002,
                    },
                },
            },
        ])
        deltas: list[str] = []
        text_result = openai_responses.read_responses_stream(_DummyResponse(text_wire), None, deltas.append)
        self.assertEqual(deltas, ["Hello ", "world!"])
        self.assertEqual(text_result.text, "Hello world!")
        self.assertEqual(text_result.finish_reason, "stop")
        self.assertEqual(text_result.usage, {"prompt_tokens": 12, "completion_tokens": 6, "cached_tokens": 4})
        self.assertEqual(text_result.billed_cost_usd, 0.002)

        tool_wire = _sse_bytes([
            {
                "type": "response.output_item.added",
                "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_status"},
            },
            {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": '{"run":'},
            {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": '"A"}'},
            {"type": "response.function_call_arguments.done", "item_id": "fc_1", "arguments": '{"run":"A"}'},
            {
                "type": "response.completed",
                "response": {"status": "completed", "error": None, "usage": {"input_tokens": 15, "output_tokens": 9}},
            },
        ])
        tool_result = openai_responses.read_responses_stream(_DummyResponse(tool_wire), None, None)
        self.assertEqual(tool_result.finish_reason, "tool_calls")
        self.assertEqual(tool_result.tool_calls, [ToolCall(id="call_1", name="get_status", arguments='{"run":"A"}')])
        self.assertEqual(tool_result.usage, {"prompt_tokens": 15, "completion_tokens": 9})

    def test_normal_http_parser_completed_with_null_error_succeeds(self) -> None:
        body = json.dumps({
            "status": "completed",
            "error": None,
            "output_text": "All good",
            "usage": {"input_tokens": 10, "output_tokens": 3},
        }).encode("utf-8")
        text, prompt_t, completion_t, cached_t, reported = openai_responses.parse_responses_completion_for_http(body)
        self.assertEqual((text, prompt_t, completion_t, cached_t, reported), ("All good", 10, 3, 0, True))

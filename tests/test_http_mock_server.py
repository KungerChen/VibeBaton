"""Read the mock's SSE fixtures through a plain HTTP client."""

from __future__ import annotations

import http.client
import json
import unittest
from urllib.parse import urlsplit

from tests.http_mock_server import MockChatCompletionsServer, MockResponse


def _delta(**fields: object) -> dict[str, object]:
    return {"choices": [{"index": 0, "delta": fields}]}


class TestMockChatCompletionsSSE(unittest.TestCase):
    def _post(self, server: MockChatCompletionsServer, body: bytes, *, timeout: float = 2.0) -> http.client.HTTPConnection:
        endpoint = urlsplit(server.base_url)
        connection = http.client.HTTPConnection(endpoint.netloc, timeout=timeout)
        self.addCleanup(connection.close)
        connection.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json"})
        return connection

    def test_scripts_text_and_fragmented_tool_arguments_until_done(self) -> None:
        payload = {"model": "assistant", "stream": True, "messages": [{"role": "user", "content": "Check run A"}]}
        text_start = _delta(content="Checking ")
        text_end = _delta(content="run A")
        tool_start = _delta(tool_calls=[{
            "index": 0, "id": "call_1", "type": "function",
            "function": {"name": "get_run_state", "arguments": '{"run_'},
        }])
        tool_middle = _delta(tool_calls=[{"index": 0, "function": {"arguments": 'id":'}}])
        tool_end = _delta(tool_calls=[{"index": 0, "function": {"arguments": '"A"}'}}])
        finish = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
        script = MockResponse(sse_chunks=[
            text_start, text_end, tool_start, f"data: {json.dumps(tool_middle)}\r\n", json.dumps(tool_end), finish,
        ])

        with MockChatCompletionsServer([script]) as server:
            connection = self._post(server, json.dumps(payload).encode("utf-8"))
            with connection.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
                for expected in (text_start, text_end, tool_start, tool_middle, tool_end, finish):
                    line = response.readline()
                    self.assertTrue(line.startswith(b"data: "), line)
                    self.assertEqual(json.loads(line[len(b"data: "):]), expected)
                    self.assertEqual(response.readline(), b"\n")
                self.assertEqual(response.read(), b"data: [DONE]\n\n")

            (record,) = server.requests
            self.assertTrue(record.wait(timeout=2.0))
            self.assertEqual(record.path, "/v1/chat/completions")
            self.assertEqual(record.json_body, payload)
            self.assertFalse(record.client_disconnected)

    def test_disconnect_is_recorded_for_the_closed_stream_only(self) -> None:
        first = MockResponse(sse_chunks=[_delta(content="First"), _delta(content="Second")], chunk_delay_sec=10.0)
        second = MockResponse.from_json({"ok": True})
        with MockChatCompletionsServer([first, second]) as server:
            connection = self._post(server, b'{"stream":true}')
            with connection.getresponse() as response:
                self.assertIn(b"First", response.readline())
                self.assertEqual(response.readline(), b"\n")
            connection.close()

            (aborted,) = server.requests
            self.assertTrue(aborted.wait(timeout=2.0))
            self.assertTrue(aborted.client_disconnected)
            self.assertEqual(aborted.json_body, {"stream": True})

            with self._post(server, b"invalid JSON").getresponse() as response:
                self.assertEqual(response.getheader("Content-Type"), "application/json")
                self.assertEqual(json.loads(response.read()), {"ok": True})

            _, completed = server.requests
            self.assertTrue(completed.wait(timeout=2.0))
            self.assertFalse(completed.client_disconnected)
            self.assertIsNone(completed.json_body)
            self.assertEqual(completed.body, b"invalid JSON")

    def test_detects_disconnect_before_delayed_json_headers(self) -> None:
        with MockChatCompletionsServer([MockResponse.from_json({"ok": True}, delay_sec=10.0)]) as server:
            connection = self._post(server, b'{}', timeout=0.5)
            with self.assertRaises(TimeoutError):
                connection.getresponse()
            connection.close()

            (record,) = server.requests
            self.assertTrue(record.wait(timeout=2.0))
            self.assertTrue(record.client_disconnected)

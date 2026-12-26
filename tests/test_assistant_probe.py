"""Assistant endpoint capability probes and pure tier decisions."""

from __future__ import annotations

import json
import socket
import time
import unittest
from unittest.mock import patch

from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from tests.test_assistant_chat_integration import AssistantChatCase
from vibebaton import assistant_probe
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult
from vibebaton.assistant_probe import (
    CLI_PAGE_ONLY,
    OFFLINE,
    PAGE_ONLY,
    PAGE_ONLY_STREAM,
    QUERY_ON_DEMAND_STREAM,
    QUERY_ON_DEMAND_TYPEWRITER,
    choose_default,
    decide_tier,
    probe_endpoint,
)
from vibebaton.assistant_transport import TransportError


PROBE_ARGUMENT = "capability-check"
PROBE_VALUE = "vibebaton-probe-ok"
USAGE = {"prompt_tokens": 10, "completion_tokens": 3}


def _completion(
    content: str | None,
    *,
    tool_calls: list[dict[str, object]] | None = None,
    usage: dict[str, int] | None = USAGE,
    finish_reason: str = "stop",
) -> MockResponse:
    message: dict[str, object] = {"content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    payload: dict[str, object] = {
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }
    if usage is not None:
        payload["usage"] = dict(usage)
    return MockResponse.from_json(payload)


def _tool_call(
    *,
    arguments: str | None = None,
    name: str = "probe_echo",
    call_id: str = "call_probe",
) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": arguments if arguments is not None else json.dumps({"value": PROBE_ARGUMENT}),
        },
    }


def _sse_delta(**fields: object) -> dict[str, object]:
    return {"choices": [{"index": 0, "delta": fields}]}


def _sse_text(parts: list[str], *, usage: dict[str, int] | None = USAGE) -> MockResponse:
    chunks: list[dict[str, object]] = [_sse_delta(content=part) for part in parts]
    if usage is not None:
        chunks.append({"choices": [], "usage": dict(usage)})
    return MockResponse(sse_chunks=chunks)


def _stream_tool_response() -> MockResponse:
    return MockResponse(sse_chunks=[
        _sse_delta(tool_calls=[{
            "index": 0,
            "id": "call_probe",
            "type": "function",
            "function": {"name": "probe_echo", "arguments": '{"value":"'},
        }]),
        _sse_delta(tool_calls=[{
            "index": 0,
            "function": {"arguments": "capability-"},
        }]),
        _sse_delta(tool_calls=[{
            "index": 0,
            "function": {"arguments": 'check"}'},
        }]),
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": dict(USAGE)},
    ])


def _plain_only_responses() -> list[MockResponse]:
    return [
        _completion("Hello."),
        _completion("No streaming here."),
        _completion("I cannot call tools."),
        _completion("No streamed tools here."),
    ]


def _with_sse_responses() -> list[MockResponse]:
    return [
        _completion("Hello."),
        _sse_text(["Hello", " from SSE."]),
        _completion("I cannot call tools."),
        _completion("No streamed tools here."),
    ]


def _with_tools_responses() -> list[MockResponse]:
    return [
        _completion("Hello."),
        _completion("No streaming here."),
        _completion(None, tool_calls=[_tool_call()], finish_reason="tool_calls"),
        _completion(f"The tool returned {PROBE_VALUE}."),
        _completion("No streamed tools here."),
    ]


def _all_responses() -> list[MockResponse]:
    return [
        _completion("Hello."),
        _sse_text(["Hello", " from SSE."]),
        _completion(None, tool_calls=[_tool_call()], finish_reason="tool_calls"),
        _completion(f"The tool returned {PROBE_VALUE}."),
        _stream_tool_response(),
        _sse_text([f"The tool returned {PROBE_VALUE}", "."]),
    ]


def _probe_config(server: MockChatCompletionsServer, *, effort: str | None = None) -> ApiConfig:
    return ApiConfig(
        base_url=f"{server.base_url}/v1",
        model="assistant-probe",
        headers={"X-Client": "studio"},
        effort=effort,
    )


def _record(
    *,
    plain: bool = True,
    sse_text: bool = False,
    tools: bool = False,
    stream_tools: bool = False,
) -> ProbeResult:
    return ProbeResult(
        plain=plain,
        sse_text=sse_text,
        tools=tools,
        stream_tools=stream_tools,
        timestamp="2026-12-06T12:00:00Z",
    )


class TestProbeCombinations(unittest.TestCase):
    def test_four_mock_support_combinations_match_rfc_tiers(self) -> None:
        cases = [
            ("plain only", _plain_only_responses, (True, False, False, False), 4, "page_only"),
            ("plus SSE", _with_sse_responses, (True, True, False, False), 4, "page_only_stream"),
            ("plus non-stream tools", _with_tools_responses, (True, False, True, False), 5,
             "query_on_demand_typewriter"),
            ("all capabilities", _all_responses, (True, True, True, True), 6, "query_on_demand_stream"),
        ]
        for label, build_responses, expected, request_count, tier in cases:
            with self.subTest(case=label):
                with MockChatCompletionsServer(build_responses()) as server:
                    outcome = probe_endpoint(
                        _probe_config(server, effort=None),
                        "sk-probe-combination-secret",
                        timeout_sec=5.0,
                    )
                    requests = list(server.requests)

                self.assertEqual(
                    (outcome.plain, outcome.sse_text, outcome.tools, outcome.stream_tools),
                    expected,
                )
                self.assertTrue(outcome.ready)
                self.assertEqual(outcome.record.plain, expected[0])
                self.assertEqual(decide_tier(outcome, "api", False), tier)
                self.assertEqual(decide_tier(outcome, "default", False), tier)
                self.assertEqual(len(requests), request_count)
                self.assertEqual(len(outcome.calls), request_count)
                self.assertEqual(len(outcome.usages), request_count)
                expected_calls = {
                    4: ["plain", "sse_text", "tools", "stream_tools"],
                    5: ["plain", "sse_text", "tools", "tools", "stream_tools"],
                    6: ["plain", "sse_text", "tools", "tools", "stream_tools", "stream_tools"],
                }
                self.assertEqual(
                    [call.capability for call in outcome.calls],
                    expected_calls[request_count],
                )

                self.assertEqual(outcome.reason, "")
                self.assertEqual(outcome.usages[1], USAGE if expected[1] else None)
                self.assertEqual(outcome.usages[2], USAGE)
                self.assertEqual(outcome.usages[-1], USAGE if expected[3] else None)

    def test_all_capabilities_restore_streamed_tool_arguments_and_report_usage(self) -> None:
        with MockChatCompletionsServer(_all_responses()) as server:
            outcome = probe_endpoint(
                _probe_config(server),
                "sk-probe-usage-secret",
                timeout_sec=5.0,
            )
            requests = list(server.requests)

        self.assertTrue(outcome.stream_tools)
        for index in (2, 4):
            self.assertNotIn(PROBE_VALUE.encode(), requests[index].body)
        bodies = [json.loads(request.body) for request in requests]
        headers = {key.lower(): value for key, value in requests[0].headers.items()}
        self.assertEqual(headers["authorization"], "Bearer sk-probe-usage-secret")
        self.assertEqual(headers["x-client"], "studio")
        self.assertEqual(bodies[0], {
            "model": "assistant-probe",
            "messages": [{"role": "user", "content": "What is 2 + 2? Answer briefly."}],
        })
        self.assertEqual(
            [body.get("stream", False) for body in bodies],
            [False, True, False, False, True, True],
        )
        for index in (3, 5):
            (tool_spec,) = bodies[index - 1]["tools"]
            self.assertEqual(tool_spec["function"]["name"], "probe_echo")
            _, assistant, tool_result = bodies[index]["messages"]
            (call,) = assistant["tool_calls"]
            self.assertEqual(call["id"], "call_probe")
            self.assertEqual(json.loads(call["function"]["arguments"]), {"value": PROBE_ARGUMENT})
            self.assertEqual(tool_result["role"], "tool")
            self.assertEqual(tool_result["tool_call_id"], call["id"])
            self.assertEqual(json.loads(tool_result["content"]), {"value": PROBE_VALUE})
        self.assertEqual(
            [call.phase for call in outcome.calls],
            ["request", "request", "request", "tool_result", "request", "tool_result"],
        )
        self.assertEqual(outcome.usages, (USAGE,) * 6)
        self.assertEqual(
            outcome.record,
            ProbeResult(
                plain=True,
                sse_text=True,
                tools=True,
                stream_tools=True,
                timestamp=outcome.timestamp,
                reason="",
            ),
        )

    def test_wrong_probe_value_fails_the_tool_check_without_a_follow_up(self) -> None:
        responses = [
            _completion("Hello."),
            _completion("No streaming here."),
            _completion(
                None,
                tool_calls=[_tool_call(arguments=json.dumps({"value": "wrong-value"}))],
                finish_reason="tool_calls",
            ),
            _completion("No streamed tools here."),
        ]
        with MockChatCompletionsServer(responses) as server:
            outcome = probe_endpoint(_probe_config(server), "sk-probe-secret", timeout_sec=5.0)
            request_count = len(server.requests)

        self.assertTrue(outcome.plain)
        self.assertFalse(outcome.tools)
        self.assertEqual(request_count, 4)
        self.assertFalse(outcome.calls[2].ok)
        self.assertIn("expected argument", outcome.calls[2].reason)

    def test_final_answer_must_contain_the_probe_value(self) -> None:
        responses = [
            _completion("Hello."),
            _completion("No streaming here."),
            _completion(None, tool_calls=[_tool_call()], finish_reason="tool_calls"),
            _completion("The tool returned something."),
            _completion("No streamed tools here."),
        ]
        with MockChatCompletionsServer(responses) as server:
            outcome = probe_endpoint(_probe_config(server), "sk-probe-secret", timeout_sec=5.0)
            request_count = len(server.requests)

        self.assertFalse(outcome.tools)
        self.assertEqual(request_count, 5)
        self.assertFalse(outcome.calls[3].ok)
        self.assertIn("did not contain the probe value", outcome.calls[3].reason)

    def test_text_with_another_tool_call_does_not_complete_the_round_trip(self) -> None:
        responses = [
            _completion("Hello."),
            _sse_text(["Only one fragment."]),
            _completion(None, tool_calls=[_tool_call()], finish_reason="tool_calls"),
            _completion(PROBE_VALUE, tool_calls=[_tool_call()], finish_reason="tool_calls"),
            _completion("No streamed tools here."),
        ]
        with MockChatCompletionsServer(responses) as server:
            outcome = probe_endpoint(_probe_config(server), "sk-probe-secret", timeout_sec=5.0)

        self.assertTrue(outcome.ready)
        self.assertFalse(outcome.sse_text)
        self.assertFalse(outcome.tools)
        self.assertEqual(outcome.calls[3].usage, USAGE)

    def test_incomplete_endpoint_configuration_never_calls_the_transport(self) -> None:
        with patch.object(assistant_probe, "chat_completions", side_effect=AssertionError("no call")) as transport:
            outcome = probe_endpoint(ApiConfig(base_url="", model="assistant"), "sk-probe-secret", transport)
        self.assertFalse(outcome.ready)
        self.assertEqual(outcome.calls, ())
        transport.assert_not_called()


class TestPageTierToolExposure(AssistantChatCase):
    def test_http_page_tiers_offer_directory_data_without_tools(self) -> None:
        answer = "Open Blueprint."
        for tier, stream, reply in (
            (PAGE_ONLY, False, _completion(answer)),
            (PAGE_ONLY_STREAM, True, _sse_text([answer])),
        ):
            with self.subTest(tier=tier), MockChatCompletionsServer([reply]) as endpoint:
                self.api_settings(endpoint, stream=stream)
                self.assertEqual(self.done(self.ask("Where can I start?"), answer)["tier"], tier)

                [request] = endpoint.requests
                body = json.loads(request.body)
                self.assertNotIn("tools", body)
                current = json.loads(body["messages"][-1]["content"])
                self.assertIn(["page.blueprint", "#/blueprint"], current["studio_directory"]["locations"])


class TestProbeFailures(unittest.TestCase):
    def test_authentication_failure_is_redacted_and_stops_without_a_retry(self) -> None:
        secret = "sk-probe-auth-secret"
        with MockChatCompletionsServer([
            MockResponse(
                status=401,
                body=json.dumps({"error": {"message": f"rejected {secret}"}}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            ),
        ]) as server:
            outcome = probe_endpoint(
                _probe_config(server, effort="low"),
                secret,
                timeout_sec=5.0,
            )
            requests = list(server.requests)

        self.assertFalse(outcome.plain)
        self.assertFalse(outcome.ready)
        self.assertFalse(outcome.sse_text)
        self.assertFalse(outcome.tools)
        self.assertFalse(outcome.stream_tools)
        self.assertIn("authentication", outcome.reason.lower())
        self.assertNotIn(secret, outcome.reason)
        self.assertNotIn(server.base_url, outcome.reason)
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(outcome.calls), 1)
        self.assertFalse(outcome.calls[0].ok)
        self.assertIsNone(outcome.calls[0].usage)

    def test_quota_failure_is_redacted_and_stops(self) -> None:
        secret = "sk-probe-quota-secret"
        with MockChatCompletionsServer([
            MockResponse(
                status=429,
                body=json.dumps({"error": {"message": f"{secret} exhausted"}}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            ),
        ]) as server:
            outcome = probe_endpoint(_probe_config(server), secret, timeout_sec=5.0)

        self.assertFalse(outcome.ready)
        self.assertIn("quota", outcome.reason.lower())
        self.assertNotIn(secret, outcome.reason)

    def test_address_failure_omits_the_endpoint_and_error_body(self) -> None:
        response = MockResponse.from_json({"error": {"message": "private upstream path"}}, status=404)
        with MockChatCompletionsServer([response]) as server:
            outcome = probe_endpoint(_probe_config(server), "sk-probe-secret", timeout_sec=5.0)

        self.assertFalse(outcome.ready)
        self.assertEqual(outcome.reason, "Chat Completions address not found (HTTP 404)")
        self.assertEqual(outcome.calls[0].reason, outcome.reason)

    def test_connection_refused_is_redacted_and_not_ready(self) -> None:
        secret = "sk-probe-network-secret"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            refused_url = f"http://127.0.0.1:{probe.getsockname()[1]}"
            outcome = probe_endpoint(
                ApiConfig(base_url=refused_url, model="assistant-probe"),
                secret,
                timeout_sec=5.0,
            )

        self.assertFalse(outcome.ready)
        self.assertIn("refused", outcome.reason.lower())
        self.assertNotIn(secret, outcome.reason)
        self.assertNotIn(refused_url, outcome.reason)
        self.assertEqual(len(outcome.calls), 1)

    def test_timeout_is_redacted_and_not_ready(self) -> None:
        secret = "sk-probe-timeout-secret"
        with MockChatCompletionsServer([
            MockResponse.from_json({"ok": True}, delay_sec=10.0),
        ]) as server:
            started = time.monotonic()
            outcome = probe_endpoint(_probe_config(server), secret, timeout_sec=0.2)
            elapsed = time.monotonic() - started
            endpoint = server.base_url

        self.assertFalse(outcome.ready)
        self.assertIn("timed out", outcome.reason.lower())
        self.assertNotIn(secret, outcome.reason)
        self.assertNotIn(endpoint, outcome.reason)
        self.assertLess(elapsed, 2.5)
        self.assertEqual(len(outcome.calls), 1)

    def test_rejected_explicit_effort_is_retried_without_effort(self) -> None:
        responses = [
            MockResponse(
                status=400,
                body=json.dumps({"error": {"message": "reasoning_effort is not supported"}}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            ),
            *_plain_only_responses(),
        ]
        with MockChatCompletionsServer(responses) as server:
            outcome = probe_endpoint(
                _probe_config(server, effort="high"),
                "sk-probe-effort-secret",
                timeout_sec=5.0,
            )
            requests = list(server.requests)

        self.assertTrue(outcome.plain)
        self.assertTrue(outcome.effort_fallback)
        self.assertEqual(
            (outcome.plain, outcome.sse_text, outcome.tools, outcome.stream_tools),
            (True, False, False, False),
        )
        bodies = [json.loads(request.body) for request in requests]
        self.assertEqual(bodies[0]["reasoning_effort"], "high")
        for body in bodies[1:]:
            self.assertNotIn("reasoning_effort", body)
        self.assertFalse(outcome.calls[0].ok)
        self.assertEqual(outcome.calls[0].capability, "plain")
        self.assertIn("retrying without reasoning effort", outcome.calls[0].reason)
        self.assertTrue(outcome.calls[1].ok)

    def test_explicit_rejection_remains_flagged_when_the_retry_fails(self) -> None:
        config = ApiConfig(base_url="https://endpoint.example.test/v1", model="assistant", effort="high")
        failures = [TransportError("reasoning_effort is unsupported"), TimeoutError()]
        with patch.object(assistant_probe, "chat_completions", side_effect=failures) as transport:
            outcome = probe_endpoint(config, None, transport)

        self.assertFalse(outcome.ready)
        self.assertTrue(outcome.effort_fallback)
        self.assertIn("timed out", outcome.reason)
        self.assertEqual([call.kwargs["effort"] for call in transport.call_args_list], ["high", None])
        self.assertEqual(config.effort, "high")

    def test_failed_validation_retry_does_not_change_effort_for_other_checks(self) -> None:
        no_stream = MockResponse.from_json({"error": {"message": "stream is not supported"}}, status=400)
        responses = [
            _completion("Hello."),
            no_stream,
            no_stream,
            _completion(None, tool_calls=[_tool_call()], finish_reason="tool_calls"),
            _completion(PROBE_VALUE),
            _completion("No streamed tools here."),
        ]
        with MockChatCompletionsServer(responses) as server:
            outcome = probe_endpoint(_probe_config(server, effort="high"), "sk-probe-secret", timeout_sec=5.0)
            bodies = [json.loads(request.body) for request in server.requests]

        self.assertTrue(outcome.tools)
        self.assertFalse(outcome.sse_text)
        self.assertFalse(outcome.effort_fallback)
        self.assertEqual(
            [body.get("reasoning_effort") for body in bodies],
            ["high", "high", None, "high", "high", "high"],
        )

    def test_stream_retry_only_counts_fragments_from_the_retry(self) -> None:
        responses = [
            _completion("Hello."),
            MockResponse(sse_chunks=[
                _sse_delta(content="Partial first attempt"),
                {"error": {"message": "reasoning_effort is not supported"}},
            ]),
            _sse_text(["One complete retry fragment."]),
            _completion("I cannot call tools."),
            _completion("No streamed tools here."),
        ]
        with MockChatCompletionsServer(responses) as server:
            outcome = probe_endpoint(_probe_config(server, effort="high"), "sk-probe-secret", timeout_sec=5.0)
            bodies = [json.loads(request.body) for request in server.requests]

        self.assertTrue(outcome.effort_fallback)
        self.assertFalse(outcome.sse_text)
        self.assertEqual([body.get("reasoning_effort") for body in bodies], ["high", "high", None, None, None])
        self.assertEqual(outcome.usages, (USAGE, None, USAGE, USAGE, None))


class TestDecideTier(unittest.TestCase):
    def test_capability_combinations_map_to_tiers(self) -> None:
        cases = [
            (_record(), PAGE_ONLY),
            (_record(sse_text=True), PAGE_ONLY_STREAM),
            (_record(tools=True), QUERY_ON_DEMAND_TYPEWRITER),
            (_record(sse_text=True, tools=True), QUERY_ON_DEMAND_TYPEWRITER),
            (_record(stream_tools=True), QUERY_ON_DEMAND_STREAM),
            (_record(sse_text=True, tools=True, stream_tools=True), QUERY_ON_DEMAND_STREAM),
        ]
        with (
            patch("builtins.open", side_effect=AssertionError("decide_tier must not perform I/O")),
            patch.object(assistant_probe, "chat_completions", side_effect=AssertionError("decide_tier must not probe")),
        ):
            for record, expected in cases:
                with self.subTest(record=record):
                    self.assertEqual(decide_tier(record, "api", False), expected)
                    self.assertEqual(decide_tier(record, "default", False), expected)

    def test_mode_selects_http_cli_or_offline(self) -> None:
        tool_record = _record(tools=True)
        self.assertEqual(decide_tier(tool_record, "cli", True), "cli_page_only")
        self.assertEqual(decide_tier(tool_record, "cli", False), "offline")
        self.assertEqual(decide_tier(None, "api", True), OFFLINE)
        self.assertEqual(decide_tier(None, "default", True), CLI_PAGE_ONLY)
        self.assertEqual(decide_tier(None, "default", False), OFFLINE)
        self.assertEqual(decide_tier({"plain": True, "sse_text": True}, "api", False), PAGE_ONLY_STREAM)
        self.assertEqual(decide_tier({"plain": False, "tools": True}, "default", False), OFFLINE)


class TestChooseDefault(unittest.TestCase):
    def test_picks_first_http_candidate_with_a_passing_probe_and_never_probes(self) -> None:
        first = ApiConfig(base_url="https://first.example.test/v1", model="assistant")
        second = ApiConfig(base_url="https://second.example.test/v1", model="assistant")
        config = AssistantConfig(probes={
            (second.base_url, second.model): _record(sse_text=True, tools=True, stream_tools=True),
        })
        cli = object()

        with (
            patch.object(assistant_probe, "chat_completions", side_effect=AssertionError("choose_default must not probe")) as transport,
            patch.object(assistant_probe, "probe_endpoint", side_effect=AssertionError("choose_default must not probe")) as probe,
        ):
            choice = choose_default(config, [first, second], [cli])

        self.assertEqual(choice.mode, "api")
        self.assertIs(choice.api, second)
        self.assertEqual(choice.tier, QUERY_ON_DEMAND_STREAM)
        self.assertIsNotNone(choice.probe)
        self.assertTrue(choice.ready)
        transport.assert_not_called()
        probe.assert_not_called()

    def test_skips_missing_and_failed_http_records_then_uses_ready_cli(self) -> None:
        missing = ApiConfig(base_url="https://missing.example.test/v1", model="assistant")
        failed = ApiConfig(base_url="https://failed.example.test/v1", model="assistant")
        config = AssistantConfig(probes={
            (failed.base_url, failed.model): _record(plain=False, tools=True),
        })
        first_cli = object()
        second_cli = object()

        choice = choose_default(config, [missing, failed], [first_cli, second_cli])

        self.assertEqual(choice.mode, "cli")
        self.assertIs(choice.cli, first_cli)
        self.assertEqual(choice.tier, CLI_PAGE_ONLY)
        self.assertIsNone(choice.api)

    def test_uses_model_list_order_among_eligible_http_candidates(self) -> None:
        url = "https://endpoint.example.test/v1"
        first = ApiConfig(base_url=url, model="page-only")
        second = ApiConfig(base_url=url, model="streaming-tools")
        config = AssistantConfig(probes={
            (url, second.model): _record(stream_tools=True),
            (url, first.model): _record(),
        })

        choice = choose_default(config, [first, second], [])

        self.assertIs(choice.api, first)
        self.assertEqual(choice.tier, PAGE_ONLY)

    def test_offline_when_no_http_record_or_cli_is_available(self) -> None:
        candidate = ApiConfig(base_url="https://missing.example.test/v1", model="assistant")
        choice = choose_default(AssistantConfig(), [candidate], [])
        self.assertEqual(choice.mode, "offline")
        self.assertEqual(choice.tier, OFFLINE)
        self.assertIsNone(choice.api)
        self.assertIsNone(choice.cli)
        self.assertFalse(choice.ready)

    def test_accepts_base_url_and_model_candidates(self) -> None:
        base_url = "https://tuple.example.test/v1"
        config = AssistantConfig(probes={(base_url, "assistant-mini"): _record(sse_text=True)})
        choice = choose_default(config, [(base_url, "assistant-mini")], [])
        self.assertEqual(choice.mode, "api")
        self.assertEqual(choice.api, ApiConfig(base_url=base_url, model="assistant-mini"))
        self.assertEqual(choice.tier, PAGE_ONLY_STREAM)

    def test_reads_a_mapping_config_with_nested_probes(self) -> None:
        base_url = "https://mapping.example.test/v1"
        config = {"probes": {base_url: {"assistant": _record(tools=True)}}}
        choice = choose_default(config, [{"base_url": base_url, "model": "assistant"}], [])
        self.assertEqual(choice.mode, "api")
        self.assertEqual(choice.tier, QUERY_ON_DEMAND_TYPEWRITER)
        self.assertEqual(choice.probe, _record(tools=True))

    def test_probe_retries_without_effort_when_output_config_is_rejected(self) -> None:
        from vibebaton.assistant_transport import TransportResult

        seen_efforts: list[str | None] = []

        def transport(**kwargs):
            effort = kwargs.get("effort")
            seen_efforts.append(effort)
            if effort is not None:
                raise TransportError("Unsupported parameter: output_config.effort")
            return TransportResult(
                text=PROBE_VALUE if len(seen_efforts) > 3 else "4",
                usage={"prompt_tokens": 10, "completion_tokens": 3},
            )

        outcome = probe_endpoint(
            ApiConfig(base_url="https://api.anthropic.com/v1", model="claude-3-5-haiku-20241022", effort="high"),
            "sk-ant-api03-secret",
            transport=transport,
        )
        self.assertTrue(outcome.plain)
        self.assertTrue(outcome.effort_fallback)
        self.assertEqual(seen_efforts[0], "high")
        self.assertEqual(seen_efforts[1:], [None, None, None, None])


if __name__ == "__main__":
    unittest.main()

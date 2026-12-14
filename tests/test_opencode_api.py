"""Unit tests for OpenCode Console/Inference API, OpenAI Responses transport, and Studio endpoints."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vibebaton import anthropic_messages, assistant, openai_responses, opencode_api, studio_settings, web_opencode
from vibebaton.assistant_config import ApiConfig
from vibebaton.assistant_transport import ChatMessage, ToolCall, ToolSpec
from vibebaton.config import BatonConfig, DaemonSettings, PolicySettings, ProviderConfig


class _DummyResponse:
    def __init__(self, body: bytes) -> None:
        self._buf = io.BytesIO(body)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def readline(self) -> bytes:
        return self._buf.readline()


class TestStudioSettingsOpenCode(unittest.TestCase):
    def test_opencode_use_go_defaults_true_and_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cred = Path(tmp) / "credentials.json"
            self.assertTrue(studio_settings.load_opencode_use_go(cred))
            self.assertFalse(studio_settings.save_opencode_use_go(cred, False))
            self.assertFalse(studio_settings.load_opencode_use_go(cred))
            self.assertTrue(studio_settings.save_opencode_use_go(cred, True))
            self.assertTrue(studio_settings.load_opencode_use_go(cred))
            with self.assertRaises(ValueError):
                studio_settings.save_opencode_use_go(cred, "yes")


class TestOpenCodeApiClient(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cred_path = Path(self.tmp.name) / "credentials.json"
        opencode_api._MEMORY_CACHE.clear()

    def test_fetch_models_reads_console_go_and_non_go_and_filters_non_chat(self) -> None:
        console_payload = {
            "opencode": {
                "id": "opencode",
                "name": "Workspace / OpenCode",
                "models": {
                    "gpt-6.1-sol": {
                        "id": "gpt-6.1-sol",
                        "name": "GPT-6.1 Sol",
                        "type": "chat",
                        "recommended_api": "responses",
                        "capabilities": {"reasoning": {"supported": True, "effort": ["low", "medium", "high"]}},
                        "limit": {"context": 400000, "output": 128000},
                        "cost": {"text": {"input": {"price": 1.5}, "output": {"price": 6.0}}},
                        "api": {"responses": {"base_url": "https://opencode.ai/inference/openai/v1"}},
                    },
                    "qwen3-embedding-8b": {
                        "id": "qwen3-embedding-8b",
                        "name": "Qwen3 Embedding",
                        "type": "embedding",
                        "recommended_api": "embeddings",
                        "api": {"embeddings": {"base_url": "https://opencode.ai/inference/openai/v1"}},
                    },
                },
            },
            "opencode-go": {
                "id": "opencode-go",
                "name": "Workspace / OpenCode Go",
                "models": {
                    "deepseek-v4.1-flash": {
                        "id": "deepseek-v4.1-flash",
                        "name": "DeepSeek V4.1 Flash 1214",
                        "canonical_id": "deepseek/deepseek-v4.1-flash-1214",
                        "type": "chat",
                        "recommended_api": "chat-completions",
                        "capabilities": {"reasoning": {"supported": True, "effort": ["low", "high", "max"]}},
                        "limit": {"context": 1000000, "output": 384000},
                        "go": {"monthly_usage": {"go": 15, "go-plus": 60, "go-teams": 20}, "zdr": False, "training": False},
                        "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/go/openai/v1"}},
                    },
                    "claude-haiku-5-5": {
                        "id": "claude-haiku-5-5",
                        "name": "Claude Haiku 5.5",
                        "type": "chat",
                        "recommended_api": "messages",
                        "capabilities": {"reasoning": {"supported": True, "effort": ["low", "high"]}},
                        "api": {"messages": {"base_url": "https://opencode.ai/inference/go/anthropic/v1"}},
                    },
                },
            },
        }

        with patch.object(opencode_api, "_http_get_json", return_value=console_payload):
            go_res = opencode_api.fetch_models(
                "oc_sk_test", use_go=True, credentials_path=self.cred_path, force_refresh=True,
            )
            std_res = opencode_api.fetch_models(
                "oc_sk_test", use_go=False, credentials_path=self.cred_path, force_refresh=True,
            )

        self.assertEqual([m["id"] for m in go_res["models"]], ["deepseek-v4.1-flash", "claude-haiku-5-5"])
        self.assertEqual(go_res["models"][0]["go_monthly_usage"], {"go": 15.0, "go-plus": 60.0, "go-teams": 20.0})
        self.assertEqual([m["id"] for m in std_res["models"]], ["gpt-6.1-sol"])
        self.assertEqual(std_res["models"][0]["recommended_api"], "responses")

        studio_settings.save_opencode_use_go(self.cred_path, True)
        self.assertEqual(
            opencode_api.resolve_opencode_target("claude-haiku-5-5", credentials_path=self.cred_path),
            ("messages", "https://opencode.ai/inference/go/anthropic/v1"),
        )
        studio_settings.save_opencode_use_go(self.cred_path, False)
        self.assertEqual(
            opencode_api.resolve_opencode_target("gpt-6.1-sol", credentials_path=self.cred_path),
            ("responses", "https://opencode.ai/inference/openai/v1"),
        )

    def test_fetch_models_falls_back_to_inference_list(self) -> None:
        inf_payload = {
            "object": "list",
            "data": [
                {
                    "id": "glm-5.3",
                    "name": "GLM-5.3",
                    "type": "chat",
                    "recommended_api": "chat-completions",
                    "capabilities": {"reasoning": {"effort": ["low", "high", "max"]}},
                    "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/go/openai/v1"}},
                }
            ],
        }
        with patch.object(opencode_api, "_http_get_json", return_value=inf_payload):
            res = opencode_api.fetch_models(
                None, use_go=True, credentials_path=self.cred_path, force_refresh=True,
            )
        self.assertEqual(res["source"], "inference")
        self.assertEqual(res["models"][0]["id"], "glm-5.3")

    def test_fetch_usage_export_aggregates_csv(self) -> None:
        csv_body = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,output_tokens,"
            "cache_read_tokens,cache_write_5m_tokens,cache_write_1h_tokens,cost_micro_cents,cost_usd\r\n"
            "2026-12-14,member,user_1,a@b.c,opencode-go,deepseek-v4.1-flash,10,1000,200,500,0,0,0,0\r\n"
            "2026-12-14,member,user_1,a@b.c,opencode,gpt-6.1-sol,2,400,100,0,50,0,1200000,1.2\r\n"
        ).encode("utf-8")
        with patch.object(opencode_api, "_http_get", return_value=csv_body):
            summary = opencode_api.fetch_usage_export("oc_sk_test", range_str="7d")
        self.assertEqual(summary["totals"], {
            "requests": 12,
            "input_tokens": 1400,
            "output_tokens": 300,
            "cache_read_tokens": 500,
            "cache_write_tokens": 50,
            "cost_usd": 1.2,
        })
        self.assertEqual(summary["by_model"][0]["model"], "gpt-6.1-sol")
        self.assertEqual(summary["by_model"][1]["provider"], "opencode-go")


class TestOpenAIResponsesAndAnthropicOpenCode(unittest.TestCase):
    def test_responses_payload_completion_and_streaming(self) -> None:
        messages = [
            ChatMessage(role="system", content="Be concise."),
            ChatMessage(role="user", content="Hi"),
            ChatMessage(role="assistant", content="", tool_calls=(ToolCall(id="call_1", name="echo", arguments='{"x":1}'),)),
            ChatMessage(role="tool", tool_call_id="call_1", content="ok"),
        ]
        payload = openai_responses.build_responses_payload(
            "gpt-6.1-sol",
            messages,
            tools=[ToolSpec(name="echo", description="Echo", parameters={"type": "object"})],
            effort="high",
            stream=True,
        )
        self.assertEqual(payload["instructions"], "Be concise.")
        self.assertEqual(payload["reasoning"], {"effort": "high"})
        self.assertTrue(payload["stream"])

        completion_body = json.dumps({
            "status": "completed",
            "output": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Think first."}]},
                {"type": "message", "content": [{"type": "output_text", "text": "Final reply."}]},
                {"type": "function_call", "call_id": "call_2", "name": "ping", "arguments": "{}"},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 2}},
        }).encode("utf-8")
        parsed = openai_responses.read_responses_completion(_DummyResponse(completion_body), None)
        self.assertEqual(parsed.text, "Final reply.")
        self.assertEqual(parsed.thinking, "Think first.")
        self.assertEqual(parsed.tool_calls, [ToolCall(id="call_2", name="ping", arguments="{}")])
        self.assertEqual(parsed.usage, {"prompt_tokens": 10, "completion_tokens": 5})

        sse_lines = [
            {"type": "response.reasoning_summary_text.delta", "delta": "Step A. "},
            {"type": "response.output_text.delta", "delta": "Hello "},
            {"type": "response.output_text.delta", "delta": "world"},
            {"type": "response.completed", "response": {"status": "completed", "usage": {"input_tokens": 8, "output_tokens": 4}}},
        ]
        sse_wire = "".join(f"data: {json.dumps(item)}\n\n" for item in sse_lines).encode("utf-8")
        deltas: list[str] = []
        t_deltas: list[str] = []
        streamed = openai_responses.read_responses_stream(
            _DummyResponse(sse_wire), None, deltas.append, t_deltas.append,
        )
        self.assertEqual(t_deltas, ["Step A. "])
        self.assertEqual(deltas, ["Hello ", "world"])
        self.assertEqual(streamed.thinking, "Step A. ")
        self.assertEqual(streamed.text, "Hello world")
        self.assertEqual(streamed.usage, {"prompt_tokens": 8, "completion_tokens": 4})

    def test_anthropic_route_for_opencode_uses_bearer_and_streams_thinking(self) -> None:
        url = "https://opencode.ai/inference/go/anthropic/v1"
        self.assertTrue(anthropic_messages.is_anthropic_api(url))
        headers = anthropic_messages.apply_anthropic_headers({}, api_key="oc_sk_123", url=url, lowercase=True)
        self.assertEqual(headers.get("authorization"), "Bearer oc_sk_123")
        self.assertNotIn("x-api-key", headers)

        sse = (
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"ponder"}}\n\n'
            'data: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"done"}}\n\n'
            'data: {"type":"message_stop"}\n\n'
        ).encode("utf-8")
        t_deltas: list[str] = []
        deltas: list[str] = []
        res = anthropic_messages.read_messages_stream(_DummyResponse(sse), None, deltas.append, t_deltas.append)
        self.assertEqual(t_deltas, ["ponder"])
        self.assertEqual(deltas, ["done"])
        self.assertEqual(res.thinking, "ponder")
        self.assertEqual(res.text, "done")


class TestWebOpenCodeHandlers(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.server = SimpleNamespace(
            credentials_path=root / "credentials.json",
            credentials_write_path=lambda: root / "credentials.json",
            config_lock=threading.Lock(),
            provider_probe_cache=SimpleNamespace(invalidate=lambda _p: None),
            loader=SimpleNamespace(reload=lambda force=False: None),
        )
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        os.environ.pop("OPENCODE_API_KEY", None)
        opencode_api._MEMORY_CACHE.clear()

    def test_status_settings_models_and_usage_handlers(self) -> None:
        status, body = web_opencode.get_status(self.server)  # type: ignore[arg-type]
        self.assertEqual(status, 200)
        self.assertFalse(body["configured"])
        self.assertTrue(body["use_go"])

        with patch.object(opencode_api, "fetch_me", return_value={"workspace": {"name": "Acme"}, "scopes": ["models:read"]}):
            status, updated = web_opencode.put_settings(
                self.server,  # type: ignore[arg-type]
                {"use_go": False, "api_key": "oc_sk_example_0123456789"},
            )
        self.assertEqual(status, 200)
        self.assertTrue(updated["configured"])
        self.assertFalse(updated["use_go"])
        self.assertEqual(updated["me"], {"workspace": {"name": "Acme"}, "scopes": ["models:read"]})

        with patch.object(opencode_api, "fetch_models", return_value={"use_go": False, "models": [{"id": "gpt-6.1-sol"}]}):
            m_status, m_body = web_opencode.get_models(self.server, {"refresh": ["1"]})  # type: ignore[arg-type]
        self.assertEqual(m_status, 200)
        self.assertEqual(m_body["models"], [{"id": "gpt-6.1-sol"}])

        with (
            patch.object(opencode_api, "fetch_usage_export", return_value={"range": "7d", "totals": {"requests": 3}}),
            patch.object(opencode_api, "fetch_budget_policies", return_value=[{"id": "p1", "name": "Monthly"}]),
        ):
            u_status, u_body = web_opencode.get_usage(self.server, {"range": ["7d"]})  # type: ignore[arg-type]
        self.assertEqual(u_status, 200)
        self.assertEqual(u_body["usage"], {"range": "7d", "totals": {"requests": 3}})
        self.assertEqual(u_body["budget_policies"], [{"id": "p1", "name": "Monthly"}])


class TestAssistantOpenCodeResolution(unittest.TestCase):
    def test_resolve_api_config_handles_opencode_http_fallback(self) -> None:
        project = BatonConfig(
            daemon=DaemonSettings(),
            policies=PolicySettings(),
            providers={},
            roles={},
        )
        resolved = assistant.resolve_api_config(ApiConfig(source="opencode_http", model="deepseek-v4.1-flash"), project)
        assert resolved is not None
        api, provider = resolved
        self.assertEqual(api.base_url, "https://opencode.ai/inference")
        self.assertEqual(provider.api_key_env, "OPENCODE_API_KEY")

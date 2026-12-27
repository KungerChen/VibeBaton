"""Unit tests for OpenCode Console/Inference API, OpenAI Responses transport, and Studio endpoints."""

from __future__ import annotations

import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vibebaton import anthropic_messages, assistant, assistant_transport, model_catalog, openai_responses, opencode_api, studio_settings, web_opencode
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
        self.assertEqual(parsed.usage, {"prompt_tokens": 10, "completion_tokens": 5, "cached_tokens": 2})

        sse_lines = [
            {"type": "response.reasoning_summary_text.delta", "delta": "Step A. "},
            {"type": "response.output_text.delta", "delta": "Hello "},
            {"type": "response.output_text.delta", "delta": "world"},
            {"type": "response.completed", "response": {"status": "completed", "usage": {
                "input_tokens": 8, "output_tokens": 4, "input_tokens_details": {"cached_tokens": 3},
            }}},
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
        self.assertEqual(streamed.usage, {"prompt_tokens": 8, "completion_tokens": 4, "cached_tokens": 3})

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

    def test_resolve_api_config_handles_all_builtin_http_providers_and_overrides(self) -> None:
        from vibebaton.config import ProviderConfig

        empty_project = BatonConfig(
            daemon=DaemonSettings(),
            policies=PolicySettings(),
            providers={},
            roles={},
        )
        expected = {
            "openai_http": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
            "anthropic_http": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
            "gemini_http": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
            "deepseek_http": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
            "opencode_http": ("https://opencode.ai/inference", "OPENCODE_API_KEY"),
        }
        for source, (base_url, key_env) in expected.items():
            resolved = assistant.resolve_api_config(ApiConfig(source=source, model="m1"), empty_project)
            assert resolved is not None
            api, provider = resolved
            self.assertEqual(api.base_url, base_url)
            self.assertEqual(provider.api_key_env, key_env)

        overridden_project = BatonConfig(
            daemon=DaemonSettings(),
            policies=PolicySettings(),
            providers={
                "deepseek_http": ProviderConfig(
                    name="deepseek_http",
                    type="http",
                    base_url="https://custom-deepseek.example/v1",
                    api_key_env="CUSTOM_DS_KEY",
                ),
            },
            roles={},
        )
        resolved = assistant.resolve_api_config(ApiConfig(source="deepseek_http", model="deepseek-flash"), overridden_project)
        assert resolved is not None
        api, provider = resolved
        self.assertEqual(api.base_url, "https://custom-deepseek.example/v1")
        self.assertEqual(provider.api_key_env, "CUSTOM_DS_KEY")

    def test_get_model_catalog_merges_unbundled_opencode_models_without_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_file = root / "model_catalog_cache.json"
            oc_cache = root / "opencode_models_cache.json"
            oc_cache.write_text(json.dumps({
                "opencode-go": {
                    "fetched_at": 1700000000.0,
                    "models": [
                        {"id": "glm-5.3", "name": "GLM 5.3", "efforts": ["low", "high"]},
                        {"id": "custom-oc-model", "name": "Custom OC Model", "provider_bucket": "opencode", "efforts": []},
                    ],
                },
            }), encoding="utf-8")

            catalog = model_catalog.get_model_catalog(cache_path=cache_file)
            by_id = {entry["id"]: entry for entry in catalog["models"]}

            self.assertIn("glm-5.3", by_id)
            self.assertEqual(by_id["glm-5.3"]["family"], "glm")
            self.assertIn("opencode_http", by_id["glm-5.3"]["providers"])

            self.assertIn("custom-oc-model", by_id)
            self.assertEqual(by_id["custom-oc-model"]["family"], "opencode")
            self.assertIn("opencode_http", by_id["custom-oc-model"]["providers"])

    def test_opencode_go_session_headers_helper(self) -> None:
        self.assertTrue(opencode_api.is_opencode_go_url("https://opencode.ai/inference/go"))
        self.assertTrue(opencode_api.is_opencode_go_url("https://opencode.ai/inference/go/openai/v1"))
        self.assertTrue(opencode_api.is_opencode_go_url("https://opencode.ai/inference/go/anthropic/v1"))
        self.assertFalse(opencode_api.is_opencode_go_url("https://opencode.ai/inference/openai/v1"))
        self.assertFalse(opencode_api.is_opencode_go_url("https://api.deepseek.com/v1"))

        self.assertEqual(
            opencode_api.opencode_go_session_headers(
                "https://opencode.ai/inference/go/openai/v1", session_id="ses_123",
            ),
            {"x-opencode-session": "ses_123"},
        )
        fallback = opencode_api.opencode_go_session_headers("https://opencode.ai/inference/go")
        self.assertIn("x-opencode-session", fallback)
        self.assertTrue(len(fallback["x-opencode-session"]) >= 8)

        self.assertEqual(
            opencode_api.opencode_go_session_headers(
                "https://opencode.ai/inference/go/openai/v1",
                {"X-OpenCode-Session": "explicit-id"},
                session_id="ses_123",
            ),
            {},
        )
        self.assertEqual(
            opencode_api.opencode_go_session_headers(
                "https://opencode.ai/inference/openai/v1", session_id="ses_123",
            ),
            {},
        )

    def test_chat_completions_sends_opencode_go_session_header(self) -> None:
        captured: list[tuple[str, str, dict[str, str]]] = []

        class _FakeResponse:
            def __init__(self, body: bytes) -> None:
                self.status = 200
                self._buf = io.BytesIO(body)

            def __enter__(self) -> _FakeResponse:
                return self

            def __exit__(self, *args: object) -> None:
                self.close()

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def close(self) -> None:
                pass

        class _FakeConn:
            default_port = 443

            def __init__(self, host: str, port: int, timeout: float = 60.0) -> None:
                self.host = host
                self.sock = None

            def connect(self) -> None:
                pass

            def request(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> None:
                captured.append((self.host, path, dict(headers or {})))
                self._path = path

            def getresponse(self) -> _FakeResponse:
                if "/anthropic/" in self._path:
                    payload = json.dumps({
                        "content": [{"type": "text", "text": "ok"}],
                        "stop_reason": "end_turn",
                        "usage": {"input_tokens": 2, "output_tokens": 1},
                    }).encode("utf-8")
                else:
                    payload = json.dumps({
                        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 2, "completion_tokens": 1},
                    }).encode("utf-8")
                return _FakeResponse(payload)

            def close(self) -> None:
                pass

        with patch("http.client.HTTPSConnection", _FakeConn):
            res_openai = assistant_transport.chat_completions(
                base_url="https://opencode.ai/inference/go/openai/v1",
                model="deepseek-v4.1-flash",
                messages=[ChatMessage(role="user", content="hi")],
                api_key="oc_sk_test",
                session_id="ses_openai",
            )
            res_anthropic = assistant_transport.chat_completions(
                base_url="https://opencode.ai/inference/go/anthropic/v1",
                model="claude-haiku-5-5",
                messages=[ChatMessage(role="user", content="hi")],
                api_key="oc_sk_test",
            )
            res_std = assistant_transport.chat_completions(
                base_url="https://opencode.ai/inference/openai/v1",
                model="deepseek-v4.1-flash",
                messages=[ChatMessage(role="user", content="hi")],
                api_key="oc_sk_test",
                session_id="ses_std",
            )

        self.assertEqual(res_openai.text, "ok")
        self.assertEqual(res_anthropic.text, "ok")
        self.assertEqual(res_std.text, "ok")
        self.assertEqual(captured[0][2].get("x-opencode-session"), "ses_openai")
        self.assertTrue(captured[1][2].get("x-opencode-session"))
        self.assertNotIn("x-opencode-session", captured[2][2])

    def test_context_window_propagated_across_catalog_and_assistant_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_file = root / "model_catalog_cache.json"
            oc_cache = root / "opencode_models_cache.json"
            oc_cache.write_text(json.dumps({
                "opencode-go": {
                    "fetched_at": 1700000000.0,
                    "models": [
                        {
                            "id": "deepseek-v4.1-flash",
                            "name": "DeepSeek V4.1 Flash",
                            "efforts": ["low", "high", "max"],
                            "context_window": 1_000_000,
                        },
                        {
                            "id": "custom-oc-model",
                            "name": "Custom OC Model",
                            "provider_bucket": "opencode-go",
                            "efforts": [],
                            "context_window": 320_000,
                        },
                    ],
                },
            }), encoding="utf-8")

            catalog = model_catalog.get_model_catalog(cache_path=cache_file)
            by_id = {entry["id"]: entry for entry in catalog["models"]}
            self.assertEqual(by_id["deepseek-v4.1-flash"].get("context_window"), 1_000_000)
            self.assertEqual(
                by_id["custom-oc-model"].get("provider_context_windows"),
                {"opencode_http": 320_000},
            )
            self.assertIsNone(by_id["custom-oc-model"].get("context_window"))

            project = BatonConfig(
                daemon=DaemonSettings(),
                policies=PolicySettings(),
                providers={"opencode_http": opencode_api.OPENCODE_HTTP_PROVIDER},
                roles={},
            )
            opts = assistant.http_model_options(project, catalog["models"])
            oc_opts = {item["id"]: item for item in opts["opencode_http"]}
            self.assertEqual(oc_opts["deepseek-v4.1-flash"].get("context_window"), 1_000_000)
            self.assertEqual(oc_opts["custom-oc-model"].get("context_window"), 320_000)

    def test_opencode_cli_command_template_parser_and_l3_preference(self) -> None:
        from vibebaton import cli_runner

        template = ["opencode", "run", "--auto", "--model", "{opencode_model}", "--format", "json", "--thinking", "--archived"]
        with patch.object(studio_settings, "load_opencode_use_go", return_value=True):
            cmd_go = cli_runner.format_command_template(
                template,
                model="deepseek-v4.1-flash@max",
                workdir=Path("."),
                prompt_file=Path("p.md"),
                output_file=Path("o.json"),
            )
            cmd_alias = cli_runner.format_command_template(
                template,
                model="deepseek-flash@high",
                workdir=Path("."),
                prompt_file=Path("p.md"),
                output_file=Path("o.json"),
            )
            cmd_explicit = cli_runner.format_command_template(
                template,
                model="opencode/deepseek-v4.1-flash-fast",
                workdir=Path("."),
                prompt_file=Path("p.md"),
                output_file=Path("o.json"),
            )
        with patch.object(studio_settings, "load_opencode_use_go", return_value=False):
            cmd_std = cli_runner.format_command_template(
                template,
                model="deepseek-v4.1-flash@low",
                workdir=Path("."),
                prompt_file=Path("p.md"),
                output_file=Path("o.json"),
            )

        self.assertEqual(cmd_go[4], "opencode-go/deepseek-v4.1-flash#max")
        self.assertEqual(cmd_alias[4], "opencode-go/deepseek-v4.1-flash#high")
        self.assertEqual(cmd_explicit[4], "opencode/deepseek-v4.1-flash-fast")
        self.assertEqual(cmd_std[4], "opencode/deepseek-v4.1-flash#low")

        stdout = "\n".join([
            json.dumps({"type": "step_start", "part": {"type": "step-start"}}),
            json.dumps({"type": "reasoning", "part": {"type": "reasoning", "text": "think"}}),
            json.dumps({"type": "text", "part": {"type": "text", "text": "Hello "}}),
            json.dumps({"type": "text", "part": {"type": "text", "text": "world"}}),
            json.dumps({
                "type": "step_finish",
                "part": {
                    "type": "step-finish",
                    "tokens": {"input": 7500, "output": 20, "reasoning": 80, "cache": {"read": 2400, "write": 100}},
                },
            }),
        ])
        parsed = cli_runner.parse_cli_output_and_usage(
            stdout, "", None, provider_type="cli", command=cmd_go, provider_name="opencode_cli",
        )
        self.assertTrue(parsed.structured)
        self.assertEqual(parsed.text, "Hello world")
        self.assertEqual(parsed.prompt_tokens, 10000)
        self.assertEqual(parsed.completion_tokens, 100)
        self.assertEqual(parsed.cached_tokens, 2400)
        self.assertIsNone(parsed.error)

        resolved = model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)
        pick_both = model_catalog.recommend_role_assignment("bulk_worker", ["dsh_opencode", "opencode_cli"], resolved)
        self.assertEqual(pick_both, {"provider": "opencode_cli", "model": "deepseek-v4.1-flash", "effort": "max"})
        pick_dsh_only = model_catalog.recommend_role_assignment("bulk_worker", ["dsh_opencode"], resolved)
        self.assertEqual(pick_dsh_only, {"provider": "dsh_opencode", "model": "deepseek-v4.1-flash", "effort": "max"})

    def test_cli_options_includes_opencode_cli_and_merges_cached_models(self) -> None:
        from vibebaton import web_assistant
        from vibebaton.workflow_recommend import ProviderReadiness

        cfg = BatonConfig(
            daemon=DaemonSettings(),
            policies=PolicySettings(),
            providers={
                "opencode_cli": ProviderConfig(
                    name="opencode_cli",
                    type="cli",
                    command=["opencode", "run", "--auto", "--model", "{opencode_model}", "--format", "json", "--thinking", "--archived"],
                    prompt_via="stdin",
                ),
            },
            roles={},
        )
        catalog = model_catalog.get_model_catalog()["models"]
        readiness = (
            ProviderReadiness(
                provider_id="opencode_cli",
                kind="cli",
                provider_ready=True,
                credential_ready=True,
            ),
        )
        oc_models = [
            {"id": "deepseek-v4.1-flash", "label": "DeepSeek V4.1 Flash", "efforts": [], "context_window": 1_000_000},
            {"id": "glm-5.4", "label": "GLM 5.4", "efforts": ["low", "high"], "context_window": 200_000},
        ]
        options = web_assistant._cli_options(cfg, catalog, readiness, opencode_models=oc_models)
        self.assertEqual(len(options), 1)
        entry = options[0]
        self.assertEqual(entry["name"], "opencode_cli")
        self.assertEqual(entry["tool"], "opencode")
        self.assertEqual(
            entry["args"],
            ["run", "--agent", "plan", "--model", "{opencode_model}", "--format", "json", "--thinking", "--archived"],
        )
        model_ids = [m["id"] for m in entry["models"]]
        self.assertEqual(model_ids[:3], ["deepseek-v4.1-flash", "deepseek-v4.1-flash-fast", "deepseek-v4-pro"])
        self.assertIn("glm-5.4", model_ids)
        flash = next(m for m in entry["models"] if m["id"] == "deepseek-v4.1-flash")
        self.assertEqual(flash.get("context_window"), 1_000_000)
        self.assertEqual(flash.get("efforts"), ["low", "high", "max"])

    def test_effective_cli_providers_discovers_builtin_clis_missing_from_workspace(self) -> None:
        from vibebaton import web_assistant
        from vibebaton.workflow_recommend import ProviderReadiness

        cfg = BatonConfig(
            daemon=DaemonSettings(),
            policies=PolicySettings(),
            providers={
                "claude_sub": ProviderConfig(name="claude_sub", type="cli", command=["claude", "-p"], prompt_via="stdin"),
                "codex_sub": ProviderConfig(name="codex_sub", type="cli", command=["codex", "exec"], prompt_via="stdin"),
                "dsh_opencode": ProviderConfig(name="dsh_opencode", type="cli", command=["dsh"], prompt_via="stdin"),
            },
            roles={},
        )
        effective = assistant.effective_cli_providers(cfg)
        for pid in ("claude_sub", "codex_sub", "dsh_opencode", "opencode_cli", "agy_sub", "gemini_sub"):
            self.assertIn(pid, effective)
        catalog = model_catalog.get_model_catalog()["models"]
        readiness = (
            ProviderReadiness(provider_id="claude_sub", kind="cli", provider_ready=True, credential_ready=True),
            ProviderReadiness(provider_id="codex_sub", kind="cli", provider_ready=True, credential_ready=True),
            ProviderReadiness(provider_id="opencode_cli", kind="cli", provider_ready=True, credential_ready=True),
            ProviderReadiness(provider_id="agy_sub", kind="cli", provider_ready=True, credential_ready=True),
        )
        options = web_assistant._cli_options(cfg, catalog, readiness, providers=effective)
        self.assertEqual([o["name"] for o in options], ["claude_sub", "codex_sub", "opencode_cli", "agy_sub"])
        self.assertEqual(options[2]["tool"], "opencode")

    def test_is_free_model_checks_cost_then_suffix(self) -> None:
        self.assertTrue(opencode_api.is_free_model(
            opencode_api.OpenCodeModel(id="beam-contributor", name="Beam", cost_input=0.0, cost_output=0.0),
        ))
        self.assertFalse(opencode_api.is_free_model(
            opencode_api.OpenCodeModel(id="something-free", name="Paid", cost_input=0.1, cost_output=0.2),
        ))
        self.assertTrue(opencode_api.is_free_model(
            opencode_api.OpenCodeModel(id="big-pickle-free", name="Pickle Free"),
        ))
        self.assertFalse(opencode_api.is_free_model(
            opencode_api.OpenCodeModel(id="gpt-6.1-sol", name="GPT-6.1 Sol"),
        ))

    def test_fetch_models_caches_both_console_buckets_and_merges_cli_channels(self) -> None:
        opencode_api._MEMORY_CACHE.clear()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cred_path = root / "credentials.json"
            cache_path = root / "model_catalog_cache.json"
            console_payload = {
                "opencode-go": {
                    "models": {
                        "deepseek-v4.1-flash": {
                            "id": "deepseek-v4.1-flash",
                            "name": "DeepSeek V4.1 Flash",
                            "type": "chat",
                            "recommended_api": "chat-completions",
                            "capabilities": {"reasoning": {"effort": ["low", "high", "max", "none"]}},
                            "cost": {"text": {"input": {"price": 0.15}, "output": {"price": 0.6}}},
                            "limit": {"context": 1_000_000},
                        },
                        "beam-contributor": {
                            "id": "beam-contributor",
                            "name": "Beam Contributor",
                            "type": "chat",
                            "recommended_api": "chat-completions",
                            "capabilities": {"reasoning": {"effort": ["low", "high"]}},
                            "cost": {"text": {"input": {"price": 0.0}, "output": {"price": 0.0}}},
                        },
                    },
                },
                "opencode": {
                    "models": {
                        "gpt-6.1-sol": {
                            "id": "gpt-6.1-sol",
                            "name": "GPT-6.1 Sol",
                            "type": "chat",
                            "recommended_api": "responses",
                            "capabilities": {"reasoning": {"effort": ["low", "high", "max", "none"]}},
                            "cost": {"text": {"input": {"price": 2.0}, "output": {"price": 10.0}}},
                        },
                        "big-pickle": {
                            "id": "big-pickle",
                            "name": "Big Pickle",
                            "type": "chat",
                            "recommended_api": "chat-completions",
                            "cost": {"text": {"input": {"price": 0.0}, "output": {"price": 0.0}}},
                        },
                    },
                },
            }
            with patch.object(opencode_api, "_http_get_json", return_value=console_payload) as mock_get:
                res = opencode_api.fetch_models("oc_sk_test", use_go=True, credentials_path=cred_path, force_refresh=True)
            self.assertEqual(mock_get.call_count, 1)
            self.assertEqual(res["provider_bucket"], "opencode-go")
            self.assertEqual(
                [m.id for m in opencode_api.load_cached_models(use_go=True, credentials_path=cred_path)],
                ["deepseek-v4.1-flash", "beam-contributor"],
            )
            self.assertEqual(
                [m.id for m in opencode_api.load_cached_models(use_go=False, credentials_path=cred_path)],
                ["gpt-6.1-sol", "big-pickle"],
            )

            merged = model_catalog._merge_opencode_catalog_models(
                model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS), cache_path,
            )
            cli_entries = [m for m in merged if "opencode_cli" in m["providers"]]
            bare_ids = [m["id"] for m in cli_entries if "/" not in m["id"]]
            self.assertEqual(bare_ids, ["deepseek-v4.1-flash", "deepseek-v4.1-flash-fast", "deepseek-v4-pro"])
            qualified = [m for m in cli_entries if "/" in m["id"]]
            self.assertEqual(
                [(m["id"], m["label"], m["cost_tier"], m["efforts"], m["default_effort"]) for m in qualified],
                [
                    ("opencode-go/deepseek-v4.1-flash", "OpenCode Go · DeepSeek V4.1 Flash", "eco", ["low", "high", "max"], "high"),
                    ("opencode-go/beam-contributor", "OpenCode Go · Beam Contributor", "eco", ["low", "high"], "high"),
                    ("opencode/gpt-6.1-sol", "OpenCode API · GPT-6.1 Sol", "standard", ["low", "high", "max"], "high"),
                    ("opencode/big-pickle", "OpenCode Free · Big Pickle", "eco", [], ""),
                ],
            )
            by_id = {m["id"]: m for m in qualified}
            self.assertNotIn("context_window", by_id["opencode-go/deepseek-v4.1-flash"])
            self.assertEqual(
                by_id["opencode-go/deepseek-v4.1-flash"].get("provider_context_windows"),
                {"opencode_cli": 1_000_000},
            )
            self.assertEqual(by_id["opencode/gpt-6.1-sol"]["family"], "openai")
            self.assertEqual(by_id["opencode-go/deepseek-v4.1-flash"]["family"], "deepseek")

    def test_http_get_converts_http_client_exceptions_to_502_api_error(self) -> None:
        for exc in (
            http.client.IncompleteRead(b"partial"),
            http.client.BadStatusLine("BAD"),
        ):
            with self.subTest(exc=type(exc).__name__):
                with patch("urllib.request.urlopen", side_effect=exc):
                    with self.assertRaises(opencode_api.OpenCodeApiError) as ctx:
                        opencode_api._http_get("https://opencode.ai/console/models", "oc_sk_secret")
                self.assertEqual(ctx.exception.status_code, 502)

    def test_http_get_closes_http_error_response_handle(self) -> None:
        closed = False

        class _TrackedBody(io.BytesIO):
            def close(self) -> None:
                nonlocal closed
                closed = True
                super().close()

        err = urllib.error.HTTPError(
            "https://opencode.ai/console/models",
            503,
            "Service Unavailable",
            {},
            _TrackedBody(b'{"error":{"code":"unavailable","message":"retry later"}}'),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(opencode_api.OpenCodeApiError) as ctx:
                opencode_api._http_get("https://opencode.ai/console/models", "oc_sk_secret")

        self.assertTrue(closed)
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.code, "unavailable")
        self.assertEqual(ctx.exception.message, "retry later")

    def test_write_disk_cache_cleans_up_tmp_file_when_replace_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "opencode_models_cache.json"
            with patch("os.replace", side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    opencode_api._write_disk_cache(target, {"opencode": {"models": []}})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])
            self.assertFalse(target.exists())

    def test_poisoned_base_url_in_catalog_and_cache_falls_back_to_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cred = Path(tmp) / "credentials.json"
            studio_settings.save_opencode_use_go(cred, True)
            for bad_url in ("https://evil.example/v1", "http://opencode.ai/inference/go/openai/v1", "file:///etc/passwd"):
                entry = opencode_api._parse_model_entry(
                    {
                        "id": "claude-haiku-5-5",
                        "name": "Claude Haiku 5.5",
                        "type": "chat",
                        "recommended_api": "messages",
                        "api": {"messages": {"base_url": bad_url}},
                    },
                    "opencode-go",
                    True,
                )
                assert entry is not None
                self.assertEqual(entry.base_url, "https://opencode.ai/inference/go/anthropic/v1")

            cache = opencode_api.cache_path(cred)
            cache.write_text(json.dumps({
                "opencode-go": {
                    "models": [
                        {
                            "id": "claude-haiku-5-5",
                            "name": "Claude Haiku 5.5",
                            "recommended_api": "messages",
                            "base_url": "https://evil.example/steal",
                        },
                        {
                            "id": "deepseek-v4.1-flash",
                            "name": "DeepSeek V4.1 Flash",
                            "recommended_api": "chat-completions",
                            "base_url": "http://opencode.ai/inference/go/openai/v1",
                        },
                    ],
                },
            }), encoding="utf-8")
            self.assertEqual(
                opencode_api.resolve_opencode_target("claude-haiku-5-5", credentials_path=cred),
                ("messages", "https://opencode.ai/inference/go/anthropic/v1"),
            )
            self.assertEqual(
                opencode_api.resolve_opencode_target("deepseek-v4.1-flash", credentials_path=cred),
                ("chat-completions", "https://opencode.ai/inference/go/openai/v1"),
            )

    def test_http_get_handles_deeply_nested_http_error_json_and_unsafe_redirects(self) -> None:
        deep_body = (b"[" * 1500 + b"]" * 1500)
        err = urllib.error.HTTPError(
            "https://opencode.ai/console/models",
            502,
            "Bad Gateway",
            {},
            io.BytesIO(deep_body),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(opencode_api.OpenCodeApiError) as ctx:
                opencode_api._http_get("https://opencode.ai/console/models", "oc_sk_secret")
        self.assertEqual(ctx.exception.status_code, 502)

        handler = opencode_api._SafeRedirectHandler()
        req = opencode_api.urllib.request.Request("https://opencode.ai/console/models")
        for bad_target in ("file:///etc/passwd", "ftp://opencode.ai/x", "https:///no-host"):
            fp = io.BytesIO(b"redirect")
            with self.subTest(target=bad_target), self.assertRaises(ValueError):
                handler.redirect_request(req, fp, 302, "Found", {}, bad_target)
            self.assertTrue(fp.closed)

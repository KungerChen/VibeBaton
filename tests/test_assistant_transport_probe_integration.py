"""Golden example for the assistant's HTTP settings, credentials and probe routes."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch
from urllib.request import Request

from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from tests.test_web_server import WebServerTestCase
from vibebaton import assistant_config, assistant_transport, credentials
from vibebaton.assistant_cli import run_read_only_cli
from vibebaton.assistant_probe import OFFLINE, QUERY_ON_DEMAND_TYPEWRITER, decide_tier
from vibebaton.web_server import create_server


_CONFIG = "/api/assistant/config"
_PROBE = "/api/assistant/probe"
_MODELS = "/api/assistant/models"
_KEY_NAME = "VIBEBATON_ASSISTANT_API_KEY"
_SECRET = "m1-integration-fixture-private-key"


class TestAssistantTransportProbeIntegration(WebServerTestCase):
    def _put_custom(self, base_url: str) -> tuple[int, Any]:
        status, _, body = self.send_json(_CONFIG, {
            "mode": "api",
            "api": {
                "source": "custom", "base_url": base_url, "model": "fixture-model",
                "headers": {"X-Client": "studio", "Authorization": f"Bearer {_SECRET}"},
            },
            "api_key": _SECRET,
        }, "PUT")
        return status, body

    def test_http_settings_and_probe_round_trip(self) -> None:
        def completion(message: dict[str, object]) -> MockResponse:
            return MockResponse.from_json({"choices": [{"message": message}]})

        upstream = self.enterContext(MockChatCompletionsServer([
            completion({"content": "4"}),
            MockResponse(sse_chunks=[
                {"choices": [{"delta": {"content": "One"}}]},
                {"choices": [{"delta": {"content": " two"}}]},
            ]),
            completion({"content": None, "tool_calls": [{
                "id": "check-1", "type": "function", "function": {
                    "name": "probe_echo", "arguments": '{"value":"capability-check"}',
                },
            }]}),
            completion({"content": "vibebaton-probe-ok"}),
            MockResponse.from_json({"error": _SECRET}, status=400),
        ]))
        endpoint = f"{upstream.base_url}/v1"
        status, saved = self._put_custom(endpoint)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["api_key_masked"], credentials.mask_secret(_SECRET))
        self.assertEqual(saved["api"]["headers"], {"X-Client": "studio"})
        self.assertEqual(self.get(_CONFIG)[2], saved)
        self.assertEqual(json.loads(self.credentials_path.read_text(encoding="utf-8")), {_KEY_NAME: _SECRET})

        status, headers, result = self._request(Request(
            self.base + _PROBE, data=b"{}", method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base, "Sec-Fetch-Site": "same-origin"},
        ))
        self.assertEqual(status, 200, result)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.base)
        expected = {"plain": True, "sse_text": True, "tools": True, "stream_tools": False}
        self.assertEqual({name: result["probe"][name] for name in expected}, expected)
        self.assertEqual(result["tier"], decide_tier(expected, "api", cli_ready=False))
        self.assertEqual(result["tier"], QUERY_ON_DEMAND_TYPEWRITER)
        self.assertEqual(len(upstream.requests), 5)
        for request in upstream.requests:
            self.assertEqual(request.path, "/v1/chat/completions")
            self.assertEqual(request.headers["authorization"], f"Bearer {_SECRET}")
            self.assertEqual(request.headers["x-client"], "studio")
            self.assertEqual(request.json_body["model"], "fixture-model")
            self.assertNotIn(_SECRET.encode(), request.body)
        self.assertEqual(upstream.requests[3].json_body["messages"][-1]["tool_call_id"], "check-1")

        raw = self.assistant_config_path.read_text(encoding="utf-8")
        stored = json.loads(raw)
        self.assertEqual(stored["probes"][endpoint]["fixture-model"], result["probe"])
        self.assertNotIn("api_key", stored["api"])
        self.assertNotIn("api_key_masked", stored)
        refreshed = self.get(_CONFIG)[2]
        self.assertEqual(refreshed["probes"], stored["probes"])
        for document in (raw, json.dumps(saved), json.dumps(result), json.dumps(refreshed)):
            self.assertNotIn(_SECRET, document)

        # A settings form may carry an older snapshot. Only POST /probe produces records.
        status, _, updated = self.send_json(_CONFIG, {"advanced": {"tool_call_cap": 12}, "probes": {}}, "PUT")
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["probes"], refreshed["probes"])
        self.assertEqual(updated["api_key_masked"], saved["api_key_masked"])

    def test_config_cannot_write_credentials_inside_the_served_repository(self) -> None:
        in_repo = self.repo / "credentials.json"
        self.base = self.start_server(create_server(
            self.repo, port=0, credentials_path=in_repo, assistant_config_path=self.assistant_config_path,
        ))
        status, body = self._put_custom("http://127.0.0.1:1/v1")
        self.assertEqual(status, 400, body)
        self.assertIn("outside the repository", body["error"])
        self.assertNotIn(_SECRET, json.dumps(body))
        self.assertFalse(in_repo.exists())
        self.assertFalse(self.assistant_config_path.exists())

    def test_failed_config_save_restores_the_previous_credential(self) -> None:
        status, body = self._put_custom("http://127.0.0.1:1/v1")
        self.assertEqual(status, 200, body)
        original = self.assistant_config_path.read_bytes()
        with patch.object(assistant_config, "save", side_effect=OSError("mock write failure")):
            status, _, body = self.send_json(_CONFIG, {"mode": "cli", "api_key": "replacement"}, "PUT")
        self.assertEqual(status, 500, body)
        self.assertEqual(self.assistant_config_path.read_bytes(), original)
        self.assertEqual(json.loads(self.credentials_path.read_text(encoding="utf-8")), {_KEY_NAME: _SECRET})

    def test_probe_preserves_settings_saved_while_the_endpoint_is_responding(self) -> None:
        pending = threading.Event()
        respond = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                pending.set()
                self.send_response(401 if respond.wait(5) else 504)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        base_url = self.start_server(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        status, saved = self._put_custom(base_url)
        self.assertEqual(status, 200, saved)
        with ThreadPoolExecutor(max_workers=1) as pool:
            probe = pool.submit(self.send_json, _PROBE, {})
            try:
                self.assertTrue(pending.wait(5))
                status, _, updated = self.send_json(_CONFIG, {"api": {"model": "new-selection"}}, "PUT")
                self.assertEqual(status, 200, updated)
            finally:
                respond.set()
            status, _, result = probe.result(timeout=5)
        self.assertEqual(status, 200, result)
        self.assertIn("HTTP 401", result["probe"]["reason"])
        saved = self.get(_CONFIG)[2]
        self.assertEqual(saved["api"]["model"], "new-selection")
        self.assertEqual(saved["probes"][base_url]["fixture-model"], result["probe"])

    def test_models_uses_custom_endpoint_and_manual_fallback(self) -> None:
        requests: list[tuple[str, str | None, str | None]] = []
        upstream_status = 200

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                requests.append((self.path, self.headers.get("Authorization"), self.headers.get("X-Client")))
                payload = json.dumps({"data": [{"id": "fixture-model"}, {"id": _SECRET}]}).encode()
                self.send_response(upstream_status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:
                pass

        base_url = self.start_server(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        status, saved = self._put_custom(f"{base_url}/v1/")
        self.assertEqual(status, 200, saved)
        status, _, result = self.get(_MODELS)
        self.assertEqual(status, 200, result)
        self.assertEqual(requests, [("/v1/models", f"Bearer {_SECRET}", "studio")])
        self.assertEqual(result["models"], [{"id": "fixture-model", "label": "fixture-model", "efforts": []}])
        self.assertFalse(result["allow_manual"])
        self.assertNotIn(_SECRET, json.dumps(result))

        for upstream_status in (404, 405):
            with self.subTest(upstream_status=upstream_status):
                status, _, result = self.get(_MODELS)
                self.assertEqual(status, 200, result)
                self.assertEqual(result["models"], [])
                self.assertTrue(result["allow_manual"])
        upstream_status = 401
        status, _, result = self.get(_MODELS)
        self.assertEqual(status, 502, result)
        self.assertIn("HTTP 401", result["error"])
        self.assertNotIn(_SECRET, json.dumps(result))

    @patch.dict("os.environ", OPENCODE_API_KEY="")
    def test_named_provider_uses_workspace_models_endpoint_and_credentials(self) -> None:
        provider_key = "named-provider-fixture-secret"
        upstream = self.enterContext(MockChatCompletionsServer([
            MockResponse.from_json({"error": provider_key}, status=401),
        ]))
        endpoint = f"{upstream.base_url}/v1"
        with self.config_path.open("a", encoding="utf-8") as config:
            config.write(f'''
[providers.fixture_http]
type = "http"
base_url = "{endpoint}"
api_key_env = "OPENAI_API_KEY"
headers = {{ "X-Client" = "baton.toml" }}

[roles.assistant_fixture]
provider = "fixture_http"
model = "workspace-model@low"
''')
        status, saved = self._put_custom("http://127.0.0.1:1/v1")
        self.assertEqual(status, 200, saved)
        credentials.save_credentials({"OPENAI_API_KEY": provider_key}, self.credentials_path)
        status, _, saved = self.send_json(_CONFIG, {
            "api": {"source": "fixture_http", "model": "workspace-model"},
        }, "PUT")
        self.assertEqual(status, 200, saved)
        status, _, result = self.get(_MODELS)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["source"], "fixture_http")
        self.assertEqual(
            [provider["name"] for provider in result["providers"]],
            # The custom provider stays set up while another one is selected.
            ["custom", "fixture_http", "openai_http", "gemini_http", "opencode_http"],
        )
        providers_by_name = {provider["name"]: provider for provider in result["providers"]}
        self.assertTrue(providers_by_name["fixture_http"]["configured"])
        self.assertTrue(providers_by_name["openai_http"]["configured"])
        self.assertFalse(providers_by_name["gemini_http"]["configured"])
        self.assertIn("gemini-4-carbon", [model["id"] for model in providers_by_name["gemini_http"]["models"]])
        self.assertEqual(result["models"], [{"id": "workspace-model", "label": "workspace-model", "efforts": ["low"]}])
        self.assertEqual(result["models"], providers_by_name["fixture_http"]["models"])

        status, _, result = self.send_json(_PROBE, {})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["tier"], OFFLINE)
        self.assertIn("HTTP 401", result["probe"]["reason"])
        self.assertNotIn(provider_key, json.dumps(result))
        self.assertEqual(len(upstream.requests), 1)
        self.assertEqual(upstream.requests[0].headers["authorization"], f"Bearer {provider_key}")
        self.assertEqual(upstream.requests[0].headers["x-client"], "baton.toml")
        stored = json.loads(self.assistant_config_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["probes"][endpoint]["workspace-model"], result["probe"])

    def test_transport_exports_the_cli_implementation(self) -> None:
        self.assertIs(assistant_transport.run_read_only_cli, run_read_only_cli)

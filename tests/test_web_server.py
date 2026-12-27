"""HTTP contract tests for the VibeBaton canvas server."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stdout
from functools import partial
from html import unescape
from http.client import HTTPConnection, HTTPMessage, HTTPResponse
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tests.loopback_http import LoopbackHTTPConnection, open_loopback_request
from tests.readiness_fixtures import all_ready_host
from vibebaton import __version__, cli, credentials
from vibebaton.config import BatonConfig, DaemonSettings, HotReloadConfig, PolicySettings
from vibebaton.db import StateStore
from vibebaton.report import compute_run_telemetry
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import VibeBatonWebServer, _CanvasRequestHandler, _ProviderProbeCache, _set_toml_role_keys, create_server

PRESET_IDS = (
    "claude_only_3tier",
    "codex_only_3tier",
    "deepseek_bulk_factory",
    "flagship_4tier",
    "review_only_audit",
    "solo_coder_3tier",
    "specialist_panel",
    "starter_2tier",
)
NON_FINITE_JSON_NUMBERS = ("NaN", "Infinity", "-Infinity", "1e400", "-1e400")


def _graph_payload() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "id": "test_graph",
        "name": "Test graph",
        "nodes": [
            {"id": "worker", "type": "worker_node", "label": "Worker"},
            {"id": "gate", "type": "gate_node", "label": "Gate"},
        ],
        "edges": [{"id": "check", "source": "worker", "target": "gate"}],
    }


def _unbounded_cycle() -> dict[str, Any]:
    graph = _graph_payload()
    graph["edges"].append(
        {"id": "retry", "source": "gate", "sourceHandle": "fail", "target": "worker"}
    )
    return graph


def _cycle_json_with_loop_limit(token: str) -> str:
    graph = _unbounded_cycle()
    graph["nodes"][0]["config"] = {"max_loops": "__loop_limit__"}
    return json.dumps(graph).replace('"__loop_limit__"', token)


def _fake_provider_probe(
    config: BatonConfig,
    *,
    provider: str | None = None,
    role: str | None = None,
    model: str | None = None,
    credentials_path: Path | None = None,
) -> credentials.ProbeResult:
    role_config = config.roles.get(role) if role is not None else None
    target = provider or (role_config.provider if role_config else "")
    ok = target in {"codex_sub", "dsh_opencode", "host_native"}
    return {
        "ok": ok,
        "provider": target,
        "detail": "CLI available" if ok else "CLI unavailable",
        "latency_ms": 0.25,
        "install_hint": "" if ok else "Check PATH",
    }


class LoopbackRequestTests(unittest.TestCase):
    def test_only_small_loopback_bodies_are_sent_with_headers(self) -> None:
        def writes(connection_type, host, body, headers, chunked):
            client = connection_type(host, 8080)
            client.sock = Mock()
            client.request("POST", "/api/assistant/probe", body, headers, encode_chunked=chunked)
            return [call.args[0] for call in client.sock.sendall.call_args_list]

        for host, body, headers, chunked, combine in (
            ("127.0.0.1", b"{}", {"Host": "rebound.example"}, False, True),
            ("127.0.0.1", b"x" * 4096, {}, False, True),
            ("127.0.0.1", b"x" * 4097, {}, False, False),
            ("127.0.0.1", b"{}", {"Transfer-Encoding": "chunked"}, True, False),
            ("127.0.0.1", b"2\r\n{}\r\n0\r\n\r\n", {"Transfer-Encoding": "chunked"}, False, False),
            ("example.invalid", b"{}", {}, False, False),
        ):
            with self.subTest(host=host, size=len(body), chunked=chunked):
                original = writes(HTTPConnection, host, body, headers, chunked)
                actual = writes(LoopbackHTTPConnection, host, body, headers, chunked)
                self.assertEqual(actual, [b"".join(original)] if combine else original)
                self.assertEqual(len(actual) == 1, combine)


class WebServerTestCase(unittest.TestCase):
    """Run each test against a fresh loopback server and a temporary repository."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.repo = Path(temp_dir.name).resolve()
        self.config_path = self.repo / ".baton" / "baton.toml"
        self.config_path.parent.mkdir()
        self.example_path = Path(__file__).resolve().parents[1] / "baton.example.toml"
        shutil.copy2(self.example_path, self.config_path)
        self.spawn_calls: list[tuple[Path, Path, str]] = []
        self.credentials_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "credentials.json"
        self.assistant_config_path = self.credentials_path.with_name("assistant_config.json")
        self.enterContext(patch.dict(os.environ))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)
        os.environ["VIBEBATON_DEV_ORIGINS"] = self.DEV_ORIGIN
        self.provider_probe = Mock(side_effect=_fake_provider_probe)

        self.server = self._create_server()
        self.base = self.start_server(self.server)

    def start_server(self, server: ThreadingHTTPServer) -> str:
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, timeout=5)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def _create_server(self) -> ThreadingHTTPServer:
        return create_server(
            self.repo,
            port=0,
            daemon_spawner=self.fake_spawner,
            credentials_path=self.credentials_path,
            assistant_config_path=self.assistant_config_path,
            provider_probe=self.provider_probe,
        )

    def fake_spawner(self, repo_path: Path, config_path: Path, run_id: str) -> int:
        self.spawn_calls.append((repo_path, config_path, run_id))
        return 4242

    def _request(self, request: Request) -> tuple[int, HTTPMessage, Any]:
        try:
            response = open_loopback_request(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            headers = response.headers
            raw = response.read()
            content_type = headers.get_content_type()
            if raw and content_type == "application/json":
                body = json.loads(raw)
            elif raw and content_type.startswith("text/"):
                body = raw.decode(headers.get_content_charset() or "utf-8")
            else:
                body = raw
            return response.status, headers, body

    DEV_ORIGIN = "http://localhost:5173"  # the Vite dev frontend; the only cross-origin caller allowed

    def get(self, path: str) -> tuple[int, HTTPMessage, Any]:
        return self._request(Request(self.base + path, headers={"Origin": self.DEV_ORIGIN}))

    def send_json(
        self, path: str, payload: dict[str, Any], method: str = "POST"
    ) -> tuple[int, HTTPMessage, Any]:
        return self._send_raw_json(path, json.dumps(payload).encode("utf-8"), method)

    def _send_raw_json(
        self, path: str, payload: bytes, method: str = "POST"
    ) -> tuple[int, HTTPMessage, Any]:
        request = Request(
            self.base + path,
            data=payload,
            headers={"Content-Type": "application/json", "Origin": self.DEV_ORIGIN},
            method=method,
        )
        return self._request(request)



class ProviderProbeCacheTests(unittest.TestCase):
    def test_expired_probes_return_stale_without_waiting_and_refresh_once(self) -> None:
        cache = _ProviderProbeCache()
        path = Path("round2-credentials.toml")
        config = BatonConfig(DaemonSettings(), PolicySettings(), {}, {})
        requested = ["codex_sub"]
        refreshing, release, returned = threading.Event(), threading.Event(), threading.Event()
        stale_results = []

        def probe(*args, **kwargs):
            result = _fake_provider_probe(*args, **kwargs)
            if clock.return_value != 100:
                refreshing.set()
                release.wait(5)
                return {**result, "detail": "Refreshed"}
            return result

        with patch("vibebaton.web_server.monotonic", return_value=100) as clock:
            fake_probe = Mock(side_effect=probe)
            initial = cache.check(config, requested, path, fake_probe)
            clock.return_value = 161

            def check_expired():
                stale_results.append(cache.check(config, requested, path, fake_probe))
                returned.set()

            reader = threading.Thread(target=check_expired, daemon=True)
            reader.start()
            try:
                self.assertTrue(refreshing.wait(3))
                self.assertTrue(returned.wait(0.5), "Stale settings waited for the CLI probe")
                self.assertEqual(stale_results, [initial])
                self.assertEqual(cache.check(config, requested, path, fake_probe), initial)
                self.assertEqual(fake_probe.call_count, 2)
            finally:
                release.set()
                reader.join(5)

            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                result = cache.check(config, requested, path, fake_probe)
                if result["codex_sub"]["detail"] == "Refreshed":
                    break
                time.sleep(0.01)
            self.assertEqual(result["codex_sub"]["detail"], "Refreshed")
            self.assertEqual(fake_probe.call_count, 2)

    def test_invalidation_discards_a_refresh_started_before_the_credentials_change(self) -> None:
        cache = _ProviderProbeCache()
        path = Path("round2-credentials.toml")
        config = BatonConfig(DaemonSettings(), PolicySettings(), {}, {})
        requested = ["codex_sub"]
        refreshing, release, entered, completed = (threading.Event() for _ in range(4))
        stale_workers: list[threading.Thread] = []

        def probe(*args, **kwargs):
            result = _fake_provider_probe(*args, **kwargs)
            if clock.return_value == 161:
                stale_workers.append(threading.current_thread())
                refreshing.set()
                release.wait(5)
                return {**result, "detail": "Old credentials"}
            return result

        with patch("vibebaton.web_server.monotonic", return_value=100) as clock:
            initial = cache.check(config, requested, path, probe)
            clock.return_value = 161
            reader = threading.Thread(target=cache.check, args=(config, requested, path, probe), daemon=True)
            reader.start()

            def invalidate():
                entered.set()
                cache.invalidate(path)
                completed.set()

            invalidator = threading.Thread(target=invalidate, daemon=True)
            try:
                self.assertTrue(refreshing.wait(3))
                invalidator.start()
                self.assertTrue(entered.wait(1))
                self.assertTrue(completed.wait(0.5), "Credential invalidation waited for a stale probe")
                clock.return_value = 162
                self.assertEqual(cache.check(config, requested, path, probe), initial)
            finally:
                release.set()
                reader.join(5)
                if invalidator.ident is not None:
                    invalidator.join(5)
                for worker in stale_workers:
                    worker.join(5)
            self.assertEqual(cache.check(config, requested, path, probe), initial)


class TestWebApi(WebServerTestCase):
    def test_health(self) -> None:
        status, headers, body = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        self.assertEqual(
            set(body),
            {"status", "mode", "version", "repo", "config_path", "providers", "quotas", "roles", "system_animates"},
        )
        self.assertIsInstance(body["system_animates"], bool)
        self.assertEqual((body["status"], body["mode"], body["version"]), ("ok", "local", __version__))
        self.assertEqual(body["repo"], str(self.repo))
        self.assertEqual(body["config_path"], str(self.config_path))
        self.assertEqual(body["quotas"], [])
        self.assertEqual(set(body["providers"]["codex_sub"]), {"max_concurrency", "command"})
        role = body["roles"]["bulk_worker"]
        self.assertEqual(set(role), {"provider", "model", "fallback"})
        self.assertEqual(set(role["fallback"][0]), {"provider", "model"})

    def test_lists_eight_presets_with_graphs_and_validation(self) -> None:
        status, _, body = self.get("/api/presets")
        self.assertEqual(status, 200)
        self.assertCountEqual([row["id"] for row in body["presets"]], PRESET_IDS)
        for row in body["presets"]:
            with self.subTest(preset_id=row["id"]):
                self.assertEqual(row["graph"]["id"], row["id"])
                self.assertEqual(len(row["graph"]["nodes"]), row["node_count"])
                self.assertEqual(len(row["graph"]["edges"]), row["edge_count"])
                self.assertIs(row["valid"], True)
                self.assertEqual(row["errors"], [])
                self.assertIsInstance(row["warnings"], list)

    def test_preset_readiness_requires_health_and_keys_for_api_providers(self) -> None:
        status, _, body = self.get("/api/presets")

        self.assertEqual(status, 200)
        readiness = {
            row["id"]: (row["host_ready"], row["missing_providers"]) for row in body["presets"]
        }
        self.assertEqual(readiness["codex_only_3tier"], (True, []))
        self.assertEqual(readiness["claude_only_3tier"], (False, ["claude_sub"]))
        self.assertEqual(readiness["deepseek_bulk_factory"], (False, ["opencode_cli"]))
        self.assertEqual(readiness["flagship_4tier"], (False, ["claude_sub", "opencode_cli"]))

    def test_signed_in_subscription_presets_and_roles_are_ready_without_api_keys(self) -> None:
        self.provider_probe.side_effect = partial(
            credentials.probe_role_or_provider, health_checker=Mock(return_value=(True, "Logged in")),
        )

        status, _, presets = self.get("/api/presets")
        self.assertEqual(status, 200)
        presets_by_id = {row["id"]: row for row in presets["presets"]}
        status, _, config = self.get("/api/config/roles")
        self.assertEqual(status, 200)

        cases = (
            ("claude_sub", "claude_only_3tier", "tactical_planner"),
            ("codex_sub", "codex_only_3tier", "micro_orchestrator"),
        )
        for provider, preset_id, role in cases:
            with self.subTest(provider=provider):
                preset = presets_by_id[preset_id]
                self.assertIs(preset["host_ready"], True)
                self.assertEqual(preset["missing_providers"], [])
                catalog = [row for row in config["model_catalog"] if row["provider"] == provider]
                self.assertTrue(catalog)
                for row in catalog:
                    self.assertIs(row["ready"], True, row)

                status, _, doctor = self.send_json("/api/doctor/role", {"role": role})
                self.assertEqual(status, 200)
                self.assertEqual(doctor["provider"], provider)
                self.assertIs(doctor["ok"], True)
                self.assertEqual(doctor["install_hint"], "")

        self.assertEqual(presets_by_id["deepseek_bulk_factory"]["missing_providers"], [])
        self.assertIs(presets_by_id["deepseek_bulk_factory"]["host_ready"], True)
        dsh = [m for m in config["model_catalog"] if m["provider"] == "dsh_opencode"]
        self.assertTrue(dsh)
        self.assertFalse(any(m["ready"] for m in dsh))

    def test_default_provider_probes_are_cached_across_servers_for_sixty_seconds(self) -> None:
        with (
            patch.object(credentials, "probe_role_or_provider", side_effect=_fake_provider_probe) as probe,
            patch("vibebaton.web_server.monotonic", return_value=100.0) as clock,
        ):
            first, second = (
                self.start_server(create_server(self.repo, port=0, credentials_path=self.credentials_path))
                for _ in range(2)
            )
            self.assertEqual(self._request(Request(first + "/api/config/roles"))[0], 200)
            self.assertCountEqual([call.kwargs["provider"] for call in probe.call_args_list], [
                "agy_sub", "claude_sub", "codex_sub", "opencode_cli", "dsh_opencode", "dsh_deepseek", "gemini_sub", "gemini_http",
            ])

            clock.return_value = 159.999
            self.assertEqual(self._request(Request(second + "/api/presets"))[0], 200)
            self.assertEqual(probe.call_count, 8)

            clock.return_value = 160.0
            self.assertEqual(self._request(Request(second + "/api/config/roles"))[0], 200)
            deadline = time.monotonic() + 10
            while probe.call_count < 16 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(probe.call_count, 16)

    def test_flagship_preset_details(self) -> None:
        status, _, body = self.get("/api/presets/flagship_4tier")
        self.assertEqual(status, 200)
        self.assertEqual(body["preset"]["id"], "flagship_4tier")
        self.assertEqual(body["graph"]["id"], "flagship_4tier")
        validation = body["validation"]
        self.assertEqual(set(validation), {"valid", "errors", "warnings", "entry_nodes", "has_cycles"})
        self.assertIs(validation["valid"], True)
        self.assertIs(validation["has_cycles"], True)

    def test_unknown_preset_returns_json_not_found(self) -> None:
        status, headers, body = self.get("/api/presets/unknown_preset")
        self.assertEqual(status, 404)
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertIn("unknown_preset", body["error"])

    def test_validate_accepts_object_and_json_string(self) -> None:
        graph = _graph_payload()
        for payload in ({"graph": graph}, {"graph_json": json.dumps(graph)}):
            with self.subTest(payload=payload):
                status, _, body = self.send_json("/api/graph/validate", payload)
                self.assertEqual(status, 200)
                self.assertEqual(
                    body,
                    {"valid": True, "errors": [], "warnings": [], "entry_nodes": ["worker"], "has_cycles": False},
                )

    def test_validate_reports_unbounded_cycle(self) -> None:
        status, _, body = self.send_json("/api/graph/validate", {"graph": _unbounded_cycle()})
        self.assertEqual(status, 200)
        self.assertIs(body["valid"], False)
        self.assertIs(body["has_cycles"], True)
        self.assertTrue(any("Unbounded cycle" in error for error in body["errors"]), body)

    def test_validate_reports_malformed_input_as_a_result(self) -> None:
        for payload in (b"{", b"[]", b"\xff", b'{"graph_json":"{"}', b'{"graph_json":null}', b'{"graph":{}}'):
            with self.subTest(payload=payload):
                status, _, body = self._send_raw_json("/api/graph/validate", payload)
                self.assertEqual(status, 200)
                self.assertIs(body["valid"], False)
                self.assertEqual(len(body["errors"]), 1)
                self.assertTrue(body["errors"][0])
                self.assertEqual(body["warnings"], [])
                self.assertEqual(body["entry_nodes"], [])
                self.assertIs(body["has_cycles"], False)

    def test_json_body_limit_is_enforced_before_graph_validation(self) -> None:
        with patch("vibebaton.web_server._MAX_JSON_BODY_BYTES", 32, create=True):
            at_limit = b"{}" + b" " * 30
            self.assertEqual(self._send_raw_json("/api/graph/validate", at_limit)[0], 200)
            status, _, response = self._send_raw_json("/api/graph/validate", at_limit + b" ")
            self.assertEqual(status, 413)
            self.assertIn("error", response)
        with patch("vibebaton.web_server._BODY_READ_TIMEOUT_SEC", 0):
            status, _, response = self._send_raw_json("/api/graph/validate", b"{}")
            self.assertEqual(status, 408)
            self.assertIn("error", response)

    def test_validate_rejects_non_finite_json_numbers(self) -> None:
        for token in NON_FINITE_JSON_NUMBERS:
            graph_json = _cycle_json_with_loop_limit(token)
            payloads = {
                "graph": f'{{"graph": {graph_json}}}',
                "graph_json": json.dumps({"graph_json": graph_json}),
            }
            for field, payload in payloads.items():
                with self.subTest(field=field, token=token):
                    status, _, body = self._send_raw_json("/api/graph/validate", payload.encode("utf-8"))
                    self.assertEqual(status, 200)
                    self.assertIs(body["valid"], False)
                    self.assertEqual(len(body["errors"]), 1)
                    self.assertIn("JSON numbers must be finite", body["errors"][0])
                    self.assertEqual(body["entry_nodes"], [])
                    self.assertIs(body["has_cycles"], False)

    def test_graph_endpoints_accept_finite_loop_limit(self) -> None:
        graph = _unbounded_cycle()
        graph["nodes"][0]["config"] = {"max_loops": 2.0}
        graph["nodes"].append({"id": "final", "type": "human_gate_node", "label": "Final"})
        graph["edges"].append({"id": "pass", "source": "gate", "sourceHandle": "pass", "target": "final"})
        for field, value in {"graph": graph, "graph_json": json.dumps(graph)}.items():
            with self.subTest(field=field):
                status, _, body = self.send_json("/api/graph/validate", {field: value})
                self.assertEqual(status, 200)
                self.assertIs(body["valid"], True, body)
                self.assertIs(body["has_cycles"], True)

        status, _, body = self.send_json("/api/graph/simulate", {"graph": graph, "scenario": "gate_retry"})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["visited_nodes"], ["worker", "gate", "worker", "gate", "final"])

    def test_simulate_starter_in_each_scenario(self) -> None:
        paths = {
            "happy_path": ["plan", "worker", "gate", "final"],
            "gate_retry": ["plan", "worker", "gate", "worker", "gate", "final"],
            "escalate": ["plan", "worker", "gate", "final"],
        }
        for scenario, visited_nodes in paths.items():
            with self.subTest(scenario=scenario):
                status, _, body = self.send_json(
                    "/api/graph/simulate", {"preset_id": "starter_2tier", "scenario": scenario}
                )
                self.assertEqual(status, 200)
                self.assertEqual(set(body), {"status", "visited_nodes", "trace"})
                self.assertEqual(body["status"], "completed")
                self.assertEqual(body["visited_nodes"], visited_nodes)
                self.assertEqual(body["trace"][-1]["kind"], "graph_completed")

    def test_simulate_accepts_graph_object(self) -> None:
        status, _, body = self.send_json(
            "/api/graph/simulate", {"graph": _graph_payload(), "scenario": "happy_path"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["visited_nodes"], ["worker", "gate"])

    def test_simulate_rejects_unknown_scenario(self) -> None:
        status, _, body = self.send_json(
            "/api/graph/simulate", {"preset_id": "starter_2tier", "scenario": "unknown"}
        )
        self.assertEqual(status, 400)
        self.assertIn("scenario", body["error"])

    def test_simulate_rejects_invalid_graph(self) -> None:
        status, _, body = self.send_json(
            "/api/graph/simulate", {"graph": _unbounded_cycle(), "scenario": "happy_path"}
        )
        self.assertEqual(status, 400)
        self.assertIn("Unbounded cycle", body["error"])

    def test_simulate_rejects_non_finite_json_numbers(self) -> None:
        for token in NON_FINITE_JSON_NUMBERS:
            with self.subTest(token=token):
                graph_json = _cycle_json_with_loop_limit(token)
                payload = f'{{"graph": {graph_json}, "scenario": "happy_path"}}'.encode("utf-8")
                status, _, body = self._send_raw_json("/api/graph/simulate", payload)
                self.assertEqual(status, 400)
                self.assertIn("JSON numbers must be finite", body["error"])

    def test_simulate_rejects_file_path_as_preset_id(self) -> None:
        private_graph = self.repo / "private.baton.json"
        private_graph.write_text(json.dumps(_graph_payload()), encoding="utf-8")
        status, _, body = self.send_json(
            "/api/graph/simulate", {"preset_id": str(private_graph), "scenario": "happy_path"}
        )
        self.assertEqual(status, 400)
        self.assertIn("Unknown preset ID", body["error"])

    def test_options_preflight(self) -> None:
        status, headers, body = self._request(
            Request(
                self.base + "/api/graph/simulate",
                headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"},
                method="OPTIONS",
            )
        )
        self.assertEqual(status, 204)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        self.assertEqual(headers["Access-Control-Allow-Methods"], "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.assertEqual(headers["Access-Control-Allow-Headers"], "Content-Type")
        self.assertEqual(body, b"")


class TestOriginPolicy(WebServerTestCase):
    """Only the Studio's own origin and VIBEBATON_DEV_ORIGINS may call the API from a browser."""

    OTHER_LOOPBACK_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000", "http://[::1]:3000")

    def _call(self, method: str, path: str, headers: dict[str, str]) -> tuple[int, HTTPMessage, Any]:
        data = json.dumps({"graph": _graph_payload()}).encode("utf-8") if method == "POST" else None
        if data is not None:
            headers = {"Content-Type": "application/json", **headers}
        return self._request(Request(self.base + path, data=data, headers=headers, method=method))

    def test_same_origin_is_allowed_and_echoed(self) -> None:
        for method, path in (("GET", "/api/health"), ("POST", "/api/graph/validate"), ("OPTIONS", "/api/graph/validate")):
            with self.subTest(method=method):
                status, headers, body = self._call(method, path, {"Origin": self.base, "Sec-Fetch-Site": "same-origin"})
                self.assertIn(status, (200, 204), body)
                self.assertEqual(headers["Access-Control-Allow-Origin"], self.base)

    def test_other_loopback_port_is_not_echoed_and_cannot_post(self) -> None:
        for origin in self.OTHER_LOOPBACK_ORIGINS:
            with self.subTest(origin=origin):
                status, headers, _ = self._call("GET", "/api/health", {"Origin": origin})
                self.assertEqual(status, 200)
                self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
                for method in ("POST", "OPTIONS"):
                    status, headers, body = self._call(method, "/api/graph/validate", {"Origin": origin})
                    self.assertEqual(status, 403, body)
                    self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_listed_dev_origins_are_allowed_and_nothing_else(self) -> None:
        os.environ["VIBEBATON_DEV_ORIGINS"] = " http://localhost:3000/ ,, http://localhost:5173"
        for origin in ("http://localhost:3000", self.DEV_ORIGIN):
            with self.subTest(origin=origin):
                status, headers, body = self._call("POST", "/api/graph/validate", {"Origin": origin})
                self.assertEqual(status, 200, body)
                self.assertEqual(headers["Access-Control-Allow-Origin"], origin)
        os.environ.pop("VIBEBATON_DEV_ORIGINS")
        status, headers, body = self._call("POST", "/api/graph/validate", {"Origin": self.DEV_ORIGIN})
        self.assertEqual(status, 403, body)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_requests_without_origin_are_unchanged(self) -> None:
        os.environ.pop("VIBEBATON_DEV_ORIGINS")
        status, headers, _ = self._call("GET", "/api/health", {})
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        status, _, body = self._call("POST", "/api/graph/validate", {})
        self.assertEqual(status, 200, body)

    def test_cross_site_api_get_is_refused_unless_origin_is_allowed(self) -> None:
        for headers in ({}, {"Origin": "https://evil.example"}, {"Origin": "http://localhost:3000"}):
            with self.subTest(headers=headers):
                status, _, body = self._call("GET", "/api/health", {"Sec-Fetch-Site": "cross-site", **headers})
                self.assertEqual(status, 403, body)
                self.assertIn("Cross-origin", body["error"])
        status, _, body = self._call("GET", "/api/health", {"Sec-Fetch-Site": "cross-site", "Origin": self.DEV_ORIGIN})
        self.assertEqual(status, 200, body)
        status, _, _ = self._call("GET", "/", {"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 200)

    def test_same_origin_get_is_fine(self) -> None:
        for fetch_site in ("same-origin", "none"):
            with self.subTest(fetch_site=fetch_site):
                status, _, body = self._call("GET", "/api/health", {"Sec-Fetch-Site": fetch_site})
                self.assertEqual(status, 200, body)

    def test_assistant_routes_use_existing_request_guards(self) -> None:
        for method, path in (
            ("GET", "/api/assistant/config"), ("PUT", "/api/assistant/config"),
            ("POST", "/api/assistant/probe"), ("GET", "/api/assistant/models"),
        ):
            with self.subTest(method=method, path=path):
                status, _, body = self._call(method, path, {"Host": "rebound.example"})
                self.assertEqual(status, 403, body)
                self.assertIn("loopback", body["error"])
                status, headers, body = self._call(method, path, {
                    "Origin": "https://other.example", "Sec-Fetch-Site": "cross-site",
                })
                self.assertEqual(status, 403, body)
                self.assertIn("Cross-origin", body["error"])
                self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_assistant_write_routes_use_existing_json_body_cap(self) -> None:
        with patch("vibebaton.web_server._MAX_JSON_BODY_BYTES", 8):
            for method, path in (("PUT", "/api/assistant/config"), ("POST", "/api/assistant/probe")):
                with self.subTest(method=method, path=path):
                    status, _, body = self.send_json(path, {"mode": "api"}, method)
                    self.assertEqual(status, 413, body)
        self.assertFalse(self.credentials_path.exists())
        self.assertFalse(self.assistant_config_path.exists())


class TestRequestLogging(WebServerTestCase):
    """Only failed requests reach stderr unless VIBEBATON_ACCESS_LOG=1; a 500 leaves its traceback."""

    def _stderr_of(self, path: str) -> tuple[int, str]:
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            status, _, _ = self.get(path)
        return status, stderr.getvalue()

    def test_successful_requests_are_silent_and_errors_are_logged(self) -> None:
        status, output = self._stderr_of("/api/health")
        self.assertEqual((status, output), (200, ""))
        status, output = self._stderr_of("/api/no-such-route")
        self.assertEqual(status, 404)
        self.assertIn('"GET /api/no-such-route HTTP/1.1" 404', output)

    def test_access_log_env_restores_every_line(self) -> None:
        os.environ["VIBEBATON_ACCESS_LOG"] = "1"
        status, output = self._stderr_of("/api/health")
        self.assertEqual(status, 200)
        self.assertIn('"GET /api/health HTTP/1.1" 200', output)

    def test_internal_error_prints_traceback(self) -> None:
        with patch.object(_CanvasRequestHandler, "_get_health", side_effect=RuntimeError("boom-for-traceback")):
            status, output = self._stderr_of("/api/health")
        self.assertEqual(status, 500)
        self.assertIn("Traceback (most recent call last)", output)
        self.assertIn("RuntimeError: boom-for-traceback", output)
        self.assertIn('"GET /api/health HTTP/1.1" 500', output)


class TestStaticHosting(WebServerTestCase):
    def _create_server(self) -> ThreadingHTTPServer:
        self.static_dir = self.repo / "dist"
        return create_server(self.repo, port=0, static_dir=self.static_dir, daemon_spawner=self.fake_spawner)

    def test_root_shows_build_notice_when_dist_is_missing(self) -> None:
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/html")
        self.assertIn("cd web && npm.cmd run build", unescape(body))

    def test_missing_dist_returns_204_for_favicon_ico(self) -> None:
        with urlopen(self.base + "/favicon.ico", timeout=5) as response:
            self.assertEqual(response.status, 204)
            self.assertEqual(response.read(), b"")

    def test_serves_favicon_svg_and_ico_with_expected_mime_types(self) -> None:
        self.static_dir.mkdir()
        (self.static_dir / "index.html").write_text("<h1>Canvas</h1>", encoding="utf-8")
        (self.static_dir / "favicon.svg").write_text("<svg/>", encoding="utf-8")
        ico_bytes = struct.pack("<HHH", 0, 1, 0)
        (self.static_dir / "favicon.ico").write_bytes(ico_bytes)

        with urlopen(self.base + "/favicon.svg", timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/svg+xml")
            self.assertEqual(response.read(), b"<svg/>")

        with urlopen(self.base + "/favicon.ico", timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/x-icon")
            self.assertEqual(response.read(), ico_bytes)

    def test_serves_index_and_static_asset_with_mime_types(self) -> None:
        self.static_dir.mkdir()
        (self.static_dir / "index.html").write_text("<h1>Canvas</h1>", encoding="utf-8")
        (self.static_dir / "app.js").write_text("export const canvas = true;", encoding="utf-8")

        status, headers, body = self.get("/")
        self.assertEqual((status, headers.get_content_type(), body), (200, "text/html", "<h1>Canvas</h1>"))
        status, headers, body = self.get("/app.js?v=1")
        self.assertEqual(
            (status, headers.get_content_type(), body), (200, "text/javascript", "export const canvas = true;")
        )

    def test_unknown_api_route_does_not_serve_static_file(self) -> None:
        api_dir = self.static_dir / "api"
        api_dir.mkdir(parents=True)
        (api_dir / "unknown").write_text("static content", encoding="utf-8")
        status, headers, body = self.get("/api/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertIn("error", body)

    def test_rejects_static_traversal(self) -> None:
        self.static_dir.mkdir()
        (self.repo / "pyproject.toml").write_text("outside the static directory", encoding="utf-8")
        for path in ("/../pyproject.toml", "/%2e%2e/pyproject.toml", "/%5c..%5cpyproject.toml"):
            with self.subTest(path=path):
                status, _, body = self.get(path)
                self.assertIn(status, (403, 404))
                self.assertIn("error", body)

    def test_only_hashed_build_assets_are_cached_immutably(self) -> None:
        (self.static_dir / "assets").mkdir(parents=True)
        (self.static_dir / "index.html").write_text("<h1>Canvas</h1>", encoding="utf-8")
        (self.static_dir / "app.js").write_text("export {};", encoding="utf-8")
        (self.static_dir / "assets" / "index-3f9a2c1b.js").write_text("export {};", encoding="utf-8")

        status, headers, _ = self.get("/assets/index-3f9a2c1b.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "public, max-age=31536000, immutable")
        for path in ("/", "/index.html"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[1]["Cache-Control"], "no-cache")
        status, headers, _ = self.get("/app.js")
        self.assertEqual(status, 200)
        self.assertIsNone(headers["Cache-Control"])


class TestUiCommand(unittest.TestCase):
    def test_parser_accepts_ui_no_open(self) -> None:
        args = cli.build_parser().parse_args(["ui", "--no-open"])
        self.assertEqual(args.command, "ui")
        self.assertEqual((args.repo, args.host, args.port), (".", "127.0.0.1", 7860))
        self.assertIs(args.no_open, True)
        self.assertIs(args.func, cli.cmd_ui)

    def test_ui_prints_bound_url_and_closes_on_interrupt(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            for options in ([], ["--no-open"]):
                stdout = io.StringIO()
                with (
                    self.subTest(options=options),
                    redirect_stdout(stdout),
                    patch.dict(os.environ, {"HOME": repo, "USERPROFILE": repo}),
                    patch.object(VibeBatonWebServer, "serve_forever", autospec=True, side_effect=KeyboardInterrupt) as serve,
                    patch.object(cli.webbrowser, "open") as open_browser,
                ):
                    self.assertEqual(cli.main(["ui", "--repo", repo, "--port", "0", *options]), 0)
                    ui = serve.call_args.args[0]
                    port = ui.server.server_address[1]
                    self.assertGreater(port, 0)
                    self.assertEqual(stdout.getvalue(), f"Listening on http://127.0.0.1:{port}\n")
                    self.assertEqual(ui.server.socket.fileno(), -1)
                    if options:
                        open_browser.assert_not_called()
                    else:
                        open_browser.assert_called_once_with(ui.url)


class TestRoleConfigApi(WebServerTestCase):
    def test_health_and_config_mask_credentials_in_cli_templates(self) -> None:
        provider = self.server.loader.current.providers["codex_sub"]
        command = ["tool", "--api-key", "opaque-fixture", "--token=inline-fixture", "--model", "{model}",
                   "-H", "Authorization: Basic fixture-value"]
        provider.command = list(command)
        for path in ("/api/health", "/api/config/roles"):
            body = self.get(path)[2]
            shown = body["providers"]["codex_sub"]["command"]
            self.assertIn("{model}", shown)
            for secret in ("opaque-fixture", "inline-fixture", "fixture-value"):
                self.assertNotIn(secret, json.dumps(shown))
        self.assertEqual(provider.command, command)

    def test_reads_providers_and_roles_from_current_config(self) -> None:
        status, headers, body = self.get("/api/config/roles")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        self.assertEqual(
            set(body), {"config_path", "providers", "roles", "role_defaults", "role_providers", "budget_profile",
                        "model_catalog", "limits", "policies", "workspace"},
        )
        # HTTP cannot edit files, and the engine sends no reviews to OpenCode.
        unfit = {role: [*(body["providers"].keys() - names)] for role, names in body["role_providers"].items()}
        self.assertEqual(unfit, dict.fromkeys(body["roles"], []) | dict.fromkeys(("critical_executor", "bulk_worker"), ["gemini_http"])
                         | dict.fromkeys(("milestone_reviewer", "micro_orchestrator"), ["opencode_cli"]))
        self.assertEqual(body["config_path"], str(self.config_path))
        self.assertEqual(set(body["providers"]["codex_sub"]), {"max_concurrency", "command"})
        self.assertEqual(set(body["roles"]["bulk_worker"]), {"provider", "model", "fallback"})
        self.assertEqual(body["budget_profile"], "balanced")
        self.assertIn({
            "provider": "codex_sub",
            "model": "gpt-6.2-sol@max",
            "efforts": ["low", "high", "max"],
            "cost_tier": "standard",
            "ready": True,
            "detail": "CLI available",
        }, body["model_catalog"])
        self.assertIn({
            "provider": "claude_sub",
            "model": "opus@high",
            "efforts": ["low", "high", "max"],
            "cost_tier": "flagship",
            "ready": False,
            "detail": "CLI unavailable",
        }, body["model_catalog"])

    def test_put_persists_the_bulk_worker_model_and_preserves_other_lines(self) -> None:
        header = b"[roles.bulk_worker]"
        before, bulk = self.config_path.read_bytes().split(header, 1)
        example_model_line = next(line for line in bulk.splitlines() if line.startswith(b"model ="))
        previous_model_line = b"model = 'previous#model'  # model comment"
        source = (
            before + header + bulk.replace(example_model_line, previous_model_line, 1)
            + b'\n[roles.bulk_worker_extra]\nprovider = "host_native"\n' + previous_model_line + b"\n"
        )
        self.config_path.write_bytes(source)
        _, _, initial = self.get("/api/config/roles")
        self.assertEqual(initial["roles"]["bulk_worker"]["model"], "previous#model")

        model = "deepseek-v4.1-flash@max"
        status, _, result = self.send_json(
            "/api/config/roles/bulk_worker", {"model": model}, method="PUT"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            result,
            {
                "role_name": "bulk_worker",
                "role": {**initial["roles"]["bulk_worker"], "model": model},
                "config_path": str(self.config_path),
            },
        )
        expected_line = b'model = "deepseek-v4.1-flash@max"  # model comment'
        self.assertEqual(self.config_path.read_bytes(), source.replace(previous_model_line, expected_line, 1))
        _, _, current = self.get("/api/config/roles")
        self.assertEqual(current["roles"], {**initial["roles"], "bulk_worker": result["role"]})

    def test_put_rejects_unknown_role(self) -> None:
        status, _, body = self.send_json(
            "/api/config/roles/missing", {"model": "example"}, method="PUT"
        )
        self.assertEqual(status, 404)
        self.assertIn("error", body)

    def test_put_normalizes_effort_using_the_saved_or_updated_provider(self) -> None:
        path = "/api/config/roles/bulk_worker"
        for payload, provider, model in (
            ({"model": " deepseek-v4.1-flash@medium "}, "opencode_cli", "deepseek-v4.1-flash@low"),
            ({"model": "gpt-6.2-sol@ultra", "provider": "codex_sub"}, "codex_sub", "gpt-6.2-sol@high"),
            ({"model": "codex_sub:gpt-6.2-sol@ultra"}, "codex_sub", "codex_sub:gpt-6.2-sol@high"),
        ):
            with self.subTest(payload=payload):
                status, _, result = self.send_json(path, payload, method="PUT")
                self.assertEqual(status, 200)
                self.assertEqual((result["role"]["provider"], result["role"]["model"]), (provider, model))
                saved = HotReloadConfig(self.config_path).current.roles["bulk_worker"]
                self.assertEqual((saved.provider, saved.model), (provider, model))

    def test_put_keeps_a_custom_model_and_its_unverified_effort(self) -> None:
        path = "/api/config/roles/bulk_worker"
        model = "custom/model@provider-specific"
        status, _, result = self.send_json(path, {"model": f" {model} "}, method="PUT")
        self.assertEqual(status, 200)
        self.assertEqual(result["role"]["model"], model)
        self.assertEqual(HotReloadConfig(self.config_path).current.roles["bulk_worker"].model, model)

    def test_put_rejects_unknown_provider_and_missing_or_empty_model(self) -> None:
        original = self.config_path.read_bytes()
        for payload in (
            {"model": "example", "provider": "missing"},
            {"provider": "host_native"},
            {"model": ""},
            {"model": "  "},
        ):
            with self.subTest(payload=payload):
                status, _, body = self.send_json("/api/config/roles/bulk_worker", payload, method="PUT")
                self.assertEqual(status, 400)
                self.assertIn("error", body)
        self.assertEqual(self.config_path.read_bytes(), original)


class TestExampleConfigApi(WebServerTestCase):
    def _create_server(self) -> ThreadingHTTPServer:
        self.config_path.unlink()
        return super()._create_server()

    def test_put_copies_packaged_config_to_the_repository_and_reloads_it(self) -> None:
        self.assertFalse(self.config_path.exists())
        example = self.example_path.read_bytes()
        _, _, initial = self.get("/api/config/roles")
        self.assertEqual(initial["config_path"], str(self.example_path))

        updates = {"provider": "host_native", "model": 'local-"model"#1 🚀'}
        status, _, result = self.send_json("/api/config/roles/bulk_worker", updates, method="PUT")
        self.assertEqual(status, 200)
        self.assertEqual(result["config_path"], str(self.config_path))
        self.assertEqual(result["role"], {**initial["roles"]["bulk_worker"], **updates})
        self.assertIn(b"# VibeBaton Configuration", self.config_path.read_bytes())
        self.assertEqual(self.example_path.read_bytes(), example)
        _, _, current = self.get("/api/config/roles")
        self.assertEqual(current["config_path"], str(self.config_path))
        self.assertEqual(current["roles"], {**initial["roles"], "bulk_worker": result["role"]})

    def test_budget_put_creates_a_local_override_from_the_active_toml(self) -> None:
        self.assertFalse(self.config_path.exists())
        example = self.example_path.read_bytes()
        _, _, initial = self.get("/api/config/roles")

        status, _, result = self.send_json("/api/config/budget", {"budget_profile": "eco"}, method="PUT")

        self.assertEqual(status, 200)
        self.assertEqual(result, {"budget_profile": "eco", "model_catalog": initial["model_catalog"]})
        self.assertEqual(self.example_path.read_bytes(), example)
        newline = b"\r\n" if b"\r\n" in example else b"\n"
        self.assertEqual(self.config_path.read_bytes(), example.replace(
            b"[policies]" + newline, b"[policies]" + newline + b'budget_profile = "eco"' + newline, 1,
        ))
        current = self.get("/api/config/roles")[2]
        self.assertEqual(current, {**initial, "config_path": str(self.config_path), "budget_profile": "eco"})


class TestBudgetConfigApi(WebServerTestCase):
    def test_budget_put_replaces_only_the_profile_value_and_reloads(self) -> None:
        old_line = b"\t'budget_profile'\t= 'eco' \t# budget comment"
        source = self.config_path.read_bytes().replace(b"\r\n", b"\n").replace(b"[policies]", (
            b'[ "policies" ] # policy comment\n' + old_line
        ), 1)
        source += b"\n[policies.other]\n" + old_line + b"\n"
        source = source.replace(b"\n", b"\r\n")
        self.config_path.write_bytes(source)

        status, headers, result = self.send_json(
            "/api/config/budget", {"budget_profile": "max_quality"}, method="PUT"
        )

        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        self.assertEqual(set(result), {"budget_profile", "model_catalog"})
        self.assertEqual(result["budget_profile"], "max_quality")
        self.assertEqual(self.config_path.read_bytes(), source.replace(
            old_line, b'\t\'budget_profile\'\t= "max_quality" \t# budget comment', 1,
        ))
        self.assertEqual(HotReloadConfig(self.config_path).current.policies.budget_profile, "max_quality")
        current = self.get("/api/config/roles")[2]
        self.assertEqual(current["budget_profile"], "max_quality")
        self.assertEqual(current["model_catalog"], result["model_catalog"])

    def test_budget_put_appends_a_missing_policy_table(self) -> None:
        source = b'# existing config\r\n[daemon]\r\npoll_interval_sec = 0.5 # keep this'
        self.config_path.write_bytes(source)

        status, _, result = self.send_json(
            "/api/config/budget", {"budget_profile": "balanced"}, method="PUT"
        )

        self.assertEqual(status, 200)
        self.assertEqual(result, {"budget_profile": "balanced", "model_catalog": []})
        self.assertEqual(self.config_path.read_bytes(), source + (
            b'\r\n\r\n[policies]\r\nbudget_profile = "balanced"\r\n'
        ))

    def test_budget_put_rejects_missing_or_invalid_values_without_writing(self) -> None:
        original = self.config_path.read_bytes()
        for payload in ({}, {"budget_profile": None}, {"budget_profile": True}, {"budget_profile": "fast"}):
            with self.subTest(payload=payload):
                status, _, body = self.send_json("/api/config/budget", payload, method="PUT")
                self.assertEqual(status, 400)
                self.assertIn("budget_profile", body["error"])
        self.assertEqual(self.config_path.read_bytes(), original)
        self.provider_probe.assert_not_called()


class TestDoctorApi(WebServerTestCase):
    def test_doctor_passes_the_selected_provider_role_and_model_to_a_fresh_probe(self) -> None:
        self.get("/api/config/roles")
        self.provider_probe.reset_mock()
        request = {"provider": "codex_sub", "role": "bulk_worker", "model": "gpt-6.2-sol@max"}

        status, _, result = self.send_json("/api/doctor/role", request)

        self.assertEqual(status, 200)
        self.assertEqual(result, {
            "ok": True,
            "provider": "codex_sub",
            "detail": "CLI available",
            "latency_ms": 0.25,
            "install_hint": "",
        })
        self.provider_probe.assert_called_once()
        self.assertEqual(self.provider_probe.call_args.kwargs, {**request, "credentials_path": self.credentials_path})

    def test_doctor_accepts_a_role_or_a_provider_and_reports_probe_failure(self) -> None:
        for request in ({"role": "tactical_planner"}, {"provider": "claude_sub"}):
            with self.subTest(request=request):
                status, _, result = self.send_json("/api/doctor/role", request)
                self.assertEqual(status, 200)
                self.assertEqual(result, {
                    "ok": False,
                    "provider": "claude_sub",
                    "detail": "CLI unavailable",
                    "latency_ms": 0.25,
                    "install_hint": "Check PATH",
                })

    def test_doctor_rejects_missing_selectors_and_non_string_fields(self) -> None:
        for payload, field in (
            ({}, "provider or role"),
            ({"model": "codex_sub:gpt-6.2-sol"}, "provider or role"),
            ({"provider": " ", "role": ""}, "provider or role"),
            ({"provider": 1}, "provider"),
            ({"role": []}, "role"),
            ({"role": "bulk_worker", "model": False}, "model"),
        ):
            with self.subTest(payload=payload):
                status, _, body = self.send_json("/api/doctor/role", payload)
                self.assertEqual(status, 400)
                self.assertIn(field, body["error"])
        self.provider_probe.assert_not_called()


class TestCredentialsApi(WebServerTestCase):
    def test_credentials_get_reports_an_empty_store(self) -> None:
        status, headers, result = self.get("/api/credentials")

        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        self.assertEqual(result, [
            {"provider_key": key, "configured": False, "source": "none", "masked": ""}
            for key in credentials.SUPPORTED_KEYS
        ])
        self.assertFalse(self.credentials_path.exists())

    def test_credentials_post_masks_both_sources_and_keeps_secrets_in_the_local_store(self) -> None:
        raw = "sk-file-credential-1234"
        env = "sk-environment-5678"
        os.environ["OPENAI_API_KEY"] = env
        config = self.config_path.read_bytes()
        workflow_path = self.repo / "example.baton.json"
        workflow_path.write_text(json.dumps(_graph_payload()), encoding="utf-8")
        workflow = workflow_path.read_bytes()

        status, _, saved = self.send_json("/api/credentials", {"updates": {
            "OPENAI_API_KEY": raw, "OPENCODE_API_KEY": raw,
        }})

        self.assertEqual(status, 200)
        self.assertIn({
            "provider_key": "OPENAI_API_KEY", "configured": True, "source": "env", "masked": "sk-e••••5678",
        }, saved)
        self.assertIn({
            "provider_key": "OPENCODE_API_KEY", "configured": True, "source": "local_file", "masked": "sk-f••••1234",
        }, saved)
        self.assertEqual(self.get("/api/credentials")[2], saved)
        self.assertNotIn(raw, json.dumps(saved))
        self.assertNotIn(env, json.dumps(saved))
        self.assertEqual(json.loads(self.credentials_path.read_text(encoding="utf-8")), {
            "OPENAI_API_KEY": raw, "OPENCODE_API_KEY": raw,
        })

        status, _, cleared = self.send_json("/api/credentials", {"OPENCODE_API_KEY": ""})
        self.assertEqual(status, 200)
        self.assertIn({
            "provider_key": "OPENCODE_API_KEY", "configured": False, "source": "none", "masked": "",
        }, cleared)
        self.assertEqual(self.get("/api/credentials")[2], cleared)
        self.assertEqual(self.config_path.read_bytes(), config)
        self.assertEqual(workflow_path.read_bytes(), workflow)

    def test_credentials_post_rejects_invalid_updates_without_writing_or_echoing(self) -> None:
        raw = "test-secret-value"
        for payload in (
            {"updates": {"OPENAI_API_KEY": raw, "UNKNOWN_KEY": raw}},
            {"updates": []},
            {"OPENAI_API_KEY": 123},
            {"OPENAI_API_KEY": raw + "\0"},
        ):
            with self.subTest(payload=payload):
                status, _, body = self.send_json("/api/credentials", payload)
                self.assertEqual(status, 400)
                self.assertEqual(set(body), {"error"})
                self.assertNotIn(raw, body["error"])
        self.assertFalse(self.credentials_path.exists())

    def test_credentials_post_refreshes_the_cached_provider_checks(self) -> None:
        self.get("/api/config/roles")
        self.provider_probe.reset_mock()

        self.assertEqual(self.send_json("/api/credentials", {"OPENAI_API_KEY": "test-credential"})[0], 200)
        self.assertEqual(self.get("/api/config/roles")[0], 200)
        self.assertEqual(self.provider_probe.call_count, 8)  # one per example provider

    def test_credentials_post_cannot_write_into_the_served_repository(self) -> None:
        original = self.config_path.read_bytes()
        self.base = self.start_server(create_server(self.repo, port=0, credentials_path=self.config_path))

        status, _, body = self.send_json("/api/credentials", {"OPENAI_API_KEY": "test-credential"})

        self.assertEqual(status, 400)
        self.assertIn("outside the repository", body["error"])
        self.assertEqual(self.config_path.read_bytes(), original)

    def test_attention_dismissed_persists_deduplicates_and_validates(self) -> None:
        status, _, body = self._request(Request(self.base + "/api/attention/dismissed"))
        self.assertEqual(status, 200)
        self.assertEqual(body, {"fingerprints": []})

        bad_status, _, _ = self.send_json("/api/attention/dismiss", {"fingerprint": "   "})
        self.assertEqual(bad_status, 400)

        fp = "run-123|ready_for_final_gate|||99.5"
        for _ in range(2):
            post_status, _, post_body = self.send_json("/api/attention/dismiss", {"fingerprint": fp})
            self.assertEqual(post_status, 200)
            self.assertEqual(post_body, {"fingerprints": [fp]})

        get_status, _, get_body = self._request(Request(self.base + "/api/attention/dismissed"))
        self.assertEqual(get_status, 200)
        self.assertEqual(get_body, {"fingerprints": [fp]})

    def test_saving_a_lineup_preserves_a_damaged_store(self) -> None:
        path = self.credentials_path.parent / "lineup_profiles.json"
        original = b'{"profiles":['
        path.write_bytes(original)
        status, _, body = self.send_json("/api/lineup-profiles", {"name": "Draft", "roles": {"l0": "agy_sub"}})
        self.assertEqual(status, 500)
        self.assertEqual(body["code"], "LINEUP_STORE_INVALID")
        self.assertEqual(path.read_bytes(), original)

    def test_renaming_an_explicit_lineup_never_replaces_a_different_profile(self) -> None:
        route = "/api/lineup-profiles"
        roles = {"l0": "agy_sub"}
        first = self.send_json(route, {"name": "Alpha", "roles": roles})[2]["profile"]
        second = self.send_json(route, {"name": "Beta", "roles": roles})[2]["profile"]
        response = self.send_json(route, {"id": first["id"], "name": "Beta", "roles": {"l0": "changed"}})
        self.assertEqual(response[0], 409)
        for invalid in (False, 1, {}, "  "):
            self.assertEqual(self.send_json(route, dict(id=invalid, name="Beta", roles={"l0": "changed"}))[0], 400)
        profiles = self.get(route)[2]["profiles"]
        self.assertEqual([(p["id"], p["name"], p["roles"]) for p in profiles],
                         [(second["id"], "Beta", roles), (first["id"], "Alpha", roles)])

    def test_a_create_only_lineup_never_replaces_one_of_the_same_name(self) -> None:
        route = "/api/lineup-profiles"
        kept = self.send_json(route, {"name": "Alpha", "roles": {"l0": "agy_sub"}})[2]["profile"]
        status, _, refused = self.send_json(route, {"name": "alpha", "roles": {"l0": "codex_sub"}, "create_only": True})
        self.assertEqual((status, refused["code"]), (409, "LINEUP_NAME_TAKEN"))
        conflicting = dict(id=kept["id"], name="Beta", roles={"l0": "codex_sub"}, create_only=True)
        self.assertEqual(self.send_json(route, conflicting)[0], 400)
        self.assertEqual([p["roles"] for p in self.get(route)[2]["profiles"]], [kept["roles"]])
        self.assertEqual(self.send_json(route, {"name": "Beta", "roles": {"l0": "codex_sub"}, "create_only": True})[0], 200)

    def test_last_used_tracks_renames_and_rejects_a_stale_reference_after_eviction(self) -> None:
        route = "/api/lineup-profiles"
        roles = {"planner": "codex_sub"}
        pid = self.send_json(route, dict(name="Old", roles=roles))[2]["profile"]["id"]
        self.send_json(route, dict(id=pid, name="New", roles=roles))
        stale = dict(roles=roles, profile_id=pid, profile_name="Old", panel_auto_team=False)
        self.assertEqual(self.send_json(route + "/last-used", stale)[2]["last_used"]["profile_name"], "New")
        with patch("vibebaton.web_server._MAX_LINEUP_PROFILES", 1):
            last = self.send_json(route, dict(name="Other", roles=roles))[2]["last_used"]
        self.assertEqual((last["profile_id"], last["profile_name"], last["roles"], last["panel_auto_team"]),
                         (None, None, roles, False))
        code, _, result = self.send_json(route + "/last-used", stale)
        self.assertEqual((code, result["code"]), (409, "LINEUP_PROFILE_STALE"))
        self.assertEqual(self.get(route)[2]["last_used"], last)

    def test_editing_auto_team_on_an_old_page_cannot_replace_the_current_lineup(self) -> None:
        route = "/api/lineup-profiles/last-used"
        old = self.send_json(route, dict(roles={"planner": "codex_sub"}))[2]["last_used"]
        current = self.send_json(route, dict(roles={"planner": "agy_sub"}))[2]["last_used"]
        status, _, error = self.send_json(route, {**old, "panel_auto_team": False})
        self.assertEqual((status, error.get("code")), (409, "LINEUP_PROFILE_STALE"))
        self.assertEqual(self.get("/api/lineup-profiles")[2]["last_used"], current)
        updated = self.send_json(route, {**current, "panel_auto_team": False})[2]["last_used"]
        self.assertEqual((updated["roles"], updated["panel_auto_team"]), (current["roles"], False))

    def test_profile_updates_and_deletes_require_the_displayed_version_when_supplied(self) -> None:
        route = "/api/lineup-profiles"
        with patch("vibebaton.web_server.time.time", return_value=1000.0):
            old = self.send_json(route, dict(name="Alpha", roles={"l0": "codex_sub"}))[2]["profile"]
            new = self.send_json(route, {**old, "roles": {"l0": "agy_sub"}})[2]["profile"]
        url = f"{self.base}{route}/{old['id']}?updated_at="
        def delete(stamp):
            return self._request(Request(url + str(stamp), method="DELETE"))

        for operation in ("save", "delete"):
            with self.subTest(operation=operation):
                status, _, error = self.send_json(route, old) if operation == "save" else delete(old["updated_at"])
                self.assertEqual((status, error.get("code")), (409, "LINEUP_PROFILE_STALE"))
                self.assertEqual(self.get(route)[2]["profiles"], [new])
        self.assertGreater(new["updated_at"], old["updated_at"])
        self.assertEqual(self.send_json(route, {**new, "updated_at": True})[0], 400)
        for bad in ("", "NaN", "0&updated_at=1"):
            self.assertEqual(delete(bad)[0], 400)
        self.assertEqual(delete(new["updated_at"])[2]["profiles"], [])
        self.assertEqual(delete(new["updated_at"])[0], 409)

    def test_lineup_profiles_crud_and_last_used_round_trip(self) -> None:
        status, _, empty = self._request(Request(self.base + "/api/lineup-profiles"))
        self.assertEqual(status, 200)
        self.assertEqual(empty, {"profiles": [], "last_used": None, "corrections": []})  # corrections: additive field

        bad_status, _, _ = self.send_json("/api/lineup-profiles", {"name": "  ", "roles": {"l0": "agy_sub"}})
        self.assertEqual(bad_status, 400)
        bad_roles, _, _ = self.send_json("/api/lineup-profiles", {"name": "My Team", "roles": {}})
        self.assertEqual(bad_roles, 400)

        roles = {"brainstorm_and_final_gate": "agy_sub", "tactical_planner": "claude_sub"}
        overrides = {
            "brainstorm_and_final_gate": "agy_sub:gemini-4-carbon@medium",
            "tactical_planner": "claude_sub:claude-opus-5-5@medium",
        }
        save_status, _, saved = self.send_json("/api/lineup-profiles", {
            "name": "Ultra + Opus",
            "roles": roles,
            "model_overrides": overrides,
        })
        self.assertEqual(save_status, 200)
        profile_id = saved["profile"]["id"]
        self.assertEqual(saved["profile"]["name"], "Ultra + Opus")
        self.assertEqual(len(saved["profiles"]), 1)

        # Updating same name (case-insensitive) overwrites in place instead of duplicating.
        upd_status, _, updated = self.send_json("/api/lineup-profiles", {
            "name": "ultra + opus",
            "roles": {**roles, "bulk_worker": "dsh_opencode"},
            "model_overrides": {**overrides, "bulk_worker": "dsh_opencode:deepseek-v4.1-flash@max"},
        })
        self.assertEqual(upd_status, 200)
        self.assertEqual(len(updated["profiles"]), 1)
        self.assertEqual(updated["profiles"][0]["id"], profile_id)
        self.assertEqual(updated["profiles"][0]["roles"]["bulk_worker"], "dsh_opencode")

        last_status, _, last_body = self.send_json("/api/lineup-profiles/last-used", {
            "roles": roles,
            "model_overrides": overrides,
            "profile_id": profile_id,
            "profile_name": "ultra + opus",
        })
        self.assertEqual(last_status, 200)
        self.assertEqual(last_body["last_used"]["profile_id"], profile_id)
        self.assertEqual(last_body["last_used"]["model_overrides"], overrides)

        del_req = Request(self.base + f"/api/lineup-profiles/{profile_id}", method="DELETE")
        del_status, _, after_del = self._request(del_req)
        self.assertEqual(del_status, 200)
        self.assertEqual(after_del["profiles"], [])
        self.assertIsNone(after_del["last_used"]["profile_id"])
        self.assertEqual(after_del["last_used"]["roles"], roles)

        miss_status, _, _ = self._request(Request(self.base + "/api/lineup-profiles/missing", method="DELETE"))
        self.assertEqual(miss_status, 404)

    def test_model_catalog_get_and_sync(self) -> None:
        status, _, body = self._request(Request(self.base + "/api/models/catalog"))
        self.assertEqual(status, 200)
        self.assertEqual(body["role_tiers"]["brainstorm_and_final_gate"], "L0")
        self.assertGreaterEqual(len(body["models"]), 20)

        bad_sync, _, _ = self.send_json("/api/models/catalog/sync", {"force": "yes"})
        self.assertEqual(bad_sync, 400)

    def test_forced_model_sync_refreshes_subscription_cli_lists(self) -> None:
        self.server.pricing_fetcher = lambda _url, _timeout: {"gpt-7.1": {"litellm_provider": "openai", "mode": "chat"}}
        self.server.cli_model_probe = lambda: {"gemini_sub": {"gemini-2.5-pro": []}}
        status, _, body = self.send_json("/api/models/catalog/sync", {"force": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        gemini_sub = [m["id"] for m in body["catalog"]["models"] if "gemini_sub" in m["providers"]]
        self.assertEqual(gemini_sub, ["gemini-2.5-pro"])

    def test_model_catalog_get_never_starts_a_network_sync(self) -> None:
        # The daily background loop owns syncing; a stale GET only reports staleness.
        with patch("vibebaton.web_server.model_catalog.sync_model_catalog") as sync:
            status, _, body = self._request(Request(self.base + "/api/models/catalog"))
        self.assertEqual(status, 200)
        self.assertTrue(body["cache"]["stale"])
        self.assertIn("last_error", body["cache"])
        sync.assert_not_called()

    def test_studio_server_starts_the_daily_model_sync_loop(self) -> None:
        ui = VibeBatonWebServer(self.repo, port=0, credentials_path=self.credentials_path)
        self.addCleanup(ui.server.server_close)
        with (
            patch("vibebaton.web_server.model_catalog.start_daily_sync") as start,
            patch.object(ui.server, "serve_forever") as serve,
        ):
            ui.serve_forever()
        serve.assert_called_once_with()
        start.assert_called_once()
        kwargs = start.call_args.kwargs
        self.assertEqual(kwargs["cache_path"], self.credentials_path.resolve().parent / "model_catalog_cache.json")
        self.assertIs(kwargs["stop_event"], ui.server.shutdown_event)

    def test_forced_cli_scan_refreshes_catalog_cache(self) -> None:
        self.server.cli_model_probe = lambda: {"codex_sub": {"gpt-6.3-astra": ["low", "medium", "high"]}}
        self.server.cli_declared_probe = lambda: {}
        self.server.cli_speed_probe = lambda: {"codex_sub": {"gpt-6.3-astra": ["fast"]}}
        with patch.dict(os.environ, {"VIBEBATON_DISABLE_MODEL_SYNC": "0"}), \
                patch("vibebaton.cli_registry.refresh_windows_path", return_value=[]):  # no real registry reads
            scan_status, _, _ = self.send_json("/api/cli-registry/scan", {"force": True})
            cat_status, _, cat_body = self._request(Request(self.base + "/api/models/catalog"))
        self.assertEqual(scan_status, 200)
        self.assertEqual(cat_status, 200)
        by_id = {m["id"]: m for m in cat_body["models"]}
        self.assertIn("gpt-6.3-astra", by_id)
        self.assertIn("codex_sub", by_id["gpt-6.3-astra"]["providers"])


class TestRFCApi(WebServerTestCase):
    def test_brainstorm_generates_a_document_that_the_check_endpoint_can_score(self) -> None:
        request = {
            "goal": "Integrate local service configuration and verify its persistence after a reload.",
            "constraints": "Use the standard library and preserve TOML comments.",
            "acceptance_cmd": "python -m unittest discover -s tests -v",
            "non_goals": "Rewrite the canvas frontend.",
        }
        status, _, generated = self.send_json("/api/rfc/brainstorm", request)

        self.assertEqual(status, 200)
        self.assertEqual(set(generated), {"rfc_markdown", "readiness"})
        for value in request.values():
            self.assertIn(value, generated["rfc_markdown"])
        status, _, readiness = self.send_json("/api/rfc/check", {"rfc_markdown": generated["rfc_markdown"]})
        self.assertEqual(status, 200)
        self.assertEqual(readiness, generated["readiness"])
        self.assertEqual(readiness, {
            "score": 100,
            "safe_for_overnight": True,
            "missing_sections": [],
            "warnings": [],
            "detected_commands": ["python -m unittest"],
        })

    def test_rfc_routes_accept_incomplete_drafts_and_goal_only_brainstorms(self) -> None:
        status, _, result = self.send_json("/api/rfc/check", {"rfc_markdown": "# Draft\n\nTODO"})
        self.assertEqual(status, 200)
        self.assertIs(result["safe_for_overnight"], False)
        self.assertEqual(result["missing_sections"], ["goal", "constraints", "acceptance"])

        status, _, result = self.send_json("/api/rfc/brainstorm", {"goal": "Add tests"})
        self.assertEqual(status, 200)
        self.assertIn("Add tests", result["rfc_markdown"])
        self.assertIs(result["readiness"]["safe_for_overnight"], False)

    def test_rfc_routes_reject_missing_or_invalid_fields(self) -> None:
        for route, required in (("check", "rfc_markdown"), ("brainstorm", "goal")):
            for payload in ({}, {required: "  "}, {required: []}):
                with self.subTest(route=route, payload=payload):
                    status, _, body = self.send_json(f"/api/rfc/{route}", payload)
                    self.assertEqual(status, 400)
                    self.assertIn(required, body["error"])
        for field in ("constraints", "acceptance_cmd", "non_goals"):
            with self.subTest(field=field):
                status, _, body = self.send_json("/api/rfc/brainstorm", {"goal": "Add tests", field: []})
                self.assertEqual(status, 400)
                self.assertIn(field, body["error"])


class TestTomlRoleEditor(unittest.TestCase):
    def test_inserts_a_missing_key_after_the_exact_header_and_keeps_crlf(self) -> None:
        source = (
            "[roles.bulk_worker_extra]\r\n"
            "model = 'other'\r\n"
            "[roles.bulk_worker]  # role comment\r\n"
            "model\t= 'old # model'\t# model comment\r\n"
            "[roles.later]\r\n"
            "model = 'later'"
        )
        result = _set_toml_role_keys(
            source, "bulk_worker", {"provider": "host_native", "model": "new"}
        )
        self.assertEqual(
            result,
            "[roles.bulk_worker_extra]\r\n"
            "model = 'other'\r\n"
            "[roles.bulk_worker]  # role comment\r\n"
            'provider = "host_native"\r\n'
            'model\t= "new"\t# model comment\r\n'
            "[roles.later]\r\n"
            "model = 'later'",
        )


class TestRunApi(WebServerTestCase):
    RFC_MARKDOWN = "# Test RFC\n\nA canvas run.\n"

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())

    def _start_run(self, **options: Any) -> str:
        status, _, result = self.send_json(
            "/api/runs/start", {"rfc_markdown": self.RFC_MARKDOWN, **options}
        )
        self.assertEqual(status, 201)
        self.assertEqual(set(result), {"run_id", "status", "daemon_pid", "session_revision"})
        self.assertEqual((result["status"], result["daemon_pid"]), ("STARTED", 4242))
        return result["run_id"]

    def test_latest_has_an_empty_snapshot_before_the_first_run(self) -> None:
        status, _, snapshot = self.get("/api/runs/latest")
        self.assertEqual(status, 200)
        self.assertEqual(
            snapshot,
            {"run": None, "milestones": [], "tasks": [], "events": [], "quotas": [], "telemetry": None,
             "approval_policy": None, "open_decisions": []},
        )

    def test_start_writes_rfc_and_records_mode_overrides_and_daemon_spawn(self) -> None:
        overrides = {"bulk_worker": "codex_sub:some-model"}
        run_id = self._start_run(mode="interactive", model_overrides=overrides)
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])

        status, _, snapshot = self.get(f"/api/runs/{run_id}")
        self.assertEqual(status, 200)
        self.assertEqual(set(snapshot), {
            "run", "milestones", "tasks", "events", "quotas", "telemetry", "approval_policy", "open_decisions",
            "human_interventions", "decision_blocking",
        })
        self.assertIsNotNone(snapshot["telemetry"])
        self.assertIn("elapsed_sec", snapshot["telemetry"])
        run = snapshot["run"]
        self.assertEqual(run["id"], run_id)
        self.assertEqual(run["repo_path"], str(self.repo))
        self.assertEqual(run["mode"], "interactive")
        self.assertIsNone(run["plan_path"])
        self.assertEqual(json.loads(run["model_overrides_json"]), overrides)
        rfc_path = Path(run["rfc_path"])
        self.assertEqual(rfc_path.parent, self.repo / ".baton" / "ui_rfcs")
        self.assertRegex(rfc_path.name, r"^\d{8}-\d{6}-[0-9a-f]{4}\.md$")
        self.assertEqual(rfc_path.read_text(encoding="utf-8"), self.RFC_MARKDOWN)
        self.assertEqual(
            [row["kind"] for row in snapshot["events"]],
            ["run_created", "approval_policy_updated", "guided_launch_selection", "daemon_spawned"],
        )
        self.assertEqual(snapshot["events"][-1]["message"], "Detached daemon started (pid=4242)")
        self.assertEqual(self.get("/api/runs/latest")[2], snapshot)

    def test_run_snapshots_pass_through_billing_and_conflicts(self) -> None:
        run_id = self._start_run()
        store = StateStore(self.repo / ".baton" / "state.sqlite")
        store.log_event(
            run_id,
            "role_completed",
            actor="bulk_worker:flash",
            payload={
                "role": "bulk_worker",
                "provider": "deepseek_http",
                "model": "flash",
                "duration_sec": 2.0,
                "prompt_tokens": 80,
                "completion_tokens": 20,
            },
        )
        store.log_event(run_id, "merge_conflict_detected", task_id="M1-T1")
        expected = compute_run_telemetry(store, run_id)

        for path in (f"/api/runs/{run_id}", "/api/runs/latest"):
            with self.subTest(path=path):
                status, headers, snapshot = self.get(path)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get_content_type(), "application/json")
                telemetry = snapshot["telemetry"]
                self.assertIs(telemetry["billing"]["has_exact_billing"], True)
                self.assertEqual(telemetry["billing"], expected["billing"])
                self.assertEqual(telemetry["conflicts"], expected["conflicts"])

    def test_start_accepts_an_existing_repository_relative_file(self) -> None:
        rfc = self.repo / "draft.md"
        rfc.write_text(self.RFC_MARKDOWN, encoding="utf-8")
        status, _, result = self.send_json("/api/runs/start", {"rfc_path": rfc.name})
        self.assertEqual(status, 201)
        run_id = result["run_id"]
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])
        _, _, snapshot = self.get(f"/api/runs/{run_id}")
        self.assertEqual(snapshot["run"]["rfc_path"], str(rfc))
        self.assertEqual(snapshot["run"]["mode"], "overnight")

    def test_start_rejects_paths_outside_the_repository_without_creating_a_run(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            outside_rfc = Path(outside) / "outside.md"
            outside_rfc.write_text("# Outside the repository", encoding="utf-8")
            for path in ("../../pyproject.toml", str(outside_rfc)):
                with self.subTest(path=path):
                    status, _, body = self.send_json("/api/runs/start", {"rfc_path": path})
                    self.assertEqual(status, 400)
                    self.assertIn("error", body)
        self.assertEqual(self.spawn_calls, [])
        self.assertIsNone(self.get("/api/runs/latest")[2]["run"])

    def test_start_rejects_missing_rfc_and_invalid_metadata(self) -> None:
        for payload in (
            {},
            {"rfc_path": "missing.md"},
            {"rfc_path": ".baton"},
            {"rfc_markdown": self.RFC_MARKDOWN, "mode": "bogus"},
            {"rfc_markdown": self.RFC_MARKDOWN, "model_overrides": {"bulk_worker": 1}},
        ):
            with self.subTest(payload=payload):
                status, _, body = self.send_json("/api/runs/start", payload)
                self.assertEqual(status, 400)
                self.assertIn("error", body)
        self.assertFalse((self.repo / ".baton" / "ui_rfcs").exists())
        self.assertEqual(self.spawn_calls, [])

    def test_start_records_a_spawn_failure_on_the_run(self) -> None:
        with patch.object(self.server, "daemon_spawner", side_effect=OSError("cannot launch")):
            status, _, response = self.send_json("/api/runs/start", {"rfc_markdown": self.RFC_MARKDOWN})
        self.assertEqual(status, 500)
        _, _, snapshot = self.get(f"/api/runs/{response['run_id']}")
        self.assertEqual(snapshot["run"]["status"], "FAILED")
        self.assertEqual(snapshot["events"][-1]["kind"], "daemon_spawn_failed")

    def test_report_returns_battle_report_markdown(self) -> None:
        run_id = self._start_run()
        status, _, report = self.get(f"/api/runs/{run_id}/report")
        self.assertEqual(status, 200)
        self.assertEqual(set(report), {"run_id", "battle_report_markdown"})
        self.assertEqual(report["run_id"], run_id)
        self.assertTrue(report["battle_report_markdown"].startswith("# VibeBaton Run Report"))

        status_zh, _, report_zh = self.get(f"/api/runs/{run_id}/report?lang=zh")
        self.assertEqual(status_zh, 200)
        self.assertIn("# VibeBaton 运行战报", report_zh["battle_report_markdown"])
        self.assertIn("## 效率与防线战绩", report_zh["battle_report_markdown"])

    def test_list_runs_returns_recent_runs_with_counts_and_elapsed(self) -> None:
        first = self._start_run()
        second = self._start_run()
        status, _, payload = self.get("/api/runs")
        self.assertEqual(status, 200)
        ids = [row["id"] for row in payload["runs"]]
        self.assertIn(first, ids)
        self.assertIn(second, ids)
        for row in payload["runs"]:
            self.assertIn("elapsed_sec", row)
            self.assertIn("passed_tasks", row)
            self.assertIn("total_tasks", row)

    def test_control_pauses_and_resumes_and_rejects_other_actions(self) -> None:
        run_id = self._start_run()
        self.spawn_calls.clear()
        run_path = f"/api/runs/{run_id}"
        path = f"{run_path}/control"

        status, _, response = self.send_json(path, {"action": "pause"})
        self.assertEqual(status, 200)
        self.assertEqual(response, {"run_id": run_id, "status": "PAUSED"})
        self.assertEqual(self.spawn_calls, [])
        _, _, snapshot = self.get(run_path)
        self.assertEqual(snapshot["run"]["status"], "PAUSED")
        self.assertEqual(snapshot["events"][-1]["kind"], "run_paused")

        status, _, response = self.send_json(path, {"action": "resume"})
        self.assertEqual(status, 200)
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])
        self.assertEqual(response, {"run_id": run_id, "status": "RUNNING", "daemon_pid": 4242})
        _, _, snapshot = self.get(run_path)
        self.assertEqual(snapshot["run"]["status"], "RUNNING")
        self.assertEqual(
            [event["kind"] for event in snapshot["events"][-2:]],
            ["run_resumed", "daemon_spawned"],
        )

        # A second client can retry before the detached daemon claims the executor lock.
        with patch.object(self.server, "daemon_spawner", side_effect=OSError("duplicate launch")) as duplicate:
            status, _, error = self.send_json(path, {"action": "resume"})
        self.assertEqual((status, error.get("code")), (409, "RUN_BUSY"))
        duplicate.assert_not_called()
        current = self.get(run_path)[2]
        self.assertEqual((current["run"]["status"], current["events"]), ("RUNNING", snapshot["events"]))
        self.assertEqual(self.send_json(path, {"action": "bogus"})[0], 400)
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])

    def test_control_resume_leaves_the_run_paused_when_daemon_launch_fails(self) -> None:
        run_id = self._start_run()
        self.spawn_calls.clear()
        path = f"/api/runs/{run_id}/control"
        self.assertEqual(self.send_json(path, {"action": "pause"})[0], 200)

        with patch.object(self.server, "daemon_spawner", side_effect=OSError("cannot launch")) as spawner:
            status, _, response = self.send_json(path, {"action": "resume"})
        spawner.assert_called_once_with(self.repo, self.config_path, run_id)
        self.assertEqual(status, 500)
        self.assertEqual(response["run_id"], run_id)
        self.assertIn("cannot launch", response["error"])
        _, _, snapshot = self.get(f"/api/runs/{run_id}")
        self.assertEqual(snapshot["run"]["status"], "PAUSED")
        self.assertEqual(
            [event["kind"] for event in snapshot["events"][-2:]],
            ["run_resumed", "daemon_spawn_failed"],
        )

        status, _, response = self.send_json(path, {"action": "resume"})
        self.assertEqual(status, 200)
        self.assertEqual(response, {"run_id": run_id, "status": "RUNNING", "daemon_pid": 4242})
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])

    def test_retry_reopens_a_failed_run_from_its_failed_tasks(self) -> None:
        run_id = self._start_run()
        self.spawn_calls.clear()
        store = StateStore(self.repo / ".baton" / "state.sqlite")
        store.register_plan(run_id, PlanDAG(rfc_version="1.0", complexity_tier="simple", milestones=[
            MilestoneSpec(id="M1", title="Milestone 1", tasks=[
                TaskSpec(id="M1-T1", title="Done"), TaskSpec(id="M1-T2", title="Broken"),
            ]),
        ]))
        store.update_task(run_id, "M1-T1", status=TaskStatus.PASSED)
        store.update_task(run_id, "M1-T2", status=TaskStatus.FAILED, attempts=3, self_heal_count=2,
                          review_reject_count=1, last_error="Gate timed out")
        store.update_milestone(run_id, "M1", TaskStatus.FAILED)
        store.update_run_status(run_id, RunStatus.FAILED, summary="Milestone M1 failed.")
        path = f"/api/runs/{run_id}/retry"

        status, _, response = self.send_json(path, {})
        self.assertEqual(status, 200)
        self.assertEqual(response, {"run_id": run_id, "status": "RUNNING", "retried_tasks": ["M1-T2"],
                                    "daemon_pid": 4242})
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])
        _, _, snapshot = self.get(f"/api/runs/{run_id}")
        self.assertEqual(snapshot["run"]["status"], "RUNNING")
        self.assertIsNone(snapshot["run"]["finished_at"])
        self.assertEqual(snapshot["milestones"][0]["status"], "PENDING")
        tasks = {task["id"]: task for task in snapshot["tasks"]}
        self.assertEqual(tasks["M1-T1"]["status"], "PASSED")
        self.assertEqual((tasks["M1-T2"]["status"], tasks["M1-T2"]["attempts"], tasks["M1-T2"]["self_heal_count"],
                          tasks["M1-T2"]["review_reject_count"]), ("PENDING", 3, 0, 0))
        self.assertEqual([event["kind"] for event in snapshot["events"][-3:]],
                         ["failure_retried", "run_resumed", "daemon_spawned"])

        # Only a failed run can be retried.
        status, _, response = self.send_json(path, {})
        self.assertEqual((status, response["code"]), (409, "RUN_NOT_FAILED"))
        self.assertEqual(len(self.spawn_calls), 1)

    def test_retry_leaves_the_run_paused_when_daemon_launch_fails(self) -> None:
        run_id = self._start_run()
        store = StateStore(self.repo / ".baton" / "state.sqlite")
        store.update_run_status(run_id, RunStatus.FAILED, summary="Unhandled error: boom")
        with patch.object(self.server, "daemon_spawner", side_effect=OSError("cannot launch")):
            status, _, _ = self.send_json(f"/api/runs/{run_id}/retry", {})
        self.assertEqual(status, 500)
        _, _, snapshot = self.get(f"/api/runs/{run_id}")
        self.assertEqual(snapshot["run"]["status"], "PAUSED")

    def test_resolve_records_decisions_and_respawns_only_on_approval(self) -> None:
        run_id = self._start_run()
        path = f"/api/runs/{run_id}/resolve"
        store = self.server.store
        self.assertEqual(self.send_json(path, {"decision": "bogus"})[0], 400)
        for decision, pid, expected in (("reject", None, "PAUSED"), ("approve", 4242, "RUNNING")):
            with self.subTest(decision=decision):
                store.update_run_status(run_id, RunStatus.WAITING_HUMAN)
                note = f"Human chose {decision}"
                status, _, response = self.send_json(path, {"decision": decision, "note": note})
                self.assertEqual(status, 200)
                self.assertEqual(response, {"run_id": run_id, "decision": decision, "daemon_pid": pid})
                _, _, snapshot = self.get(f"/api/runs/{run_id}")
                self.assertEqual(snapshot["run"]["status"], expected)
                recorded = json.loads(snapshot["run"]["human_decision"])
                self.assertEqual((recorded["decision"], recorded["note"]), (decision, note))
                self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)] * (1 if pid is None else 2))

    def test_run_endpoints_return_not_found_for_an_unknown_run(self) -> None:
        for response in (
            self.get("/api/runs/missing"),
            self.get("/api/runs/missing/report"),
            self.send_json("/api/runs/missing/control", {"action": "pause"}),
            self.send_json("/api/runs/missing/resolve", {"decision": "approve"}),
        ):
            status, _, body = response
            self.assertEqual(status, 404)
            self.assertIn("error", body)
        self.assertEqual(self.spawn_calls, [])

    def test_stream_once_writes_exactly_one_snapshot_frame_and_closes(self) -> None:
        run_id = self._start_run()
        status, headers, body = self.get("/api/runs/stream?once=1")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/event-stream")
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertEqual(headers["Connection"], "keep-alive")
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.DEV_ORIGIN)
        event, data, *ending = body.split("\n")
        self.assertEqual(event, "event: snapshot")
        self.assertTrue(data.startswith("data: "))
        self.assertEqual(ending, ["", ""])
        snapshot = json.loads(data.removeprefix("data: "))
        self.assertEqual(set(snapshot), {
            "run", "milestones", "tasks", "events", "quotas", "telemetry", "approval_policy", "open_decisions",
            "human_interventions", "decision_blocking",
        })
        self.assertEqual(snapshot["run"]["id"], run_id)

    def _read_sse_frame(self, stream: HTTPResponse) -> tuple[bytes, dict[str, Any]]:
        event = stream.readline().removesuffix(b"\n")
        data = stream.readline().removesuffix(b"\n")
        self.assertTrue(event.startswith(b"event: "))
        self.assertTrue(data.startswith(b"data: "))
        self.assertEqual(stream.readline(), b"\n")
        return event.removeprefix(b"event: "), json.loads(data.removeprefix(b"data: "))

    def test_stream_releases_database_before_writing_or_waiting(self) -> None:
        self._start_run()
        store = self.server.store
        connect = store._connect
        write = _CanvasRequestHandler._write_sse
        open_connections = set()
        held_at_write = []

        @contextmanager
        def tracked_connect():
            with connect() as conn:
                open_connections.add(conn)
                try:
                    yield conn
                finally:
                    open_connections.remove(conn)

        def tracked_write(handler, event, payload):
            held_at_write.append(len(open_connections))
            write(handler, event, payload)

        with patch.object(store, "_connect", tracked_connect), patch.object(
            _CanvasRequestHandler, "_write_sse", tracked_write,
        ):
            with urlopen(self.base + "/api/runs/stream", timeout=8) as stream:
                self.assertEqual(self._read_sse_frame(stream)[0], b"snapshot")
                self.assertEqual(held_at_write, [0])
                self.server.shutdown()

    def test_idle_stream_skips_history_and_wakes_for_a_commit(self) -> None:
        run_id = self._start_run()
        store = self.server.store
        real_wait = self.server.shutdown_event.wait
        fast_wait = lambda timeout=None: real_wait(min(timeout, 0.05) if timeout is not None else 0.05)
        with (
            patch.object(store, "get_run_snapshot_data", wraps=store.get_run_snapshot_data) as reads,
            patch.object(self.server.shutdown_event, "wait", side_effect=fast_wait),
        ):
            with urlopen(self.base + "/api/runs/stream", timeout=8) as stream:
                self.assertEqual(self._read_sse_frame(stream)[0], b"snapshot")
                self.assertEqual(reads.call_count, 1)
                time.sleep(0.2)
                self.assertEqual(reads.call_count, 1)
                store.log_event(run_id, "wake_stream")
                event, snapshot = self._read_sse_frame(stream)
                self.assertEqual(event, b"snapshot")
                self.assertEqual(snapshot["events"][-1]["kind"], "wake_stream")
                self.server.shutdown()

    def test_live_stream_emits_status_changes_and_new_events_then_closes_on_shutdown(self) -> None:
        run_id = self._start_run()
        store = StateStore(self.repo / ".baton" / "state.sqlite")
        for _ in range(100):
            store.log_event(run_id, "prior_event")

        with urlopen(self.base + "/api/runs/stream", timeout=5) as stream:
            event, initial = self._read_sse_frame(stream)
            self.assertEqual(event, b"snapshot")
            self.assertEqual(len(initial["events"]), 104)

            store.update_run_status(run_id, RunStatus.RUNNING)
            event, status_change = self._read_sse_frame(stream)
            self.assertEqual(event, b"snapshot")
            self.assertEqual(status_change["run"]["status"], "RUNNING")
            self.assertEqual(status_change["events"], initial["events"])

            store.log_event(run_id, "new_event")
            event, update = self._read_sse_frame(stream)
            self.assertEqual(event, b"snapshot")
            self.assertEqual(update["events"][:-1], initial["events"])
            event, row = self._read_sse_frame(stream)
            self.assertEqual(event, b"event")
            self.assertEqual(row, update["events"][-1])
            self.assertEqual(row["kind"], "new_event")

            self.server.shutdown()
            self.assertEqual(stream.read(), b"")

    def test_live_stream_emits_on_task_status_and_quota_change_without_tick_churn(self) -> None:
        run_id = self._start_run()
        store = StateStore(self.repo / ".baton" / "state.sqlite")
        store.register_plan(
            run_id,
            PlanDAG(
                rfc_version="1.0",
                complexity_tier="simple",
                milestones=[
                    MilestoneSpec(
                        id="M1",
                        title="Milestone 1",
                        tasks=[TaskSpec(id="M1-T1", title="Build widget")],
                    )
                ],
            ),
        )

        with urlopen(self.base + "/api/runs/stream", timeout=5) as stream:
            event, initial = self._read_sse_frame(stream)
            self.assertEqual(event, b"snapshot")
            self.assertEqual(initial["tasks"][0]["status"], "PENDING")
            initial_updated_at = initial["run"]["updated_at"]

            # Changing a task status without advancing run.updated_at must still emit an SSE snapshot.
            store.update_task(run_id, "M1-T1", status=TaskStatus.RUNNING, attempts=1)
            event, task_update = self._read_sse_frame(stream)
            self.assertEqual(event, b"snapshot")
            self.assertEqual(task_update["run"]["updated_at"], initial_updated_at)
            self.assertEqual(task_update["tasks"][0]["status"], "RUNNING")
            self.assertEqual(task_update["tasks"][0]["attempts"], 1)

            # Triggering a provider quota cooldown without touching the run row must emit an SSE snapshot.
            store.trigger_provider_cooldown("dsh_opencode", [60], "429 rate limit", explicit_wait_sec=45.0)
            event, quota_update = self._read_sse_frame(stream)
            self.assertEqual(event, b"snapshot")
            self.assertEqual(quota_update["run"]["updated_at"], initial_updated_at)
            self.assertEqual(quota_update["quotas"][0]["provider"], "dsh_opencode")
            self.assertEqual(quota_update["quotas"][0]["cooldown_hits"], 1)

            # Purely ticking remaining_sec with unchanged state must keep the stream idle (no spurious frame).
            sig_t0 = _CanvasRequestHandler._sse_snapshot_signature(
                {**quota_update, "quotas": [{**quota_update["quotas"][0], "remaining_sec": 44.8}]}
            )
            sig_t1 = _CanvasRequestHandler._sse_snapshot_signature(
                {**quota_update, "quotas": [{**quota_update["quotas"][0], "remaining_sec": 43.2}]}
            )
            self.assertEqual(sig_t0, sig_t1)

            stream.fp.raw._sock.settimeout(1.3)
            with self.assertRaises((TimeoutError, socket.timeout)):
                stream.readline()

            self.server.shutdown()


class WindowsAndTempFileSafetyTests(unittest.TestCase):
    def test_pick_workspace_directory_windows_utf8_fallback(self) -> None:
        import subprocess
        import sys
        from vibebaton import web_server

        captured: dict[str, Any] = {}
        expected = "D:\\项目\\测试"

        def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{expected}\r\n", stderr="")

        with (
            patch.object(web_server.sys, "platform", "win32"),
            patch.dict(sys.modules, {"tkinter": None}),
            patch.object(web_server.subprocess, "run", side_effect=fake_run),
        ):
            picked = web_server._pick_workspace_directory(None)

        self.assertEqual(picked, expected)
        self.assertIn("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;", captured["cmd"][-1])
        self.assertEqual(captured["kwargs"].get("encoding"), "utf-8")
        self.assertEqual(captured["kwargs"].get("errors"), "replace")

    def test_replace_config_file_retries_transient_winerror_32(self) -> None:
        from vibebaton import web_server

        real_replace = os.replace
        calls = 0

        def flaky_replace(src: Any, dst: Any) -> None:
            nonlocal calls
            calls += 1
            if calls < 3:
                exc = PermissionError("The process cannot access the file because it is being used by another process")
                exc.winerror = 32
                raise exc
            real_replace(src, dst)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "baton.toml"
            target.write_bytes(b"old = 1\n")
            with (
                patch.object(web_server.os, "replace", side_effect=flaky_replace),
                patch.object(web_server.time, "sleep", return_value=None),
            ):
                web_server._replace_config_file(target, b"new = 2\n")

            self.assertEqual(calls, 3)
            self.assertEqual(target.read_bytes(), b"new = 2\n")
            self.assertEqual(list(root.iterdir()), [target])

    def test_request_changes_unlinks_temp_rfc_when_write_fails(self) -> None:
        from vibebaton import web_server

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            rfc = repo / "rfc.md"
            rfc.write_text("# RFC\n", encoding="utf-8")

            handler = object.__new__(_CanvasRequestHandler)
            store = Mock()
            store._connect.return_value = contextmanager(lambda: (yield Mock()))()
            store.unattended_snapshot.return_value = None
            handler.server = Mock(repo_path=repo, store=store)
            handler._lineage_chain = Mock(return_value=([], None))
            handler._launch_choices = Mock(return_value={})
            handler._run_selection = Mock(return_value=({"model_overrides": {}}, True, "starter_2tier", None))
            handler._preflight = Mock(return_value=(None, []))

            created: list[Path] = []
            real_ntf = tempfile.NamedTemporaryFile

            class _FailingWriteTempFile:
                def __init__(self, inner: Any) -> None:
                    self._inner = inner
                    self.name = inner.name
                    created.append(Path(inner.name))

                def __enter__(self) -> "_FailingWriteTempFile":
                    self._inner.__enter__()
                    return self

                def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
                    return bool(self._inner.__exit__(exc_type, exc, tb))

                def write(self, data: str) -> int:
                    raise OSError("disk full")

            def failing_ntf(*args: Any, **kwargs: Any) -> _FailingWriteTempFile:
                return _FailingWriteTempFile(real_ntf(*args, **kwargs))

            run = {
                "id": "run-20261227-000001",
                "status": RunStatus.COMPLETED.value,
                "result_sha": "abc1234",
                "rfc_path": str(rfc),
                "mode": "guided",
                "model_overrides_json": "{}",
            }
            with patch.object(web_server.tempfile, "NamedTemporaryFile", side_effect=failing_ntf):
                with self.assertRaises(web_server._LineageError) as ctx:
                    handler._request_changes(run, "Please adjust error handling")

            self.assertEqual(ctx.exception.code, "REVISION_FAILED")
            self.assertEqual(len(created), 1)
            self.assertFalse(created[0].exists())
            self.assertEqual(list((repo / ".baton" / "ui_rfcs").glob("*.md")), [])


if __name__ == "__main__":
    unittest.main()

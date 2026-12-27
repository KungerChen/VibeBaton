"""Phase 17 readiness contracts, exercised without installed model CLIs."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from collections.abc import Mapping
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from http.client import HTTPConnection
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call, patch

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host, make_readiness_snapshot
from vibebaton import cli, cli_registry, credentials, mcp_server, web_server, workflow_recommend
from vibebaton.config import FallbackTarget, RoleConfig, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.schemas import RunStatus
from vibebaton.workflow_recommend import (
    ProviderHint,
    ProviderReadiness,
    RoleReadiness,
    RoleReadinessIssue,
    evaluate_role_readiness,
    format_role_readiness_hint,
    provider_hints,
)


class RoleReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = parse_config_dict({
            "providers": {
                "claude_sub": {"command": ["claude"]},
                "codex_sub": {"command": ["codex"]},
                "api": {"type": "http", "api_key_env": "FIXTURE_API_KEY"},
                "custom": {"command": ["custom"]},
            },
            "roles": {
                "tactical_planner": {
                    "provider": "claude_sub", "model": "planner",
                    "fallback": [{"provider": "codex_sub", "model": "backup"}, {"provider": "api", "model": "api"}],
                },
            },
        })
        with all_ready_host():
            self.scan = cli_registry.scan_host_clis(Path("."), self.cfg)

    def test_primary_ready_passes_even_if_fallbacks_are_unavailable(self) -> None:
        snapshot = make_readiness_snapshot(self.cfg, not_ready={"codex_sub", "api"})
        self.assertEqual(evaluate_role_readiness(self.cfg, snapshot, provider_hints(snapshot, self.scan, self.cfg)),
                         RoleReadiness())

    def test_golden_example_uses_the_first_ready_fallback_and_shared_copy(self) -> None:
        cfg = replace(self.cfg, providers={name: provider for name, provider in self.cfg.providers.items()
                                           if name != "custom"})
        claude = next(entry for entry in self.scan["drivers"] if entry["id"] == "claude")
        claude["status"] = "installed_unauthenticated"
        claude["auth_verified"] = False
        snapshot = workflow_recommend.build_readiness_snapshot(Path("."), cfg, scan_result=self.scan)
        hints = provider_hints(snapshot, self.scan, cfg)
        result = evaluate_role_readiness(cfg, snapshot, hints, model_overrides={})
        self.assertEqual(result.not_ready, [])
        self.assertEqual(result.warnings, [{
            "code": "role_fallback_only", "role": "tactical_planner", "provider": "claude_sub", "fallback": "codex_sub",
            "reason": "not_authenticated", "login_cmd": "claude auth login", "api_key_env": None,
        }])
        self.assertEqual(format_role_readiness_hint(result.warnings[0]),
                         "Role tactical_planner's claude_sub is not signed in. Run `claude auth login` in a terminal.")
        self.assertEqual(format_role_readiness_hint(result.warnings[0], locale="zh-CN"),
                         "tactical_planner 的 claude_sub 未登录：在终端运行 `claude auth login`")

    def test_no_ready_backup_reports_each_reason_and_its_remediation(self) -> None:
        for role, provider in (("api_worker", "api"), ("custom_worker", "custom"), ("reviewer", "codex_sub")):
            self.cfg.roles[role] = RoleConfig(role, provider, "model")
        codex = next(entry for entry in self.scan["drivers"] if entry["id"] == "codex")
        codex["status"] = "missing"
        codex["binary_path"] = None
        codex["auth_verified"] = False
        snapshot = make_readiness_snapshot(self.cfg, not_ready=self.cfg.providers)
        result = evaluate_role_readiness(self.cfg, snapshot, provider_hints(snapshot, self.scan, self.cfg))
        self.assertEqual(result.warnings, [])
        self.assertEqual(result.not_ready, [
            {"role": "tactical_planner", "provider": "claude_sub", "reason": "not_authenticated",
             "login_cmd": "claude auth login", "api_key_env": None},
            {"role": "api_worker", "provider": "api", "reason": "missing_key",
             "login_cmd": None, "api_key_env": "FIXTURE_API_KEY"},
            {"role": "custom_worker", "provider": "custom", "reason": "unknown",
             "login_cmd": None, "api_key_env": None},
            {"role": "reviewer", "provider": "codex_sub", "reason": "not_installed",
             "login_cmd": "codex login", "api_key_env": None},
        ])
        for entry, english, chinese in zip(result.not_ready[1:], (
            "Role api_worker's api is missing an API key. Check FIXTURE_API_KEY.",
            "Role custom_worker's custom is unavailable. Run `baton doctor` to check.",
            "Role reviewer's codex_sub is not installed.",
        ), (
            "api_worker 的 api 缺少密钥：检查 FIXTURE_API_KEY",
            "custom_worker 的 custom 不可用，请运行 `baton doctor` 检查",
            "reviewer 的 codex_sub 未安装",
        ), strict=True):
            self.assertEqual(format_role_readiness_hint(entry), english)
            self.assertEqual(format_role_readiness_hint(entry, locale="zh"), chinese)

    def test_model_override_moves_the_primary_to_the_effective_provider(self) -> None:
        snapshot = make_readiness_snapshot(self.cfg, not_ready={"api"})
        hints = provider_hints(snapshot, self.scan, self.cfg)
        self.assertEqual(evaluate_role_readiness(self.cfg, snapshot, hints), RoleReadiness())
        result = evaluate_role_readiness(self.cfg, snapshot, hints, model_overrides={"tactical_planner": "api:better"})
        self.assertEqual(result.not_ready, [])
        self.assertEqual(result.warnings, [{
            "code": "role_fallback_only", "role": "tactical_planner", "provider": "api", "fallback": "codex_sub",
            "reason": "missing_key", "login_cmd": None, "api_key_env": "FIXTURE_API_KEY",
        }])
        self.assertEqual(self.cfg.roles["tactical_planner"].provider, "claude_sub")

    def test_unconfigured_fallback_cannot_make_a_role_launchable(self) -> None:
        self.cfg.roles["tactical_planner"].fallback = [FallbackTarget("stale", "stale")]
        snapshot = make_readiness_snapshot(self.cfg, not_ready={"claude_sub"})
        snapshot = replace(snapshot, providers=(*snapshot.providers, ProviderReadiness("stale", "cli", True, True)))
        result = evaluate_role_readiness(self.cfg, snapshot, provider_hints(snapshot, self.scan, self.cfg))
        self.assertEqual([entry["role"] for entry in result.not_ready], ["tactical_planner"])
        self.assertEqual(result.warnings, [])

    def test_conflict_resolver_is_checked_only_when_policy_enables_it(self) -> None:
        self.cfg.roles["conflict_resolver"] = RoleConfig("conflict_resolver", "custom", "merge")
        snapshot = make_readiness_snapshot(self.cfg, not_ready={"custom"})
        hints = provider_hints(snapshot, self.scan, self.cfg)
        self.cfg.policies.auto_resolve_merge_conflicts = False
        self.assertEqual(evaluate_role_readiness(self.cfg, snapshot, hints), RoleReadiness())
        self.cfg.policies.auto_resolve_merge_conflicts = True
        self.assertEqual([entry["role"] for entry in evaluate_role_readiness(self.cfg, snapshot, hints).not_ready],
                         ["conflict_resolver"])

    def test_host_native_and_brainstorm_roles_are_skipped(self) -> None:
        self.cfg.roles["reviewer"] = RoleConfig("reviewer", "host_native", "host")
        self.cfg.roles["brainstorm_and_final_gate"] = RoleConfig("brainstorm_and_final_gate", "api", "unready")
        snapshot = make_readiness_snapshot(self.cfg, not_ready={"api"})
        hints = provider_hints(snapshot, self.scan, self.cfg)
        self.assertEqual(evaluate_role_readiness(self.cfg, snapshot, hints), RoleReadiness())
        overridden = evaluate_role_readiness(self.cfg, snapshot, hints, model_overrides={"reviewer": "api:model"})
        self.assertEqual([entry["role"] for entry in overridden.not_ready], ["reviewer"])

    def test_interactive_login_instructions_are_bilingual(self) -> None:
        for command in ("dsh", "gemini", "agy"):
            with self.subTest(command=command):
                entry: RoleReadinessIssue = {
                    "role": "reviewer", "provider": command, "reason": "not_authenticated",
                    "login_cmd": command, "api_key_env": None,
                }
                self.assertIn(f"Run `{command}` and follow the prompts", format_role_readiness_hint(entry))
                self.assertIn(f"运行 `{command}` 并按提示登录", format_role_readiness_hint(entry, locale="zh"))

    def test_provider_hints_keep_http_and_custom_cli_details_separate(self) -> None:
        snapshot = make_readiness_snapshot(self.cfg)
        next(entry for entry in self.scan["drivers"] if entry["id"] == "codex").pop("auth_verified")
        self.assertEqual(provider_hints(snapshot, self.scan, self.cfg), {
            "claude_sub": ProviderHint(True, True, "claude auth login", None),
            "codex_sub": ProviderHint(False, True, "codex login", None),
            "api": ProviderHint(False, True, None, "FIXTURE_API_KEY"),
            "custom": ProviderHint(False, True, None, None),
        })
        self.assertEqual(asdict(snapshot.providers[0]), {
            "provider_id": "claude_sub", "kind": "cli", "provider_ready": True, "credential_ready": True,
        })

    def test_first_installed_matching_driver_supplies_the_login_recipe(self) -> None:
        registry = cli_registry.load_cli_registry()
        claude = next(driver for driver in registry["drivers"] if driver["id"] == "claude")
        registry["drivers"].insert(0, {**claude, "id": "claude_alternate", "login_cmd": ["claude", "login"]})
        snapshot = make_readiness_snapshot(self.cfg)
        with all_ready_host():
            scan = cli_registry.scan_host_clis(Path("."), self.cfg, registry=registry)
        alternate = scan["drivers"][0]
        alternate["status"] = "installed_unauthenticated"
        alternate["auth_verified"] = False
        hint = provider_hints(snapshot, scan, self.cfg, registry=registry)["claude_sub"]
        self.assertEqual(hint, ProviderHint(True, True, "claude login", None))
        alternate["status"] = "missing"
        alternate["binary_path"] = None
        hint = provider_hints(snapshot, scan, self.cfg, registry=registry)["claude_sub"]
        self.assertEqual(hint, ProviderHint(True, True, "claude auth login", None))

    def test_driver_for_the_same_provider_must_match_the_configured_executable(self) -> None:
        cfg = parse_config_dict({"providers": {"dsh_opencode": {"command": ["dsh"]}}})
        dsh = next(entry for entry in self.scan["drivers"] if entry["id"] == "dsh")
        dsh["status"] = "missing"
        dsh["binary_path"] = None
        dsh["auth_verified"] = False
        snapshot = workflow_recommend.build_readiness_snapshot(Path("."), cfg, scan_result=self.scan)
        self.assertEqual(provider_hints(snapshot, self.scan, cfg)["dsh_opencode"], ProviderHint(login_cmd="dsh"))

    def test_fixture_keeps_snapshot_metadata_and_stubs_custom_cli_readiness(self) -> None:
        self.cfg.roles["reviewer"] = RoleConfig("reviewer", "custom", "custom-model")
        with all_ready_host(), patch.object(cli_registry, "resolve_cli_binary", side_effect=AssertionError("host scan")):
            snapshot = workflow_recommend.build_readiness_snapshot(Path("."), self.cfg)
        self.assertEqual(snapshot.providers, make_readiness_snapshot(self.cfg).providers)
        self.assertIsNotNone(snapshot.catalog)
        self.assertEqual(snapshot.required_roles, tuple(self.cfg.roles))
        self.assertTrue(all(entry.get("auth_verified", False) for entry in self.scan["drivers"]))


class DriverReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.credentials_path = self.repo / "credentials.json"
        self.registry = cli_registry.load_cli_registry()
        self.registry["drivers"] = [driver for driver in self.registry["drivers"] if driver["id"] in ("claude", "codex", "dsh")]
        self.installed = {"node", "python", "claude", "codex", "dsh"}
        self.authenticated = {"codex"}
        self.enterContext(patch.dict(os.environ, {"PATH": "fixture-path"}, clear=True))
        self.enterContext(patch.object(cli_registry, "_SCAN_CACHE", {}))
        self.resolve = self.enterContext(patch.object(cli_registry, "resolve_cli_binary", side_effect=self._resolve))
        self.run = self.enterContext(patch.object(cli_registry.subprocess, "run", side_effect=self._run))

    def _resolve(self, binary: str) -> str | None:
        return f"/fake/bin/{binary}" if binary in self.installed else None

    def _run(
        self, argv: list[str], *, env: Mapping[str, str] | None = None, **_: object,
    ) -> subprocess.CompletedProcess[str]:
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "1.0\n", "")
        binary = Path(argv[0]).name
        check_env = os.environ if env is None else env
        authenticated = binary in self.authenticated or (
            binary == "claude" and check_env.get("CLAUDE_CODE_OAUTH_TOKEN") == "fixture-token"
        )
        return subprocess.CompletedProcess(argv, 0 if authenticated else 1, "", "" if authenticated else "Not signed in")

    def _scan(self) -> cli_registry.CliScanResult:
        return cli_registry.scan_host_clis(self.repo, credentials_path=self.credentials_path, registry=self.registry,
                                          max_age_sec=600)

    def _rescan(self) -> cli_registry.CliScanResult:
        return cli_registry.rescan_drivers(iter(("claude", "claude", "unknown")), self.repo,
                                          credentials_path=self.credentials_path, registry=self.registry)

    def test_claude_probe_gets_local_token_and_preserves_environment_precedence(self) -> None:
        self.credentials_path.write_text(json.dumps({"CLAUDE_CODE_OAUTH_TOKEN": "fixture-token"}), encoding="utf-8")
        first = self._scan()
        claude = first["drivers"][0]
        self.assertEqual((claude["status"], claude.get("auth_verified", False)), ("ready", True))
        auth_call = next(call for call in self.run.call_args_list if call.args[0] == ["/fake/bin/claude", "auth", "status"])
        self.assertEqual(auth_call.kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"], "fixture-token")
        self.assertEqual(auth_call.kwargs["env"]["PATH"], "fixture-path")
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", os.environ)
        self.assertNotIn("fixture-token", json.dumps(first))
        os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = "invalid-env-token"
        updated = self._rescan()["drivers"][0]
        self.assertEqual((updated["status"], updated.get("auth_verified", False)), ("installed_unauthenticated", False))

    def test_unreadable_optional_token_store_still_allows_claude_account_auth(self) -> None:
        self.credentials_path.write_text("invalid json", encoding="utf-8")
        self.authenticated.add("claude")
        claude = self._scan()["drivers"][0]
        self.assertEqual((claude["status"], claude.get("auth_verified", False)), ("ready", True))

    def test_successful_version_probe_without_auth_check_is_unverified(self) -> None:
        entries = {entry["id"]: entry for entry in self._scan()["drivers"]}
        self.assertEqual(entries["dsh"]["status"], "ready")
        self.assertIn("auth_verified", entries["dsh"])
        self.assertIs(entries["dsh"].get("auth_verified", False), False)
        self.assertIs(entries["codex"].get("auth_verified", False), True)
        self.assertIs(entries["claude"].get("auth_verified", False), False)

    def test_rescan_replaces_only_requested_entries_in_the_full_cache(self) -> None:
        first = self._scan()
        cached_at = next(iter(cli_registry._SCAN_CACHE.values()))[0]
        self.authenticated = {"claude"}
        self.resolve.reset_mock()
        self.run.reset_mock()
        partial = self._rescan()
        self.assertEqual([entry["id"] for entry in partial["drivers"]], ["claude"])
        self.assertEqual(partial["drivers"][0]["status"], "ready")
        self.assertEqual({call.args[0][0] for call in self.run.call_args_list}, {"/fake/bin/claude"})
        self.assertEqual({call.args[0] for call in self.resolve.call_args_list}, {"claude", "node"})
        self.assertEqual(next(iter(cli_registry._SCAN_CACHE.values()))[0], cached_at)
        self.run.reset_mock()
        result = self._scan()
        self.run.assert_not_called()
        self.assertEqual(result, {**first, "drivers": [*partial["drivers"], *first["drivers"][1:]]})
        partial["drivers"][0]["status"] = "missing"
        self.assertEqual(self._scan(), result)

    def test_rescan_refreshes_binary_path_without_reprobing_the_rest(self) -> None:
        self.installed.remove("claude")
        first = self._scan()
        self.assertEqual(first["drivers"][0]["status"], "missing")
        self.installed.add("claude")
        self.authenticated.add("claude")
        partial = self._rescan()
        self.run.reset_mock()
        self.assertEqual(self._scan()["drivers"], [*partial["drivers"], *first["drivers"][1:]])
        self.run.assert_not_called()

    def test_cold_rescan_does_not_create_a_partial_full_scan_entry(self) -> None:
        self.assertEqual([entry["id"] for entry in self._rescan()["drivers"]], ["claude"])
        self.assertEqual(cli_registry._SCAN_CACHE, {})
        self.assertEqual([entry["id"] for entry in self._scan()["drivers"]], ["claude", "codex", "dsh"])

    def test_rescan_with_different_credentials_keeps_the_current_full_scan(self) -> None:
        first = self._scan()
        other_path = self.repo / "other.json"
        other_path.write_text(json.dumps({"CLAUDE_CODE_OAUTH_TOKEN": "fixture-token"}), encoding="utf-8")
        partial = cli_registry.rescan_drivers(["claude"], credentials_path=other_path, registry=self.registry)
        self.assertEqual(partial["drivers"][0]["status"], "ready")
        self.run.reset_mock()
        self.assertEqual(self._scan(), first)
        self.run.assert_not_called()


_LAUNCH_CONFIG = """\
[daemon]
base_branch = "main"
prevent_sleep_windows = false

[pricing]
auto_sync = false

[providers.claude_sub]
command = ["claude"]

[providers.codex_sub]
command = ["codex"]

[providers.fixture_api]
type = "http"
base_url = "https://fixture.invalid/v1"
api_key_env = "FIXTURE_LAUNCH_API_KEY"

[roles.tactical_planner]
provider = "claude_sub"
model = "planner"
fallback = [{provider = "codex_sub", model = "backup"}]
"""
_CLAUDE_NOT_READY: RoleReadinessIssue = {
    "role": "tactical_planner", "provider": "claude_sub", "reason": "not_authenticated",
    "login_cmd": "claude auth login", "api_key_env": None,
}
_HTTP_NOT_READY: RoleReadinessIssue = {
    "role": "tactical_planner", "provider": "fixture_api", "reason": "missing_key",
    "login_cmd": None, "api_key_env": "FIXTURE_LAUNCH_API_KEY",
}
_FALLBACK = {"code": "role_fallback_only", "fallback": "codex_sub"}


class LaunchEntryPointTests(unittest.TestCase):
    """Exercise the real launch APIs with local Git, SQLite and simulated driver probes."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.rfc = self.repo / "RFC.md"
        self.rfc.write_text("# RFC\n\nImplement the requested change.\n", encoding="utf-8")
        (self.repo / "baton.toml").write_text(_LAUNCH_CONFIG, encoding="utf-8")
        self.credentials_path = self.root / "credentials.json"
        self.db_path = self.repo / ".baton" / "state.sqlite"
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        env.pop("FIXTURE_LAUNCH_API_KEY", None)
        self.enterContext(patch.dict(os.environ, {
            **env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Readiness Test", "GIT_AUTHOR_EMAIL": "readiness@example.invalid",
            "GIT_COMMITTER_NAME": "Readiness Test", "GIT_COMMITTER_EMAIL": "readiness@example.invalid",
        }, clear=True))
        self.enterContext(patch.object(cli, "default_credentials_path", return_value=self.credentials_path))
        self.enterContext(patch.object(credentials, "default_credentials_path",
                                       side_effect=lambda path=None: path or self.credentials_path))
        self.authenticated: set[str] = set()
        self.enterContext(patch.object(cli_registry, "_SCAN_CACHE", {}))
        self.resolve = self.enterContext(patch.object(cli_registry, "resolve_cli_binary", side_effect=self.resolve_binary))
        self.enterContext(patch.object(cli_registry, "_probe", side_effect=self.probe_driver))
        self.scan = self.enterContext(patch.object(cli_registry, "scan_host_clis", wraps=cli_registry.scan_host_clis))
        self.cli_spawn = self.enterContext(patch.object(cli, "_spawn_detached_daemon", return_value=4241))
        self.mcp_spawn = self.enterContext(patch.object(mcp_server, "_spawn_detached_daemon", return_value=4242))
        self.studio_spawn = Mock(return_value=4243)

    def resolve_binary(self, binary: str) -> str | None:
        return f"/fixture/bin/{binary}" if binary in {"claude", "codex", "node"} else None

    def probe_driver(self, binary: str, args: list[str], **_: Any) -> tuple[int, str]:
        if args == ["--version"]:
            return 0, "1.0"
        return (0, "") if Path(binary).name in self.authenticated else (1, "Not signed in")

    def start_studio(self) -> web_server._CanvasHTTPServer:
        server = web_server.create_server(
            self.repo, port=0, daemon_spawner=self.studio_spawn, credentials_path=self.credentials_path,
            assistant_config_path=self.root / "assistant_config.json",
        )
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.studio_port = server.server_address[1]
        return server

    def post(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with closing(HTTPConnection("127.0.0.1", self.studio_port, timeout=30)) as conn:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())

    def studio_start(self, **options: Any) -> tuple[int, dict[str, Any]]:
        return self.post("/api/runs/start", {"mode": "interactive", "rfc_path": self.rfc.name, **options})

    def request_changes(self, parent: str) -> tuple[int, dict[str, Any]]:
        return self.post(f"/api/runs/{parent}/request-changes", {"note": "Adjust the result."})

    def cli_run(self, *options: str, rfc_path: str = "RFC.md") -> tuple[int, str]:
        args = cli.build_parser().parse_args([
            "run", "--repo", str(self.repo), "--rfc", rfc_path, "--detach", *options,
        ])
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            status = cli.cmd_run(args)
        return status, stderr.getvalue()

    def mcp_start(self, **options: Any) -> tuple[bool, dict[str, Any]]:
        response = mcp_server.VibeBatonMCPServer(self.repo).handle_request({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "baton_start", "arguments": {"rfc_path": self.rfc.name, **options},
            },
        })
        self.assertIsNotNone(response)
        result = response["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def assert_preflight_rejection(self, status: int, body: dict[str, Any], issue: RoleReadinessIssue) -> None:
        self.assertEqual(status, 409, body)
        self.assertEqual(set(body), {"error", "code", "codes", "not_ready"})
        self.assertEqual(body["code"], "LAUNCH_PREFLIGHT")
        self.assertEqual(body["codes"], ["role_provider_not_ready"])
        self.assertEqual(body["not_ready"], [issue])

    def assert_fresh_scan(self) -> None:
        self.scan.assert_called_once()
        self.assertEqual(self.scan.call_args.kwargs["max_age_sec"], 0)

    def test_studio_start_rejects_before_creating_run(self) -> None:
        server = self.start_studio()
        status, body = self.studio_start()
        self.assert_preflight_rejection(status, body, _CLAUDE_NOT_READY)
        self.assertEqual(server.store.list_runs(), [])
        self.studio_spawn.assert_not_called()

    def test_studio_start_warns_on_fallback_and_reuses_the_host_scan(self) -> None:
        server = self.start_studio()
        self.authenticated.add("codex")
        status, first = self.studio_start()
        self.assertEqual(status, 201, first)
        self.assertEqual(first["warnings"], [{**_CLAUDE_NOT_READY, **_FALLBACK}])
        self.scan.assert_called_once()
        self.assertEqual(self.scan.call_args.kwargs["max_age_sec"], 600)
        server.credentials_path = self.repo / ".." / self.credentials_path.name
        self.resolve.reset_mock()
        status, second = self.studio_start(role_providers={"tactical_planner": "codex_sub"})
        drivers = self.scan.call_args.kwargs["registry"]["drivers"]
        self.assertCountEqual(self.resolve.call_args_list, [call(d["binary"]) for d in drivers])
        self.assertEqual(status, 201, second)
        self.assertNotEqual(second["run_id"], first["run_id"])
        self.assertEqual(set(second), {"run_id", "daemon_pid", "status", "session_revision"})
        self.assertEqual(self.studio_spawn.call_count, 2)
        self.scan.assert_called_once()

    def test_studio_checks_the_explicit_model_override_before_the_converted_role_provider(self) -> None:
        self.start_studio()
        self.authenticated.add("codex")
        status, body = self.studio_start(
            role_providers={"tactical_planner": "codex_sub"},
            model_overrides={"tactical_planner": "fixture_api:planner"},
        )
        self.assertEqual(status, 201, body)
        self.assertEqual(body["warnings"], [{**_HTTP_NOT_READY, **_FALLBACK}])

    def test_managed_lineup_rejection_describes_its_unavailable_provider(self) -> None:
        self.start_studio()
        self.authenticated.add("codex")
        status, body = self.studio_start(lineup={
            "roles": {"tactical_planner": "claude_sub"},
            "model_overrides": {"tactical_planner": "claude_sub:planner"},
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "LAUNCH_PREFLIGHT")
        self.assertEqual(body["codes"], ["lineup_unavailable"])
        self.assertIn("fallback", body)
        self.assertEqual(body["not_ready"], [_CLAUDE_NOT_READY])
        self.assertNotIn("warnings", body)
        self.studio_spawn.assert_not_called()

    def test_studio_panel_rejection_appends_role_code_to_panel_error(self) -> None:
        self.start_studio()
        status, body = self.studio_start(mode="panel")
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "LAUNCH_PREFLIGHT")
        self.assertEqual(body["codes"], ["panel_needs_two_models", "role_provider_not_ready"])
        self.assertEqual(body["not_ready"], [_CLAUDE_NOT_READY])
        self.studio_spawn.assert_not_called()

    def test_request_changes_rechecks_the_unmanaged_parents_override(self) -> None:
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "Initial", "--allow-empty"], cwd=self.repo,
                       check=True, capture_output=True)
        server = self.start_studio()
        overrides = {"tactical_planner": "fixture_api:revision"}
        os.environ["FIXTURE_LAUNCH_API_KEY"] = "fixture-key"
        status, started = self.studio_start(model_overrides=overrides)
        self.assertEqual(status, 201, started)
        self.assertNotIn("warnings", started)
        parent = started["run_id"]
        server.store.set_run_result_sha(parent, server.store.get_run(parent)["start_sha"])
        # Simulated pre-contract completion with no reviewed candidate.
        fx.legacy_sample(server.store, parent)
        server.store.update_run_status(parent, RunStatus.READY_FOR_FINAL_GATE)

        del os.environ["FIXTURE_LAUNCH_API_KEY"]
        status, blocked = self.request_changes(parent)
        self.assert_preflight_rejection(status, blocked, _HTTP_NOT_READY)
        self.assertEqual(server.store.get_run(parent)["status"], RunStatus.READY_FOR_FINAL_GATE.value)
        self.assertEqual(len(server.store.list_runs()), 1)
        self.studio_spawn.assert_called_once()

        self.authenticated.add("codex")
        cli_registry.invalidate_scan_cache()
        status, revised = self.request_changes(parent)
        self.assertEqual(status, 200, revised)
        self.assertEqual(revised["warnings"], [{**_HTTP_NOT_READY, **_FALLBACK}])
        child = server.store.get_run(revised["revision_run_id"])
        self.assertEqual(child["parent_run_id"], parent)
        self.assertEqual(json.loads(child["model_overrides_json"]), overrides)
        self.assertEqual(server.store.get_run(parent)["status"], RunStatus.SUPERSEDED.value)

        server.store.set_run_result_sha(child["id"], child["start_sha"])
        # Simulated pre-contract completion with no reviewed candidate.
        fx.legacy_sample(server.store, child["id"])
        server.store.update_run_status(child["id"], RunStatus.READY_FOR_FINAL_GATE)
        os.environ["FIXTURE_LAUNCH_API_KEY"] = "fixture-key"
        status, revised = self.request_changes(child["id"])
        self.assertEqual(status, 200, revised)
        self.assertNotIn("warnings", revised)

    def test_cli_parses_and_checks_the_rfc_before_scanning(self) -> None:
        code, stderr = self.cli_run("--override", "invalid", rfc_path="missing.md")
        self.assertEqual(code, 1)
        self.assertIn("Invalid --override", stderr)
        code, stderr = self.cli_run(rfc_path="missing.md")
        self.assertEqual(code, 2)
        self.assertIn("missing.md", stderr)
        self.scan.assert_not_called()
        self.assertFalse(self.db_path.exists())

    def test_cli_rejects_with_one_hint_per_role_before_creating_state(self) -> None:
        code, stderr = self.cli_run()
        self.assertEqual(code, 1)
        self.assertIn("role_provider_not_ready", stderr)
        self.assertEqual(len(stderr.splitlines()), 1)
        self.assertIn(format_role_readiness_hint(_CLAUDE_NOT_READY), stderr)
        self.assert_fresh_scan()
        self.assertFalse(self.db_path.exists())
        self.cli_spawn.assert_not_called()

    def test_cli_starts_when_only_the_fallback_is_ready(self) -> None:
        self.authenticated.add("codex")
        code, stderr = self.cli_run()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(stderr.splitlines()), 1)
        self.assertTrue(stderr.startswith("[warn] "), stderr)
        self.assertIn("role_fallback_only", stderr)
        self.assertIn("codex_sub", stderr)
        self.assert_fresh_scan()
        self.cli_spawn.assert_called_once()

    def test_cli_panel_uses_the_same_fresh_host_scan(self) -> None:
        self.authenticated.update(("claude", "codex"))
        code, stderr = self.cli_run("--mode", "panel", "--no-auto-panel")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        self.assert_fresh_scan()
        self.cli_spawn.assert_called_once()
        store = StateStore(self.db_path)
        run, = store.list_runs()
        self.assertIn("panel_team_selected", {event["kind"] for event in store.get_events(run["id"])})

    def test_mcp_rejects_with_a_tool_error_before_creating_state(self) -> None:
        is_error, body = self.mcp_start(model_overrides={"tactical_planner": "fixture_api:planner"})
        self.assertTrue(is_error, body)
        self.assertEqual(body["code"], "role_provider_not_ready")
        self.assertEqual(body["not_ready"], [_HTTP_NOT_READY])
        self.assert_fresh_scan()
        self.assertFalse(self.db_path.exists())
        self.mcp_spawn.assert_not_called()

    def test_mcp_starts_with_fallback_warning(self) -> None:
        self.authenticated.add("codex")
        is_error, body = self.mcp_start()
        self.assertFalse(is_error, body)
        self.assertEqual(body["warnings"], [{**_CLAUDE_NOT_READY, **_FALLBACK}])
        self.assert_fresh_scan()
        self.mcp_spawn.assert_called_once()

    def test_mcp_ready_success_keeps_the_existing_key_set(self) -> None:
        self.authenticated.add("claude")
        is_error, body = self.mcp_start()
        self.assertFalse(is_error, body)
        self.assertEqual(set(body), {"run_id", "daemon_pid", "status", "message"})
        self.assert_fresh_scan()
        self.mcp_spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()

"""Tests for local DeepSeek Harness (DSH) multi-API discovery and integration."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vibebaton import allocation, cli_registry, cli_runner, config, credentials, dsh_profiles, model_catalog, rfc_format, web_server, workflow_recommend
from vibebaton.engine_repair import RepairMixin
from vibebaton.panel_isolation import panel_read_only_provider, read_only_cli_flags
from vibebaton.review_repair import RepairTarget

from tests.test_cli_registry import fake_cli_env


_DESKTOP_PATCH = """\
- id: ui-theme
  config:
    preference: dark
- id: llm-pi-ai
  name: "@deepseek-ai/dsh-llm-pi-ai"
  config:
    providers:
      opencode-go:
        displayName: OpenCode Go
        apiKeyEnv: OPENCODE_API_KEY
        api: openai-completions
        baseURL: https://opencode.ai/inference/go/v1
        headers:
          x-opencode-session: !!js process.env.OPENCODE_SESSION_ID || 'fallback-session'
        models:
          - id: deepseek-v4.1-flash
            name: DeepSeek V4.1 Flash
            reasoningEfforts:
              off: null
              low: low
              high: high
              max: max
          - id: glm-5.3
            name: GLM-5.3
      qianwen:
        displayName: 千问AI平台
        apiKeyEnv: QIANWEN_API_KEY
        api: openai-completions
        baseURL: https://maas.qianwenaiapi.com/compatible-mode/v1
        apiKey: sk-secret-must-be-stripped
        models:
          - id: qwen3.8-max
            name: Qwen3.8 Max
            contextWindow: 262144
            reasoningEfforts:
              off: null
              low: low
              medium: medium
              high: high
          - id: qwen3.8-flash
            name: Qwen3.8 Flash
            reasoningEfforts:
              off: null
              low: low
              high: high
      opencode:
        apiKeyEnv: OPENCODE_API_KEY
        models:
          - id: claude-fable-5
            name: Claude Fable 5
"""

_WEB_PATCH_EMPTY_OPENCODE = """\
- id: llm-pi-ai
  config:
    providers:
      opencode:
        apiKeyEnv: OPENCODE_API_KEY
      qianwen:
        displayName: Web Qianwen Override
        apiKeyEnv: QIANWEN_API_KEY
        models:
          - id: qwen-web-only
            name: Qwen Web Only
"""

_HEADLESS_PATCH = """\
- id: llm-pi-ai
  config:
    providers:
      custom-js:
        displayName: Custom JS Provider
        apiKeyEnv: CUSTOM_API_KEY
        headers:
          x-sig: !!js |
            (() => {
              return 'signed';
            })()
        models:
          - id: custom-1
            name: Custom One
"""


_ACCOUNT_RECORD = "records:\n  deepseek-account-platform/default: local\n"


class DshProfilesUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dsh_home = self.root / "dsh-home"
        # A sandbox TEMP containing braces would look like a command template placeholder.
        overlay_parent = Path.cwd() if "{" in str(self.root) else self.root
        self.overlay_dir = Path(self.enterContext(tempfile.TemporaryDirectory(dir=overlay_parent)))
        (self.dsh_home / "profiles").mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {
            "VIBEBATON_DSH_HOME": str(self.dsh_home),
            "VIBEBATON_DSH_OVERLAY_DIR": str(self.overlay_dir),
            "VIBEBATON_DSH_CREDENTIALS": str(self.dsh_home / ".credentials.yaml"),
        }))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)

    @staticmethod
    def _write_credentials(path: Path, body: str = _ACCOUNT_RECORD) -> None:
        path.write_text(f"version: 1\n{body}", encoding="utf-8")

    @staticmethod
    def _dsh_scan(status: str = "ready") -> cli_registry.CliScanResult:
        return {
            "drivers": [{"id": "dsh", "status": status, "binary_path": "dsh", "version": "1.0",
                         "prereq_missing": [], "reason_en": "ok", "reason_zh": "ok"}],
            "http_api_keys_present": [],
            "scanned_at": 0.0,
        }

    def _write_profile(self, name: str, text: str) -> Path:
        pdir = self.dsh_home / "profiles" / name
        pdir.mkdir(parents=True, exist_ok=True)
        path = pdir / "cordis.patch.yml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_profile_priority_and_empty_model_fallback(self) -> None:
        # web has empty opencode and a qianwen; desktop has non-empty opencode and qianwen;
        # headless has custom-js with multiline !!js.
        self._write_profile("web", _WEB_PATCH_EMPTY_OPENCODE)
        self._write_profile("desktop", _DESKTOP_PATCH)
        self._write_profile("headless", _HEADLESS_PATCH)

        providers = {p.vibe_provider_id: p for p in dsh_profiles.discover_dsh_providers()}
        self.assertEqual(
            set(providers),
            {"dsh_deepseek", "dsh_custom_js", "dsh_opencode", "dsh_qianwen", "dsh_opencode_api"},
        )
        # Official API is injected at the front even before llm-pi-ai channels.
        ordered_ids = [p.vibe_provider_id for p in dsh_profiles.discover_dsh_providers()]
        self.assertEqual(ordered_ids[0], "dsh_deepseek")
        # headless wins for custom-js; desktop beats web for qianwen;
        # desktop supplies opencode models because web's opencode had no models.
        self.assertEqual(providers["dsh_custom_js"].source_profile, "headless")
        self.assertEqual(providers["dsh_qianwen"].source_profile, "desktop")
        self.assertEqual(providers["dsh_qianwen"].display_name, "千问AI平台")
        self.assertEqual(providers["dsh_opencode_api"].source_profile, "desktop")
        self.assertEqual(providers["dsh_opencode_api"].models[0].id, "claude-fable-5")
        self.assertEqual(providers["dsh_qianwen"].models[0].context_window, 262144)
        self.assertIsNone(providers["dsh_qianwen"].models[1].context_window)

        # Empty-model provider in web wins over nothing if desktop also lacked models, and is dropped.
        self._write_profile(
            "desktop", "- id: llm-pi-ai\n  config:\n    providers:\n      empty-only:\n        apiKeyEnv: X_KEY\n")
        providers_after = {p.vibe_provider_id: p for p in dsh_profiles.discover_dsh_providers()}
        self.assertNotIn("dsh_empty_only", providers_after)
        self.assertEqual(providers_after["dsh_opencode_api"].models, ()) if False else None
        self.assertNotIn("dsh_opencode_api", providers_after)

    def test_overlay_generation_strips_literal_apikey_and_preserves_js_expressions(self) -> None:
        self._write_profile("desktop", _DESKTOP_PATCH)
        self._write_profile("headless", _HEADLESS_PATCH)
        providers = {p.vibe_provider_id: p for p in dsh_profiles.discover_dsh_providers()}

        qianwen_patch = dsh_profiles.ensure_dsh_overlay_patch(providers["dsh_qianwen"])
        text = qianwen_patch.read_text(encoding="utf-8")
        self.assertIn("- id: credentials", text)
        self.assertIn("qianwen:", text)
        self.assertIn("qwen3.8-max", text)
        self.assertNotIn("sk-secret-must-be-stripped", text)
        self.assertNotIn("apiKey:", text)
        self.assertIn("apiKeyEnv: QIANWEN_API_KEY", text)

        for pid, expression in (("dsh_opencode", "!!js process.env.OPENCODE_SESSION_ID"), ("dsh_custom_js", "x-sig: !!js |")):
            overlay = dsh_profiles.ensure_dsh_overlay_patch(providers[pid])
            self.assertIn(expression, overlay.read_text(encoding="utf-8"))

    def test_env_isolation_disables_or_redirects_discovery(self) -> None:
        self._write_profile("desktop", _DESKTOP_PATCH)
        self.assertTrue(len(dsh_profiles.discover_dsh_providers()) > 0)

        with patch.dict(os.environ, {"VIBEBATON_DSH_HOME": ""}):
            self.assertIsNone(dsh_profiles.resolve_dsh_home())
            self.assertEqual(dsh_profiles.discover_dsh_providers(), [])

        other_creds = self.root / "isolated" / ".credentials.yaml"
        with patch.dict(os.environ, {"VIBEBATON_DSH_CREDENTIALS": str(other_creds)}):
            os.environ.pop("VIBEBATON_DSH_HOME", None)
            self.assertEqual(dsh_profiles.resolve_dsh_home(), other_creds.parent)
            self.assertEqual(dsh_profiles.discover_dsh_providers(), [])

    def test_load_config_credentials_registry_catalog_runner_and_rfc_format(self) -> None:
        self._write_profile("desktop", _DESKTOP_PATCH)
        # Official account + official API + llm-pi-ai channels
        self._write_credentials(
            self.dsh_home / ".credentials.yaml",
            f"{_ACCOUNT_RECORD}refs:\n  QIANWEN_API_KEY: local\n  OPENCODE_API_KEY: local\n  DEEPSEEK_API_KEY: local\n",
        )
        # Verify builtin account and deepseek API overlays
        discovered_map = {p.vibe_provider_id: p for p in dsh_profiles.discover_dsh_providers()}
        self.assertIn("dsh_account", discovered_map)
        self.assertIn("dsh_deepseek", discovered_map)
        account_patch = dsh_profiles.ensure_dsh_overlay_patch(discovered_map["dsh_account"]).read_text(encoding="utf-8")
        self.assertIn("- id: authorization", account_patch)
        self.assertIn("- id: deepseek-account", account_patch)
        self.assertIn("provider: deepseek-account", account_patch)
        self.assertNotIn("llm-pi-ai", account_patch)
        deepseek_patch = dsh_profiles.ensure_dsh_overlay_patch(discovered_map["dsh_deepseek"]).read_text(encoding="utf-8")
        self.assertIn("- id: credentials", deepseek_patch)
        self.assertIn("provider: deepseek-official", deepseek_patch)
        self.assertNotIn("llm-pi-ai", deepseek_patch)

        # Strip dsh_deepseek from baton.toml to confirm auto-injection when profiles exist
        example_lines = (Path(__file__).resolve().parents[1] / "baton.example.toml").read_text(encoding="utf-8")
        without_dsh_deepseek = example_lines.replace("[providers.dsh_deepseek]", "[providers.dsh_deepseek_unused]")
        baton_toml = self.root / "baton.toml"
        baton_toml.write_text(without_dsh_deepseek, encoding="utf-8")
        cfg = config.load_config(baton_toml)

        # Injected channels + upgraded dsh_opencode patch command
        for pid in ("dsh_account", "dsh_deepseek", "dsh_qianwen", "dsh_opencode"):
            self.assertIn(pid, cfg.providers)
            self.assertIn(f"{pid}.patch.yml", " ".join(cfg.providers[pid].command))
        self.assertIn("dsh_opencode_api", cfg.providers)
        self.assertNotIn("dsh-headless-opencode-go.patch.yml", " ".join(cfg.providers["dsh_opencode"].command))

        # Credentials & lineup readiness
        self.assertIsNone(credentials.provider_required_keys("dsh_account"))
        self.assertEqual(credentials.provider_required_keys("dsh_qianwen"), ("QIANWEN_API_KEY",))
        self.assertTrue(credentials.is_dsh_credential_provider("dsh_qianwen"))
        self.assertTrue(credentials.is_dsh_credential_provider("dsh_deepseek"))
        refs = credentials.read_dsh_credential_refs()
        self.assertTrue(credentials.provider_keys_ready("dsh_account", set(), set()))
        self.assertTrue(credentials.provider_keys_ready("dsh_deepseek", set(), refs))
        self.assertTrue(credentials.provider_keys_ready("dsh_qianwen", set(), refs))
        self.assertFalse(credentials.provider_keys_ready("dsh_qianwen", set(), set()))

        scan = self._dsh_scan()
        ready = cli_registry.lineup_ready_providers(scan, cfg, refs)
        for pid in ("dsh_account", "dsh_deepseek", "dsh_opencode", "dsh_qianwen", "dsh_opencode_api"):
            self.assertIn(pid, ready)

        # Model catalog includes local models + per-provider efforts
        catalog_path = self.root / "catalog.json"
        catalog = model_catalog.get_model_catalog(cache_path=catalog_path)
        by_id = {m["id"]: m for m in catalog["models"]}
        self.assertIn("deepseek-flash", by_id)
        self.assertIn("dsh_account", by_id["deepseek-flash"]["providers"])
        self.assertIn("dsh_deepseek", by_id["deepseek-flash"]["providers"])
        self.assertIn("qwen3.8-max", by_id)
        self.assertEqual(by_id["qwen3.8-max"]["providers"], ["dsh_qianwen"])
        self.assertEqual(by_id["qwen3.8-max"]["provider_efforts"]["dsh_qianwen"], ["low", "medium", "high"])
        self.assertIn("glm-5.3", by_id)
        self.assertIn("dsh_opencode", by_id["glm-5.3"]["providers"])
        self.assertEqual(by_id["glm-5.3"]["provider_efforts"]["dsh_opencode"], [])

        # Effort check uses the generated overlay path in provider.command
        self.assertIsNone(cli_runner.dsh_effort_error(cfg.providers["dsh_qianwen"], "qwen3.8-max@medium"))
        err = cli_runner.dsh_effort_error(cfg.providers["dsh_qianwen"], "qwen3.8-max@ultra")
        self.assertIsNotNone(err)
        self.assertIn("qwen3.8-max", err or "")

        # The engine lets every channel write and review: each patch reads the model from the environment.
        for name, model, effort, refused in (("dsh_account", "deepseek-flash", "high", "medium"),
                                             ("dsh_deepseek", "deepseek-v4-pro", "max", "xhigh"),
                                             ("dsh_opencode", "deepseek-v4.1-flash", "max", "medium"),
                                             ("dsh_qianwen", "qwen3.8-max", "medium", "max")):
            with self.subTest(name):
                for level, allowed in ((effort, True), (refused, False)):
                    self.assertIs(allocation._writable_target(cfg, RepairTarget("bulk_worker", name, model, level)), allowed)
                    reviewer = panel_read_only_provider(cfg.providers[name], read_only_cli_flags(cfg.providers[name]))
                    error = cli_runner.review_template_error(reviewer, f"{model}@{level}", workdir=self.root, prompt="",
                                                             prompt_file=self.root, output_file=self.root)
                    self.assertIs(error is None, allowed, error)

        # A key kept only in the harness's own store is enough for the engine, as it is at launch.
        engine = SimpleNamespace(credentials_path=self.root / "none", _provider_is_billing_exhausted=lambda name: False,
                                 store=SimpleNamespace(get_provider_cooldown=lambda name: 0))
        seats = [SimpleNamespace(target=SimpleNamespace(provider=name)) for name in cfg.providers if name.startswith("dsh_")]
        self.assertEqual(set(RepairMixin._repair_provider_states(engine, cfg, seats).values()), {"ready"})

        # Read-only launcher supports discovered DSH channels
        ro_args = rfc_format._read_only_cli_args("dsh", "dsh_qianwen")
        self.assertIsNotNone(ro_args)
        self.assertIn("dsh_qianwen.patch.yml", " ".join(ro_args or ()))
        self.assertIn("read-only", ro_args or ())

        # Display names include localized channel displayName
        names = dsh_profiles.discovered_dsh_display_names()
        self.assertEqual(names["dsh_qianwen"], "DeepSeek Harness · 千问AI平台")
        self.assertEqual(names["dsh_opencode"], "DeepSeek Harness · OpenCode Go")

    def test_discovery_cache_avoids_rereading_credentials_on_hit(self) -> None:
        self._write_profile("desktop", _DESKTOP_PATCH)
        self._write_credentials(self.dsh_home / ".credentials.yaml")
        with patch.object(
            dsh_profiles,
            "read_dsh_credential_records",
            wraps=dsh_profiles.read_dsh_credential_records,
        ) as read_mock:
            first = dsh_profiles.discover_dsh_providers()
            second = dsh_profiles.discover_dsh_providers()
        self.assertEqual([p.vibe_provider_id for p in first], [p.vibe_provider_id for p in second])
        self.assertIn("dsh_account", [p.vibe_provider_id for p in first])
        self.assertEqual(read_mock.call_count, 1)

    def test_custom_credentials_filename_honored_by_discovery(self) -> None:
        custom_dir = self.root / "custom-dsh"
        custom_dir.mkdir(parents=True)
        custom_creds = custom_dir / "custom-creds.yaml"
        self._write_credentials(custom_creds)
        with patch.dict(os.environ, {"VIBEBATON_DSH_CREDENTIALS": str(custom_creds)}):
            os.environ.pop("VIBEBATON_DSH_HOME", None)
            providers = dsh_profiles.discover_dsh_providers(None)
        self.assertEqual([p.vibe_provider_id for p in providers], ["dsh_account"])

    def test_creating_empty_profiles_dir_invalidates_discovery_cache(self) -> None:
        fresh_home = self.root / "fresh-dsh"
        fresh_home.mkdir(parents=True)
        self._write_credentials(fresh_home / ".credentials.yaml")
        before = [p.vibe_provider_id for p in dsh_profiles.discover_dsh_providers(fresh_home)]
        self.assertEqual(before, ["dsh_account"])

        (fresh_home / "profiles").mkdir()
        after = [p.vibe_provider_id for p in dsh_profiles.discover_dsh_providers(fresh_home)]
        self.assertEqual(after, ["dsh_account", "dsh_deepseek"])

    def test_one_scan_response_reads_once_and_the_next_one_sees_changes(self) -> None:
        cfg = config.parse_config_dict({
            "providers": {name: {"command": ["dsh"]} for name in ("dsh_qianwen", "dsh_custom_js")},
            "roles": {"bulk_worker": {"provider": "dsh_qianwen", "model": "qwen3.8-max"}},
        })
        registry_path = self.root / "registry.json"
        registry = cli_registry.load_cli_registry()
        updated = {**registry, "prereqs": []}
        discover = dsh_profiles.discover_dsh_providers

        def discover_then_switch(*home: Path | None) -> list[dsh_profiles.DshLocalProvider]:
            found = discover(*home)
            registry_path.write_text(json.dumps(updated), encoding="utf-8")
            self._write_profile("desktop", _HEADLESS_PATCH)
            return found

        self.addCleanup(cli_registry.invalidate_scan_cache)
        for installed in ({"node", "dsh"}, {"node"}):
            registry_path.write_text(json.dumps(registry), encoding="utf-8")
            self._write_profile("desktop", _DESKTOP_PATCH)
            refs = self.dsh_home / ".credentials.yaml"
            refs.unlink(missing_ok=True)
            cli_registry.invalidate_scan_cache()
            for phase in ("cold", "warm", "new_refs", "force"):
                provider, key = ("dsh_qianwen", "QIANWEN_API_KEY") if phase == "cold" else ("dsh_custom_js", "CUSTOM_API_KEY")
                if phase == "new_refs":
                    self._write_credentials(refs, "refs:\n  CUSTOM_API_KEY: local\n")
                prepared = web_server._PreparedCliRegistryScan(self.root, cfg, self.root / "credentials.json", phase == "force")
                with (
                    self.subTest(installed=installed, phase=phase), fake_cli_env(installed=installed) as fakes,
                    patch.object(cli_registry, "REGISTRY_PATH", registry_path),
                    patch.object(cli_registry, "load_cli_registry", wraps=cli_registry.load_cli_registry) as load,
                    patch.object(dsh_profiles, "dsh_profiles_revision", wraps=dsh_profiles.dsh_profiles_revision) as walk,
                    patch.object(dsh_profiles, "discover_dsh_providers", side_effect=discover_then_switch) as find,
                ):
                    body = web_server._run_cli_registry_scan(prepared)[1]
                    self.assertEqual((load.call_count, find.call_count, walk.call_count), (1, 1, 1))
                    self.assertEqual(bool(body["prereqs"]), phase == "cold")
                    self.assertEqual(fakes["refresh_path"].called, prepared.force)
                    self.assertEqual(fakes["run"].called, "dsh" in installed and phase in ("cold", "force"))
                    self.assertEqual({"dsh_qianwen", "dsh_custom_js"} & set(body["provider_display_names"]), {provider})
                    ready = "dsh" in installed and refs.exists()
                    self.assertEqual(body["lineup"]["providers_ready"], [provider] if ready else [])
                    self.assertEqual(body["lineup"]["roles"], {"bulk_worker": provider} if ready else {})
                    needed = next(entry["keys_needed"] for entry in body["scan"]["drivers"] if entry["id"] == "dsh")
                    self.assertEqual(needed, ["DEEPSEEK_API_KEY", key] if "dsh" in installed and not ready else [])
                    self.assertEqual(key in body["lineup"]["notes_en"], bool(needed))

    def test_an_empty_snapshot_is_used_and_never_read_again(self) -> None:
        cfg = config.parse_config_dict({"providers": {"dsh_qianwen": {"command": ["dsh"]}}})
        self._write_profile("desktop", _DESKTOP_PATCH.replace("OPENCODE_API_KEY", "ALTERNATE_KEY"))
        self._write_profile("web", _WEB_PATCH_EMPTY_OPENCODE)
        drivers = cli_registry.drivers_by_id()
        found = {p.vibe_provider_id: p for p in dsh_profiles.discover_dsh_providers()}
        self.assertEqual(found["dsh_opencode"].api_key_env, "ALTERNATE_KEY")
        self.assertEqual(credentials.provider_required_keys("dsh_opencode", found), ("OPENCODE_API_KEY",))
        with (
            patch.object(cli_registry, "load_cli_registry", side_effect=AssertionError("registry read again")),
            patch.object(dsh_profiles, "discover_dsh_providers", side_effect=AssertionError("discovered again")),
        ):
            for known, status, needed in ((drivers, "ready", ["DEEPSEEK_API_KEY"]), (drivers, "missing", []), ({}, "ready", [])):
                facts, shared = (self._dsh_scan(status), cfg, ()), {"drivers": known, "discovered": {}}
                self.assertEqual(cli_registry.driver_keys_needed(*facts, **shared), {"dsh": needed})
                self.assertEqual(cli_registry.lineup_ready_providers(*facts, **shared), [])
                self.assertIs(cli_registry.build_recommended_lineup(*facts, **shared)["ready"], False)
            with patch.object(cli_registry, "lineup_ready_providers") as ready, \
                    patch.object(cli_registry, "driver_keys_needed") as keys_needed:
                cli_registry.build_recommended_lineup(*facts, **shared, ready=[], keys_needed={})
            self.assertEqual((ready.called, keys_needed.called), (False, False))
            self.assertIsNone(credentials.provider_required_keys("dsh_qianwen", {}))
            self.assertFalse(credentials.is_dsh_credential_provider("dsh_qianwen", {}))
            custom = {"local": found["dsh_qianwen"]}
            self.assertTrue(credentials.provider_keys_ready("local", (), ("QIANWEN_API_KEY",), discovered=custom))
            self.assertFalse(credentials.provider_keys_ready("local", (), discovered=custom))
            self.assertNotIn("dsh_qianwen", dsh_profiles.discovered_dsh_display_names(discovered={}))

    def test_provider_hints_reports_missing_key_for_discovered_dsh_provider(self) -> None:
        self._write_profile("desktop", _DESKTOP_PATCH)
        self._write_credentials(self.dsh_home / ".credentials.yaml", "refs:\n  QIANWEN_API_KEY: secret\n")
        cfg = config.parse_config_dict({"providers": {"dsh_qianwen": {"command": ["dsh"]}}})
        scan = self._dsh_scan()
        snapshot = workflow_recommend.ReadinessSnapshot(providers=(
            workflow_recommend.ProviderReadiness("dsh_qianwen", "cli", True, False),
        ))
        missing_hint = workflow_recommend.provider_hints(snapshot, scan, cfg, dsh_refs=())["dsh_qianwen"]
        self.assertTrue(missing_hint.installed)
        self.assertEqual(missing_hint.login_cmd, "dsh")
        self.assertEqual(missing_hint.api_key_env, "QIANWEN_API_KEY")

        ready_hint = workflow_recommend.provider_hints(snapshot, scan, cfg, dsh_refs=("QIANWEN_API_KEY",))["dsh_qianwen"]
        self.assertTrue(ready_hint.installed)
        self.assertIsNone(ready_hint.api_key_env)

    def test_overlay_escapes_backslash_quote_model_id_in_js_literal(self) -> None:
        evil_id = r"foo\');process.exit(1);//"
        prov = dsh_profiles.DshLocalProvider(
            dsh_provider_id="custom",
            vibe_provider_id="dsh_custom",
            display_name="Custom",
            api_key_env="CUSTOM_API_KEY",
            models=(dsh_profiles.DshLocalModel(id=evil_id, name="Evil"),),
            source_profile="desktop",
            raw_provider_yaml="",
        )
        patch_path = dsh_profiles.ensure_dsh_overlay_patch(prov, cache_dir=self.overlay_dir)
        text = patch_path.read_text(encoding="utf-8")
        self.assertIn(
            'model: !!js (process.env.VIBEBATON_MODEL || "foo\\\\\');process.exit(1);//").split(\'@\')[0]',
            text,
        )
        self.assertEqual([p.name for p in self.overlay_dir.iterdir()], ["dsh_custom.patch.yml"])

    def test_extract_provider_fields_strips_nested_apikey_and_auth_headers(self) -> None:
        patch_text = """\
- id: llm-pi-ai
  config:
    providers:
      secret-chan:
        displayName: Secret Channel
        apiKeyEnv: SECRET_API_KEY
        options:
          apiKey: sk-nested-camel
          api_key: sk-nested-snake
          timeout: 30
        headers:
          Authorization: Bearer top-secret-token
          X-API-Key: sk-header-secret
          x-goog-api-key: AIza-secret
          x-safe-header: keep-me
        models:
          - id: m1
            name: Model One
"""
        providers = dsh_profiles.parse_dsh_cordis_patch(patch_text, source_profile="desktop")
        self.assertEqual(len(providers), 1)
        raw = providers[0].raw_provider_yaml
        for secret in ("sk-nested-camel", "sk-nested-snake", "top-secret-token", "sk-header-secret", "AIza-secret"):
            self.assertNotIn(secret, raw)
        self.assertIn("apiKeyEnv: SECRET_API_KEY", raw)
        self.assertIn("timeout: 30", raw)
        self.assertIn("x-safe-header: keep-me", raw)

    def test_discovery_cache_is_bounded_lru(self) -> None:
        with dsh_profiles._DISCOVERY_LOCK:
            dsh_profiles._DISCOVERY_CACHE.clear()
        total = dsh_profiles._DISCOVERY_CACHE_MAX + 5
        for idx in range(total):
            home = self.root / f"lru-home-{idx}"
            (home / "profiles").mkdir(parents=True)
            dsh_profiles.discover_dsh_providers(home)
        with dsh_profiles._DISCOVERY_LOCK:
            self.assertEqual(len(dsh_profiles._DISCOVERY_CACHE), dsh_profiles._DISCOVERY_CACHE_MAX)
            cached_homes = [key[0] for key in dsh_profiles._DISCOVERY_CACHE]
        self.assertNotIn(str(self.root / "lru-home-0"), cached_homes)
        self.assertIn(str(self.root / f"lru-home-{total - 1}"), cached_homes)


if __name__ == "__main__":
    unittest.main()

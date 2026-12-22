"""Phase 30 M1: the dsh_deepseek provider, key delivery, catalog and key-aware readiness.

Covers acceptance items 1 and 2 of the Phase 30 RFC. No test reads the real ``~/.dsh/.credentials.yaml``
(``VIBEBATON_DSH_CREDENTIALS`` always points at a temporary path) or calls a model.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from vibebaton import assistant_cli, cli_registry, credentials, model_catalog, rfc_format, web_server
from vibebaton.cli_runner import CLIResult, invoke_provider
from vibebaton.config import HotReloadConfig, ProviderConfig
from vibebaton.workflow_recommend import (
    RoleReadiness,
    build_readiness_snapshot,
    evaluate_role_readiness,
    format_role_readiness_hint,
    provider_hints,
    validate_launch_selection,
)

from tests.test_cli_registry import fake_cli_env

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_CONFIG = ROOT / "baton.example.toml"
DEEPSEEK_PATCH = "dsh-headless-deepseek.patch.yml"
DEEPSEEK_VALUE = "sk-deepseek-test-value-0123456789"
OPENCODE_VALUE = "sk-opencode-test-value-0123456789"
MEASURED_EFFORTS = ["low", "high", "max"]
DSH_KEYS = ("OPENCODE_API_KEY", "DEEPSEEK_API_KEY")

# Lineups the code produced before Phase 30 for the same hosts (baton.example.toml roles, bundled catalog).
_CLAUDE_CODEX_ROLES = {
    "brainstorm_and_final_gate": "claude_sub", "tactical_planner": "claude_sub", "milestone_reviewer": "claude_sub",
    "micro_orchestrator": "codex_sub", "critical_executor": "codex_sub",
}
BEFORE_NO_DSH = {
    "default": {
        "budget": "balanced",
        "roles": {**_CLAUDE_CODEX_ROLES, "bulk_worker": "claude_sub"},
        "model_overrides": {
            "brainstorm_and_final_gate": "claude_sub:claude-fable-5-2@medium",
            "tactical_planner": "claude_sub:claude-opus-5-5@medium",
            "milestone_reviewer": "claude_sub:claude-opus-5-5@medium",
            "micro_orchestrator": "codex_sub:gpt-6.2-sol@high",
            "critical_executor": "codex_sub:gpt-6.2-sol@high",
            "bulk_worker": "claude_sub:claude-haiku-5-5@high",
        },
    },
    "registry": {**_CLAUDE_CODEX_ROLES, "bulk_worker": "codex_sub"},
}
BEFORE_WITH_DSH = {
    "default": {
        "budget": "balanced",
        "roles": {**_CLAUDE_CODEX_ROLES, "bulk_worker": "dsh_opencode"},
        "model_overrides": {
            **BEFORE_NO_DSH["default"]["model_overrides"],
            "bulk_worker": "dsh_opencode:deepseek-v4.1-flash@max",
        },
    },
    "registry": {**_CLAUDE_CODEX_ROLES, "bulk_worker": "dsh_opencode"},
}
_ROLES = tuple(BEFORE_WITH_DSH["registry"])
BEFORE_DSH_ONLY = {
    "default": {
        "budget": "balanced",
        "roles": dict.fromkeys(_ROLES, "dsh_opencode"),
        "model_overrides": {
            "brainstorm_and_final_gate": "dsh_opencode:deepseek-v4.1-flash@low",
            "tactical_planner": "dsh_opencode:deepseek-v4-pro@high",
            "milestone_reviewer": "dsh_opencode:deepseek-v4-pro@high",
            "micro_orchestrator": "dsh_opencode:deepseek-v4-pro@max",
            "critical_executor": "dsh_opencode:deepseek-v4-pro@max",
            "bulk_worker": "dsh_opencode:deepseek-v4.1-flash@max",
        },
    },
    "registry": dict.fromkeys(_ROLES, "dsh_opencode"),
}


def _example_config():
    return HotReloadConfig(EXAMPLE_CONFIG).current


def _scan(statuses: dict[str, str], keys: tuple[str, ...] = ()) -> dict[str, Any]:
    drivers = []
    for driver in cli_registry.load_cli_registry()["drivers"]:
        status = statuses.get(driver["id"], "missing")
        installed = status in ("ready", "installed_unauthenticated")
        drivers.append({
            "id": driver["id"], "status": status,
            "binary_path": f"C:/fake/{driver['binary']}.cmd" if installed else None,
            "version": "1" if installed else None,
            "prereq_missing": list(driver["prereq"]) if status == "prereq_missing" else [],
            "reason_en": "", "reason_zh": "",
        })
    return {"drivers": drivers, "http_api_keys_present": sorted(keys), "scanned_at": 1.0}


class _IsolatedCase(unittest.TestCase):
    """No supported key in the environment; a temporary credentials store; no DSH credential file."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.credentials_path = self.directory / "studio" / "credentials.json"
        self.enterContext(patch.dict(os.environ))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)
        self.dsh_credentials = self.directory / "dsh" / ".credentials.yaml"
        os.environ["VIBEBATON_DSH_CREDENTIALS"] = str(self.dsh_credentials)
        cli_registry.invalidate_scan_cache()
        self.addCleanup(cli_registry.invalidate_scan_cache)

    def save(self, **values: str) -> None:
        credentials.save_credentials(values, self.credentials_path)

    def write_refs(self, *names: str) -> None:
        self.dsh_credentials.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(f"  {name}:\n    source: keychain\n" for name in names)
        self.dsh_credentials.write_text(f"version: 1\nrefs:\n{body}", encoding="utf-8")


class ProviderDefinitionTests(unittest.TestCase):
    def test_example_config_defines_dsh_deepseek_like_dsh_opencode_with_its_own_patch(self) -> None:
        providers = _example_config().providers
        deepseek, opencode = providers["dsh_deepseek"], providers["dsh_opencode"]
        self.assertEqual(deepseek.command, [
            "dsh", "--profile", "headless", "--patch", "{package_root}/presets/" + DEEPSEEK_PATCH, "--json",
            "--permission-mode", "workspace-write", "--approval-policy", "never", "-",
        ])
        ignored = {"name", "command"}
        self.assertEqual(
            {k: v for k, v in dataclasses.asdict(deepseek).items() if k not in ignored},
            {k: v for k, v in dataclasses.asdict(opencode).items() if k not in ignored},
        )
        patch_file = ROOT / "presets" / DEEPSEEK_PATCH
        self.assertTrue(patch_file.is_file())
        text = patch_file.read_text(encoding="utf-8")
        self.assertIn("id: agent-default-model", text)
        self.assertIn("provider: deepseek-official", text)
        self.assertNotIn("id: credentials", text)  # the key only comes from the environment

    def test_registry_lists_both_dsh_providers_existing_one_first(self) -> None:
        drivers = {driver["id"]: driver for driver in cli_registry.load_cli_registry()["drivers"]}
        self.assertEqual(drivers["dsh"]["provider_ids"], ["dsh_opencode", "dsh_deepseek"])
        self.assertEqual(drivers["dsh"]["env_keys"], ["OPENCODE_API_KEY", "DEEPSEEK_API_KEY"])
        self.assertIn("dsh-headless-opencode-go.patch.yml", " ".join(drivers["dsh"]["command_template"]))
        self.assertEqual(drivers["opencode"]["provider_ids"], ["opencode_cli"])


class KeyDeliveryTests(_IsolatedCase):
    def invoke(
        self, name: str, *, extra_env: dict[str, str] | None = None, provider_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        seen: dict[str, Any] = {}

        async def executor(provider, **kwargs):
            seen.update(kwargs)
            return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0.0, command=[])

        provider = ProviderConfig(name=name, command=["dsh", "-"], env=dict(provider_env or {}))
        asyncio.run(invoke_provider(
            provider, prompt="hi", model="deepseek-flash@high", effort=None, output_file=self.directory / "o.json",
            cwd=self.directory, credentials_path=self.credentials_path, cli_executor=executor,
            prompt_file=self.directory / "p.md", extra_env={"VIBEBATON_ROLE": "x", **(extra_env or {})},
        ))
        return seen["extra_env"]

    def test_no_home_directory_means_no_key_and_the_call_still_runs(self) -> None:
        # Path.home() raises RuntimeError when no home directory can be determined.
        with patch.object(credentials, "default_credentials_path", side_effect=RuntimeError("no home")):
            self.assertEqual(self.invoke("dsh_deepseek"), {"VIBEBATON_ROLE": "x"})

    def test_a_legacy_executor_without_extra_env_gets_no_key_and_is_still_called(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        calls: list[dict[str, Any]] = []

        async def legacy(provider, *, prompt, model, output_file, workdir, prompt_file):
            calls.append({"model": model, "prompt_file": prompt_file})
            return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0.0, command=[])

        result = asyncio.run(invoke_provider(
            ProviderConfig(name="dsh_deepseek", command=["dsh", "-"]), prompt="hi", model="deepseek-flash@high",
            effort=None, output_file=self.directory / "o.json", cwd=self.directory,
            credentials_path=self.credentials_path, cli_executor=legacy, prompt_file=self.directory / "p.md",
        ))
        self.assertEqual(result.status, "ok")
        self.assertEqual(calls, [{"model": "deepseek-flash@high", "prompt_file": self.directory / "p.md"}])

    def test_a_key_set_in_the_provider_env_is_not_injected(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        self.assertEqual(self.invoke("dsh_deepseek", provider_env={"DEEPSEEK_API_KEY": "from-config"}),
                         {"VIBEBATON_ROLE": "x"})
        # An empty value in the provider env supplies nothing.
        self.assertEqual(self.invoke("dsh_deepseek", provider_env={"DEEPSEEK_API_KEY": ""})["DEEPSEEK_API_KEY"],
                         DEEPSEEK_VALUE)

    def test_locally_saved_deepseek_key_is_injected(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        self.assertEqual(self.invoke("dsh_deepseek"), {"DEEPSEEK_API_KEY": DEEPSEEK_VALUE, "VIBEBATON_ROLE": "x"})

    def test_caller_extra_env_wins_over_the_injected_key(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        env = self.invoke("dsh_deepseek", extra_env={"DEEPSEEK_API_KEY": "from-caller"})
        self.assertEqual(env["DEEPSEEK_API_KEY"], "from-caller")

    def test_a_key_already_in_the_environment_is_not_injected(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        os.environ["DEEPSEEK_API_KEY"] = "from-environment"
        self.assertEqual(self.invoke("dsh_deepseek"), {"VIBEBATON_ROLE": "x"})

    def test_an_unreadable_store_means_no_key_and_the_call_still_runs(self) -> None:
        self.credentials_path.parent.mkdir(parents=True)
        self.credentials_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.invoke("dsh_deepseek"), {"VIBEBATON_ROLE": "x"})

    def test_dsh_opencode_environment_unchanged_when_the_key_is_in_env_or_refs(self) -> None:
        self.save(OPENCODE_API_KEY=OPENCODE_VALUE)
        os.environ["OPENCODE_API_KEY"] = "from-environment"
        self.assertEqual(self.invoke("dsh_opencode"), {"VIBEBATON_ROLE": "x"})
        del os.environ["OPENCODE_API_KEY"]
        self.write_refs("OPENCODE_API_KEY")
        self.assertEqual(self.invoke("dsh_opencode"), {"VIBEBATON_ROLE": "x"})

    def test_dsh_opencode_gets_the_key_only_saved_in_studio(self) -> None:
        self.save(OPENCODE_API_KEY=OPENCODE_VALUE)
        self.write_refs("DEEPSEEK_API_KEY")  # a refs entry for another key does not count
        self.assertEqual(self.invoke("dsh_opencode"), {"OPENCODE_API_KEY": OPENCODE_VALUE, "VIBEBATON_ROLE": "x"})

    def test_refs_do_not_stop_injection_for_a_provider_without_dsh_credentials(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        self.write_refs("DEEPSEEK_API_KEY")
        self.assertEqual(self.invoke("dsh_deepseek")["DEEPSEEK_API_KEY"], DEEPSEEK_VALUE)

    def test_a_real_child_process_receives_the_key_and_the_model_spec(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        report = self.directory / "child_env.json"
        script = self.directory / "fake_dsh.py"
        script.write_text(
            "import json, os, sys\n"
            "sys.stdin.read()\n"
            "keys = ('DEEPSEEK_API_KEY', 'VIBEBATON_MODEL', 'VIBEBATON_PROVIDER')\n"
            "json.dump({k: os.environ.get(k) for k in keys}, open(sys.argv[1], 'w', encoding='utf-8'))\n",
            encoding="utf-8",
        )
        provider = dataclasses.replace(
            _example_config().providers["dsh_deepseek"], command=[sys.executable, str(script), str(report)],
        )
        asyncio.run(invoke_provider(
            provider, prompt="hi", model="deepseek-v4-pro@high", effort=None,
            output_file=self.directory / "out.json", cwd=self.directory, credentials_path=self.credentials_path,
            prompt_file=self.directory / "prompt.md",
        ))
        self.assertEqual(json.loads(report.read_text(encoding="utf-8")), {
            "DEEPSEEK_API_KEY": DEEPSEEK_VALUE, "VIBEBATON_MODEL": "deepseek-v4-pro@high",
            "VIBEBATON_PROVIDER": "dsh_deepseek",
        })
        # A key configured in the provider's env reaches the child; the saved one does not override it.
        asyncio.run(invoke_provider(
            dataclasses.replace(provider, env={"DEEPSEEK_API_KEY": "from-config"}), prompt="hi",
            model="deepseek-v4-pro@high", effort=None, output_file=self.directory / "out.json", cwd=self.directory,
            credentials_path=self.credentials_path, prompt_file=self.directory / "prompt.md",
        ))
        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["DEEPSEEK_API_KEY"], "from-config")


class ReadOnlyLauncherTests(unittest.TestCase):
    def provider(self, name: str) -> ProviderConfig:
        return ProviderConfig(name=name, command=["dsh", "--profile", "headless", "-"])

    def test_each_dsh_provider_loads_its_own_patch_read_only(self) -> None:
        for name, patch_file in (("dsh_opencode", model_catalog.DSH_PATCH_FILE), ("dsh_deepseek", DEEPSEEK_PATCH)):
            with self.subTest(provider=name):
                args = rfc_format._read_only_cli_args("dsh", name)
                self.assertIsNotNone(args)
                self.assertIn("{package_root}/presets/" + patch_file, args)
                self.assertEqual(args[args.index("--permission-mode") + 1], "read-only")
                read_only, tool = assistant_cli._read_only_provider(self.provider(name))
                self.assertEqual((read_only.command, tool), (["dsh", *args], "dsh"))
        self.assertEqual(rfc_format._read_only_cli_args("dsh", "dsh_opencode"), rfc_format._READ_ONLY_CLI_ARGS["dsh"])

    def test_rfc_formatting_sends_the_deepseek_patch(self) -> None:
        sent: list[ProviderConfig] = []

        def fake_invoke(cfg, provider, model, prompt, **kwargs):
            sent.append(provider)
            return model, "# RFC"

        with patch.object(rfc_format, "_invoke", side_effect=fake_invoke):
            rfc_format.dispatch_read_only(
                _example_config(), provider=self.provider("dsh_deepseek"), model="deepseek-flash@high",
                prompt="x", fallback=[], allow_workspace_write=False,
            )
        self.assertIn("{package_root}/presets/" + DEEPSEEK_PATCH, sent[0].command)
        self.assertIn("read-only", sent[0].command)

    def test_other_dsh_provider_names_are_refused(self) -> None:
        self.assertIsNone(rfc_format._read_only_cli_args("dsh", "dsh_custom"))
        with self.assertRaises(ValueError):
            assistant_cli._read_only_provider(self.provider("dsh_custom"))
        with patch.object(rfc_format, "_invoke") as invoke, self.assertRaises(rfc_format.RfcFormatDispatchError):
            rfc_format.dispatch_read_only(
                _example_config(), provider=self.provider("dsh_custom"), model="m", prompt="x", fallback=[],
                allow_workspace_write=False,
            )
        invoke.assert_not_called()


class CatalogTests(_IsolatedCase):
    def test_vendor_probe_env_reads_locally_saved_keys_and_prefers_the_environment(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE, OPENCODE_API_KEY=OPENCODE_VALUE)
        os.environ["OPENCODE_API_KEY"] = "from-environment"
        env = model_catalog._vendor_probe_env(None, self.credentials_path)
        self.assertEqual(env["DEEPSEEK_API_KEY"], DEEPSEEK_VALUE)
        self.assertEqual(env["OPENCODE_API_KEY"], "from-environment")

    def test_dsh_deepseek_offers_exactly_the_two_official_models_with_measured_efforts(self) -> None:
        resolved = model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)
        official = [entry for entry in resolved if "dsh_deepseek" in entry["providers"]]
        self.assertEqual([entry["id"] for entry in official], ["deepseek-v4-pro", "deepseek-flash"])
        by_id = {entry["id"]: entry for entry in official}
        self.assertEqual((by_id["deepseek-flash"]["status"], by_id["deepseek-flash"]["cost_tier"]), ("latest", "eco"))
        self.assertLess(by_id["deepseek-v4-pro"]["rank"], by_id["deepseek-flash"]["rank"])
        for entry in official:
            with self.subTest(model=entry["id"]):
                self.assertEqual(entry["provider_efforts"]["dsh_deepseek"], MEASURED_EFFORTS)
                self.assertEqual(entry["effort_sources"]["dsh_deepseek"], "cli_models")
                self.assertIn(entry["provider_defaults"]["dsh_deepseek"], MEASURED_EFFORTS)
        bundled_ids = {entry["id"] for entry in model_catalog.BUNDLED_MODELS}
        self.assertFalse({"deepseek-v4-flash", "deepseek-reasoner", "deepseek-chat"} & bundled_ids)
        # The OpenCode channel keeps its own models and the efforts of its patch file.
        opencode = [entry["id"] for entry in resolved if "dsh_opencode" in entry["providers"]]
        self.assertEqual(opencode, ["deepseek-v4.1-flash", "deepseek-v4-pro"])

    def test_recommendations_for_dsh_deepseek_are_normalized_and_measured(self) -> None:
        resolved = model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)
        found = []
        for tier, recommendations in model_catalog.TIER_RECOMMENDATIONS.items():
            for rec in recommendations:
                if "dsh_deepseek" in rec["providers"]:
                    found.append((tier, rec["model"], rec["effort"]))
                    normalized = model_catalog.normalize_spec("dsh_deepseek", rec["model"], rec["effort"], resolved)
                    self.assertEqual(normalized["reason"], "ok")
                    self.assertEqual(normalized["spec"], f"dsh_deepseek:{rec['model']}@{rec['effort']}")
                    self.assertIn(rec["effort"], MEASURED_EFFORTS)
        self.assertEqual(found, [("L3", "deepseek-flash", "max")])

    def test_dsh_deepseek_alone_fills_every_tier_with_legal_specs(self) -> None:
        resolved = model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)
        expected = {
            "L0": ("deepseek-v4-pro", "high"), "L1": ("deepseek-v4-pro", "high"),
            "L2": ("deepseek-v4-pro", "max"), "L3": ("deepseek-flash", "max"),
        }
        for tier, (model, effort) in expected.items():
            with self.subTest(tier=tier):
                pick = model_catalog.recommend_role_assignment("x", ["dsh_deepseek"], resolved, tier=tier)
                self.assertEqual(pick, {"provider": "dsh_deepseek", "model": model, "effort": effort})

    def test_fallback_effort_table_leaves_dsh_opencode_unchanged(self) -> None:
        resolved = model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)
        pick = model_catalog.recommend_role_assignment("x", ["dsh_opencode"], resolved, tier="L0")
        self.assertEqual(pick, {"provider": "dsh_opencode", "model": "deepseek-v4.1-flash", "effort": "low"})


class KeyRuleTests(_IsolatedCase):
    def test_provider_keys_ready_rules(self) -> None:
        ready = credentials.provider_keys_ready
        self.assertTrue(ready("claude_sub", set()))  # not in PROVIDER_KEY_MAP
        self.assertTrue(ready("dsh_deepseek", {"DEEPSEEK_API_KEY"}))
        self.assertFalse(ready("dsh_deepseek", {"OPENCODE_API_KEY"}))
        self.assertFalse(ready("dsh_deepseek", set(), {"DEEPSEEK_API_KEY"}))  # no DSH credential store
        self.assertTrue(ready("dsh_opencode", set(), {"OPENCODE_API_KEY"}))
        self.assertFalse(ready("dsh_opencode", set(), {"DEEPSEEK_API_KEY"}))
        self.assertEqual(credentials.DSH_CREDENTIAL_PROVIDERS, frozenset({"dsh_opencode"}))
        # A non-empty value in the provider's configured env counts as well.
        self.assertTrue(ready("dsh_deepseek", set(), (), {"DEEPSEEK_API_KEY": "x"}))
        self.assertFalse(ready("dsh_deepseek", set(), (), {"DEEPSEEK_API_KEY": ""}))
        self.assertFalse(ready("dsh_deepseek", set(), (), {"OPENCODE_API_KEY": "x"}))

    def write_dsh_credentials(self, text: str, encoding: str = "utf-8") -> frozenset[str]:
        self.dsh_credentials.parent.mkdir(parents=True, exist_ok=True)
        self.dsh_credentials.write_bytes(text.encode(encoding))
        return credentials.read_dsh_credential_refs()

    def test_refs_reader_skips_a_utf8_bom(self) -> None:
        self.assertEqual(self.write_dsh_credentials("refs:\n  OPENCODE_API_KEY: x\n", "utf-8-sig"),
                         frozenset({"OPENCODE_API_KEY"}))

    def test_refs_reader_reads_only_a_top_level_refs_block(self) -> None:
        self.assertEqual(self.write_dsh_credentials(
            "profiles:\n  work:\n    refs:\n      OPENCODE_API_KEY: x\n"
            "refs:\n  DEEPSEEK_API_KEY: x\n"
        ), frozenset({"DEEPSEEK_API_KEY"}))

    def test_refs_reader_ignores_flow_style_and_utf16(self) -> None:
        self.assertEqual(self.write_dsh_credentials("refs: {OPENCODE_API_KEY: x}\n"), frozenset())
        self.assertEqual(self.write_dsh_credentials("refs:\n  OPENCODE_API_KEY: x\n", "utf-16"), frozenset())

    def test_refs_reader_lists_only_key_names_under_refs(self) -> None:
        self.dsh_credentials.parent.mkdir(parents=True)
        self.dsh_credentials.write_text(
            "version: 1\n"
            "# comment\n"
            "refs:\n"
            "  OPENCODE_API_KEY:\n"
            "    source: keychain\n"
            "    value: secret-value-never-read\n"
            "  'DEEPSEEK_API_KEY': env\n"
            "\n"
            "profiles:\n"
            "  NOT_A_REF: x\n",
            encoding="utf-8",
        )
        self.assertEqual(credentials.read_dsh_credential_refs(), frozenset(DSH_KEYS))

    def test_refs_reader_without_refs_section_or_file_is_empty(self) -> None:
        self.dsh_credentials.parent.mkdir(parents=True)
        self.dsh_credentials.write_text("version: 1\nprofiles:\n  OPENCODE_API_KEY: x\n", encoding="utf-8")
        self.assertEqual(credentials.read_dsh_credential_refs(), frozenset())
        self.assertEqual(credentials.read_dsh_credential_refs(self.directory / "missing.yaml"), frozenset())

    def test_refs_path_order_is_argument_then_environment_then_home(self) -> None:
        def refs_file(directory: Path, name: str) -> Path:
            path = directory / ".dsh" / ".credentials.yaml"
            path.parent.mkdir(parents=True)
            path.write_text(f"refs:\n  {name}: x\n", encoding="utf-8")
            return path

        home = self.directory / "home"
        refs_file(home, "HOME_KEY")
        from_env = refs_file(self.directory / "env", "ENV_KEY")
        from_arg = refs_file(self.directory / "arg", "ARG_KEY")
        os.environ["VIBEBATON_DSH_CREDENTIALS"] = str(from_env)
        with patch.object(Path, "home", return_value=home):
            self.assertEqual(credentials.read_dsh_credential_refs(from_arg), frozenset({"ARG_KEY"}))
            self.assertEqual(credentials.read_dsh_credential_refs(), frozenset({"ENV_KEY"}))
            del os.environ["VIBEBATON_DSH_CREDENTIALS"]
            self.assertEqual(credentials.read_dsh_credential_refs(), frozenset({"HOME_KEY"}))


class ReadinessAndLaunchTests(_IsolatedCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        self.cfg = _example_config()

    def scan_response(self) -> dict[str, Any]:
        prepared = web_server._PreparedCliRegistryScan(self.repo, self.cfg, self.credentials_path)
        status, body = web_server._run_cli_registry_scan(prepared)
        self.assertEqual(status, 200)
        return body

    def keys_needed(self, body: dict[str, Any]) -> dict[str, list[str]]:
        return {entry["id"]: entry["keys_needed"] for entry in body["scan"]["drivers"]}

    def test_newcomer_with_only_a_saved_deepseek_key_and_dsh_is_ready_on_dsh_deepseek(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        with fake_cli_env(installed={"node", "dsh"}):
            body = self.scan_response()
            snapshot = build_readiness_snapshot(self.repo, self.cfg, self.credentials_path, scan_result=body["scan"])
        self.assertIs(body["lineup"]["ready"], True)
        self.assertEqual(set(body["lineup"]["roles"].values()), {"dsh_deepseek"})
        self.assertEqual(body["lineup"]["providers_ready"], ["dsh_deepseek"])
        self.assertEqual(self.keys_needed(body)["dsh"], [])
        self.assertNotIn(DEEPSEEK_VALUE, json.dumps(body))
        lineup = snapshot.default_lineup
        self.assertEqual(set(lineup["roles"].values()), {"dsh_deepseek"})
        for spec in lineup["model_overrides"].values():
            provider, _, model_spec = spec.partition(":")
            model, _, effort = model_spec.partition("@")
            self.assertEqual(provider, "dsh_deepseek")
            self.assertIn(model, ("deepseek-v4-pro", "deepseek-flash"))
            self.assertIn(effort, MEASURED_EFFORTS)
        self.assertEqual(lineup["model_overrides"]["bulk_worker"], "dsh_deepseek:deepseek-flash@max")
        validate_launch_selection("overnight", snapshot, lineup=lineup)
        # The launch preflight's role check passes too when every role carries its own model.
        hints = provider_hints(snapshot, body["scan"], self.cfg)
        self.assertEqual(evaluate_role_readiness(self.cfg, snapshot, hints, model_overrides=lineup["model_overrides"]),
                         RoleReadiness())
        self.assertNotIn(DEEPSEEK_VALUE, repr(snapshot))

    def _dsh_bulk_cfg(self) -> Any:
        from vibebaton.config import FallbackTarget
        bulk = self.cfg.roles["bulk_worker"]
        dsh_bulk = dataclasses.replace(
            bulk,
            provider="dsh_opencode",
            fallback=[FallbackTarget(provider="codex_sub", model="gpt-6.2-sol@max")],
        )
        return dataclasses.replace(self.cfg, roles={**self.cfg.roles, "bulk_worker": dsh_bulk})

    def config_launch_readiness(self) -> RoleReadiness:
        """Launch with bulk_worker on dsh_opencode and DSH, Claude and Codex installed."""
        cfg = self._dsh_bulk_cfg()
        with fake_cli_env(installed={"node", "dsh", "claude", "codex"}, authenticated={"claude", "codex"}):
            scan = cli_registry.scan_host_clis(self.repo, cfg, self.credentials_path)
        snapshot = build_readiness_snapshot(self.repo, cfg, self.credentials_path, scan_result=scan)
        return evaluate_role_readiness(cfg, snapshot, provider_hints(snapshot, scan, cfg))

    def test_launch_without_the_dsh_key_names_the_key_not_a_sign_in(self) -> None:
        result = self.config_launch_readiness()
        self.assertEqual(result.not_ready, [])
        self.assertEqual(result.warnings, [{
            "code": "role_fallback_only", "role": "bulk_worker", "provider": "dsh_opencode", "fallback": "codex_sub",
            "reason": "missing_key", "login_cmd": None, "api_key_env": "OPENCODE_API_KEY",
        }])
        self.assertEqual(format_role_readiness_hint(result.warnings[0], locale="zh"),
                         "bulk_worker 的 dsh_opencode 缺少密钥：检查 OPENCODE_API_KEY")

    def test_launch_with_the_dsh_key_in_place_has_no_hint(self) -> None:
        def in_environment() -> None:
            os.environ["OPENCODE_API_KEY"] = OPENCODE_VALUE

        def in_provider_env() -> None:
            opencode = dataclasses.replace(self.cfg.providers["dsh_opencode"], env={"OPENCODE_API_KEY": OPENCODE_VALUE})
            self.cfg = dataclasses.replace(self.cfg, providers={**self.cfg.providers, "dsh_opencode": opencode})

        for label, place in (
            ("environment", in_environment),
            ("local credentials", lambda: self.save(OPENCODE_API_KEY=OPENCODE_VALUE)),
            ("refs", lambda: self.write_refs("OPENCODE_API_KEY")),
            ("provider env", in_provider_env),
        ):
            with self.subTest(place=label):
                os.environ.pop("OPENCODE_API_KEY", None)
                self.credentials_path.unlink(missing_ok=True)
                self.dsh_credentials.unlink(missing_ok=True)
                self.cfg = _example_config()
                cli_registry.invalidate_scan_cache()
                place()
                self.assertEqual(self.config_launch_readiness(), RoleReadiness())

    def test_default_example_config_is_ready_when_opencode_cli_is_installed(self) -> None:
        with fake_cli_env(installed={"node", "opencode", "claude", "codex"}, authenticated={"opencode", "claude", "codex"}):
            scan = cli_registry.scan_host_clis(self.repo, self.cfg, self.credentials_path)
        snapshot = build_readiness_snapshot(self.repo, self.cfg, self.credentials_path, scan_result=scan)
        self.assertEqual(evaluate_role_readiness(self.cfg, snapshot, provider_hints(snapshot, scan, self.cfg)), RoleReadiness())

    def test_a_key_only_in_the_provider_env_makes_the_provider_ready(self) -> None:
        deepseek = dataclasses.replace(self.cfg.providers["dsh_deepseek"], env={"DEEPSEEK_API_KEY": DEEPSEEK_VALUE})
        self.cfg = dataclasses.replace(self.cfg, providers={**self.cfg.providers, "dsh_deepseek": deepseek})
        with fake_cli_env(installed={"node", "dsh"}):
            body = self.scan_response()
            snapshot = build_readiness_snapshot(self.repo, self.cfg, self.credentials_path, scan_result=body["scan"])
        self.assertEqual(self.keys_needed(body)["dsh"], [])
        self.assertEqual(body["lineup"]["providers_ready"], ["dsh_deepseek"])
        by_name = {p.provider_id: p for p in snapshot.providers}
        self.assertTrue(by_name["dsh_deepseek"].credential_ready)
        self.assertFalse(by_name["dsh_opencode"].credential_ready)
        self.assertNotIn(DEEPSEEK_VALUE, json.dumps(body))

    def test_dsh_without_any_key_backs_no_provider_and_names_both_keys(self) -> None:
        with fake_cli_env(installed={"node", "dsh"}):
            body = self.scan_response()
            snapshot = build_readiness_snapshot(self.repo, self.cfg, self.credentials_path, scan_result=body["scan"])
        self.assertIs(body["lineup"]["ready"], False)
        self.assertEqual(body["lineup"]["providers_ready"], [])
        self.assertEqual(self.keys_needed(body)["dsh"], list(DSH_KEYS))
        self.assertEqual(body["lineup"]["notes_zh"], "尚无可用的服务商，需填写 OPENCODE_API_KEY 或 DEEPSEEK_API_KEY")
        self.assertEqual(body["lineup"]["notes_en"], "Nothing is ready yet. Add OPENCODE_API_KEY or DEEPSEEK_API_KEY")
        by_name = {p.provider_id: p for p in snapshot.providers}
        for name in ("dsh_opencode", "dsh_deepseek"):
            self.assertTrue(by_name[name].provider_ready, name)
            self.assertFalse(by_name[name].credential_ready, name)
        self.assertIsNone(snapshot.default_lineup)

    def test_signed_in_opencode_row_never_reports_missing_keys(self) -> None:
        needed = cli_registry.driver_keys_needed(_scan({"opencode": "ready"}), self.cfg, ())
        self.assertEqual(needed["opencode"], [])
        self.assertTrue(all(keys == [] for keys in needed.values()))

    def test_keys_needed_lists_only_the_missing_tool_keys(self) -> None:
        scan = _scan({"dsh": "ready", "claude": "ready", "codex": "missing"})
        self.assertEqual(cli_registry.driver_keys_needed(scan, self.cfg, ())["dsh"], list(DSH_KEYS))
        self.assertEqual(cli_registry.driver_keys_needed(scan, self.cfg, ())["claude"], [])
        # Any one key is enough; refs count for the provider that reads DSH's store.
        for keys, refs in (((DSH_KEYS[1],), ()), ((), (DSH_KEYS[0],))):
            with self.subTest(keys=keys, refs=refs):
                self.assertEqual(cli_registry.driver_keys_needed(_scan({"dsh": "ready"}, keys), self.cfg, refs)["dsh"], [])
        cfg = dataclasses.replace(self.cfg, providers={
            name: provider for name, provider in self.cfg.providers.items() if name != "dsh_opencode"
        })
        self.assertEqual(cli_registry.driver_keys_needed(scan, cfg, ())["dsh"], ["DEEPSEEK_API_KEY"])

    def test_new_fields_are_computed_after_the_cache_and_never_stored_in_it(self) -> None:
        self.save(OPENCODE_API_KEY=OPENCODE_VALUE)
        with fake_cli_env(installed={"node", "dsh"}) as fakes:
            first = self.scan_response()
            probes = fakes["run"].call_count
            with cli_registry._SCAN_CACHE_LOCK:
                cached = [entry[1] for entry in cli_registry._SCAN_CACHE.values()]
            self.assertEqual(len(cached), 1)
            self.assertEqual(set(cached[0]), {"drivers", "http_api_keys_present", "scanned_at"})
            self.assertTrue(all("keys_needed" not in entry for entry in cached[0]["drivers"]))
            second = self.scan_response()
            self.assertEqual(fakes["run"].call_count, probes, "the second scan must come from the cache")
            with cli_registry._SCAN_CACHE_LOCK:
                cached_again = [entry[1] for entry in cli_registry._SCAN_CACHE.values()]
            self.assertEqual(cached_again, cached)
        self.assertEqual(first["lineup"]["providers_ready"], ["dsh_opencode"])
        self.assertEqual(second, first)
        self.assertEqual({p["id"] for p in first["prereqs"]}, {"node", "python"})
        self.assertNotIn(OPENCODE_VALUE, json.dumps([first, second]))

    def test_refs_change_the_answer_for_a_cached_scan(self) -> None:
        with fake_cli_env(installed={"node", "dsh"}) as fakes:
            before = self.scan_response()
            probes = fakes["run"].call_count
            self.write_refs("OPENCODE_API_KEY")
            after = self.scan_response()
            self.assertEqual(fakes["run"].call_count, probes)
        self.assertEqual((before["lineup"]["providers_ready"], self.keys_needed(before)["dsh"]), ([], list(DSH_KEYS)))
        self.assertEqual((after["lineup"]["providers_ready"], self.keys_needed(after)["dsh"]), (["dsh_opencode"], []))

    def test_snapshot_and_provider_runnable_agree(self) -> None:
        driver = next(d for d in cli_registry.load_cli_registry()["drivers"] if d["id"] == "dsh")
        key_sets = [(), (DSH_KEYS[0],), (DSH_KEYS[1],), DSH_KEYS]
        for keys, refs in itertools.product(key_sets, key_sets):
            snapshot = build_readiness_snapshot(self.repo, self.cfg, scan_result=_scan({"dsh": "ready"}, keys),
                                                dsh_refs=refs)
            by_name = {p.provider_id: p for p in snapshot.providers}
            for name in ("dsh_opencode", "dsh_deepseek"):
                with self.subTest(keys=keys, refs=refs, provider=name):
                    runnable = cli_registry._provider_runnable(self.cfg.providers[name], driver, set(keys), refs)
                    self.assertEqual(by_name[name].credential_ready, runnable)
                    self.assertEqual(name in cli_registry.lineup_ready_providers(_scan({"dsh": "ready"}, keys),
                                                                                 self.cfg, refs), runnable)

    def test_launch_with_a_model_for_every_role_needs_no_configured_model(self) -> None:
        roles = tuple(self.cfg.roles)
        payload = {
            "role_providers": dict.fromkeys(roles, "dsh_deepseek"),
            "model_overrides": dict.fromkeys(roles, "dsh_deepseek:deepseek-v4-pro@high"),
        }
        overrides = web_server._CanvasRequestHandler._lineup_overrides(SimpleNamespace(), payload, self.cfg)
        self.assertEqual(overrides, payload["model_overrides"])
        # A role without its own model still goes through the configured-model lookup, which knows no
        # model for dsh_deepseek.
        partial = {**payload, "model_overrides": dict.fromkeys(roles[1:], "dsh_deepseek:deepseek-v4-pro@high")}
        with self.assertRaises(web_server._BadRequest):
            web_server._CanvasRequestHandler._lineup_overrides(SimpleNamespace(), partial, self.cfg)


class ProbeTests(_IsolatedCase):
    """``probe_role_or_provider`` reaches the same key verdict as the scan and the readiness snapshot."""

    def probe(self, name: str, cfg: Any = None) -> dict[str, Any]:
        return credentials.probe_role_or_provider(
            cfg or _example_config(), provider=name, health_checker=lambda provider, timeout: (True, "ok"),
            credentials_path=self.credentials_path,
        )

    def test_a_key_only_in_dsh_refs_passes(self) -> None:
        self.write_refs("OPENCODE_API_KEY")
        self.assertEqual((self.probe("dsh_opencode")["ok"], self.probe("dsh_opencode")["detail"]), (True, "ok"))
        # refs do not count for a provider that does not read DSH's store.
        self.write_refs("DEEPSEEK_API_KEY")
        self.assertIs(self.probe("dsh_deepseek")["ok"], False)

    def test_a_key_only_in_the_provider_env_passes(self) -> None:
        cfg = _example_config()
        deepseek = dataclasses.replace(cfg.providers["dsh_deepseek"], env={"DEEPSEEK_API_KEY": DEEPSEEK_VALUE})
        cfg = dataclasses.replace(cfg, providers={**cfg.providers, "dsh_deepseek": deepseek})
        self.assertIs(self.probe("dsh_deepseek", cfg)["ok"], True)

    def test_a_key_nowhere_still_reports_missing_credentials(self) -> None:
        for name, key in (("dsh_opencode", "OPENCODE_API_KEY"), ("dsh_deepseek", "DEEPSEEK_API_KEY")):
            with self.subTest(provider=name):
                result = self.probe(name)
                self.assertEqual((result["ok"], result["detail"]), (False, "Required credentials are missing."))
                self.assertEqual(result["install_hint"], f"Set {key} in the environment or local credentials store.")

    def test_a_key_in_the_environment_or_local_store_passes_as_before(self) -> None:
        self.save(DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        os.environ["OPENCODE_API_KEY"] = OPENCODE_VALUE
        for name in ("dsh_opencode", "dsh_deepseek"):
            with self.subTest(provider=name):
                self.assertEqual((self.probe(name)["ok"], self.probe(name)["detail"]), (True, "ok"))


class ExistingUsersTests(_IsolatedCase):
    """Every role keeps the provider and model it got before Phase 30."""

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        self.cfg = _example_config()

    def lineups(self, installed: set[str]) -> tuple[Any, dict[str, str]]:
        with fake_cli_env(installed={"node", *installed}, authenticated={"claude", "codex"}):
            scan = cli_registry.scan_host_clis(self.repo, self.cfg, self.credentials_path)
            snapshot = build_readiness_snapshot(self.repo, self.cfg, self.credentials_path, scan_result=scan)
        return snapshot.default_lineup, cli_registry.build_recommended_lineup(scan, self.cfg)["roles"]

    def assert_before(self, installed: set[str], expected: dict[str, Any]) -> None:
        default, registry = self.lineups(installed)
        self.assertEqual(default, expected["default"])
        self.assertEqual(registry, expected["registry"])

    def test_without_dsh(self) -> None:
        self.assert_before({"claude", "codex"}, BEFORE_NO_DSH)

    def test_opencode_key_in_the_environment(self) -> None:
        os.environ["OPENCODE_API_KEY"] = OPENCODE_VALUE
        self.assert_before({"claude", "codex", "dsh"}, BEFORE_WITH_DSH)

    def test_opencode_key_saved_in_studio(self) -> None:
        self.save(OPENCODE_API_KEY=OPENCODE_VALUE)
        self.assert_before({"claude", "codex", "dsh"}, BEFORE_WITH_DSH)

    def test_opencode_key_only_in_dsh_refs(self) -> None:
        self.write_refs("OPENCODE_API_KEY")
        self.assert_before({"claude", "codex", "dsh"}, BEFORE_WITH_DSH)

    def test_both_keys(self) -> None:
        self.save(OPENCODE_API_KEY=OPENCODE_VALUE, DEEPSEEK_API_KEY=DEEPSEEK_VALUE)
        self.assert_before({"claude", "codex", "dsh"}, BEFORE_WITH_DSH)
        self.assert_before({"dsh"}, BEFORE_DSH_ONLY)


class NextStepNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = _example_config()

    def notes(self, statuses: dict[str, str], keys: tuple[str, ...] = ()) -> tuple[str, str]:
        lineup = cli_registry.build_recommended_lineup(_scan(statuses, keys), self.cfg, ())
        self.assertIs(lineup["ready"], False)
        return lineup["notes_en"], lineup["notes_zh"]

    def test_signing_in_still_comes_before_a_missing_key(self) -> None:
        en, zh = self.notes({"codex": "installed_unauthenticated", "dsh": "ready"})
        self.assertEqual(zh, "尚无可用的服务商。下一步：运行 `codex login` 登录 OpenAI Codex。")
        self.assertTrue(en.startswith("Nothing is ready yet. Next step: sign in to OpenAI Codex"))

    def test_a_missing_key_comes_before_installing(self) -> None:
        self.assertEqual(self.notes({"claude": "missing", "dsh": "ready"}), (
            "Nothing is ready yet. Add OPENCODE_API_KEY or DEEPSEEK_API_KEY",
            "尚无可用的服务商，需填写 OPENCODE_API_KEY 或 DEEPSEEK_API_KEY",
        ))

    def test_a_saved_key_points_to_its_tool_without_a_sign_in(self) -> None:
        self.assertEqual(self.notes({"claude": "missing", "codex": "missing", "dsh": "missing"}, ("DEEPSEEK_API_KEY",)), (
            "Nothing is ready yet. Next step: install DeepSeek Harness (one click).",
            "尚无可用的服务商。下一步：一键安装 DeepSeek Harness。",
        ))

    def test_a_saved_key_with_node_missing_points_to_node_first(self) -> None:
        statuses = {driver["id"]: "prereq_missing" if driver["prereq"] else "missing"
                    for driver in cli_registry.load_cli_registry()["drivers"]}
        statuses["aider"] = "missing"  # an installable tool without the key must not win
        self.assertEqual(self.notes(statuses, ("DEEPSEEK_API_KEY",)), (
            "Nothing is ready yet. Next step: install node, then install one AI coding CLI.",
            "尚无可用的服务商。下一步：先安装 node，再安装一个 AI 编程 CLI。",
        ))

    def test_without_keys_the_existing_order_and_wording_stay(self) -> None:
        self.assertEqual(self.notes({"claude": "missing", "dsh": "missing"}), (
            "Nothing is ready yet. Next step: install Claude Code (one click, then sign in).",
            "尚无可用的服务商。下一步：一键安装 Claude Code，然后登录。",
        ))
        statuses = {driver["id"]: "prereq_missing" for driver in cli_registry.load_cli_registry()["drivers"]}
        self.assertEqual(self.notes(statuses), (
            "Nothing is ready yet. Next step: add GEMINI_API_KEY.",
            "尚无可用的服务商。下一步：填写 GEMINI_API_KEY。",
        ))


if __name__ == "__main__":
    unittest.main()

"""Speed tier (``model@effort+fast``): parsing, command rendering, catalog data, normalization, allocation."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import model_catalog
from vibebaton.allocation import compute_step_up_target, resolve_task_allocation
from vibebaton.cli_runner import format_command_template
from vibebaton.config import build_model_catalog, parse_config_dict
from vibebaton.model_speed import split_speed, with_speed
from vibebaton.pricing import normalize_model_name
from vibebaton.schemas import TaskSpec

CODEX_TEMPLATE = [
    "codex", "exec", "--model", "{model_name}", "-c", 'model_reasoning_effort="{effort}"',
    "-c", 'service_tier="{speed}"', "-",
]

CODEX_CACHE = {
    "models": [
        {"slug": "gpt-6.2-sol", "visibility": "list", "additional_speed_tiers": ["fast"],
         "supported_reasoning_levels": [{"effort": "high"}, {"effort": "max"}]},
        {"slug": "gpt-6.1-terra", "visibility": "list", "additional_speed_tiers": [],
         "supported_reasoning_levels": [{"effort": "high"}]},
        {"slug": "gpt-hidden", "visibility": "hide", "additional_speed_tiers": ["fast"]},
        {"slug": "gpt-odd", "visibility": "list", "additional_speed_tiers": ["fast", 'x"; rm', 3]},
    ],
}


def _render(model: str, template: list[str] = CODEX_TEMPLATE) -> list[str]:
    return format_command_template(template, model=model, workdir=Path("."), prompt_file=Path("p"),
                                   output_file=Path("o"))


class SpecSyntaxTests(unittest.TestCase):
    def test_split_and_join(self) -> None:
        self.assertEqual(split_speed("codex_sub:gpt-6.2-sol@max+fast"), ("codex_sub:gpt-6.2-sol@max", "fast"))
        self.assertEqual(split_speed("gpt-6.2-sol@max"), ("gpt-6.2-sol@max", ""))
        # A "+" in a model name without an effort is part of the name, never a speed.
        self.assertEqual(split_speed("vendor/model+x"), ("vendor/model+x", ""))
        self.assertEqual(with_speed("gpt-6.2-sol@max", "fast"), "gpt-6.2-sol@max+fast")
        self.assertEqual(with_speed("gpt-6.2-sol", "fast"), "gpt-6.2-sol")
        self.assertEqual(with_speed("gpt-6.2-sol@max", ""), "gpt-6.2-sol@max")

    def test_pricing_ignores_the_speed(self) -> None:
        self.assertEqual(normalize_model_name("gpt-6.2-sol@max+fast"), "gpt-6.2-sol")


class CommandTemplateTests(unittest.TestCase):
    def test_speed_is_rendered_and_dropped_when_absent(self) -> None:
        self.assertEqual(_render("gpt-6.2-sol@max+fast"), [
            "codex", "exec", "--model", "gpt-6.2-sol", "-c", 'model_reasoning_effort="max"',
            "-c", 'service_tier="fast"', "-",
        ])
        self.assertEqual(_render("gpt-6.2-sol@max"), [
            "codex", "exec", "--model", "gpt-6.2-sol", "-c", 'model_reasoning_effort="max"', "-",
        ])

    def test_a_speed_the_template_cannot_send_fails_loudly(self) -> None:
        old = [token for token in CODEX_TEMPLATE if "{speed}" not in token][:-2] + ["-"]
        with self.assertRaisesRegex(ValueError, r"no \{speed\} placeholder"):
            _render("gpt-6.2-sol@max+fast", old)

    def test_unsafe_speed_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid speed"):
            _render('gpt-6.2-sol@max+fast"\nsandbox_mode="danger')


class CatalogSpeedTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name) / "models_cache.json"
        self.cache.write_text(json.dumps(CODEX_CACHE), encoding="utf-8")

    def test_probe_reads_listed_models_and_safe_tiers_only(self) -> None:
        self.assertEqual(model_catalog.probe_cli_speed_tiers(codex_cache_path=self.cache), {"codex_sub": {
            "gpt-6.2-sol": ["fast"], "gpt-6.1-terra": [], "gpt-odd": ["fast"],
        }})
        self.assertEqual(model_catalog.probe_cli_speed_tiers(codex_cache_path=self.cache.with_name("none")), {})

    def _models(self, cli_speeds: model_catalog.CliModels | None) -> list[model_catalog.ModelCatalogEntry]:
        cli_models = {"codex_sub": model_catalog.parse_codex_models_cache(CODEX_CACHE)}
        return model_catalog.resolve_catalog_efforts(
            model_catalog.BUNDLED_MODELS, cli_models=cli_models, cli_speeds=cli_speeds)

    def test_normalize_keeps_an_advertised_speed_and_drops_others(self) -> None:
        models = self._models(model_catalog.probe_cli_speed_tiers(codex_cache_path=self.cache))
        cases = {
            "codex_sub:gpt-6.2-sol@max+fast": ("codex_sub:gpt-6.2-sol@max+fast", "ok", False),
            "codex_sub:gpt-6.2-sol@max+turbo": ("codex_sub:gpt-6.2-sol@max", "speed_removed", True),
            "codex_sub:gpt-6.1-terra@high+fast": ("codex_sub:gpt-6.1-terra@high", "speed_removed", True),
            # A tool that reported no speed tiers offers none.
            "claude_sub:claude-opus-5-5@high+fast": ("claude_sub:claude-opus-5-5@high", "speed_removed", True),
            # Correcting the effort keeps a legal speed.
            "codex_sub:gpt-6.2-sol@ultra+fast": ("codex_sub:gpt-6.2-sol@max+fast", "effort_adjusted", True),
        }
        for spec, (expected, reason, changed) in cases.items():
            with self.subTest(spec=spec):
                normalized = model_catalog.normalize_spec_string(spec, models)
                self.assertEqual((normalized["spec"], normalized["reason"], normalized["changed"]),
                                 (expected, reason, changed))
        self.assertEqual(model_catalog.normalize_spec_string("codex_sub:gpt-6.2-sol@max+fast", models)["speed"],
                         "fast")

    def test_unknown_speed_tiers_leave_the_speed_alone(self) -> None:
        normalized = model_catalog.normalize_spec_string("claude_sub:claude-opus-5-5@high+fast", self._models(None))
        self.assertEqual((normalized["spec"], normalized["reason"]), ("claude_sub:claude-opus-5-5@high+fast", "ok"))

    def test_sync_stores_speeds_and_the_catalog_exposes_them(self) -> None:
        catalog_cache = self.cache.with_name("model_catalog_cache.json")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VIBEBATON_DISABLE_MODEL_SYNC", None)
            result = model_catalog.sync_model_catalog(
                cache_path=catalog_cache, now_fn=lambda: 1_795_564_800.0,
                fetcher=lambda _url, _timeout: {"gpt-6.3-nova": {"litellm_provider": "openai", "mode": "chat"}},
                cli_probe=lambda: {"codex_sub": model_catalog.parse_codex_models_cache(CODEX_CACHE)},
                speed_probe=lambda: model_catalog.probe_cli_speed_tiers(codex_cache_path=self.cache),
            )
        self.assertTrue(result["ok"])
        stored = json.loads(catalog_cache.read_text(encoding="utf-8"))
        self.assertEqual(stored["cli_speeds"]["codex_sub"]["gpt-6.2-sol"], ["fast"])
        sol = next(m for m in result["catalog"]["models"] if m["id"] == "gpt-6.2-sol")
        self.assertEqual(sol["provider_speeds"], {"codex_sub": ["fast"]})


class AllocationSpeedTests(unittest.TestCase):
    def test_raising_the_effort_keeps_the_speed(self) -> None:
        cfg = parse_config_dict({
            "providers": {"codex": {"command": CODEX_TEMPLATE}},
            "roles": {
                "bulk_worker": {"provider": "codex", "model": "sol@high+fast"},
                "critical_executor": {"provider": "codex", "model": "sol@high+fast"},
            },
        })
        catalog = build_model_catalog(cfg)
        self.assertEqual(compute_step_up_target("codex", "sol@high+fast", cfg, catalog), ("codex", "sol@max+fast"))


    def _planner_config(self):
        return parse_config_dict({
            "providers": {"codex": {"command": CODEX_TEMPLATE}, "dsh": {}},
            "roles": {
                "bulk_worker": {"provider": "dsh", "model": "flash@max",
                                "fallback": [{"provider": "codex", "model": "sol@max"}]},
                "critical_executor": {"provider": "codex", "model": "sol@max+fast"},
            },
        })

    def test_a_planner_spec_takes_the_speed_its_role_sets_for_that_model(self) -> None:
        cfg = self._planner_config()
        catalog = build_model_catalog(cfg)
        cases = [
            # (role, assigned model, pinned) -> model actually run
            ("critical_executor", "codex:sol@max", True, "sol@max+fast"),
            ("critical_executor", "codex:sol@high", False, "sol@high+fast"),
            # The bulk role runs that model without the fast tier, so the pin stays as written.
            ("bulk_worker", "codex:sol@max", True, "sol@max"),
            # A planner that already chose a speed keeps it.
            ("bulk_worker", "codex:sol@max+fast", True, "sol@max+fast"),
        ]
        for role, assigned, pinned, expected in cases:
            with self.subTest(role=role, assigned=assigned):
                task = TaskSpec("T1", "Task", assignee_role=role, assigned_model=assigned, pinned=pinned)
                provider, model, _ = resolve_task_allocation(task, cfg, catalog)
                self.assertEqual((provider, model), ("codex", expected))

if __name__ == "__main__":
    unittest.main()

"""Shared Phase 31 cases. Run any class with python tests/test_model_lines.py ClassName."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import RLock
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from vibebaton import model_catalog as catalog

SAMPLE = json.loads(Path(__file__).with_name("model_lines_catalog.json").read_text(encoding="utf-8"))


def sample_models(*, retired: bool = False) -> list[catalog.ModelCatalogEntry]:
    """Add fixed rows without filtering out feed-only candidates via the live CLI merge."""
    excluded = SAMPLE["retired_ids"] if retired else []
    models = [entry for entry in catalog.BUNDLED_MODELS if entry["id"] not in excluded]
    for row in SAMPLE["synced"]:
        vendor = "anthropic" if row["family"] == "claude" else row["family"]
        entry = catalog._classify_remote_model(row["id"], {"litellm_provider": vendor})
        assert entry is not None, row
        models.append({**entry, **row})
    return catalog.resolve_catalog_efforts(
        models, cli_models=SAMPLE["cli_models"], cli_speeds=SAMPLE["cli_speeds"],
    )


def catalogs():
    yield "bundled", catalog.ensure_resolved(catalog.BUNDLED_MODELS)
    yield "extended", sample_models()


def readiness(models, *providers):
    from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot

    return ReadinessSnapshot(
        providers=tuple(ProviderReadiness(p, "cli", True, True) for p in providers),
        catalog=tuple(models),
    )


class IsolatedCatalogCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / "catalog.json"
        self.enterContext(patch.dict(os.environ, {
            "VIBEBATON_DISABLE_MODEL_SYNC": "1",
            "VIBEBATON_DSH_CREDENTIALS": str(self.root / "absent.yaml"),
            "CODEX_HOME": str(self.root),
        }))
        self.enterContext(patch.object(catalog, "DEFAULT_CATALOG_CACHE_PATH", str(self.cache)))
        for probe in ("probe_cli_models", "probe_vendor_api_models", "probe_cli_speed_tiers",
                      "probe_cli_declared_efforts", "_default_fetcher"):
            self.enterContext(patch.object(catalog, probe, side_effect=AssertionError(probe)))
        catalog._catalog_snapshot.cache_clear()
        self.addCleanup(catalog._catalog_snapshot.cache_clear)


class ModelLineContractTests(IsolatedCatalogCase):
    def test_product_lines(self):
        cases = {
            "gpt-6.3-astra": ("openai", "gpt-astra"),
            "gpt-6.2-astra": ("openai", "gpt-astra"),
            "gpt-6.2-sol": ("openai", "gpt-sol"),
            "gpt-6.2-astra-mini": ("openai", "gpt-astra-mini"),
            "claude-opus-5-5": ("claude", "claude-opus"),
            "claude-opus-5-5-20261210": ("claude", "claude-opus"),
            "gemini-4-carbon": ("gemini", "gemini-carbon"),
            "deepseek-v4.1-flash": ("deepseek", "deepseek-flash"),
            "o3": ("openai", "o"),
            "o4-mini": ("openai", "o-mini"),
            "gpt-6-2-astra-3": ("openai", "gpt-astra-3"),
            "custom-2": None,
        }
        for model, expected in cases.items():
            with self.subTest(model=model):
                self.assertEqual(catalog.model_line(model), expected)
        for date in ("20261210", "2026-12-10", "12-2026", "2026"):
            self.assertEqual(catalog._model_version("claude-opus-5-5-" + date), (5, 5))

    def test_highest_suggestion_and_highest_confirmed_default(self):
        for name, models in catalogs():
            for case in SAMPLE["resolution"]:
                provider, model = case["provider"], case["model"]
                with self.subTest(name=name, provider=provider, model=model):
                    successor = catalog.successor_of(provider, model, models)
                    self.assertEqual(successor and successor["id"], case["successor"] if name == "extended" else None)
                    expected = case["latest"] if name == "extended" else model
                    self.assertEqual(catalog.latest_in_line(provider, model, models), expected)
                    self.assertEqual(catalog.latest_in_line(provider, model, models[::-1]), expected)

    def test_retirement_only_allows_shipped_defaults_to_move(self):
        models = sample_models(retired=True)
        for model in ("gpt-6.2-astra", "gpt-6.1-astra"):
            self.assertIsNone(catalog.successor_of("codex_sub", model, models))
        self.assertEqual(catalog.latest_in_line("codex_sub", "gpt-6.2-astra", models), "gpt-6.4-astra")

    def test_ineligible_pairs(self):
        models = sample_models()
        for alias in ("opus", "sonnet", "haiku", "fable"):
            self.assertIsNone(catalog.successor_of("claude_sub", alias, models))
            self.assertEqual(catalog.latest_in_line("claude_sub", alias, models), alias)
        base = catalog.find_catalog_model("codex_sub", "gpt-6.2-astra", models)
        for old, new, overrides in [
            ("other-6", "other-7", {}),
            ("gpt-astra", "gpt-7-astra", {}),
            ("gpt-6-astra", "gpt-astra", {}),
            ("gpt-6-astra", "gpt-7-sol", {}),
            ("gpt-6-astra", "gpt-7-astra-mini", {}),
            ("gpt-6-astra", "gpt-7-astra", {"providers": ["openai_http"]}),
            ("gpt-6-astra", "gpt-7-astra", {"status": "legacy"}),
            ("gpt-6-astra", "gpt-5-astra", {}),
            ("gpt-4", "gpt-5.9", {}),
            ("gpt-6-2", "gpt-6-2-2026-12-10", {}),
        ]:
            with self.subTest(old=old, new=new, overrides=overrides):
                pair = [{**base, "id": old}, {**base, "id": new, "status": "synced", **overrides}]
                self.assertIsNone(catalog.successor_of("codex_sub", old, pair))
                self.assertEqual(catalog.latest_in_line("codex_sub", old, pair), old)

    def test_scene_floor_is_shared(self):
        from vibebaton import scene_mode

        self.assertIs(scene_mode._is_usable_entry, catalog._is_usable_entry)
        self.assertIs(scene_mode._FAMILY_LATEST_FLOOR, catalog._FAMILY_LATEST_FLOOR)
        self.assertEqual(catalog._FAMILY_LATEST_FLOOR["openai"], (6,))
        self.assertEqual(catalog.latest_in_line("claude_sub", "claude-opus-4-6", catalog.BUNDLED_MODELS),
                         "claude-opus-5-5")

    def test_snapshot_uses_evidence_even_when_feed_and_vendor_overlap(self):
        rows = [{**row, "provider_listed": row["providers"]} for row in SAMPLE["synced"]]
        self.cache.write_text(json.dumps({
            "models": rows, "cli_models": SAMPLE["cli_models"],
            "vendor_models": [row for row in rows if row["id"] in SAMPLE["vendor_ids"]],
        }), encoding="utf-8")
        snapshot, _, _ = catalog._catalog_snapshot(self.cache, None)
        listed = {m["id"]: m["provider_listed"] for m in snapshot["models"]}
        for row in SAMPLE["synced"]:
            self.assertEqual(listed[row["id"]], row["provider_listed"], row["id"])
        self.assertEqual(listed["claude-fable-5-2"], ["claude_sub"])
        self.assertEqual(listed["gpt-6.2-astra"], ["openai_http"])
        self.assertEqual(listed["gpt-5"], [])

    def test_live_codex_list_supersedes_cached_list(self):
        self.cache.write_text(json.dumps({
            "models": SAMPLE["synced"], "cli_models": SAMPLE["cli_models"],
        }), encoding="utf-8")
        codex = self.root / "models_cache.json"
        codex.write_text(json.dumps({"models": [{"slug": "gpt-6.5-astra"}]}), encoding="utf-8")
        snapshot, _, _ = catalog._catalog_snapshot(self.cache, None, codex, (1, 1))
        listed = {m["id"]: m["provider_listed"] for m in snapshot["models"]}
        self.assertEqual(listed["gpt-6.5-astra"], ["codex_sub"])
        self.assertEqual(listed["gpt-6.4-astra"], [])

    def test_no_probe_does_not_confirm_feed_providers(self):
        self.cache.write_text(json.dumps({"models": SAMPLE["synced"]}), encoding="utf-8")
        snapshot, _, _ = catalog._catalog_snapshot(self.cache, None)
        for entry in snapshot["models"]:
            with self.subTest(model=entry["id"]):
                expected = entry["providers"] if entry["status"] == "latest" else []
                self.assertEqual(entry["provider_listed"], expected)

    def test_replacement_preserves_only_legal_effort_and_speed(self):
        models = sample_models()
        for model, effort, expected in [
            ("gpt-6.2-astra", "max+fast", "codex_sub:gpt-6.4-astra@high+fast"),
            ("gpt-6.2-astra", "medium+fast", "codex_sub:gpt-6.4-astra@medium+fast"),
            ("gpt-6.2-sol", "high+fast", "codex_sub:gpt-6.3-sol@medium"),
        ]:
            target = catalog.latest_in_line("codex_sub", model, models)
            self.assertEqual(catalog.normalize_spec("codex_sub", target, effort, models)["spec"], expected)


class RoleDefaultTests(IsolatedCatalogCase):
    def test_role_and_adjacent_provider_groups(self):
        for name, models in catalogs():
            with self.subTest(name=name):
                expected = SAMPLE["expected"][name]
                pick = catalog.recommend_role_assignment("brainstorm_and_final_gate", ["codex_sub"], models, tier="L0")
                self.assertEqual(catalog.join_spec(**pick), expected["l0"])
                rows = catalog.aligned_tier_recommendations(models)["L0"]
                self.assertEqual([[r["providers"], r["model"]] for r in rows if r["model"].endswith("-carbon")],
                                 expected["carbon"])
                for row in rows:
                    self.assertEqual(list(row["efforts_by_provider"]), row["providers"])
                self.assertEqual([p for r in rows for p in r["providers"]],
                                 ["agy_sub", "gemini_http", "claude_sub", "codex_sub", "openai_http"])

    def test_notes_have_no_versions(self):
        for rows in catalog.TIER_RECOMMENDATIONS.values():
            for row in rows:
                for key in ("note_en", "note_zh"):
                    self.assertNotRegex(row[key], r"\d+\.\d+")


class BrainstormDefaultTests(IsolatedCatalogCase):
    def test_l0(self):
        from vibebaton.brainstorm import auto_select_l0_model

        for name, models in catalogs():
            with self.subTest(name=name):
                actual = auto_select_l0_model(readiness(models, "codex_sub"), models=models)
                self.assertEqual(actual, SAMPLE["expected"][name]["l0"])


class SceneDefaultTests(IsolatedCatalogCase):
    def test_per_provider_defaults(self):
        from vibebaton.scene_mode import recommend_scene_table

        for name, models in catalogs():
            with self.subTest(name=name):
                snapshot = readiness(models, "codex_sub", "claude_sub", "agy_sub")
                table = recommend_scene_table(snapshot)["table"]
                expected = SAMPLE["expected"][name]
                self.assertEqual(table["backend_core"]["review"], [expected["l0"]])
                self.assertEqual(table["backend_core"]["execute"], [expected["execute"]])
                opus = "claude-opus-5-6" if name == "extended" else "claude-opus-5-5"
                self.assertEqual(table["frontend_core"]["execute"],
                                 ["claude_sub:claude-opus-5-5@high", f"agy_sub:{opus}@high"])

    def test_retired_representative_still_uses_default(self):
        from vibebaton.scene_mode import recommend_scene_table

        result = recommend_scene_table(readiness(sample_models(retired=True), "codex_sub"))
        self.assertEqual(result["sources"]["backend_core"]["review"], "default")
        self.assertEqual(result["table"]["backend_core"]["review"], [SAMPLE["expected"]["extended"]["l0"]])


class PresetDefaultTests(IsolatedCatalogCase):
    def test_canvas_only_changes_known_upgraded_models(self):
        from vibebaton.presets import load_preset

        original = load_preset("flagship_4tier")
        for name, models in catalogs():
            with self.subTest(name=name):
                graph = load_preset("flagship_4tier", models=models)
                self.assertEqual([n.config["model"] for n in graph.nodes if n.config.get("provider") == "codex_sub"],
                                 SAMPLE["expected"][name]["preset"])
                for node, before in zip(graph.nodes, original.nodes, strict=True):
                    if before.config.get("provider") != "codex_sub":
                        self.assertEqual(node.config, before.config)
        self.assertEqual(load_preset("flagship_4tier"), original)


class CrossReviewIdentityTests(IsolatedCatalogCase):
    def test_shared_identity_cases(self):
        from vibebaton.panel_cross_review import _model_and_effort, canonical_model_key

        for name, models in catalogs():
            for case in SAMPLE["cross_review"]:
                with self.subTest(name=name, model=case["model"]):
                    args = case["provider"], case["model"]
                    self.assertEqual(_model_and_effort(*args, models=models), tuple(case[name]))
                    self.assertEqual(canonical_model_key(*args, models=models), case[name][0])


class DefaultResolutionIntegrationTests(IsolatedCatalogCase):
    def test_same_catalog_across_default_consumers(self):
        from vibebaton.brainstorm import auto_select_l0_model
        from vibebaton.presets import load_preset
        from vibebaton.scene_mode import recommend_scene_table

        for name, models in catalogs():
            with self.subTest(name=name):
                before = deepcopy(models)
                saved = deepcopy(load_preset("flagship_4tier"))
                snapshot = readiness(models, "codex_sub")
                expected = SAMPLE["expected"][name]
                pick = catalog.recommend_role_assignment("brainstorm_and_final_gate", ["codex_sub"], models)
                self.assertEqual(catalog.join_spec(**pick), expected["l0"])
                rows = catalog.aligned_tier_recommendations(models)["L0"]
                self.assertEqual([[r["providers"], r["model"]] for r in rows if r["model"].endswith("-carbon")],
                                 expected["carbon"])
                self.assertEqual(auto_select_l0_model(snapshot, models=models), expected["l0"])
                backend = recommend_scene_table(snapshot)["table"]["backend_core"]
                self.assertEqual(backend["review"], [expected["l0"]])
                self.assertEqual(backend["execute"], [expected["execute"]])
                graph = load_preset("flagship_4tier", models=models)
                self.assertEqual([n.config["model"] for n in graph.nodes if n.config.get("provider") == "codex_sub"],
                                 expected["preset"])
                self.check_cross_review(name, models)
                self.assertEqual(models, before)
                self.assertEqual(load_preset("flagship_4tier"), saved)

    def check_cross_review(self, name, models):
        from vibebaton import panel, web_server
        from vibebaton.config import PanelMemberConfig, PanelSettings
        from vibebaton.db import StateStore
        from tests.test_panel_cross_review_engine import MASTER, RFC, RecordingDispatcher, _config, _report

        # Neon variants collapse to one or two identities. Opus keeps both plans eligible.
        cases = [case for case in SAMPLE["cross_review"] if case["provider"] in ("agy_sub", "claude_sub")]
        settings = PanelSettings(
            members=[PanelMemberConfig(f"seat_{i}", "Review", c["provider"], c["model"])
                     for i, c in enumerate(cases)],
            synthesizer_provider="http", synthesizer_model="S", cross_review=True,
        )
        saved = deepcopy(settings)
        handler = Mock()
        handler.server.config_lock = RLock()
        handler.server.loader.current.policies.subscription_only = False
        handler.server.credentials_path = self.root / "credentials.json"
        handler.server.loader.current.panel = settings
        handler._preflight.return_value = (panel.panel_plan(settings, "auto", None), [])
        with patch.object(catalog, "get_model_catalog", return_value={"models": models}):
            web_server._CanvasRequestHandler._start_run(handler, {
                "mode": "panel", "rfc_markdown": RFC, "cross_review": True,
            })
        status, response = handler._send_json.call_args.args
        self.assertEqual((status, response["code"]), (409, "snapshot_missing"))
        snapshot = response["snapshot"]
        self.assertEqual([[s["model"], s["effort"]] for s in snapshot["seats"]], [c[name] for c in cases])
        keys = [(s["id"], s["model"]) for s in snapshot["seats"]]
        count = len({model for _, model in keys})
        self.assertEqual(snapshot["planned_calls"], len(keys) + count + 1)

        root = self.root / name
        root.mkdir()
        store = StateStore(root / "state.sqlite")
        run_id = store.create_run(root, root / "rfc.md", mode="panel")
        responses = {f"panel_{member.id}": _report(member.id) for member in settings.members}
        responses.update({f"panel-cross-review-{i+1}": "No issues" for i in range(count)})
        dispatch = RecordingDispatcher({**responses, "panel_synthesizer": MASTER})
        cfg = _config()
        for member in settings.members:
            cfg.providers[member.provider] = cfg.providers["http"]
        with patch.object(panel, "get_model_catalog", return_value={"models": models}), \
                patch.object(panel, "pair_reviewers", wraps=panel.pair_reviewers) as pair:
            asyncio.run(panel.run_panel_phase(
                cfg=cfg, settings=settings, store=store, run_id=run_id, repo_path=root,
                rfc_text=RFC, invoke_provider=dispatch, run_dir=root / run_id,
            ))
        pair.assert_called_once_with(keys)
        self.assertEqual(len(dispatch.calls), snapshot["planned_calls"])
        self.assertEqual(settings, saved)


class FeedExclusionAndPresetCustomTests(IsolatedCatalogCase):
    def _retired_openai_http_catalog(self, *, provider_listed: list[str]) -> list[catalog.ModelCatalogEntry]:
        models = [deepcopy(e) for e in catalog.BUNDLED_MODELS if e["id"] != "gpt-6.2-astra"]
        base = catalog.find_catalog_model("openai_http", "gpt-6.2-astra", catalog.BUNDLED_MODELS)
        assert base is not None
        models.append({
            **deepcopy(base),
            "id": "gpt-6.5-astra",
            "label": "GPT-6.5 Astra",
            "status": "synced",
            "providers": ["openai_http"],
            "provider_listed": list(provider_listed),
        })
        return catalog.ensure_resolved(models)

    def test_retired_representative_never_adopts_feed_only_via_fallback(self):
        from vibebaton.brainstorm import auto_select_l0_model
        from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot

        feed_only_models = self._retired_openai_http_catalog(provider_listed=[])
        pick_feed = catalog.recommend_role_assignment("brainstorm_and_final_gate", ["openai_http"], feed_only_models)
        self.assertIsNotNone(pick_feed)
        self.assertNotEqual(pick_feed["model"], "gpt-6.5-astra")
        snap_feed = ReadinessSnapshot(
            providers=(ProviderReadiness("openai_http", "http", True, True),),
            catalog=tuple(feed_only_models),
        )
        l0_feed = auto_select_l0_model(snap_feed, models=feed_only_models)
        self.assertIsNotNone(l0_feed)
        self.assertNotIn("gpt-6.5-astra", l0_feed)

        listed_models = self._retired_openai_http_catalog(provider_listed=["openai_http"])
        pick_listed = catalog.recommend_role_assignment("brainstorm_and_final_gate", ["openai_http"], listed_models)
        self.assertEqual(pick_listed["model"], "gpt-6.5-astra")
        snap_listed = ReadinessSnapshot(
            providers=(ProviderReadiness("openai_http", "http", True, True),),
            catalog=tuple(listed_models),
        )
        l0_listed = auto_select_l0_model(snap_listed, models=listed_models)
        self.assertTrue(l0_listed.startswith("openai_http:gpt-6.5-astra@"))

    def test_scene_ranking_fallback_excludes_feed_only_successor(self):
        from vibebaton.scene_mode import recommend_scene_table
        from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot

        feed_only_models = self._retired_openai_http_catalog(provider_listed=[])
        snap_feed = ReadinessSnapshot(
            providers=(ProviderReadiness("openai_http", "http", True, True),),
            catalog=tuple(feed_only_models),
        )
        table_feed = recommend_scene_table(snap_feed)["table"]
        for scene_cells in table_feed.values():
            for specs in scene_cells.values():
                for spec in specs:
                    self.assertNotIn("gpt-6.5-astra", spec)

        listed_models = self._retired_openai_http_catalog(provider_listed=["openai_http"])
        snap_listed = ReadinessSnapshot(
            providers=(ProviderReadiness("openai_http", "http", True, True),),
            catalog=tuple(listed_models),
        )
        backend_review = recommend_scene_table(snap_listed)["table"]["backend_core"]["review"]
        self.assertTrue(any(s.startswith("openai_http:gpt-6.5-astra@") for s in backend_review))

    def test_external_copy_preserves_retired_model_but_upgrades_current_model(self):
        from vibebaton.presets import load_preset, presets_dir

        path = self.root / "flagship_4tier.baton.json"
        path.write_bytes((presets_dir() / path.name).read_bytes())
        models = sample_models(retired=True)
        for graph in (load_preset(path, models=models),
                      load_preset("flagship_4tier", directory=self.root, models=models)):
            self.assertEqual(
                [n.config["model"] for n in graph.nodes if n.config.get("provider") == "codex_sub"],
                ["gpt-6.3-sol@medium", "gpt-6.2-astra@xhigh"],
            )

    def test_synced_without_provider_listing_cannot_be_auto_adopted(self):
        entry = next(e for e in sample_models() if e["id"] == "gpt-6.4-astra")
        del entry["provider_listed"]
        self.assertFalse(catalog.is_auto_adoptable("codex_sub", entry))

    def test_preset_preserves_out_of_catalog_custom_model_verbatim(self):
        from vibebaton.presets import load_preset

        preset_path = self.root / "custom.baton.json"
        preset_payload = json.loads(json.dumps(load_preset("flagship_4tier").to_dict()))
        for node in preset_payload["nodes"]:
            if node.get("config", {}).get("provider") == "codex_sub":
                node["config"]["model"] = "gpt-6.1-astra@high"
                break
        preset_path.write_text(json.dumps(preset_payload), encoding="utf-8")

        loaded = load_preset(preset_path, models=catalog.BUNDLED_MODELS)
        codex_models = [n.config["model"] for n in loaded.nodes if n.config.get("provider") == "codex_sub"]
        self.assertIn("gpt-6.1-astra@high", codex_models)

        retired_models = sample_models(retired=True)
        shipped_upgraded = load_preset("flagship_4tier", models=retired_models)
        shipped_codex = [n.config["model"] for n in shipped_upgraded.nodes if n.config.get("provider") == "codex_sub"]
        self.assertTrue(any(m.startswith("gpt-6.4-astra@") for m in shipped_codex))


if __name__ == "__main__":
    unittest.main()

"""Scene mode contracts for plan domains and saved scene tables."""

from __future__ import annotations

import unittest
from copy import deepcopy
from dataclasses import fields
from unittest.mock import patch

from tests.test_effort_invariants import fixture_catalog, no_data_catalog
from vibebaton import model_catalog, panel_ranking, scene_mode
from vibebaton.schemas import TaskSpec
from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot


# TaskSpec domain serialization.


class TaskSpecDomainTests(unittest.TestCase):
    def test_domain_is_appended_after_pinned(self) -> None:
        self.assertEqual([field.name for field in fields(TaskSpec)][-2:], ["pinned", "domain"])

    def test_from_dict_accepts_only_normalized_domains(self) -> None:
        base = {"id": "T1", "title": "Update component"}
        cases = (
            ({"domain": " Frontend "}, "frontend"),
            ({"domain": "front-end"}, None),
            ({"domain": 3}, None),
            ({}, None),
        )
        for extra, expected in cases:
            with self.subTest(extra=extra):
                self.assertEqual(TaskSpec.from_dict({**base, **extra}).domain, expected)

    def test_to_dict_omits_unset_domain(self) -> None:
        self.assertNotIn("domain", TaskSpec("T1", "Update component").to_dict())

    def test_explicit_domain_round_trips(self) -> None:
        task = TaskSpec("T1", "Update component", domain="frontend", pinned=True)
        payload = task.to_dict()
        self.assertEqual(payload["domain"], "frontend")
        self.assertEqual(TaskSpec.from_dict(payload), task)


# Domain inference and scene selection.


class DomainInferenceTests(unittest.TestCase):
    def test_classify_path(self) -> None:
        cases = {
            "web/src/i18n/messages.ts": "copy",
            "web/src/api/client.ts": "frontend",
            "web/**": "frontend",
            "src/app/Button.tsx": "frontend",
            r"WEB\Src\A.TSX": "frontend",
            "docs/guide/intro.html": "copy",
            "**/*.md": "copy",
            "Makefile": "backend",
            "src/vibebaton/engine.py": "backend",
            "tests/test_x.py": "backend",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(scene_mode.classify_path(path), expected)

    def test_majority_and_tie_break(self) -> None:
        cases = (
            ([], None),
            (["Makefile", "docs/a.md", "docs/b.md"], "copy"),
            (["web/**", "src/app/Button.tsx", "docs/a.md"], "frontend"),
            (["web/**", "Makefile"], "backend"),
            (["docs/a.md", "web/**", "Makefile"], "backend"),
            (["docs/a.md", "web/**"], "frontend"),
        )
        for paths, expected in cases:
            with self.subTest(paths=paths):
                self.assertEqual(scene_mode.majority_domain(paths), expected)

    def test_paths_in_text(self) -> None:
        cases = (
            ("`web/src/api/client.ts`", ["web/src/api/client.ts"]),
            ("`README.md`", []),
            ("`GET /api/runs/{id}`", []),
            ("`store.get_events`", []),
            ("Update `src/app/Button.tsx` and `docs/**/*.md`.", ["src/app/Button.tsx", "docs/**/*.md"]),
            (r"Fix `WEB\Src\A.TSX`.", [r"WEB\Src\A.TSX"]),
            ("Skip `web/**`, `src/name.toolong` and `web/a b.css`.", []),
            ("Skip `web/\nApp.tsx`.", []),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(scene_mode.paths_in_text(text), expected)

    def test_unclosed_backtick_cannot_consume_next_line_path(self) -> None:
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                description = f"Unclosed `span{newline}Update `web/App.tsx`."
                self.assertEqual(scene_mode.paths_in_text(description), ["web/App.tsx"])
                task = TaskSpec("T1", "Update the app", description=description)
                self.assertEqual(scene_mode.infer_domain(task), ("frontend", "text"))

    def test_infer_domain_prefers_planner_paths_text_then_default(self) -> None:
        title = "Update `web/src/App.tsx`"
        cases = (
            (TaskSpec("T1", title, allowed_paths=["docs/intro.md"], domain="backend"), ("backend", "planner")),
            (TaskSpec("T1", title, allowed_paths=["docs/intro.md"]), ("copy", "paths")),
            (TaskSpec("T1", title, description="Edit `docs/guide.md`."), ("copy", "text")),
            (TaskSpec("T1", title), ("backend", "default")),
            (TaskSpec("T1", "Update greeting", description="Edit `locales/en.json`."), ("copy", "text")),
            (TaskSpec("T1", "Update greeting"), ("backend", "default")),
        )
        for task, expected in cases:
            with self.subTest(task=task):
                self.assertEqual(scene_mode.infer_domain(task), expected)

    def test_scene_for_execution_roles(self) -> None:
        self.assertEqual(scene_mode.DOMAINS, ("backend", "frontend", "copy"))
        for domain in scene_mode.DOMAINS:
            with self.subTest(domain=domain):
                self.assertEqual(scene_mode.scene_for(domain, "critical_executor"), f"{domain}_core")
                self.assertEqual(scene_mode.scene_for(domain, "bulk_worker"), f"{domain}_bulk")
                self.assertIsNone(scene_mode.scene_for(domain, "micro_orchestrator"))


# Scene table validation.


class SceneTableValidationTests(unittest.TestCase):
    def test_completes_missing_scenes_and_slots(self) -> None:
        raw = {"frontend_bulk": {"review": ["claude_sub:claude-fable-5-2@medium"]}}
        expected = {
            "backend_core": {"review": [], "execute": []},
            "backend_bulk": {"review": [], "execute": []},
            "frontend_core": {"review": [], "execute": []},
            "frontend_bulk": {"review": ["claude_sub:claude-fable-5-2@medium"], "execute": []},
            "copy_core": {"review": [], "execute": []},
            "copy_bulk": {"review": [], "execute": []},
        }
        self.assertEqual(scene_mode.SCENE_IDS, tuple(expected))
        self.assertEqual(scene_mode.validate_scene_table(raw), expected)

    def test_rejects_invalid_table_shapes(self) -> None:
        cases = {
            "not a table": [],
            "unknown scene": {"desktop_core": {}},
            "scene is not a dict": {"backend_core": []},
            "unknown slot": {"backend_core": {"build": []}},
            "slot is not a list": {"backend_core": {"review": "p:m"}},
            "slot item is not a str": {"backend_core": {"review": ["p:m", 3]}},
            "over four distinct targets": {"backend_core": {"review": ["p:a", "p:b", "p:c", "p:d", "p:e"]}},
        }
        for case, raw in cases.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                scene_mode.validate_scene_table(raw)

    def test_rejects_invalid_target_specs(self) -> None:
        for spec in (
            "model", ":model", "provider:", "provider:model@", " provider:model@ ",
            "codex_sub:@high", "codex_sub: \t@high",
        ):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                scene_mode.validate_scene_table({"backend_core": {"review": [spec]}})

    def test_accepts_target_without_effort(self) -> None:
        spec = "codex_sub:gpt-6.2-astra"
        table = scene_mode.validate_scene_table({"backend_core": {"review": [spec]}})
        self.assertEqual(table["backend_core"]["review"], [spec])

    def test_strips_and_deduplicates_before_counting(self) -> None:
        raw = {"backend_core": {"review": [" p:b ", "p:a", "p:b", "p:c", "p:d", "p:a "]}}
        table = scene_mode.validate_scene_table(raw)
        self.assertEqual(table["backend_core"]["review"], ["p:b", "p:a", "p:c", "p:d"])
        self.assertEqual(raw["backend_core"]["review"][0], " p:b ")

    def test_golden_example_routes_a_plan_task_to_its_scene(self) -> None:
        task = TaskSpec.from_dict({
            "id": "T1",
            "title": "Update the button",
            "tier": "critical",
            "allowed_paths": ["web/src/Button.tsx"],
        })
        table = scene_mode.validate_scene_table({
            "frontend_core": {"execute": [" claude_sub:claude-opus-5-5@high "]},
        })

        domain, source = scene_mode.infer_domain(task)
        scene = scene_mode.scene_for(domain, task.assignee_role)

        self.assertEqual((domain, source, scene), ("frontend", "paths", "frontend_core"))
        self.assertEqual(table["frontend_core"], {
            "review": [],
            "execute": ["claude_sub:claude-opus-5-5@high"],
        })


# M1-T2: Recommendation and offer tests.


def _scene_snapshot(
    catalog: list[model_catalog.ModelCatalogEntry], *, agy_ready: bool = True,
) -> ReadinessSnapshot:
    return ReadinessSnapshot(
        providers=(
            ProviderReadiness("codex_sub", "cli", True, True),
            ProviderReadiness("dsh_opencode", "cli", True, True),
            ProviderReadiness("claude_sub", "cli", True, True),
            ProviderReadiness("agy_sub", "cli", True, agy_ready),
        ),
        catalog=tuple(catalog),
    )


def _copy_ranking(label: str) -> dict:
    ranks = {panel_ranking.normalize_model_name(label): 2}
    return {"as_of": "2026-12-10", "boards": {"UX & Copy": {"ranks": ranks}}}


class SceneRecommendationTests(unittest.TestCase):
    def test_line_lookup_tracks_listed_providers_per_call(self) -> None:
        catalog = fixture_catalog()
        opus = next(entry for entry in catalog if entry["id"] == "claude-opus-5-5")
        successor = {**opus, "id": "claude-opus-5-6", "status": "synced", "provider_listed": []}
        snapshot = _scene_snapshot([successor, *catalog])
        resolve = model_catalog.latest_in_line
        for listed in ([], ["agy_sub", "claude_sub", "agy_sub"]):
            successor["provider_listed"] = listed
            with patch.object(model_catalog, "latest_in_line", wraps=resolve) as lookup:
                result = scene_mode.recommend_scene_table(snapshot)
            self.assertTrue(lookup.called)
            for (provider, model, candidates), _ in lookup.call_args_list:
                expected = [entry for entry in snapshot.catalog if provider in entry.get("provider_listed", ())
                            and model_catalog.model_line(entry["id"]) == model_catalog.model_line(model)]
                self.assertEqual(list(candidates), expected)
                self.assertEqual(resolve(provider, model, candidates), resolve(provider, model, snapshot.catalog))
            chosen = successor if listed else opus
            self.assertEqual(result["table"]["frontend_core"]["execute"][0], f"claude_sub:{chosen['id']}@high")

    def test_defaults_keep_all_twelve_preferred_targets(self) -> None:
        ranking = _copy_ranking("Claude Opus 5.5")
        result = scene_mode.recommend_scene_table(_scene_snapshot(fixture_catalog()), ranking)
        table = result["table"]
        preferred = {scene: [slots["review"][0], slots["execute"][0]] for scene, slots in table.items()}
        self.assertEqual(preferred, {
            "backend_core": ["codex_sub:gpt-6.2-astra@xhigh", "codex_sub:gpt-6.2-sol@high+fast"],
            "backend_bulk": ["codex_sub:gpt-6.2-sol@max", "dsh_opencode:deepseek-v4.1-flash@max"],
            "frontend_core": ["claude_sub:claude-fable-5-2@high", "claude_sub:claude-opus-5-5@high"],
            "frontend_bulk": ["claude_sub:claude-fable-5-2@medium", "claude_sub:claude-opus-5-5@medium"],
            "copy_core": ["agy_sub:gemini-4-carbon@medium", "agy_sub:gemini-4-neon@medium"],
            "copy_bulk": ["agy_sub:gemini-4-neon@high", "agy_sub:gemini-4-hydrogen@high"],
        })
        self.assertEqual(result["sources"], {
            scene: {"review": "default", "execute": "default"} for scene in scene_mode.SCENE_IDS
        })
        self.assertEqual(table["frontend_core"]["execute"], [
            "claude_sub:claude-opus-5-5@high", "agy_sub:claude-opus-5-5@high",
        ])
        self.assertEqual(table["frontend_bulk"]["execute"], [
            "claude_sub:claude-opus-5-5@medium", "agy_sub:claude-opus-5-5@medium",
        ])
        self.assertIsNone(result["ranking_as_of"])

    def test_defaults_correct_effort_without_tool_data(self) -> None:
        result = scene_mode.recommend_scene_table(_scene_snapshot(no_data_catalog()), None)
        self.assertEqual(result["table"]["backend_core"]["review"][0], "codex_sub:gpt-6.2-astra@high")
        self.assertEqual(result["sources"]["backend_core"]["review"], "default")

    def test_bundled_catalog_is_only_used_when_the_snapshot_catalog_is_missing(self) -> None:
        providers = (ProviderReadiness("codex_sub", "cli", True, True),)
        bundled = scene_mode.recommend_scene_table(ReadinessSnapshot(providers=providers))
        self.assertEqual(bundled["table"]["backend_core"]["review"], ["codex_sub:gpt-6.2-astra@high"])

        empty = scene_mode.recommend_scene_table(ReadinessSnapshot(providers=providers, catalog=()))
        self.assertEqual(empty["table"], scene_mode.validate_scene_table({}))

    def test_golden_example_fills_copy_slots_from_their_board(self) -> None:
        snapshot = _scene_snapshot(fixture_catalog(), agy_ready=False)
        ranking = {"as_of": "2026-12-10", "boards": {"UX & Copy": {"ranks": {
            panel_ranking.normalize_model_name("Claude Opus 5.5"): 2,
            panel_ranking.normalize_model_name("Claude Fable 5.2"): 6,
            panel_ranking.normalize_model_name("Claude Sonnet 5.5"): 27,
        }}}}
        result = scene_mode.recommend_scene_table(snapshot, ranking)
        self.assertEqual(result["table"]["copy_core"], {
            "review": ["claude_sub:claude-opus-5-5@medium"],
            "execute": ["claude_sub:claude-fable-5-2@medium"],
        })
        self.assertEqual(result["table"]["copy_bulk"]["execute"], ["claude_sub:claude-sonnet-5-5@high"])
        self.assertEqual(result["sources"]["copy_core"], {"review": "ranking", "execute": "ranking"})
        self.assertEqual(result["sources"]["copy_bulk"]["execute"], "ranking")
        self.assertEqual(result["ranking_as_of"], ranking["as_of"])
        self.assertEqual(scene_mode.validate_scene_table(result["table"]), result["table"])

    def test_missing_ranking_uses_ready_provider_order_then_catalog_rank(self) -> None:
        result = scene_mode.recommend_scene_table(_scene_snapshot(fixture_catalog(), agy_ready=False), None)
        self.assertEqual(result["table"]["copy_core"], {
            "review": ["codex_sub:gpt-6.2-astra@xhigh"],
            "execute": ["codex_sub:gpt-6.2-sol@max"],
        })
        self.assertEqual(result["table"]["copy_bulk"]["execute"], ["codex_sub:gpt-6.2-sol@max"])
        self.assertEqual(result["sources"]["copy_core"], {"review": "catalog", "execute": "catalog"})
        self.assertEqual(result["sources"]["copy_bulk"]["execute"], "catalog")
        self.assertIsNone(result["ranking_as_of"])

    def test_core_reviews_stay_empty_without_a_flagship(self) -> None:
        catalog = [entry for entry in fixture_catalog() if entry["cost_tier"] in {"eco", "standard"}]
        result = scene_mode.recommend_scene_table(_scene_snapshot(catalog), None)
        for domain in scene_mode.DOMAINS:
            with self.subTest(domain=domain):
                self.assertEqual(result["table"][f"{domain}_core"]["review"], [])
                self.assertEqual(result["sources"][f"{domain}_core"]["review"], "none")

    def test_default_and_fill_use_their_own_provider_order_with_cli_fallbacks(self) -> None:
        opus = next(entry for entry in fixture_catalog() if entry["id"] == "claude-opus-5-5")
        snapshot = ReadinessSnapshot(
            providers=(
                ProviderReadiness("agy_sub", "cli", True, True),
                ProviderReadiness("claude_sub", "cli", True, True),
            ),
            catalog=(opus,),
        )

        result = scene_mode.recommend_scene_table(snapshot)

        self.assertEqual(result["table"]["frontend_core"]["execute"], [
            "claude_sub:claude-opus-5-5@high", "agy_sub:claude-opus-5-5@high",
        ])
        fill = ["agy_sub:claude-opus-5-5@medium", "claude_sub:claude-opus-5-5@medium"]
        self.assertEqual(result["table"]["copy_core"], {"review": fill, "execute": fill})
        self.assertEqual(result["sources"]["copy_core"], {"review": "catalog", "execute": "catalog"})

    def test_recommendations_keep_four_distinct_targets_in_provider_order(self) -> None:
        opus = next(entry for entry in fixture_catalog() if entry["id"] == "claude-opus-5-5")
        providers = ("claude_sub", "agy_sub", "cli_a", "cli_b", "cli_c")
        opus["providers"] = ["claude_sub", "agy_sub", "agy_sub", "cli_a", "cli_b", "cli_c"]
        opus["provider_efforts"] = {provider: ["medium", "high"] for provider in providers}
        opus["provider_defaults"] = {provider: "medium" for provider in providers}
        ready_order = ("cli_c", "cli_b", "cli_a", "agy_sub", "claude_sub")
        snapshot = ReadinessSnapshot(
            providers=tuple(ProviderReadiness(provider, "cli", True, True) for provider in ready_order),
            catalog=(opus,),
        )
        ranking = _copy_ranking(opus["label"])

        result = scene_mode.recommend_scene_table(snapshot, ranking)
        for scene, slot, source, expected in (
            ("frontend_core", "execute", "default", [
                "claude_sub:claude-opus-5-5@high", "agy_sub:claude-opus-5-5@high",
                "cli_a:claude-opus-5-5@high", "cli_b:claude-opus-5-5@high",
            ]),
            ("copy_core", "review", "ranking", [
                "cli_c:claude-opus-5-5@medium", "claude_sub:claude-opus-5-5@medium",
                "agy_sub:claude-opus-5-5@medium", "cli_a:claude-opus-5-5@medium",
            ]),
        ):
            with self.subTest(scene=scene, slot=slot):
                self.assertEqual(result["sources"][scene][slot], source)
                self.assertEqual(result["table"][scene][slot], expected)
        self.assertEqual(scene_mode.validate_scene_table(result["table"]), result["table"])

    def test_http_provider_is_a_candidate_but_never_an_automatic_fallback(self) -> None:
        snapshot = ReadinessSnapshot(
            providers=(
                ProviderReadiness("codex_sub", "cli", True, True),
                ProviderReadiness("openai_http", "http", True, True),
            ),
            catalog=tuple(fixture_catalog()),
        )
        result = scene_mode.recommend_scene_table(snapshot, None)
        self.assertIn(("openai_http", "gpt-6.2-astra"), {
            (provider, entry["id"]) for provider, entry in scene_mode.usable_targets(snapshot)
        })
        for scene, source in (("backend_core", "default"), ("copy_core", "catalog")):
            with self.subTest(scene=scene):
                self.assertEqual(result["table"][scene]["review"], ["codex_sub:gpt-6.2-astra@xhigh"])
                self.assertEqual(result["sources"][scene]["review"], source)

    def test_rank_fill_emits_a_valid_spec_for_a_target_without_effort(self) -> None:
        catalog = deepcopy(fixture_catalog())
        entry = next(entry for entry in catalog if entry["id"] == "claude-opus-5-5")
        entry["provider_efforts"]["claude_sub"] = []
        snapshot = _scene_snapshot(catalog, agy_ready=False)
        ranking = _copy_ranking(entry["label"])

        result = scene_mode.recommend_scene_table(snapshot, ranking)

        self.assertEqual(result["table"]["copy_core"]["review"], ["claude_sub:claude-opus-5-5"])
        self.assertEqual(result["sources"]["copy_core"]["review"], "ranking")
        self.assertEqual(scene_mode.validate_scene_table(result["table"]), result["table"])
        option = next(option for option in scene_mode.target_options(snapshot)
                      if option["provider"] == "claude_sub" and option["model"] == entry["id"])
        self.assertEqual((option["efforts"], option["default_effort"]), ([], ""))

    def test_offer_counts_distinct_models_and_families(self) -> None:
        catalog = fixture_catalog()
        claude = [entry for entry in catalog if entry["status"] == "latest" and entry["family"] == "claude"]
        astra = next(entry for entry in catalog if entry["id"] == "gpt-6.2-astra")
        for entries, models, families, eligible in (
            ([*claude[:3], astra], 4, 2, True),
            ([*claude[:2], astra], 3, 2, False),
            (claude, 4, 1, False),
        ):
            with self.subTest(models=models, families=families):
                self.assertEqual(scene_mode.scene_offer(_scene_snapshot(entries)), {
                    "eligible": eligible, "usable_models": models, "families": families,
                })


# M1-T2: Target options and normalization tests.


class SceneOptionsAndNormalizationTests(unittest.TestCase):
    def test_options_only_include_latest_targets_in_ready_provider_and_catalog_order(self) -> None:
        catalog = fixture_catalog()
        snapshot = _scene_snapshot(catalog, agy_ready=False)
        targets = [
            (provider, entry)
            for provider in ("codex_sub", "dsh_opencode", "claude_sub")
            for entry in catalog
            if entry["status"] == "latest" and provider in entry["providers"]
        ]
        self.assertTrue(targets)
        self.assertEqual(scene_mode.usable_targets(snapshot), targets)
        self.assertEqual(scene_mode.target_options(snapshot), [
            {
                "provider": provider, "model": entry["id"], "label": entry["label"], "family": entry["family"],
                "efforts": entry["provider_efforts"][provider], "default_effort": entry["provider_defaults"][provider],
            }
            for provider, entry in targets
        ])

    def test_normalization_drops_unready_targets_and_deduplicates_corrections(self) -> None:
        table = scene_mode.validate_scene_table({"frontend_core": {"execute": [
            "agy_sub:claude-opus-5-5@high",
            "claude_sub:claude-opus-5-5@ultra",
            "claude_sub:claude-fable-5-2@high",
            "claude_sub:claude-opus-5-5@max",
        ]}})
        normalized, adjustments = scene_mode.normalize_scene_table(
            table, _scene_snapshot(fixture_catalog(), agy_ready=False),
        )

        self.assertEqual(normalized, scene_mode.validate_scene_table({"frontend_core": {"execute": [
            "claude_sub:claude-opus-5-5@max", "claude_sub:claude-fable-5-2@high",
        ]}}))
        self.assertEqual(adjustments, [
            {
                "scene": "frontend_core", "slot": "execute", "before": "agy_sub:claude-opus-5-5@high",
                "after": "", "reason": "provider_not_ready",
            },
            {
                "scene": "frontend_core", "slot": "execute", "before": "claude_sub:claude-opus-5-5@ultra",
                "after": "claude_sub:claude-opus-5-5@max", "reason": "effort_adjusted",
            },
        ])
        self.assertEqual(len(table["frontend_core"]["execute"]), 4)

    def test_synced_current_generation_models_are_usable_while_legacy_synced_are_excluded(self) -> None:
        catalog = list(fixture_catalog())
        astra = next(entry for entry in catalog if entry["id"] == "gpt-6.2-astra")
        new_flagship = {**astra, "id": "gpt-6.3-astra", "label": "GPT-6.3 Astra", "status": "synced"}
        old_synced = {
            **new_flagship,
            "id": "gpt-3.5-turbo",
            "label": "GPT-3.5 Turbo",
            "cost_tier": "eco",
            "rank": 99,
        }
        snapshot = _scene_snapshot([new_flagship, *catalog, old_synced], agy_ready=False)
        option_ids = [opt["model"] for opt in scene_mode.target_options(snapshot) if opt["provider"] == "codex_sub"]
        self.assertIn("gpt-6.3-astra", option_ids)
        self.assertNotIn("gpt-3.5-turbo", option_ids)

    def test_opencode_cli_uses_channel_qualified_options_without_affecting_offer_or_recommendation(self) -> None:
        bare_catalog = list(fixture_catalog())
        providers = (
            ProviderReadiness("codex_sub", "cli", True, True),
            ProviderReadiness("opencode_cli", "cli", True, True),
        )
        fallback_snapshot = ReadinessSnapshot(providers=providers, catalog=tuple(bare_catalog))
        fallback_ids = [o["model"] for o in scene_mode.target_options(fallback_snapshot) if o["provider"] == "opencode_cli"]
        self.assertEqual(fallback_ids, ["deepseek-v4.1-flash", "deepseek-v4.1-flash-fast", "deepseek-v4-pro"])

        channel = {
            "providers": ["opencode_cli"],
            "provider_listed": [],
            "status": "synced",
            "rank": 50,
            "effort_sources": {"opencode_cli": "opencode_api"},
        }
        qualified_entries = [
            {
                **channel,
                "id": "opencode-go/deepseek-v4.1-flash",
                "label": "OpenCode Go · DeepSeek V4.1 Flash",
                "family": "deepseek",
                "cost_tier": "eco",
                "efforts": ["low", "high", "max"],
                "default_effort": "high",
                "provider_efforts": {"opencode_cli": ["low", "high", "max"]},
            },
            {
                **channel,
                "id": "opencode/gpt-5.6-luna",
                "label": "OpenCode API · GPT-5.6 Luna",
                "family": "openai",
                "cost_tier": "standard",
                "efforts": ["low", "medium", "high"],
                "default_effort": "high",
                "provider_efforts": {"opencode_cli": ["low", "medium", "high"]},
            },
            {
                **channel,
                "id": "opencode/big-pickle",
                "label": "OpenCode Free · Big Pickle",
                "family": "opencode",
                "cost_tier": "eco",
                "efforts": [],
                "default_effort": "",
                "provider_efforts": {"opencode_cli": []},
            },
        ]
        qualified_snapshot = ReadinessSnapshot(providers=providers, catalog=tuple([*bare_catalog, *qualified_entries]))
        oc_options = [o for o in scene_mode.target_options(qualified_snapshot) if o["provider"] == "opencode_cli"]
        self.assertEqual(
            [(o["model"], o["label"], o["efforts"], o["default_effort"]) for o in oc_options],
            [
                ("opencode-go/deepseek-v4.1-flash", "OpenCode Go · DeepSeek V4.1 Flash", ["low", "high", "max"], "high"),
                ("opencode/gpt-5.6-luna", "OpenCode API · GPT-5.6 Luna", ["low", "medium", "high"], "high"),
                ("opencode/big-pickle", "OpenCode Free · Big Pickle", [], ""),
            ],
        )
        # usable_targets, scene_offer, and recommend_scene_table stay unchanged for opencode_cli.
        self.assertEqual(scene_mode.usable_targets(qualified_snapshot), scene_mode.usable_targets(fallback_snapshot))
        self.assertEqual(scene_mode.scene_offer(qualified_snapshot), scene_mode.scene_offer(fallback_snapshot))
        self.assertEqual(
            scene_mode.recommend_scene_table(qualified_snapshot),
            scene_mode.recommend_scene_table(fallback_snapshot),
        )

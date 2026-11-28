"""The panel picked from the ready providers: who is chosen, at what effort, and when it is refused."""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path

from vibebaton.config import HotReloadConfig, PanelMemberConfig, parse_config_dict
from vibebaton.model_catalog import BUNDLED_MODELS, ensure_resolved
from vibebaton.panel import (
    SHIPPED_DEFAULT_MEMBERS,
    build_auto_panel_settings,
    panel_effort,
    panel_is_customized,
)
from vibebaton.panel_ranking import normalize_model_name
from vibebaton.workflow_recommend import (
    LaunchSelectionError, build_readiness_snapshot, recommend_workflow, validate_launch_selection,
)

from tests.test_workflow_recommend import example_scan

MODELS = ensure_resolved(list(BUNDLED_MODELS))


def config(*, members: tuple[tuple[str, str, str, str], ...] = SHIPPED_DEFAULT_MEMBERS,
           synthesizer: tuple[str, str] = ("claude_sub", "sonnet@high")):
    return parse_config_dict({
        "providers": {
            "claude_sub": {"command": ["claude"]}, "codex_sub": {"command": ["codex"]},
            "agy_sub": {"command": ["agy"]}, "dsh_opencode": {"command": ["dsh"]},
            "gemini_http": {"type": "http", "base_url": "https://example.test/v1", "api_key_env": "GEMINI_API_KEY"},
        },
        "roles": {"tactical_planner": {"provider": "claude_sub", "model": "opus@high"}},
        "panel": {
            "enabled": True, "synthesizer_provider": synthesizer[0], "synthesizer_model": synthesizer[1],
            "members": [{"id": i, "perspective": p, "provider": provider, "model": model}
                        for i, p, provider, model in members],
        },
    })


def ranking(**boards: list[str]) -> dict:
    names = {"ux": "UX & Copy", "visual": "Visual & Structure", "source": "Source & Safety"}
    return {"as_of": "2026-11-23", "boards": {
        names[key]: {"as_of": "2026-11-23", "ranks": {normalize_model_name(n): i + 1 for i, n in enumerate(order)}}
        for key, order in boards.items()
    }}


def chosen(settings) -> list[tuple[str, str, str]]:
    return [(m.perspective, m.provider, m.model) for m in settings.members]


ARENA = ranking(
    ux=["Gemini 4 Carbon", "Claude Opus 5.5", "Claude Fable 5.2", "GPT-6.2 Astra", "DeepSeek V4.1 Flash"],
    visual=["Claude Fable 5.2", "Claude Opus 5.5", "Gemini 4 Carbon", "GPT-6.2 Astra", "DeepSeek V4.1 Flash"],
    source=["GPT-6.2 Sol", "Claude Opus 5.5", "Gemini 4 Carbon", "DeepSeek V4.1 Flash"],
)


class EffortTests(unittest.TestCase):
    def test_medium_else_the_next_level_up_else_the_nearest_below(self) -> None:
        self.assertEqual(panel_effort(["low", "medium", "high"]), "medium")
        self.assertEqual(panel_effort(["low", "high", "max"]), "high")
        self.assertEqual(panel_effort(["high", "max"]), "high")
        self.assertEqual(panel_effort(["minimal", "low"]), "low")
        self.assertEqual(panel_effort([]), "")


class AutoTeamTests(unittest.TestCase):
    def test_each_angle_takes_the_best_model_of_a_family_not_used_yet(self) -> None:
        settings = build_auto_panel_settings(
            config(), ["claude_sub", "codex_sub", "gemini_http", "dsh_opencode"], MODELS, ARENA)
        self.assertEqual(chosen(settings), [
            ("UX & Copy", "gemini_http", "gemini-4-carbon@medium"),
            ("Visual & Structure", "claude_sub", "claude-fable-5-2@medium"),
            ("Source & Safety", "codex_sub", "gpt-6.2-sol@medium"),
        ])
        self.assertEqual([m.id for m in settings.members], ["ux_copy", "visual_structure", "source_safety"])
        # A failed specialist falls back to the other two picks.
        self.assertEqual([(t.provider, t.model) for t in settings.members[0].fallback],
                         [("claude_sub", "claude-fable-5-2@medium"), ("codex_sub", "gpt-6.2-sol@medium")])

    def test_two_families_still_cover_three_angles_with_different_models(self) -> None:
        settings = build_auto_panel_settings(config(), ["claude_sub", "dsh_opencode"], MODELS, ARENA)
        picks = chosen(settings)
        self.assertEqual(len(picks), 3)
        self.assertEqual(picks[0], ("UX & Copy", "claude_sub", "claude-opus-5-5@medium"))
        # DeepSeek V4.1 Flash has no medium effort: the next level up is used.
        self.assertEqual(picks[1], ("Visual & Structure", "dsh_opencode", "deepseek-v4.1-flash@high"))
        self.assertEqual(len({model for _, _, model in picks}), 3)

    def test_one_provider_with_several_models_is_enough(self) -> None:
        settings = build_auto_panel_settings(config(), ["claude_sub"], MODELS, ARENA)
        self.assertEqual({provider for _, provider, _ in chosen(settings)}, {"claude_sub"})
        self.assertEqual(len({model for _, _, model in chosen(settings)}), 3)

    def test_fewer_than_two_models_is_refused(self) -> None:
        only_opus = [m for m in MODELS if m["id"] == "claude-opus-5-5"]
        self.assertIsNone(build_auto_panel_settings(config(), ["claude_sub"], only_opus, ARENA))
        # The same model through two tools is still one model.
        self.assertIsNone(build_auto_panel_settings(config(), ["claude_sub", "agy_sub"], only_opus, ARENA))
        self.assertIsNone(build_auto_panel_settings(config(), [], MODELS, ARENA))

    def test_exactly_two_models_repeat_the_better_one(self) -> None:
        two = [m for m in MODELS if m["id"] in ("claude-opus-5-5", "gpt-6.2-sol")]
        picks = chosen(build_auto_panel_settings(config(), ["claude_sub", "codex_sub"], two, ARENA))
        self.assertEqual([model for _, _, model in picks],
                         ["claude-opus-5-5@medium", "gpt-6.2-sol@medium", "gpt-6.2-sol@medium"])

    def test_without_a_ranking_the_catalog_order_decides(self) -> None:
        first = build_auto_panel_settings(config(), ["dsh_opencode", "codex_sub", "claude_sub"], MODELS, None)
        again = build_auto_panel_settings(config(), ["claude_sub", "codex_sub", "dsh_opencode"], MODELS, None)
        self.assertEqual(chosen(first), chosen(again))
        self.assertEqual(chosen(first), [
            ("UX & Copy", "claude_sub", "claude-fable-5-2@medium"),
            ("Visual & Structure", "codex_sub", "gpt-6.2-astra@medium"),
            ("Source & Safety", "dsh_opencode", "deepseek-v4.1-flash@high"),
        ])

    def test_an_unlisted_model_comes_after_the_listed_ones(self) -> None:
        board = ranking(ux=["GPT-6.2 Sol"], visual=["GPT-6.2 Sol"], source=["GPT-6.2 Sol"])
        picks = chosen(build_auto_panel_settings(config(), ["claude_sub", "codex_sub"], MODELS, board))
        self.assertEqual(picks[0], ("UX & Copy", "codex_sub", "gpt-6.2-sol@medium"))
        self.assertEqual(picks[1][1], "claude_sub")

    def test_the_configured_synthesizer_is_kept_while_ready_else_a_cheap_ready_model(self) -> None:
        kept = build_auto_panel_settings(config(), ["claude_sub", "codex_sub"], MODELS, ARENA)
        self.assertEqual((kept.synthesizer_provider, kept.synthesizer_model), ("claude_sub", "sonnet@high"))
        picked = build_auto_panel_settings(config(), ["codex_sub", "dsh_opencode"], MODELS, ARENA)
        self.assertEqual((picked.synthesizer_provider, picked.synthesizer_model), ("codex_sub", "gpt-6.1-terra@medium"))

    def test_only_the_shipped_default_members_count_as_not_customized(self) -> None:
        self.assertFalse(panel_is_customized(config()))
        own = (("ux_copy", "UX & Copy", "claude_sub", "sonnet@high"), *SHIPPED_DEFAULT_MEMBERS[1:])
        self.assertTrue(panel_is_customized(config(members=own)))
        cfg = config()
        self.assertFalse(panel_is_customized(replace(cfg, panel=replace(cfg.panel, members=[]))))
        self.assertTrue(panel_is_customized(replace(cfg, panel=replace(
            cfg.panel, members=[PanelMemberConfig("legal", "Licensing", "claude_sub", "opus@high")]))))

    def test_the_shipped_example_config_is_not_customized(self) -> None:
        # SHIPPED_DEFAULT_MEMBERS must follow baton.example.toml, or every new project would look customized.
        example = HotReloadConfig(Path(__file__).resolve().parents[1] / "baton.example.toml").current
        self.assertEqual(len(example.panel.members), 3)
        self.assertFalse(panel_is_customized(example))


class SnapshotTests(unittest.TestCase):
    def test_the_recommendation_lists_the_picked_specialists_and_the_ranking_date(self) -> None:
        snapshot = build_readiness_snapshot(Path("."), config(), scan_result=example_scan(("claude", "codex")),
                                            models=MODELS, panel_ranking=ARENA)
        self.assertIsNone(snapshot.panel_error)
        self.assertEqual(set(snapshot.panelist_providers), {"claude_sub", "codex_sub"})
        self.assertEqual(snapshot.panel_plan["source"], "auto")
        for size in ("small", "large"):
            result = recommend_workflow(size, snapshot)
            self.assertIsNone(result.panel_blocked)
            self.assertEqual(result.panel_ranking_as_of, "2026-11-23")
            self.assertEqual([p["perspective"] for p in result.panelists],
                             ["UX & Copy", "Visual & Structure", "Source & Safety"])
            self.assertEqual([(p["provider"], p["model"]) for p in result.panelists],
                             [(m["provider"], m["model"]) for m in snapshot.panel_plan["members"]])
        self.assertEqual(recommend_workflow("large", snapshot).mode, "panel")
        validate_launch_selection("panel", snapshot)

    def test_without_a_ranking_no_date_is_claimed(self) -> None:
        snapshot = build_readiness_snapshot(Path("."), config(), scan_result=example_scan(("claude", "codex")),
                                            models=MODELS)
        self.assertIsNone(recommend_workflow("small", snapshot).panel_ranking_as_of)
        self.assertEqual(len(snapshot.panel_members), 3)

    def test_one_model_blocks_the_panel_at_every_size_and_at_launch(self) -> None:
        only_opus = [m for m in MODELS if m["id"] == "claude-opus-5-5"]
        snapshot = build_readiness_snapshot(Path("."), config(), scan_result=example_scan(("claude",)),
                                            models=only_opus, panel_ranking=ARENA)
        self.assertEqual(snapshot.panel_error, "panel_needs_two_models")
        self.assertEqual(snapshot.panel_members, ())
        self.assertIsNone(snapshot.panel_plan)
        for size in ("small", "medium", "large"):
            result = recommend_workflow(size, snapshot)
            self.assertEqual((result.mode, result.panel_blocked), ("overnight", "panel_needs_two_models"))
        self.assertIn("panel_needs_two_models", recommend_workflow("large", snapshot).explanation_codes)
        with self.assertRaises(LaunchSelectionError) as caught:
            validate_launch_selection("panel", snapshot)
        self.assertEqual(caught.exception.codes, ("panel_needs_two_models",))

    def test_members_the_user_wrote_are_used_as_written(self) -> None:
        own = (("legal", "Licensing", "codex_sub", "gpt-6.2-sol@max"),)
        snapshot = build_readiness_snapshot(Path("."), config(members=own), scan_result=example_scan(("claude", "codex")),
                                            models=MODELS, panel_ranking=ARENA)
        self.assertEqual(snapshot.panel_members,
                         ({"id": "legal", "perspective": "Licensing", "provider": "codex_sub", "model": "gpt-6.2-sol@max"},))
        self.assertEqual(snapshot.panel_plan["source"], "config")
        self.assertIsNone(recommend_workflow("small", snapshot).panel_ranking_as_of)


if __name__ == "__main__":
    unittest.main()

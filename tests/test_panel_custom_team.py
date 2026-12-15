"""The specialists the user chooses for one run: what is accepted, what is refused, and what the launch records."""

from __future__ import annotations

import unittest

from vibebaton.model_catalog import BUNDLED_MODELS, ensure_resolved
from vibebaton.panel import (
    PANEL_CUSTOM_SAME_MODEL,
    PANEL_CUSTOM_UNAVAILABLE,
    build_auto_panel_settings,
    customize_panel_plan,
    panel_plan,
    panel_settings_from_plan,
)

from tests.test_panel_auto_team import ARENA, config

MODELS = ensure_resolved(list(BUNDLED_MODELS))
READY = ["claude_sub", "codex_sub", "gemini_http", "dsh_opencode"]


def auto_plan() -> dict:
    return panel_plan(build_auto_panel_settings(config(), READY, MODELS, ARENA), "auto", "2026-11-23")


def choices(ux: tuple[str, str], visual: tuple[str, str], source: tuple[str, str]) -> list[dict]:
    return [{"id": member_id, "provider": provider, "model": model}
            for member_id, (provider, model) in zip(("ux_copy", "visual_structure", "source_safety"), (ux, visual, source))]


class CustomizePanelPlanTests(unittest.TestCase):
    def test_the_chosen_models_replace_the_planned_ones_and_nothing_else(self) -> None:
        plan = auto_plan()
        custom, error = customize_panel_plan(plan, choices(
            ("claude_sub", "claude-opus-5-5@high"), ("claude_sub", "claude-fable-5-2@medium"),
            ("codex_sub", "gpt-6.2-sol@high")), READY, MODELS)
        self.assertIsNone(error)
        self.assertEqual(custom["source"], "custom")
        self.assertIsNone(custom["ranking_as_of"])
        self.assertEqual([(m["id"], m["perspective"], m["provider"], m["model"]) for m in custom["members"]], [
            ("ux_copy", "UX & Copy", "claude_sub", "claude-opus-5-5@high"),
            ("visual_structure", "Visual & Structure", "claude_sub", "claude-fable-5-2@medium"),
            ("source_safety", "Source & Safety", "codex_sub", "gpt-6.2-sol@high"),
        ])
        self.assertEqual([m["prompt_file"] for m in custom["members"]], [m["prompt_file"] for m in plan["members"]])
        self.assertEqual((custom["synthesizer_provider"], custom["synthesizer_model"]),
                         (plan["synthesizer_provider"], plan["synthesizer_model"]))
        # A failed specialist falls back to the other choices.
        self.assertEqual(custom["members"][0]["fallback"], [
            {"provider": "claude_sub", "model": "claude-fable-5-2@medium"},
            {"provider": "codex_sub", "model": "gpt-6.2-sol@high"},
        ])
        # The engine can run what was recorded.
        settings = panel_settings_from_plan(config().panel, custom)
        self.assertEqual([(m.provider, m.model) for m in settings.members],
                         [("claude_sub", "claude-opus-5-5@high"), ("claude_sub", "claude-fable-5-2@medium"),
                          ("codex_sub", "gpt-6.2-sol@high")])

    def test_two_specialists_may_share_a_model_but_not_all_of_them(self) -> None:
        opus = ("claude_sub", "claude-opus-5-5@high")
        custom, error = customize_panel_plan(auto_plan(), choices(opus, opus, ("codex_sub", "gpt-6.2-sol@high")),
                                             READY, MODELS)
        self.assertIsNone(error)
        self.assertEqual(custom["members"][0]["fallback"], [{"provider": "codex_sub", "model": "gpt-6.2-sol@high"}])
        # The same model at another effort, or through another tool, is still the same model.
        custom, error = customize_panel_plan(auto_plan(), choices(
            opus, ("claude_sub", "claude-opus-5-5@low"), ("claude_sub", "claude-opus-5-5")), READY, MODELS)
        self.assertEqual((custom, error), (None, PANEL_CUSTOM_SAME_MODEL))

    def test_a_choice_that_cannot_run_is_refused(self) -> None:
        good = ("claude_sub", "claude-opus-5-5@high")
        other = ("codex_sub", "gpt-6.2-sol@high")
        for bad in (
            ("agy_sub", "claude-opus-5-5@high"),      # the tool is not ready
            ("claude_sub", "gpt-6.2-sol@high"),       # the tool does not offer this model
            ("claude_sub", "no-such-model"),           # not in the catalog
            ("dsh_opencode", "deepseek-v4.1-flash@medium"),  # the tool does not take this effort
        ):
            with self.subTest(bad=bad):
                self.assertEqual(customize_panel_plan(auto_plan(), choices(good, bad, other), READY, MODELS),
                                 (None, PANEL_CUSTOM_UNAVAILABLE))

    def test_a_malformed_request_is_an_error(self) -> None:
        full = choices(("claude_sub", "claude-opus-5-5@high"), ("claude_sub", "claude-fable-5-2@medium"),
                       ("codex_sub", "gpt-6.2-sol@high"))
        for bad in (None, "ux_copy", full[:2], [*full[:2], full[0]], [*full[:2], {**full[2], "id": "another"}],
                    [*full[:2], {"id": "source_safety", "provider": "codex_sub"}], [*full[:2], "source_safety"]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    customize_panel_plan(auto_plan(), bad, READY, MODELS)

    def test_config_panel_preserves_fallbacks_and_untouched_seats_on_single_upgrade(self) -> None:
        base = {
            "source": "config",
            "ranking_as_of": None,
            "synthesizer_provider": "codex_sub",
            "synthesizer_model": "gpt-6.2-astra@high",
            "synthesizer_prompt": "prompts/panel_synthesize.md",
            "synthesizer_fallback": [],
            "max_concurrency": 3,
            "members": [
                {
                    "id": "ux_copy", "perspective": "UX & Copy",
                    "provider": "codex_sub", "model": "gpt-6.2-astra@high",
                    "prompt_file": "prompts/ux.md", "fallback": [],
                },
                {
                    "id": "visual_structure", "perspective": "Visual & Structure",
                    "provider": "claude_sub", "model": "custom-internal-v1@high",
                    "prompt_file": "prompts/visual.md",
                    "fallback": [{"provider": "claude_sub", "model": "claude-sonnet-5-5@high"}],
                },
                {
                    "id": "source_safety", "perspective": "Source & Safety",
                    "provider": "agy_sub", "model": "gemini-4-carbon@high",
                    "prompt_file": "prompts/source.md",
                    "fallback": [{"provider": "codex_sub", "model": "gpt-6.2-astra@high"}],
                },
            ],
        }
        updated, error = customize_panel_plan(
            base,
            choices(
                ("codex_sub", "gpt-6.2-sol@high"),
                ("claude_sub", "custom-internal-v1@high"),
                ("agy_sub", "gemini-4-carbon@high"),
            ),
            ["codex_sub", "claude_sub"],
            MODELS,
        )
        self.assertIsNone(error)
        assert updated is not None
        self.assertEqual(updated["members"][0]["model"], "gpt-6.2-sol@high")
        self.assertEqual(updated["members"][0]["fallback"], [])
        self.assertEqual(updated["members"][1]["fallback"], [{"provider": "claude_sub", "model": "claude-sonnet-5-5@high"}])
        self.assertEqual(updated["members"][2]["fallback"], [{"provider": "codex_sub", "model": "gpt-6.2-astra@high"}])

        self.assertEqual(
            customize_panel_plan(
                base,
                choices(
                    ("codex_sub", "gpt-6.2-sol@high"),
                    ("claude_sub", "custom-internal-v2@high"),
                    ("agy_sub", "gemini-4-carbon@high"),
                ),
                ["codex_sub", "claude_sub"],
                MODELS,
            ),
            (None, PANEL_CUSTOM_UNAVAILABLE),
        )
        same_plan = {
            **base,
            "members": [
                base["members"][0],
                {**base["members"][1], "provider": "codex_sub", "model": "gpt-6.2-sol@high"},
                {**base["members"][2], "provider": "codex_sub", "model": "gpt-6.2-sol@high"},
            ],
        }
        self.assertEqual(
            customize_panel_plan(
                same_plan,
                choices(
                    ("codex_sub", "gpt-6.2-sol@medium"),
                    ("codex_sub", "gpt-6.2-sol@high"),
                    ("codex_sub", "gpt-6.2-sol@high"),
                ),
                ["codex_sub"],
                MODELS,
            ),
            (None, PANEL_CUSTOM_SAME_MODEL),
        )


if __name__ == "__main__":
    unittest.main()

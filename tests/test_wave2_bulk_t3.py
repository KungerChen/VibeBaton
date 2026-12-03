"""Regression tests for wave 2 bulk task 3: panel model resolution and cache safety."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import model_catalog, panel, panel_ranking
from vibebaton.model_catalog import BUNDLED_MODELS, ensure_resolved

from tests.test_panel_auto_team import config

NOW = 1_795_564_800.0
FEED = {"gpt-7.1": {"litellm_provider": "openai", "mode": "chat"}}


def _plan() -> dict:
    return {
        "source": "auto",
        "ranking_as_of": "2026-11-23",
        "synthesizer_provider": "claude_sub",
        "synthesizer_model": "sonnet@high",
        "members": [
            {"id": "ux_copy", "perspective": "UX & Copy", "provider": "claude_sub",
             "model": "claude-opus-5-5@medium", "prompt_file": "prompts/panel_specialist.md", "fallback": []},
            {"id": "visual_structure", "perspective": "Visual & Structure", "provider": "claude_sub",
             "model": "claude-fable-5-2@medium", "prompt_file": "prompts/panel_specialist.md", "fallback": []},
            {"id": "source_safety", "perspective": "Source & Safety", "provider": "codex_sub",
             "model": "gpt-6.2-sol@medium", "prompt_file": "prompts/panel_specialist.md", "fallback": []},
        ],
    }


def _choices(*targets: tuple[str, str]) -> list[dict[str, str]]:
    member_ids = ("ux_copy", "visual_structure", "source_safety")
    return [
        {"id": member_id, "provider": provider, "model": model}
        for member_id, (provider, model) in zip(member_ids, targets)
    ]


class CustomizePanelModelResolutionTests(unittest.TestCase):
    def test_a_shipped_claude_alias_resolves_to_its_catalog_model(self) -> None:
        custom, error = panel.customize_panel_plan(
            _plan(),
            _choices(
                ("claude_sub", "opus@high"),
                ("claude_sub", "claude-fable-5-2@medium"),
                ("codex_sub", "gpt-6.2-sol@high"),
            ),
            ["claude_sub", "codex_sub"],
            list(BUNDLED_MODELS),
        )
        self.assertIsNone(error)
        assert custom is not None
        self.assertEqual([m["model"] for m in custom["members"]],
                         ["opus@high", "claude-fable-5-2@medium", "gpt-6.2-sol@high"])

    def test_raw_bundled_models_get_their_provider_efforts_resolved(self) -> None:
        custom, error = panel.customize_panel_plan(
            _plan(),
            _choices(
                ("claude_sub", "claude-opus-5-5@high"),
                ("claude_sub", "claude-fable-5-2@medium"),
                ("dsh_opencode", "deepseek-v4.1-flash@max"),
            ),
            ["claude_sub", "dsh_opencode"],
            list(BUNDLED_MODELS),
        )
        self.assertIsNone(error)
        assert custom is not None
        self.assertEqual(custom["members"][2]["model"], "deepseek-v4.1-flash@max")

    def test_an_alias_and_its_full_id_count_as_one_model(self) -> None:
        custom, error = panel.customize_panel_plan(
            _plan(),
            _choices(
                ("claude_sub", "opus@high"),
                ("claude_sub", "claude-opus-5-5@medium"),
                ("claude_sub", "claude-opus-5-5@low"),
            ),
            ["claude_sub"],
            ensure_resolved(list(BUNDLED_MODELS)),
        )
        self.assertEqual((custom, error), (None, panel.PANEL_CUSTOM_SAME_MODEL))


_REPORT = (
    "## Findings\n"
    "- One — README.md\n\n"
    "## Recommendations\n\n"
    "## Risks & Open Questions\n"
)
_MEMBER = {
    "member_id": "ux",
    "perspective": "UX & Copy",
    "provider": "claude_sub",
    "model": "opus@high",
    "ok": True,
    "error": "",
    "text": _REPORT,
}


class DecisionFenceTests(unittest.TestCase):
    def test_tilde_and_long_backtick_fences_are_supported(self) -> None:
        body = "# Master Spec\n\n## Goals\n- Ship"
        decisions = [{"topic": "Fence", "decision": "Parse correctly"}]
        cases = {
            "tilde-json": ("~~~json", "~~~"),
            "tilde": ("~~~", "~~~"),
            "four-backticks-json": ("````json", "````"),
            "five-backticks": ("`````", "`````"),
        }
        for label, (opening, closing) in cases.items():
            with self.subTest(label=label):
                raw = (
                    f"{body}\n\n{panel.DECISIONS_HEADING}\n"
                    f"{opening}\n{json.dumps(decisions)}\n{closing}\n"
                )
                spec, raw_decisions = panel.separate_master_spec_and_decisions(raw)
                self.assertEqual(spec, body)
                self.assertIsNotNone(raw_decisions)
                assert raw_decisions is not None
                self.assertNotIn(opening[:3], raw_decisions)
                self.assertEqual(json.loads(raw_decisions), decisions)
                trace = panel.build_panel_trace(
                    members=[_MEMBER], raw_decisions=raw_decisions, path_exists=lambda _path: False,
                )
                self.assertEqual(trace["decisions_status"], "valid")


class AutoPanelRankZeroTests(unittest.TestCase):
    def test_a_zero_rank_is_a_real_rank_not_unranked(self) -> None:
        models = ensure_resolved([
            model for model in BUNDLED_MODELS if model["id"] in ("claude-opus-5-5", "gpt-6.2-sol")
        ])
        board = {
            "as_of": "2026-11-23",
            "boards": {
                "UX & Copy": {
                    "as_of": "2026-11-23",
                    "ranks": {panel_ranking.normalize_model_name("GPT-6.2 Sol"): 0},
                },
            },
        }
        settings = panel.build_auto_panel_settings(
            config(), ["claude_sub", "codex_sub"], models, board,
        )
        self.assertIsNotNone(settings)
        assert settings is not None
        self.assertEqual(
            (settings.members[0].provider, settings.members[0].model),
            ("codex_sub", "gpt-6.2-sol@medium"),
        )


class PanelRankingModelRankTests(unittest.TestCase):
    ENTRY = next(model for model in BUNDLED_MODELS if model["id"] == "gemini-4-carbon")

    def test_missing_or_malformed_boards_are_unranked(self) -> None:
        rankings = [
            {"boards": None},
            {"boards": []},
            {"boards": {"UX & Copy": None}},
            {"boards": {"UX & Copy": "nonsense"}},
            {"boards": {"UX & Copy": {"ranks": None}}},
            {"boards": {"UX & Copy": {"ranks": []}}},
        ]
        for ranking in rankings:
            with self.subTest(ranking=ranking):
                self.assertIsNone(panel_ranking.model_rank(ranking, "UX & Copy", self.ENTRY))

    def test_zero_is_kept_and_bool_or_non_int_ranks_are_rejected(self) -> None:
        key = panel_ranking.normalize_model_name(self.ENTRY["label"])
        zero = {"boards": {"UX & Copy": {"ranks": {key: 0}}}}
        self.assertEqual(panel_ranking.model_rank(zero, "UX & Copy", self.ENTRY), 0)
        for value in (True, False, "1", 1.0):
            with self.subTest(value=value):
                ranking = {"boards": {"UX & Copy": {"ranks": {key: value}}}}
                self.assertIsNone(panel_ranking.model_rank(ranking, "UX & Copy", self.ENTRY))


class RecordingFetcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, url: str, timeout_sec: float) -> bytes:
        self.calls.append(url)
        return json.dumps({
            "rows": [{"row": {"model_name": "GPT-6.2 Sol", "rank": 1,
                              "leaderboard_publish_date": "2026-11-23"}}],
            "num_rows_total": 1,
        }).encode("utf-8")


class PanelRankingCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name) / "panel_ranking_cache.json"

    def test_deeply_nested_cache_json_is_unreadable_not_fatal(self) -> None:
        self.cache.write_text("[" * 3000 + "]" * 3000, encoding="utf-8")
        self.assertIsNone(panel_ranking.read_panel_ranking(self.cache))

    def test_a_future_fetched_at_is_stale_and_is_resynced(self) -> None:
        self.cache.write_text(json.dumps({
            "fetched_at": NOW + 3600.0,
            "boards": {"UX & Copy": {"as_of": "2026-11-23", "ranks": {"gpt62sol": 1}}},
            "last_error": None,
        }), encoding="utf-8")
        fetcher = RecordingFetcher()
        result = panel_ranking.sync_panel_ranking(
            cache_path=self.cache, fetcher=fetcher, now_fn=lambda: NOW,
        )
        self.assertEqual(len(fetcher.calls), len(panel_ranking.PERSPECTIVE_BOARDS))
        self.assertEqual(result["fetched_at"], NOW)

    def test_the_cache_is_written_through_a_unique_temp_file(self) -> None:
        with patch("vibebaton.panel_ranking.tempfile.mkstemp", wraps=tempfile.mkstemp) as mkstemp:
            panel_ranking.sync_panel_ranking(
                cache_path=self.cache, fetcher=RecordingFetcher(), now_fn=lambda: NOW,
            )
        self.assertTrue(mkstemp.called)
        kwargs = mkstemp.call_args.kwargs
        self.assertEqual(kwargs["dir"], self.cache.parent)
        self.assertEqual(kwargs["prefix"], f".{self.cache.name}.")
        self.assertEqual(kwargs["suffix"], ".tmp")
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8"))["fetched_at"], NOW)
        self.assertEqual(list(self.cache.parent.glob("*.tmp")), [])

    def test_a_symlinked_cache_path_is_not_written_through(self) -> None:
        real = self.cache.parent / "real-ranking.json"
        real.write_text('{"sentinel": true}', encoding="utf-8")
        try:
            self.cache.symlink_to(real)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks are unavailable here: {exc}")
        panel_ranking.sync_panel_ranking(
            cache_path=self.cache, fetcher=RecordingFetcher(), now_fn=lambda: NOW,
        )
        self.assertEqual(real.read_text(encoding="utf-8"), '{"sentinel": true}')

    def test_a_failed_replace_leaves_no_temp_file(self) -> None:
        with patch("vibebaton.panel_ranking.os.replace", side_effect=OSError("disk full")):
            panel_ranking.sync_panel_ranking(
                cache_path=self.cache, fetcher=RecordingFetcher(), now_fn=lambda: NOW,
            )
        self.assertFalse(self.cache.exists())
        self.assertEqual(list(self.cache.parent.glob("*.tmp")), [])


class ModelCatalogCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name) / "model_catalog_cache.json"

    def _sync(self) -> dict:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VIBEBATON_DISABLE_MODEL_SYNC", None)
            return model_catalog.sync_model_catalog(
                cache_path=self.cache, fetcher=lambda _url, _timeout: FEED, now_fn=lambda: NOW,
            )

    def test_the_cache_is_written_through_a_unique_temp_file(self) -> None:
        with patch("vibebaton.model_catalog.tempfile.mkstemp", wraps=tempfile.mkstemp) as mkstemp:
            result = self._sync()
        self.assertTrue(result["ok"])
        self.assertTrue(mkstemp.called)
        kwargs = mkstemp.call_args.kwargs
        self.assertEqual(kwargs["dir"], self.cache.parent)
        self.assertEqual(kwargs["prefix"], f".{self.cache.name}.")
        self.assertEqual(kwargs["suffix"], ".tmp")
        self.assertEqual(list(self.cache.parent.glob("*.tmp")), [])

    def test_a_failed_replace_leaves_no_temp_file(self) -> None:
        cache = {
            "fetched_at": NOW, "models": [], "retired_ids": [], "cli_models": {},
            "last_error": None, "cli_declared": {}, "feed_efforts": {},
        }
        with patch("vibebaton.model_catalog.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                model_catalog._write_catalog_cache(self.cache, cache)
        self.assertEqual(list(self.cache.parent.iterdir()), [])

    def test_a_future_fetched_at_is_stale_and_resyncs(self) -> None:
        self.cache.write_text(json.dumps({
            "fetched_at": NOW + 3600.0,
            "models": [],
            "retired_ids": [],
            "cli_models": {},
            "cli_declared": {},
            "feed_efforts": {},
            "last_error": None,
        }), encoding="utf-8")
        before = model_catalog.get_model_catalog(cache_path=self.cache, now_fn=lambda: NOW)
        self.assertTrue(before["cache"]["stale"])

        fetches: list[str] = []
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VIBEBATON_DISABLE_MODEL_SYNC", None)
            result = model_catalog.sync_model_catalog(
                cache_path=self.cache,
                fetcher=lambda url, _timeout: fetches.append(url) or FEED,
                now_fn=lambda: NOW,
            )
        self.assertTrue(result["fetched"])
        self.assertEqual(len(fetches), 1)


if __name__ == "__main__":
    unittest.main()

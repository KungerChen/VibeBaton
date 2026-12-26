"""The scene ranking cache: the Agentic Code board, its own sync and the merge with the panel cache."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from vibebaton import panel_ranking
from vibebaton.model_catalog import BUNDLED_MODELS


def entry(model_id: str) -> dict:
    return next(model for model in BUNDLED_MODELS if model["id"] == model_id)


def board_rows(*names: str, date: str = "2026-11-22") -> list[dict]:
    return [{"model_name": name, "rank": index + 1, "leaderboard_publish_date": date}
            for index, name in enumerate(names)]


class FakeArena:
    """Serves each (config, category) board in pages, like the datasets-server ``/filter`` endpoint."""

    def __init__(self, boards: dict[tuple[str, str], list[dict]], page: int = 2) -> None:
        self.boards, self.page, self.urls = boards, page, []

    def __call__(self, url: str, timeout_sec: float) -> bytes:
        self.urls.append(url)
        query = parse_qs(urlparse(url).query)
        category = query["where"][0].split("'")[1]
        rows = self.boards[(query["config"][0], category)]
        offset = int(query["offset"][0])
        chunk = rows[offset:offset + self.page]
        return json.dumps({"rows": [{"row": row} for row in chunk], "num_rows_total": len(rows)}).encode("utf-8")


SCENE_BOARDS = {
    ("agent_task_outcome", "code"): board_rows(
        "DeepSeek-V4.1-Flash-20261017 (Max)", "GPT-6.2 Sol (Max)", "Claude Opus 5.5 (High)", date="2026-11-23"),
}


def write_ranking(path: Path, boards: dict[str, dict]) -> None:
    path.write_text(json.dumps({"boards": boards}), encoding="utf-8")


def board(as_of: str, ranks: dict[str, int]) -> dict:
    return {"as_of": as_of,
            "ranks": {panel_ranking.normalize_model_name(name): rank for name, rank in ranks.items()}}


class CachePathTests(unittest.TestCase):
    def test_the_scene_cache_sits_next_to_the_panel_ranking_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp) / "model_catalog_cache.json"
            self.assertEqual(panel_ranking.resolve_scene_ranking_cache_path(catalog),
                             Path(tmp) / "scene_ranking_cache.json")
            self.assertEqual(panel_ranking.resolve_scene_ranking_cache_path(catalog).parent,
                             panel_ranking.resolve_ranking_cache_path(catalog).parent)


class SceneSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.panel_cache = Path(tmp.name) / "panel_ranking_cache.json"
        self.scene_cache = Path(tmp.name) / "scene_ranking_cache.json"

    def test_the_scene_sync_requests_only_the_agentic_code_board(self) -> None:
        arena = FakeArena(SCENE_BOARDS)
        result = panel_ranking.sync_panel_ranking(
            boards=panel_ranking.EXTRA_BOARDS, cache_path=self.scene_cache, fetcher=arena,
            now_fn=lambda: 1000.0,
        )
        self.assertIsNone(result["last_error"])
        queries = [parse_qs(urlparse(url).query) for url in arena.urls]
        self.assertTrue(queries)
        self.assertEqual({query["config"][0] for query in queries}, {"agent_task_outcome"})
        self.assertEqual({query["where"][0].split("'")[1] for query in queries}, {"code"})
        # Three rows in pages of two: the whole board was read.
        self.assertTrue(any("offset=2" in url for url in arena.urls))
        self.assertTrue(self.scene_cache.exists())
        self.assertFalse(self.panel_cache.exists())
        ranking = panel_ranking.read_panel_ranking(self.scene_cache)
        self.assertEqual(set(ranking["boards"]), {"Agentic Code"})
        self.assertEqual(ranking["as_of"], "2026-11-23")
        self.assertEqual(panel_ranking.model_rank(ranking, "Agentic Code", entry("deepseek-v4.1-flash")), 1)
        self.assertEqual(panel_ranking.model_rank(ranking, "Agentic Code", entry("claude-opus-5-5")), 3)


class SceneReadTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.catalog_cache = Path(tmp.name) / "model_catalog_cache.json"
        self.panel_cache = Path(tmp.name) / "panel_ranking_cache.json"
        self.scene_cache = Path(tmp.name) / "scene_ranking_cache.json"

    def test_merges_both_caches_and_the_scene_board_wins(self) -> None:
        write_ranking(self.panel_cache, {
            "UX & Copy": board("2026-11-21", {"GPT-6.2 Sol": 3}),
            "Agentic Code": board("2026-11-21", {"GPT-6.2 Sol": 9}),
        })
        write_ranking(self.scene_cache, {
            "Agentic Code": board("2026-11-23", {"DeepSeek-V4.1-Flash-20261017 (Max)": 1}),
        })
        ranking = panel_ranking.read_scene_ranking(self.catalog_cache)
        self.assertEqual(set(ranking["boards"]), {"UX & Copy", "Agentic Code"})
        self.assertEqual(ranking["as_of"], "2026-11-23")
        self.assertEqual(panel_ranking.model_rank(ranking, "UX & Copy", entry("gpt-6.2-sol")), 3)
        self.assertEqual(panel_ranking.model_rank(ranking, "Agentic Code", entry("deepseek-v4.1-flash")), 1)
        # The panel cache also had Agentic Code; the scene cache's board replaced it.
        self.assertIsNone(panel_ranking.model_rank(ranking, "Agentic Code", entry("gpt-6.2-sol")))

    def test_returns_the_panel_cache_content_when_only_it_exists(self) -> None:
        write_ranking(self.panel_cache, {"UX & Copy": board("2026-11-21", {"GPT-6.2 Sol": 3})})
        self.assertEqual(panel_ranking.read_scene_ranking(self.catalog_cache),
                         panel_ranking.read_panel_ranking(self.panel_cache))

    def test_returns_the_scene_cache_content_when_only_it_exists(self) -> None:
        write_ranking(self.scene_cache, {
            "Agentic Code": board("2026-11-23", {"DeepSeek-V4.1-Flash-20261017 (Max)": 1}),
        })
        self.assertEqual(panel_ranking.read_scene_ranking(self.catalog_cache),
                         panel_ranking.read_panel_ranking(self.scene_cache))

    def test_no_cache_means_no_ranking(self) -> None:
        self.assertIsNone(panel_ranking.read_scene_ranking(self.catalog_cache))


if __name__ == "__main__":
    unittest.main()

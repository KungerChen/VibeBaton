"""Arena leaderboard ranks for the panel: name matching, the daily fetch, the cache and its fallbacks."""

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


ALL_BOARDS = {
    ("text", "creative_writing"): board_rows("Gemini 4 Carbon (High)", "Claude Opus 5.5 (Max)", "Claude Opus 5.5 (High)"),
    ("webdev", "overall"): board_rows("Claude Fable 5.2 (xHigh)", "DeepSeek-V4.1-Flash-20261017 (Max)", date="2026-11-23"),
    ("text_factuality", "overall"): board_rows("GPT-6.2 Sol (Max)", "Claude Opus 5.5 (High)"),
}


class NameMatchingTests(unittest.TestCase):
    def test_effort_suffixes_dates_and_punctuation_do_not_matter(self) -> None:
        normalize = panel_ranking.normalize_model_name
        self.assertEqual(normalize("Claude Opus 5.5 (High)"), normalize("claude-opus-5-5"))
        self.assertEqual(normalize("DeepSeek-V4.1-Flash-20261017 (Max)"), normalize("DeepSeek V4.1 Flash"))
        self.assertEqual(normalize("DeepSeek-V4-Pro (High, 20260813)"), normalize("deepseek-v4-pro"))
        self.assertNotEqual(normalize("GPT-6.2 Sol"), normalize("GPT-6.1 Sol"))
        self.assertNotEqual(normalize("Claude Opus 5.5"), normalize("Claude Opus 5"))

    def test_a_model_is_found_by_its_label_or_its_id(self) -> None:
        ranking = {"boards": {"Visual & Structure": {"ranks": {
            panel_ranking.normalize_model_name("DeepSeek-V4.1-Flash-20261017 (Max)"): 22}}}}
        self.assertEqual(panel_ranking.model_rank(ranking, "Visual & Structure", entry("deepseek-v4.1-flash")), 22)
        self.assertIsNone(panel_ranking.model_rank(ranking, "Visual & Structure", entry("gpt-6.2-sol")))
        self.assertIsNone(panel_ranking.model_rank(ranking, "A custom angle", entry("deepseek-v4.1-flash")))
        self.assertIsNone(panel_ranking.model_rank(None, "Visual & Structure", entry("deepseek-v4.1-flash")))


class SyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name) / "panel_ranking_cache.json"

    def test_fetches_every_page_and_keeps_the_best_rank_of_a_model(self) -> None:
        arena = FakeArena(ALL_BOARDS)
        result = panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=arena, now_fn=lambda: 1000.0)
        self.assertIsNone(result["last_error"])
        ranking = panel_ranking.read_panel_ranking(self.cache)
        self.assertEqual(ranking["as_of"], "2026-11-23")
        self.assertEqual(panel_ranking.model_rank(ranking, "UX & Copy", entry("claude-opus-5-5")), 2)
        self.assertEqual(panel_ranking.model_rank(ranking, "UX & Copy", entry("gemini-4-carbon")), 1)
        self.assertEqual(panel_ranking.model_rank(ranking, "Source & Safety", entry("gpt-6.2-sol")), 1)
        # Three rows in pages of two: the second page was asked for.
        self.assertTrue(any("offset=2" in url for url in arena.urls))
        # Nothing about the user or the project is sent.
        self.assertTrue(all(set(parse_qs(urlparse(url).query)) == {"dataset", "config", "split", "where", "offset", "length"}
                            for url in arena.urls))

    def test_fetches_at_most_once_a_day(self) -> None:
        arena = FakeArena(ALL_BOARDS)
        panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=arena, now_fn=lambda: 1000.0)
        calls = len(arena.urls)
        panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=arena, now_fn=lambda: 1000.0 + 3600)
        self.assertEqual(len(arena.urls), calls)
        panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=arena, now_fn=lambda: 1000.0 + 86_400)
        self.assertGreater(len(arena.urls), calls)

    def test_a_failed_fetch_keeps_the_previous_ranks_and_records_the_error(self) -> None:
        panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=FakeArena(ALL_BOARDS), now_fn=lambda: 1000.0)

        def broken(url: str, timeout_sec: float) -> bytes:
            raise OSError("HTTP Error 503: Service Unavailable")

        result = panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=broken, now_fn=lambda: 200_000.0,
                                                  pause=lambda seconds: None)
        self.assertIn("503", result["last_error"])
        ranking = panel_ranking.read_panel_ranking(self.cache)
        self.assertEqual(panel_ranking.model_rank(ranking, "UX & Copy", entry("gemini-4-carbon")), 1)

    def test_a_request_that_fails_once_is_tried_again(self) -> None:
        arena, failed, pauses = FakeArena(ALL_BOARDS), [], []

        def flaky(url: str, timeout_sec: float) -> bytes:
            if url not in failed:
                failed.append(url)
                raise OSError("HTTP Error 503: Service Unavailable")
            return arena(url, timeout_sec)

        result = panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=flaky, now_fn=lambda: 1000.0,
                                                  pause=pauses.append)
        self.assertIsNone(result["last_error"])
        self.assertTrue(pauses)
        self.assertEqual(panel_ranking.model_rank(panel_ranking.read_panel_ranking(self.cache), "Source & Safety",
                                                  entry("gpt-6.2-sol")), 1)

    def test_one_board_failing_keeps_the_others_and_is_tried_again_soon(self) -> None:
        arena = FakeArena(ALL_BOARDS)

        def no_factuality(url: str, timeout_sec: float) -> bytes:
            if "text_factuality" in url:
                raise OSError("HTTP Error 503: Service Unavailable")
            return arena(url, timeout_sec)

        result = panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=no_factuality, now_fn=lambda: 1000.0,
                                                  pause=lambda seconds: None)
        self.assertIn("text_factuality/overall", result["last_error"])
        ranking = panel_ranking.read_panel_ranking(self.cache)
        self.assertEqual(set(ranking["boards"]), {"UX & Copy", "Visual & Structure"})
        self.assertIsNone(panel_ranking.model_rank(ranking, "Source & Safety", entry("gpt-6.2-sol")))
        # Not stamped as fetched, so the next hourly check asks again and fills the gap.
        panel_ranking.sync_panel_ranking(cache_path=self.cache, fetcher=arena, now_fn=lambda: 1000.0 + 3600)
        self.assertEqual(set(panel_ranking.read_panel_ranking(self.cache)["boards"]), set(panel_ranking.PERSPECTIVE_BOARDS))

    def test_no_cache_or_a_malformed_one_means_no_ranking(self) -> None:
        self.assertIsNone(panel_ranking.read_panel_ranking(self.cache))
        self.cache.write_text("{not json", encoding="utf-8")
        self.assertIsNone(panel_ranking.read_panel_ranking(self.cache))
        self.cache.write_text(json.dumps({"boards": {"UX & Copy": "nonsense"}}), encoding="utf-8")
        self.assertIsNone(panel_ranking.read_panel_ranking(self.cache))

    def test_a_malformed_answer_is_an_error_not_a_crash(self) -> None:
        result = panel_ranking.sync_panel_ranking(
            cache_path=self.cache, fetcher=lambda url, timeout: b'{"unexpected": true}', now_fn=lambda: 1000.0,
            pause=lambda seconds: None)
        self.assertTrue(result["last_error"])
        self.assertIsNone(panel_ranking.read_panel_ranking(self.cache))


if __name__ == "__main__":
    unittest.main()

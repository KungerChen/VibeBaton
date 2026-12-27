"""Run text translation for the Sign-Off view.

    translate_texts(texts, locale, cache_path=..., dispatch=...)
        -> {"status": complete | partial | unavailable | failed, "translations": {...}, "model", "error"}
    POST /api/runs/<id>/translations {"locale", "texts", "mode"?: "translate" | "plain"}
        -> 200 the same shape; 400 bad locale or texts; 404 unknown run
"""

from __future__ import annotations

import gc
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import test_criterion_bindings_api as bindings_api
from vibebaton import translation


def reply(mapping: dict[int, str]) -> str:
    return json.dumps({"translations": [{"id": index, "text": text} for index, text in mapping.items()]},
                      ensure_ascii=False)


class TranslateTextsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.tmp / "runs" / "run-1" / translation.CACHE_FILE
        self.prompts: list[str] = []

    def dispatch_with(self, mapping: dict[int, str]):
        def dispatch(prompt: str):
            self.prompts.append(prompt)
            return "codex_sub", "gpt", reply(mapping)
        return dispatch

    def test_translates_caches_and_reuses_without_a_second_model_call(self) -> None:
        texts = ["Add the export button", "Running the migration twice is a no-op"]
        first = translation.translate_texts(texts, "zh", cache_path=self.cache,
                                            dispatch=self.dispatch_with({1: "添加导出按钮", 2: "重复执行迁移不会改动数据"}))
        self.assertEqual(first["status"], "complete")
        self.assertEqual(first["model"], "codex_sub:gpt")
        self.assertEqual(first["translations"]["Add the export button"], "添加导出按钮")
        self.assertIn("Simplified Chinese", self.prompts[0])
        self.assertTrue(self.cache.is_file())

        def must_not_run(prompt: str):
            raise AssertionError("cached texts must not call the model")
        second = translation.translate_texts(texts, "zh", cache_path=self.cache, dispatch=must_not_run)
        self.assertEqual(second["status"], "complete")
        self.assertEqual(second["translations"], first["translations"])

    def test_reply_in_the_source_language_or_missing_ids_is_partial(self) -> None:
        result = translation.translate_texts(["Fix the layout", "Keep the API stable", "Update docs"], "zh",
                                             cache_path=self.cache,
                                             dispatch=self.dispatch_with({1: "修复排版", 2: "Keep the API stable"}))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["translations"], {"Fix the layout": "修复排版"})

    def test_without_a_model_nothing_is_translated_and_nothing_is_written(self) -> None:
        result = translation.translate_texts(["Fix the layout"], "zh", cache_path=self.cache, dispatch=None)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["translations"], {})
        self.assertFalse(self.cache.exists())

    def test_model_error_reports_failed_with_a_masked_reason(self) -> None:
        def broken(prompt: str):
            raise RuntimeError("codex_sub returned error: quota")
        result = translation.translate_texts(["Fix the layout"], "zh", cache_path=self.cache, dispatch=broken)
        self.assertEqual(result["status"], "failed")
        self.assertIn("quota", result["error"])
        self.assertFalse(self.cache.exists())

    def test_batches_long_lists_and_skips_oversized_or_duplicate_text(self) -> None:
        texts = [f"Task number {index}" for index in range(translation.BATCH_SIZE + 5)]
        texts += [texts[0], "x" * (translation.MAX_TEXT_CHARS + 1)]

        def dispatch(prompt: str):
            self.prompts.append(prompt)
            items = json.loads(prompt.split("Items:\n", 1)[1])
            return "p", "m", reply({item["id"]: "任务 " + item["text"].split()[-1] for item in items})
        result = translation.translate_texts(texts, "zh", cache_path=self.cache, dispatch=dispatch)
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["translations"]), translation.BATCH_SIZE + 5)

    def test_rejects_an_unknown_locale(self) -> None:
        with self.assertRaises(ValueError):
            translation.translate_texts(["x"], "fr", cache_path=self.cache, dispatch=None)

    def test_plain_mode_asks_for_an_explanation_and_caches_items_that_need_none(self) -> None:
        cache = self.cache.with_name(translation.PLAIN_CACHE_FILE)
        texts = ["Run `npm test` and check `GET /api/health` returns 200.", "界面文案清晰易懂。", "Same text"]
        first = translation.translate_texts(texts, "zh", cache_path=cache, mode="plain",
                                            dispatch=self.dispatch_with({1: "自动化测试通过，健康检查接口正常应答。",
                                                                         2: "", 3: "Same text"}))
        self.assertEqual(first["status"], "complete")
        self.assertEqual(first["translations"], {texts[0]: "自动化测试通过，健康检查接口正常应答。",
                                                 texts[1]: "", texts[2]: ""})
        self.assertIn("does not write code", self.prompts[0])
        self.assertNotIn("Translate literally", self.prompts[0])
        self.assertFalse(self.cache.exists())

        def must_not_run(prompt: str):
            raise AssertionError("cached explanations must not call the model")
        second = translation.translate_texts(texts, "zh", cache_path=cache, mode="plain", dispatch=must_not_run)
        self.assertEqual(second["translations"], first["translations"])

    def test_rejects_an_unknown_mode(self) -> None:
        with self.assertRaises(ValueError):
            translation.translate_texts(["x"], "zh", cache_path=self.cache, dispatch=None, mode="summarize")

    def test_later_batch_error_reports_partial_and_preserves_first_batch(self) -> None:
        texts = [f"Task number {index}" for index in range(translation.BATCH_SIZE + 2)]
        calls = 0

        def dispatch(prompt: str):
            nonlocal calls
            calls += 1
            if calls == 1:
                items = json.loads(prompt.split("Items:\n", 1)[1])
                return "p", "m", reply({item["id"]: "任务 " + item["text"].split()[-1] for item in items})
            raise RuntimeError("codex_sub returned error: rate limit")

        result = translation.translate_texts(texts, "zh", cache_path=self.cache, dispatch=dispatch)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["translations"]), translation.BATCH_SIZE)
        self.assertIn("rate limit", result["error"])
        self.assertTrue(self.cache.is_file())

    def test_cache_write_oserror_does_not_fail_successful_translation_and_releases_lock(self) -> None:
        with patch.object(translation, "_write_cache", side_effect=OSError("disk full")):
            result = translation.translate_texts(
                ["Add the export button"], "zh", cache_path=self.cache,
                dispatch=self.dispatch_with({1: "添加导出按钮"}),
            )
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["translations"], {"Add the export button": "添加导出按钮"})
        gc.collect()
        self.assertNotIn(self.cache.resolve(), translation._locks)


class RunTranslationsApiTests(bindings_api.CriterionBindingsApiTests):
    """Reuses the bindings harness to launch a real run; only the translation tests run here."""

    def test_translations_endpoint_uses_the_model_and_caches_in_the_run_directory(self) -> None:
        run_id = self.launch(request_id="translations-launch")
        calls: list[str] = []

        def dispatch(prompt: str):
            calls.append(prompt)
            return "codex_sub", "gpt-6.2-sol", reply({1: "问候命令通过"})
        with patch("vibebaton.web_server._CanvasRequestHandler._l0_dispatch", return_value=dispatch):
            status, body = self._post(f"/api/runs/{run_id}/translations",
                                      {"locale": "zh", "texts": ["The greeting command passes."]})
            self.assertEqual(status, 200, body)
            self.assertEqual(body["translations"], {"The greeting command passes.": "问候命令通过"})
            status, again = self._post(f"/api/runs/{run_id}/translations",
                                       {"locale": "zh", "texts": ["The greeting command passes."]})
        self.assertEqual(again["translations"], body["translations"])
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.repo / ".baton" / "runs" / run_id / translation.CACHE_FILE).is_file())

    def test_translations_endpoint_plain_mode_keeps_its_own_cache(self) -> None:
        run_id = self.launch(request_id="translations-plain")
        prompts: list[str] = []

        def dispatch(prompt: str):
            prompts.append(prompt)
            return "codex_sub", "gpt-6.2-sol", reply({1: "确认问候命令能正常运行。"})
        with patch("vibebaton.web_server._CanvasRequestHandler._l0_dispatch", return_value=dispatch):
            status, body = self._post(f"/api/runs/{run_id}/translations",
                                      {"locale": "zh", "texts": ["`greet` exits 0."], "mode": "plain"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["translations"], {"`greet` exits 0.": "确认问候命令能正常运行。"})
        self.assertIn("does not write code", prompts[0])
        run_dir = self.repo / ".baton" / "runs" / run_id
        self.assertTrue((run_dir / translation.PLAIN_CACHE_FILE).is_file())
        self.assertFalse((run_dir / translation.CACHE_FILE).exists())
        status, _ = self._post(f"/api/runs/{run_id}/translations", {"locale": "zh", "texts": ["x"], "mode": "nope"})
        self.assertEqual(status, 400)

    def test_translations_endpoint_validates_input_and_run(self) -> None:
        run_id = self.launch(request_id="translations-validate")
        status, _ = self._post(f"/api/runs/{run_id}/translations", {"locale": "fr", "texts": []})
        self.assertEqual(status, 400)
        status, _ = self._post(f"/api/runs/{run_id}/translations", {"locale": "zh", "texts": "nope"})
        self.assertEqual(status, 400)
        status, _ = self._post("/api/runs/run-missing/translations", {"locale": "zh", "texts": ["x"]})
        self.assertEqual(status, 404)


# Only the translation tests belong to this module; the inherited binding tests run in their own file.
for _name in [name for name in dir(bindings_api.CriterionBindingsApiTests) if name.startswith("test_")]:
    if not _name.startswith("test_translations_"):
        setattr(RunTranslationsApiTests, _name, None)

if __name__ == "__main__":
    unittest.main()

"""20261221-083435-t11-provider-windows · 2026-12-21 PST · baton/697bb9/t1.1

T1.1 按渠道隔离目录与助手窗口，审核身份函数移入 model_catalog 并保留原导出。
临时副本 Windows 定向 7 模块 78 例通过（9d8950a63863-96be16975c3c）。
原工作树公共 Git 目录拒写，回环连接受限，探测与传输失败，审核引擎挂起。
待宿主复验十模块并迁移白名单外 test_opencode_api.py 的旧顶层断言，待用户验收。
"""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vibebaton import assistant, dsh_profiles as dsh, model_catalog, opencode_api
from vibebaton.assistant_config import AdvancedConfig
from vibebaton.config import BatonConfig, DaemonSettings, PolicySettings, ProviderConfig


class ProviderWindows(unittest.TestCase):
    def test_same_id_and_snapshot_isolation_with_and_without_http_cache(self):
        shared = "deepseek-v4.1-flash"
        providers = [
            replace(factory(), models=(
                dsh.DshLocalModel(shared, shared, context_window=window),
                dsh.DshLocalModel("local", "Local", context_window=window),
            ))
            for factory, window in ((dsh._builtin_account_provider, 128000), (dsh._builtin_deepseek_provider, 256000))
        ]
        rows = [opencode_api.OpenCodeModel(mid, mid, context_window=320000) for mid in (shared, "remote")]
        with (
            TemporaryDirectory() as root,
            patch.object(dsh, "discover_dsh_providers", return_value=providers) as discover,
            patch.object(opencode_api, "load_cached_models", return_value=rows),
        ):
            def catalog():
                result = model_catalog.get_model_catalog(cache_path=Path(root) / "catalog.json", codex_cache_path=None)
                return {item["id"]: item for item in result["models"]}

            entries = catalog()
            local = {"dsh_account": 128000, "dsh_deepseek": 256000}
            self.assertEqual(entries[shared]["context_window"], 1000000)
            self.assertEqual(entries[shared]["provider_context_windows"], {**local, "opencode_http": 320000})
            self.assertEqual(entries["remote"]["provider_context_windows"], {"opencode_http": 320000})
            for mid in ("remote", "local"):
                self.assertNotIn("context_window", entries[mid])
            entries[shared]["provider_context_windows"].clear()
            rows.clear()
            uncached = catalog()
            self.assertEqual(uncached[shared]["provider_context_windows"], local)
            uncached["local"]["provider_context_windows"].clear()
            self.assertEqual(catalog()["local"]["provider_context_windows"], local)
            discover.assert_called_once()

    def test_builtin_dsh_has_no_measured_window(self):
        providers = [dsh._builtin_account_provider(), dsh._builtin_deepseek_provider()]
        entries, _ = model_catalog._merge_dsh_local_models([], providers)
        self.assertTrue(entries)
        for entry in entries:
            self.assertNotIn("provider_context_windows", entry)

    def test_selection_refresh_and_manual_cap(self):
        project = BatonConfig(daemon=DaemonSettings(), policies=PolicySettings(), roles={}, providers={
            name: ProviderConfig(name=name, type="http") for name in ("deepseek_http", "opencode_http")
        })
        models = [
            dict(id=mid, label=mid, providers=["dsh_deepseek", "opencode_http"], efforts=[],
                 context_window=64000, provider_context_windows={"dsh_deepseek": size, "opencode_http": 320000})
            for mid, size in (("first", 256000), ("second", 16000))
        ]
        options = assistant.http_model_options(project, models)
        self.assertEqual(options["deepseek_http"][0]["context_window"], 64000)
        self.assertEqual(options["opencode_http"][0]["context_window"], 320000)
        manual = AdvancedConfig(context_window_tokens=32000)
        with patch.object(model_catalog, "get_model_catalog", return_value={"models": models}):
            def window(mid):
                return assistant.assistant_model_window(mid, project, provider="dsh_deepseek")

            self.assertEqual(assistant.assistant_model_window("first", project, provider="deepseek_http"), 64000)
            self.assertEqual(assistant._compression_window(AdvancedConfig(), window("first")), 256000)
            self.assertEqual(assistant._compression_window(manual, window("first")), 32000)
            self.assertEqual(assistant._compression_window(manual, window("second")), 16000)
            models[1]["provider_context_windows"]["dsh_deepseek"] = 512000
            self.assertEqual(assistant._compression_window(AdvancedConfig(), window("second")), 512000)
            self.assertEqual(assistant._compression_window(manual, window("second")), 32000)

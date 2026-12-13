"""CLI scan reuse and the host-level Studio setting that bounds it."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli_registry, studio_settings
from vibebaton.cli_registry import scan_host_clis
from vibebaton.config import HotReloadConfig

from tests.test_cli_registry import EXAMPLE_CONFIG, HTTP_KEY_ENVS, fake_cli_env


class CliScanCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ))
        for key in HTTP_KEY_ENVS:
            os.environ.pop(key, None)
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.credentials_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "credentials.json"
        self.cfg = HotReloadConfig(EXAMPLE_CONFIG).current
        with cli_registry._SCAN_CACHE_LOCK:
            cli_registry._SCAN_CACHE.clear()

    def scan(self, max_age_sec: float) -> dict:
        return scan_host_clis(self.repo, self.cfg, self.credentials_path, max_age_sec=max_age_sec)

    def test_recent_scan_is_reused_and_zero_always_rescans(self) -> None:
        with fake_cli_env(installed={"node", "claude"}, authenticated={"claude"}) as fakes:
            first = self.scan(600)
            calls = fakes["run"].call_count
            self.assertGreater(calls, 0)
            again = self.scan(600)
            self.assertEqual(fakes["run"].call_count, calls, "a fresh cached scan must not probe again")
            self.assertEqual(again, first)
            self.scan(0)
            self.assertGreater(fakes["run"].call_count, calls, "max_age 0 must rescan")

    def test_cached_result_expires_and_is_not_shared_by_reference(self) -> None:
        with fake_cli_env(installed={"node", "claude"}, authenticated={"claude"}) as fakes:
            first = self.scan(600)
            first["drivers"].clear()
            self.assertTrue(self.scan(600)["drivers"], "callers must not be able to mutate the cache")
            calls = fakes["run"].call_count
            with patch.object(cli_registry.time, "monotonic", return_value=cli_registry.time.monotonic() + 601):
                self.scan(600)
            self.assertGreater(fakes["run"].call_count, calls, "an expired scan must probe again")

    def test_a_newly_present_key_bypasses_the_cache(self) -> None:
        with fake_cli_env(installed={"node", "claude"}, authenticated={"claude"}) as fakes:
            self.scan(600)
            calls = fakes["run"].call_count
            os.environ[HTTP_KEY_ENVS[0]] = "set"
            self.scan(600)
            self.assertGreater(fakes["run"].call_count, calls)


    def test_install_and_login_forget_the_last_scan(self) -> None:
        for action in (lambda: cli_registry.run_cli_install("claude", confirmed=False),
                       lambda: cli_registry.launch_cli_login("no-such-cli")):
            with self.subTest(action=action), fake_cli_env(installed={"node", "claude"}, authenticated={"claude"}) as fakes:
                self.scan(600)
                calls = fakes["run"].call_count
                with self.assertRaises((PermissionError, KeyError)):
                    action()
                self.scan(600)
                self.assertEqual(fakes["run"].call_count, calls, "a refused action must keep the cache")
        with fake_cli_env(installed={"node", "claude"}, authenticated={"claude"}) as fakes:
            self.scan(600)
            cli_registry.run_cli_install("claude", confirmed=True)
            calls = fakes["run"].call_count
            self.scan(600)
            self.assertGreater(fakes["run"].call_count, calls, "an install must force the next scan to probe")


class StudioSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.credentials_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "credentials.json"

    def test_default_is_ten_minutes(self) -> None:
        self.assertEqual(
            studio_settings.load(self.credentials_path),
            {"cli_scan_cache_minutes": 10, "show_console_on_launch": False},
        )
        self.assertEqual(studio_settings.cli_scan_max_age_sec(self.credentials_path), 600.0)
        self.assertEqual(studio_settings.cli_scan_max_age_sec(None), 0.0)

    def test_save_validates_and_round_trips(self) -> None:
        self.assertEqual(
            studio_settings.save(self.credentials_path, 0),
            {"cli_scan_cache_minutes": 0, "show_console_on_launch": False},
        )
        self.assertEqual(studio_settings.cli_scan_max_age_sec(self.credentials_path), 0.0)
        for bad in (-1, 1441, 2.5, True, "10", None):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                studio_settings.save(self.credentials_path, bad)
        self.assertEqual(studio_settings.load(self.credentials_path)["cli_scan_cache_minutes"], 0)
        self.assertEqual(list(self.credentials_path.parent.glob("*.tmp")), [])

    def test_malformed_file_falls_back_to_default(self) -> None:
        studio_settings.settings_path(self.credentials_path).write_text(json.dumps({"cli_scan_cache_minutes": "x"}),
                                                                        encoding="utf-8")
        self.assertEqual(studio_settings.load(self.credentials_path)["cli_scan_cache_minutes"], 10)
        studio_settings.settings_path(self.credentials_path).write_text("not json", encoding="utf-8")
        self.assertEqual(studio_settings.load(self.credentials_path)["cli_scan_cache_minutes"], 10)


if __name__ == "__main__":
    unittest.main()

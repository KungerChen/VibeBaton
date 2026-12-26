"""Unit tests for per-device scene-mode storage in studio_settings.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vibebaton import scene_mode, studio_settings


class SceneModeSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="baton-scene-settings-")
        self.credentials_path = Path(self._tmp.name) / "credentials.json"
        self.settings_file = studio_settings.settings_path(self.credentials_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_unset_when_absent_or_malformed(self) -> None:
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), {"state": "unset", "table": None})
        for raw in (
            "not-json",
            json.dumps(["not-a-dict"]),
            json.dumps({"scene_mode": "invalid"}),
            json.dumps({"scene_mode": {"state": "maybe"}}),
            json.dumps({"scene_mode": {"state": "unset"}}),
        ):
            self.settings_file.write_text(raw, encoding="utf-8")
            self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), {"state": "unset", "table": None})

    def test_on_off_round_trip_and_invalid_stored_table_becomes_none(self) -> None:
        saved_on = studio_settings.save_scene_mode(self.credentials_path, "on")
        self.assertEqual(saved_on, {"state": "on", "table": None})
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), {"state": "on", "table": None})

        custom = {"frontend_core": {"review": ["claude_sub:claude-fable-5-2@high"]}}
        expected = scene_mode.validate_scene_table(custom)
        saved_custom = studio_settings.save_scene_mode(self.credentials_path, "on", custom)
        self.assertEqual(saved_custom, {"state": "on", "table": expected})
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), {"state": "on", "table": expected})

        saved_off = studio_settings.save_scene_mode(self.credentials_path, "off", expected)
        self.assertEqual(saved_off, {"state": "off", "table": expected})
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), {"state": "off", "table": expected})

        cleared = studio_settings.save_scene_mode(self.credentials_path, "on", None)
        self.assertEqual(cleared, {"state": "on", "table": None})
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), {"state": "on", "table": None})

        self.settings_file.write_text(
            json.dumps({"scene_mode": {"state": "on", "table": {"unknown_scene": {}}}}),
            encoding="utf-8",
        )
        self.assertEqual(studio_settings.load_scene_mode(self.credentials_path), {"state": "on", "table": None})

    def test_invalid_inputs_raise_value_error_and_leave_file_unchanged(self) -> None:
        studio_settings.save(self.credentials_path, 25)
        before = self.settings_file.read_text(encoding="utf-8")
        for bad_state, bad_table in (
            ("unset", None),
            (True, None),
            ("on", {"bad_scene": {}}),
            ("on", {"backend_core": {"review": ["missing-colon"]}}),
            ("off", "not-a-dict"),
        ):
            with self.assertRaises(ValueError):
                studio_settings.save_scene_mode(self.credentials_path, bad_state, bad_table)
            self.assertEqual(self.settings_file.read_text(encoding="utf-8"), before)

    def test_saving_preserves_other_studio_settings_keys(self) -> None:
        studio_settings.save(self.credentials_path, 42, show_console_on_launch=True)
        studio_settings.save_anthropic_workspace_id(self.credentials_path, "wrkspc_AbCdEf123456")
        studio_settings.save_scene_mode(
            self.credentials_path,
            "on",
            {"backend_core": {"execute": ["codex_sub:gpt-6.2-sol@high+fast"]}},
        )
        self.assertEqual(
            studio_settings.load(self.credentials_path),
            {"cli_scan_cache_minutes": 42, "show_console_on_launch": True},
        )
        self.assertEqual(
            studio_settings.load_anthropic_workspace_id(self.credentials_path),
            "wrkspc_AbCdEf123456",
        )
        doc = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(doc["cli_scan_cache_minutes"], 42)
        self.assertEqual(doc["anthropic_workspace_id"], "wrkspc_AbCdEf123456")
        self.assertEqual(doc["scene_mode"]["state"], "on")


if __name__ == "__main__":
    unittest.main()

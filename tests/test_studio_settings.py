"""Concurrency safety and atomic write cleanup for Studio settings."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import studio_settings, studio_storage


class StudioSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.keys = self.root / "data" / "credentials.json"
        self.keys.parent.mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()

    def test_concurrent_updates_preserve_independent_keys(self) -> None:
        real_write = studio_settings._write

        def slow_write(credentials_path: Path, document: dict[str, object]) -> None:
            time.sleep(0.01)
            real_write(credentials_path, document)

        barrier = threading.Barrier(5)
        errors: list[BaseException] = []

        def run(fn) -> None:
            try:
                barrier.wait(timeout=5)
                fn()
            except BaseException as exc:  # pragma: no cover - surfaced by assertion below
                errors.append(exc)

        workers = [
            threading.Thread(target=run, args=(lambda: studio_settings.save_motion_preference(self.keys, "reduced"),)),
            threading.Thread(
                target=run,
                args=(lambda: studio_settings.save(self.keys, 45, show_console_on_launch=True),),
            ),
            threading.Thread(target=run, args=(lambda: studio_settings.save_opencode_use_go(self.keys, False),)),
            threading.Thread(
                target=run,
                args=(lambda: studio_settings.dismiss_model_upgrades(self.keys, ["fp-1", "fp-2"]),),
            ),
            threading.Thread(
                target=run,
                args=(lambda: studio_storage.save_default_workspace(self.keys, str(self.project)),),
            ),
        ]

        with patch.object(studio_settings, "_write", side_effect=slow_write):
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=10)

        self.assertEqual(errors, [])
        saved = json.loads(studio_settings.settings_path(self.keys).read_text(encoding="utf-8"))
        self.assertEqual(saved["motion_preference"], "reduced")
        self.assertEqual(saved["cli_scan_cache_minutes"], 45)
        self.assertIs(saved["show_console_on_launch"], True)
        self.assertIs(saved["opencode_use_go"], False)
        self.assertEqual(saved["dismissed_model_upgrades"], ["fp-1", "fp-2"])
        self.assertEqual(saved["default_workspace"], str(self.project))

    def test_failed_replace_cleans_up_temp_file(self) -> None:
        studio_settings.save_motion_preference(self.keys, "full")
        with (
            patch.object(studio_settings.os, "replace", side_effect=OSError("disk full")),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            studio_settings._write(self.keys, {"motion_preference": "reduced"})
        self.assertEqual(list(self.keys.parent.glob("*.tmp")), [])
        self.assertEqual(studio_settings.load_motion_preference(self.keys), "full")


if __name__ == "__main__":
    unittest.main()

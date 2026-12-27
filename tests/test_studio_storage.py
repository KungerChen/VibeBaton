"""The default project and the movable data folder."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import credentials, studio_launcher, studio_settings, studio_storage


class StudioStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home, self.project = self.root / "home", self.root / "project"
        for folder in (self.home / ".vibebaton", self.project):
            folder.mkdir(parents=True)
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.keys = self.home / ".vibebaton/credentials.json"
        self.keys.write_text('{"OPENAI_API_KEY": "old"}', encoding="utf-8")

    def move(self, target: Path | None) -> None:
        studio_storage.move_data_dir(credentials.default_credentials_path(), None if target is None else str(target), self.project)

    def test_the_data_folder_moves_by_copy_and_back_again(self) -> None:
        (self.home / ".vibebaton/cache").mkdir()
        (self.home / ".vibebaton/cache/a.json").write_text("{}", encoding="utf-8")
        target = self.root / "elsewhere"
        self.move(target)
        self.assertEqual(credentials.default_credentials_path(), target / "credentials.json")
        self.assertEqual(studio_storage.expand("~/.vibebaton/pricing_cache.json"), target / "pricing_cache.json")
        self.assertTrue((target / "cache/a.json").is_file())
        self.assertTrue(self.keys.is_file(), "running jobs keep reading the old folder")

        (target / "credentials.json").write_text('{"OPENAI_API_KEY": "new"}', encoding="utf-8")
        self.move(None)
        self.assertEqual(credentials.default_credentials_path(), self.keys)
        self.assertEqual(json.loads(self.keys.read_text(encoding="utf-8")), {"OPENAI_API_KEY": "new"})
        [backup] = (self.home / ".vibebaton").glob("backup-*")
        self.assertIn("old", (backup / "credentials.json").read_text(encoding="utf-8"))

    def test_a_folder_that_could_leak_or_loop_is_refused(self) -> None:
        (self.root / "repo/.git").mkdir(parents=True)
        for target in (self.project / "data", self.root / "repo/data", self.home / ".vibebaton/inner", self.home, self.keys.parent):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.move(target)
        self.assertEqual(credentials.default_credentials_path(), self.keys)

    def test_a_missing_data_folder_falls_back_to_the_default_one(self) -> None:
        (self.home / ".vibebaton/data_location.json").write_text(json.dumps({"data_dir": str(self.root / "gone")}), encoding="utf-8")
        self.assertEqual(studio_storage.data_dir(), self.home / ".vibebaton")

    def test_the_launcher_opens_the_default_project_but_a_restart_keeps_the_open_one(self) -> None:
        other = self.root / "other"
        opened = []
        with patch.object(studio_launcher, "launch_studio", side_effect=lambda **kwargs: opened.append(kwargs["repo_path"]) or 0):
            studio_launcher.main(["--repo", str(other)])
            studio_storage.save_default_workspace(self.keys, str(self.project))
            studio_launcher.main(["--repo", str(other)])
            studio_launcher.main(["--repo", str(other), "--restart"])
            studio_storage.save_default_workspace(self.keys, None)
            studio_launcher.main(["--repo", str(other)])
        self.assertEqual(opened, [other, self.project, other, other])

    def test_the_default_project_must_exist_and_keeps_other_settings(self) -> None:
        studio_settings.save(self.keys, 30)
        for value in ("relative", str(self.root / "missing"), 3):
            with self.subTest(value=value), self.assertRaises(ValueError):
                studio_storage.save_default_workspace(self.keys, value)
        studio_storage.save_default_workspace(self.keys, str(self.project))
        self.assertEqual(studio_settings.load(self.keys)["cli_scan_cache_minutes"], 30)
        self.assertEqual(studio_storage.describe(self.keys)["default_workspace"], str(self.project))

    def test_data_dir_and_expand_cache_pointer_reads_until_changed(self) -> None:
        target1 = self.root / "target1"
        target2 = self.root / "target2"
        target3 = self.root / "target3"
        target3.mkdir()

        self.move(target1)
        studio_storage._invalidate_data_dir_cache()
        real_read = studio_storage._read_pointer
        with patch.object(studio_storage, "_read_pointer", wraps=real_read) as mocked_read:
            for _ in range(3):
                self.assertEqual(studio_storage.data_dir(), target1)
                self.assertEqual(studio_storage.expand("~/.vibebaton/pricing_cache.json"), target1 / "pricing_cache.json")
            self.assertEqual(mocked_read.call_count, 1)

            self.move(target2)
            self.assertEqual(studio_storage.data_dir(), target2)
            self.assertEqual(studio_storage.expand("~/.vibebaton/pricing_cache.json"), target2 / "pricing_cache.json")
            self.assertEqual(mocked_read.call_count, 2)

            pointer = self.home / ".vibebaton" / "data_location.json"
            replacement = self.home / ".vibebaton" / "data_location.new"
            replacement.write_text(json.dumps({"data_dir": str(target3)}), encoding="utf-8")
            replacement.replace(pointer)
            self.assertEqual(studio_storage.data_dir(), target3)
            self.assertEqual(studio_storage.data_dir(), target3)
            self.assertEqual(mocked_read.call_count, 3)

            target3.rmdir()
            self.assertEqual(studio_storage.data_dir(), self.home / ".vibebaton")
            self.assertEqual(mocked_read.call_count, 3)

    def test_move_data_dir_failed_pointer_replace_cleans_up_temp_file(self) -> None:
        target = self.root / "failed_move"
        with (
            patch.object(studio_storage.os, "replace", side_effect=OSError("replace failed")),
            self.assertRaisesRegex(OSError, "replace failed"),
        ):
            self.move(target)
        self.assertEqual(list((self.home / ".vibebaton").glob("*.tmp")), [])

    def test_move_data_dir_skips_tmp_and_lock_files_and_makes_unique_backups(self) -> None:
        (self.home / ".vibebaton" / ".credentials.yaml.lock").write_text("", encoding="utf-8")
        (self.home / ".vibebaton" / "studio_settings.json.tmp").write_text("{}", encoding="utf-8")
        target = self.root / "target_clean"
        self.move(target)
        self.assertFalse((target / ".credentials.yaml.lock").exists())
        self.assertFalse((target / "studio_settings.json.tmp").exists())
        self.assertEqual(list(target.glob("backup-*")), [])

        with patch.object(studio_storage.time, "strftime", return_value="20261227-010203"):
            self.move(None)
            self.move(target)
            self.move(None)
        backups = sorted((self.home / ".vibebaton").glob("backup-20261227-010203-*"))
        self.assertEqual(len(backups), 2)
        self.assertTrue(all((backup / "credentials.json").is_file() for backup in backups))


if __name__ == "__main__":
    unittest.main()

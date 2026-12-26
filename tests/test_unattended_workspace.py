"""Phase 33 AC02 and AC20 — real Studio requests against disposable repositories."""

import tempfile
import tomllib
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli, web_server
from tests.test_guided_api import GuidedApiTestCase, _git


class TestWorkspaceCreate(GuidedApiTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def create(self, path, **fields):
        return self._post("/api/workspace/create", {"path": str(path), **fields})

    def test_missing_and_empty_switch_config_store_and_generation(self):
        template = tomllib.loads(self.example_path.read_text(encoding="utf-8"))
        source_run = self.seed_run()
        self.assertEqual(self._get("/api/runs")[1]["runs"][0]["id"], source_run)
        empty = self.root / "empty"
        empty.mkdir()
        self.server.explicit_config_path = self.config_path
        for generation, target in enumerate((self.root / "missing" / "new", empty), 2):
            with self.subTest(target=target):
                status, info = self.create(target)
                self.assertEqual(status, 200, info)
                self.assertEqual(self._get("/api/workspace/info"), (200, info))
                self.assertEqual(self._get("/api/runs"), (200, {"runs": []}))
                self.assertEqual((info["path"], info["generation"]), (str(target), generation))
                self.assertFalse(info["config_is_default"])
                self.assertTrue(info["is_git_repo"] and info["has_commits"])
                self.assertEqual(_git(target, "rev-list", "--count", "HEAD"), "1")
                config = target / ".baton" / "baton.toml"
                self.assertEqual(self.server.loader.path, config)
                self.assertTrue(self.server.loader.current.unattended.enabled)
                data = tomllib.loads(config.read_text(encoding="utf-8"))
                self.assertIs(data["unattended"]["enabled"], True)
                for key in ("roles", "providers"):
                    self.assertEqual(data[key], template[key])
                db = target / data["daemon"]["db_path"]
                self.assertTrue(db.is_file())
                self.assertEqual(self.server.store.db_path, db)
        stale = {"path": str(self.repo), "generation": 1}
        status, body = self.create(self.root / "late", expected_workspace=stale)
        self.assertEqual((status, body["code"]), (409, "WORKSPACE_CHANGED"))
        self.assertFalse((self.root / "late").exists())

    def test_refuses_occupied_paths_and_nested_repositories_before_writing(self):
        for name in ("notes.txt", ".hidden", ".baton/baton.toml", "baton.toml"):
            with self.subTest(name=name):
                target = self.root / name.replace("/", "-")
                file = target / name
                file.parent.mkdir(parents=True)
                file.write_bytes(b"keep\x00\xff")
                self.assert_error(self.create(target), 400)
                self.assertEqual(file.read_bytes(), b"keep\x00\xff")
                self.assertFalse((target / ".git").exists())
        empty = self.repo / "empty"
        empty.mkdir()
        for path in ("relative", empty, empty / "missing" / "deep", self.repo / ".git" / "nested"):
            self.assert_error(self.create(path), 400)
        self.assertEqual(list(empty.iterdir()), [])
        self.assertEqual(self.server.workspace_generation, 1)

    def test_parent_becomes_a_repository_during_mkdir(self):
        target = self.root / "child"
        mkdir = Path.mkdir

        def concurrent_init(path, *args, **kwargs):
            mkdir(path, *args, **kwargs)
            if path == target:
                _git(self.root, "init", "-q")

        with patch.object(Path, "mkdir", concurrent_init):
            self.assert_error(self.create(target), 400)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(self.server.repo_path, self.repo)

    def test_config_arriving_after_last_directory_check_survives(self):
        target = self.root / "race"
        config = target / ".baton" / "baton.toml"
        mkdir = Path.mkdir

        def concurrent_write(path, *args, **kwargs):
            mkdir(path, *args, **kwargs)
            if path == config.parent:
                config.write_bytes(b"concurrent writer")

        with patch.object(Path, "mkdir", concurrent_write):
            status, body = self.create(target)
        self.assertEqual(status, 409, body)
        self.assertTrue(body["error"])
        self.assertEqual(config.read_bytes(), b"concurrent writer")
        self.assertEqual(_git(target, "rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.server.repo_path, self.repo)

    def test_busy_and_state_failure_do_not_switch(self):
        target = self.root / "project"
        with patch.object(self.server.store, "_live_background_approvals", return_value=True):
            status, body = self.create(target)
        self.assertEqual((status, body["code"]), (409, "RUN_BUSY"))
        self.assertFalse(target.exists())
        with patch.object(web_server, "StateStore", side_effect=OSError("disk full")):
            status, body = self.create(target)
        self.assertEqual(status, 400, body)
        self.assertIn("disk full", body["error"])
        self.assertEqual(_git(target, "rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.server.loader.path, self.config_path)
        self.assertEqual(self.server.store.db_path, self.store.db_path)
        self.assertEqual(self.server.workspace_generation, 1)

    def test_failed_workspace_info_keeps_original_binding(self):
        original = self._get("/api/workspace/info")
        with patch.object(web_server, "_workspace_info", side_effect=OSError("read failed")):
            status, body = self.create(self.root / "project")
        self.assertEqual(status, 500, body)
        self.assertIn("read failed", body["error"])
        self.assertEqual(self._get("/api/workspace/info"), original)
        self.assertEqual(self.server.store.db_path, self.store.db_path)

    def test_selection_git_settings_template_and_cli_stay_opt_in(self):
        def check_disabled(path):
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertFalse(data.get("unattended", {}).get("enabled", False))

        self.assertEqual(self._post("/api/workspace/select", {"path": str(self.root)})[0], 200)
        self.assertEqual(self.server.loader.path, self.example_path)
        check_disabled(self.example_path)
        config = self.root / ".baton" / "baton.toml"
        self.assertFalse(config.exists())
        self.assertEqual(self._post("/api/workspace/init-git")[0], 200)
        self.assertFalse(config.exists())
        status, _, body = self.send_json("/api/config/budget", {"budget_profile": "eco"}, method="PUT")
        self.assertEqual(status, 200, body)
        check_disabled(config)
        other = self.root / "cli"
        self.assertEqual(cli.main(["init", "--repo", str(other)]), 0)
        check_disabled(other / ".baton" / "baton.toml")

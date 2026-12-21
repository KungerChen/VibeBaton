"""AC03: locked TOML edit helper, deadlock safety, and upgrade failure semantics."""
from __future__ import annotations

import inspect
import threading
import unittest
from unittest.mock import patch

from tests.test_model_upgrades_api import UpgradeApiCase, SOL
from vibebaton import web_server


class EditRepoTomlLockedTests(UpgradeApiCase):
    def test_source_has_no_config_lock_acquisition(self):
        source = inspect.getsource(web_server._edit_repo_toml_locked)
        self.assertNotIn("config_lock", source)
        self.assertNotIn("with ", source)

    def test_callable_with_caller_holding_config_lock(self):
        done = []
        with self.server.config_lock:
            thread = threading.Thread(target=lambda: done.append(web_server._edit_repo_toml_locked(
                self.server, "policies", {"budget_profile": "eco"}, mismatch="m", edit_error="e", save_error="s")))
            thread.start()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(done), 1)

    def test_upgrade_write_and_reload_failures_are_distinct(self):
        self._write_project_toml()
        request = {"fingerprints": [SOL], "expected_workspace": {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}}
        with patch.object(web_server, "_replace_config_file", side_effect=OSError("disk full")):
            write = web_server.apply_role_model_upgrades(self.server, request)
        with patch.object(web_server.HotReloadConfig, "reload", side_effect=OSError("reload failed")):
            reload = web_server.apply_role_model_upgrades(self.server, request)
        self.assertEqual((write[0], reload[0]), (500, 500))
        self.assertEqual((write[1]["error"], reload[1]["error"]), ("Cannot save role models (disk full)", "Cannot reload role models (reload failed)"))
        self.assertNotEqual(write[1], reload[1])

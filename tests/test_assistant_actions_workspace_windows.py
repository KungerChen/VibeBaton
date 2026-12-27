"""Windows-only path namespace tests for workspace switch actions."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import WORKSPACE_RUN_IDS
from tests.test_assistant_actions_workspace import WorkspaceActionTestCase
from vibebaton.assistant_actions import ACTIONS, ActionError


def _extended_path(path: Path) -> str:
    resolved = str(path.resolve())
    if resolved.startswith("\\\\?\\"):
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


@unittest.skipUnless(sys.platform == "win32", "Windows path namespaces are Windows-specific")
class SwitchWorkspaceWindowsActionTests(WorkspaceActionTestCase):
    def test_windows_extended_length_spellings_are_rejected_like_ordinary_paths(self) -> None:
        definition = ACTIONS["switch_workspace"]
        fake_home = self.root / "home"
        (fake_home / ".vibebaton" / "subdir").mkdir(parents=True)
        (self.repo_a / ".baton" / "runs").mkdir(exist_ok=True)
        protected = (
            (Path(self.repo_a.anchor), "disk_root"),
            (fake_home, "home_directory"),
            (fake_home / ".vibebaton", "sensitive_directory"),
            (fake_home / ".vibebaton" / "subdir", "sensitive_directory"),
            (self.repo_a.parent, "workspace_ancestor"),
            (self.repo_a / ".baton", "engine_directory"),
            (self.repo_a / ".baton" / "runs", "engine_directory"),
            (self.repo_a / ".git", "engine_directory"),
            (self.root / "secrets", "sensitive_directory"),
            (self.root / "settings", "sensitive_directory"),
        )
        with patch.object(Path, "home", return_value=fake_home):
            for path, reason in protected:
                resolved = str(path.resolve())
                for spelling in (resolved, _extended_path(path)):
                    with self.subTest(target=spelling), \
                            self.assertRaisesRegex(ActionError, reason):
                        definition.validate({"path": spelling}, self.ctx())

        validated = definition.validate({"path": _extended_path(self.repo_b)}, self.ctx())
        self.assertEqual(validated, {"path": str(self.repo_b.resolve())})

    def test_windows_extended_length_switch_stores_the_ordinary_workspace_path(self) -> None:
        definition = ACTIONS["switch_workspace"]
        params = definition.validate({"path": _extended_path(self.repo_b)}, self.ctx())
        self.assertEqual(params, {"path": str(self.repo_b.resolve())})

        with self.server._launch_lock, self.server.config_lock:
            status, body = definition.execute(params, self.ctx())
        self.assertEqual(status, 200, body)
        self.assertEqual(self.server.repo_path, self.repo_b)
        self.assertEqual(self.server.store.workspace, str(self.repo_b.resolve()))

        back = definition.validate({"path": str(self.repo_a)}, self.ctx())
        notes = " ".join(definition.preview(back, self.ctx("en")).notes)
        self.assertIn("Unfinished runs in this project: 1", notes)
        self.assertIn(WORKSPACE_RUN_IDS[1], notes)
        self.assertNotIn(WORKSPACE_RUN_IDS[0], notes)


if __name__ == "__main__":
    unittest.main()

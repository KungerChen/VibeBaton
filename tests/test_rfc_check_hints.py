"""Contract tests for the read-only workspace verification command hints."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_web_server import WebServerTestCase
from vibebaton import brainstorm


def _write_package(folder: Path, scripts: dict[str, str]) -> None:
    (folder / "package.json").write_text(json.dumps({"scripts": scripts}), encoding="utf-8")


class TestRepoCheckCommands(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()

    def test_root_package_scripts_include_sources(self) -> None:
        _write_package(self.repo, {"test": "vitest run", "build": "vite build"})

        self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [
            {"command": "npm run test", "source": "package.json: vitest run"},
            {"command": "npm run build", "source": "package.json: vite build"},
        ])

    def test_first_level_package_scripts_include_directory_and_source(self) -> None:
        web = self.repo / "web"
        web.mkdir()
        _write_package(web, {"test": "vitest run"})

        self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [
            {"command": "cd web && npm run test", "source": "web/package.json: vitest run"},
        ])

    def test_command_and_source_remain_intact_with_parentheses_in_directory(self) -> None:
        web = self.repo / "web  (studio)"
        web.mkdir()
        _write_package(web, {"test:unit": "vitest run  (unit)"})

        hints = [{
            "command": "cd 'web  (studio)' && npm run test:unit",
            "source": "web  (studio)/package.json: vitest run  (unit)",
        }]
        self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), hints)
        self.assertIn(f"- {hints[0]['command']}  ({hints[0]['source']})", brainstorm.project_context(self.repo))

    def test_pyproject_with_pytest(self) -> None:
        (self.repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")

        self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [
            {"command": "python -m pytest", "source": "pyproject.toml"},
        ])

    def test_pyproject_with_tests_directory(self) -> None:
        (self.repo / "pyproject.toml").write_text('[project]\nname = "sample"\n', encoding="utf-8")
        (self.repo / "tests").mkdir()

        self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [
            {"command": "python -m unittest discover -s tests", "source": "pyproject.toml, tests/"},
        ])

    def test_local_regression_runner_takes_precedence_over_optional_pytest(self) -> None:
        (self.repo / "pyproject.toml").write_text('dev = ["pytest"]', encoding="utf-8")
        scripts = self.repo / "scripts"
        scripts.mkdir()
        for name in ("run_tests_parallel.py", "run_wsl_regression.py", "wsl_trial_studio.py"):
            (scripts / name).touch()
        self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [
            {"command": "python scripts/run_tests_parallel.py", "source": "scripts/run_tests_parallel.py"},
        ])

    def test_no_manifests(self) -> None:
        (self.repo / "tests").mkdir()

        self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [])

    def test_manifest_symlinks_outside_repo_are_not_read(self) -> None:
        _write_package(self.tmp, {"test": "vitest run"})
        (self.tmp / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
        try:
            for name in ("package.json", "pyproject.toml"):
                os.symlink(self.tmp / name, self.repo / name)
        except (OSError, NotImplementedError) as exc:
            reason = f"Cannot create a manifest symlink: {exc}"
            print(reason)
            self.skipTest(reason)

        with patch.object(Path, "read_text", side_effect=AssertionError("External manifest read")) as read:
            self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [])
        read.assert_not_called()

    def test_manifest_containment_without_symlink_privileges(self) -> None:
        resolve_path = Path.resolve
        manifests = {self.repo / name for name in ("package.json", "pyproject.toml")}

        def resolve(path: Path) -> Path:
            if path in manifests:
                return self.tmp / path.name
            return resolve_path(path)

        with (
            patch.object(Path, "resolve", resolve),
            patch.object(Path, "read_text", side_effect=AssertionError("External manifest read")) as read,
        ):
            self.assertEqual(brainstorm.detect_repo_check_commands(self.repo), [])
        read.assert_not_called()

    def test_hints_match_chat_scope_and_order(self) -> None:
        for relative in ("Zulu", "alpha", "alpha/nested", "node_modules", "credentials-store"):
            folder = self.repo / relative
            folder.mkdir()
            _write_package(folder, {"test": "vitest run  (unit)"})

        hints = brainstorm.detect_repo_check_commands(self.repo)
        self.assertEqual(hints, [
            {"command": "cd alpha && npm run test", "source": "alpha/package.json: vitest run  (unit)"},
            {"command": "cd Zulu && npm run test", "source": "Zulu/package.json: vitest run  (unit)"},
        ])
        context = brainstorm.project_context(self.repo)
        _, _, commands = context.partition("Detected test/build commands:\n")
        self.assertEqual(commands.splitlines(), [f"- {hint['command']}  ({hint['source']})" for hint in hints])

    def test_hints_are_capped_at_twenty(self) -> None:
        _write_package(self.repo, {f"check-{index}": "vitest run" for index in range(21)})

        hints = brainstorm.detect_repo_check_commands(self.repo)
        self.assertEqual([hint["command"] for hint in hints], [f"npm run check-{index}" for index in range(20)])


class TestRfcCheckHintsApi(WebServerTestCase):
    def test_get_returns_workspace_hints_without_launching_processes(self) -> None:
        _write_package(self.repo, {"test": "vitest run"})
        expected = {"commands": [{"command": "npm run test", "source": "package.json: vitest run"}]}

        with (
            patch("subprocess.run", side_effect=AssertionError("Unexpected subprocess.run")) as run,
            patch("subprocess.Popen", side_effect=AssertionError("Unexpected subprocess.Popen")) as popen,
        ):
            self.assertEqual({"commands": brainstorm.detect_repo_check_commands(self.repo)}, expected)
            status, _, body = self.get("/api/rfc/check-hints")

        self.assertEqual((status, body), (200, expected))
        run.assert_not_called()
        popen.assert_not_called()

    def test_get_returns_empty_for_manifest_less_and_missing_workspaces(self) -> None:
        status, _, body = self.get("/api/rfc/check-hints")
        self.assertEqual((status, body), (200, {"commands": []}))

        with patch.object(self.server, "repo_path", self.repo / "missing"):
            status, _, body = self.get("/api/rfc/check-hints")
        self.assertEqual((status, body), (200, {"commands": []}))

    def test_get_returns_empty_when_workspace_cannot_be_listed(self) -> None:
        _write_package(self.repo, {"test": "vitest run"})

        with patch.object(Path, "iterdir", side_effect=PermissionError("Workspace is unreadable")):
            status, _, body = self.get("/api/rfc/check-hints")

        self.assertEqual((status, body), (200, {"commands": []}))

    def test_get_skips_an_undecodable_manifest(self) -> None:
        (self.repo / "pyproject.toml").write_bytes(b"\xff")

        status, _, body = self.get("/api/rfc/check-hints")

        self.assertEqual((status, body), (200, {"commands": []}))

"""Workspace actions: role doctor, CLI scan, Git init, and workspace switch."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import WORKSPACE_RUN_IDS, make_workspace_pair
from vibebaton import assistant_actions_workspace, web_server
from vibebaton.assistant_actions import (
    ACTIONS, ActionContext, ActionError, CardRegistry, display_workspace_path, propose,
)
from vibebaton.schemas import RunStatus
from vibebaton.web_server import _CanvasHTTPServer, create_server


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, timeout=15,
    )
    return result.stdout.strip()


def _extended_path(path: Path) -> str:
    resolved = str(path.resolve())
    if resolved.startswith("\\\\?\\"):
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


class WorkspaceActionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo_a, self.repo_b = make_workspace_pair(self.root)
        (self.root / "secrets").mkdir()
        (self.root / "settings").mkdir()
        (self.root / "secrets" / "credentials.json").write_text("{}\n", encoding="utf-8")
        (self.root / "settings" / "assistant_config.json").write_text("{}\n", encoding="utf-8")
        self.registry = CardRegistry()
        self.probe_calls: list[dict[str, object]] = []
        self.probe_locks: tuple[bool, bool] | None = None
        self.server = self.make_server(self.repo_a)

    def make_server(self, repo: Path) -> _CanvasHTTPServer:
        return self.enterContext(create_server(
            repo, port=0,
            credentials_path=self.root / "secrets" / "credentials.json",
            assistant_config_path=self.root / "settings" / "assistant_config.json",
            provider_probe=self.probe,
        ))

    def probe(self, config: object, **kwargs: object) -> dict[str, object]:
        self.probe_locks = (self.server._launch_lock.locked(), self.server.config_lock.locked())
        self.probe_calls.append(kwargs)
        return {
            "ok": True, "provider": "codex_sub", "detail": "Fixture provider is ready",
            "latency_ms": 0.0, "install_hint": "",
        }

    def ctx(self, language: str = "en", server: _CanvasHTTPServer | None = None) -> ActionContext:
        target = server or self.server
        return ActionContext(target, "session", language, target.workspace_generation)

    def seed_run(self, run_id: str, status: RunStatus) -> None:
        store = self.server.store
        store.create_run(self.repo_a, self.repo_a / "README.md", run_id=run_id)
        store.update_run_status(run_id, status, human_prompt="Approve" if status is RunStatus.WAITING_HUMAN else None)


class RegistrationTests(unittest.TestCase):
    def test_all_four_workspace_actions_are_registered(self) -> None:
        expected = {
            "run_role_doctor": ("project", "none_after_check"),
            "scan_cli_registry": ("device", "none_after_check"),
            "init_git": ("project", "all"),
            "switch_workspace": ("device", "all"),
        }
        for name, (scope, lock_mode) in expected.items():
            with self.subTest(name=name):
                definition = ACTIONS[name]
                self.assertEqual(definition.execute.__module__, assistant_actions_workspace.__name__)
                self.assertEqual((definition.scope, definition.lock_mode), (scope, lock_mode))
                self.assertIs(definition.params_schema["additionalProperties"], False)


class RoleDoctorActionTests(WorkspaceActionTestCase):
    def test_preview_states_one_model_call_and_uses_generation_as_fingerprint(self) -> None:
        definition = ACTIONS["run_role_doctor"]
        card = propose("run_role_doctor", {"role": "L0"}, self.ctx("en"), self.registry, after_repo_read=False)
        self.assertEqual((card.scope, card.fingerprint, card.relaxing), ("project", 1, False))
        self.assertEqual(card.rows, [])
        self.assertEqual(len(card.notes), 1)
        self.assertIn("one model call", card.notes[0])
        self.assertIn("L0", card.notes[0])

        chinese = propose("run_role_doctor", {"role": "L0"}, self.ctx("zh"), self.registry, after_repo_read=False)
        self.assertIn("一次模型调用", chinese.notes[0])
        self.assertEqual(definition.validate({"role": " L0 "}, self.ctx()), {"role": "L0"})
        for params in ({}, {"role": ""}, {"role": 7}, {"role": "L0", "provider": "codex_sub"},
                       {"role": "missing"}):
            with self.subTest(params=params), self.assertRaisesRegex(ActionError, "invalid_role"):
                propose("run_role_doctor", params, self.ctx(), self.registry, after_repo_read=False)

    def test_execute_prepares_under_locks_then_makes_the_model_call_outside(self) -> None:
        observed: list[tuple[bool, bool]] = []
        original = web_server._post_doctor_role_locked

        def prepare(server: _CanvasHTTPServer, body: dict[str, object]) -> object:
            observed.append((server._launch_lock.locked(), server.config_lock.locked()))
            return original(server, body)

        with patch.object(web_server, "_post_doctor_role_locked", side_effect=prepare):
            status, body = ACTIONS["run_role_doctor"].execute({"role": "L0"}, self.ctx())
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(observed, [(True, True)])
        self.assertEqual(self.probe_locks, (False, False))
        self.assertEqual([call["role"] for call in self.probe_calls], ["L0"])

    def test_execute_refuses_a_stale_generation_before_preparing(self) -> None:
        stale = self.ctx()
        self.server.workspace_generation += 1
        with patch.object(web_server, "_post_doctor_role_locked") as prepare:
            with self.assertRaisesRegex(ActionError, "workspace_changed"):
                ACTIONS["run_role_doctor"].execute({"role": "L0"}, stale)
            prepare.assert_not_called()
        self.assertEqual(self.probe_calls, [])


class CliScanActionTests(WorkspaceActionTestCase):
    def test_repo_path_is_rejected_without_creating_a_card(self) -> None:
        definition = ACTIONS["scan_cli_registry"]
        self.assertEqual(definition.validate({}, self.ctx()), {})
        with patch.object(self.registry, "create") as create:
            for params in ({"repo_path": str(self.repo_b)}, {"repo_path": ""}, {"other": 1}):
                with self.subTest(params=params), self.assertRaisesRegex(ActionError, "invalid_params"):
                    propose("scan_cli_registry", params, self.ctx(), self.registry, after_repo_read=False)
            create.assert_not_called()

    def test_preview_is_device_scoped_and_fixed_to_the_current_workspace(self) -> None:
        card = propose("scan_cli_registry", {}, self.ctx("en"), self.registry, after_repo_read=False)
        self.assertEqual((card.scope, card.fingerprint, card.relaxing), ("device", 1, False))
        self.assertEqual(card.rows, [])
        self.assertIn("current workspace", card.notes[0])

    def test_execute_prepares_under_locks_then_scans_outside(self) -> None:
        observed: dict[str, object] = {}
        original = web_server._post_cli_registry_scan_locked

        def prepare(server: _CanvasHTTPServer, repo_path: Path) -> object:
            observed["prepare_locks"] = (server._launch_lock.locked(), server.config_lock.locked())
            observed["repo_path"] = repo_path
            return original(server, repo_path)

        def run(prepared: object) -> tuple[int, dict[str, object]]:
            observed["run_locks"] = (self.server._launch_lock.locked(), self.server.config_lock.locked())
            observed["scanned_path"] = prepared.repo_path
            return 200, {"scan": {}, "lineup": {}}

        with patch.object(web_server, "_post_cli_registry_scan_locked", side_effect=prepare), \
                patch.object(web_server, "_run_cli_registry_scan", side_effect=run):
            status, body = ACTIONS["scan_cli_registry"].execute({}, self.ctx())
        self.assertEqual((status, body), (200, {"scan": {}, "lineup": {}}))
        self.assertEqual(observed["prepare_locks"], (True, True))
        self.assertEqual(observed["run_locks"], (False, False))
        self.assertEqual(observed["repo_path"], self.repo_a)
        self.assertEqual(observed["scanned_path"], self.repo_a)

    def test_execute_refuses_a_stale_generation_before_preparing(self) -> None:
        stale = self.ctx()
        self.server.workspace_generation += 1
        with patch.object(web_server, "_post_cli_registry_scan_locked") as prepare, \
                patch.object(web_server, "_run_cli_registry_scan") as run:
            with self.assertRaisesRegex(ActionError, "workspace_changed"):
                ACTIONS["scan_cli_registry"].execute({}, stale)
            prepare.assert_not_called()
            run.assert_not_called()
        self.assertEqual((self.server.repo_path, self.server.workspace_generation),
                         (self.repo_a, 2))


class InitGitActionTests(WorkspaceActionTestCase):
    def test_fingerprint_and_first_commit_on_a_plain_directory(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        server = self.make_server(plain)
        ctx = self.ctx(server=server)
        definition = ACTIONS["init_git"]
        self.assertEqual(definition.validate({}, ctx), {})
        with self.assertRaisesRegex(ActionError, "invalid_params"):
            definition.validate({"repo_path": str(plain)}, ctx)
        self.assertEqual(definition.fingerprint({}, ctx), (False, False))

        card = propose("init_git", {}, ctx, self.registry, after_repo_read=False)
        self.assertEqual((card.scope, card.fingerprint, card.relaxing), ("project", (False, False), False))
        self.assertEqual(card.rows, [{
            "label": "Git repository", "before": "Not initialized", "after": "Initialized",
        }])
        self.assertIn("first commit", card.notes[0])

        with server._launch_lock, server.config_lock:
            status, body = definition.execute({}, ctx)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["created"], body["is_git_repo"], body["has_commits"]), (True, True, True))
        self.assertEqual(_git(plain, "rev-list", "--count", "HEAD"), "1")
        self.assertEqual(_git(plain, "ls-tree", "-r", "HEAD"), "")
        self.assertEqual(definition.fingerprint({}, ctx), (True, True))

        head = _git(plain, "rev-parse", "HEAD")
        with server._launch_lock, server.config_lock:
            status, body = definition.execute({}, ctx)
        self.assertEqual((status, body["created"]), (200, False))
        self.assertEqual(_git(plain, "rev-parse", "HEAD"), head)

    def test_existing_main_is_never_changed(self) -> None:
        definition = ACTIONS["init_git"]
        ctx = self.ctx()
        self.assertEqual(definition.fingerprint({}, ctx), (True, True))
        head = _git(self.repo_a, "rev-parse", "HEAD")
        count = _git(self.repo_a, "rev-list", "--count", "HEAD")
        (self.repo_a / "draft.txt").write_text("not committed\n", encoding="utf-8")

        with self.server._launch_lock, self.server.config_lock:
            status, body = definition.execute({}, ctx)
        self.assertEqual((status, body["created"]), (200, False))
        self.assertEqual(_git(self.repo_a, "rev-parse", "HEAD"), head)
        self.assertEqual(_git(self.repo_a, "rev-list", "--count", "HEAD"), count)
        self.assertEqual(_git(self.repo_a, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertIn("?? draft.txt", _git(self.repo_a, "status", "--porcelain"))

    def test_repo_without_commits_is_repaired_with_an_empty_first_commit(self) -> None:
        plain = self.root / "no-commit"
        plain.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(plain)], check=True, capture_output=True)
        (plain / "notes.txt").write_text("my own file\n", encoding="utf-8")
        _git(plain, "add", "notes.txt")
        server = self.make_server(plain)
        ctx = self.ctx(server=server)
        definition = ACTIONS["init_git"]
        self.assertEqual(definition.fingerprint({}, ctx), (True, False))

        with server._launch_lock, server.config_lock:
            status, body = definition.execute({}, ctx)
        self.assertEqual((status, body["created"], body["has_commits"]), (200, False, True))
        self.assertEqual(_git(plain, "ls-tree", "-r", "HEAD"), "")
        self.assertEqual(_git(plain, "diff", "--cached", "--name-only"), "notes.txt")


class SwitchWorkspaceActionTests(WorkspaceActionTestCase):
    def test_validation_rejects_every_forbidden_target(self) -> None:
        definition = ACTIONS["switch_workspace"]
        fake_home = self.root / "home"
        (fake_home / ".vibebaton").mkdir(parents=True)
        (self.repo_a / ".baton" / "runs").mkdir(exist_ok=True)
        targets = (
            ("relative/dir", "invalid_path"),
            (str(self.root / "missing"), "invalid_path"),
            (str(self.repo_a / ".baton"), "engine_directory"),
            (str(self.repo_a / ".baton" / "runs"), "engine_directory"),
            (str(self.repo_a / ".git"), "engine_directory"),
            (str(self.repo_a / ".git" / "refs"), "engine_directory"),
            (self.repo_a.anchor, "disk_root"),
            (str(self.repo_a.parent), "workspace_ancestor"),
            (str(self.root / "secrets"), "sensitive_directory"),
            (str(self.root / "settings"), "sensitive_directory"),
        )
        for target, reason in targets:
            with self.subTest(target=target), self.assertRaisesRegex(ActionError, reason):
                definition.validate({"path": target}, self.ctx())

        with self.assertRaises(ActionError):
            definition.validate({"path": str(Path.home().resolve())}, self.ctx())
        with patch.object(Path, "home", return_value=fake_home):
            with self.assertRaisesRegex(ActionError, "home_directory"):
                definition.validate({"path": str(fake_home)}, self.ctx())
            with self.assertRaisesRegex(ActionError, "sensitive_directory"):
                definition.validate({"path": str(fake_home / ".vibebaton")}, self.ctx())

        with patch.object(self.registry, "create") as create:
            with self.assertRaisesRegex(ActionError, "invalid_path"):
                propose("switch_workspace", {"path": "relative"}, self.ctx(), self.registry, after_repo_read=False)
            create.assert_not_called()

        self.assertEqual(
            definition.validate({"path": str(self.repo_b)}, self.ctx()),
            {"path": str(self.repo_b.resolve())},
        )
        with self.assertRaisesRegex(ActionError, "invalid_path"):
            definition.validate({"path": str(self.repo_b), "force": True}, self.ctx())

    def test_validation_rejects_subdirectories_inside_sensitive_dirs_but_allows_sibling_projects(self) -> None:
        definition = ACTIONS["switch_workspace"]
        fake_home = self.root / "home"
        vibebaton_sub = fake_home / ".vibebaton" / "nested" / "subdir"
        vibebaton_sub.mkdir(parents=True)
        secrets_sub = self.root / "secrets" / "subdir"
        secrets_sub.mkdir(parents=True)
        settings_sub = self.root / "settings" / "subdir"
        settings_sub.mkdir(parents=True)

        with patch.object(Path, "home", return_value=fake_home):
            for subdir in (vibebaton_sub, secrets_sub, settings_sub):
                with self.subTest(subdir=subdir), self.assertRaisesRegex(ActionError, "sensitive_directory"):
                    definition.validate({"path": str(subdir)}, self.ctx())
            self.assertEqual(
                definition.validate({"path": str(self.repo_b)}, self.ctx()),
                {"path": str(self.repo_b.resolve())},
            )

        # Shared temp parent holding both config/credentials and repos must still allow sibling switches.
        shared_server = self.enterContext(create_server(
            self.repo_a, port=0,
            credentials_path=self.root / "credentials.json",
            assistant_config_path=self.root / "assistant_config.json",
            provider_probe=self.probe,
        ))
        self.assertEqual(
            definition.validate({"path": str(self.repo_b)}, self.ctx(server=shared_server)),
            {"path": str(self.repo_b.resolve())},
        )

    def test_preview_lists_unfinished_runs_and_the_all_tabs_warning(self) -> None:
        paused = "run-20261206-150001-pause0"
        waiting = "run-20261206-150002-wait00"
        failed = "run-20261206-150003-fail00"
        self.seed_run(paused, RunStatus.PAUSED)
        self.seed_run(waiting, RunStatus.WAITING_HUMAN)
        self.seed_run(failed, RunStatus.FAILED)

        card = propose("switch_workspace", {"path": str(self.repo_b)}, self.ctx("en"), self.registry,
                       after_repo_read=False)
        self.assertEqual((card.scope, card.fingerprint, card.relaxing), ("device", str(self.repo_a), False))
        self.assertEqual(card.rows, [{
            "label": "Workspace",
            "before": display_workspace_path(self.repo_a),
            "after": display_workspace_path(self.repo_b),
        }])
        notes = " ".join(card.notes)
        self.assertIn("Unfinished runs in this project: 3", notes)
        for run_id in (WORKSPACE_RUN_IDS[0], paused, waiting):
            self.assertIn(run_id, notes)
        self.assertNotIn(failed, notes)
        self.assertIn("all tabs of this Studio service", notes)

        chinese = propose("switch_workspace", {"path": str(self.repo_b)}, self.ctx("zh"), self.registry,
                          after_repo_read=False)
        chinese_notes = " ".join(chinese.notes)
        self.assertIn("3 个未结束的运行", chinese_notes)
        self.assertIn(WORKSPACE_RUN_IDS[0], chinese_notes)
        self.assertIn("所有标签页", chinese_notes)

    def test_execute_switches_the_workspace_and_bumps_the_generation(self) -> None:
        definition = ACTIONS["switch_workspace"]
        params = definition.validate({"path": str(self.repo_b)}, self.ctx())
        with self.server._launch_lock, self.server.config_lock:
            status, body = definition.execute(params, self.ctx())
        self.assertEqual(status, 200, body)
        self.assertEqual((body["path"], body["generation"]), (str(self.repo_b), 2))
        self.assertEqual(self.server.repo_path, self.repo_b)
        self.assertEqual(definition.fingerprint(params, self.ctx()), str(self.repo_b))

    def test_execute_rechecks_the_target_before_switching(self) -> None:
        definition = ACTIONS["switch_workspace"]
        params = definition.validate({"path": str(self.repo_b)}, self.ctx())
        self.repo_b.rename(self.root / "moved-b")

        with self.server._launch_lock, self.server.config_lock:
            with self.assertRaisesRegex(ActionError, "invalid_path"):
                definition.execute(params, self.ctx())
        self.assertEqual((self.server.repo_path, self.server.workspace_generation),
                         (self.repo_a, 1))

    @unittest.skipUnless(sys.platform == "win32", "Windows path namespaces are Windows-specific")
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

    @unittest.skipUnless(sys.platform == "win32", "Windows path namespaces are Windows-specific")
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

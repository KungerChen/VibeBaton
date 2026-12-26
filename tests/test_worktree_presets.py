"""Phase 27 M1 tests: generic [worktree] presets, metadata cleanup, copy_files guards, and gate PYTHONPATH."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from vibebaton import config, gates, git_ops
from vibebaton.cli_runner import CLIResult
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec
from vibebaton.web_server import create_server


def _init_repo(repo: Path, files: dict[str, str] | None = None) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    for rel, text in (files or {"README.md": "# Demo\n"}).items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _base_config_dict(**extra: object) -> dict[str, object]:
    return {
        "daemon": {},
        "policies": {},
        "providers": {
            "codex_sub": {
                "type": "cli",
                "command": ["codex", "exec", "{model}"],
            }
        },
        "roles": {
            "critical_executor": {"provider": "codex_sub", "model": "gpt-6.2-sol@high"},
        },
        **extra,
    }


class WorktreeConfigTests(unittest.TestCase):
    def test_omitted_worktree_keeps_legacy_default_and_explicit_overrides(self) -> None:
        cfg_default = config.parse_config_dict(_base_config_dict())
        self.assertFalse(cfg_default.worktree.explicit)
        self.assertEqual(git_ops.effective_worktree_presets(cfg_default.worktree), (["web/node_modules"], []))

        cfg_explicit_empty = config.parse_config_dict(_base_config_dict(worktree={"shared_dirs": [], "copy_files": []}))
        self.assertTrue(cfg_explicit_empty.worktree.explicit)
        self.assertEqual(git_ops.effective_worktree_presets(cfg_explicit_empty.worktree), ([], []))

        cfg_custom = config.parse_config_dict(_base_config_dict(worktree={
            "shared_dirs": [r".\packages\app\node_modules/", ".venv"],
            "copy_files": [".env.test", "./config\\local.test.json"],
        }))
        self.assertEqual(cfg_custom.worktree.shared_dirs, ["packages/app/node_modules", ".venv"])
        self.assertEqual(cfg_custom.worktree.copy_files, [".env.test", "config/local.test.json"])

    def test_rejects_unsafe_and_overlapping_worktree_paths(self) -> None:
        bad_cases = (
            {"shared_dirs": ["../escape"]},
            {"shared_dirs": ["/abs/path"]},
            {"shared_dirs": ["C:\\venv"]},
            {"shared_dirs": [".git/hooks"]},
            {"shared_dirs": [".baton/runs"]},
            {"shared_dirs": [""]},
            {"copy_files": ["../.env.test"]},
            {"shared_dirs": ["packages", "packages/app/node_modules"]},
            {"shared_dirs": [".venv"], "copy_files": [".venv/pyvenv.cfg"]},
            {"unknown": []},
            {"shared_dirs": "not-a-list"},
        )
        for worktree in bad_cases:
            with self.subTest(worktree=worktree):
                with self.assertRaises(ValueError):
                    config.parse_config_dict(_base_config_dict(worktree=worktree))


class WorktreePresetLifecycleTests(unittest.TestCase):
    def test_each_inspection_reads_its_own_metadata_and_corrupt_json_grants_no_exemptions(self) -> None:
        wt = Path("checkout")
        good = json.dumps({"copy_files": {"seed": "f" * 64}})
        with (
            patch.object(git_ops, "_preset_meta_path", return_value=Path("metadata.json")) as locate,
            patch.object(Path, "read_text", side_effect=[good, "{", "[]", good]),
        ):
            for expected in ({"seed": "f" * 64}, {}, {}, {"seed": "f" * 64}):
                self.assertEqual(git_ops._load_preset_meta(wt)["copy_files"], expected)
            self.assertEqual(locate.call_count, 4)

    def test_shared_dirs_mount_and_detach_via_metadata_protecting_main_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {
                "packages/app/package.json": "{}\n",
                "pyproject.toml": "[project]\nname='demo'\n",
            })
            # Untracked shared dependency directories in main repo.
            dep_a = repo / "packages" / "app" / "node_modules" / "pkg"
            dep_a.mkdir(parents=True)
            (dep_a / "index.js").write_text("module.exports = 42;\n", encoding="utf-8")
            dep_b = repo / ".venv" / "Lib"
            dep_b.mkdir(parents=True)
            (dep_b / "marker.txt").write_text("keep-me\n", encoding="utf-8")

            settings = config.WorktreeSettings(shared_dirs=["packages/app/node_modules", ".venv"], explicit=True)
            wt = root / "wt-task-1"
            git_ops.create_worktree(repo, wt, "feat/task-1", "main", worktree_settings=settings)
            self.assertEqual((wt / "packages" / "app" / "node_modules" / "pkg" / "index.js").read_text(encoding="utf-8"), "module.exports = 42;\n")
            self.assertEqual((wt / ".venv" / "Lib" / "marker.txt").read_text(encoding="utf-8"), "keep-me\n")
            self.assertEqual(git_ops.mounted_worktree_shared_dirs(wt), [".venv", "packages/app/node_modules"])
            self.assertEqual(git_ops.list_changed_files(wt, base_ref="main"), [])
            self.assertEqual(git_ops.list_uncommitted_files(wt), [])

            # Even if config changes afterwards to omit those shared_dirs, removal uses metadata to safely detach first!
            empty_settings = config.WorktreeSettings(shared_dirs=[], explicit=True)
            git_ops.remove_worktree(repo, wt, branch_name="feat/task-1", worktree_settings=empty_settings)
            self.assertFalse(wt.exists())
            self.assertEqual((dep_a / "index.js").read_text(encoding="utf-8"), "module.exports = 42;\n")
            self.assertEqual((dep_b / "marker.txt").read_text(encoding="utf-8"), "keep-me\n")

    def test_copy_files_stay_invisible_when_clean_and_revert_when_modified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"src/app.py": "x = 1\n"})
            (repo / ".env.test").write_text("DB_URL=sqlite:///:memory:\n", encoding="utf-8")
            (repo / "config").mkdir()
            (repo / "config" / "local.test.json").write_text('{"mode": "test"}\n', encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=[".env.test", "config/local.test.json"],
                explicit=True,
            )
            wt = root / "wt-task-2"
            git_ops.create_worktree(repo, wt, "feat/task-2", "main", worktree_settings=settings)
            self.assertEqual((wt / ".env.test").read_text(encoding="utf-8"), "DB_URL=sqlite:///:memory:\n")
            self.assertEqual((wt / "config" / "local.test.json").read_text(encoding="utf-8"), '{"mode": "test"}\n')
            self.assertEqual(git_ops.list_changed_files(wt, base_ref="main"), [])
            self.assertEqual(git_ops.list_uncommitted_files(wt), [])
            with patch.object(git_ops, "_preset_meta_path", wraps=git_ops._preset_meta_path) as locate:
                self.assertTrue(git_ops.check_path_whitelist(wt, ["src/**"], base_ref="main").ok)
                locate.assert_called_once_with(wt)

            # Unmodified copy files stay out of task commits while real changes commit cleanly.
            (wt / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
            self.assertEqual(git_ops.list_changed_files(wt, base_ref="main"), ["src/app.py"])
            with patch.object(git_ops, "_preset_meta_path", wraps=git_ops._preset_meta_path) as locate:
                self.assertTrue(git_ops.commit_worktree_changes(wt, "feat: update app", base_ref="main", allowed_paths=["src/**"]))
                locate.assert_called_once_with(wt)
            committed = subprocess.run(
                ["git", "show", "--name-only", "--pretty=format:", "HEAD"], cwd=wt, capture_output=True, text=True, check=True,
            ).stdout.split()
            self.assertEqual(committed, ["src/app.py"])

            # Mutating a preset copy_file violates whitelist even under wildcard allowed_paths and restores exact original bytes!
            (wt / ".env.test").write_text("DB_URL=leaked\n", encoding="utf-8")
            wl = git_ops.check_path_whitelist(wt, ["*"], base_ref="main")
            self.assertFalse(wl.ok)
            self.assertEqual(wl.violations, [".env.test"])
            self.assertFalse(git_ops.commit_worktree_changes(wt, "should not include preset", base_ref="main"))
            git_ops.revert_disallowed_files(wt, wl.violations, base_ref="main")
            self.assertEqual((wt / ".env.test").read_text(encoding="utf-8"), "DB_URL=sqlite:///:memory:\n")
            self.assertEqual(git_ops.list_uncommitted_files(wt), [])

            # Non-force remove_worktree with discard_untracked_artifacts=True succeeds without WORKTREE_DIRTY!
            git_ops.remove_worktree(
                repo, wt, expected_branch="feat/task-2", force=False,
                discard_untracked_artifacts=True, worktree_settings=settings,
            )
            self.assertFalse(wt.exists())

    def test_restore_modified_preset_files_does_not_delete_through_parent_link_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"src/app.py": "x = 1\n"})
            (repo / "config").mkdir()
            (repo / "config" / "local.test.json").write_text('{"mode": "seeded"}\n', encoding="utf-8")

            outside_dir = root / "outside_dir"
            outside_dir.mkdir()
            sentinel = outside_dir / "local.test.json"
            sentinel.write_text('{"secret": "do-not-delete"}\n', encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=["config/local.test.json"],
                explicit=True,
            )
            wt = root / "wt-parent-escape"
            git_ops.create_worktree(repo, wt, "feat/parent-escape", "main", worktree_settings=settings)
            try:
                # Replace wt/config with a symlink/junction pointing outside the worktree.
                shutil.rmtree(wt / "config")
                self.assertTrue(git_ops._create_dir_link(outside_dir, wt / "config"))
                self.assertTrue(git_ops._is_link_or_reparse(wt / "config"))

                restored = git_ops.restore_modified_preset_files(wt)
                self.assertEqual(restored, ["config/local.test.json"])

                # External sentinel file must remain intact and unmodified.
                self.assertTrue(sentinel.is_file())
                self.assertEqual(sentinel.read_text(encoding="utf-8"), '{"secret": "do-not-delete"}\n')

                # Preset parent dir and file must be restored as real entries inside the worktree.
                self.assertFalse(git_ops._is_link_or_reparse(wt / "config"))
                self.assertTrue((wt / "config").is_dir())
                self.assertFalse(git_ops._is_link_or_reparse(wt / "config" / "local.test.json"))
                self.assertEqual(
                    (wt / "config" / "local.test.json").read_text(encoding="utf-8"),
                    '{"mode": "seeded"}\n',
                )
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/parent-escape", force=True, worktree_settings=settings)

    def test_detect_worktree_preset_candidates_skips_tracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            _init_repo(repo, {".env.test": "tracked-should-be-skipped\n"})
            (repo / ".venv").mkdir()
            (repo / "web" / "node_modules").mkdir(parents=True)
            (repo / "packages" / "ui" / "node_modules").mkdir(parents=True)
            (repo / ".env.test.local").write_text("SECRET=local\n", encoding="utf-8")

            candidates = git_ops.detect_worktree_preset_candidates(repo)
            self.assertEqual(candidates["shared_dirs"], [".venv", "packages/ui/node_modules", "web/node_modules"])
            self.assertEqual(candidates["copy_files"], [".env.test.local"])


class EditableVenvGateIsolationTests(unittest.TestCase):
    def test_gate_imports_worktree_code_ahead_of_editable_main_repo_pth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {
                "pkg_root.py": 'VALUE = "MAIN"\n',
                "src/pkg_src.py": 'VALUE = "MAIN_SRC"\n',
            })
            # Simulate an editable install in .venv pointing directly to the MAIN repository paths.
            win_sp = repo / ".venv" / "Lib" / "site-packages"
            posix_sp = repo / ".venv" / "lib" / "python3.11" / "site-packages"
            win_sp.mkdir(parents=True)
            posix_sp.mkdir(parents=True)
            (repo / ".venv" / "pyvenv.cfg").write_text("home = C:/Python\n", encoding="utf-8")
            pth_content = f"{repo.resolve()}\n{(repo / 'src').resolve()}\n"
            (win_sp / "demo.pth").write_text(pth_content, encoding="utf-8")
            (posix_sp / "demo.pth").write_text(pth_content, encoding="utf-8")
            dist_info = win_sp / "demo-0.1.dist-info"
            dist_info.mkdir()
            (dist_info / "direct_url.json").write_text(
                json.dumps({"url": repo.resolve().as_uri(), "dir_info": {"editable": True}}),
                encoding="utf-8",
            )

            warnings = gates.detect_editable_venv_warnings(repo)
            self.assertTrue(warnings)
            self.assertEqual(warnings[0]["venv_dir"], ".venv")

            wt = root / "wt"
            settings = config.WorktreeSettings(shared_dirs=[".venv"], explicit=True)
            git_ops.create_worktree(repo, wt, "feat/editable-test", "main", worktree_settings=settings)
            try:
                (wt / "pkg_root.py").write_text('VALUE = "WORKTREE"\n', encoding="utf-8")
                (wt / "src" / "pkg_src.py").write_text('VALUE = "WORKTREE_SRC"\n', encoding="utf-8")

                # Invoke Python using sys.executable WITHOUT setting PYTHONPATH externally:
                # put a sitecustomize or simulate .venv site-packages BEFORE CWD by passing -S?
                # Even simpler: run python -c adding .venv site-packages via site.addsitedir first and verify
                # PYTHONPATH (set by _run_gate_command) keeps worktree src & root ahead of .pth targets!
                cmd = (
                    f'"{sys.executable}" -c "import site; site.addsitedir(r\'{win_sp}\'); '
                    'import pkg_src, pkg_root; print(pkg_src.VALUE, pkg_root.VALUE)"'
                )
                result = asyncio.run(gates.run_gate_command(cmd, wt))
                self.assertTrue(result.passed, result.stderr or result.stdout)
                self.assertEqual(result.stdout.strip(), "WORKTREE_SRC WORKTREE")
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/editable-test", worktree_settings=settings)


class EngineWorktreePresetTests(unittest.TestCase):
    def test_prompt_includes_shared_deps_and_worker_preset_edit_reverts_with_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            _init_repo(repo, {"src/app.py": "VALUE = 1\n"})
            (repo / ".venv").mkdir()
            (repo / ".env.test").write_text("TEST_SECRET=keep\n", encoding="utf-8")

            cfg_dir = repo / ".baton"
            cfg_dir.mkdir(exist_ok=True)
            cfg_path = cfg_dir / "baton.toml"
            cfg_path.write_text(
                "\n".join([
                    "[daemon]",
                    'base_branch = "main"',
                    'dev_branch = "dev"',
                    'worktree_root = ".baton/worktrees"',
                    "prevent_sleep_windows = false",
                    "",
                    "[policies]",
                    "max_task_self_heals = 1",
                    "",
                    "[worktree]",
                    'shared_dirs = [".venv"]',
                    'copy_files = [".env.test"]',
                    "",
                    "[providers.fake]",
                    'type = "cli"',
                    f'command = ["{sys.executable.replace(chr(92), "/")}", "-c", "pass"]',
                    "",
                    "[roles.critical_executor]",
                    'provider = "fake"',
                    'model = "fake-model"',
                    "",
                    "[roles.tactical_planner]",
                    'provider = "fake"',
                    'model = "fake-model"',
                ]) + "\n",
                encoding="utf-8",
            )

            loader = config.HotReloadConfig(cfg_path)
            store = StateStore(repo / ".baton" / "state.sqlite")
            engine = OrchestrationEngine(repo, loader, store)
            run_id = "run-preset-guard"
            spec = TaskSpec(
                id="T1",
                title="Modify app cleanly",
                description="Update src/app.py only.",
                assignee_role="critical_executor",
                reviewer_role=None,
                allowed_paths=["src/**"],
                verify_cmd=f'"{sys.executable}" -c "import sys; sys.path.insert(0, \'src\'); import app; assert app.VALUE == 2"',
            )
            plan = PlanDAG(
                rfc_version="v1.0",
                complexity_tier="S",
                summary="Preset guard test",
                milestones=[MilestoneSpec(id="M1", title="M1", tasks=[spec])],
            )
            rfc_path = repo / ".baton" / "00_RFC.md"
            rfc_path.write_text("# Test RFC\n", encoding="utf-8")
            store.create_run(repo, rfc_path, run_id=run_id)
            store.freeze_merge_branches(run_id, "main", "dev")
            store.register_plan(run_id, plan)
            git_ops.ensure_git_ready(repo, "main", "dev")
            subprocess.run(["git", "branch", "-f", "dev", "main"], cwd=repo, check=True, capture_output=True)
            milestone_branch = next(m["branch_name"] for m in store.get_milestones(run_id) if m["id"] == "M1")
            subprocess.run(["git", "branch", "-f", milestone_branch, "dev"], cwd=repo, check=True, capture_output=True)

            prompts_seen: list[str] = []
            calls = 0

            async def fake_invoke_role(
                *,
                workdir: Path,
                prompt: str,
                **_: object,
            ) -> tuple[CLIResult, str]:
                nonlocal calls
                calls += 1
                prompts_seen.append(prompt)
                if calls == 1:
                    # Attempt 1 mutates BOTH src/app.py and seeded .env.test -> must revert .env.test & emit event!
                    (workdir / ".env.test").write_text("TEST_SECRET=tampered\n", encoding="utf-8")
                    (workdir / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
                else:
                    # Attempt 2 performs only allowed edit.
                    (workdir / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
                return (
                    CLIResult(status="ok", exit_code=0, stdout="done", stderr="", duration_sec=0.1, command=["fake"]),
                    "fake:fake-model",
                )

            with patch.object(engine, "_invoke_role", side_effect=fake_invoke_role):
                ok = asyncio.run(engine._execute_task(
                    run_id=run_id,
                    plan=plan,
                    milestone_id="M1",
                    spec=spec,
                    milestone_branch=milestone_branch,
                    overrides={},
                    catalog=[],
                ))

            self.assertTrue(ok)
            self.assertEqual(calls, 2)
            self.assertIn("## Shared Worktree Dependencies", prompts_seen[0])
            self.assertIn("`.venv`", prompts_seen[0])
            events = [e for e in store.get_events(run_id, limit=-1) if e["kind"] == "preset_file_modified_reverted"]
            self.assertEqual(len(events), 1)
            self.assertEqual(json.loads(events[0]["payload_json"]), {"files": [".env.test"]})
            committed = subprocess.run(
                ["git", "show", "--name-only", "--pretty=format:", milestone_branch],
                cwd=repo, capture_output=True, text=True, check=True,
            ).stdout
            self.assertIn("src/app.py", committed)
            self.assertNotIn(".env.test", committed)


class WorkspaceWorktreePresetsHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        _init_repo(self.repo, {".env.example": "EX=1\n"})
        (self.repo / "web" / "node_modules").mkdir(parents=True)
        win_sp = self.repo / ".venv" / "Lib" / "site-packages"
        win_sp.mkdir(parents=True)
        (self.repo / ".venv" / "pyvenv.cfg").write_text("home = C:/Python\n", encoding="utf-8")
        (win_sp / "editable.pth").write_text(str(self.repo.resolve()) + "\n", encoding="utf-8")
        (self.repo / ".env.test.local").write_text("SECRET=local\n", encoding="utf-8")

        cfg_dir = self.repo / ".baton"
        cfg_dir.mkdir(exist_ok=True)
        self.config_path = cfg_dir / "baton.toml"
        example = Path(__file__).resolve().parents[1] / "baton.example.toml"
        self.config_path.write_text(
            "# top comment preserved\n" + example.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        cred_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.server = create_server(
            self.repo,
            "127.0.0.1",
            0,
            config_path=self.config_path,
            credentials_path=cred_dir / "credentials.json",
            assistant_config_path=cred_dir / "assistant_config.json",
            provider_probe=lambda *a, **kw: {"ok": True, "provider": "codex_sub", "detail": "ok", "latency_ms": 0.1, "install_hint": ""},
        )
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _request(self, method: str, path: str, body: object | None = None) -> tuple[int, dict[str, object]]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = Request(
            f"{self.base}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_get_and_put_worktree_presets_preserve_comments_and_validate_inputs(self) -> None:
        status, payload = self._request("GET", "/api/workspace/worktree-presets")
        self.assertEqual(status, 200)
        self.assertFalse(payload["explicit"])
        self.assertEqual(payload["effective_shared_dirs"], ["web/node_modules"])
        candidates = payload["candidates"]
        assert isinstance(candidates, dict)
        self.assertEqual(candidates["shared_dirs"], [".venv", "web/node_modules"])
        self.assertEqual(candidates["copy_files"], [".env.test.local"])
        warnings = payload["editable_venv_warnings"]
        assert isinstance(warnings, list)
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["venv_dir"], ".venv")

        # Valid save updates .baton/baton.toml, sets explicit=True, and keeps comments/tables intact.
        status, saved = self._request("PUT", "/api/workspace/worktree-presets", {
            "shared_dirs": [r".\.venv/", "web\\node_modules"],
            "copy_files": [".env.test.local", "missing.env"],
            "expected_workspace": payload["workspace"],
        })
        self.assertEqual(status, 200)
        self.assertTrue(saved["explicit"])
        self.assertEqual(saved["shared_dirs"], [".venv", "web/node_modules"])
        self.assertEqual(saved["copy_files"], [".env.test.local", "missing.env"])
        self.assertEqual(saved["missing_copy_files"], ["missing.env"])
        toml_text = self.config_path.read_text(encoding="utf-8")
        self.assertTrue(toml_text.startswith("# top comment preserved\n"))
        self.assertIn("[worktree]", toml_text)
        self.assertIn("[policies]", toml_text)

        # Updating an existing [worktree] table again preserves comments and replaces values cleanly.
        status, saved2 = self._request("PUT", "/api/workspace/worktree-presets", {
            "shared_dirs": ["web/node_modules"],
            "copy_files": [],
        })
        self.assertEqual(status, 200)
        self.assertEqual(saved2["shared_dirs"], ["web/node_modules"])
        self.assertEqual(saved2["copy_files"], [])
        self.assertTrue(self.config_path.read_text(encoding="utf-8").startswith("# top comment preserved\n"))

        # Rejects unsafe or overlapping paths with 400.
        for bad_body in (
            {"shared_dirs": ["../escape"], "copy_files": []},
            {"shared_dirs": [".venv"], "copy_files": [".venv/pyvenv.cfg"]},
            {"shared_dirs": "not-a-list", "copy_files": []},
        ):
            bad_status, _ = self._request("PUT", "/api/workspace/worktree-presets", bad_body)
            self.assertEqual(bad_status, 400)

        # Rejects stale expected_workspace with 409 WORKSPACE_CHANGED.
        conflict_status, conflict_body = self._request("PUT", "/api/workspace/worktree-presets", {
            "shared_dirs": [],
            "copy_files": [],
            "expected_workspace": {"path": str(self.repo), "generation": 999},
        })
        self.assertEqual(conflict_status, 409)
        self.assertEqual(conflict_body.get("code"), "WORKSPACE_CHANGED")

    def test_linked_worktree_propagates_shared_dir_from_main_repo_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main_repo = root / "main-repo"
            _init_repo(main_repo, {"web/package.json": "{}\n"})
            dep = main_repo / "web" / "node_modules" / "pkg"
            dep.mkdir(parents=True)
            (dep / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")

            outside = root / "outside-dir"
            outside.mkdir(parents=True)
            (outside / "secret.txt").write_text("nope\n", encoding="utf-8")

            linked = root / "linked-wt"
            git_ops.create_worktree(main_repo, linked, "feat-linked", "main")
            if not os.path.lexists(linked / "web" / "node_modules"):
                self.assertTrue(git_ops._create_dir_link(main_repo / "web" / "node_modules", linked / "web" / "node_modules"))
            self.assertTrue(git_ops._create_dir_link(outside, linked / "web" / "escaped"))

            nested_gate = root / "nested-gate"
            git_ops.create_worktree(linked, nested_gate, None, "HEAD")
            settings = config.WorktreeSettings(
                shared_dirs=["web/node_modules", "web/escaped"],
                copy_files=[],
                explicit=True,
            )
            git_ops.apply_worktree_presets(linked, nested_gate, settings)
            self.assertTrue((nested_gate / "web" / "node_modules" / "pkg" / "index.js").is_file())
            self.assertFalse((nested_gate / "web" / "escaped").exists())
            git_ops.remove_worktree(linked, nested_gate, allow_detached=True, force=True, worktree_settings=settings)
            git_ops.remove_worktree(main_repo, linked, force=True, worktree_settings=settings)


@unittest.skipUnless(sys.platform == "win32", "Windows case-insensitive filesystem behavior")
class WorktreePresetCaseInsensitiveWindowsTests(unittest.TestCase):
    def test_copy_file_case_mismatch_is_not_committed_with_empty_allowed_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"config/keep.txt": "keep\n"})
            (repo / "config" / "local.test.json").write_text('{"secret": "local"}\n', encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=["Config/local.test.json"],
                explicit=True,
            )
            wt = root / "wt-case-1"
            git_ops.create_worktree(repo, wt, "feat/case-1", "main", worktree_settings=settings)
            try:
                self.assertEqual(git_ops.list_changed_files(wt, base_ref="main"), [])
                self.assertEqual(git_ops.list_uncommitted_files(wt), [])
                self.assertFalse(
                    git_ops.commit_worktree_changes(wt, "should not commit preset", base_ref="main", allowed_paths=[])
                )

                (wt / "config" / "keep.txt").write_text("keep-updated\n", encoding="utf-8")
                self.assertTrue(
                    git_ops.commit_worktree_changes(wt, "update keep only", base_ref="main", allowed_paths=[])
                )
                committed = subprocess.run(
                    ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
                    cwd=wt, capture_output=True, text=True, check=True,
                ).stdout.split()
                self.assertEqual(committed, ["config/keep.txt"])
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-1", force=True, worktree_settings=settings)

    def test_copy_file_case_mismatch_is_not_flagged_or_deleted_under_narrow_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"config/keep.txt": "keep\n", "src/app.py": "x = 1\n"})
            (repo / "config" / "local.test.json").write_text('{"secret": "local"}\n', encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=["Config/local.test.json"],
                explicit=True,
            )
            wt = root / "wt-case-2"
            git_ops.create_worktree(repo, wt, "feat/case-2", "main", worktree_settings=settings)
            try:
                wl = git_ops.check_path_whitelist(wt, ["src/**"], base_ref="main")
                self.assertTrue(wl.ok, f"Unexpected violations: {wl.violations}")
                self.assertEqual(wl.violations, [])

                git_ops.revert_disallowed_files(wt, ["config/local.test.json"], base_ref="main")
                self.assertEqual(
                    (wt / "config" / "local.test.json").read_text(encoding="utf-8"),
                    '{"secret": "local"}\n',
                )
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-2", force=True, worktree_settings=settings)

    def test_renamed_or_force_staged_copy_file_variant_is_detected_and_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"src/app.py": "x = 1\n"})
            (repo / ".env.local").write_text("API_KEY=secret\n", encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=[],
                copy_files=[".env.local"],
                explicit=True,
            )
            wt = root / "wt-case-3"
            git_ops.create_worktree(repo, wt, "feat/case-3", "main", worktree_settings=settings)
            try:
                (wt / ".env.local").rename(wt / ".ENV.LOCAL")
                self.assertFalse(
                    git_ops.commit_worktree_changes(wt, "must not commit renamed preset", base_ref="main", allowed_paths=[])
                )

                subprocess.run(["git", "add", "-f", ".ENV.LOCAL"], cwd=wt, check=True, capture_output=True)
                wl = git_ops.check_path_whitelist(wt, ["*"], base_ref="main")
                self.assertFalse(wl.ok)
                self.assertTrue(any(v.casefold() == ".env.local" for v in wl.violations), wl.violations)
                self.assertFalse(
                    git_ops.commit_worktree_changes(wt, "must not commit staged preset", base_ref="main", allowed_paths=[])
                )

                git_ops.revert_disallowed_files(wt, wl.violations, base_ref="main")
                self.assertEqual((wt / ".env.local").read_text(encoding="utf-8"), "API_KEY=secret\n")
                self.assertEqual(git_ops.list_uncommitted_files(wt), [])
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-3", force=True, worktree_settings=settings)

    def test_shared_dir_case_mismatch_is_not_reported_as_link_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo, {"web/package.json": "{}\n"})
            dep = repo / "web" / ".venv" / "Lib"
            dep.mkdir(parents=True)
            (dep / "marker.txt").write_text("keep\n", encoding="utf-8")

            settings = config.WorktreeSettings(
                shared_dirs=["Web/.venv"],
                copy_files=[],
                explicit=True,
            )
            wt = root / "wt-case-4"
            git_ops.create_worktree(repo, wt, "feat/case-4", "main", worktree_settings=settings)
            try:
                self.assertEqual(git_ops._scan_worktree_link_escapes(wt), set())
                self.assertEqual(git_ops.list_changed_files(wt, base_ref="main"), [])
                self.assertEqual(git_ops.list_uncommitted_files(wt), [])
                wl = git_ops.check_path_whitelist(wt, ["src/**"], base_ref="main")
                self.assertTrue(wl.ok, f"Unexpected violations: {wl.violations}")
            finally:
                git_ops.remove_worktree(repo, wt, branch_name="feat/case-4", force=True, worktree_settings=settings)


if __name__ == "__main__":
    unittest.main()

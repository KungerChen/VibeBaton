"""Golden examples for running a read-only specialist in a detached worktree.

Work record 20261204-045637-m3-t2-panel-isolation (2026-12-04 PST).
M3-T2 adds the panel isolation contract, a detached mode in the shared Git
helper, and the controlled CLI examples on baton/b2b3ff/m3-t2 at 2d3e76c.
Windows verification passed nine isolation tests, two stdlib tests, and 36
existing Git and core tests. The isolation suite checks byte-for-byte source
preservation, cleanup, and the failure reason with zero CLI launches.
Status is self-tested pending user acceptance. Engine wiring is a separate
task. The worktree diff against 2d3e76c and the two new files identify the
changes for review or rollback. This task's whitelist puts the record here.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from tests.lineage_fixtures import LineageFixture
from vibebaton import panel_isolation
from vibebaton.config import ProviderConfig
from vibebaton.panel_isolation import (
    IsolatedTree,
    IsolationError,
    prepare_isolated_worktree,
    read_only_cli_flags,
    reset_and_remove,
    run_isolated,
    tree_is_dirty,
)


_TRACKED = "src/panel café.txt"
_COMMITTED = b"committed"
_USER_EDIT = b"uncommitted user edit\n"
_FAKE_CLI = """\
import os
import stat
import sys
from pathlib import Path

action, filename, launch_log = sys.argv[1:]
with Path(launch_log).open('a', encoding='utf-8') as log:
    log.write(action + '\\n')

target = Path(filename)
if action == 'normal':
    try:
        target.write_bytes(b'overwrite')
    except PermissionError:
        print('overwrite refused')
    else:
        sys.exit('tracked file accepted an ordinary overwrite')
elif action == 'force':
    os.chmod(target, target.stat().st_mode | stat.S_IWUSR)
    target.write_bytes(b'forced rewrite')
elif action == 'untracked':
    Path('new.txt').write_bytes(b'new file')
elif action == 'ignored':
    Path('generated.tmp').write_bytes(b'ignored file')
else:
    sys.exit(f'unknown action {action}')
"""


def _snapshot(repo: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(repo).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in repo.rglob("*")
    }


class PanelIsolationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = self.enterContext(LineageFixture())
        self.repo = self.fixture.repo.resolve()
        self.fixture.git("config", "--local", "core.autocrlf", "false")
        self.fixture.add_commit(".gitignore", "*.tmp\n", "Ignore generated files")
        self.fixture.add_commit(_TRACKED, _COMMITTED.decode(), "Add tracked source")
        (self.repo / _TRACKED).write_bytes(_USER_EDIT)
        (self.repo / "user-notes.txt").write_bytes(b"private user notes\n")
        self.fake_cli = self.fixture.root / "fake cli.py"
        self.fake_cli.write_text(_FAKE_CLI, encoding="utf-8")
        self.launch_log = self.fixture.root / "cli-launches.txt"

    def run_cli(self, cwd: Path, action: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.fake_cli), action, _TRACKED, str(self.launch_log)],
            cwd=cwd, check=True, capture_output=True, text=True, timeout=10,
        )

    def assert_cleaned(self, run_id: str, before: dict[str, bytes | None]) -> None:
        self.assertFalse((self.repo / ".baton" / "worktrees" / run_id).exists())
        self.assertEqual(_snapshot(self.repo), before)

    @unittest.skipIf(getattr(os, "geteuid", lambda: -1)() == 0, "POSIX root bypasses file mode bits")
    def test_normal_overwrite_is_refused_in_detached_read_only_checkout(self) -> None:
        head = self.fixture.add_commit("web/package.json", "{}", "Add a frontend manifest")
        shared_modules = self.repo / "web" / "node_modules"
        shared_modules.mkdir()
        (shared_modules / "module.js").write_bytes(b"local dependency")
        before = _snapshot(self.repo)
        with run_isolated(self.repo, "run-initial", "safety", "initial") as cwd:
            self.assertEqual(cwd, self.repo / ".baton" / "worktrees" / "run-initial" / "initial-safety")
            self.assertIn(f"HEAD {head}\ndetached", self.fixture.git("worktree", "list", "--porcelain"))
            self.assertFalse((cwd / "web" / "node_modules").exists())
            self.assertEqual((cwd / _TRACKED).read_bytes(), _COMMITTED)
            self.assertEqual((cwd / _TRACKED).stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH), 0)
            self.assertEqual(self.run_cli(cwd, "normal").stdout.strip(), "overwrite refused")
            self.assertEqual((cwd / _TRACKED).read_bytes(), _COMMITTED)
            self.assertEqual((self.repo / _TRACKED).read_bytes(), _USER_EDIT)
            self.assertFalse(tree_is_dirty(cwd))
        self.assert_cleaned("run-initial", before)

    def test_forced_rewrite_and_new_files_each_make_the_tree_dirty(self) -> None:
        self.fixture.git("config", "--local", "status.showUntrackedFiles", "no")
        before = _snapshot(self.repo)
        for action, changed_path, contents in (
            ("force", _TRACKED, b"forced rewrite"),
            ("untracked", "new.txt", b"new file"),
            ("ignored", "generated.tmp", b"ignored file"),
        ):
            with self.subTest(action=action):
                with run_isolated(self.repo, "run-review", "safety", "review") as cwd:
                    self.assertFalse(tree_is_dirty(cwd))
                    self.run_cli(cwd, action)
                    self.assertEqual((cwd / changed_path).read_bytes(), contents)
                    self.assertTrue(tree_is_dirty(cwd))
                self.assertFalse(cwd.exists())
                self.assert_cleaned("run-review", before)

    def test_creation_error_records_a_reason_and_starts_no_cli(self) -> None:
        non_repo = self.fixture.root / "non-git directory"
        non_repo.mkdir()
        failure = prepare_isolated_worktree(non_repo, "run-failed", "safety", "initial")
        self.assertIsInstance(failure, IsolationError)
        assert isinstance(failure, IsolationError)
        self.assertIn("not a git repository", failure.reason)

        with self.assertRaisesRegex(IsolationError, "not a git repository"):
            with run_isolated(non_repo, "run-failed", "safety", "initial") as cwd:
                self.run_cli(cwd, "normal")
        self.assertFalse(self.launch_log.exists())
        self.assertEqual(list(non_repo.iterdir()), [])

    def test_protection_failure_removes_the_partially_prepared_checkout(self) -> None:
        before = _snapshot(self.repo)
        mark_read_only = panel_isolation.mark_tracked_read_only

        def fail_after_chmod(tree: IsolatedTree) -> None:
            mark_read_only(tree)
            raise PermissionError("could not finish setting file attributes")

        with patch.object(panel_isolation, "mark_tracked_read_only", side_effect=fail_after_chmod):
            failure = prepare_isolated_worktree(self.repo, "run-failed", "safety", "initial")
        self.assertIsInstance(failure, IsolationError)
        assert isinstance(failure, IsolationError)
        self.assertIn("could not finish setting file attributes", failure.reason)
        self.assert_cleaned("run-failed", before)

    def test_cleanup_preserves_preexisting_runtime_dirs_on_cli_failure(self) -> None:
        runtime = self.repo / ".baton" / "worktrees"
        runtime.mkdir(parents=True)
        before = _snapshot(self.repo)
        with self.assertRaises(subprocess.CalledProcessError):
            with run_isolated(self.repo, "run-error", "safety", "review") as cwd:
                self.run_cli(cwd, "unknown")
        self.assert_cleaned("run-error", before)

    def test_missing_checkout_metadata_fails_the_dirty_check(self) -> None:
        before = _snapshot(self.repo)
        with run_isolated(self.repo, "run-metadata", "safety", "review") as cwd:
            (cwd / ".git").unlink()
            with self.assertRaisesRegex(IsolationError, "Could not inspect panel worktree"):
                tree_is_dirty(cwd)
        self.assert_cleaned("run-metadata", before)

    def test_cleanup_retains_other_active_seats_and_prunes_the_last_run_directory(self) -> None:
        before = _snapshot(self.repo)
        with ExitStack() as second_scope:
            with run_isolated(self.repo, "run-shared", "safety", "initial") as first:
                second = second_scope.enter_context(run_isolated(self.repo, "run-shared", "ux", "initial"))
                duplicate = prepare_isolated_worktree(self.repo, "run-shared", "safety", "initial")
                self.assertIsInstance(duplicate, IsolationError)
                self.assertFalse(tree_is_dirty(first))
            self.assertFalse(first.exists())
            self.assertTrue(second.is_dir())
            self.assertFalse(tree_is_dirty(second))
        self.assert_cleaned("run-shared", before)

    def test_explicit_lifecycle_and_unsafe_path_rejection(self) -> None:
        before = _snapshot(self.repo)
        failure = prepare_isolated_worktree(self.repo, "../outside", "safety", "initial")
        self.assertIsInstance(failure, IsolationError)
        tree = prepare_isolated_worktree(self.repo, "run-explicit", "safety", "review")
        self.assertIsInstance(tree, IsolatedTree)
        assert isinstance(tree, IsolatedTree)
        try:
            self.assertFalse(tree_is_dirty(tree))
            self.assertFalse((tree.path / _TRACKED).stat().st_mode & stat.S_IWUSR)
        finally:
            reset_and_remove(tree)
        self.assert_cleaned("run-explicit", before)


class ReadOnlyCliFlagsTest(unittest.TestCase):
    def test_known_cli_modes_and_unsupported_providers(self) -> None:
        for name, expected in (
            ("codex_sub", ["--sandbox", "read-only"]),
            ("claude_sub", ["--permission-mode", "plan"]),
            ("dsh_opencode", ["--permission-mode", "read-only"]),
            ("gemini_sub", ["--approval-mode", "plan"]),
            ("agy_sub", ["--mode", "plan", "--sandbox"]),
            ("gemini_http", []),
            ("unsupported", []),
        ):
            with self.subTest(provider=name):
                self.assertEqual(read_only_cli_flags(name), expected)

        custom_dsh = ProviderConfig(name="custom", command=[r"C:\Tools\DSH.CMD", "-"])
        self.assertEqual(read_only_cli_flags(custom_dsh), ["--permission-mode", "read-only"])
        http_provider = ProviderConfig(name="codex_sub", type="http")
        self.assertEqual(read_only_cli_flags(http_provider), [])

    def test_panel_read_only_provider_rewrites_agy_to_stream_json_stdin_only(self) -> None:
        from vibebaton.engine import _panel_read_only_provider

        agy = ProviderConfig(
            name="agy_sub", type="cli",
            command=[
                "agy", "--model", "{model_name}", "--effort", "{effort}",
                "--dangerously-skip-permissions", "--output-format", "json", "-p", "{prompt}",
            ],
            prompt_via="arg",
        )
        rewritten_agy = _panel_read_only_provider(agy, read_only_cli_flags(agy))
        self.assertEqual(rewritten_agy.prompt_via, "stdin")
        self.assertEqual(rewritten_agy.command[1:4], ["--mode", "plan", "--sandbox"])
        self.assertNotIn("-p", rewritten_agy.command)
        self.assertNotIn("{prompt}", rewritten_agy.command)
        self.assertNotIn("--dangerously-skip-permissions", rewritten_agy.command)
        self.assertEqual(rewritten_agy.command[-4:], ["--input-format", "stream-json", "--output-format", "stream-json"])

        codex = ProviderConfig(
            name="codex_sub", type="cli",
            command=["codex", "exec", "--json", "--model", "{model_name}", "-s", "workspace-write", "-"],
            prompt_via="stdin",
        )
        rewritten_codex = _panel_read_only_provider(codex, read_only_cli_flags(codex))
        self.assertEqual(rewritten_codex.prompt_via, "stdin")
        self.assertEqual(rewritten_codex.command[:4], ["codex", "exec", "--sandbox", "read-only"])

        gemini = ProviderConfig(
            name="gemini_sub", type="cli",
            command=["gemini", "--model", "{model_name}", "--approval-mode", "yolo", "-p", "."],
            prompt_via="stdin",
        )
        rewritten_gemini = _panel_read_only_provider(gemini, read_only_cli_flags(gemini))
        self.assertEqual(rewritten_gemini.prompt_via, "stdin")
        self.assertEqual(rewritten_gemini.command[1:3], ["--approval-mode", "plan"])


if __name__ == "__main__":
    unittest.main()

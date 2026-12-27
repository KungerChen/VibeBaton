"""Small, offline Git and SQLite fixtures for lineage tests."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import TracebackType

# An editable install can point at the main checkout rather than this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vibebaton.db import StateStore

_TEMPLATE_LOCK = threading.Lock()
_TEMPLATE_DIR: tempfile.TemporaryDirectory[str] | None = None
_TEMPLATE_REPO: Path | None = None
_TEMPLATE_SHA: str = ""


def _get_template_repo(git_env: dict[str, str]) -> tuple[Path, str]:
    global _TEMPLATE_DIR, _TEMPLATE_REPO, _TEMPLATE_SHA
    with _TEMPLATE_LOCK:
        if _TEMPLATE_REPO is not None and _TEMPLATE_REPO.exists():
            return _TEMPLATE_REPO, _TEMPLATE_SHA
        tmp = tempfile.TemporaryDirectory(prefix="baton-lineage-tpl-")
        atexit.register(tmp.cleanup)
        repo = Path(tmp.name) / "repo"
        repo.mkdir()

        def run_git(*args: str) -> str:
            return subprocess.run(
                ["git", *args], cwd=repo, env=git_env,
                check=True, capture_output=True, text=True, encoding="utf-8",
            ).stdout.strip()

        run_git("init", "-b", "main")
        run_git("config", "--local", "user.name", "VibeBaton Lineage Test")
        run_git("config", "--local", "user.email", "lineage-test@vibebaton.local")
        run_git("config", "--local", "commit.gpgsign", "false")
        (repo / "README.md").write_text("Initial state\n", encoding="utf-8")
        run_git("add", "--", "README.md")
        run_git("commit", "-m", "Initial commit")
        sha = run_git("rev-parse", "HEAD")
        _TEMPLATE_DIR = tmp
        _TEMPLATE_REPO = repo
        _TEMPLATE_SHA = sha
        return repo, sha


class LineageFixture:
    """Own a temporary repo on ``main`` and an independent Baton database.

    ``initial_sha`` is the first commit. Use ``add_commit`` for later revisions,
    and call ``cleanup`` (or use this fixture as a context manager) after a test.
    Git configuration and committer identity are local to the fixture.
    """

    def __init__(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory(prefix="baton-lineage-")
        self.root = Path(self._tempdir.name)
        self.repo = self.root / "repo"
        self._git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self._git_env.update({
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        })
        try:
            template_repo, self.initial_sha = _get_template_repo(self._git_env)
            shutil.copytree(template_repo, self.repo)
        except BaseException:
            self.cleanup()
            raise

    def git(self, *args: str) -> str:
        """Run Git inside the fixture repo and return stripped stdout."""
        result = subprocess.run(
            ["git", *args], cwd=self.repo, env=self._git_env,
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
        return result.stdout.strip()

    def add_commit(self, filename: str, contents: str, message: str) -> str:
        """Write one repo-relative file, commit it, and return the full SHA."""
        path = self.repo / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        self.git("add", "--", filename)
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD")

    def open_db(self, name: str = "state.sqlite") -> StateStore:
        """Open a Baton state database under the temporary fixture root."""
        return StateStore(self.root / name)

    def cleanup(self) -> None:
        self._tempdir.cleanup()

    def __enter__(self) -> LineageFixture:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.cleanup()

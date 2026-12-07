"""Disposable workspaces and local settings for assistant persistence tests."""

from __future__ import annotations

from pathlib import Path

from tests.assistant_fixtures import _fixture_git
from vibebaton.assistant_memory import MemoryStore


def make_tracked_baton_git_repo(tmp: Path) -> Path:
    """Use tmp as a Git root with a tracked .baton file and no ignore rule for .baton."""
    repo = tmp.resolve()
    baton = repo / ".baton"
    baton.mkdir(parents=True)
    (baton / "baton.toml").write_bytes(b"# Assistant persistence fixture\n")
    _fixture_git(repo, "init", "-q", "-b", "main")
    _fixture_git(repo, "add", ".baton/baton.toml")
    _fixture_git(repo, "commit", "-qm", "Track the project configuration")
    return repo


def make_workspace_with_memory(tmp: Path, marker: str) -> Path:
    """Seed one memory item in tmp. Use different roots for different workspaces."""
    repo = make_tracked_baton_git_repo(tmp)
    MemoryStore(repo).add_item(marker)
    return repo


def make_local_assistant_dir(tmp: Path) -> Path:
    """Put local assistant files beside the disposable workspace directories."""
    directory = tmp.resolve() / "local"
    directory.mkdir(parents=True, exist_ok=True)
    return directory

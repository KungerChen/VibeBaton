"""Shared test isolation helpers for repositories without a Git commit identity.

Golden Example for Phase 19 identity and runtime-exclusion tests:

- ``no_identity_env()`` patches ``os.environ`` at the process level (because
  ``vibebaton.git_ops.probe_git`` and ``_run_git`` read ``os.environ``), setting
  ``GIT_CONFIG_GLOBAL=os.devnull`` and ``GIT_CONFIG_NOSYSTEM=1`` while removing
  ``GIT_AUTHOR_*``, ``GIT_COMMITTER_*``, and ``EMAIL``.
- ``init_repo_without_identity(repo)`` creates a Git repository with
  ``user.useConfigOnly=true`` and one seed commit made via ``-c user.name`` /
  ``-c user.email`` so ``HEAD`` exists without persisting local identity keys.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

# An editable install can point at the main checkout rather than this worktree.
_SRC_ROOT = str(Path(__file__).resolve().parents[1] / "src")
if _SRC_ROOT not in sys.path:
    sys.path.insert(0, _SRC_ROOT)

_STRIPPED_IDENTITY_PREFIXES = ("GIT_AUTHOR_", "GIT_COMMITTER_")


def _scrubbed_git_env(extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
    cleaned = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(_STRIPPED_IDENTITY_PREFIXES) and key.upper() != "EMAIL"
    }
    cleaned["GIT_CONFIG_GLOBAL"] = os.devnull
    cleaned["GIT_CONFIG_NOSYSTEM"] = "1"
    if extra_env:
        cleaned.update(extra_env)
    return cleaned


@contextmanager
def no_identity_env(extra_env: Mapping[str, str] | None = None) -> Iterator[dict[str, str]]:
    """Patch ``os.environ`` so Git cannot discover any global, system, or env identity."""
    with mock.patch.dict(os.environ, _scrubbed_git_env(extra_env), clear=True):
        yield os.environ


def run_git(
    repo: Path,
    *args: str,
    check: bool = True,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``git -C <repo> ...`` without inheriting terminal prompts."""
    win_no_window = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        shell=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(env) if env is not None else None,
        check=check,
        **win_no_window,
    )


def init_repo_without_identity(
    repo: Path,
    *,
    branch: str = "main",
    commit_message: str = "init",
    files: Mapping[str, str] | None = None,
) -> Path:
    """Create a Git repo with ``user.useConfigOnly=true`` and one commit, leaving identity unset."""
    repo.mkdir(parents=True, exist_ok=True)
    isolated = _scrubbed_git_env()
    run_git(repo, "init", "-q", "-b", branch, env=isolated)
    run_git(repo, "config", "--local", "user.useConfigOnly", "true", env=isolated)

    initial_files = files if files is not None else {"README.md": "# Test repository\n"}
    for rel_path, content in initial_files.items():
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")

    run_git(repo, "add", "-A", env=isolated)
    run_git(
        repo,
        "-c",
        "user.name=Seed Author",
        "-c",
        "user.email=seed@example.invalid",
        "commit",
        "-q",
        "-m",
        commit_message,
        env=isolated,
    )
    return repo

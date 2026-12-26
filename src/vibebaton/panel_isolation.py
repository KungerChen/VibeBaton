"""Disposable read-only Git worktrees for individual panel calls.

Use ``run_isolated`` to start a CLI in the yielded directory. Check
``tree_is_dirty`` there after the process exits and before using its report.
The context raises ``IsolationError`` before yielding if setup fails.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath
from threading import Lock

from .config import ProviderConfig
from .git_ops import GitError, _git_paths, _is_link_or_reparse, _run_git, create_worktree, remove_worktree
from .schemas import is_worktree_id


@dataclass(frozen=True)
class IsolatedTree:
    """A disposable checkout owned by the caller of prepare_isolated_worktree."""

    repo_path: Path
    path: Path
    _git_link: bytes = field(default=b"", repr=False, compare=False)


class IsolationError(RuntimeError):
    """A failure reason suitable for a panel member's failure record."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


_WRITE_BITS = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
_DIRECTORY_LOCK = Lock()
_CREATED_RUNTIME_DIRS: set[Path] = set()

_READ_ONLY_CLI_FLAGS = {
    "codex": ("--sandbox", "read-only"),
    "claude": ("--permission-mode", "plan"),
    "dsh": ("--permission-mode", "read-only"),
    "gemini": ("--approval-mode", "plan"),
    "agy": ("--mode", "plan", "--sandbox"),
}
_CLI_PROVIDER_NAMES = {
    "codex_sub": "codex",
    "claude_sub": "claude",
    "opencode_cli": "opencode",
    "dsh_opencode": "dsh",
    "gemini_sub": "gemini",
    "agy_sub": "agy",
}
_PANEL_CLI_MODES = {
    "--sandbox": ({"--sandbox", "-s"}, {"--full-auto", "--dangerously-bypass-approvals-and-sandbox"}),
    "--permission-mode": ({"--permission-mode"}, {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions"}),
    "--approval-mode": ({"--approval-mode"}, {"--yolo", "-y"}),
    "--mode": ({"--mode"}, {"--sandbox", "--no-sandbox", "--dangerously-skip-permissions"}),
}


def panel_read_only_command(command: list[str], flags: list[str]) -> list[str]:
    value_options, switches = _PANEL_CLI_MODES[flags[0]]
    filtered = command[:1]
    args = iter(command[1:])
    for arg in args:
        if arg == "--":
            filtered.extend((arg, *args))
            break
        name, equals, _ = arg.partition("=")
        if name in value_options:
            if not equals:
                next(args, None)
        elif name not in switches:
            filtered.append(arg)
    position = 2 if filtered[1:2] == ["exec"] else 1
    return [*filtered[:position], *flags, *filtered[position:]]


def panel_read_only_provider(provider: ProviderConfig, flags: list[str]) -> ProviderConfig:
    """Return a read-only copy of ``provider``; ``agy`` switches to ``stream-json`` over stdin."""
    if not flags:
        return provider
    rewritten = panel_read_only_command(provider.command, flags)
    stem = PureWindowsPath(rewritten[0]).stem.lower() if rewritten else ""
    if stem != "agy" and flags[:2] != ["--mode", "plan"]:
        return replace(provider, command=rewritten)

    cleaned = rewritten[:1]
    tail: list[str] = []
    args = iter(rewritten[1:])
    for arg in args:
        if arg == "--":
            tail = [arg, *args]
            break
        name, equals, _ = arg.partition("=")
        if name in ("-p", "--print", "--prompt", "--input-format", "--output-format"):
            if not equals:
                next(args, None)
        else:
            cleaned.append(arg)
    cleaned.extend(("--input-format", "stream-json", "--output-format", "stream-json", *tail))
    return replace(provider, command=cleaned, prompt_via="stdin")


def _check_location(tree: IsolatedTree) -> None:
    if (tree.path.parent.parent != tree.repo_path / ".baton" / "worktrees"
            or tree.path.resolve() != tree.path
            or any(_is_link_or_reparse(path) for path in (tree.path, *tree.path.parents[:3]))):
        raise IsolationError(f"Invalid or redirected panel worktree path '{tree.path}'")


def _remove_empty_directory(path: Path) -> bool:
    if _is_link_or_reparse(path):
        return False
    try:
        path.rmdir()
    except FileNotFoundError:
        pass
    except OSError as exc:
        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
            return False
        raise
    return True


def _prune_runtime_directories(path: Path, *, remove_run_dir: bool) -> None:
    # Hold the directory lock while removing parents shared by parallel seats.
    for directory in path.parents[:3]:
        if directory not in _CREATED_RUNTIME_DIRS and not (remove_run_dir and directory == path.parent):
            break
        if not _remove_empty_directory(directory):
            break
        _CREATED_RUNTIME_DIRS.discard(directory)


def _reserve_worktree_path(tree: IsolatedTree) -> None:
    with _DIRECTORY_LOCK:
        _check_location(tree)
        try:
            for directory in reversed(tree.path.parents[:3]):
                try:
                    directory.mkdir()
                except FileExistsError:
                    if not directory.is_dir():
                        raise
                else:
                    _CREATED_RUNTIME_DIRS.add(directory)
            # Reserve the leaf before Git can write to it. Duplicate seats fail here.
            tree.path.mkdir()
        except OSError:
            _prune_runtime_directories(tree.path, remove_run_dir=False)
            raise


def prepare_isolated_worktree(
    repo_path: Path | str, run_id: str, member_id: str, round_name: str, *, start_point: str = "HEAD",
) -> IsolatedTree | IsolationError:
    """Return a detached, read-only checkout at ``start_point`` or a failure reason."""
    for label, value in (("run ID", run_id), ("member ID", member_id), ("round name", round_name)):
        if not is_worktree_id(value):
            return IsolationError(f"Invalid panel {label} {value!r}")

    tree = None
    try:
        repo = Path(repo_path).resolve()
        top_level = _run_git(repo, ["rev-parse", "--show-toplevel"]).stdout.rstrip("\n")
        if Path(top_level).resolve() != repo:
            raise IsolationError(f"'{repo}' is not the root of a Git worktree")

        candidate = IsolatedTree(repo, repo / ".baton" / "worktrees" / run_id / f"{round_name}-{member_id}")
        _reserve_worktree_path(candidate)
        tree = candidate
        create_worktree(repo, tree.path, branch_name=None, start_point=start_point)
        tree = replace(tree, _git_link=(tree.path / ".git").read_bytes())
        mark_tracked_read_only(tree)
    except (IsolationError, GitError, OSError, ValueError) as exc:
        reason = f"Could not prepare panel worktree: {exc}"
        if tree is not None:
            try:
                # Git may fail before registering the reserved directory.
                _remove_empty_directory(tree.path)
                reset_and_remove(tree)
            except (IsolationError, OSError) as cleanup_error:
                reason += f". Cleanup failed: {cleanup_error}"
        return IsolationError(reason)
    return tree


def _regular_file_mode(path: Path) -> int | None:
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return stat.S_IMODE(info.st_mode)
    return None


def mark_tracked_read_only(tree: IsolatedTree) -> None:
    """Clear write bits on the regular files tracked in the checkout."""
    _check_location(tree)
    for relative_path in _git_paths(tree.path, ["ls-files", "-z"]):
        path = tree.path / relative_path
        mode = _regular_file_mode(path)
        if mode is not None and mode & _WRITE_BITS and path.resolve().is_relative_to(tree.path):
            os.chmod(path, mode & ~_WRITE_BITS)


def read_only_cli_flags(provider: str | ProviderConfig) -> list[str]:
    """Return flags that replace the provider's execution-role permission settings."""
    if isinstance(provider, str):
        executable = provider
    elif provider.type == "cli" and provider.command:
        executable = provider.command[0]
    else:
        return []
    name = PureWindowsPath(executable).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        name = name.removesuffix(suffix)
    return list(_READ_ONLY_CLI_FLAGS.get(_CLI_PROVIDER_NAMES.get(name, name), ()))


def tree_is_dirty(tree: IsolatedTree | Path) -> bool:
    """Check for tracked changes or new files after the CLI exits."""
    path = tree.path if isinstance(tree, IsolatedTree) else tree
    try:
        # Pin Git discovery to the checkout even if the CLI removes its .git file.
        status = _run_git(path, [
            "--no-optional-locks", "--git-dir=.git", "--work-tree=.", "status", "--porcelain",
            "--untracked-files=all", "--ignored=matching", "--ignore-submodules=none",
        ])
    except (GitError, OSError) as exc:
        raise IsolationError(f"Could not inspect panel worktree '{path}': {exc}") from exc
    return bool(status.stdout)


def _restore_write_bits(root: Path) -> None:
    for current, folders, files in os.walk(root):
        directory = Path(current)
        folders[:] = [name for name in folders if not _is_link_or_reparse(directory / name)]
        for name in files:
            path = directory / name
            mode = _regular_file_mode(path)
            if mode is not None and not mode & stat.S_IWUSR:
                os.chmod(path, mode | stat.S_IWUSR)


def reset_and_remove(tree: IsolatedTree) -> None:
    """Restore writability, discard the checkout and prune its registration."""
    try:
        _check_location(tree)
        try:
            _restore_write_bits(tree.path)
        finally:
            try:
                git_link = tree.path / ".git"
                if tree._git_link and tree.path.is_dir() and not os.path.lexists(git_link):
                    # Git needs the link to validate a registered checkout before removing it.
                    with git_link.open("xb") as stream:
                        stream.write(tree._git_link)
                remove_worktree(tree.repo_path, tree.path)
            finally:
                _run_git(tree.repo_path, ["worktree", "prune"])
                with _DIRECTORY_LOCK:
                    _prune_runtime_directories(tree.path, remove_run_dir=True)
    except (GitError, OSError) as exc:
        raise IsolationError(f"Could not clean up panel worktree '{tree.path}': {exc}") from exc


@contextmanager
def run_isolated(
    repo_path: Path | str, run_id: str, member_id: str, round_name: str, *, start_point: str = "HEAD",
) -> Iterator[Path]:
    """Yield the protected checkout path and clean it up on context exit."""
    tree = prepare_isolated_worktree(repo_path, run_id, member_id, round_name, start_point=start_point)
    if isinstance(tree, IsolationError):
        raise tree
    try:
        yield tree.path
    finally:
        reset_and_remove(tree)

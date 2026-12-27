"""Git worktree concurrency isolation, path whitelist guard, and safe squash merges."""

from __future__ import annotations

import fnmatch
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypedDict

if TYPE_CHECKING:
    from .config import BatonConfig, WorktreeSettings
    from .review_repair import (Candidate, DeltaManifest, FileDelta, MergeIntent, MergePath,
                                RepairBaseline, RepairReceipt, RepairScope)


_LOGGER = logging.getLogger(__name__)
GIT_TIMEOUT_SEC = 30.0
_GIT_CMD_TIMEOUT_SEC = 300.0
_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_VERIFIED_ANCESTRY_MAX = 8192
_VERIFIED_ANCESTRY_LOCK = threading.Lock()
_VERIFIED_ANCESTRY: OrderedDict[tuple[str, str, str, str], None] = OrderedDict()
_VERIFIED_COMMITS_MAX = 8192
_VERIFIED_COMMITS_LOCK = threading.Lock()
_VERIFIED_COMMITS: OrderedDict[tuple[str, str], None] = OrderedDict()
_HEAD_TREE_SYMLINKS_MAX = 4096
_HEAD_TREE_SYMLINKS_LOCK = threading.Lock()
_HEAD_TREE_SYMLINKS: OrderedDict[tuple[str, str], tuple[tuple[str, str], ...]] = OrderedDict()
_FAST_GIT_DISQUALIFYING_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


def _ancestry_cache_key(common_dir: Path, base_sha: str, candidate_sha: str, tree_sha: str) -> tuple[str, str, str, str]:
    return (os.path.normcase(str(common_dir)), base_sha, candidate_sha, tree_sha)


def _is_verified_ancestry(common_dir: Path, base_sha: str, candidate_sha: str, tree_sha: str) -> bool:
    key = _ancestry_cache_key(common_dir, base_sha, candidate_sha, tree_sha)
    with _VERIFIED_ANCESTRY_LOCK:
        if key in _VERIFIED_ANCESTRY:
            _VERIFIED_ANCESTRY.move_to_end(key)
            return True
    return False


def _record_verified_ancestry(common_dir: Path, base_sha: str, candidate_sha: str, tree_sha: str) -> None:
    key = _ancestry_cache_key(common_dir, base_sha, candidate_sha, tree_sha)
    with _VERIFIED_ANCESTRY_LOCK:
        _VERIFIED_ANCESTRY[key] = None
        _VERIFIED_ANCESTRY.move_to_end(key)
        while len(_VERIFIED_ANCESTRY) > _VERIFIED_ANCESTRY_MAX:
            _VERIFIED_ANCESTRY.popitem(last=False)


def _is_verified_commit(common_dir: Path, sha: str) -> bool:
    key = (os.path.normcase(str(common_dir)), sha)
    with _VERIFIED_COMMITS_LOCK:
        if key in _VERIFIED_COMMITS:
            _VERIFIED_COMMITS.move_to_end(key)
            return True
    return False


def _record_verified_commit(common_dir: Path, sha: str) -> None:
    if not _FULL_SHA_RE.fullmatch(sha):
        return
    key = (os.path.normcase(str(common_dir)), sha)
    with _VERIFIED_COMMITS_LOCK:
        _VERIFIED_COMMITS[key] = None
        _VERIFIED_COMMITS.move_to_end(key)
        while len(_VERIFIED_COMMITS) > _VERIFIED_COMMITS_MAX:
            _VERIFIED_COMMITS.popitem(last=False)


def _rmtree_ignore_readonly(func: Callable[[str], Any], path: str, _exc: BaseException) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


class GitError(RuntimeError):
    """Raised when a git command fails."""


class WorktreeDirtyError(GitError):
    """Git refused to remove a linked checkout with local changes."""


class MergeConflictError(GitError):
    """A squash merge could not complete its conflict resolution."""

    def __init__(
        self,
        source_branch: str,
        target_branch: str,
        conflicted_files: list[str],
        *,
        reason: str = "",
    ) -> None:
        self.source_branch = source_branch
        self.target_branch = target_branch
        self.conflicted_files = list(conflicted_files)
        self.reason = reason
        message = f"Merge conflict merging '{source_branch}' into '{target_branch}'"
        if conflicted_files:
            message += f": {', '.join(conflicted_files)}"
        if reason:
            message += f" ({reason})"
        super().__init__(message)


class MergeResult(TypedDict):
    merged: bool
    conflicts: list[str]
    resolved_by_ai: bool


class LineageIntegrationResult(TypedDict):
    """Integrated commit on success, or the conflicted paths on merge conflict."""

    integrated_sha: str | None
    conflicts: list[str]


@dataclass
class WhitelistCheckResult:
    ok: bool
    changed_files: list[str]
    violations: list[str]


_STRIPPED_GIT_ENV_VARS = frozenset({
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_PREFIX",
})


def _sanitized_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() not in _STRIPPED_GIT_ENV_VARS}


def _process_has_console() -> bool:
    import ctypes

    return ctypes.windll.kernel32.GetConsoleCP() != 0


def _no_window_options() -> dict[str, int]:
    """Keep a Git child from opening a console window on Windows.

    A process with no console gets a visible one for every console child, so those calls ask for a hidden
    console, which starts one more process (conhost.exe) per Git call. A process that already has a console,
    shown or hidden, shares it with its children and needs nothing.
    """
    if sys.platform != "win32" or _process_has_console():
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def resolve_git_executable() -> str:
    """Return a CWD-safe Git executable path on Windows, or ``"git"`` on POSIX."""
    if os.name != "nt":
        return "git"
    from .cli_runner import _which_without_curdir

    resolved = _which_without_curdir("git")
    if not resolved:
        raise FileNotFoundError("git executable not found on PATH")
    return resolved


def probe_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    """Run Git with a bounded wait and return None if it cannot complete."""
    try:
        return subprocess.run(
            [resolve_git_executable(), "-C", str(repo), *args], shell=False, stdin=subprocess.DEVNULL, capture_output=True,
            env=_sanitized_git_env(), text=True, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT_SEC,
            check=False, **_no_window_options(),
        )
    except (OSError, subprocess.SubprocessError):
        return None


def is_git_repository(repo: Path) -> bool:
    """Return whether repo is inside a Git worktree, including an unborn one."""
    result = probe_git(repo, "rev-parse", "--is-inside-work-tree")
    return result is not None and result.returncode == 0 and result.stdout.strip() == "true"


def _run_git_bytes(
    repo: Path,
    args: list[str],
    check: bool = True,
    *,
    input_bytes: bytes | None = None,
    index_file: Path | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run git and return raw byte streams without text newline translation."""
    env = _sanitized_git_env()
    if index_file is not None:
        env["GIT_INDEX_FILE"] = str(index_file)
    try:
        proc = subprocess.run(
            [resolve_git_executable(), *args],
            cwd=str(repo),
            env=env,
            capture_output=True,
            # On Windows, inheriting a pipe another thread is reading can block Git even for ls-files.
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            input=input_bytes,
            timeout=_GIT_CMD_TIMEOUT_SEC,
            check=False,
            **_no_window_options(),
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {' '.join(args)} timed out after {_GIT_CMD_TIMEOUT_SEC:g}s") from exc
    if check and proc.returncode != 0:
        detail = (
            proc.stderr.decode("utf-8", errors="replace").strip()
            or proc.stdout.decode("utf-8", errors="replace").strip()
        )
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc


def _run_git(repo: Path, args: list[str], check: bool = True, *, paths: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    input_bytes = None
    if paths is not None:
        args = ["--literal-pathspecs", *args, "--pathspec-from-file=-", "--pathspec-file-nul"]
        input_bytes = ("\0".join(paths) + "\0").encode("utf-8")
    if "-z" in args or paths is not None:
        raw_proc = _run_git_bytes(repo, args, check=check, input_bytes=input_bytes)
        try:
            # Preserve CR and LF inside NUL-delimited Git filenames.
            return subprocess.CompletedProcess(
                raw_proc.args,
                raw_proc.returncode,
                raw_proc.stdout.decode("utf-8"),
                raw_proc.stderr.decode("utf-8", errors="replace"),
            )
        except UnicodeDecodeError as exc:
            raise GitError("Git returned a path that cannot be represented as UTF-8") from exc
    try:
        proc = subprocess.run(
            [resolve_git_executable(), *args],
            cwd=str(repo),
            env=_sanitized_git_env(),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_CMD_TIMEOUT_SEC,
            check=False,
            **_no_window_options(),
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {' '.join(args)} timed out after {_GIT_CMD_TIMEOUT_SEC:g}s") from exc
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def _branch_exists(repo: Path, branch: str) -> bool:
    result = _run_git(repo, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], check=False)
    if result.returncode not in (0, 1):
        raise GitError(f"Could not check branch '{branch}': {result.stderr.strip()}")
    return result.returncode == 0


_DEFAULT_COMMIT_IDENTITY: tuple[tuple[str, str], ...] = (
    ("user.name", "VibeBaton"),
    ("user.email", "vibebaton@localhost"),
)
_RUNTIME_BATON_SUBDIRS: tuple[str, ...] = (
    "guided",
    "logs",
    "runs",
    "ui_rfcs",
    "prompts",
    "out",
    "doctor_smoke",
)
_RUNTIME_EXCLUDE_COMMENT = "# VibeBaton runtime (added automatically)"


def ensure_commit_identity(repo: Path) -> bool:
    """Ensure ``user.name`` and ``user.email`` are resolvable for ``repo``, writing repo-local defaults if missing.

    Returns ``False`` immediately without calling ``git config`` when ``is_git_repository(repo)`` is ``False``.
    For an existing Git worktree, inspects ``git config user.name`` and ``git config user.email`` using the
    sanitized Git environment and writes only missing or empty keys to ``--local`` config
    (``VibeBaton`` / ``vibebaton@localhost``), never overwriting existing values. Returns ``True`` iff at
    least one key was written.

    ``GIT_AUTHOR_*`` and ``GIT_COMMITTER_*`` environment variables are intentionally not consulted: if identity
    is provided solely via those environment variables, repo-local defaults are still written while Git's
    commit authorship continues to follow environment variable precedence.
    """
    if not is_git_repository(repo):
        return False
    wrote = False
    for key, value in _DEFAULT_COMMIT_IDENTITY:
        current = _run_git(repo, ["config", key], check=False)
        if current.returncode != 0 or not current.stdout.strip():
            _run_git(repo, ["config", "--local", key, value])
            wrote = True
    return wrote


def _repo_relative_posix(repo_resolved: Path, raw_path: str) -> str | None:
    text = raw_path.strip()
    if not text:
        return None
    candidate = Path(text)
    resolved = candidate.resolve() if candidate.is_absolute() else (repo_resolved / candidate).resolve()
    if not resolved.is_relative_to(repo_resolved):
        return None
    rel = resolved.relative_to(repo_resolved).as_posix().strip("/")
    if not rel or rel == ".":
        return None
    return rel


def ensure_runtime_excluded(repo: Path, cfg: BatonConfig) -> bool:
    """Append VibeBaton runtime exclude patterns to the repository's ``info/exclude``.

    Resolves the exclude file with ``rev-parse --git-path info/exclude`` (resolving relative paths
    against ``repo``, not the process working directory), creates ``info/`` if absent, prefixes patterns
    with ``rev-parse --show-prefix``, and excludes only VibeBaton runtime directories plus ``db_path*`` and
    ``worktree_root/`` from ``cfg``. Never excludes ``.baton/baton.toml`` or ``.baton/00_RFC.md``.
    Skips patterns already present, precedes newly added lines with
    ``# VibeBaton runtime (added automatically)``, and swallows ``OSError`` / ``GitError`` (returning ``False``).
    """
    if not is_git_repository(repo):
        return False
    try:
        exclude_raw = _run_git(repo, ["rev-parse", "--git-path", "info/exclude"]).stdout.strip()
        if not exclude_raw:
            return False
        exclude_candidate = Path(exclude_raw)
        exclude_path = exclude_candidate if exclude_candidate.is_absolute() else (repo / exclude_candidate)

        prefix = _run_git(repo, ["rev-parse", "--show-prefix"]).stdout.strip().replace("\\", "/").lstrip("/")
        if prefix and not prefix.endswith("/"):
            prefix += "/"

        patterns = [f"{prefix}.baton/{subdir}/" for subdir in _RUNTIME_BATON_SUBDIRS]
        repo_resolved = repo.resolve()
        db_rel = _repo_relative_posix(repo_resolved, cfg.daemon.db_path)
        if db_rel:
            patterns.append(f"{prefix}{db_rel}*")
        wt_rel = _repo_relative_posix(repo_resolved, cfg.daemon.worktree_root)
        if wt_rel:
            patterns.append(f"{prefix}{wt_rel}/")

        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        existing_text = exclude_path.read_text(encoding="utf-8", errors="replace") if exclude_path.exists() else ""
        existing_lines = {line.strip() for line in existing_text.splitlines()}
        missing: list[str] = []
        for pattern in patterns:
            if pattern not in existing_lines and pattern not in missing:
                missing.append(pattern)

        if not missing:
            return True

        needs_leading_newline = bool(existing_text) and not existing_text.endswith(("\n", "\r"))
        block = ("\n" if needs_leading_newline else "") + "\n".join([_RUNTIME_EXCLUDE_COMMENT, *missing]) + "\n"
        with exclude_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(block)
        return True
    except (OSError, GitError):
        return False


def ensure_git_ready(repo: Path, base_branch: str, dev_branch: str) -> str:
    """Verify git repo, enable longpaths on Windows, and ensure dev_branch exists."""
    _run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    _run_git(repo, ["config", "core.longpaths", "true"], check=False)

    head_check = _run_git(repo, ["rev-parse", "-q", "--verify", "HEAD"], check=False)
    if head_check.returncode != 0:
        ensure_commit_identity(repo)
        _run_git(repo, ["commit", "--allow-empty", "--only", "-q", "-m", "chore: initialize repository"])

    # Resolve current branch if base_branch doesn't exist yet
    if not _branch_exists(repo, base_branch):
        current = _run_git(repo, ["symbolic-ref", "-q", "HEAD"], check=False)
        base_branch = current.stdout.strip().removeprefix("refs/heads/") if current.returncode == 0 else "HEAD"

    ensure_branch(repo, dev_branch, base_branch)

    return base_branch


def backup_tag_name(run_id: str) -> str:
    return f"baton-backup/{run_id}"


def create_backup_tag(repo: Path, run_id: str, base_branch: str) -> str:
    """Tag the base branch head as ``baton-backup/<run_id>`` (lightweight); an existing tag is kept as-is."""
    tag = backup_tag_name(run_id)
    exists = _run_git(repo, ["rev-parse", "-q", "--verify", f"refs/tags/{tag}"], check=False)
    if exists.returncode != 0:
        _run_git(repo, ["-c", "tag.gpgSign=false", "tag", "--", tag, resolve_ref_sha(repo, base_branch)])
    return tag


def uncommitted_entries(repo: Path) -> list[dict[str, str]]:
    """Protect tracked project files and untracked work outside the runtime directory."""
    entries = _git_paths(repo, ["status", "--porcelain", "--no-renames", "-z"])
    result: list[dict[str, str]] = []
    for entry in entries:
        code, path = entry[:2], entry[3:]
        if code != "??" or not (path == ".baton" or path.startswith(".baton/")):
            result.append({"path": path, "status": "untracked" if code == "??" else "modified"})
    return result


def uncommitted_paths(repo: Path) -> list[str]:
    """Protect tracked project files and untracked work outside the runtime directory."""
    return [entry["path"] for entry in uncommitted_entries(repo)]


def stash_uncommitted_changes(repo: Path, message: str) -> dict[str, Any] | None:
    """Stash uncommitted project files (leaving untracked .baton runtime files intact)."""
    dirty = uncommitted_paths(repo)
    if not dirty:
        return None
    snapshot = _read_stashed_files(repo, dirty)
    before = {sha for sha, _ in _stash_entries(repo)}
    try:
        _run_git(repo, ["stash", "push", "-u", "-m", message], paths=dirty)
    except GitError as exc:
        # Git 2.55 can write the stash and reset the index, then reject an empty
        # path-limited worktree patch when only the index differed from HEAD.
        if "No valid patches in input" not in str(exc) or uncommitted_paths(repo):
            raise
        # Still require a unique new stash with our exact message below.
    # Another Git process may push its own stash right after ours: pick the new entry carrying our message.
    created = [sha for sha, subject in _stash_entries(repo) if sha not in before and subject.endswith(f": {message}")]
    if len(created) != 1:
        raise GitError("Could not identify the stash just created; the changes are kept in the stash list.")
    stash_sha = created[0]
    try:
        root = _stash_snapshot_dir(repo, stash_sha)
        for name, data in snapshot.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    except OSError:
        pass  # The stash itself is intact; only the exact line endings could not be kept.
    return {"stash_sha": stash_sha, "message": message, "files": dirty}


def _stash_snapshot_dir(repo: Path, stash_sha: str) -> Path:
    git_dir = Path(_run_git(repo, ["rev-parse", "--absolute-git-dir"]).stdout.strip())
    return git_dir / "vibebaton-stash" / stash_sha


def _read_stashed_files(repo: Path, dirty: list[str]) -> dict[str, bytes]:
    """The exact bytes of each file the stash will take, untracked folders expanded."""
    files: dict[str, bytes] = {}
    for path in dirty:
        names = (_git_paths(repo, ["--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--", path])
                 if (repo / path).is_dir() else [path])
        for name in names:
            try:
                files[name] = (repo / name).read_bytes()
            except OSError:
                continue  # A deleted file has nothing to keep.
    return files


def _restore_exact_bytes(repo: Path, stash_sha: str) -> None:
    """Undo the line-ending conversion of a stash round trip.

    With core.autocrlf, the stash stores text with LF and the restore writes it with CRLF, so a
    file kept with LF comes back changed. A file whose content differs beyond line endings was
    merged with new base changes during the restore and keeps the merge.
    """
    root = _stash_snapshot_dir(repo, stash_sha)
    if not root.is_dir():
        return
    for saved in root.rglob("*"):
        if not saved.is_file():
            continue
        target = repo / saved.relative_to(root)
        try:
            original, current = saved.read_bytes(), target.read_bytes()
        except OSError:
            continue
        if current != original and current.replace(b"\r\n", b"\n") == original.replace(b"\r\n", b"\n"):
            try:
                target.write_bytes(original)
            except PermissionError:
                try:
                    os.chmod(target, target.stat().st_mode | stat.S_IWRITE)
                    target.write_bytes(original)
                except OSError:
                    continue
            except OSError:
                continue
    try:
        shutil.rmtree(root, onexc=_rmtree_ignore_readonly)
    except OSError:
        shutil.rmtree(root, ignore_errors=True)


def _stash_entries(repo: Path) -> list[tuple[str, str]]:
    """``(commit sha, reflog subject)`` for each stash entry, newest first."""
    listed = _run_git(repo, ["stash", "list", "--format=%H%x00%gs"], check=False)
    entries = []
    for line in listed.stdout.splitlines():
        if "\x00" in line:
            commit_sha, subject = line.split("\x00", 1)
            entries.append((commit_sha.strip().lower(), subject))
    return entries


def _drop_stash_entry(repo: Path, stash_sha: str) -> bool:
    """Drop the stack entry holding ``stash_sha``; put back any other entry a concurrent change made us drop."""
    entries = _stash_entries(repo)
    index = next((i for i, (sha, _) in enumerate(entries) if sha == stash_sha), None)
    if index is None:
        return False
    proc = _run_git(repo, ["stash", "drop", f"stash@{{{index}}}"], check=False)
    dropped = re.search(r"\(([0-9a-f]{40}|[0-9a-f]{64})\)", proc.stdout + proc.stderr)
    if proc.returncode != 0 or dropped is None:
        return False
    if dropped.group(1) == stash_sha:
        return True
    # The stack moved between listing and dropping: put the other entry back under its own title.
    other = dropped.group(1)
    title = _run_git(repo, ["log", "-1", "--format=%s", other], check=False).stdout.strip() or "restored stash"
    stored = _run_git(repo, ["stash", "store", "-m", title, other], check=False)
    if stored.returncode != 0:
        raise GitError(f"A concurrent stash entry was dropped and could not be stored again; recover it with: git stash store {other}")
    return False


def restore_stashed_changes(repo: Path, stash_sha: str) -> dict[str, Any]:
    """Restore a previously created stash by commit SHA: apply that object, then drop its own entry."""
    sha = stash_sha.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,64}", sha):
        raise GitError("Invalid stash identifier")
    full_sha = next((entry for entry, _ in _stash_entries(repo) if entry.startswith(sha)), None)
    if full_sha is None:
        raise GitError("STASH_NOT_FOUND")
    # Apply the stash object itself: stack positions move when another process pushes or drops a stash.
    # A partially staged file can have two different drafts. Keep the stash on an index conflict.
    proc = _run_git(repo, ["stash", "apply", "--index", full_sha], check=False)
    if proc.returncode == 0:
        _restore_exact_bytes(repo, full_sha)
        result: dict[str, Any] = {"ok": True, "restored": True, "conflicts": []}
        if not _drop_stash_entry(repo, full_sha):
            result["stash_kept"] = full_sha
        return result
    conflicts = _run_git(repo, ["diff", "--name-only", "--diff-filter=U", "-z"], check=False).stdout.split("\0")
    return {
        "ok": False,
        "restored": False,
        "conflicts": [path for path in conflicts if path],
        "error": (proc.stderr or proc.stdout).strip(),
    }


def restore_backup_tag(repo: Path, run_id: str, base_branch: str) -> str:
    """Restore base_branch to its recorded backup tag and return the restored commit."""
    tag = backup_tag_name(run_id)
    target = _run_git(repo, ["rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}"], check=False)
    if target.returncode != 0:
        raise GitError(f"No backup tag '{tag}' to restore")
    return reset_branch_to(repo, base_branch, target.stdout.strip())


def reset_branch_to(repo: Path, branch: str, commit: str) -> str:
    """Check out the branch and restore the commit while protecting uncommitted project files."""
    dirty = uncommitted_paths(repo)
    if dirty:
        raise GitError(f"Refusing to roll back: uncommitted changes in {', '.join(dirty)}")
    resolve_ref_sha(repo, f"refs/heads/{branch}")
    _run_git(repo, ["checkout", "-q", "--no-overwrite-ignore", "-B", branch, resolve_ref_sha(repo, commit)])
    return commit


def resolve_ref_sha(repo: Path, ref: str = "main") -> str:
    """Return the full commit SHA for ``ref``; raise GitError if it cannot be resolved."""
    dirs = _resolve_git_dirs_fast(repo)
    fast_ok = dirs is not None and not os.path.lexists(dirs[1] / "reftable")
    # Prefer a local branch over an identically named tag: in particular,
    # "main" means the base branch even if a tag named "main" also exists.
    if ref != "HEAD" and not ref.startswith("refs/"):
        skip_branch_probe = False
        if fast_ok and _is_safe_ref_path(ref):
            assert dirs is not None
            _, common = dirs
            branch_ref = f"refs/heads/{ref}"
            if _loose_ref_exists(common, branch_ref):
                live_sha = _read_loose_ref_live(common, branch_ref)
                if live_sha and _FULL_SHA_RE.fullmatch(live_sha) and _is_verified_commit(common, live_sha):
                    return live_sha
            elif not _ref_in_packed_refs(common, branch_ref):
                skip_branch_probe = True
                if _FULL_SHA_RE.fullmatch(ref) and _is_verified_commit(common, ref):
                    return ref
        if not skip_branch_probe:
            branch = _run_git(
                repo, ["rev-parse", "--verify", "--end-of-options", f"refs/heads/{ref}^{{commit}}"],
                check=False,
            )
            if branch.returncode == 0:
                sha = branch.stdout.strip()
                if dirs is not None:
                    _record_verified_commit(dirs[1], sha)
                return sha
    elif fast_ok:
        assert dirs is not None
        git_dir, common = dirs
        if ref == "HEAD":
            live_sha, _ = _read_head_live(git_dir, common)
            if live_sha and _is_verified_commit(common, live_sha):
                return live_sha
        elif _is_safe_ref_path(ref) and (
            git_dir == common or not ref.startswith(("refs/bisect/", "refs/worktree/", "refs/rewritten/"))
        ):
            live_sha = _read_loose_ref_live(common, ref)
            if live_sha and _FULL_SHA_RE.fullmatch(live_sha) and _is_verified_commit(common, live_sha):
                return live_sha
    sha = _run_git(repo, ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"]).stdout.strip()
    if dirs is not None:
        _record_verified_commit(dirs[1], sha)
    return sha


def resolve_launch_base_sha(repo: Path, branch: str) -> str:
    """Resolve the configured local base branch for a new lineage run."""
    if _branch_exists(repo, branch):
        return resolve_ref_sha(repo, f"refs/heads/{branch}")
    if not _run_git(repo, ["rev-list", "--all", "--max-count=1"]).stdout.strip():
        raise GitError("This repository has no commits yet. Create the first commit before starting a run.")
    raise GitError(
        f"Base branch '{branch}' does not exist. Set baton.toml [daemon] base_branch "
        "to the repository's main branch name."
    )


def launch_base(repo: Path, branch: str) -> dict[str, Any]:
    """Read-only: the commit a new run would start from and what the checkout holds beyond it."""
    head = probe_git(repo, "symbolic-ref", "--short", "-q", "HEAD")
    commit = probe_git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{branch}^{{commit}}")
    try:
        uncommitted = len(uncommitted_entries(repo))
    except GitError:
        uncommitted = None
    return {
        "branch": branch,
        "sha": commit.stdout.strip() if commit and commit.returncode == 0 else None,
        "current_branch": head.stdout.strip() if head and head.returncode == 0 else None,
        "uncommitted": uncommitted,
    }


def create_run_branch_at(repo: Path, branch: str, sha: str) -> str:
    """Create or reset a run branch at ``sha`` and return the branch name.

    Refuse to move a branch checked out in a worktree; never alter the base ref.
    """
    target = resolve_ref_sha(repo, sha)
    # Git itself rejects -f if this branch is checked out in any worktree.
    _run_git(repo, ["branch", "--force", "--", branch, target])
    return branch


def has_ref_advanced(repo: Path, base_ref: str, recorded_sha: str) -> bool:
    """Return whether the base ref differs from the recorded commit, including rewrites."""
    return resolve_ref_sha(repo, base_ref) != recorded_sha


def integrate_in_isolated_worktree(
    repo: Path, base_ref: str, result_sha: str, *, worktree_root: Path | None = None,
) -> LineageIntegrationResult:
    """Integrate a result onto the current base in a disposable worktree.

    Return an integrated commit SHA or conflicted paths, and always remove the
    worktree. Do not move the base ref or touch the user's working tree.
    """
    return _integrate_commits(repo, base_ref, result_sha, worktree_root, squash_message=None)


def squash_in_isolated_worktree(repo: Path, base: str, result: str, worktree_root: Path, message: str) -> str:
    """Build the legacy approval commit without advancing the user's branch."""
    outcome = _integrate_commits(repo, base, result, worktree_root, squash_message=message)
    if outcome["integrated_sha"] is None:
        raise GitError(f"Squash merge conflict in {', '.join(outcome['conflicts'])}")
    return outcome["integrated_sha"]


def _integrate_commits(repo: Path, base_ref: str, result_sha: str, worktree_root: Path | None,
                       *, squash_message: str | None) -> LineageIntegrationResult:
    base = resolve_ref_sha(repo, base_ref)
    result = resolve_ref_sha(repo, result_sha)
    if worktree_root is not None:
        worktree_root = worktree_root.resolve()
        worktree_root.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="baton-lineage-", dir=worktree_root) as temp_dir:
        worktree = Path(temp_dir) / "worktree"
        try:
            _run_git(repo, ["worktree", "add", "--detach", "--", str(worktree), base])
            mode = ["--squash"] if squash_message is not None else ["--no-edit", "--ff"]
            merge = _run_git(
                worktree,
                ["-c", "user.name=VibeBaton", "-c", "user.email=vibebaton@localhost",
                 "-c", "commit.gpgsign=false", "merge", *mode, "--", result],
                check=False,
            )
            if merge.returncode != 0:
                conflicts = sorted(set(_git_paths(worktree, ["diff", "--name-only", "--diff-filter=U", "-z"])))
                if conflicts:
                    return {"integrated_sha": None, "conflicts": conflicts}
                detail = merge.stderr.strip() or merge.stdout.strip()
                raise GitError(f"git merge failed ({merge.returncode}): {detail}")
            if squash_message is not None and _git_paths(worktree, ["diff", "--cached", "--name-only", "-z"]):
                _run_git(
                    worktree,
                    ["-c", "user.name=VibeBaton", "-c", "user.email=vibebaton@localhost",
                     "-c", "commit.gpgsign=false", "commit", "-m", squash_message],
                )
            return {"integrated_sha": resolve_ref_sha(worktree, "HEAD"), "conflicts": []}
        finally:
            removed = _run_git(repo, ["worktree", "remove", "--force", "--", str(worktree)], check=False)
            if removed.returncode != 0:
                # A failed add may still have registered a worktree. Do not
                # report success if removal left that registration behind.
                records = _list_worktree_records(repo)
                target = os.path.normcase(os.path.realpath(worktree))
                if any(
                    fields and fields[0].startswith("worktree ")
                    and os.path.normcase(os.path.realpath(fields[0][len("worktree "):])) == target
                    for fields in records
                ):
                    detail = removed.stderr.strip() or removed.stdout.strip()
                    raise GitError(f"Could not remove integration worktree '{worktree}': {detail}")


def revert_range(repo: Path, branch: str, from_sha: str, to_sha: str) -> str:
    """Rewind an unmerged run branch from ``from_sha`` to its ancestor ``to_sha``.

    Require the branch head to equal ``from_sha`` and return the full target SHA.
    This operation moves only the run ref; it does not update a checked-out
    worktree or create a Git revert commit.
    """
    branch_ref = f"refs/heads/{branch}"
    current = resolve_ref_sha(repo, branch_ref)
    source = resolve_ref_sha(repo, from_sha)
    target = resolve_ref_sha(repo, to_sha)
    if current != source:
        raise GitError(f"Refusing to rewind '{branch}': its head is {current}, not {source}")
    ancestor = _run_git(repo, ["merge-base", "--is-ancestor", target, source], check=False)
    if ancestor.returncode != 0:
        detail = ancestor.stderr.strip()
        raise GitError(f"Refusing to rewind '{branch}': {target} is not an ancestor of {source}" +
                       (f" ({detail})" if detail else ""))
    # The expected old value closes the race between validation and the ref move.
    _run_git(repo, ["update-ref", "--no-deref", branch_ref, target, source])
    return target


def is_head_commit(repo: Path, branch: str, commit: str) -> bool:
    """Return whether ``commit`` resolves to the current head of ``branch``."""
    return resolve_ref_sha(repo, f"refs/heads/{branch}") == resolve_ref_sha(repo, commit)


def ensure_branch(repo: Path, branch_name: str, start_point: str) -> None:
    if not _branch_exists(repo, branch_name):
        create_fresh_branch(repo, branch_name, start_point)


def create_fresh_branch(repo: Path, branch_name: str, start_point: str) -> None:
    """Create a branch without replacing an existing ref."""
    _run_git(repo, ["branch", "--", branch_name, resolve_ref_sha(repo, start_point)])


_PRESET_META_FILE = "vibebaton_presets.json"
_PRESET_BLOB_DIR = "vibebaton_preset_blobs"


def effective_worktree_presets(settings: WorktreeSettings | None = None) -> tuple[list[str], list[str]]:
    """Return ``(shared_dirs, copy_files)``, defaulting to ``['web/node_modules']`` when unconfigured."""
    if settings is None or not settings.explicit:
        return ["web/node_modules"], []
    return list(settings.shared_dirs), list(settings.copy_files)


def _resolve_dot_git_fast(worktree_dir: Path) -> Path | None:
    if any(k in os.environ for k in _FAST_GIT_DISQUALIFYING_ENV_VARS):
        return None
    dot_git = worktree_dir / ".git"
    try:
        st = os.lstat(dot_git)
    except OSError:
        return None
    if _is_link_or_reparse(dot_git):
        return None
    if stat.S_ISDIR(st.st_mode):
        if (dot_git / "HEAD").is_file():
            try:
                return dot_git.resolve()
            except OSError:
                return None
        return None
    if stat.S_ISREG(st.st_mode):
        try:
            raw = dot_git.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None
        lines = raw.splitlines()
        if len(lines) != 1 or not lines[0].startswith("gitdir:"):
            return None
        target_str = lines[0][len("gitdir:"):].strip()
        if not target_str:
            return None
        target = Path(target_str)
        if not target.is_absolute():
            target = worktree_dir / target
        if _is_link_or_reparse(target) or not target.is_dir() or not (target / "HEAD").is_file():
            return None
        try:
            return target.resolve()
        except OSError:
            return None
    return None


def _resolve_git_dirs_fast(repo: Path) -> tuple[Path, Path] | None:
    fast_git_dir = _resolve_dot_git_fast(repo)
    if fast_git_dir is None:
        return None
    commondir_file = fast_git_dir / "commondir"
    if commondir_file.is_file() and not _is_link_or_reparse(commondir_file):
        try:
            raw = commondir_file.read_text(encoding="utf-8").strip()
            if not raw:
                return None
            target = Path(raw)
            if not target.is_absolute():
                target = fast_git_dir / target
            if target.is_dir():
                return fast_git_dir, target.resolve()
        except (OSError, UnicodeError):
            return None
        return None
    return fast_git_dir, fast_git_dir


def _resolve_common_dir_fast(repo: Path) -> Path | None:
    dirs = _resolve_git_dirs_fast(repo)
    return dirs[1] if dirs is not None else None


def _is_safe_ref_path(ref_name: str) -> bool:
    if not ref_name or ref_name.startswith("/") or ref_name.endswith("/") or "//" in ref_name:
        return False
    if any(tok in ref_name for tok in ("\\", "..", "^", "~", ":", "@{", "\0")):
        return False
    if any(ch.isspace() for ch in ref_name):
        return False
    return all(part not in ("", ".", "..") for part in ref_name.split("/"))


def _loose_ref_exists(common: Path, ref_name: str) -> bool:
    if not _is_safe_ref_path(ref_name):
        return True
    cur = common
    for part in ref_name.split("/"):
        cur = cur / part
        try:
            if not os.path.lexists(cur):
                return False
        except OSError:
            return True
        if _is_link_or_reparse(cur):
            return True
    return True


def _read_loose_ref_live(common: Path, ref_name: str) -> str | None:
    if not _is_safe_ref_path(ref_name):
        return None
    cur = common
    for part in ref_name.split("/"):
        cur = cur / part
        if _is_link_or_reparse(cur):
            return None
    try:
        st = os.lstat(cur)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        return cur.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _ref_in_packed_refs(common: Path, ref_name: str) -> bool:
    packed = common / "packed-refs"
    try:
        if not os.path.lexists(packed):
            return False
    except OSError:
        return True
    if _is_link_or_reparse(packed):
        return True
    try:
        text = packed.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    needle = f" {ref_name}"
    if needle not in text:
        return False
    return any(
        not line.startswith(("#", "^")) and line.endswith(needle)
        for line in text.splitlines()
    )


def _read_head_live(git_dir: Path, common: Path) -> tuple[str | None, str | None]:
    head_file = git_dir / "HEAD"
    if _is_link_or_reparse(head_file):
        return None, None
    try:
        st = os.lstat(head_file)
    except OSError:
        return None, None
    if not stat.S_ISREG(st.st_mode):
        return None, None
    try:
        raw = head_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None, None
    if _FULL_SHA_RE.fullmatch(raw):
        return raw, "HEAD"
    if raw.startswith("ref:"):
        target_ref = raw[4:].strip()
        if (
            target_ref.startswith("refs/")
            and _is_safe_ref_path(target_ref)
            and (git_dir == common or not target_ref.startswith(("refs/bisect/", "refs/worktree/", "refs/rewritten/")))
        ):
            target_val = _read_loose_ref_live(common, target_ref)
            if target_val and _FULL_SHA_RE.fullmatch(target_val):
                return target_val, target_ref
    return None, None


_BARE_OR_WORKTREE_CONFIG_RE = re.compile(
    r"(?im)^[ \t]*(?:bare[ \t]*=(?![ \t]*(?:false|0|no|off)(?:[ \t]*$|[ \t]*[#;]))|worktree[ \t]*=)"
)


def _list_worktree_records_fast(repo: Path) -> list[list[str]] | None:
    if _is_link_or_reparse(repo):
        return None
    dirs = _resolve_git_dirs_fast(repo)
    if dirs is None:
        return None
    _, common = dirs
    if os.path.lexists(common / "reftable") or common.name != ".git" or _is_link_or_reparse(common):
        return None
    config_file = common / "config"
    if _is_link_or_reparse(config_file):
        return None
    try:
        cfg_text = config_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if _BARE_OR_WORKTREE_CONFIG_RE.search(cfg_text):
        return None
    main_root = common.parent
    if _is_link_or_reparse(main_root) or not main_root.is_dir():
        return None
    main_head_sha, main_sym_ref = _read_head_live(common, common)
    if main_head_sha is None or main_sym_ref is None:
        return None
    if main_sym_ref != "HEAD" and not main_sym_ref.startswith("refs/heads/"):
        return None
    records: list[list[str]] = [[
        f"worktree {main_root.as_posix()}",
        f"HEAD {main_head_sha}",
        "detached" if main_sym_ref == "HEAD" else f"branch {main_sym_ref}",
    ]]
    worktrees_dir = common / "worktrees"
    try:
        has_worktrees_dir = os.path.lexists(worktrees_dir)
    except OSError:
        return None
    if not has_worktrees_dir:
        return records
    if _is_link_or_reparse(worktrees_dir) or not worktrees_dir.is_dir():
        return None
    try:
        wt_admins = sorted(worktrees_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return None
    for wt_admin in wt_admins:
        if _is_link_or_reparse(wt_admin) or not wt_admin.is_dir():
            return None
        gitdir_file = wt_admin / "gitdir"
        if _is_link_or_reparse(gitdir_file):
            return None
        try:
            st_gd = os.lstat(gitdir_file)
            if not stat.S_ISREG(st_gd.st_mode):
                return None
            raw_gitdir = gitdir_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return None
        if not raw_gitdir or "\0" in raw_gitdir or "\n" in raw_gitdir or "\r" in raw_gitdir:
            return None
        gitdir_path = Path(raw_gitdir)
        if not gitdir_path.is_absolute() or gitdir_path.name != ".git":
            return None
        wt_root = gitdir_path.parent
        if (
            _is_link_or_reparse(wt_root)
            or not wt_root.is_dir()
            or _is_link_or_reparse(gitdir_path)
            or not gitdir_path.is_file()
        ):
            return None
        try:
            dot_git_lines = gitdir_path.read_text(encoding="utf-8").splitlines()
            if len(dot_git_lines) != 1 or not dot_git_lines[0].startswith("gitdir:"):
                return None
            back_str = dot_git_lines[0][len("gitdir:"):].strip()
            if not back_str:
                return None
            back_path = Path(back_str)
            if not back_path.is_absolute():
                back_path = wt_root / back_path
            if back_path.resolve() != wt_admin.resolve():
                return None
        except (OSError, UnicodeError):
            return None
        wt_head_sha, wt_sym_ref = _read_head_live(wt_admin, common)
        if wt_head_sha is None or wt_sym_ref is None:
            return None
        if wt_sym_ref != "HEAD" and not wt_sym_ref.startswith("refs/heads/"):
            return None
        fields = [
            f"worktree {wt_root.as_posix()}",
            f"HEAD {wt_head_sha}",
            "detached" if wt_sym_ref == "HEAD" else f"branch {wt_sym_ref}",
        ]
        locked_file = wt_admin / "locked"
        try:
            has_locked = os.path.lexists(locked_file)
        except OSError:
            return None
        if has_locked:
            if _is_link_or_reparse(locked_file):
                return None
            try:
                st_lk = os.lstat(locked_file)
                if not stat.S_ISREG(st_lk.st_mode):
                    return None
                reason = locked_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                return None
            if "\0" in reason or "\n" in reason or "\r" in reason:
                return None
            fields.append(f"locked {reason}" if reason else "locked")
        records.append(fields)
    return records


def _list_worktree_records(repo: Path) -> list[list[str]]:
    fast = _list_worktree_records_fast(repo)
    if fast is not None:
        return fast
    return [
        record.split("\0")
        for record in _run_git(repo, ["worktree", "list", "--porcelain", "-z"]).stdout.split("\0\0")
        if record
    ]


def _preset_meta_path(worktree_dir: Path) -> Path | None:
    if not worktree_dir.is_dir():
        return None
    fast_git_dir = _resolve_dot_git_fast(worktree_dir)
    if fast_git_dir is not None:
        try:
            return (fast_git_dir / _PRESET_META_FILE).resolve()
        except OSError:
            pass
    res = _run_git(worktree_dir, ["rev-parse", "--git-path", _PRESET_META_FILE], check=False)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    raw = Path(res.stdout.strip())
    candidate = raw if raw.is_absolute() else (worktree_dir / raw)
    try:
        return candidate.resolve()
    except OSError:
        return None


def _load_preset_meta(worktree_dir: Path) -> dict[str, Any]:
    return _read_preset_meta(_preset_meta_path(worktree_dir))


def _read_preset_meta(meta_path: Path | None) -> dict[str, Any]:
    empty: dict[str, Any] = {"shared_dirs": [], "shared_targets": {}, "copy_files": {}, "created_dirs": []}
    if meta_path is None:
        return empty
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, RecursionError):
        return empty
    if not isinstance(data, dict):
        return empty
    return {
        "shared_dirs": [p for p in data.get("shared_dirs", []) if isinstance(p, str)],
        "shared_targets": {
            k: v for k, v in (data.get("shared_targets") or {}).items()
            if isinstance(k, str) and isinstance(v, str)
        } if isinstance(data.get("shared_targets"), dict) else {},
        "copy_files": {
            k: v for k, v in (data.get("copy_files") or {}).items()
            if isinstance(k, str) and isinstance(v, str)
        } if isinstance(data.get("copy_files"), dict) else {},
        "created_dirs": [p for p in data.get("created_dirs", []) if isinstance(p, str)],
    }


def _save_preset_meta(worktree_dir: Path, meta: dict[str, Any]) -> None:
    meta_path = _preset_meta_path(worktree_dir)
    if meta_path is None:
        return
    try:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        pass


def _parent_chain_safe(root_resolved: Path, rel_posix: str) -> bool:
    cur = root_resolved
    parts = rel_posix.split("/")[:-1]
    for part in parts:
        cur = cur / part
        if not os.path.lexists(cur):
            return True
        if _is_link_or_reparse(cur) or not cur.is_dir():
            return False
    return True


def _create_dir_link(target: Path, link: Path) -> bool:
    if sys.platform == "win32":
        from _winapi import CreateJunction

        try:
            CreateJunction(str(target), str(link))
            return True
        except OSError:
            return False
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


def _unlink_dir_link(link: Path) -> bool:
    try:
        info = link.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    if sys.platform == "win32" and getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT:
        try:
            os.rmdir(link)
            return True
        except OSError:
            return False
    if stat.S_ISLNK(info.st_mode) or link.is_symlink():
        try:
            link.unlink(missing_ok=True)
            return True
        except OSError:
            return False
    return False


def _ensure_real_parent_dirs(wt_resolved: Path, rel_posix: str, created_dirs: list[str]) -> Path | None:
    cur = wt_resolved
    parts = rel_posix.split("/")[:-1]
    for idx, part in enumerate(parts):
        cur = cur / part
        sub_rel = "/".join(parts[: idx + 1])
        if os.path.lexists(cur):
            if _is_link_or_reparse(cur) or not cur.is_dir():
                return None
        else:
            cur.mkdir()
            if sub_rel not in created_dirs:
                created_dirs.append(sub_rel)
    return cur


def _file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _allowed_shared_roots(repo_root: Path) -> tuple[Path, ...]:
    """Return allowed base roots for ``shared_dirs`` targets.

    Includes ``repo_root`` and, when ``repo_root`` is a linked Git worktree,
    the parent working tree of the shared ``.git`` directory so junctions
    pointing to main-repo dependencies (e.g. ``web/node_modules``) propagate
    into task and isolated gate worktrees without allowing arbitrary external
    targets.
    """
    roots: list[Path] = [repo_root]
    if (repo_root / ".git").is_file():
        try:
            common = _run_git(repo_root, ["rev-parse", "--path-format=absolute", "--git-common-dir"]).stdout.strip()
            if common:
                common_path = Path(common).resolve()
                if common_path.name == ".git":
                    main_root = common_path.parent.resolve()
                    if main_root != repo_root and main_root.is_dir():
                        roots.append(main_root)
        except (GitError, OSError):
            pass
    return tuple(roots)


def apply_worktree_presets(
    repo: Path,
    worktree_dir: Path,
    settings: WorktreeSettings | None = None,
    *,
    include_copy_files: bool = True,
) -> None:
    """Mount configured ``shared_dirs`` links and optionally copy ``copy_files`` into ``worktree_dir``."""
    repo_root = repo.resolve()
    wt_root = worktree_dir.resolve()
    allowed_roots = _allowed_shared_roots(repo_root)
    shared_dirs, copy_files = effective_worktree_presets(settings)
    meta_path = _preset_meta_path(wt_root)
    meta = _read_preset_meta(meta_path)
    recorded_shared: list[str] = list(meta["shared_dirs"])
    shared_targets: dict[str, str] = dict(meta["shared_targets"])
    copy_map: dict[str, str] = dict(meta["copy_files"])
    created_dirs: list[str] = list(meta["created_dirs"])
    blob_dir = (meta_path.parent / _PRESET_BLOB_DIR) if meta_path is not None else None

    for rel in shared_dirs:
        src = repo_root / rel
        if not src.is_dir():
            continue
        try:
            src_resolved = src.resolve()
        except OSError:
            continue
        if not any(src_resolved.is_relative_to(root) and src_resolved != root for root in allowed_roots):
            continue
        if not _parent_chain_safe(wt_root, rel):
            continue
        dst = wt_root / rel
        if not dst.parent.is_dir():
            continue
        if os.path.lexists(dst):
            if _is_link_or_reparse(dst):
                try:
                    if dst.resolve() == src_resolved:
                        if rel not in recorded_shared:
                            recorded_shared.append(rel)
                        shared_targets[rel] = str(src_resolved)
                except OSError:
                    pass
            continue
        if _create_dir_link(src_resolved, dst):
            if rel not in recorded_shared:
                recorded_shared.append(rel)
            shared_targets[rel] = str(src_resolved)

    if include_copy_files:
        for rel in copy_files:
            src = repo_root / rel
            if not os.path.lexists(src) or _is_link_or_reparse(src) or not src.is_file():
                continue
            try:
                src_resolved = src.resolve()
            except OSError:
                continue
            if not src_resolved.is_relative_to(repo_root):
                continue
            if not _parent_chain_safe(wt_root, rel):
                continue
            dst = wt_root / rel
            if os.path.lexists(dst):
                continue
            if _ensure_real_parent_dirs(wt_root, rel, created_dirs) is None:
                continue
            try:
                raw = src.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if blob_dir is not None:
                    blob_dir.mkdir(parents=True, exist_ok=True)
                    blob_file = blob_dir / digest
                    if not blob_file.exists():
                        blob_file.write_bytes(raw)
                dst.write_bytes(raw)
                copy_map[rel] = digest
            except OSError:
                continue

    if recorded_shared or copy_map or created_dirs or meta_path is not None and meta_path.exists():
        _save_preset_meta(wt_root, {
            "shared_dirs": recorded_shared,
            "shared_targets": shared_targets,
            "copy_files": copy_map,
            "created_dirs": created_dirs,
        })


def detach_worktree_presets(worktree_dir: Path, settings: WorktreeSettings | None = None) -> list[str]:
    """Safely unlink any mounted shared dependency links without deleting shared targets."""
    if not worktree_dir.is_dir():
        return []
    wt_root = worktree_dir.resolve()
    return _detach_shared_dirs(wt_root, _load_preset_meta(wt_root)["shared_dirs"], settings)


def _detach_shared_dirs(wt_root: Path, recorded: list[str], settings: WorktreeSettings | None) -> list[str]:
    default_dirs, _ = effective_worktree_presets(settings)
    candidates = list(dict.fromkeys([*recorded, *default_dirs, "web/node_modules"]))
    candidates.sort(key=lambda rel: -rel.count("/"))
    detached: list[str] = []
    for rel in candidates:
        if not _parent_chain_safe(wt_root, rel):
            continue
        link = wt_root / rel
        if _unlink_dir_link(link):
            detached.append(rel)
    return detached


def mounted_worktree_shared_dirs(worktree_dir: Path) -> list[str]:
    """Return preset ``shared_dirs`` currently mounted inside ``worktree_dir``."""
    mounted, _, _ = _inspect_worktree_presets(worktree_dir, include_copy_files=False)
    return sorted(mounted)


def _inspect_worktree_presets(
    worktree_dir: Path,
    *,
    meta: dict[str, Any] | None = None,
    include_copy_files: bool = True,
    tracked_paths: Iterable[str] | None = None,
    staged_paths: Iterable[str] | None = None,
) -> tuple[set[str], set[str], set[str]]:
    """Return ``(mounted_shared_dirs, unmodified_copy_files, modified_copy_files)``."""
    if not worktree_dir.is_dir():
        return set(), set(), set()
    if meta is None:
        meta = _load_preset_meta(worktree_dir)
    wt_root = worktree_dir.resolve()
    mounted: set[str] = set()
    for rel in meta["shared_dirs"]:
        if not _parent_chain_safe(wt_root, rel):
            continue
        dst = wt_root / rel
        if os.path.lexists(dst) and _is_link_or_reparse(dst):
            expected_target = meta["shared_targets"].get(rel)
            if expected_target is not None:
                try:
                    if dst.resolve() != Path(expected_target):
                        continue
                except OSError:
                    continue
            mounted.add(rel)

    unmodified: set[str] = set()
    modified: set[str] = set()
    copy_map: dict[str, str] = meta["copy_files"]
    if include_copy_files and copy_map:
        staged = _preset_keys(
            staged_paths
            if staged_paths is not None
            else _git_paths(worktree_dir, ["--no-optional-locks", "diff", "--cached", "--name-only", "-z"])
        )
        tracked = _preset_keys(
            tracked_paths
            if tracked_paths is not None
            else _git_paths(worktree_dir, ["--no-optional-locks", "ls-files", "-z"])
        )
        for rel, expected_sha in copy_map.items():
            if not _parent_chain_safe(wt_root, rel):
                modified.add(rel)
                continue
            dst = wt_root / rel
            key = _preset_key(rel)
            if key in staged or key in tracked:
                modified.add(rel)
                continue
            if not os.path.lexists(dst) or _is_link_or_reparse(dst) or not dst.is_file():
                modified.add(rel)
                continue
            if _file_sha256(dst) == expected_sha:
                unmodified.add(rel)
            else:
                modified.add(rel)
    return mounted, unmodified, modified


def restore_modified_preset_files(worktree_dir: Path) -> list[str]:
    """Restore any modified, staged, or deleted preset ``copy_files`` back to their seeded bytes."""
    if not worktree_dir.is_dir():
        return []
    meta_path = _preset_meta_path(worktree_dir)
    meta = _read_preset_meta(meta_path)
    copy_map: dict[str, str] = meta["copy_files"]
    if not copy_map:
        return []
    blob_dir = (meta_path.parent / _PRESET_BLOB_DIR) if meta_path is not None else None
    wt_root = worktree_dir.resolve()
    staged_list = _git_paths(worktree_dir, ["--no-optional-locks", "diff", "--cached", "--name-only", "-z"])
    tracked_list = _git_paths(worktree_dir, ["--no-optional-locks", "ls-files", "-z"])
    _, unmodified, _ = _inspect_worktree_presets(
        worktree_dir, meta=meta, staged_paths=staged_list, tracked_paths=tracked_list,
    )
    indexed_by_key: dict[str, list[str]] = {}
    if sys.platform == "win32":
        for p in (*staged_list, *tracked_list):
            bucket = indexed_by_key.setdefault(_preset_key(p), [])
            if p not in bucket:
                bucket.append(p)
    restored: list[str] = []
    created_dirs = list(meta["created_dirs"])
    for rel, expected_sha in sorted(copy_map.items()):
        if rel in unmodified:
            continue
        blob = (blob_dir / expected_sha) if blob_dir is not None else None
        if blob is None or not blob.is_file():
            continue
        rm_paths = sorted({rel, *indexed_by_key.get(_preset_key(rel), ())})
        _run_git(
            worktree_dir,
            ["--literal-pathspecs", "rm", "-r", "-f", "--cached", "--ignore-unmatch"],
            paths=rm_paths,
            check=False,
        )
        # Re-establish safe parent dirs before touching dst so we never traverse a symlink/junction.
        cur = wt_root
        for part in rel.split("/")[:-1]:
            cur = cur / part
            if not os.path.lexists(cur):
                break
            if _is_link_or_reparse(cur) or not cur.is_dir():
                _safe_remove_entry(cur)
                break
        if _ensure_real_parent_dirs(wt_root, rel, created_dirs) is None:
            continue
        dst = wt_root / rel
        if os.path.lexists(dst):
            _safe_remove_entry(dst)
        dst.write_bytes(blob.read_bytes())
        restored.append(rel)
    if restored:
        _save_preset_meta(wt_root, {**meta, "created_dirs": created_dirs})
    return restored


def _preset_key(path: str) -> str:
    norm = path.replace("\\", "/").removeprefix("./").rstrip("/")
    return norm.casefold() if sys.platform == "win32" else norm


def _preset_keys(paths: Iterable[str]) -> set[str]:
    return {_preset_key(p) for p in paths}


def _is_preset_shared_path(rel_path: str, mounted_dirs: set[str]) -> bool:
    if not mounted_dirs:
        return False
    norm = _preset_key(rel_path)
    mounted_keys = _preset_keys(mounted_dirs)
    return norm in mounted_keys or any(norm.startswith(m + "/") for m in mounted_keys)


def detect_worktree_preset_candidates(repo: Path) -> dict[str, list[str]]:
    """Suggest safe dependency junctions and local untracked test configs for ``repo``."""
    repo_root = repo.resolve()
    shared_candidates: list[str] = []
    copy_candidates: list[str] = []

    def _add_shared(rel: str) -> None:
        p = repo_root / rel
        if os.path.lexists(p) and not _is_link_or_reparse(p) and p.is_dir() and rel not in shared_candidates:
            shared_candidates.append(rel)

    for rel in (".venv", "venv", "node_modules", "target", "vendor"):
        _add_shared(rel)
    try:
        children = sorted(repo_root.iterdir(), key=lambda item: item.name)
    except OSError:
        children = []
    for child in children:
        name = child.name
        if name in (".git", ".baton") or _is_link_or_reparse(child) or not child.is_dir():
            continue
        _add_shared(f"{name}/node_modules")
        _add_shared(f"{name}/.venv")
        if name in ("packages", "apps", "services"):
            try:
                subchildren = sorted(child.iterdir(), key=lambda item: item.name)
            except OSError:
                subchildren = []
            for sub in subchildren:
                if _is_link_or_reparse(sub) or not sub.is_dir():
                    continue
                _add_shared(f"{name}/{sub.name}/node_modules")

    tracked: set[str] = set()
    if is_git_repository(repo_root):
        tracked = set(_git_paths(repo_root, ["--no-optional-locks", "ls-files", "-z"]))

    def _add_copy(rel: str) -> None:
        if rel in tracked:
            return
        p = repo_root / rel
        if os.path.lexists(p) and not _is_link_or_reparse(p) and p.is_file() and rel not in copy_candidates:
            copy_candidates.append(rel)

    for rel in (".env.test", ".env.test.local", ".env.local", "config/local.test.json"):
        _add_copy(rel)
    for child in children:
        name = child.name
        if name in (".git", ".baton") or _is_link_or_reparse(child) or not child.is_dir():
            continue
        _add_copy(f"{name}/.env.test")

    return {"shared_dirs": sorted(shared_candidates), "copy_files": sorted(copy_candidates)}


def _attach_shared_node_modules(repo: Path, worktree_dir: Path) -> None:
    """Mount repo's pre-warmed web/node_modules into a worktree via junction/symlink so frontend gates run offline."""
    apply_worktree_presets(repo, worktree_dir, None, include_copy_files=False)


def _detach_shared_node_modules(worktree_dir: Path) -> None:
    """Safely unlink any mounted shared dependency links without deleting shared targets."""
    detach_worktree_presets(worktree_dir)


def _is_link_or_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if sys.platform == "win32":
        if getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return True
        if getattr(st, "st_reparse_tag", 0) != 0:
            return True
    is_junc = getattr(path, "is_junction", None)
    return bool(callable(is_junc) and is_junc())


def validate_worktree_root(repo: Path, raw_root: str | Path) -> Path:
    """Validate the configured path before resolving it for worktree operations."""
    if not raw_root or not str(raw_root).strip():
        raise ValueError("worktree_root must not be empty")
    root = Path(raw_root)
    if ".." in root.parts:
        raise ValueError(f"worktree_root must not contain '..' traversal: {raw_root!r}")
    repo_resolved = repo.resolve()
    if root.is_absolute():
        if _is_link_or_reparse(root):
            raise ValueError(f"worktree_root must not be a symlink or reparse point: {raw_root!r}")
        candidate = root.resolve()
    else:
        cur = repo_resolved
        for part in root.parts:
            cur = cur / part
            if _is_link_or_reparse(cur) and not cur.resolve().is_relative_to(repo_resolved):
                raise ValueError(f"worktree_root escapes repository via link: {raw_root!r}")
        candidate = (repo_resolved / root).resolve()
        if not candidate.is_relative_to(repo_resolved):
            raise ValueError(f"Relative worktree_root escapes repository: {raw_root!r}")
    if candidate == repo_resolved or repo_resolved.is_relative_to(candidate):
        raise ValueError(f"worktree_root cannot be repository root or its ancestor: {raw_root!r}")
    if candidate.is_relative_to(repo_resolved / ".git"):
        raise ValueError(f"worktree_root cannot be inside .git: {raw_root!r}")
    return candidate


def _target_escapes_worktree(wt_resolved: Path, link_parent: Path, raw_target: str | Path) -> bool:
    target_str = str(raw_target)
    for prefix in ("\\\\?\\", "\\??\\"):
        if target_str.startswith(prefix):
            target_str = target_str[len(prefix):]
            break
    if not target_str:
        return True
    target_path = Path(target_str)
    is_abs = (
        target_path.is_absolute()
        or target_str.startswith(("/", "\\"))
        or (len(target_str) >= 2 and target_str[1] == ":")
    )
    lexical = Path(os.path.normpath(target_str)) if is_abs else Path(os.path.normpath(str(link_parent / target_path)))
    if not lexical.is_relative_to(wt_resolved):
        return True
    rel_parts = lexical.relative_to(wt_resolved).parts
    if not rel_parts or rel_parts[0] in (".git", ".baton") or ".git" in rel_parts:
        return True
    try:
        resolved = lexical.resolve()
    except OSError:
        return True
    if not resolved.is_relative_to(wt_resolved):
        return True
    res_parts = resolved.relative_to(wt_resolved).parts
    return bool(not res_parts or res_parts[0] in (".git", ".baton") or ".git" in res_parts)


_GIT_SYMLINK_BATCH_MAX_PATHS = 200
_GIT_SYMLINK_BATCH_MAX_CHARS = 16384


def _chunk_git_paths(paths: list[str]) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    current_chars = 0
    for path in paths:
        path_len = len(path) + 1
        if current and (
            len(current) >= _GIT_SYMLINK_BATCH_MAX_PATHS
            or current_chars + path_len > _GIT_SYMLINK_BATCH_MAX_CHARS
        ):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(path)
        current_chars += path_len
    if current:
        chunks.append(current)
    return chunks


def _record_escaped_entry(entry_path: str, path_set: set[str], escaped: set[str]) -> None:
    if entry_path in path_set:
        escaped.add(entry_path)
    idx = entry_path.find("/")
    while idx != -1:
        prefix = entry_path[:idx]
        if prefix in path_set:
            escaped.add(prefix)
        idx = entry_path.find("/", idx + 1)
    if "." in path_set:
        escaped.add(".")


def _entry_matches_paths(entry_path: str, path_set: set[str]) -> bool:
    if entry_path in path_set or "." in path_set:
        return True
    idx = entry_path.find("/")
    while idx != -1:
        if entry_path[:idx] in path_set:
            return True
        idx = entry_path.find("/", idx + 1)
    return False


def _get_cached_head_tree_symlinks(worktree_dir: Path) -> tuple[tuple[str, str], ...] | None:
    dirs = _resolve_git_dirs_fast(worktree_dir)
    if dirs is None or os.path.lexists(dirs[1] / "reftable"):
        return None
    git_dir, common = dirs
    head_sha, _ = _read_head_live(git_dir, common)
    if not head_sha:
        return None
    key = (os.path.normcase(str(common)), head_sha)
    with _HEAD_TREE_SYMLINKS_LOCK:
        cached = _HEAD_TREE_SYMLINKS.get(key)
        if cached is not None:
            _HEAD_TREE_SYMLINKS.move_to_end(key)
            return cached
    tree_res = _run_git(worktree_dir, ["ls-tree", "-r", "-z", head_sha], check=False)
    if tree_res.returncode != 0:
        return None
    symlinks: list[tuple[str, str]] = []
    if tree_res.stdout:
        for entry in tree_res.stdout.split("\0"):
            if not entry:
                continue
            meta, sep, entry_path = entry.partition("\t")
            if not sep:
                continue
            parts = meta.split()
            if len(parts) >= 3 and parts[0] == "120000":
                symlinks.append((entry_path, parts[2]))
    result = tuple(symlinks)
    with _HEAD_TREE_SYMLINKS_LOCK:
        _HEAD_TREE_SYMLINKS[key] = result
        _HEAD_TREE_SYMLINKS.move_to_end(key)
        while len(_HEAD_TREE_SYMLINKS) > _HEAD_TREE_SYMLINKS_MAX:
            _HEAD_TREE_SYMLINKS.popitem(last=False)
    return result


def _git_symlink_escapes_batch(
    worktree_dir: Path, wt_resolved: Path, rel_paths: Iterable[str],
) -> set[str]:
    unique_paths = sorted(set(rel_paths))
    if not unique_paths:
        return set()
    path_set = set(unique_paths)
    escaped: set[str] = set()
    blob_cache: dict[str, tuple[bool, str]] = {}

    def _blob_escapes(blob_sha: str, entry_path: str) -> bool:
        cached = blob_cache.get(blob_sha)
        if cached is None:
            blob = _run_git(worktree_dir, ["cat-file", "blob", blob_sha], check=False)
            cached = (blob.returncode == 0, blob.stdout)
            blob_cache[blob_sha] = cached
        ok, target = cached
        if not ok:
            return True
        parent_dir = (wt_resolved / Path(entry_path)).parent
        return _target_escapes_worktree(wt_resolved, parent_dir, target)

    cached_head_symlinks = _get_cached_head_tree_symlinks(worktree_dir)
    if cached_head_symlinks is not None:
        for entry_path, blob_sha in cached_head_symlinks:
            if _entry_matches_paths(entry_path, path_set) and _blob_escapes(blob_sha, entry_path):
                _record_escaped_entry(entry_path, path_set, escaped)
    head_unborn = cached_head_symlinks is not None
    for chunk in _chunk_git_paths(unique_paths):
        staged = _run_git(
            worktree_dir, ["--literal-pathspecs", "ls-files", "--stage", "-z", "--", *chunk], check=False,
        )
        if staged.returncode == 0 and staged.stdout:
            for entry in staged.stdout.split("\0"):
                if not entry:
                    continue
                meta, sep, entry_path = entry.partition("\t")
                if not sep:
                    continue
                parts = meta.split()
                if len(parts) >= 2 and parts[0] == "120000" and _blob_escapes(parts[1], entry_path):
                    _record_escaped_entry(entry_path, path_set, escaped)
        if not head_unborn:
            head_tree = _run_git(
                worktree_dir, ["--literal-pathspecs", "ls-tree", "-z", "HEAD", "--", *chunk], check=False,
            )
            if head_tree.returncode != 0:
                head_unborn = True
            elif head_tree.stdout:
                for entry in head_tree.stdout.split("\0"):
                    if not entry:
                        continue
                    meta, sep, entry_path = entry.partition("\t")
                    if not sep:
                        continue
                    parts = meta.split()
                    if len(parts) >= 3 and parts[0] == "120000" and _blob_escapes(parts[2], entry_path):
                        _record_escaped_entry(entry_path, path_set, escaped)
    return escaped


def _fs_has_symlink_or_reparse_escape(wt_resolved: Path, norm: Path) -> bool:
    cur = wt_resolved
    for part in norm.parts:
        cur = cur / part
        try:
            exists = os.path.lexists(cur)
        except OSError:
            exists = False
        if exists and _is_link_or_reparse(cur):
            try:
                raw_target = os.readlink(cur)
            except OSError:
                raw_target = None
            if raw_target is not None and _target_escapes_worktree(wt_resolved, cur.parent, raw_target):
                return True
            try:
                resolved = cur.resolve()
            except OSError:
                return True
            if not resolved.is_relative_to(wt_resolved):
                return True
            rel_parts = resolved.relative_to(wt_resolved).parts
            if not rel_parts or rel_parts[0] in (".git", ".baton") or ".git" in rel_parts:
                return True
        elif exists:
            try:
                if not cur.resolve().is_relative_to(wt_resolved):
                    return True
            except OSError:
                return True
    return False


def _paths_with_symlink_or_reparse_escape(worktree_dir: Path, paths: Iterable[str]) -> set[str]:
    unique_raw = list(dict.fromkeys(paths))
    if not unique_raw:
        return set()
    wt_resolved = worktree_dir.resolve()
    escapes: set[str] = set()
    norm_to_originals: dict[str, list[str]] = {}
    for rel_path in unique_raw:
        clean = rel_path.replace("\\", "/").removeprefix("./").rstrip("/")
        norm = Path(clean)
        if not clean or norm.is_absolute() or norm.anchor or ".." in norm.parts:
            escapes.add(rel_path)
            continue
        if _fs_has_symlink_or_reparse_escape(wt_resolved, norm):
            escapes.add(rel_path)
            continue
        norm_to_originals.setdefault(norm.as_posix(), []).append(rel_path)
    if norm_to_originals:
        for rel_posix in _git_symlink_escapes_batch(worktree_dir, wt_resolved, norm_to_originals):
            escapes.update(norm_to_originals.get(rel_posix, ()))
    return escapes


def _has_symlink_or_reparse_escape(worktree_dir: Path, rel_path: str) -> bool:
    return bool(_paths_with_symlink_or_reparse_escape(worktree_dir, (rel_path,)))


def _remove_with_retry(op: Callable[[], None], path: Path) -> None:
    try:
        op()
        return
    except PermissionError as exc:
        try:
            os.chmod(path, stat.S_IWRITE)
        except OSError:
            pass
        delays = (0.02, 0.05, 0.1, 0.2) if (
            sys.platform == "win32" and getattr(exc, "winerror", None) in (5, 32)
        ) else ()
        try:
            op()
            return
        except PermissionError as retry_exc:
            if not delays or getattr(retry_exc, "winerror", None) not in (5, 32):
                raise
            last_exc: PermissionError = retry_exc
        for delay in delays:
            time.sleep(delay)
            try:
                os.chmod(path, stat.S_IWRITE)
            except OSError:
                pass
            try:
                op()
                return
            except PermissionError as retry_exc:
                if getattr(retry_exc, "winerror", None) not in (5, 32):
                    raise
                last_exc = retry_exc
        raise last_exc


def _safe_remove_entry(path: Path) -> None:
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return
    if _is_link_or_reparse(path):
        if sys.platform == "win32" and (stat.S_ISDIR(st.st_mode) or getattr(st, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT):
            try:
                os.rmdir(path)
                return
            except OSError:
                pass
        try:
            path.unlink(missing_ok=True)
        except OSError:
            os.rmdir(path)
        return
    if stat.S_ISDIR(st.st_mode):
        with os.scandir(path) as it:
            entries = list(it)
        for entry in entries:
            _safe_remove_entry(Path(entry.path))
        _remove_with_retry(lambda: os.rmdir(path), path)
        return
    _remove_with_retry(lambda: path.unlink(missing_ok=True), path)


def _needs_worktree_prune(repo: Path) -> bool:
    common = _resolve_common_dir_fast(repo)
    if common is None:
        return True
    wt_admin = common / "worktrees"
    try:
        if not os.path.lexists(wt_admin):
            return False
        if _is_link_or_reparse(wt_admin) or not wt_admin.is_dir():
            return True
        with os.scandir(wt_admin) as it:
            for entry in it:
                entry_path = Path(entry.path)
                if _is_link_or_reparse(entry_path) or not entry.is_dir(follow_symlinks=False):
                    return True
                gitdir_file = entry_path / "gitdir"
                if _is_link_or_reparse(gitdir_file) or not gitdir_file.is_file():
                    return True
                raw = gitdir_file.read_text(encoding="utf-8").strip()
                if not raw:
                    return True
                target = Path(raw)
                if not target.is_absolute():
                    target = entry_path / target
                if not os.path.lexists(target):
                    return True
    except (OSError, UnicodeError):
        return True
    return False


def create_worktree(
    repo: Path,
    worktree_dir: Path,
    branch_name: str | None,
    start_point: str,
    *,
    worktree_settings: WorktreeSettings | None = None,
) -> Path:
    """Create a branch worktree, or a detached checkout when branch_name is None."""
    if worktree_dir.absolute() != worktree_dir.resolve() or _is_link_or_reparse(worktree_dir):
        raise GitError(f"Refusing redirected worktree path '{worktree_dir}'")
    if worktree_dir.exists() and (not worktree_dir.is_dir() or any(worktree_dir.iterdir())):
        if branch_name is None:
            raise GitError(f"Detached worktree destination is occupied: '{worktree_dir}'")
        remove_worktree(repo, worktree_dir, expected_branch=branch_name, force=True, worktree_settings=worktree_settings)

    worktree_dir.parent.mkdir(parents=True, exist_ok=True)
    if branch_name is None:
        start_sha = resolve_ref_sha(repo, start_point)
        # The temporary checkout is prepared without repository checkout hooks or shared dependencies.
        _run_git(repo, [
            "-c", f"core.hooksPath={os.devnull}", "worktree", "add", "--detach", "--", str(worktree_dir), start_sha,
        ])
        return worktree_dir

    if _needs_worktree_prune(repo):
        _run_git(repo, ["worktree", "prune"], check=False)
    start_sha = resolve_ref_sha(repo, start_point)
    # Reset stale branch left behind by a crashed run to start_point (-B refuses if checked out elsewhere).
    _run_git(repo, ["worktree", "add", "-B", branch_name, "--", str(worktree_dir), start_sha])
    apply_worktree_presets(repo, worktree_dir, worktree_settings, include_copy_files=True)
    return worktree_dir


def create_takeover_worktree(
    repo: Path,
    worktree_dir: Path,
    branch_name: str,
    *,
    worktree_settings: WorktreeSettings | None = None,
) -> Path:
    """Check out an existing branch without replacing a checkout or moving a ref."""
    if worktree_dir.absolute() != worktree_dir.resolve() or _is_link_or_reparse(worktree_dir):
        raise GitError(f"Refusing redirected worktree path '{worktree_dir}'")
    worktree_dir.parent.mkdir(parents=True, exist_ok=True)
    _run_git(repo, ["worktree", "add", "--", str(worktree_dir), branch_name])
    apply_worktree_presets(repo, worktree_dir, worktree_settings, include_copy_files=True)
    return worktree_dir


def remove_worktree(repo: Path, worktree_dir: Path, branch_name: str | None = None,
                    *, expected_branch: str | None = None, allow_detached: bool = False,
                    force: bool | None = None, discard_untracked_artifacts: bool = False,
                    worktree_settings: WorktreeSettings | None = None) -> None:
    """Remove a linked checkout. Guarded removal retaining its branch defaults to Git's clean check."""
    if force is None:
        force = branch_name is not None or expected_branch is None or allow_detached
    worktree_dir = worktree_dir.absolute()
    if worktree_dir != worktree_dir.resolve() or _is_link_or_reparse(worktree_dir):
        raise GitError(f"Refusing redirected worktree path '{worktree_dir}'")
    records = _list_worktree_records(repo)
    # Git lists the main worktree first. Only a registered linked checkout is disposable.
    expected = expected_branch or branch_name
    for path, *fields in records[1:]:
        if path.startswith("worktree ") and Path(path[9:]) == worktree_dir:
            if expected and f"branch refs/heads/{expected}" not in fields and not (allow_detached and "detached" in fields):
                raise GitError(f"Worktree '{worktree_dir}' is not on expected branch '{expected}'")
            if any(field == "locked" or field.startswith("locked ") for field in fields):
                raise GitError(f"Worktree '{worktree_dir}' is locked")
            break
    else:
        if not worktree_dir.exists():
            return
        raise GitError(f"Refusing to remove unowned worktree directory '{worktree_dir}'")
    meta = _load_preset_meta(worktree_dir)
    mounted_dirs, _, _ = _inspect_worktree_presets(worktree_dir, meta=meta, include_copy_files=False)
    shared = worktree_dir / "web" / "node_modules"
    try:
        legacy_mount = _is_link_or_reparse(shared) and shared.resolve() == (repo / "web" / "node_modules").resolve()
    except OSError:
        legacy_mount = False
    shared_mount = bool(mounted_dirs) or legacy_mount
    if (force or shared_mount) and worktree_dir.is_dir():
        _detach_shared_dirs(worktree_dir, meta["shared_dirs"], worktree_settings)
    try:
        if discard_untracked_artifacts and not force and worktree_dir.is_dir():
            _discard_untracked_worktree_artifacts(worktree_dir)
        flags = ["--force"] if force else []
        _run_git(repo, ["worktree", "remove", *flags, "--", str(worktree_dir)])
    except (GitError, OSError) as exc:
        if shared_mount and worktree_dir.is_dir():
            apply_worktree_presets(repo, worktree_dir, worktree_settings, include_copy_files=False)
        if isinstance(exc, GitError) and not force and "contains modified or untracked files" in str(exc):
            raise WorktreeDirtyError(str(exc)) from exc
        raise
    if branch_name:
        _run_git(repo, ["branch", "-D", branch_name], check=False)


_EPHEMERAL_DIR_NAMES = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".vite"}
)


def _is_ephemeral_artifact(rel_path: str) -> bool:
    norm = rel_path.removeprefix("./").rstrip("/")
    if norm == ".baton" or norm.startswith(".baton/"):
        return True
    if norm == "web/dist" or norm.startswith("web/dist/"):
        return True
    parts = norm.split("/")
    if any(part in _EPHEMERAL_DIR_NAMES for part in parts):
        return True
    return norm.endswith((".pyc", ".pyo"))


def _scan_worktree_link_escapes(worktree_dir: Path, *, mounted_dirs: set[str] | None = None) -> set[str]:
    wt_resolved = worktree_dir.resolve()
    exempt = (
        _inspect_worktree_presets(worktree_dir, include_copy_files=False)[0]
        if mounted_dirs is None
        else mounted_dirs
    )
    candidates: list[str] = []
    stack: list[tuple[Path, str]] = [(wt_resolved, "")]
    while stack:
        current_dir, prefix = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if not prefix and name == ".git":
                continue
            rel = f"{prefix}/{name}" if prefix else name
            if _is_ephemeral_artifact(rel) or _is_preset_shared_path(rel, exempt):
                continue
            entry_path = Path(entry.path)
            if _is_link_or_reparse(entry_path):
                candidates.append(rel)
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((entry_path, rel))
            except OSError:
                continue
    return _paths_with_symlink_or_reparse_escape(worktree_dir, candidates)


def list_changed_files(worktree_dir: Path, base_ref: str = "HEAD") -> list[str]:
    """Return all modified, staged, or untracked relative POSIX paths inside a worktree."""
    return _list_changed_files(worktree_dir, base_ref, _inspect_worktree_presets(worktree_dir))


def _list_changed_files(
    worktree_dir: Path, base_ref: str, presets: tuple[set[str], set[str], set[str]],
) -> list[str]:
    mounted_dirs, unmodified_copies, modified_copies = presets
    base = _audit_base(worktree_dir, base_ref)
    diff = ["diff", "--no-renames", "--name-only", "-z"]
    files = {f.rstrip("/") for f in _git_paths(worktree_dir, [*diff, base, "--"])}
    files.update(f.rstrip("/") for f in _git_paths(worktree_dir, [*diff, "--cached", base, "--"]))
    for entry in _git_paths(worktree_dir, ["status", "--porcelain", "-uall", "--no-renames", "-z"]):
        if entry.startswith("?? "):
            files.add(entry[3:].rstrip("/"))
    files.update(_scan_worktree_link_escapes(worktree_dir, mounted_dirs=mounted_dirs))
    files.update(modified_copies)
    unmodified_keys = _preset_keys(unmodified_copies)
    return sorted(
        f for f in files
        if f and not _is_ephemeral_artifact(f)
        and not _is_preset_shared_path(f, mounted_dirs)
        and _preset_key(f) not in unmodified_keys
    )


def _worktree_status(worktree_dir: Path) -> list[str]:
    return _git_paths(worktree_dir, ["--no-optional-locks", "status", "--porcelain", "-uall", "--no-renames", "-z"])


def _is_untracked_worktree_artifact(worktree_dir: Path, entry: str) -> bool:
    path = entry[3:].rstrip("/")
    # A directory entry can identify an embedded Git repository. Keep it for the user.
    return entry.startswith("?? ") and _is_ephemeral_artifact(path) and (
        not entry.endswith("/") or _is_link_or_reparse(worktree_dir / path)
    )


def _discard_untracked_worktree_artifacts(worktree_dir: Path) -> None:
    """Unlink generated entries and unmodified preset copies before Git checks the checkout for removal."""
    meta = _load_preset_meta(worktree_dir)
    _, unmodified_copies, _ = _inspect_worktree_presets(worktree_dir, meta=meta)
    unmodified_keys = _preset_keys(unmodified_copies)
    for entry in _worktree_status(worktree_dir):
        rel = entry[3:].rstrip("/")
        if not (_is_untracked_worktree_artifact(worktree_dir, entry) or (entry.startswith("?? ") and _preset_key(rel) in unmodified_keys)):
            continue
        path = worktree_dir / rel
        if not path.is_relative_to(worktree_dir) or path.parent.resolve() != path.parent:
            continue
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        if sys.platform == "win32" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT:
            path.rmdir()
        elif not stat.S_ISDIR(info.st_mode):
            path.unlink(missing_ok=True)
    for rel_dir in sorted(meta["created_dirs"], key=lambda d: -d.count("/")):
        dir_path = worktree_dir / rel_dir
        try:
            if dir_path.is_dir() and not _is_link_or_reparse(dir_path):
                dir_path.rmdir()
        except OSError:
            pass


def list_uncommitted_files(worktree_dir: Path) -> list[str]:
    """Read uncommitted changes and link escapes without refreshing the index."""
    mounted_dirs, unmodified_copies, modified_copies = _inspect_worktree_presets(worktree_dir)
    unmodified_keys = _preset_keys(unmodified_copies)
    files: set[str] = set()
    for entry in _worktree_status(worktree_dir):
        if _is_untracked_worktree_artifact(worktree_dir, entry):
            continue
        rel = entry[3:].rstrip("/")
        if entry.startswith("?? ") and (_is_preset_shared_path(rel, mounted_dirs) or _preset_key(rel) in unmodified_keys):
            continue
        files.add(rel)
    files.update(_scan_worktree_link_escapes(worktree_dir, mounted_dirs=mounted_dirs))
    files.update(modified_copies)
    return sorted(files)


def _audit_base(worktree_dir: Path, base_ref: str) -> str:
    if base_ref == "HEAD":
        return "HEAD"
    base_sha = resolve_ref_sha(worktree_dir, base_ref)
    dirs = _resolve_git_dirs_fast(worktree_dir)
    if dirs is not None and not os.path.lexists(dirs[1] / "reftable"):
        head_sha, _ = _read_head_live(dirs[0], dirs[1])
        if head_sha == base_sha:
            return base_sha
    return _run_git(worktree_dir, ["merge-base", base_sha, "HEAD"]).stdout.strip()


def _matches_any_glob(rel_path: str, patterns: list[str]) -> bool:
    norm = rel_path
    for raw_pat in patterns:
        pat = raw_pat.replace("\\", "/").removeprefix("./").lstrip("/")
        if fnmatch.fnmatch(norm, pat):
            return True
        # Handle directory prefix globs like "src/repos/**" matching nested files
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        if pat.endswith("/*"):
            prefix = pat[:-2].rstrip("/")
            if norm.startswith(prefix + "/") and "/" not in norm[len(prefix) + 1 :]:
                return True
    return False


def check_path_whitelist(
    worktree_dir: Path,
    allowed_paths: list[str],
    base_ref: str = "HEAD",
) -> WhitelistCheckResult:
    """Enforce physical write-scope guard: reject edits outside allowed_paths, escaping links, and modified presets."""
    presets = _inspect_worktree_presets(worktree_dir)
    mounted_dirs, _, modified_copies = presets
    modified_keys = _preset_keys(modified_copies)
    changed = _list_changed_files(worktree_dir, base_ref, presets)
    link_escapes = _paths_with_symlink_or_reparse_escape(
        worktree_dir, [f for f in changed if not _is_preset_shared_path(f, mounted_dirs)],
    )
    violations = [
        f for f in changed
        if f in link_escapes
        or _preset_key(f) in modified_keys
        or (bool(allowed_paths) and not _matches_any_glob(f, allowed_paths))
    ]
    return WhitelistCheckResult(ok=len(violations) == 0, changed_files=changed, violations=violations)


def revert_disallowed_files(worktree_dir: Path, violations: list[str], base_ref: str = "HEAD") -> None:
    """Restore or delete files that violated the allowed_paths whitelist."""
    meta = _load_preset_meta(worktree_dir)
    preset_copy_keys = _preset_keys(meta["copy_files"])
    if any(_preset_key(v) in preset_copy_keys for v in violations):
        restore_modified_preset_files(worktree_dir)
    remaining = [v for v in violations if _preset_key(v) not in preset_copy_keys]
    if not remaining:
        return
    restore_ref = _audit_base(worktree_dir, base_ref)
    root = worktree_dir.resolve()
    for raw_rel in remaining:
        clean = raw_rel.replace("\\", "/").removeprefix("./").rstrip("/")
        name = Path(clean)
        if not clean or name.is_absolute() or name.anchor or not name.parts or ".." in name.parts:
            raise GitError(f"Cannot safely restore file '{raw_rel}'")

        tracked = _run_git(worktree_dir, ["cat-file", "-e", f"{restore_ref}:{clean}"], check=False).returncode == 0

        # Walk prefix components without traversing through symlinks/junctions or file-blocking-dir conflicts.
        cur = root
        handled_at_prefix = False
        for idx, part in enumerate(name.parts[:-1]):
            cur = cur / part
            prefix_rel = "/".join(name.parts[: idx + 1])
            if _is_link_or_reparse(cur):
                _run_git(worktree_dir, ["--literal-pathspecs", "rm", "-r", "-f", "--cached", "--ignore-unmatch", "--", prefix_rel], check=False)
                _safe_remove_entry(cur)
                if _run_git(worktree_dir, ["cat-file", "-e", f"{restore_ref}:{prefix_rel}"], check=False).returncode == 0:
                    _run_git(worktree_dir, ["--literal-pathspecs", "checkout", restore_ref, "--", prefix_rel])
                handled_at_prefix = True
                break
            try:
                st = os.lstat(cur)
            except (FileNotFoundError, NotADirectoryError):
                break
            if not stat.S_ISDIR(st.st_mode):
                if tracked:
                    # A regular file currently blocks restoring a tracked path underneath this directory.
                    _run_git(worktree_dir, ["--literal-pathspecs", "rm", "-r", "-f", "--cached", "--ignore-unmatch", "--", prefix_rel], check=False)
                    _safe_remove_entry(cur)
                else:
                    # An untracked path inside a restored regular file is already gone from disk.
                    _run_git(worktree_dir, ["--literal-pathspecs", "rm", "-r", "-f", "--cached", "--ignore-unmatch", "--", clean], check=False)
                    handled_at_prefix = True
                break
        if handled_at_prefix:
            continue

        target = root / name
        if not _is_link_or_reparse(target) and target.parent.exists() and target.parent.resolve() != target.parent:
            raise GitError(f"Cannot safely restore file '{raw_rel}'")

        _run_git(worktree_dir, ["--literal-pathspecs", "rm", "-r", "-f", "--cached", "--ignore-unmatch", "--", clean], check=False)
        _safe_remove_entry(target)
        if tracked:
            _run_git(worktree_dir, ["--literal-pathspecs", "checkout", restore_ref, "--", clean])
        else:
            parent = target.parent
            while parent != root and parent.is_relative_to(root):
                try:
                    os.rmdir(parent)
                except OSError:
                    break
                parent = parent.parent


def commit_worktree_changes(worktree_dir: Path, message: str, *, base_ref: str = "HEAD",
                            allowed_paths: list[str] | None = None) -> bool:
    """Commit the in-scope changes and keep runtime and preset files out of the result."""
    meta = _load_preset_meta(worktree_dir)
    mounted_dirs, _, _ = _inspect_worktree_presets(worktree_dir, meta=meta, include_copy_files=False)
    preset_copy_keys = _preset_keys(meta["copy_files"])

    def base_eligible(path: str) -> bool:
        return (
            not _is_ephemeral_artifact(path)
            and not _is_preset_shared_path(path, mounted_dirs)
            and _preset_key(path) not in preset_copy_keys
            and (not allowed_paths or _matches_any_glob(path, allowed_paths))
        )

    diff = ["diff", "--no-renames", "--name-only", "-z"]
    dirty = [
        entry[3:]
        for entry in _git_paths(worktree_dir, ["status", "--porcelain", "-uall", "--no-renames", "-z"])
        if len(entry) > 3 and (
            (entry.startswith("?? ") and not entry.endswith("/"))
            or (not entry.startswith("?? ") and entry[1] != " ")
        )
    ]
    dirty_candidates = sorted({p for p in dirty if base_eligible(p)})
    dirty_escapes = _paths_with_symlink_or_reparse_escape(worktree_dir, dirty_candidates)
    to_stage = [p for p in dirty_candidates if p not in dirty_escapes]
    verified_clean = set(to_stage)
    if to_stage:
        _run_git(worktree_dir, ["add", "-A"], paths=to_stage)
    base = _audit_base(worktree_dir, base_ref)
    staged_all = _git_paths(worktree_dir, [*diff, "--cached", base, "--"])
    staged_unverified = [p for p in staged_all if base_eligible(p) and p not in verified_clean]
    staged_escapes = _paths_with_symlink_or_reparse_escape(worktree_dir, staged_unverified)
    ignored = [p for p in staged_all if not base_eligible(p) or p in staged_escapes]
    if ignored:
        _run_git(worktree_dir, ["reset", "-q", base], paths=ignored)
    staged = (
        staged_all
        if not ignored and base == "HEAD"
        else _git_paths(worktree_dir, ["diff", "--cached", "--name-only", "-z"])
    )
    if not staged:
        return False
    _run_git(worktree_dir, ["commit", "-m", message])
    return True


def get_diff_against(worktree_or_repo: Path, base_ref: str, head_ref: str | None = None, max_chars: int = 40000) -> str:
    """Extract unified git diff for AI review."""
    target = head_ref or "HEAD"
    args = ["diff", f"{base_ref}...{target}", "--"] if head_ref is not None or base_ref != target else ["diff", base_ref, "--"]
    out = _run_git(worktree_or_repo, args, check=False).stdout
    if len(out) > max_chars:
        return out[:max_chars] + f"\n\n... [diff truncated at {max_chars} chars] ..."
    return out


@dataclass(frozen=True)
class MergeFacts:
    intent: MergeIntent
    result_sha: str
    target_sha: str
    target_tree: str


class MergeRecheckRequired(GitError):
    """A detached result must enter a fresh validation and review cycle."""

    def __init__(self, repo: Path, candidate_sha: str) -> None:
        self.candidate_sha = candidate_sha
        self.branch = f"baton/recheck/{candidate_sha}"
        ref = f"refs/heads/{self.branch}"
        if not _branch_exists(repo, self.branch):
            _run_git(repo, ["update-ref", "--no-deref", ref, candidate_sha, ""])
        if resolve_ref_sha(repo, ref) != candidate_sha:
            raise GitError("Recheck branch moved")
        super().__init__(f"Revalidate isolated candidate {self.branch} before merging")


def _merge_delta(repo: Path, before: str, after: str) -> bytes:
    # Include both modes and full pre/post object IDs, even for binary files and renames.
    return _run_git_bytes(repo, ["diff", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff",
                                 "-z", before, after, "--"]).stdout


def _check_merge_source(repo: Path, candidate: Candidate, source: str) -> None:
    if (check_sealed_candidate(repo, candidate) != source
            or resolve_ref_sha(repo, source) != candidate.candidate_sha):
        raise GitError("Source branch changed after verification")


@functools.lru_cache(maxsize=4096)
def _check_ref_format(ref: str) -> bool:
    """Validate ``ref`` via ``git check-ref-format`` (pure syntax check, repo-independent)."""
    try:
        proc = subprocess.run(
            [resolve_git_executable(), "check-ref-format", ref],
            env=_sanitized_git_env(),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SEC,
            check=False,
            **_no_window_options(),
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git check-ref-format {ref} timed out after {GIT_TIMEOUT_SEC:g}s") from exc
    return proc.returncode == 0


def _validate_merge_ref_names(source: str, target: str) -> None:
    if not source.startswith("refs/heads/") or not target.startswith("refs/heads/") or source == target:
        raise GitError("Expected distinct local merge branches")
    for ref in (source, target):
        if not _check_ref_format(ref):
            raise GitError(f"git check-ref-format {ref} failed")


def _check_merge_refs(repo: Path, source: str, target: str) -> None:
    _validate_merge_ref_names(source, target)
    seen: set[str] = set()
    res = _run_git(
        repo,
        ["for-each-ref", "--format=%(refname)%00%(symref)", source, target],
        check=False,
    )
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            name, sep, symref = line.partition("\0")
            if sep and name in (source, target):
                seen.add(name)
                if symref:
                    raise GitError("Indirect merge branch")
    for ref in (source, target):
        if ref not in seen and _run_git(repo, ["symbolic-ref", "-q", ref], check=False).returncode == 0:
            raise GitError("Indirect merge branch")


def _require_free_target(repo: Path, target: str) -> None:
    # A source checkout cannot see another worktree's HEAD via symbolic-ref.
    target_field = "branch " + target
    if any(target_field in fields for fields in _list_worktree_records(repo)):
        raise GitError(f"Target branch '{target}' is currently checked out in a worktree")


def prepare_merge_intent(repo: Path, candidate: Candidate, path: MergePath,
                         source_branch: str, target_branch: str) -> MergeIntent:
    """Call in the source checkout under the merge lock. Persist before applying."""
    from .review_repair import MergeIntent

    source, target = f"refs/heads/{source_branch}", f"refs/heads/{target_branch}"
    _check_merge_refs(repo, source, target)
    _require_free_target(repo, target)
    _check_merge_source(repo, candidate, source)
    before = resolve_ref_sha(repo, target)
    _run_git(repo, ["merge-base", "--is-ancestor", candidate.base_sha, before])
    sha = candidate.candidate_sha
    preview = _run_git(repo, ["merge-tree", "--write-tree", "--name-only", "--no-messages",
                              "-z", before, sha], check=False)
    tree, *paths = preview.stdout.rstrip("\0").split("\0")
    if preview.returncode == 1:
        raise MergeConflictError(source_branch, target_branch, paths, reason="requires isolated resolution")
    if preview.returncode:
        raise GitError(f"Cannot preview merge: {preview.stderr.strip()}")
    _check_merge_source(repo, candidate, source)
    if resolve_ref_sha(repo, target) != before:
        raise GitError("Target moved during preview")
    if _merge_delta(repo, candidate.base_sha, sha) != _merge_delta(repo, before, tree):
        isolated = _run_git(repo, ["commit-tree", tree, "-p", before, "-m", "Candidate for recheck"])
        raise MergeRecheckRequired(repo, isolated.stdout.strip())
    return MergeIntent(path, candidate, source, sha, target, before, tree)


def _merge_receipt(intent: MergeIntent) -> str:
    encoded = json.dumps(asdict(intent), sort_keys=True, separators=(",", ":")).encode()
    return "refs/vibebaton/merges/" + hashlib.sha256(encoded).hexdigest()


def merge_pending(repo: Path, intent: MergeIntent) -> bool:
    """Git writes the receipt and the target together. Without a receipt the recorded merge has not happened."""
    return _run_git(repo, ["show-ref", "--verify", "--quiet", _merge_receipt(intent)], check=False).returncode == 1


def release_milestone_branch(repo: Path, branch: str) -> None:
    """An engine that died during the final merge left its checkout on the milestone branch. Give it its own back."""
    for root, *fields in _list_worktree_records(repo):
        checkout = Path(root.removeprefix("worktree "))
        if f"branch refs/heads/{branch}" in fields and checkout.name.startswith("_ms_"):
            if checkout.is_dir():
                _run_git(checkout, ["switch", "--no-guess", f"baton/{checkout.parent.name}/ms-{checkout.name[4:]}"])
            else:  # deleted by hand, but still listed
                _run_git(repo, ["worktree", "prune"])


def read_merge_facts(repo: Path, intent: MergeIntent, *, allow_descendant: bool = False) -> MergeFacts | None:
    """None means still at the original target without a receipt. Ambiguity stops recovery."""
    source, target_ref = intent.source_ref, intent.target_ref
    _validate_merge_ref_names(source, target_ref)
    receipt = _merge_receipt(intent)
    wanted = (source, target_ref, receipt)
    refs: dict[str, tuple[str, str, str, str, str]] = {}
    res = _run_git(
        repo,
        [
            "for-each-ref",
            "--format=%(refname)%00%(symref)%00%(objecttype)%00%(objectname)%00%(tree)%00%(parent)",
            source,
            target_ref,
            receipt,
        ],
        check=False,
    )
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            parts = line.split("\0")
            if len(parts) == 6 and parts[0] in wanted:
                refs[parts[0]] = (parts[1], parts[2], parts[3], parts[4], parts[5])
    for ref in (source, target_ref):
        info = refs.get(ref)
        if info is not None:
            if info[0]:
                raise GitError("Indirect merge branch")
        elif _run_git(repo, ["symbolic-ref", "-q", ref], check=False).returncode == 0:
            raise GitError("Indirect merge branch")
    target_info = refs.get(target_ref)
    if target_info is not None and target_info[1] == "commit":
        target = target_info[2]
    else:
        target = resolve_ref_sha(repo, target_ref)
    receipt_info = refs.get(receipt)
    if receipt_info is None:
        if target == intent.target_before:
            return None
        raise GitError("Merge receipt and current target disagree")
    if receipt_info[1] == "commit":
        result, tree, parents = receipt_info[2], receipt_info[3], receipt_info[4]
    else:
        lines = _run_git(
            repo,
            ["show", "-s", "--format=%H%n%T%n%P", receipt + "^{commit}"],
        ).stdout.splitlines()
        if len(lines) < 2:
            raise GitError("Merge receipt and current target disagree")
        result, tree = lines[0].strip(), lines[1].strip()
        parents = lines[2].strip() if len(lines) > 2 else ""
    if allow_descendant and result != target:
        # Subsequent children and milestone repairs may advance this same target.
        _run_git(repo, ["merge-base", "--is-ancestor", result, target])
    if ((not allow_descendant and target != result) or tree != intent.expected_tree
            or (result != intent.target_before and parents != intent.target_before)):
        raise GitError("Merge receipt and current target disagree")
    return MergeFacts(intent, result, target, tree)


def _pinned_checkout(repo: Path, source: str, sha: str) -> Path | None:
    """Older callers pass the main repo, with the source in a separate checkout."""
    for root, *fields in _list_worktree_records(repo):
        if f"branch {source}" in fields:
            checkout = Path(root.removeprefix("worktree "))
            if (f"HEAD {sha}" not in fields or _repair_dirty(checkout)
                    or _run_git(checkout, ["write-tree"]).stdout.strip()
                    != _run_git(repo, ["rev-parse", sha + "^{tree}"]).stdout.strip()):
                raise GitError("Pinned checkout changed")
            return checkout
    return None


def merge_branch_into(
    repo: Path,
    source_branch: str,
    target_branch: str,
    commit_message: str,
    worktree_root: Path,
    *,
    on_merge_failure: Callable[[Path, subprocess.CompletedProcess[str]], None] | None = None,
    source_sha: str | None = None,
    legacy_scene: bool = False,
    intent: MergeIntent | None = None,
    isolate_at: str | None = None,
    original_source: tuple[str, str] | None = None,
) -> MergeFacts | None:
    """Squash-merge source_branch into target_branch using a temporary detached integration worktree.

    Supply source_sha and a persisted intent from the source checkout for
    recoverable integration. A stale intent must never be silently rebased.
    The optional failure handler can repair a failed squash in the same worktree.
    The handler stages the repaired resolution before returning; target_branch only
    advances via compare-and-swap after validation and commit succeed. Without a
    handler, a conflicted merge raises MergeConflictError after aborting the squash.
    """
    source, target = f"refs/heads/{source_branch}", f"refs/heads/{target_branch}"
    if legacy_scene:
        # Old scene reviews pin the gate commit, even if the reviewer advanced the checkout.
        if (intent is not None or isolate_at is not None or original_source is not None
                or not source_sha or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", source_sha)):
            raise GitError("Legacy scene merge requires only a full gate commit ID")
        _check_merge_refs(repo, source, target)
    elif intent is not None:
        if (source, source_sha, target) != (intent.source_ref, intent.source_sha, intent.target_ref):
            raise GitError("Merge arguments do not match intent")
        if facts := read_merge_facts(repo, intent):
            return facts
        _require_free_target(repo, target)
        _check_merge_source(repo, intent.candidate, source)
    elif source_sha is not None:
        _check_merge_refs(repo, source, target)
        if source_sha != resolve_ref_sha(repo, source):
            raise GitError("Source branch moved")
        checkout = _pinned_checkout(repo, source, source_sha)
    worktree_root = worktree_root.resolve()
    merge_wt = worktree_root / f"_merge_{target_branch.replace('/', '_')}"
    if merge_wt.parent != worktree_root or _is_link_or_reparse(merge_wt) or merge_wt.resolve() != merge_wt:
        raise GitError(f"Invalid merge worktree path for branch '{target_branch}'")
    if intent is None:
        current_sym = _run_git(repo, ["symbolic-ref", "-q", "HEAD"], check=False)
        if current_sym.returncode == 0 and current_sym.stdout.strip() == f"refs/heads/{target_branch}":
            raise GitError(f"Target branch '{target_branch}' is currently checked out in '{repo}'")
    worktree_root.mkdir(parents=True, exist_ok=True)
    while merge_wt.exists():
        try:
            remove_worktree(repo, merge_wt, expected_branch=target_branch, allow_detached=True)
        except (GitError, OSError):  # something still holds this leftover folder, so this merge takes another one
            merge_wt = merge_wt.with_name(merge_wt.name + "_")

    base_head = resolve_ref_sha(repo, f"refs/heads/{target_branch}")
    if isolate_at is not None and (not source_sha or base_head != isolate_at):
        raise GitError("Conflict target changed before isolation")
    if intent is not None and base_head != intent.target_before:
        raise GitError("Target changed after preview")
    # -ff: Git may still list a leftover folder that is gone.
    _run_git(repo, ["worktree", "add", "-ff", "--detach", "--", str(merge_wt), base_head])
    try:
        merge_args = ["merge", "--squash"]
        if on_merge_failure is None or source_sha is not None:
            # Keep conflicted paths visible when rerere would stage its recorded resolution.
            merge_args.append("--no-rerere-autoupdate")
        merge_args += ["--", source_sha if source_sha is not None else f"refs/heads/{source_branch}"]
        merge_res = _run_git(merge_wt, merge_args, check=False)
        if merge_res.returncode != 0:
            if on_merge_failure is None:
                conflicted = sorted(set(_git_paths(
                    merge_wt, ["diff", "--name-only", "--diff-filter=U", "-z"],
                )))
                _run_git(merge_wt, ["merge", "--abort"], check=False)
                if conflicted:
                    raise MergeConflictError(source_branch, target_branch, conflicted)
                raise GitError(
                    f"Merge conflict merging '{source_branch}' into '{target_branch}': "
                    f"{merge_res.stderr.strip() or merge_res.stdout.strip()}"
                )
            on_merge_failure(merge_wt, merge_res)

        if resolve_ref_sha(merge_wt, "HEAD") != base_head:
            raise GitError(f"Merge worktree HEAD moved unexpectedly while merging into '{target_branch}'")
        staged_all = _git_paths(merge_wt, ["diff", "--cached", "--name-only", "-z", base_head, "--"])
        ephemeral = [p for p in staged_all if _is_ephemeral_artifact(p)]
        if ephemeral:
            _run_git(merge_wt, ["reset", "-q", base_head], paths=ephemeral)
            staged = _git_paths(merge_wt, ["diff", "--cached", "--name-only", "-z", base_head, "--"])
        else:
            staged = staged_all
        staged_escapes = _paths_with_symlink_or_reparse_escape(merge_wt, staged)
        for path in staged:
            if path in staged_escapes:
                raise GitError(f"Refusing to commit unsafe symlink or reparse path '{path}'")
        new_head = base_head
        if staged:
            _run_git(merge_wt, ["commit", "-m", commit_message])
            if source_sha is None or legacy_scene:
                new_head = resolve_ref_sha(merge_wt, "HEAD")
        if source_sha is None or legacy_scene:
            if staged:
                _run_git(repo, ["update-ref", "--no-deref", target, new_head, base_head])
            return None

        head_lines = _run_git(merge_wt, ["show", "-s", "--format=%H%n%T%n%P", "HEAD"]).stdout.splitlines()
        if len(head_lines) < 2:
            raise GitError("Integration checkout changed during commit")
        if staged:
            new_head = head_lines[0].strip()
        tree = head_lines[1].strip()
        parents = head_lines[2].strip() if len(head_lines) > 2 else ""
        if (_repair_dirty(merge_wt) or _run_git(merge_wt, ["write-tree"]).stdout.strip() != tree
                or (staged and parents != base_head)):
            raise GitError("Integration checkout changed during commit")
        if intent is not None:
            baseline = intent.candidate.base_sha
            _run_git(repo, ["merge-base", "--is-ancestor", baseline, base_head])
            _check_merge_source(repo, intent.candidate, source)
        else:
            if _pinned_checkout(repo, source, source_sha) != checkout:
                raise GitError("Pinned checkout moved")
            baseline = _run_git(repo, ["merge-base", base_head, source_sha]).stdout.strip()
        if (isolate_at is not None or merge_res.returncode or _merge_delta(repo, baseline, source_sha) != _merge_delta(repo, base_head, tree)):
            raise MergeRecheckRequired(repo, new_head)
        commands = [f"verify {source} {source_sha}", f"update {target} {new_head} {base_head}"]
        if original_source:
            ref, sha = original_source
            _check_merge_refs(repo, ref, target)
            if resolve_ref_sha(repo, ref) != sha:
                raise GitError("Original source moved during recheck")
            commands.append(f"verify {ref} {sha}")
        if intent is not None:
            if tree != intent.expected_tree:
                raise GitError("Squash result differs from merge intent")
            commands.append(f"create {_merge_receipt(intent)} {new_head}")
        _require_free_target(repo, target)
        _run_git_bytes(repo, ["update-ref", "--stdin", "--no-deref"],
                       input_bytes=("\n".join(commands) + "\n").encode())
        return read_merge_facts(repo, intent) if intent is not None else None
    finally:
        # Best effort: the target may already have advanced, and the next merge retries this cleanup.
        try:
            remove_worktree(repo, merge_wt, expected_branch=target_branch, allow_detached=True)
        except (GitError, OSError) as exc:
            _LOGGER.warning("Could not remove merge worktree %s: %s", merge_wt, exc)


def _git_paths(worktree_dir: Path, args: list[str]) -> list[str]:
    """Parse the NUL-delimited paths returned by Git's -z option."""
    return [path for path in _run_git(worktree_dir, args).stdout.split("\0") if path]


def has_conflict_markers(worktree_dir: Path, files: Iterable[str] | None = None) -> list[str]:
    """Find Git conflict markers in the given relative paths or in changed and untracked files."""
    if files is None:
        files = _git_paths(worktree_dir, ["diff", "--name-only", "-z", "HEAD"])
        files += _git_paths(worktree_dir, ["ls-files", "--others", "--exclude-standard", "-z"])

    worktree_dir = worktree_dir.resolve()
    candidates = [
        name for raw_file in sorted({Path(file).as_posix() for file in files})
        if not ((name := raw_file.removeprefix("./")) == ".baton" or name.startswith(".baton/"))
    ]
    escapes = _paths_with_symlink_or_reparse_escape(worktree_dir, candidates)
    flagged: list[str] = []
    for name in candidates:
        if name in escapes:
            flagged.append(name)
            continue
        relative = Path(name)
        path = worktree_dir / relative
        if _is_link_or_reparse(path) or not path.is_file() or not path.resolve().is_relative_to(worktree_dir):
            continue
        with path.open("rb") as stream:
            prefix = stream.read(8192)
            if b"\0" in prefix:
                continue
            content = prefix + stream.read()
        try:
            lines = content.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        if any(line == "=======" or line.startswith(("<<<<<<< ", ">>>>>>> ")) for line in lines):
            flagged.append(name)
    return flagged


_CONFLICT_EXCERPT_CHARS = 4000


def _conflict_excerpt(text: str) -> str:
    excerpt = text[:_CONFLICT_EXCERPT_CHARS]
    if "\0" in excerpt:
        return "[binary content]"
    if len(text) > _CONFLICT_EXCERPT_CHARS:
        return excerpt + "\n[truncated]"
    return excerpt


def _build_conflict_context(worktree_dir: Path, conflicted_files: list[str]) -> str:
    escapes = _paths_with_symlink_or_reparse_escape(worktree_dir, conflicted_files)
    sections: list[str] = []
    for file in conflicted_files:
        if file in escapes:
            raise GitError(f"Unsafe symlink or reparse path in conflict '{file}'")
        sections.append(f"File: {file}")
        for stage, label in enumerate(("base", "ours", "theirs"), start=1):
            result = _run_git(worktree_dir, ["show", f":{stage}:{file}"], check=False)
            excerpt = _conflict_excerpt(result.stdout) if result.returncode == 0 else "[missing]"
            sections.append(f"{label} (stage {stage})\n{excerpt}")
        path = worktree_dir / file
        working_copy = "[missing]"
        if not _is_link_or_reparse(path) and path.is_file():
            with path.open(encoding="utf-8", errors="replace") as stream:
                working_copy = _conflict_excerpt(stream.read(_CONFLICT_EXCERPT_CHARS + 1))
        sections.append(f"working copy\n{working_copy}")
    return "\n\n".join(sections)


class _SquashMerge(Protocol):
    def __call__(
        self,
        repo: Path,
        source_branch: str,
        target_branch: str,
        commit_message: str,
        worktree_root: Path,
        *,
        on_merge_failure: Callable[[Path, subprocess.CompletedProcess[str]], None],
    ) -> None: ...


def merge_branch_with_resolver(
    repo: Path,
    source_branch: str,
    target_branch: str,
    commit_message: str,
    worktree_root: Path,
    *,
    resolver: Callable[[Path, list[str], str], bool] | None = None,
    gate_checker: Callable[[Path], bool] | None = None,
    max_attempts: int = 1,
    squash_merge: _SquashMerge = merge_branch_into,
    worktree_settings: WorktreeSettings | None = None,
    cancel_event: threading.Event | None = None,
) -> MergeResult:
    """Squash-merge in an isolated worktree, with bounded conflict resolution retries.

    The resolver edits the worktree and returns True when its resolution is ready.
    Each attempt receives the original conflict context. The optional gate checks
    the staged resolution before the target branch advances.
    """
    conflicted: list[str] = []

    def _abort_if_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise MergeConflictError(source_branch, target_branch, conflicted, reason="merge cancelled")

    def handle_failed_merge(merge_wt: Path, merge: subprocess.CompletedProcess[str]) -> None:
        nonlocal conflicted
        unmerged_paths = ["diff", "--name-only", "--diff-filter=U", "-z"]
        conflicted = sorted(set(_git_paths(merge_wt, unmerged_paths)))
        if not conflicted:
            reason = merge.stderr.strip() or merge.stdout.strip()
            raise MergeConflictError(source_branch, target_branch, conflicted, reason=reason)
        if resolver is None:
            raise MergeConflictError(source_branch, target_branch, conflicted)
        _abort_if_cancelled()

        base_head = resolve_ref_sha(merge_wt, "HEAD")
        pre_staged = set(_git_paths(merge_wt, ["diff", "--cached", "--name-only", "-z", base_head, "--"]))
        allowed_staged = {p for p in (pre_staged | set(conflicted)) if not _is_ephemeral_artifact(p)}

        try:
            context = _build_conflict_context(merge_wt, conflicted)
        except GitError as exc:
            raise MergeConflictError(source_branch, target_branch, conflicted, reason=str(exc)) from exc

        for _ in range(max_attempts):
            _abort_if_cancelled()
            try:
                resolved = resolver(merge_wt, conflicted.copy(), context)
            except Exception as exc:
                raise MergeConflictError(source_branch, target_branch, conflicted, reason="resolver failed") from exc
            _abort_if_cancelled()

            if resolve_ref_sha(merge_wt, "HEAD") != base_head:
                raise MergeConflictError(source_branch, target_branch, conflicted, reason="resolver moved HEAD")
            if resolve_ref_sha(repo, f"refs/heads/{target_branch}") != base_head:
                raise MergeConflictError(source_branch, target_branch, conflicted, reason="target branch moved during resolution")

            staged_now = _git_paths(merge_wt, ["diff", "--cached", "--name-only", "-z", base_head, "--"])
            ephemeral_staged = [p for p in staged_now if _is_ephemeral_artifact(p)]
            if ephemeral_staged:
                _run_git(merge_wt, ["reset", "-q", base_head], paths=ephemeral_staged)

            # A deletion staged on a previous attempt may now be absent from the index and disk.
            indexed = set(_git_paths(merge_wt, ["--literal-pathspecs", "ls-files", "-z", "--", *conflicted]))
            to_stage = [
                file for file in conflicted
                if not _is_ephemeral_artifact(file) and (file in indexed or os.path.lexists(merge_wt / file))
            ]
            to_stage_escapes = _paths_with_symlink_or_reparse_escape(merge_wt, to_stage)
            for file in to_stage:
                if file in to_stage_escapes:
                    raise MergeConflictError(
                        source_branch, target_branch, conflicted, reason=f"unsafe symlink or reparse path '{file}'"
                    )
            if to_stage:
                _run_git(merge_wt, ["--literal-pathspecs", "add", "-A", "--", *to_stage])

            staged_after = set(_git_paths(merge_wt, ["diff", "--cached", "--name-only", "-z", base_head, "--"]))
            ephemeral_after = [p for p in staged_after if _is_ephemeral_artifact(p)]
            if ephemeral_after:
                _run_git(merge_wt, ["reset", "-q", base_head], paths=ephemeral_after)
                staged_after.difference_update(ephemeral_after)

            unauthorized = sorted(staged_after - allowed_staged)
            if unauthorized:
                raise MergeConflictError(
                    source_branch, target_branch, conflicted,
                    reason=f"resolver staged unauthorized files: {', '.join(unauthorized)}",
                )
            post_paths = sorted(staged_after) + list(_scan_worktree_link_escapes(merge_wt))
            post_escapes = _paths_with_symlink_or_reparse_escape(merge_wt, post_paths)
            for path in post_paths:
                if path in post_escapes:
                    raise MergeConflictError(
                        source_branch, target_branch, conflicted,
                        reason=f"unsafe symlink or reparse path '{path}'",
                    )

            markers = has_conflict_markers(merge_wt, conflicted)
            unmerged = _git_paths(merge_wt, unmerged_paths)
            if resolved and not markers and not unmerged:
                break
        else:
            raise MergeConflictError(source_branch, target_branch, conflicted, reason="resolution attempts exhausted")

        if gate_checker is not None:
            _abort_if_cancelled()
            resolved_tree = _run_git(merge_wt, ["write-tree"]).stdout.strip()
            # Recreate the disposable checkout from the staged tree. Even ignored files or an
            # unstaged edit left by the resolver could otherwise change the gate's result.
            remove_worktree(
                repo, merge_wt, expected_branch=target_branch, allow_detached=True,
                worktree_settings=worktree_settings,
            )
            create_worktree(repo, merge_wt, None, base_head, worktree_settings=worktree_settings)
            _run_git(merge_wt, ["read-tree", "--reset", "-u", resolved_tree])
            try:
                apply_worktree_presets(repo, merge_wt, worktree_settings, include_copy_files=True)
                _abort_if_cancelled()
                passed = gate_checker(merge_wt)
            except Exception as exc:
                raise MergeConflictError(source_branch, target_branch, conflicted, reason="gate checker failed") from exc
            finally:
                detach_worktree_presets(merge_wt, worktree_settings)
            _abort_if_cancelled()
            if not passed:
                raise MergeConflictError(source_branch, target_branch, conflicted, reason="gate rejected resolution")
            if (resolve_ref_sha(merge_wt, "HEAD") != base_head
                    or _run_git(merge_wt, ["write-tree"]).stdout.strip() != resolved_tree):
                raise MergeConflictError(source_branch, target_branch, conflicted, reason="gate changed staged resolution")
        _abort_if_cancelled()

    squash_merge(repo, source_branch, target_branch, commit_message, worktree_root, on_merge_failure=handle_failed_merge)
    return {"merged": True, "conflicts": conflicted, "resolved_by_ai": bool(conflicted)}


def _repair_tree(
    repo: Path,
    candidate: Candidate,
    *,
    verified_tree: str | None = None,
    common_dir: Path | None = None,
) -> str:
    """Only immutable full object names may enter a repair comparison."""
    for sha in (candidate.base_sha, candidate.candidate_sha, candidate.tree_sha):
        if not _FULL_SHA_RE.fullmatch(sha):
            raise GitError("Invalid repair object name")
    common = common_dir if common_dir is not None else _resolve_common_dir_fast(repo)
    cached = common is not None and _is_verified_ancestry(
        common, candidate.base_sha, candidate.candidate_sha, candidate.tree_sha,
    )
    if cached:
        if verified_tree is not None and verified_tree != candidate.tree_sha:
            raise GitError("Repair candidate tree mismatch")
        return candidate.tree_sha
    tree = (
        verified_tree
        if verified_tree is not None
        else _run_git(repo, ["rev-parse", "--verify", candidate.candidate_sha + "^{commit}^{tree}"]).stdout.strip()
    )
    if tree != candidate.tree_sha:
        raise GitError("Repair candidate tree mismatch")
    _run_git(repo, ["merge-base", "--is-ancestor", candidate.base_sha, candidate.candidate_sha])
    if common is not None:
        _record_verified_ancestry(common, candidate.base_sha, candidate.candidate_sha, candidate.tree_sha)
        _record_verified_commit(common, candidate.base_sha)
        _record_verified_commit(common, candidate.candidate_sha)
    return tree


def delivery_paths(repo: Path, candidate: Candidate) -> tuple[str, ...]:
    """Cumulative delivery, including both rename endpoints, for outer fallback only."""
    _repair_tree(repo, candidate)
    return tuple(_git_paths(repo, ["diff", "--no-renames", "--name-only", "-z",
                                   candidate.base_sha, candidate.candidate_sha, "--"]))


def _guard_repair_paths(
    repo: Path,
    paths: Iterable[str],
    tree: str,
    *,
    _tree_paths: tuple[str, ...] | None = None,
) -> tuple[str, ...] | None:
    from .review_repair import _path
    from .schemas import SchemaValidationError

    meta = _load_preset_meta(repo)
    protected = tuple(p.casefold() for p in (*meta["shared_dirs"], *meta["copy_files"]))
    names: dict[str, str] = {}
    for path in paths:
        try:
            folded = _path(path, "repair").casefold()
        except SchemaValidationError as exc:
            raise GitError(f"Invalid repair path: {path!r}") from exc
        if _is_ephemeral_artifact(folded) or any(
            folded == p or folded.startswith(p + "/") for p in protected
        ):
            raise GitError(f"Protected repair path: {path}")
        current = repo
        for part in path.split("/"):
            current /= part
            prefix = current.relative_to(repo).as_posix()
            if names.setdefault(prefix.casefold(), prefix) != prefix:
                raise GitError(f"Ambiguous repair path: {prefix}")
            if _is_link_or_reparse(current):
                raise GitError(f"Repair link or reparse point: {prefix}")
            if current.exists() and current.resolve().name != part:
                raise GitError(f"Non-canonical repair name: {prefix}")
            if current.exists() and current != repo / path and not current.is_dir():
                raise GitError(f"Invalid repair parent: {prefix}")
        if current.is_dir():
            raise GitError(f"Expected repair file: {path}")
    if not names:
        return _tree_paths
    # Also compare against unchanged siblings and deleted names on case-sensitive hosts.
    tracked_paths = (
        _tree_paths
        if _tree_paths is not None
        else tuple(_git_paths(repo, ["ls-tree", "-r", "-t", "--name-only", "-z", tree]))
    )
    for tracked in tracked_paths:
        if names.get(tracked.casefold(), tracked) != tracked:
            raise GitError(f"Case collision with {tracked}")
    return tracked_paths


def repair_checkout(repo: Path) -> tuple[Path, Path]:
    if not _is_link_or_reparse(repo):
        dirs = _resolve_git_dirs_fast(repo)
        if dirs is not None:
            git_dir, common = dirs
            return common, git_dir
    top, common, git_dir = _run_git(repo, [
        "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir", "--git-dir",
    ]).stdout.splitlines()
    if Path(top).resolve() != repo.resolve():
        raise GitError("Expected repair worktree root")
    return Path(common).resolve(), Path(git_dir).resolve()


def require_repair_worktree(repo: Path, workdir: Path) -> None:
    common, primary = repair_checkout(repo)
    other, linked = repair_checkout(workdir)
    if (common != other or linked in (primary, common) or linked.parent != common / "worktrees"
            or not (workdir / ".git").is_file()
            or _is_link_or_reparse(workdir / ".git")
            or Path((linked / "gitdir").read_text("utf8").strip()).resolve() != (workdir / ".git").resolve()):
        raise GitError("Expected independent linked repair worktree")


def _read_verified_head_tree_fast(repo: Path, expected_tree: str) -> tuple[str, str] | None:
    if not _FULL_SHA_RE.fullmatch(expected_tree) or _is_link_or_reparse(repo):
        return None
    dirs = _resolve_git_dirs_fast(repo)
    if dirs is None or os.path.lexists(dirs[1] / "reftable"):
        return None
    live_head_sha, live_attachment = _read_head_live(dirs[0], dirs[1])
    if live_head_sha is None or live_attachment is None:
        return None
    norm_common = os.path.normcase(str(dirs[1]))
    with _VERIFIED_ANCESTRY_LOCK:
        matched = any(
            c == norm_common and cand == live_head_sha and tree == expected_tree
            for c, _, cand, tree in _VERIFIED_ANCESTRY
        )
    if not matched:
        return None
    return expected_tree, live_attachment


def _check_sealed_candidate_checkout(repo: Path, candidate: Candidate) -> tuple[str, Path, Path]:
    """Return ``(attachment, common_dir, git_dir)`` for a verified sealed candidate."""
    valid_shas = all(_FULL_SHA_RE.fullmatch(sha) for sha in (
        candidate.base_sha, candidate.candidate_sha, candidate.tree_sha,
    ))
    common: Path
    git_dir: Path
    tree: str
    head_sha: str | None = None
    attachment: str | None = None
    fast_matched = False
    if valid_shas and not _is_link_or_reparse(repo):
        dirs = _resolve_git_dirs_fast(repo)
        if (
            dirs is not None
            and not os.path.lexists(dirs[1] / "reftable")
            and _is_verified_ancestry(dirs[1], candidate.base_sha, candidate.candidate_sha, candidate.tree_sha)
        ):
            live_head_sha, live_attachment = _read_head_live(dirs[0], dirs[1])
            if live_head_sha == candidate.candidate_sha and live_attachment is not None:
                git_dir, common = dirs
                tree = candidate.tree_sha
                head_sha = live_head_sha
                attachment = live_attachment
                fast_matched = True
    if not fast_matched:
        if valid_shas:
            res = _run_git(repo, [
                "rev-parse", "--path-format=absolute",
                "--show-toplevel", "--git-common-dir", "--git-dir",
                candidate.candidate_sha + "^{commit}^{tree}",
                "HEAD^{commit}", "--symbolic-full-name", "HEAD",
            ], check=False)
            lines = res.stdout.splitlines() if res.returncode == 0 else []
            if len(lines) == 6:
                top, common_raw, git_dir_raw, tree, head_sha, attachment = lines
                if Path(top).resolve() != repo.resolve():
                    raise GitError("Expected repair worktree root")
                if tree != candidate.tree_sha:
                    raise GitError("Repair candidate tree mismatch")
                common, git_dir = Path(common_raw).resolve(), Path(git_dir_raw).resolve()
                if not _is_verified_ancestry(common, candidate.base_sha, candidate.candidate_sha, candidate.tree_sha):
                    _run_git(repo, ["merge-base", "--is-ancestor", candidate.base_sha, candidate.candidate_sha])
                    _record_verified_ancestry(common, candidate.base_sha, candidate.candidate_sha, candidate.tree_sha)
                _record_verified_commit(common, candidate.base_sha)
                _record_verified_commit(common, candidate.candidate_sha)
                _record_verified_commit(common, head_sha.strip())
            else:
                common, git_dir = repair_checkout(repo)
                tree = _repair_tree(repo, candidate, common_dir=common)
        else:
            common, git_dir = repair_checkout(repo)
            tree = _repair_tree(repo, candidate, common_dir=common)
    dirty = _repair_dirty(repo)
    if dirty or _run_git(repo, ["write-tree"]).stdout.strip() != tree:
        raise GitError("Candidate changed in HEAD, index or worktree" + (
            f": {', '.join(dirty[:5])}. Files that a build or a check writes belong in .gitignore." if dirty else ""))
    if head_sha is None or attachment is None:
        head_res = _run_git(repo, ["rev-parse", "HEAD^{commit}", "--symbolic-full-name", "HEAD"])
        head_lines = head_res.stdout.splitlines()
        if len(head_lines) != 2 or head_lines[0].strip() != candidate.candidate_sha:
            raise GitError("Candidate changed in HEAD, index or worktree")
        return head_lines[1].strip(), common, git_dir
    if head_sha.strip() != candidate.candidate_sha:
        raise GitError("Candidate changed in HEAD, index or worktree")
    return attachment.strip(), common, git_dir


def check_sealed_candidate(repo: Path, candidate: Candidate) -> str:
    """Return HEAD attachment so callers can catch branch switches at equal SHAs."""
    attachment, _, _ = _check_sealed_candidate_checkout(repo, candidate)
    return attachment


class CandidateRefError(GitError):
    """A candidate ref is missing, moved or no longer usable. Never substitute a branch head."""

    def __init__(self, ref: str, reason: Literal["missing", "moved", "unusable"]) -> None:
        self.ref, self.reason = ref, reason
        super().__init__(f"Candidate ref {reason}: {ref}")


def _read_candidate_ref(repo: Path, ref: str) -> tuple[str | None, str | None]:
    found = _run_git(repo, ["show", "-s", "--format=%H%n%T", ref + "^{commit}"], check=False)
    if found.returncode:
        return None, None
    lines = found.stdout.splitlines()
    if len(lines) < 2:
        return None, None
    return lines[0].strip(), lines[1].strip()


def check_candidate_ref(repo: Path, candidate: Candidate) -> str:
    """Verify the ref, commit, tree and baseline of a registered candidate before any recovery."""
    from .review_repair import candidate_ref, verify_candidate_ref
    from .schemas import SchemaValidationError

    ref = candidate_ref(candidate)
    common = _resolve_common_dir_fast(repo)
    if (
        common is not None
        and not os.path.lexists(common / "reftable")
        and _is_verified_ancestry(common, candidate.base_sha, candidate.candidate_sha, candidate.tree_sha)
        and _read_loose_ref_live(common, ref) == candidate.candidate_sha
    ):
        commit, tree = candidate.candidate_sha, candidate.tree_sha
    else:
        commit, tree = _read_candidate_ref(repo, ref)
    try:
        verify_candidate_ref(candidate, ref, commit_sha=commit, tree_sha=tree)
    except SchemaValidationError as exc:
        raise CandidateRefError(ref, "missing" if commit is None else "moved") from exc
    try:
        _repair_tree(repo, candidate, verified_tree=tree, common_dir=common)
    except GitError as exc:
        raise CandidateRefError(ref, "unusable") from exc
    return ref


def seal_candidate_ref(repo: Path, candidate: Candidate) -> str:
    """Create the candidate ref before any ledger names the candidate. Replays are idempotent."""
    from .review_repair import candidate_ref

    ref = candidate_ref(candidate)
    _repair_tree(repo, candidate)
    # An empty old value makes Git refuse to overwrite an existing ref.
    created = _run_git(repo, ["update-ref", "--no-deref", ref, candidate.candidate_sha, ""], check=False)
    if created.returncode:
        check_candidate_ref(repo, candidate)
    return ref


def release_candidate_ref(repo: Path, candidate: Candidate) -> Literal["released", "missing", "moved"]:
    """Delete exactly this candidate's ref, only while it still holds the expected commit."""
    from .review_repair import candidate_ref

    ref = candidate_ref(candidate)
    if _run_git(repo, ["show-ref", "--verify", "--quiet", ref], check=False).returncode:
        return "missing"
    deleted = _run_git(repo, ["update-ref", "--no-deref", "-d", ref, candidate.candidate_sha], check=False)
    return "moved" if deleted.returncode else "released"


def _candidate_checkout_owned(repo: Path, worktree_dir: Path, branch_name: str,
                              sealed: set[str], *, tree_by_sha: dict[str, str] | None = None) -> bool:
    ref = "refs/heads/" + branch_name
    if _branch_exists(repo, branch_name) and resolve_ref_sha(repo, ref) not in sealed:
        return False
    worktree_dir = worktree_dir.absolute()
    if not worktree_dir.exists():
        return True
    if worktree_dir != worktree_dir.resolve() or _is_link_or_reparse(worktree_dir):
        return False
    for path, *fields in _list_worktree_records(repo)[1:]:
        if path.startswith("worktree ") and Path(path[9:]) == worktree_dir:
            if "branch " + ref not in fields:
                return False
            break
    else:
        return False
    try:
        head = resolve_ref_sha(worktree_dir, "HEAD")
        if head not in sealed or _repair_dirty(worktree_dir):
            return False
        expected_tree = (
            tree_by_sha[head]
            if tree_by_sha and head in tree_by_sha
            else _run_git(worktree_dir, ["rev-parse", head + "^{tree}"]).stdout.strip()
        )
        return _run_git(worktree_dir, ["write-tree"]).stdout.strip() == expected_tree
    except GitError:
        return False  # hidden index entries or modified presets are not provably sealed


def candidate_checkout_owned(repo: Path, worktree_dir: Path, branch_name: str,
                             candidates: Iterable[Candidate]) -> bool:
    """True when the task checkout and branch hold nothing beyond sealed candidates.

    Only then may create_worktree reset the branch or the task cleanup remove the checkout.
    Unregistered, redirected, dirty or unsealed content is left for a human takeover.
    """
    sealed = set()
    tree_by_sha: dict[str, str] = {}
    for candidate in candidates:
        try:
            check_candidate_ref(repo, candidate)
        except CandidateRefError:
            continue
        sealed.add(candidate.candidate_sha)
        tree_by_sha[candidate.candidate_sha] = candidate.tree_sha
    return _candidate_checkout_owned(repo, worktree_dir, branch_name, sealed, tree_by_sha=tree_by_sha)


def restore_candidate_checkout(repo: Path, workdir: Path, branch: str, candidate: Candidate,
                               settings: WorktreeSettings | None = None) -> None:
    """Reattach a verified candidate without resetting a branch or replacing an existing directory."""
    check_candidate_ref(repo, candidate)
    existed = workdir.exists()
    if (workdir.absolute() != workdir.resolve() or _is_link_or_reparse(workdir)
            or not _candidate_checkout_owned(repo, workdir, branch, {candidate.candidate_sha},
                                             tree_by_sha={candidate.candidate_sha: candidate.tree_sha})):
        raise GitError("Unowned or changed recovery checkout")
    if not existed:
        # Git keeps a registration after a directory disappears. Remove only this
        # missing, unlocked checkout, preserving the branch and every other worktree.
        for path, *fields in _list_worktree_records(repo)[1:]:
            if path.startswith("worktree ") and Path(path[9:]) == workdir.absolute():
                if ("branch refs/heads/" + branch not in fields or "HEAD " + candidate.candidate_sha not in fields
                        or any(s == "locked" or s.startswith("locked ") for s in fields)
                        or not any(s.startswith("prunable ") for s in fields) or os.path.lexists(workdir)):
                    raise GitError("Cannot verify the missing checkout registration")
                _run_git(repo, ["worktree", "remove", "--", str(workdir)])
                break
        if not _branch_exists(repo, branch):
            _run_git(repo, ["update-ref", "--no-deref", "refs/heads/" + branch, candidate.candidate_sha, ""])
        create_takeover_worktree(repo, workdir, branch, worktree_settings=settings)
    require_repair_worktree(repo, workdir)
    if not existed and check_sealed_candidate(workdir, candidate) != "refs/heads/" + branch:
        raise GitError("Unexpected recovery checkout branch")


def _validate_repair_paths(repo: Path, scope: RepairScope) -> tuple[str, ...] | None:
    before = scope.baseline.candidate
    tree = _repair_tree(repo, before)
    tree_paths = _guard_repair_paths(repo, scope.allowed_files, tree)
    if resolve_ref_sha(repo, "HEAD") != before.candidate_sha:
        _run_git(repo, ["merge-base", "--is-ancestor", before.candidate_sha, "HEAD"])
    if not scope.outer.allowed_paths or before.node.node_kind == "milestone":
        delivered = set(delivery_paths(repo, before))
        if not set(scope.outer.delivery_files) <= delivered:
            raise GitError("Unverified delivery fallback")
    return tree_paths


def validate_repair_paths(repo: Path, scope: RepairScope) -> None:
    """Pre-dispatch physical checks supplement the pure RepairScope contract."""
    _validate_repair_paths(repo, scope)


def repair_source(repo: Path, tree: str, path: str) -> str:
    raw = _run_git_bytes(repo, ["cat-file", "blob", f"{tree}:{path}"]).stdout
    try:
        return raw.decode("utf8")
    except UnicodeDecodeError as exc:
        raise GitError("Candidate source requires manual review") from exc


def _repair_files(repo: Path, before: str, after: str, *, sources: bool = False) -> tuple[FileDelta, ...]:
    """Read raw names and their patches from one diff. Never parse quoted patch names."""
    from .review_repair import ChangeBlock, FileDelta

    raw = _run_git_bytes(repo, ["diff", "--raw", "-z", "--patch", "--binary", "--full-index",
                                "--find-renames=50%", "-l0", "--no-ext-diff", "--no-textconv",
                                "--no-color", "--src-prefix=a/", "--dst-prefix=b/",
                                "--unified=3", "--inter-hunk-context=0",
                                "--diff-algorithm=myers", before, after, "--"]).stdout
    if not raw:
        return ()
    try:
        records, separator, patch = raw.decode("utf8").partition("\0\0")
    except UnicodeDecodeError as exc:
        raise GitError("Incomplete repair evidence: non-UTF-8 diff requires manual review") from exc
    fields = iter(records.split("\0"))
    files = []
    number = 0
    for text in re.split(r"(?m)(?=^diff --git )", patch):
        if not text:
            continue
        header = next(fields, "").split()
        if not separator or not text.startswith("diff --git ") or len(header) != 5:
            raise GitError("Incomplete repair diff header")
        old, new, status = header[0][1:], header[1], header[4][0]
        if {old, new} - {"000000", "100644", "100755"}:
            raise GitError("Unsupported repair mode: link or submodule")
        op = {"A": "create", "D": "delete", "M": "modify", "R": "rename"}.get(status)
        source = next(fields, None) if status == "R" else None
        path = next(fields, None)
        if not op or not path or (status == "R" and not source):
            raise GitError("Incomplete repair path or operation")
        binary = "\nGIT binary patch\n" in text or "\nBinary files " in text
        mode = old != new and "000000" not in (old, new)
        hunks = re.split(r"(?m)(?=^@@ )", text)
        # Keep each file header with its first block, including metadata-only changes.
        parts = ["".join(hunks[:2]), *hunks[2:]]
        blocks = []
        for part in parts:
            number += 1
            reason = "binary requires manual review" if binary else "mode change" if mode else ""
            blocks.append(ChangeBlock(f"H{number}", part, reason))
        original = revised = ""
        if sources and not binary:
            if op != "create":
                original = repair_source(repo, before, source or path)
            if op != "delete":
                revised = repair_source(repo, after, path)
        files.append(FileDelta(path, op, tuple(blocks), source, binary, mode, original, revised))
    if not files or next(fields, None) is not None:
        raise GitError("Incomplete repair diff records")
    return tuple(files)


def _has_baton_root_entry(repo: Path) -> bool:
    try:
        with os.scandir(repo) as entries:
            return any(e.name.casefold() == ".baton" for e in entries)
    except OSError:
        return True


def _repair_dirty(repo: Path) -> list[str]:
    """No eligibility filter. Exempt only verified, untouched preset mounts/copies."""
    other_paths: list[str] = []
    tracked_paths: list[str] = []
    stat_dirty = False
    for entry in _git_paths(
        repo,
        ["ls-files", "-v", "--cached", "--others", "--modified", "--deleted", "--exclude-standard", "-z"],
    ):
        if entry.startswith("? "):
            other_paths.append(entry[2:])
        elif entry.startswith(("C ", "R ", "M ", "K ")):
            stat_dirty = True
            tracked_paths.append(entry[2:])
        elif entry[0].islower() or entry.startswith("S "):
            raise GitError(f"Cannot verify hidden repair index entry: {entry[2:]}")
        else:
            tracked_paths.append(entry[2:])
    mounted, copies, modified = _inspect_worktree_presets(repo, tracked_paths=tracked_paths)
    if modified:
        raise GitError(f"Modified repair presets: {sorted(modified)}")
    dirty = set(_git_paths(repo, ["diff", "--no-renames", "--name-only", "-z", "--"])) if stat_dirty else set()
    # Builds and tests leave caches and ignored files behind. They are no part of a commit, unlike VibeBaton's own data.
    copy_keys = _preset_keys(copies)
    if _has_baton_root_entry(repo):
        other_paths.extend(
            _git_paths(repo, ["ls-files", "--others", "--exclude-standard", "-z", "--ignored", "--", ":(icase).baton"])
        )
    for path in other_paths:
        if _preset_key(path) in copy_keys or _is_preset_shared_path(path.rstrip("/"), mounted):
            continue
        if path.casefold().split("/")[0] == ".baton" or not _is_ephemeral_artifact(path):
            dirty.add(path)
    return sorted(dirty)


def _repair_whitelist(repo: Path, before: Candidate) -> None:
    # Physical guard equivalent to check_path_whitelist(repo, [], base_ref=before.candidate_sha):
    # reject escaping links and modified preset copies; OuterScope.permits checks allowed paths,
    # and _repair_files rejects any non-regular-file Git modes (including 120000 symlinks).
    mounted_dirs, unmodified_copies, modified_copies = _inspect_worktree_presets(repo)
    unmodified_keys = _preset_keys(unmodified_copies)
    violations = sorted(
        f for f in (_scan_worktree_link_escapes(repo, mounted_dirs=mounted_dirs) | modified_copies)
        if f and not _is_ephemeral_artifact(f)
        and not _is_preset_shared_path(f, mounted_dirs)
        and _preset_key(f) not in unmodified_keys
    )
    if violations:
        raise GitError(f"Unsafe repair changes: {violations}")


def collect_repair_delta(
    repo: Path,
    baseline: RepairBaseline,
    candidate: Candidate,
    *,
    _verified_files: tuple[FileDelta, ...] | None = None,
    _before_ancestry_ok: bool = False,
    _tree_paths: tuple[str, ...] | None = None,
) -> DeltaManifest:
    """Re-read the sealed round. Binary patches are retained but never auto-approved."""
    from .review_repair import DeltaManifest

    before = baseline.candidate
    if ((candidate.node, candidate.cycle, candidate.base_sha) != (before.node, before.cycle, before.base_sha)
            or candidate.candidate_id == before.candidate_id or resolve_ref_sha(repo, "HEAD") != candidate.candidate_sha):
        raise GitError("Stale repair candidate")
    start, end = _repair_tree(repo, before), _repair_tree(repo, candidate)
    if (
        not _before_ancestry_ok
        and before.candidate_sha != candidate.base_sha
        and before.candidate_sha != candidate.candidate_sha
    ):
        _run_git(repo, ["merge-base", "--is-ancestor", before.candidate_sha, candidate.candidate_sha])
    files = _verified_files if _verified_files is not None else _repair_files(repo, start, end, sources=True)
    _guard_repair_paths(repo, (p for f in files for p in f.paths), start, _tree_paths=_tree_paths)
    _repair_whitelist(repo, before)
    if (_repair_dirty(repo) or _run_git(repo, ["write-tree"]).stdout.strip() != end
            or resolve_ref_sha(repo, "HEAD") != candidate.candidate_sha):
        raise GitError("Repair HEAD, index or working tree changed")
    return DeltaManifest(baseline, candidate, files, complete=not any(f.binary for f in files))


def writer_snapshot(repo: Path) -> tuple[str, str, str, str, tuple[str, ...]]:
    """Track HEAD, its attachment, index and working files independently across a failed call."""
    head: str | None = None
    branch: str | None = None
    dirs = _resolve_git_dirs_fast(repo) if not _is_link_or_reparse(repo) else None
    if dirs is not None and not os.path.lexists(dirs[1] / "reftable"):
        live_sha, live_ref = _read_head_live(dirs[0], dirs[1])
        if live_sha and live_ref and _is_verified_commit(dirs[1], live_sha):
            head, branch = live_sha, live_ref
    if head is None or branch is None:
        lines = _run_git(repo, ["rev-parse", "HEAD^{commit}", "--symbolic-full-name", "HEAD"]).stdout.splitlines()
        if len(lines) != 2:
            raise GitError("Could not read HEAD snapshot")
        head, branch = lines[0].strip(), lines[1].strip()
        if dirs is not None:
            _record_verified_commit(dirs[1], head)
    index = _run_git(repo, ["write-tree"]).stdout.strip()
    dirty = _repair_dirty(repo)
    digest = hashlib.sha256()
    if dirty:
        _guard_repair_paths(repo, dirty, index)
        for name in dirty:
            path = repo / name
            if not path.exists():
                digest.update(b"deleted")
                continue
            if not path.is_file():
                raise GitError("Cannot establish writer boundary")
            digest.update(str(path.stat().st_mode).encode())
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return head, branch, index, digest.hexdigest(), tuple(dirty)


def _preview_repair_tree(repo: Path, index: str, dirty: list[str]) -> str:
    if not dirty:
        return index
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp) / "index"
        _run_git_bytes(repo, ["read-tree", index], index_file=scratch)
        _run_git_bytes(repo, ["--literal-pathspecs", "add", "-A", "-f", "--pathspec-from-file=-",
                              "--pathspec-file-nul"], index_file=scratch,
                       input_bytes=("\0".join(dirty) + "\0").encode())
        return _run_git_bytes(repo, ["write-tree"], index_file=scratch).stdout.decode().strip()


def commit_repair_changes(repo: Path, message: str, scope: RepairScope, receipt: RepairReceipt,
                          *, candidate_id: str) -> DeltaManifest:
    """Strict alternative to the legacy filtered commit. Never reset earlier delivery."""
    from .review_repair import DeltaManifest, check_repair_delta

    before = scope.baseline.candidate
    before_tree_paths = _validate_repair_paths(repo, scope)
    head = resolve_ref_sha(repo, "HEAD")
    if head != before.candidate_sha:
        _run_git(repo, ["merge-base", "--is-ancestor", before.candidate_sha, head])
    _repair_whitelist(repo, before)
    index = _run_git(repo, ["write-tree"]).stdout.strip()
    dirty = _repair_dirty(repo)
    before_tree_paths = _guard_repair_paths(repo, dirty, before.tree_sha, _tree_paths=before_tree_paths)
    if set(dirty) - set(scope.allowed_files):
        raise GitError(f"Unauthorized repair working paths: {dirty}")
    tree = _preview_repair_tree(repo, index, dirty)
    # A staged reversal or a restored worktree must not conceal a worker commit.
    commits = (
        _run_git(repo, ["rev-list", f"{before.candidate_sha}..{head}"]).stdout.splitlines()
        if head != before.candidate_sha
        else []
    )
    for layer in dict.fromkeys([*commits, index]):
        if layer in (tree, before.tree_sha):
            continue
        for f in _repair_files(repo, before.tree_sha, layer):
            owners = set(scope.issue_ids)
            for path in f.paths:
                owners &= {p.issue_id for p in scope.paths if p.path == path and p.operation == f.operation}
            if not owners:
                raise GitError(f"Unauthorized intermediate repair {f.operation}: {f.paths}")
            if f.binary:
                raise GitError("Repair binary requires manual review")
    files = _repair_files(repo, before.tree_sha, tree, sources=True)
    if any(f.binary for f in files):
        raise GitError("Repair binary requires manual review")
    preview = replace(before, candidate_id=candidate_id, candidate_sha=tree, tree_sha=tree)
    check = check_repair_delta(scope, DeltaManifest(scope.baseline, preview, files, True), receipt)
    if not check.ok:
        raise GitError(", ".join(check.violations))
    if resolve_ref_sha(repo, "HEAD") != head or _run_git(repo, ["write-tree"]).stdout.strip() != index:
        raise GitError("Repair HEAD or index changed before staging")
    if dirty:
        _run_git(repo, ["add", "-A", "-f"], paths=dirty)
        if (_run_git(repo, ["write-tree"]).stdout.strip() != tree or _repair_dirty(repo)
                or resolve_ref_sha(repo, "HEAD") != head):
            raise GitError("Repair tree changed before commit")
    head_tree = (
        before.tree_sha
        if head == before.candidate_sha
        else _run_git(repo, ["rev-parse", head + "^{tree}"]).stdout.strip()
    )
    if head_tree != tree:
        _run_git(repo, ["commit", "-m", message])
        commit_lines = _run_git(repo, ["rev-parse", "HEAD^{commit}", "HEAD^", "HEAD^{tree}"]).stdout.splitlines()
        if len(commit_lines) != 3:
            raise GitError("Could not verify repair commit")
        committed, parent, committed_tree = (line.strip() for line in commit_lines)
        if parent != head:
            raise GitError("Repair parent changed during commit")
        if committed_tree != tree:
            raise GitError("Repair candidate tree mismatch")
    else:
        committed = head
    common = _resolve_common_dir_fast(repo)
    if common is not None:
        _record_verified_commit(common, committed)
        _record_verified_ancestry(common, before.base_sha, committed, tree)
    candidate = replace(preview, candidate_sha=committed)
    result = collect_repair_delta(
        repo,
        scope.baseline,
        candidate,
        _verified_files=files,
        _before_ancestry_ok=True,
        _tree_paths=before_tree_paths,
    )
    check = check_repair_delta(scope, result, receipt)
    if result.files != files or not check.ok:
        raise GitError(f"Repair evidence changed during commit: {check.violations}")
    return result

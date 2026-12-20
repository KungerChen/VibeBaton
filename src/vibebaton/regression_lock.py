"""Coordinate full Python regressions across linked worktrees on this machine."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from .git_ops import probe_git
from .regression_commands import inspect_regression, targeted_modules

_GATE_SLOT = "_VIBEBATON_REGRESSION_GATE"
_ACTIVE = "_VIBEBATON_REGRESSION_ACTIVE"
_POLL = 0.2
FULL_COMMAND = "python scripts/run_tests_parallel.py"
STUDIO_MILESTONE = "python -I -B -X utf8 scripts/run_wsl_regression.py --milestone"
STUDIO_GATE = "_VIBEBATON_STUDIO_REGRESSION"
_SOURCE = ContextVar("regression_source", default=(None, None, None, None, None, None))


@contextmanager
def regression_source(*, gate_db: Path | None = None, integrated_sha: str | None = None,
                      project: Path | None = None, scope: str | None = None, credentials_path: Path | None = None) -> Iterator[None]:
    """Keep each engine task's registration separate, including concurrent gate suites."""
    token = _SOURCE.set((gate_db, integrated_sha, project, scope, credentials_path, {}))
    try:
        yield
    finally:
        _SOURCE.reset(token)


def _registration(credentials_path: Path | None) -> dict:
    from .credentials import default_credentials_path
    from .studio_settings import regression_settings

    enabled = regression_settings(default_credentials_path(credentials_path))["enabled"]
    return dict(ticket=uuid.uuid4().hex, enabled=enabled)


def register_targeted(log_key: str) -> dict:
    """Pin the host ticket and setting in the start event before handing them to the runner."""
    *_, credentials_path, pending = _SOURCE.get()
    registration = _registration(credentials_path)
    if pending is not None:
        pending[log_key] = registration
    return registration


def has_regression_runner(repo: Path) -> bool:
    """Opt in only where the project supplies both the runner and its Studio adapter."""
    root = repo.resolve()
    scripts = root / "scripts"
    return all(path.is_file() and path.resolve().is_relative_to(root) for path in (
        scripts / "run_tests_parallel.py", scripts / "run_wsl_regression.py", scripts / "wsl_trial_studio.py",
    ))


def studio_runner(project: Path | None) -> Path:
    from . import RESOURCE_ROOT

    # A promoted seed omits scripts. Recovery may be in a different linked checkout.
    root = RESOURCE_ROOT
    if not (root / "scripts/run_wsl_regression.py").is_file() and project:
        root = root.parent if root.name == ".bootstrap-runner" and has_regression_runner(root.parent) else project.resolve()
    runner = root / "scripts/run_wsl_regression.py"
    if not runner.is_file() or runner.resolve() != runner:
        raise OSError("Missing host regression runner")
    return runner


def _key(path: Path) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(path.resolve()))).hexdigest()


def inside_full_run(root: Path) -> bool:
    return _key(regression_state_dir(root)) in os.environ.get(_ACTIVE, "").split()


def regression_state_dir(root: Path) -> Path:
    """Return a writable directory shared by the repository's worktrees."""
    git_dir = root / ".git"
    if git_dir.is_dir() and not (git_dir / "commondir").exists():
        directory = git_dir / "vibebaton-regression"
    elif git_dir.exists():
        result = probe_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if result is None or result.returncode or not result.stdout.strip():
            raise OSError("Cannot resolve the Git common directory for full regression")
        directory = Path(result.stdout.rstrip("\r\n")) / "vibebaton-regression"
    else:
        # Exported sources and the runner's temporary --root fixtures have no .git.
        directory = Path(tempfile.gettempdir()) / "vibebaton-regression" / _key(root)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _try_lock(file: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise
    return True


def _status(message: str) -> str:
    return f"[vibebaton] {datetime.now().astimezone().isoformat(timespec='seconds')} full regression {message}"


def _wait_steps(
    stack: ExitStack, directory: Path, env: dict[str, str], report: Callable[[str], None], *, gate: bool,
) -> Iterator[float | None]:
    """The gate reserves admission. Only its runner may skip admission, never execution."""
    key = _key(directory)
    active = env.get(_ACTIVE, "").split()
    if key in active:
        raise OSError("Recursive full regression in the same repository")
    reservation, _, waited = env.pop(_GATE_SLOT, "").partition(":")
    delegated = not gate and reservation == key and bool(re.fullmatch(r"\d{1,10}(?:\.\d+)?", waited))
    started = time.monotonic()
    queued = False
    # Always acquire in this order. Closing the non-inheritable handles also
    # releases the OS locks on cancellation or process death. Never unlink them.
    for name in (("execution",) if delegated else ("admission", "execution")):
        handle = stack.enter_context((directory / f"{name}.lock").open("a+b"))
        while not _try_lock(handle):
            if not queued:
                report(_status("queued behind another run"))
                queued = True
            yield
    elapsed = time.monotonic() - started
    if gate:
        # Keep admission until the command exits. The child holds execution
        # itself, so killing the gate alone cannot admit a competing full run.
        handle.close()
        env[_GATE_SLOT] = f"{key}:{elapsed:.6f}"
        stack.callback(env.pop, _GATE_SLOT, None)
    else:
        env[_ACTIVE] = " ".join([*active, key])
        if active:
            stack.callback(env.__setitem__, _ACTIVE, " ".join(active))
        else:
            stack.callback(env.pop, _ACTIVE, None)
        if delegated:
            elapsed += float(waited)
    report(_status(f"starting after {elapsed:.3f}s in queue"))
    yield elapsed


@contextmanager
def full_run_slot(root: Path, env: dict[str, str], report: Callable[[str], None]) -> Iterator[float]:
    """Hold the execution lock for the complete run, including all retries."""
    with ExitStack() as stack:
        for elapsed in _wait_steps(stack, regression_state_dir(root), env, report, gate=False):
            if elapsed is None:
                time.sleep(_POLL)
            else:
                yield elapsed


def _full_run_root(command: str, workdir: Path, *, in_studio: bool = False) -> Path | None:
    """Preserve legacy direct slots and admit additional full-suite aliases only for VibeBaton."""
    intent, root, _ = inspect_regression(command, workdir)
    if root is not None:
        return root
    if intent == "full" and has_regression_runner(workdir):
        return workdir.resolve()
    if in_studio and intent == "standalone" and has_regression_runner(workdir):
        raise OSError("Independent regression cannot supply a Studio receipt. Register --milestone instead.")
    return None


def managed_gate_root(command: str, workdir: Path, scope: str | None) -> Path | None:
    intent, given_root, _ = inspect_regression(command, workdir)
    if intent in ("reject", "standalone") or given_root and given_root != workdir.resolve():
        raise OSError("Use the registered --milestone command for a full Python gate")
    if intent == "full" and (scope == "task" or not has_regression_runner(workdir)):
        raise OSError("Full Python regression requires a milestone checkout with the regression tool")
    return workdir.resolve() if intent == "full" else None


@asynccontextmanager
async def gate_run_slot(
    command: str, workdir: Path, env: dict[str, str], report: Callable[[str], None],
    *, live_log: Path | None = None,
) -> AsyncIterator[None]:
    gate_db, integrated_sha, project, scope, credentials_path, pending = _SOURCE.get()
    registered = gate_db is not None or integrated_sha is not None
    managed = registered and (has_regression_runner(workdir) or project and has_regression_runner(project))
    modules = []
    if managed:
        root = managed_gate_root(command, workdir, scope)
        modules = targeted_modules(command, workdir)
        if modules:
            if not has_regression_runner(workdir):
                raise OSError("Missing regression tool in Studio checkout")
            root = workdir.resolve()
            env.pop(_GATE_SLOT, None)
    else:
        root = _full_run_root(command, workdir, in_studio=registered)
    env.pop(STUDIO_GATE, None)
    with ExitStack() as stack:
        if root is not None:
            if managed:
                runner = studio_runner(project)
                # Pin the candidate before queuing, use the device preference at dispatch.
                head = await asyncio.to_thread(probe_git, root, "rev-parse", "--verify", "HEAD")
                if head is None or head.returncode or not head.stdout.strip():
                    raise OSError("Cannot resolve Studio regression candidate")
            if not modules:
                directory = await asyncio.to_thread(regression_state_dir, root)
                for elapsed in _wait_steps(stack, directory, env, report, gate=True):
                    if elapsed is None:
                        await asyncio.sleep(_POLL)
            if managed:
                registration = pending.pop(live_log.stem, None) if modules and live_log else None
                context = {
                    "command": command, "root": str(root), "sha": head.stdout.strip(),
                    "runner": str(runner), **(registration or _registration(credentials_path)),
                    "integrated": integrated_sha, "db": str(gate_db) if gate_db else None,
                    "log": str(live_log.resolve()) if live_log else None,
                }
                if modules:
                    context.update(modules=modules, scope=scope)
                env[STUDIO_GATE] = json.dumps(context)
                stack.callback(env.pop, STUDIO_GATE, None)
        yield

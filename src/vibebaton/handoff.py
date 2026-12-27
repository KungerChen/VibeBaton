"""Inspect, prepare, and safely release a failed milestone's takeover worktree."""

from __future__ import annotations

import re
import sqlite3
from contextlib import nullcontext

from pathlib import Path
from typing import Any, Literal

from . import diagnosis, git_ops, review_repair as rr
from ._atomic_fs import atomic_replace
from .config import BatonConfig
from .db import StateStore
from .evidence import _payload
from .schemas import RunStatus, TaskStatus


class HandoffConflictError(Exception):
    """A handoff conflict that can be reported to the project owner."""

    def __init__(
        self,
        code: Literal[
            "RUN_NOT_FAILED", "HANDOFF_UNAVAILABLE", "WORKTREE_DIRTY",
            "NO_HANDOFF_COMMIT", "INVALID_HANDOFF_BASE",
        ],
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code: str = code
        self.message = message
        self.details = details


def takeover_worktree_path(repo: Path, worktree_root: str | Path, run_id: str, milestone_id: str) -> Path:
    try:
        root = git_ops.validate_worktree_root(repo, worktree_root)
    except ValueError as exc:
        raise HandoffConflictError("HANDOFF_UNAVAILABLE", str(exc)) from exc
    path = root / run_id[-6:] / f"takeover-{milestone_id.lower()}"
    if not path.is_relative_to(root) or path.resolve() != path or git_ops._is_link_or_reparse(path):
        raise HandoffConflictError("HANDOFF_UNAVAILABLE", f"Refusing redirected takeover worktree path '{path}'")
    return path


def _read_run(store: StateStore, run_id: str, *, _conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    # StateStore.get_run may reap stale execution locks before reading the row.
    with (nullcontext(_conn) if _conn is not None else store._connect()) as conn:
        row = store._find_run_row(conn, run_id)
        return dict(row) if row is not None else None


def _read_milestones(
    store: StateStore, run_id: str, *, _conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    if _conn is None:
        return store.get_milestones(run_id)
    rows = _conn.execute(
        "SELECT * FROM milestones WHERE run_id = ? ORDER BY idx ASC", (run_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _read_events(
    store: StateStore, run_id: str, *, _conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    if _conn is None:
        return store.get_events(run_id, limit=-1)
    rows = _conn.execute(
        "SELECT * FROM events WHERE run_id = ? ORDER BY id ASC", (run_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _read_tasks(
    store: StateStore, run_id: str, milestone_id: str, *, _conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    if _conn is None:
        return store.get_tasks(run_id, milestone_id)
    rows = _conn.execute(
        "SELECT * FROM tasks WHERE run_id = ? AND milestone_id = ? ORDER BY created_at ASC, id ASC",
        (run_id, milestone_id),
    ).fetchall()
    return [dict(r) for r in rows]


def _resolve_branch_sha(repo: Path, branch: str) -> str | None:
    try:
        return git_ops.resolve_ref_sha(repo, f"refs/heads/{branch}")
    except git_ops.GitError:
        return None


def _failed_milestone_with_sha(
    store: StateStore, repo: Path, run_id: str, *, _conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, Any], str] | None:
    if not git_ops.is_git_repository(repo):
        return None
    # StateStore returns milestones in idx order.
    milestone = next(
        (m for m in _read_milestones(store, run_id, _conn=_conn) if m["status"] == TaskStatus.FAILED.value),
        None,
    )
    if milestone and milestone["branch_name"]:
        head_sha = _resolve_branch_sha(repo, milestone["branch_name"])
        if head_sha is not None:
            return milestone, head_sha
    return None


def _failed_milestone(store: StateStore, repo: Path, run_id: str) -> dict[str, Any] | None:
    resolved = _failed_milestone_with_sha(store, repo, run_id)
    return resolved[0] if resolved is not None else None


def _worktree_head_sha(fields: list[str] | None) -> str | None:
    for field in fields or ():
        if field.startswith("HEAD "):
            sha = field[5:]
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) and set(sha) != {"0"}:
                return sha
    return None


def _linked_worktrees(repo: Path) -> dict[Path, list[str]]:
    records = git_ops._run_git(repo, ["worktree", "list", "--porcelain", "-z"]).stdout.split("\0\0")
    worktrees = {}
    # Git lists the primary checkout first. Only linked worktrees can be takeover directories.
    for record in records[1:]:
        path, *fields = record.split("\0")
        if path.startswith("worktree "):
            worktrees[Path(path[9:]).resolve()] = fields
    return worktrees


_OWNER_MARKER = "vibebaton_owner"
_RELEASED_MARKER = "vibebaton_released"


def _worktree_git_dir(wt_path: Path) -> Path | None:
    if not wt_path.is_dir():
        return None
    res = git_ops.probe_git(wt_path, "rev-parse", "--path-format=absolute", "--git-dir")
    if res is None or res.returncode != 0 or not res.stdout.strip():
        return None
    return Path(res.stdout.splitlines()[0].strip())


def _write_worktree_owner(wt_path: Path, run_id: str) -> None:
    git_dir = _worktree_git_dir(wt_path)
    if git_dir is not None and git_dir.is_dir():
        (git_dir / _OWNER_MARKER).write_text(run_id, encoding="utf-8")


def _read_worktree_owner(wt_path: Path, git_dir: Path | None) -> str | None:
    if git_dir is None:
        git_dir = _worktree_git_dir(wt_path)
    marker = git_dir / _OWNER_MARKER if git_dir is not None else None
    if marker is not None and marker.is_file():
        value = marker.read_text(encoding="utf-8").strip()
        return value or None
    return None


def _first_prepared(events: list[dict[str, Any]], milestone_id: str) -> dict[str, Any] | None:
    prepared = None
    for event in reversed(events):
        if event["kind"] == "failure_retried":
            break
        if event["kind"] == "handoff_worktree_prepared":
            payload = _payload(event)
            if payload.get("milestone_id") == milestone_id:
                prepared = payload
    return prepared


def _locate_takeover(
    repo: Path, cfg: BatonConfig, run_id: str, milestone: dict[str, Any],
    events: list[dict[str, Any]], worktrees: dict[Path, list[str]],
) -> tuple[Path, list[str] | None, Path | None]:
    milestone_id, branch_name = milestone["id"], milestone["branch_name"]
    configured_path = takeover_worktree_path(repo, cfg.daemon.worktree_root, run_id, milestone_id)
    recorded = set()
    for event in events:
        if event["kind"] != "handoff_worktree_prepared":
            continue
        payload = _payload(event)
        if payload.get("milestone_id") != milestone_id:
            continue
        raw_path = payload.get("worktree_path")
        if not isinstance(raw_path, str) or payload.get("branch_name") != branch_name:
            raise HandoffConflictError("INVALID_HANDOFF_BASE", f"Invalid recorded takeover for {milestone_id!r}.")
        path = Path(raw_path)
        if (
            not path.is_absolute() or len(path.parents) < 2
            or path != takeover_worktree_path(repo, path.parents[1], run_id, milestone_id)
        ):
            raise HandoffConflictError("INVALID_HANDOFF_BASE", f"Invalid recorded takeover path '{path}'.")
        if path in worktrees or path.exists():
            recorded.add(path)
    if len(recorded) > 1:
        raise HandoffConflictError("INVALID_HANDOFF_BASE", f"Multiple takeover worktrees for {milestone_id!r}.")
    path = (next(iter(recorded)) if recorded else configured_path).resolve()
    # Git checks branch occupancy when preparing a checkout. Cleanup owns only registered paths.
    fields = worktrees.get(path)
    git_dir = None
    if fields is not None and path.is_dir():
        common = git_ops._run_git(
            repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"],
        ).stdout.strip()
        checkout = git_ops.probe_git(
            path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir", "--git-dir",
        )
        paths = checkout.stdout.splitlines() if checkout is not None and checkout.returncode == 0 else []
        if (
            len(paths) != 3 or not Path(paths[2]).is_absolute()
            or [Path(line).resolve() for line in paths[:2]] != [path, Path(common).resolve()]
        ):
            raise HandoffConflictError("INVALID_HANDOFF_BASE", f"Cannot verify takeover checkout at '{path}'.")
        git_dir = Path(paths[2])
    return path, fields, git_dir


def _is_locked(fields: list[str]) -> bool:
    return any(field == "locked" or field.startswith("locked ") for field in fields)


def _baseline_sha(prepared: dict[str, Any] | None, head_sha: str) -> str:
    baseline = prepared.get("baseline_sha") if prepared is not None else None
    return baseline if isinstance(baseline, str) and baseline else head_sha


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    return git_ops._run_git(
        repo, ["merge-base", "--is-ancestor", ancestor, descendant], check=False,
    ).returncode == 0


def _commits_ahead(repo: Path, base: str, head: str) -> int:
    return int(git_ops._run_git(repo, ["rev-list", "--count", f"{base}..{head}"]).stdout)


def _integrated_base(repo: Path, branch: str, state: rr.NodeState, events: list[dict]) -> str:
    """Git may already hold the repair while the ledger still names its input."""
    if not state.merge_intent and not rr.registered_dispatch(state):
        return state.candidate.candidate_sha
    for event in reversed(events):
        if event["id"] <= state.cycle:
            break
        if event["milestone_id"] != state.node.target_id or event["task_id"]:
            continue
        if event["kind"] == "repair_round_registered":
            break
        if event["kind"] != "merge_intent":
            continue
        data = _payload(event)
        if data.get("path") != rr.MergePath.INTERNAL or data.get("target_ref") != branch:
            continue
        raw = data["candidate"]
        source = rr.Candidate(**{**raw, "node": rr.NodeKey(**raw["node"])})
        intent = rr.MergeIntent(**{**data, "candidate": source, "path": rr.MergePath.INTERNAL})
        if source.node != state.node or source.cycle != state.cycle or git_ops.merge_pending(repo, intent):
            continue
        # Later commits are still the owner's to hand back, never part of the automatic integration.
        proof = git_ops.read_merge_facts(repo, intent, allow_descendant=True)
        if proof and _is_ancestor(repo, state.candidate.candidate_sha, proof.result_sha):
            return proof.result_sha
    return state.candidate.candidate_sha


def inspect_handoff(
    store: StateStore, repo: Path, cfg: BatonConfig, run_id: str, *, _conn: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    """Read the first failed milestone's handoff status without preparing or pruning it."""
    run = _read_run(store, run_id, _conn=_conn)
    if run is None or Path(run["repo_path"]).resolve() != repo.resolve() or run["status"] != RunStatus.FAILED.value:
        return None
    resolved = _failed_milestone_with_sha(store, repo, run_id, _conn=_conn)
    if resolved is None:
        return None
    milestone, head_sha = resolved

    milestone_id, branch_name = milestone["id"], milestone["branch_name"]
    branch_ref = f"refs/heads/{branch_name}"
    events = _read_events(store, run_id, _conn=_conn)
    baseline_sha = _baseline_sha(_first_prepared(events, milestone_id), head_sha)
    wt_path, fields, git_dir = _locate_takeover(repo, cfg, run["id"], milestone, events, _linked_worktrees(repo))
    worktree_exists = fields is not None and wt_path.is_dir()
    branch_checked_out = fields is None or f"branch {branch_ref}" in fields
    dirty_files: list[str] = []
    if worktree_exists:
        owner = _read_worktree_owner(wt_path, git_dir)
        if owner is not None and owner != run["id"]:
            branch_checked_out = False
        else:
            if branch_checked_out:
                wt_head = _worktree_head_sha(fields)
                branch_checked_out = (
                    wt_head if wt_head is not None else git_ops.resolve_ref_sha(wt_path, "HEAD")
                ) == head_sha
            dirty_files = git_ops.list_uncommitted_files(wt_path)

    dev_branch = f"baton/runs/{run_id}" if run["start_sha"] else cfg.daemon.dev_branch
    dev_sha = _resolve_branch_sha(repo, dev_branch)
    is_descendant = dev_sha is None or _is_ancestor(repo, dev_sha, head_sha)
    valid_base = is_descendant and branch_checked_out
    if valid_base and head_sha != baseline_sha:
        # Older versions recorded the repair input when integration was interrupted.
        node = rr.NodeKey(run["id"], "milestone", milestone_id)
        if _conn is not None:
            store._repair_contract(_conn, node.run_id)
            state = store._repair_state(_conn, node)
        else:
            state = store.get_repair_state(node)
        if state and baseline_sha == state.candidate.candidate_sha:
            try:
                baseline_sha = _integrated_base(repo, branch_ref, state, events)
            except git_ops.GitError:
                valid_base = False
    ahead_commits = 0
    if head_sha != baseline_sha and valid_base:
        if _is_ancestor(repo, baseline_sha, head_sha):
            ahead_commits = _commits_ahead(repo, baseline_sha, head_sha)
        elif (
            store._repair_contract(_conn, run_id) if _conn is not None else store.repair_contract(run_id)
        ) == rr.Contract.V1:
            valid_base = False  # handoff_operations needs an unbroken path from the registered baseline.
        elif dev_sha is not None:
            # An amend or rebase may replace the original baseline.
            ahead_commits = max(1, _commits_ahead(repo, dev_sha, head_sha))
        else:
            ahead_commits = 1

    tasks = _read_tasks(store, run_id, milestone_id, _conn=_conn)
    return {
        "milestone_id": milestone_id,
        "branch_name": branch_name,
        "worktree_path": str(wt_path),
        "worktree_exists": worktree_exists,
        "baseline_sha": baseline_sha,
        "head_sha": head_sha,
        "ahead_commits": ahead_commits,
        "dirty": bool(dirty_files),
        "dirty_files": dirty_files,
        "valid_base": valid_base,
        "can_return": not dirty_files and head_sha != baseline_sha and valid_base and not _is_locked(fields or []),
        "failed_task_ids": [task["id"] for task in tasks if task["status"] == TaskStatus.FAILED.value],
        "pending_task_ids": [task["id"] for task in tasks if task["status"] == TaskStatus.PENDING.value],
    }


def prepare_takeover_worktree(
    store: StateStore, repo: Path, cfg: BatonConfig, run_id: str, *, actor: str = "engine",
    _conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Check out the failed milestone branch and record its baseline for this failure."""
    # Serialize Git registration and baseline recording across the engine and Studio processes.
    with (nullcontext(_conn) if _conn is not None else store._connect()) as conn:
        if _conn is None:
            conn.execute("PRAGMA busy_timeout = 60000")  # A concurrent preparation can be checking out a large tree.
            conn.execute("BEGIN IMMEDIATE")
        run = store._find_run_row(conn, run_id)
        if run is None or run["status"] != RunStatus.FAILED.value:
            raise HandoffConflictError("RUN_NOT_FAILED", "Run is not failed.")
        run_id = run["id"]
        resolved = (
            _failed_milestone_with_sha(store, repo, run_id, _conn=conn)
            if Path(run["repo_path"]).resolve() == repo.resolve()
            else None
        )
        if resolved is None:
            raise HandoffConflictError("HANDOFF_UNAVAILABLE", "No failed milestone branch is available for handoff.")
        milestone, head_sha = resolved
        milestone_id, branch_name = milestone["id"], milestone["branch_name"]
        branch_ref = f"refs/heads/{branch_name}"
        events = _read_events(store, run_id, _conn=conn)
        prepared = _first_prepared(events, milestone_id)
        wt_path, fields, git_dir = _locate_takeover(repo, cfg, run_id, milestone, events, _linked_worktrees(repo))
        # See release_takeover. The engine prepares a takeover after every failure, and must leave the next retry its branch.
        if actor != "engine" and git_dir and (git_dir / _RELEASED_MARKER).exists() and "detached" in fields:
            git_ops._run_git(wt_path, ["switch", "--no-guess", branch_name])
            fields = _linked_worktrees(repo).get(wt_path)
        if fields is not None and f"branch {branch_ref}" not in fields:
            raise HandoffConflictError("INVALID_HANDOFF_BASE", f"Takeover worktree is not on branch {branch_name!r}.")
        if fields is not None and wt_path.is_dir():
            owner = _read_worktree_owner(wt_path, git_dir)
            if owner is not None and owner != run_id:
                raise HandoffConflictError(
                    "HANDOFF_UNAVAILABLE", f"Takeover worktree '{wt_path}' belongs to another run.",
                )
        needs_checkout = fields is None or not wt_path.is_dir()
        preset_kwargs = {"worktree_settings": cfg.worktree} if cfg.worktree.explicit else {}
        if needs_checkout:
            if fields is not None:
                git_ops.remove_worktree(repo, wt_path, expected_branch=branch_name, **preset_kwargs)
            elif wt_path.exists() or git_ops._is_link_or_reparse(wt_path):
                if git_ops._is_link_or_reparse(wt_path) or not wt_path.is_dir() or any(wt_path.iterdir()):
                    raise HandoffConflictError(
                        "HANDOFF_UNAVAILABLE", f"Takeover path '{wt_path}' already exists and is not empty.",
                    )
            try:
                git_ops.release_milestone_branch(repo, branch_name)
                git_ops.create_takeover_worktree(repo, wt_path, branch_name, **preset_kwargs)
            except git_ops.GitError:
                wt_path, fields, _ = _locate_takeover(repo, cfg, run_id, milestone, events, _linked_worktrees(repo))
                if fields is None or not wt_path.is_dir() or f"branch {branch_ref}" not in fields:
                    raise
        _write_worktree_owner(wt_path, run_id)
        if needs_checkout or prepared is None:
            # A commit made here that a retry could not take in still belongs to this hand-back.
            state = store._repair_state(conn, rr.NodeKey(run_id, "milestone", milestone_id))
            if (state and state.candidate.candidate_sha != head_sha
                    and _is_ancestor(repo, state.candidate.candidate_sha, head_sha)):
                head_sha = _integrated_base(repo, branch_ref, state, events)
            store._log_event_in_conn(
                conn, run_id, "handoff_worktree_prepared", actor=actor, milestone_id=milestone_id,
                message=f"Prepared takeover worktree for {milestone_id} at {wt_path}",
                payload={
                    "milestone_id": milestone_id,
                    "branch_name": branch_name,
                    "worktree_path": str(wt_path),
                    "baseline_sha": _baseline_sha(prepared, head_sha),
                    "failure_epoch": diagnosis.failure_epoch(events),
                },
            )
    info = inspect_handoff(store, repo, cfg, run_id, _conn=_conn)
    if info is None:
        raise HandoffConflictError("HANDOFF_UNAVAILABLE", "The failed milestone branch is no longer available.")
    return info


def _assert_clean(wt_path: Path) -> None:
    dirty_files = git_ops.list_uncommitted_files(wt_path)
    if dirty_files:
        raise HandoffConflictError(
            "WORKTREE_DIRTY", "Takeover worktree has uncommitted changes.", {"dirty_files": dirty_files},
        )


def _removable_takeovers(
    store: StateStore, repo: Path, cfg: BatonConfig, run_id: str, *, refuse_dirty: bool = True,
) -> list[tuple[Path, str | None]]:
    """Preflight all checkouts and return the branches Git must still find when removing them."""
    run = _read_run(store, run_id)
    if run is None:
        return []
    if Path(run["repo_path"]).resolve() != repo.resolve():
        raise HandoffConflictError("HANDOFF_UNAVAILABLE", "Run belongs to a different repository.")
    milestones = store.get_milestones(run["id"])
    if not milestones or not git_ops.is_git_repository(repo):
        return []
    worktrees = _linked_worktrees(repo)
    events = store.get_events(run["id"], limit=-1)
    has_own_prepare = any(ev["kind"] == "handoff_worktree_prepared" for ev in events)
    stopped = run["status"] == RunStatus.SUPERSEDED
    takeovers = []
    for milestone in milestones:
        path, fields, git_dir = _locate_takeover(repo, cfg, run["id"], milestone, events, worktrees)
        if fields is None:
            continue
        owner = _read_worktree_owner(path, git_dir)
        if owner is not None and owner != run["id"]:
            continue
        if owner is None and git_dir and "detached" in fields and (git_dir / _RELEASED_MARKER).exists():
            continue  # its files belong to a person, see release_takeover
        if owner is None and not has_own_prepare:
            with store._connect() as conn:
                other_prepared = conn.execute(
                    "SELECT 1 FROM events WHERE run_id != ? AND kind = 'handoff_worktree_prepared' "
                    "AND instr(payload_json, ?) > 0 LIMIT 1",
                    (run["id"], milestone["id"]),
                ).fetchone()
            if other_prepared is not None:
                continue
        # Repeating a stop may find a new checkout at the old path, even on the same branch.
        if stopped and git_dir and owner is None:
            raise HandoffConflictError("INVALID_HANDOFF_BASE", f"Cannot verify ownership of takeover '{path}'.")
        if refuse_dirty and path.is_dir():
            _assert_clean(path)
        branch = milestone["branch_name"] if refuse_dirty or stopped else None
        if (refuse_dirty or stopped) and (not branch or f"branch refs/heads/{branch}" not in fields):
            raise HandoffConflictError("INVALID_HANDOFF_BASE", f"Takeover worktree is not on branch {branch!r}.")
        if _is_locked(fields):
            raise git_ops.GitError(f"Worktree '{path}' is locked")
        takeovers.append((path, branch))
    return takeovers


def assert_takeover_worktrees_clean(store: StateStore, repo: Path, cfg: BatonConfig, run_id: str) -> None:
    """Read-only preflight for protected release of the run's takeover checkouts."""
    _removable_takeovers(store, repo, cfg, run_id, refuse_dirty=True)


def handoff_operations(repo: Path, branch: str, baseline: str, head: str) -> dict[str, str]:
    """Derive the exact operations from immutable commits, including both ends of a rename."""
    if (not all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", value) for value in (baseline, head))
            or baseline == head
            or git_ops.resolve_ref_sha(repo, "refs/heads/" + branch) != head
            or not _is_ancestor(repo, baseline, head)):
        raise diagnosis.DiagnosisError("handoff_changed", "Handoff branch, base or candidate changed.")
    raw = git_ops._run_git(repo, ["diff", "--no-ext-diff", "--no-textconv", "--find-renames=50%", "-l0",
                                  "--name-status", "-z", baseline, head, "--"]).stdout
    changed = {}
    fields = iter(raw.rstrip("\0").split("\0") if raw else ())
    for status in fields:
        operation = {"R": "rename", "A": "create", "M": "modify", "D": "delete"}.get(status[:1])
        if not operation:
            raise diagnosis.DiagnosisError("handoff_changed", "Unsupported handoff change type.")
        for _ in range(2 if operation == "rename" else 1):
            name = next(fields, "")
            if not name or name in changed or "\\" in name or git_ops._is_ephemeral_artifact(name):
                raise diagnosis.DiagnosisError("handoff_changed", "Invalid, ambiguous or protected handoff path.")
            changed[name] = operation
    return changed


def changed_files_between(repo: Path, baseline_sha: str, head_sha: str) -> tuple[str, ...]:
    """Return normalized paths changed between two commits on the handoff branch."""
    if not baseline_sha or not head_sha or baseline_sha == head_sha:
        return ()
    try:
        # A rename moves ownership of both names, so list each side.
        proc = git_ops._run_git(
            repo, ["diff", "--no-renames", "--name-only", "-z", f"{baseline_sha}..{head_sha}"], check=False,
        )
    except git_ops.GitError:
        return ()
    if proc.returncode != 0:
        return ()
    return tuple(
        part.replace("\\", "/").removeprefix("./")
        for part in proc.stdout.split("\0")
        if part
    )


def release_takeover(repo: Path, wt_path: Path) -> None:
    """Free the milestone branch and keep the folder. The run ignores it until someone switches it back to the branch."""
    git_ops.require_repair_worktree(repo, wt_path)
    git_dir = _worktree_git_dir(wt_path)
    if git_dir is None:
        raise git_ops.GitError(f"Cannot resolve git dir for takeover worktree '{wt_path}'")
    git_ops._run_git(wt_path, ["update-ref", "--no-deref", "HEAD", "HEAD"])  # detach without a checkout
    owner_marker = git_dir / _OWNER_MARKER
    released_marker = git_dir / _RELEASED_MARKER
    if owner_marker.exists():
        atomic_replace(owner_marker, released_marker)
    else:
        released_marker.write_text("", encoding="utf-8")


def cleanup_takeover_worktrees(
    store: StateStore, repo: Path, cfg: BatonConfig, run_id: str, *, refuse_dirty: bool = True,
) -> None:
    """Release the run's takeover checkouts while retaining their milestone branches."""
    for wt_path, branch_name in _removable_takeovers(store, repo, cfg, run_id, refuse_dirty=refuse_dirty):
        try:
            options: dict[str, Any] = {"worktree_settings": cfg.worktree} if cfg.worktree.explicit else {}
            if branch_name and not refuse_dirty:
                options["force"] = True  # Stop may discard changes only on the verified milestone branch.
            git_ops.remove_worktree(
                repo, wt_path, branch_name=None, expected_branch=branch_name,
                allow_detached=branch_name is None, discard_untracked_artifacts=refuse_dirty, **options,
            )
        except git_ops.WorktreeDirtyError as exc:
            _assert_clean(wt_path)
            raise HandoffConflictError(
                "WORKTREE_DIRTY", "Git refused to remove a modified takeover worktree.", {"dirty_files": []},
            ) from exc
        except git_ops.GitError as exc:
            if branch_name and "is not on expected branch" in str(exc):
                raise HandoffConflictError("INVALID_HANDOFF_BASE", str(exc)) from exc
            raise

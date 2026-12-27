"""只读优先的历史工作树安全盘点与清理工具（Step 6.5 M2）。

默认仅盘点分类输出，加 ``--apply`` 才执行：
- 仅清理同时满足：已登记附加工作树、未锁定、工作区干净、无子工作树、>=48h 无改动、
  无活跃进程占用、且所属状态库中对应运行已终结且无执行锁/待决/恢复义务；
- 删除前重新核验并先以仅新建方式创建 ``refs/vibebaton-archive/<YYYYMMDD>/<名称>-<路径哈希>-<提交>``，
  核对归档 SHA 后调用 ``git_ops.remove_worktree(..., force=False)``（不删分支，自动先拆 junction）；
- 对未登记的 ``<repo>-wt-*`` 空壳，拒绝重解析点空壳根，仅拆 ``web/node_modules`` junction 后逐级 ``rmdir``；
- 含未提交改动的工作树仅输出清单由用户决定，永不自动删除。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

REPO_SRC = Path(__file__).resolve().parents[1] / "src"
if str(REPO_SRC) not in sys.path:
    sys.path.insert(0, str(REPO_SRC))

from vibebaton import git_ops  # noqa: E402
from vibebaton.db import _is_lock_token_alive  # noqa: E402
from vibebaton.schemas import RunStatus, TaskStatus  # noqa: E402

_TERMINAL = {RunStatus.COMPLETED.value, RunStatus.FAILED.value, RunStatus.SUPERSEDED.value}
_ZERO_OID = "0" * 40


def _parse_worktrees(repo: Path) -> list[dict[str, Any]]:
    raw = git_ops._run_git(repo, ["worktree", "list", "--porcelain", "-z"]).stdout
    items: list[dict[str, Any]] = []
    for rec in raw.split("\0\0"):
        if not rec.strip():
            continue
        fields = [f for f in rec.split("\0") if f]
        if not fields or not fields[0].startswith("worktree "):
            continue
        info: dict[str, Any] = {
            "path": Path(fields[0][9:]).resolve(), "head": "", "branch": None,
            "locked": False, "prunable": False,
        }
        for f in fields[1:]:
            if f.startswith("HEAD "):
                info["head"] = f[5:]
            elif f.startswith("branch "):
                info["branch"] = f[7:].removeprefix("refs/heads/")
            elif f == "locked" or f.startswith("locked "):
                info["locked"] = True
            elif f == "prunable" or f.startswith("prunable "):
                info["prunable"] = True
        items.append(info)
    return items


def _read_db_blocks(db_path: Path) -> tuple[set[str], set[str], bool]:
    """Return (blocked_run_ids, blocked_worktree_paths, unreadable) for one state.sqlite."""
    if not db_path.is_file():
        return set(), set(), False
    blocked_runs: set[str] = set()
    blocked_paths: set[str] = set()
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return set(), set(), True
    try:
        with conn:
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "runs" in tables:
                for r in conn.execute("SELECT id, status FROM runs").fetchall():
                    if r["status"] not in _TERMINAL:
                        blocked_runs.add(r["id"])
            if "run_execution_locks" in tables:
                for r in conn.execute("SELECT run_id, token FROM run_execution_locks").fetchall():
                    if _is_lock_token_alive(r["token"]):
                        blocked_runs.add(r["run_id"])
            if "run_decisions" in tables:
                for r in conn.execute("SELECT run_id FROM run_decisions WHERE status='open'").fetchall():
                    blocked_runs.add(r["run_id"])
            passed_nodes: set[tuple[str, str, str]] = set()
            if "tasks" in tables:
                for r in conn.execute("SELECT run_id, id, status FROM tasks").fetchall():
                    if r["status"] == TaskStatus.PASSED.value:
                        passed_nodes.add((r["run_id"], "task", r["id"]))
            if "milestones" in tables:
                for r in conn.execute("SELECT run_id, id, status FROM milestones").fetchall():
                    if r["status"] == TaskStatus.PASSED.value:
                        passed_nodes.add((r["run_id"], "milestone", r["id"]))
            if "review_repair_state" in tables:
                for r in conn.execute("SELECT run_id, node_kind, target_id, state_json FROM review_repair_state").fetchall():
                    try:
                        st = json.loads(r["state_json"])
                    except (ValueError, TypeError, RecursionError):
                        blocked_runs.add(r["run_id"])
                        continue
                    if not isinstance(st, dict):
                        blocked_runs.add(r["run_id"])
                        continue
                    node_passed = (r["run_id"], r["node_kind"], r["target_id"]) in passed_nodes
                    if st.get("pending") or (st.get("merge_intent") and not node_passed):
                        blocked_runs.add(r["run_id"])
            if "events" in tables:
                for r in conn.execute(
                    "SELECT DISTINCT run_id, task_id FROM events WHERE kind IN ('phase_task_sealed', 'phase_task_heal') AND task_id IS NOT NULL"
                ).fetchall():
                    if (r["run_id"], "task", r["task_id"]) not in passed_nodes:
                        blocked_runs.add(r["run_id"])
            if "tasks" in tables:
                for r in conn.execute("SELECT run_id, worktree_path FROM tasks WHERE worktree_path IS NOT NULL").fetchall():
                    if r["run_id"] in blocked_runs:
                        try:
                            blocked_paths.add(str(Path(r["worktree_path"]).resolve()).lower())
                        except OSError:
                            pass
    except sqlite3.Error:
        return set(), set(), True
    finally:
        conn.close()
    return blocked_runs, blocked_paths, False


def _owner_db_paths(repo: Path, wt: Path) -> list[Path]:
    """Collect main repo state.sqlite plus any owner worktree's .baton/state.sqlite."""
    candidates: list[Path] = [repo / ".baton" / "state.sqlite"]
    parts = wt.parts
    for i, part in enumerate(parts):
        if part == ".baton" and i + 1 < len(parts) and parts[i + 1] == "worktrees":
            owner_db = Path(*parts[:i + 1]) / "state.sqlite"
            if owner_db not in candidates:
                candidates.append(owner_db)
    wt_db = wt / ".baton" / "state.sqlite"
    if wt_db.is_file() and wt_db not in candidates:
        candidates.append(wt_db)
    return candidates


def _latest_activity_mtime(wt: Path) -> float:
    """Latest mtime across worktree gitdir metadata (HEAD/logs/index) and worktree files."""
    latest = 0.0
    gitdir_proc = git_ops._run_git(wt, ["rev-parse", "--git-dir"], check=False)
    if gitdir_proc.returncode == 0 and gitdir_proc.stdout.strip():
        gd = Path(gitdir_proc.stdout.strip())
        if not gd.is_absolute():
            gd = (wt / gd).resolve()
        for rel in ("HEAD", "index", "logs/HEAD", "MERGE_HEAD", "REBASE_HEAD"):
            try:
                latest = max(latest, (gd / rel).lstat().st_mtime)
            except OSError:
                pass
    for root, dirs, files in os.walk(wt, followlinks=False):
        cur = Path(root)
        try:
            latest = max(latest, cur.lstat().st_mtime)
        except OSError:
            pass
        dirs[:] = [
            d for d in dirs
            if d not in (".git", "node_modules", "__pycache__", ".venv")
            and not git_ops._is_link_or_reparse(cur / d)
        ]
        for f in files:
            try:
                latest = max(latest, (cur / f).lstat().st_mtime)
            except OSError:
                pass
    return latest


def _is_empty_shell(path: Path, repo: Path) -> bool:
    """True if path (not a link itself) contains only empty dirs and/or web/node_modules junction to repo."""
    if git_ops._is_link_or_reparse(path):
        return False
    repo_nm = (repo / "web" / "node_modules").resolve()
    expected_nm = path / "web" / "node_modules"
    for root, dirs, files in os.walk(path, followlinks=False):
        cur = Path(root)
        if files:
            return False
        kept_dirs = []
        for d in dirs:
            child = cur / d
            if git_ops._is_link_or_reparse(child):
                try:
                    if child == expected_nm and child.resolve() == repo_nm:
                        continue
                except OSError:
                    pass
                return False
            kept_dirs.append(d)
        dirs[:] = kept_dirs
    return True


def _remove_empty_shell(path: Path, repo: Path) -> None:
    if git_ops._is_link_or_reparse(path) or path.parent.resolve() != repo.resolve().parent:
        raise RuntimeError(f"Refusing redirected or out-of-parent shell: {path}")
    if not _is_empty_shell(path, repo):
        raise RuntimeError(f"Refusing to remove non-empty shell directory: {path}")
    nm = path / "web" / "node_modules"
    if os.path.lexists(nm) and git_ops._is_link_or_reparse(nm):
        if nm.resolve() == (repo / "web" / "node_modules").resolve():
            os.rmdir(nm)
    for root, dirs, files in os.walk(path, topdown=False, followlinks=False):
        if files:
            raise RuntimeError(f"Refusing to remove non-empty shell directory: {root}")
        Path(root).rmdir()


def _archive_ref_name(wt_path: Path, head: str, date_tag: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", wt_path.name).strip("-") or "worktree"
    path_hash = hashlib.sha1(str(wt_path).lower().encode("utf-8")).hexdigest()[:8]
    return f"refs/vibebaton-archive/{date_tag}/{slug}-{path_hash}-{head[:8]}"


def _validate_age(min_age_hours: float) -> float:
    if not isinstance(min_age_hours, (int, float)) or not math.isfinite(min_age_hours) or min_age_hours < 0:
        raise ValueError(f"--min-age-hours must be a finite non-negative number, got {min_age_hours!r}")
    return float(min_age_hours)


def audit_worktrees(repo: Path, *, min_age_hours: float = 48.0) -> dict[str, list[dict[str, Any]]]:
    min_age_hours = _validate_age(min_age_hours)
    repo = repo.resolve()
    entries = _parse_worktrees(repo)
    registered = {e["path"] for e in entries}
    db_cache: dict[Path, tuple[set[str], set[str], bool]] = {}
    cutoff = time.time() - min_age_hours * 3600.0

    def get_db(db_path: Path) -> tuple[set[str], set[str], bool]:
        if db_path not in db_cache:
            db_cache[db_path] = _read_db_blocks(db_path)
        return db_cache[db_path]

    result: dict[str, list[dict[str, Any]]] = {
        "eligible_worktrees": [], "eligible_shells": [], "dirty_worktrees": [], "kept_worktrees": [],
    }
    for entry in entries[1:]:
        wt: Path = entry["path"]
        rec = {"path": str(wt), "branch": entry["branch"], "head": entry["head"]}
        if entry["locked"]:
            result["kept_worktrees"].append({**rec, "reason": "locked"})
            continue
        if not wt.exists():
            result["kept_worktrees"].append({**rec, "reason": "missing_prunable"})
            continue
        if not re.fullmatch(r"[0-9a-fA-F]{40}", entry["head"] or ""):
            result["kept_worktrees"].append({**rec, "reason": "missing_head_sha"})
            continue
        if any(other != wt and other.is_relative_to(wt) for other in registered):
            result["kept_worktrees"].append({**rec, "reason": "has_child_worktree"})
            continue
        if (wt / ".baton" / "state.sqlite").is_file():
            result["kept_worktrees"].append({**rec, "reason": "contains_local_state_db"})
            continue
        blocked_reason = None
        for db_path in _owner_db_paths(repo, wt):
            b_runs, b_paths, unreadable = get_db(db_path)
            if unreadable:
                blocked_reason = "state_db_unreadable"
                break
            short_blocked = {rid[-6:] for rid in b_runs if len(rid) >= 6}
            if str(wt).lower() in b_paths or any(part in short_blocked for part in wt.parts):
                blocked_reason = "active_or_unresolved_run"
                break
        if blocked_reason:
            result["kept_worktrees"].append({**rec, "reason": blocked_reason})
            continue
        status = git_ops._run_git(wt, ["--no-optional-locks", "status", "--porcelain"], check=False)
        if status.returncode != 0:
            result["kept_worktrees"].append({**rec, "reason": "status_error"})
            continue
        if status.stdout.strip():
            result["dirty_worktrees"].append({**rec, "reason": "dirty"})
            continue
        if _latest_activity_mtime(wt) > cutoff:
            result["kept_worktrees"].append({**rec, "reason": f"modified_within_{int(min_age_hours)}h"})
            continue
        result["eligible_worktrees"].append(rec)

    prefix = f"{repo.name}-wt-"
    if repo.parent.is_dir():
        for child in sorted(repo.parent.iterdir()):
            if git_ops._is_link_or_reparse(child) or not child.is_dir() or not child.name.startswith(prefix):
                continue
            resolved = child.resolve()
            if resolved != child.absolute() or resolved in registered or any(other.is_relative_to(resolved) for other in registered):
                continue
            if _is_empty_shell(child, repo):
                result["eligible_shells"].append({"path": str(child), "reason": "unregistered_empty_shell"})
            else:
                result["kept_worktrees"].append({"path": str(child), "reason": "unregistered_non_empty"})
    return result


def apply_cleanup(repo: Path, audit: dict[str, list[dict[str, Any]]], *, min_age_hours: float = 48.0) -> dict[str, list[dict[str, Any]]]:
    repo = repo.resolve()
    date_tag = dt.date.today().strftime("%Y%m%d")
    applied: dict[str, list[dict[str, Any]]] = {"removed_worktrees": [], "removed_shells": [], "errors": []}
    # Re-audit right before applying to close TOCTOU window.
    fresh = audit_worktrees(repo, min_age_hours=min_age_hours)
    fresh_wts = {item["path"]: item for item in fresh["eligible_worktrees"]}
    fresh_shells = {item["path"] for item in fresh["eligible_shells"]}

    for item in audit["eligible_worktrees"]:
        wt_key = item["path"]
        verified = fresh_wts.get(wt_key)
        if not verified or verified["head"] != item.get("head"):
            applied["errors"].append({**item, "error": "worktree_changed_before_apply"})
            continue
        wt = Path(wt_key)
        head = verified["head"]
        try:
            ref = _archive_ref_name(wt, head, date_tag)
            # Create-only update-ref: old-oid = 40 zeros fails if ref already exists.
            git_ops._run_git(repo, ["update-ref", ref, head, _ZERO_OID])
            if git_ops.resolve_ref_sha(repo, ref) != head:
                raise RuntimeError(f"Archive ref {ref} did not resolve to {head}")
            git_ops.remove_worktree(repo, wt, branch_name=None, force=False)
            applied["removed_worktrees"].append({**verified, "archive_ref": ref})
        except Exception as exc:  # noqa: BLE001
            applied["errors"].append({**verified, "error": str(exc)})
    for item in audit["eligible_shells"]:
        if item["path"] not in fresh_shells:
            applied["errors"].append({**item, "error": "shell_changed_before_apply"})
            continue
        shell = Path(item["path"])
        try:
            _remove_empty_shell(shell, repo)
            applied["removed_shells"].append(item)
        except Exception as exc:  # noqa: BLE001
            applied["errors"].append({**item, "error": str(exc)})
    return applied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe read-only-first VibeBaton worktree audit & cleanup.")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--min-age-hours", type=float, default=48.0)
    parser.add_argument("--apply", action="store_true", help="Archive refs and remove eligible worktrees/shells.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)
    min_age = _validate_age(args.min_age_hours)
    audit = audit_worktrees(args.repo, min_age_hours=min_age)
    output: dict[str, Any] = {"mode": "apply" if args.apply else "dry-run", "audit": audit}
    if args.apply:
        output["applied"] = apply_cleanup(args.repo, audit, min_age_hours=min_age)
    if args.as_json:
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(f"Mode: {output['mode']} (repo={args.repo.resolve()})")
        for key in ("eligible_worktrees", "eligible_shells", "dirty_worktrees", "kept_worktrees"):
            rows = audit[key]
            print(f"  {key}: {len(rows)}")
            for row in rows:
                extra = f" [{row.get('branch') or row.get('reason') or 'detached'}]"
                print(f"    - {row['path']}{extra}")
        if args.apply:
            ap = output["applied"]
            print(f"Applied: removed_worktrees={len(ap['removed_worktrees'])}, "
                  f"removed_shells={len(ap['removed_shells'])}, errors={len(ap['errors'])}")
    return 0 if not output.get("applied", {}).get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""只读优先的历史工作树安全盘点与清理工具（Step 6.5 M2）。

默认仅盘点分类输出，加 ``--apply`` 才执行：
- 仅清理同时满足：已登记附加工作树、未锁定、工作区干净、无子工作树、>=48h 无改动、
  且对应运行已终结且无执行锁/待决/恢复义务；
- 删除前先建 ``refs/vibebaton-archive/<YYYYMMDD>/<名称>`` 保护游离提交，
  调用 ``git_ops.remove_worktree(..., force=False)``（不删分支，自动先拆 junction）；
- 对未登记的 ``<repo>-wt-*`` 空壳，先拆 ``web/node_modules`` junction 再逐级 ``rmdir`` 空目录；
- 含未提交改动的工作树仅输出清单由用户决定，永不自动删除。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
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
from vibebaton.schemas import RunStatus  # noqa: E402

_TERMINAL = {RunStatus.COMPLETED.value, RunStatus.FAILED.value, RunStatus.SUPERSEDED.value}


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


def _active_run_blocks(repo: Path) -> tuple[set[str], set[str]]:
    """Return (blocked_run_ids, blocked_worktree_paths) from .baton/state.sqlite."""
    db_path = repo / ".baton" / "state.sqlite"
    if not db_path.is_file():
        return set(), set()
    blocked_runs: set[str] = set()
    blocked_paths: set[str] = set()
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return set(), set()
    with conn:
        for r in conn.execute("SELECT id, status FROM runs").fetchall():
            if r["status"] not in _TERMINAL:
                blocked_runs.add(r["id"])
        for tbl in ("run_execution_locks",):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone():
                for r in conn.execute(f"SELECT run_id FROM {tbl}").fetchall():
                    blocked_runs.add(r["run_id"])
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_decisions'").fetchone():
            for r in conn.execute("SELECT run_id FROM run_decisions WHERE status='open'").fetchall():
                blocked_runs.add(r["run_id"])
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='repair_nodes'").fetchone():
            for r in conn.execute("SELECT run_id, state_json FROM repair_nodes").fetchall():
                try:
                    st = json.loads(r["state_json"])
                    if st.get("pending") or st.get("merge_intent"):
                        blocked_runs.add(r["run_id"])
                except ValueError:
                    blocked_runs.add(r["run_id"])
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone():
            for r in conn.execute("SELECT run_id, worktree_path FROM tasks WHERE worktree_path IS NOT NULL").fetchall():
                if r["run_id"] in blocked_runs:
                    try:
                        blocked_paths.add(str(Path(r["worktree_path"]).resolve()).lower())
                    except OSError:
                        pass
    return blocked_runs, blocked_paths


def _latest_mtime(path: Path) -> float:
    mtimes = []
    for candidate in (path, path / ".git"):
        try:
            mtimes.append(candidate.lstat().st_mtime)
        except OSError:
            pass
    return max(mtimes) if mtimes else 0.0


def _is_empty_shell(path: Path, repo: Path) -> bool:
    """True if path contains only empty dirs and/or a web/node_modules junction to repo."""
    repo_nm = (repo / "web" / "node_modules").resolve()
    for root, dirs, files in os.walk(path, followlinks=False):
        cur = Path(root)
        if files:
            return False
        kept_dirs = []
        for d in dirs:
            child = cur / d
            if git_ops._is_link_or_reparse(child):
                try:
                    if child.resolve() == repo_nm:
                        continue
                except OSError:
                    pass
                return False
            kept_dirs.append(d)
        dirs[:] = kept_dirs
    return True


def _remove_empty_shell(path: Path, repo: Path) -> None:
    nm = path / "web" / "node_modules"
    if os.path.lexists(nm) and git_ops._is_link_or_reparse(nm):
        if nm.resolve() == (repo / "web" / "node_modules").resolve():
            os.rmdir(nm)
    for root, dirs, files in os.walk(path, topdown=False, followlinks=False):
        if files:
            raise RuntimeError(f"Refusing to remove non-empty shell directory: {root}")
        Path(root).rmdir()


def _archive_ref_name(wt_path: Path, date_tag: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", wt_path.name).strip("-") or "worktree"
    return f"refs/vibebaton-archive/{date_tag}/{slug}"


def audit_worktrees(repo: Path, *, min_age_hours: float = 48.0) -> dict[str, list[dict[str, Any]]]:
    repo = repo.resolve()
    entries = _parse_worktrees(repo)
    registered = {e["path"] for e in entries}
    blocked_runs, blocked_paths = _active_run_blocks(repo)
    cutoff = time.time() - min_age_hours * 3600.0
    short_blocked = {rid[-6:] for rid in blocked_runs if len(rid) >= 6}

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
        if any(other != wt and other.is_relative_to(wt) for other in registered):
            result["kept_worktrees"].append({**rec, "reason": "has_child_worktree"})
            continue
        if str(wt).lower() in blocked_paths or any(part in short_blocked for part in wt.parts):
            result["kept_worktrees"].append({**rec, "reason": "active_or_unresolved_run"})
            continue
        status = git_ops._run_git(wt, ["status", "--porcelain"], check=False)
        if status.returncode != 0:
            result["kept_worktrees"].append({**rec, "reason": "status_error"})
            continue
        if status.stdout.strip():
            result["dirty_worktrees"].append({**rec, "reason": "dirty"})
            continue
        if _latest_mtime(wt) > cutoff:
            result["kept_worktrees"].append({**rec, "reason": f"modified_within_{int(min_age_hours)}h"})
            continue
        result["eligible_worktrees"].append(rec)

    prefix = f"{repo.name}-wt-"
    if repo.parent.is_dir():
        for child in sorted(repo.parent.iterdir()):
            if not child.is_dir() or not child.name.startswith(prefix):
                continue
            resolved = child.resolve()
            if resolved in registered or any(other.is_relative_to(resolved) for other in registered):
                continue
            if _is_empty_shell(resolved, repo):
                result["eligible_shells"].append({"path": str(resolved), "reason": "unregistered_empty_shell"})
            else:
                result["kept_worktrees"].append({"path": str(resolved), "reason": "unregistered_non_empty"})
    return result


def apply_cleanup(repo: Path, audit: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    repo = repo.resolve()
    date_tag = dt.date.today().strftime("%Y%m%d")
    applied: dict[str, list[dict[str, Any]]] = {"removed_worktrees": [], "removed_shells": [], "errors": []}
    for item in audit["eligible_worktrees"]:
        wt = Path(item["path"])
        try:
            ref = _archive_ref_name(wt, date_tag)
            if item.get("head"):
                git_ops._run_git(repo, ["update-ref", ref, item["head"]])
            git_ops.remove_worktree(repo, wt, branch_name=None, force=False)
            applied["removed_worktrees"].append({**item, "archive_ref": ref})
        except Exception as exc:  # noqa: BLE001
            applied["errors"].append({**item, "error": str(exc)})
    for item in audit["eligible_shells"]:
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
    audit = audit_worktrees(args.repo, min_age_hours=args.min_age_hours)
    output: dict[str, Any] = {"mode": "apply" if args.apply else "dry-run", "audit": audit}
    if args.apply:
        output["applied"] = apply_cleanup(args.repo, audit)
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

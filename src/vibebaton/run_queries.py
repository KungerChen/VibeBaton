"""Shared strictly read-only run query, triage, and facts helpers.

Used by Studio assistant tools and HTTP read paths without advancing cursors,
reaping execution locks, or writing events.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from sqlite3 import Connection
from types import SimpleNamespace
from typing import Any

from . import blocking, credentials, db, diagnosis, evidence, git_ops, handoff, report
from .config import BatonConfig
from .db import StateStore
from .schemas import RunStatus

_INACTIVE_TRIAGE_STATUSES = frozenset({"SUPERSEDED", "COMPLETED", "PENDING"})


class ReadOnlyRunStore(StateStore):
    """Use workspace-scoped StateStore readers without running executor lock recovery."""

    def __init__(self, store: StateStore) -> None:
        self.db_path = store.db_path
        self.workspace = store.workspace

    def _reap_stale_locks_safely(self, conn: Connection) -> None:
        """Never reap or mutate locks from a read-only query path."""


def event_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    """Parse an event row's payload_json into a dict, returning {} on malformed input."""
    try:
        value = json.loads(str(event.get("payload_json") or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def read_workspace_briefing_cursor(credentials_path: Path | None, workspace: Path) -> dict[str, Any]:
    """Read the workspace briefing cursor without creating or advancing any file."""
    cursor_file = credentials.default_credentials_path(credentials_path).parent / "briefing_cursors.json"
    try:
        raw = json.loads(cursor_file.read_text(encoding="utf-8"))
        entry = raw.get(str(workspace.resolve())) if isinstance(raw, dict) else None
        if isinstance(entry, dict) and type(entry.get("event_id")) is int and isinstance(entry.get("at"), (int, float)):
            return entry
    except (OSError, ValueError, RecursionError):
        pass
    return {"event_id": 0, "at": 0.0}


def read_rfc_snapshot(run: Mapping[str, Any], run_dir: Path) -> str | None:
    """Read a run's bounded RFC snapshot text if present inside the run directory."""
    snapshot = evidence.run_snapshot_path(run_dir, run.get("rfc_snapshot_path"))
    try:
        if snapshot is None or not snapshot.is_file():
            return None
        with snapshot.open("rb") as handle:
            data = handle.read(evidence.ARTIFACT_MAX_BYTES + 1)
        if len(data) > evidence.ARTIFACT_MAX_BYTES:
            return None
        return data.decode("utf-8")
    except (OSError, ValueError):
        return None


def approval_summary(
    store: StateStore,
    run_id: str,
    run: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Summarize the latest final-gate approval attempt without mutating state."""
    start = next((event for event in reversed(events) if event.get("kind") == "final_gate_started"), None)
    if start is None:
        return None
    started = event_payload(start)
    approval_id = started.get("approval_id")
    start_id = int(start["id"])

    terminal: tuple[str, dict[str, Any]] | None = None
    gate: dict[str, Any] | None = None
    gates: list[dict[str, Any]] = []
    superseded = False
    for event in events:
        if int(event["id"]) <= start_id:
            continue
        kind = event.get("kind")
        if kind in ("final_gate_rolled_back", "lineage_rolled_back"):
            superseded = True
            continue
        payload = event_payload(event)
        if kind in ("final_gate_approved", "final_gate_failed"):
            if terminal is None and payload.get("approval_id") == approval_id:
                terminal = (str(kind), payload)
            elif kind == "final_gate_approved":
                superseded = True
        elif terminal is None and payload.get("scope") == "final" and payload.get("target_id") == run_id:
            if kind == "gate_receipt":
                gates.append({
                    "command": payload.get("command"),
                    "exit_code": payload.get("exit_code"),
                    "duration_sec": payload.get("duration_sec"),
                })
            elif kind == "gate_started" and payload.get("approval_id") == approval_id:
                gate = {
                    key: payload.get(key)
                    for key in ("index", "total", "command", "log_key", "timeout_sec")
                }
                gate.update(started_at=event["created_at"], event_id=event["id"])

    live_running = False
    if terminal is None:
        with store._connect() as conn:
            live_running = any(row["id"] == start_id for row in store._live_background_approvals(conn, run_id))

    summary: dict[str, Any] = {
        "approval_id": approval_id,
        "started_at": start["created_at"],
        "result_sha": started.get("result_sha"),
        "gates": gates,
    }
    if live_running:
        summary["state"] = "running"
        summary["phase"] = "gating" if gate is not None else "integrating"
        if gate is not None:
            summary["gate"] = gate
    elif terminal is not None and terminal[0] == "final_gate_approved" and not superseded:
        summary["state"] = "succeeded"
    elif terminal is not None and terminal[0] == "final_gate_failed" and not superseded:
        summary["state"] = "failed"
        for key in ("code", "error", "details"):
            if key in terminal[1]:
                summary[key] = terminal[1][key]
    elif superseded:
        summary["state"] = "superseded"
    elif run["status"] == RunStatus.READY_FOR_FINAL_GATE.value and run["result_sha"] == started.get("result_sha"):
        summary["state"] = "interrupted"
    else:
        summary["state"] = "unknown"
    return summary


def _open_decisions_with_scope(
    store: ReadOnlyRunStore,
    run_id: str,
    tasks: list[dict[str, Any]],
    milestones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    decisions = store.list_open_decisions(run_id)
    if not decisions:
        return []
    payloads = store.waiting_decision_payloads(run_id)
    result: list[dict[str, Any]] = []
    for decision in decisions:
        opening = payloads.get(decision["decision_id"], {})
        item: dict[str, Any] = {
            "decision_id": decision["decision_id"],
            "milestone_id": decision["milestone_id"],
            "task_id": decision["task_id"],
            "created_at": decision["created_at"],
            "blocked": blocking.blocked_scope(
                tasks, milestones, task_id=decision["task_id"], milestone_id=decision["milestone_id"],
            ),
        }
        if decision.get("policy_version") is not None:
            item["policy_version"] = decision["policy_version"]
        if isinstance(opening.get("reason"), str):
            item["reason"] = opening["reason"]
        result.append(item)
    return result


def _diagnosis_round_status(
    events: list[dict[str, Any]],
    failed_now: bool,
    *,
    now: float | None = None,
) -> tuple[int, bool | None]:
    epoch = diagnosis.failure_epoch(events)
    entries = diagnosis.diagnosis_entries(events, failed_now, now=now)
    if not entries:
        return epoch, None
    latest = entries[-1]
    matches = latest.get("failure_epoch") == epoch and not latest.get("superseded")
    return epoch, bool(matches)


def _classify_triage_state(
    status: str,
    tasks: list[dict[str, Any]],
    open_decisions: list[dict[str, Any]],
    has_pending_signoff: bool,
    *,
    has_dead_lock: bool = False,
) -> tuple[str, bool]:
    if (
        open_decisions
        or status == RunStatus.WAITING_HUMAN.value
        or has_pending_signoff
        or any(str(task.get("status") or "").upper() == "WAITING_HUMAN" for task in tasks)
    ):
        return "waiting_decision", True
    if status == RunStatus.READY_FOR_FINAL_GATE.value:
        return "ready_for_signoff", True
    if status in (RunStatus.FAILED.value, RunStatus.PAUSED.value) or (
        has_dead_lock and status in (RunStatus.RUNNING.value, RunStatus.PLANNING.value)
    ):
        return "waiting_recovery", True
    return "auto_waiting", False


def _run_triage_entry(
    store: ReadOnlyRunStore,
    run: Mapping[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    run_id = str(run["id"])
    status = str(run.get("status") or "").upper()
    tasks = store.get_tasks(run_id)
    milestones = store.get_milestones(run_id)
    events = store.get_events(run_id, limit=-1)
    open_decisions = _open_decisions_with_scope(store, run_id, tasks, milestones)
    with store._connect() as conn:
        has_pending_signoff = store._pending_milestone_signoff(conn, run_id) is not None
        lock = conn.execute("SELECT token FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone()
    has_dead_lock = bool(lock and not db._is_lock_token_alive(lock[0]))
    state, needs_human = _classify_triage_state(
        status, tasks, open_decisions, has_pending_signoff, has_dead_lock=has_dead_lock,
    )
    failure_epoch, matches_round = _diagnosis_round_status(events, status == RunStatus.FAILED.value, now=now)

    primary_task: str | None = None
    primary_milestone: str | None = None
    if open_decisions:
        primary_task = open_decisions[0]["task_id"]
        primary_milestone = open_decisions[0]["milestone_id"]
    else:
        failed_task = next((t for t in tasks if str(t.get("status") or "").upper() == "FAILED"), None)
        if failed_task is not None:
            primary_task = failed_task["id"]
            primary_milestone = failed_task["milestone_id"]
        else:
            failed_ms = next((m for m in milestones if str(m.get("status") or "").upper() == "FAILED"), None)
            if failed_ms is not None:
                primary_milestone = failed_ms["id"]

    entry: dict[str, Any] = {
        "run_id": run_id,
        "status": status,
        "state": state,
        "needs_human": needs_human,
        "open_decisions": open_decisions,
        "open_decision_count": len(open_decisions),
        "blocked": blocking.blocked_scope(
            tasks, milestones, task_id=primary_task, milestone_id=primary_milestone,
        ),
        "failure_epoch": failure_epoch,
        "diagnosis_matches_round": matches_round,
    }
    if status in (RunStatus.PAUSED.value, RunStatus.RUNNING.value, RunStatus.PLANNING.value):
        entry["in_flight_review"] = report.derive_in_flight_review(events)
    return entry


def triage_snapshot(
    store: StateStore,
    cursor: dict[str, Any] | None,
    *,
    limit: int = 20,
    now: float | None = None,
) -> dict[str, Any]:
    """Build inbox, briefing, and 4-state triage strictly without writes."""
    ro_store = ReadOnlyRunStore(store)
    triage: list[dict[str, Any]] = []
    for run in ro_store.list_runs(limit=limit):
        if run.get("archived_at") is not None:
            continue
        if str(run.get("status") or "").upper() in _INACTIVE_TRIAGE_STATUSES:
            continue
        triage.append(_run_triage_entry(ro_store, run, now=now))
    return {
        "inbox": report.derive_inbox(ro_store, limit=limit, now=now),
        "briefing": report.derive_briefing(ro_store, cursor, limit=limit, now=now),
        "triage": triage,
    }


def _collect_quotas(store: ReadOnlyRunStore) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in store.get_all_quotas():
        remaining = float(item.get("remaining_sec") or 0.0)
        rows.append({
            "provider": item.get("provider"),
            "quota_kind": item.get("quota_kind") or "",
            "remaining_sec": remaining,
            "in_cooldown": remaining > 0,
            "reset_at": float(item.get("reset_at") or 0.0),
            "rate_limit_summary": item.get("rate_limit_summary") or "",
        })
    return rows


def _collect_node_models(
    events: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    milestones: list[dict[str, Any]],
) -> dict[str, dict[str, dict[str, str]]]:
    task_models: dict[str, dict[str, str]] = {}
    for task in tasks:
        chosen = {k: v for k, v in asdict(diagnosis.node_models(events, "task", task["id"])).items() if v is not None}
        if chosen:
            task_models[task["id"]] = chosen
    milestone_models: dict[str, dict[str, str]] = {}
    for milestone in milestones:
        chosen = {
            k: v for k, v in asdict(diagnosis.node_models(events, "milestone", milestone["id"])).items() if v is not None
        }
        if chosen:
            milestone_models[milestone["id"]] = chosen
    return {"tasks": task_models, "milestones": milestone_models}


def _collect_handoff(
    store: ReadOnlyRunStore,
    repo_root: Path,
    cfg: BatonConfig,
    run: Mapping[str, Any],
) -> dict[str, Any]:
    if str(run.get("status") or "").upper() != RunStatus.FAILED.value:
        return {"available": False, "reason": "run_not_failed", "state": None}
    if not git_ops.is_git_repository(repo_root):
        return {"available": False, "reason": "not_git_repository", "state": None}
    try:
        info = handoff.inspect_handoff(store, repo_root, cfg, str(run["id"]))
    except (OSError, ValueError, RuntimeError, handoff.HandoffConflictError, git_ops.GitError) as exc:
        return {"available": False, "reason": str(exc), "state": None}
    if info is None:
        return {"available": False, "reason": "no_failed_milestone_branch", "state": None}
    return {"available": True, "state": info}


def _collect_recovery_preview(
    store: ReadOnlyRunStore,
    repo_root: Path,
    cfg: BatonConfig,
    run_id: str,
) -> dict[str, Any]:
    try:
        from . import web_recovery

        loader = SimpleNamespace(current=cfg, path=None, _last_error=None)
        workspace = web_recovery._Workspace(store, repo_root, loader, 0)
        view = web_recovery._plan(workspace, run_id).view
    except Exception as exc:
        return {"available": False, "reason": str(exc)}
    # Strip plan_id so callers cannot treat a read-only preview hash as a submittable POST token.
    return {
        "available": True,
        "run_id": view.get("run_id"),
        "state": view.get("state"),
        "action": view.get("action"),
        "can_execute": bool(view.get("can_execute")),
        "problem": view.get("problem"),
        "next_step": view.get("next_step"),
        "preserved": view.get("preserved"),
        "paths": view.get("paths", []),
        "evidence": view.get("evidence", []),
        "cost": view.get("cost"),
    }


def _collect_evidence(run: Mapping[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    run_dir = Path(run["repo_path"]) / ".baton" / "runs" / str(run["id"])
    rfc_text = read_rfc_snapshot(run, run_dir)
    if rfc_text is None:
        return {"available": False, "reason": "no_rfc_snapshot", "summary": None, "rows": []}
    table = evidence.derive_evidence(rfc_text, events, run_dir=run_dir)
    rows = [
        {
            "index": row.get("index"),
            "text": row.get("text"),
            "state": row.get("state"),
            "result": row.get("result"),
            "source": row.get("source"),
            "missing_commands": row.get("missing_commands", []),
        }
        for row in table.get("criteria", [])
    ]
    return {"available": True, "summary": table.get("summary"), "rows": rows}


def run_facts(
    store: StateStore,
    repo_root: Path,
    cfg: BatonConfig,
    run_id: str,
) -> dict[str, Any] | None:
    """Gather comprehensive strictly read-only facts for one run."""
    ro_store = ReadOnlyRunStore(store)
    run = ro_store.get_run(run_id)
    if run is None:
        return None
    status = str(run.get("status") or "").upper()
    tasks = ro_store.get_tasks(run_id)
    milestones = ro_store.get_milestones(run_id)
    events = ro_store.get_events(run_id, limit=-1)
    open_decisions = _open_decisions_with_scope(ro_store, run_id, tasks, milestones)
    with ro_store._connect() as conn:
        has_pending_signoff = ro_store._pending_milestone_signoff(conn, run_id) is not None
        lock = conn.execute("SELECT token FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone()
    has_dead_lock = bool(lock and not db._is_lock_token_alive(lock[0]))
    state, needs_human = _classify_triage_state(
        status, tasks, open_decisions, has_pending_signoff, has_dead_lock=has_dead_lock,
    )
    failure_epoch, matches_round = _diagnosis_round_status(events, status == RunStatus.FAILED.value)

    return {
        "run_id": run_id,
        "status": status,
        "triage_state": state,
        "needs_human": needs_human,
        "failure_epoch": failure_epoch,
        "diagnosis_matches_round": matches_round,
        "open_decisions": open_decisions,
        "in_flight_review": report.derive_in_flight_review(events),
        "approval": approval_summary(ro_store, run_id, run, events),
        "evidence": _collect_evidence(run, events),
        "quotas": _collect_quotas(ro_store),
        "handoff": _collect_handoff(ro_store, repo_root, cfg, run),
        "node_models": _collect_node_models(events, tasks, milestones),
        "recovery_preview": _collect_recovery_preview(ro_store, repo_root, cfg, run_id),
    }

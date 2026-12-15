"""Read-only run evidence tools for the Studio assistant.

Importing this module registers its handlers in ``assistant_tools.REGISTRY``.
Handlers read the StateStore and recorded run files; none writes events.
"""

from __future__ import annotations

import codecs
import json
import locale
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Mapping, Sequence
from itertools import islice
from pathlib import Path, PureWindowsPath
from sqlite3 import Connection
from threading import Lock
from typing import Any, BinaryIO, TypedDict

from . import brainstorm, credentials, diagnosis, evidence, guided_session, live_output, report, signoff_diff
from .assistant_tools import (
    REGISTRY,
    RepoPathError,
    ToolContext,
    ToolDef,
    ToolResult,
    reject,
    resolve_repo_path,
)
from .assistant_tools_repo import (
    _DIFF_PAGE_LINES,
    _ArgumentError,
    _integer_argument,
    _reject_unknown,
    filter_matches,
    is_allowed_relative_path,
    paginate_diff_lines,
    read_text_file_page,
    validate_relative_filter_path,
)
from .case_export import redact_secrets
from .db import StateStore, run_directory
from .evidence import OUTPUT_TAIL_CHARS, gate_receipts
from .gate_log_io import open_gate_log
from .gates import read_gate_live_log
from .git_ops import _is_link_or_reparse
from .report import compute_run_limit_state
from .schemas import RunStatus, is_worktree_id
from .studio_locations import LOCATIONS, example_route, format_route

RECENT_EVENT_LIMIT = 20
GATE_LOG_PAGE_BYTES = 32 * 1024
LIVE_OUTPUT_PAGE_BYTES = 32 * 1024
_EVENT_PAGE_MAX = 100
_GIT_TIMEOUT_SEC = 10
_GIT = ("git", "--no-optional-locks", "-c", "core.quotepath=false")
_NO_WINDOW: dict[str, int] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
_LOG_KEY = re.compile(r"[A-Za-z0-9._-]+")
_LOG_REFERENCE = re.compile(r"event:[1-9][0-9]*")
_RUN_ID_SCHEMA = {"type": "string", "minLength": 1, "description": "The run ID shown in Studio."}
_LOG_ENCODING_CACHE_SIZE = 32
_log_encodings: dict[tuple[Path, int, int, int, int, str], str] = {}
_log_encodings_lock = Lock()


class _RunEvidenceStore(StateStore):
    """Use the existing workspace-scoped readers without running executor recovery."""

    def __init__(self, store: StateStore) -> None:
        # The caller already opened the database and initialized its schema.
        self.db_path = store.db_path
        self.workspace = store.workspace

    def _reap_stale_locks_safely(self, conn: Connection) -> None:
        """Leave executor recovery to callers responsible for run state changes."""


def _payload(event: Mapping[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(str(event.get("payload_json") or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _run_id_of(arguments: Mapping[str, object]) -> str | None:
    value = arguments.get("run_id")
    return value if isinstance(value, str) and value.strip() else None


def _gate_started_payload(event: Mapping[str, Any]) -> dict[str, Any] | None:
    if event.get("kind") != "gate_started":
        return None
    payload = _payload(event)
    log_key = payload.get("log_key")
    if not isinstance(log_key, str) or _LOG_KEY.fullmatch(log_key) is None:
        return None
    return {**payload, "event_id": event["id"]}


def _tool_log_key(started: Mapping[str, Any]) -> str:
    """Keep recorded keys callable even when the outbound redactor would mask them."""
    log_key = started["log_key"]
    return f"event:{started['event_id']}" if redact_secrets(log_key, None)[1] else log_key


def _paired_starts(events: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Pair every gate receipt with the gate_started event of its own execution batch.

    Scope, target and command must all match. A batch restarts its command index at 1, so a
    started event that repeats or lowers the index for the same scope and target ends the
    previous batch: its unmatched starts are dropped and a retry's receipt cannot borrow the
    interrupted attempt's log key.
    """
    pending: list[dict[str, Any]] = []
    paired: dict[int, dict[str, Any]] = {}
    last_index: dict[tuple[Any, Any], int] = {}
    for event in events:
        started = _gate_started_payload(event)
        if started is not None:
            key = (started.get("scope"), started.get("target_id"))
            index = started.get("index")
            index = index if type(index) is int else None
            previous = last_index.get(key)
            if index is not None and (index == 1 or (previous is not None and index <= previous)):
                pending = [item for item in pending if (item.get("scope"), item.get("target_id")) != key]
            pending.append(started)
            if index is not None:
                last_index[key] = index
            continue
        if event.get("kind") != "gate_receipt":
            continue
        receipt = _payload(event)
        if not isinstance(receipt.get("command"), str) or type(receipt.get("exit_code")) is not int:
            continue
        for index, candidate in enumerate(pending):
            if (
                candidate.get("command") == receipt["command"]
                and candidate.get("scope") == receipt.get("scope")
                and candidate.get("target_id") == receipt.get("target_id")
            ):
                paired[int(event["id"])] = pending.pop(index)
                break
    return paired


_PENDING_FINAL_GATE = re.compile(r"Ready for L0 final gate review before merging to '(\S+)'\.")


def _current_summary(run: Mapping[str, object], events: Sequence[Mapping[str, object]] | None) -> str:
    """The run summary as of now. The stored text is written when the run reaches the final gate and is
    never rewritten, so a later approval or rollback is applied here from the final gate events."""
    summary = str(run["summary"] or "")
    if not _PENDING_FINAL_GATE.search(summary):
        return summary
    gate = next((event for event in reversed(events or ())
                 if event["kind"] in ("final_gate_approved", "final_gate_rolled_back")), None)
    if gate is None:
        return summary
    if gate["kind"] == "final_gate_approved":
        return _PENDING_FINAL_GATE.sub(
            lambda match: f"The final gate was approved and the run was merged into '{match.group(1)}'.", summary)
    return _PENDING_FINAL_GATE.sub("The final gate approval was later rolled back.", summary)


def _get_run_state(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Report the run, its milestone and task states, recent events, and limit usage."""
    name = "get_run_state"
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    store = _RunEvidenceStore(context.store)
    run = store.get_run(run_id)
    if run is None:
        return reject(name, f"Run {run_id!r} not found.")

    events = store.get_events(run_id, limit=-1)
    limit_state = compute_run_limit_state(events)
    return ToolResult(ok=True, data={
        "run": {
            "run_id": run_id,
            "status": run["status"],
            "mode": run["mode"],
            "summary": _current_summary(run, events),
            "created_at": run["created_at"],
            "finished_at": run["finished_at"],
        },
        "milestones": [
            {
                "milestone_id": milestone["id"],
                "title": milestone["title"],
                "status": milestone["status"],
                "branch_name": milestone["branch_name"],
            }
            for milestone in store.get_milestones(run_id)
        ],
        "tasks": [
            {
                "task_id": task["id"],
                "milestone_id": task["milestone_id"],
                "title": task["title"],
                "status": task["status"],
                "attempts": int(task["attempts"] or 0),
            }
            for task in store.get_tasks(run_id)
        ],
        # Oldest to newest within the bound; the first entry is not the start of the run.
        "recent_events": [
            {
                "event_id": event["id"],
                "kind": event["kind"],
                "actor": event["actor"],
                "task_id": event["task_id"],
                "milestone_id": event["milestone_id"],
                "message": event["message"],
                "created_at": event["created_at"],
            }
            for event in events[-RECENT_EVENT_LIMIT:]
        ],
        "recent_event_limit": RECENT_EVENT_LIMIT,
        "limit_usage": {key: limit_state[key] for key in ("limits", "usage", "reached")},
    })


def _get_task_detail(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Report one task's spec, attempts, error, and gate receipts with their log keys."""
    name = "get_task_detail"
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        return reject(name, "task_id must be a non-empty string.")
    store = _RunEvidenceStore(context.store)
    if store.get_run(run_id) is None:
        return reject(name, f"Run {run_id!r} not found.")
    task = store.get_task(run_id, task_id)
    if task is None:
        return reject(name, f"Task {task_id!r} not found in run {run_id!r}.")

    try:
        spec = json.loads(task["spec_json"] or "{}")
    except ValueError:
        spec = {}
    if not isinstance(spec, dict):
        spec = {}
    allowed = spec.get("allowed_paths")
    allowed_paths = [str(path) for path in allowed] if isinstance(allowed, list) else []

    events = store.get_events(run_id, task_id=task_id, limit=-1)
    paired = _paired_starts(events)
    receipts: list[dict[str, object]] = []
    for receipt in gate_receipts(events):
        started = paired.get(receipt["event_id"])
        receipts.append({
            "command": receipt["command"],
            "exit_code": receipt["exit_code"],
            "duration_sec": receipt["duration_sec"],
            "output_tail": receipt["output_tail"],
            "log_key": _tool_log_key(started) if started is not None else None,
        })

    return ToolResult(ok=True, data={
        "run_id": run_id,
        "task_id": task_id,
        "milestone_id": task["milestone_id"],
        "title": task["title"],
        "status": task["status"],
        "role": task["current_role"],
        "spec": {"allowed_paths": allowed_paths, "verify_cmd": spec.get("verify_cmd")},
        "attempts": int(task["attempts"] or 0),
        "last_error": task["last_error"] or "",
        "receipts": receipts,
        "output_tail_note": (
            f"Each receipt stores up to {OUTPUT_TAIL_CHARS} characters from the end of the gate output. "
            "Use the receipt's log_key with get_gate_log when a key is available."
        ),
    })


def _validated_run_subpath(run: Mapping[str, Any], subdir: str, filename: str, label: str) -> Path | None:
    """Return a canonical regular file inside ``<run_dir>/<subdir>``, or None if absent.

    Raises ValueError with a caller-safe reason when run storage or the file is redirected
    or is not a regular file.
    """
    try:
        run_dir = run_directory(Path(run["repo_path"]), str(run["id"]))
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValueError("Run storage is redirected outside its designated directory.") from exc
    base_dir = run_dir / subdir
    try:
        if _is_link_or_reparse(base_dir) or base_dir.resolve() != base_dir:
            raise ValueError(f"{label} storage is redirected outside the run directory.")
        base_root = base_dir.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"{label} storage is unreadable.") from exc

    path = base_dir / filename
    try:
        if _is_link_or_reparse(path):
            raise ValueError(f"{label} file is redirected outside the run directory.")
        target = path.resolve(strict=True)
    except FileNotFoundError:
        return None
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"{label} file is unreadable.") from exc
    if target != path or target.parent != base_root:
        raise ValueError(f"{label} file is redirected outside the run directory.")
    try:
        if not stat.S_ISREG(target.stat().st_mode):
            raise ValueError(f"{label} file is not a regular file.")
    except OSError as exc:
        raise ValueError(f"{label} file is unreadable.") from exc
    return target


def _validated_gate_log_path(run: Mapping[str, Any], log_key: str) -> Path | None:
    """The canonical log file inside the run's gates directory, or None when it is absent."""
    return _validated_run_subpath(run, "gates", f"{log_key}.log", "Gate log")


def _validated_live_log_path(run: Mapping[str, Any], artifact_key: str) -> Path | None:
    """The canonical live-output file inside the run's live directory, or None when absent."""
    return _validated_run_subpath(run, "live", f"{artifact_key}.log", "Live output")


def _stored_receipt_tail(events: list[dict[str, Any]], log_key: str) -> str:
    """The stored output tail of the receipt paired with this gate_started log key."""
    paired = _paired_starts(events)
    for receipt in gate_receipts(events):
        started = paired.get(receipt["event_id"])
        if started is not None and started.get("log_key") == log_key:
            return receipt["output_tail"]
    return ""


def _gate_log_encoding(path: Path, handle: BinaryIO, info: os.stat_result) -> str:
    """Match the gate reader's UTF-8 preference across every page of a log."""
    if sys.platform != "win32":
        return "utf-8"
    fallback = locale.getpreferredencoding(False) or "mbcs"
    if codecs.lookup(fallback).name == "utf-8":
        return "utf-8"

    # Validate Windows logs once per file version. Keep only encoding decisions in memory.
    version = (path, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, fallback)
    with _log_encodings_lock:
        cached = _log_encodings.get(version)
    if cached is not None:
        return cached

    encoding = "utf-8"
    remaining = info.st_size
    decoder = codecs.getincrementaldecoder(encoding)()
    try:
        while remaining and (chunk := handle.read(min(remaining, GATE_LOG_PAGE_BYTES))):
            decoder.decode(chunk)
            remaining -= len(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        encoding = fallback

    with _log_encodings_lock:
        if len(_log_encodings) >= _LOG_ENCODING_CACHE_SIZE:
            del _log_encodings[next(iter(_log_encodings))]
        _log_encodings[version] = encoding
    return encoding


def _decode_page(raw: bytes, encoding: str, *, final: bool = False) -> tuple[int, str]:
    """Decode one page, consuming only bytes that form complete characters.

    An incomplete trailing character stays unconsumed so the next page starts on its first
    byte. The final page decodes what remains with replacement characters instead of stalling.
    """
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    text = decoder.decode(raw, final=final)
    if final:
        return len(raw), text
    pending, _ = decoder.getstate()
    return len(raw) - len(pending), text


class _GateLogPage(TypedDict):
    size: int
    text: str
    next_offset: int | None


class _OpenedGateLogPath(type(Path())):
    """Keep the log path for Path.open callers while opening only a validated descriptor."""

    _validated_fd: int

    def __index__(self) -> int:
        return self._validated_fd

    def __fspath__(self) -> str:
        raise OSError("Gate log pages must open the validated descriptor")


def _read_live_log_page(path: Path, offset: int) -> _GateLogPage:
    """Read one 32 KB page, taking size and bytes from the same file handle."""
    try:
        with open_gate_log(path, "rb") as validated:
            info = os.fstat(validated.fileno())
            if info.st_nlink != 1:
                raise PermissionError(f"Gate log link count changed while opening: {path}")
            size = info.st_size
            if offset >= size:
                return {"size": size, "text": "", "next_offset": None}
            opened_path = _OpenedGateLogPath(path)
            opened_path._validated_fd = os.dup(validated.fileno())
            try:
                # Transfer ownership only when the raw FileIO opens successfully.
                handle = opened_path.open("rb", buffering=0)
            except BaseException:
                os.close(opened_path._validated_fd)
                raise
            with handle:
                encoding = _gate_log_encoding(path, handle, info)
                handle.seek(offset)
                length = min(GATE_LOG_PAGE_BYTES, size - offset)
                page = handle.read(length)
                if len(page) < length:
                    size = os.fstat(handle.fileno()).st_size
    except FileNotFoundError:
        return {"size": 0, "text": "", "next_offset": None}
    reached_end = len(page) < length or offset + len(page) >= size
    consumed, text = _decode_page(page, encoding, final=reached_end)
    end = offset + consumed
    return {
        "size": size,
        "text": text,
        "next_offset": None if reached_end else end,
    }


def _get_gate_log(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Page through a recorded gate log, or report that only the stored tail survives."""
    name = "get_gate_log"
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    key = arguments.get("log_key")
    if not isinstance(key, str) or (_LOG_KEY.fullmatch(key) is None and _LOG_REFERENCE.fullmatch(key) is None):
        return reject(name, "log_key must name a gate log or use an event:<id> reference returned by a tool.")
    offset = arguments.get("offset", 0)
    if type(offset) is not int or offset < 0:
        return reject(name, "offset must be a non-negative integer.")
    store = _RunEvidenceStore(context.store)
    run = store.get_run(run_id)
    if run is None:
        return reject(name, f"Run {run_id!r} not found.")

    events = store.get_events(run_id, limit=-1)
    started: dict[str, Any] | None = None
    for event in events:
        payload = _gate_started_payload(event)
        if payload is not None and key in (payload["log_key"], f"event:{event['id']}"):
            started = payload
            break
    if started is None:
        return reject(name, f"Run {run_id!r} recorded no gate log {key!r}.")
    log_key = started["log_key"]
    try:
        path = _validated_gate_log_path(run, log_key)
    except ValueError as exc:
        return reject(name, str(exc))

    if path is None:
        size, text, next_offset, finished, exit_code = 0, "", None, False, None
    else:
        try:
            # The shared reader parses the completion footer. The page cursor uses raw bytes.
            probe = read_gate_live_log(path)
            page = _read_live_log_page(path, offset)
        except OSError:
            return reject(name, "Gate log file is unreadable.")
        size, text, next_offset = page["size"], page["text"], page["next_offset"]
        finished, exit_code = probe["finished"], probe["exit_code"]

    data: dict[str, object] = {
        "run_id": run_id,
        "log_key": _tool_log_key(started),
        "command": started.get("command"),
        "scope": started.get("scope"),
        "target_id": started.get("target_id"),
        "offset": offset,
        "size": size,
    }
    if size == 0:
        tail = _stored_receipt_tail(events, log_key)
        note = (
            f"The live gate log is unavailable, so only the stored receipt output tail exists (at most "
            f"{OUTPUT_TAIL_CHARS} characters). This evidence is incomplete."
            if tail else
            "The live gate log and a stored receipt output tail are both unavailable. This evidence is incomplete."
        )
        data.update({
            "text": tail,
            "next_offset": None,
            "finished": False,
            "exit_code": None,
            "stored_tail_only": bool(tail),
            "evidence_incomplete": True,
            "note": note,
        })
        return ToolResult(ok=True, data=data)

    if offset >= size:
        data.update({
            "text": "",
            "next_offset": None,
            "finished": finished,
            "exit_code": exit_code,
            "stored_tail_only": False,
            "evidence_incomplete": False,
            "truncated": False,
        })
        return ToolResult(ok=True, data=data)

    data.update({
        "text": text,
        "next_offset": next_offset,
        "finished": finished,
        "exit_code": exit_code,
        "stored_tail_only": False,
        "evidence_incomplete": False,
        "truncated": next_offset is not None,
    })
    return ToolResult(ok=True, data=data)


def _get_plan_lint(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Report the counts and findings of the latest recorded plan-lint event."""
    name = "get_plan_lint"
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    store = _RunEvidenceStore(context.store)
    if store.get_run(run_id) is None:
        return reject(name, f"Run {run_id!r} not found.")

    events = store.get_events(run_id, limit=-1)
    report: dict[str, Any] | None = None
    reported_at: float | None = None
    for event in reversed(events):
        if event.get("kind") == "plan_lint_reported":
            report = _payload(event)
            reported_at = event["created_at"]
            break
    if report is None:
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "found": False,
            "counts": None,
            "findings": [],
            "undetermined": [],
            "plan_sha256": None,
            "version": None,
            "reported_at": None,
            "note": "No plan_lint_reported event has been recorded for this run.",
        })

    counts = report.get("counts")
    findings = report.get("findings")
    undetermined = report.get("undetermined")
    return ToolResult(ok=True, data={
        "run_id": run_id,
        "found": True,
        "counts": counts if isinstance(counts, dict) else {},
        "findings": findings if isinstance(findings, list) else [],
        "undetermined": undetermined if isinstance(undetermined, list) else [],
        "plan_sha256": report.get("plan_sha256"),
        "version": report.get("version"),
        "reported_at": reported_at,
    })


def _get_failure_diagnosis(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Report failure facts and any recorded diagnosis verdict without starting a new one."""
    name = "get_failure_diagnosis"
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    store = _RunEvidenceStore(context.store)
    if store.get_run(run_id) is None:
        return reject(name, f"Run {run_id!r} not found.")

    facts = diagnosis.failure_facts(store, run_id)
    entries = diagnosis.list_diagnoses(store, run_id)
    entry = next((item for item in reversed(entries) if item["failure_epoch"] == facts["failure_epoch"]), None)
    if entry is None and entries:
        entry = entries[-1]
    return ToolResult(ok=True, data={
        "run_id": run_id,
        "facts": facts,
        "diagnosis_id": entry["diagnosis_id"] if entry else None,
        "category": entry["category"] if entry else None,
        "recommended_action": entry["recommended_action"] if entry else None,
        "diagnosis_status": entry["status"] if entry else None,
        "superseded": entry["superseded"] if entry else None,
        "note": (
            "Read-only view of the recorded diagnosis. No new diagnosis was started."
            if entry else
            "No diagnosis has been recorded for this run. This tool does not start one."
        ),
    })


_ACTIVE_STATUSES = ("RUNNING", "PLANNING", "PAUSED", "WAITING_HUMAN", "READY_FOR_FINAL_GATE", "PENDING")
LIST_RUNS_LIMIT = 20


class _DirectoryRun(TypedDict):
    run_id: str
    status: str
    summary: str
    route: str


class StudioDirectory(TypedDict):
    """Navigation data carried by one page-tier user message."""

    locations: list[list[str]]
    active_runs: list[_DirectoryRun]
    notes: list[str]


# The no-tool tiers learn the fence format from the fixed system prompt, which predates these features.
_DIRECTORY_NOTES = [
    'When the user explicitly asks to go somewhere now, put "navigate_now": true next to "open_view" in the same '
    'block, for example {"open_view":"#/settings/project?group=roles","navigate_now":true}. Dialogs only get a link.',
    "active_runs lists runs in progress only. For a finished run, point the user to the run history on the Build page.",
    "Glossary term IDs are short English slugs such as gate, final-gate or worktree.",
]


def _run_route(run_id: str, status: str) -> str:
    location_id = "run.signoff" if status in ("READY_FOR_FINAL_GATE", "COMPLETED") else "run.build"
    return format_route(location_id, {"runId": run_id})


def _summary_line(summary: str | None) -> str:
    return next(iter((summary or "").splitlines()), "")


def build_studio_directory(store: StateStore) -> StudioDirectory:
    """Read location templates and up to five active runs without executor recovery."""
    recent = _RunEvidenceStore(store).list_runs(limit=50)
    active = (run for run in recent if run["status"] in _ACTIVE_STATUSES)
    return {
        "locations": [
            [entry["id"], example_route(entry["id"])]
            for entry in LOCATIONS
            if entry["assistant"] == "allowed"
        ],
        "active_runs": [
            {
                "run_id": run["id"],
                "status": run["status"],
                "summary": redact_secrets(_summary_line(run["summary"]), None)[0][:80],
                "route": _run_route(run["id"], run["status"]),
            }
            for run in islice(active, 5)
        ],
        "notes": list(_DIRECTORY_NOTES),
    }


def run_overview(store: StateStore, limit: int = LIST_RUNS_LIMIT) -> list[dict[str, object]]:
    """Read this workspace's runs, active first, with task progress and Studio routes."""
    evidence = _RunEvidenceStore(store)
    runs = evidence.list_runs(limit=limit)
    runs.sort(key=lambda run: (run["status"] not in _ACTIVE_STATUSES, -(run["created_at"] or 0)))
    overview: list[dict[str, object]] = []
    for run in runs:
        milestones = evidence.get_milestones(run["id"])
        current = next((m for m in milestones if m["status"] not in ("PASSED", "COMPLETED")), None)
        tasks = evidence.get_tasks(run["id"])
        overview.append({
            "run_id": run["id"],
            "status": run["status"],
            "active": run["status"] in _ACTIVE_STATUSES,
            "summary": _summary_line(_current_summary(
                run, evidence.get_events(run["id"], limit=-1) if _PENDING_FINAL_GATE.search(run["summary"] or "")
                else None))[:160],
            "created_at": run["created_at"],
            "current_milestone": {"milestone_id": current["id"], "title": current["title"]} if current else None,
            "tasks_passed": sum(1 for task in tasks if task["status"] == "PASSED"),
            "tasks_total": len(tasks),
            "route": _run_route(run["id"], run["status"]),
        })
    return overview


def _run_git(cwd: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_GIT, *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_GIT_TIMEOUT_SEC,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        **_NO_WINDOW,
    )


def _branch_exists(repo_dir: Path, branch: str) -> bool:
    return _run_git(repo_dir, "rev-parse", "--verify", "--quiet", branch).returncode == 0


def _validated_task_worktree(run: Mapping[str, Any], task: Mapping[str, Any]) -> Path | None:
    """Return the task's active worktree directory inside ``.baton/worktrees``, or None if inactive."""
    worktree_raw = task.get("worktree_path")
    if not isinstance(worktree_raw, str) or not worktree_raw.strip():
        return None
    try:
        repo_root = Path(run["repo_path"]).resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValueError("Repository root is missing or unreadable.") from exc
    worktrees_root = repo_root / ".baton" / "worktrees"
    try:
        if _is_link_or_reparse(worktrees_root):
            raise ValueError("Task worktrees directory is redirected outside the repository.")
        worktrees_resolved = worktrees_root.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("Task worktrees directory is unreadable.") from exc

    wt = Path(worktree_raw)
    try:
        if _is_link_or_reparse(wt):
            raise ValueError("Task worktree is redirected outside the worktrees directory.")
        candidate = wt.resolve()
        candidate.relative_to(worktrees_resolved)
    except ValueError as exc:
        raise ValueError("Task worktree is redirected outside the worktrees directory.") from exc
    except (OSError, RuntimeError) as exc:
        raise ValueError("Task worktree is unreadable.") from exc
    if candidate == worktrees_resolved:
        raise ValueError("Task worktree is redirected outside the worktrees directory.")
    if not candidate.exists() or not candidate.is_dir():
        return None
    return candidate


def _parse_status_z(output: str) -> tuple[list[dict[str, str]], list[str]]:
    entries: list[dict[str, str]] = []
    untracked: list[str] = []
    tokens = output.split("\0")
    index = 0
    while index < len(tokens):
        record = tokens[index]
        index += 1
        if len(record) < 4:
            continue
        xy = record[:2]
        rel_path = record[3:]
        orig_path: str | None = None
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            if index < len(tokens):
                orig_path = tokens[index]
                index += 1
        if not is_allowed_relative_path(rel_path):
            continue
        if orig_path is not None and not is_allowed_relative_path(orig_path):
            continue
        item: dict[str, str] = {"status": xy, "path": rel_path}
        if orig_path is not None:
            item["from"] = orig_path
        entries.append(item)
        if xy == "??":
            untracked.append(rel_path)
    return entries, untracked


def _get_live_output(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Page through readable live model output for an active or recorded invocation."""
    name = "get_live_output"
    problem = _reject_unknown(arguments, {"run_id", "target_id", "call_id", "offset"})
    if problem is not None:
        return reject(name, problem)
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    has_target = "target_id" in arguments
    has_call = "call_id" in arguments
    if has_target and has_call:
        return reject(name, "Provide at most one of target_id or call_id.")

    target_id: str | None = None
    if has_target:
        raw_target = arguments.get("target_id")
        if not isinstance(raw_target, str) or not raw_target.strip():
            return reject(name, "target_id must be a non-empty string.")
        target_id = raw_target

    call_id: int | None = None
    if has_call:
        raw_call = arguments.get("call_id")
        if type(raw_call) is not int or raw_call < 1:
            return reject(name, "call_id must be a positive integer.")
        call_id = raw_call

    offset = arguments.get("offset", 0)
    if type(offset) is not int or offset < 0:
        return reject(name, "offset must be a non-negative integer.")

    store = _RunEvidenceStore(context.store)
    run = store.get_run(run_id)
    if run is None:
        return reject(name, f"Run {run_id!r} not found.")

    calls = evidence._invocations(store.get_events(run_id, limit=-1))
    if not calls:
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "call": None,
            "running": False,
            "available": False,
            "offset": 0,
            "next_offset": None,
            "eof": True,
            "reset": False,
            "capped": False,
            "text": "",
            "note": "No model calls have been recorded for this run yet.",
        })

    if call_id is not None:
        call = next((item for item in calls if item["event_id"] == call_id), None)
        if call is None:
            return reject(name, f"Run {run_id!r} recorded no model call {call_id}.")
    elif target_id is not None:
        call = next(
            (
                item for item in reversed(calls)
                if item["task_id"] == target_id or (not item["task_id"] and item["milestone_id"] == target_id)
            ),
            None,
        )
        if call is None:
            return ToolResult(ok=True, data={
                "run_id": run_id,
                "target_id": target_id,
                "call": None,
                "running": False,
                "available": False,
                "offset": 0,
                "next_offset": None,
                "eof": True,
                "reset": False,
                "capped": False,
                "text": "",
                "note": f"No model call recorded for target {target_id!r}.",
            })
    else:
        call = next((item for item in reversed(calls) if item["completed_at"] is None), calls[-1])

    later = calls[calls.index(call) + 1:]
    target_tuple = (call["role"], call["model"], call["task_id"] or "", call["milestone_id"] or "")
    running = (
        run["status"] in (RunStatus.PLANNING.value, RunStatus.RUNNING.value, RunStatus.WAITING_HUMAN.value)
        and call["completed_at"] is None
        and not any(
            target_tuple == (other["role"], other["model"], other["task_id"] or "", other["milestone_id"] or "")
            for other in later
        )
    )
    key = call["artifact_key"]
    chunk: dict[str, Any] = {
        "available": False,
        "offset": 0,
        "text": "",
        "eof": True,
        "reset": False,
        "capped": False,
    }
    if key is not None and is_worktree_id(key) and not any(other["artifact_key"] == key for other in later):
        try:
            path = _validated_live_log_path(run, key)
        except ValueError as exc:
            return reject(name, str(exc))
        if path is not None:
            chunk = live_output.read_chunk(
                path, offset, finished=not running, raw=False, limit=LIVE_OUTPUT_PAGE_BYTES,
            )

    next_offset = None if chunk["eof"] else chunk["offset"]
    return ToolResult(ok=True, data={
        "run_id": run_id,
        "call": {
            "id": call["event_id"],
            "artifact_key": key,
            "role": call["role"],
            "model": call["model"],
            "task_id": call["task_id"],
            "milestone_id": call["milestone_id"],
            "started_at": call["created_at"],
            "completed_at": call["completed_at"],
            "status": call["status"],
        },
        "running": running,
        "available": chunk["available"],
        "offset": chunk["offset"],
        "next_offset": next_offset,
        "eof": chunk["eof"],
        "reset": chunk["reset"],
        "capped": chunk["capped"],
        "text": chunk["text"],
    })


def _get_task_diff(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Inspect a task's worktree git status and unified diff (or branch diff after cleanup)."""
    name = "get_task_diff"
    problem = _reject_unknown(arguments, {"run_id", "task_id", "path", "page"})
    if problem is not None:
        return reject(name, problem)
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        return reject(name, "task_id must be a non-empty string.")

    filter_path: str | None = None
    if "path" in arguments:
        raw_path = arguments.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return reject(name, "`path` must be a non-empty string.")
        filter_path = validate_relative_filter_path(raw_path)

    try:
        page = _integer_argument(arguments, "page", 1)
    except _ArgumentError as exc:
        return reject(name, str(exc))

    store = _RunEvidenceStore(context.store)
    run = store.get_run(run_id)
    if run is None:
        return reject(name, f"Run {run_id!r} not found.")
    task = store.get_task(run_id, task_id)
    if task is None:
        return reject(name, f"Task {task_id!r} not found in run {run_id!r}.")

    try:
        worktree_dir = _validated_task_worktree(run, task)
    except ValueError as exc:
        return reject(name, str(exc))

    if shutil.which("git") is None:
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "task_id": task_id,
            "available": False,
            "message": "Git is not installed or not available on PATH.",
        })

    milestones = store.get_milestones(run_id)
    milestone = next((m for m in milestones if m["id"] == task["milestone_id"]), None)
    milestone_branch = str(milestone["branch_name"] or "").strip() if milestone is not None else ""
    pathspec: tuple[str, ...] = ("--", filter_path) if filter_path and filter_path != "." else ()

    status_entries: list[dict[str, str]] = []
    untracked_files: list[str] = []
    raw_diff = ""
    worktree_active = worktree_dir is not None
    source: str | None = None

    try:
        if worktree_dir is not None:
            status_proc = _run_git(worktree_dir, "status", "--porcelain=v1", "-uall", "-z", *pathspec)
            if status_proc.returncode != 0:
                return ToolResult(ok=True, data={
                    "run_id": run_id,
                    "task_id": task_id,
                    "available": False,
                    "worktree_active": True,
                    "message": "Git status is unavailable for this task worktree.",
                })
            status_entries, untracked_files = _parse_status_z(status_proc.stdout)
            if milestone_branch and _branch_exists(worktree_dir, milestone_branch):
                merge_base = _run_git(worktree_dir, "merge-base", milestone_branch, "HEAD")
                base_ref: str | None = (
                    merge_base.stdout.strip()
                    if merge_base.returncode == 0 and merge_base.stdout.strip()
                    else milestone_branch
                )
            elif _branch_exists(worktree_dir, "HEAD"):
                base_ref = "HEAD"
            else:
                base_ref = None

            if base_ref is not None:
                names_proc = _run_git(worktree_dir, "diff", "--name-only", "-z", base_ref, *pathspec)
                if names_proc.returncode == 0:
                    changed = [
                        rel for rel in names_proc.stdout.split("\0")
                        if rel and is_allowed_relative_path(rel) and filter_matches(rel, filter_path)
                    ]
                    if changed:
                        diff_proc = _run_git(worktree_dir, "diff", "--no-ext-diff", base_ref, "--", *changed)
                        if diff_proc.returncode == 0:
                            raw_diff = diff_proc.stdout
            source = "worktree"
        else:
            repo_root = Path(run["repo_path"]).resolve(strict=True)
            task_branch = str(task.get("branch_name") or "").strip()
            if (
                task_branch
                and milestone_branch
                and _branch_exists(repo_root, task_branch)
                and _branch_exists(repo_root, milestone_branch)
            ):
                rev_range = f"{milestone_branch}...{task_branch}"
                names_proc = _run_git(repo_root, "diff", "--name-only", "-z", rev_range, *pathspec)
                if names_proc.returncode == 0:
                    changed = [
                        rel for rel in names_proc.stdout.split("\0")
                        if rel and is_allowed_relative_path(rel) and filter_matches(rel, filter_path)
                    ]
                    if changed:
                        diff_proc = _run_git(repo_root, "diff", "--no-ext-diff", rev_range, "--", *changed)
                        if diff_proc.returncode == 0:
                            raw_diff = diff_proc.stdout
                source = "branch"
            else:
                return ToolResult(ok=True, data={
                    "run_id": run_id,
                    "task_id": task_id,
                    "available": False,
                    "worktree_active": False,
                    "source": None,
                    "status_entries": [],
                    "untracked_files": [],
                    "diff": "",
                    "page": page,
                    "page_size": _DIFF_PAGE_LINES,
                    "total_lines": 0,
                    "next_page": None,
                    "note": "Task worktree is no longer active and its branch is unavailable.",
                })
    except (OSError, subprocess.SubprocessError):
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "task_id": task_id,
            "available": False,
            "worktree_active": worktree_active,
            "message": "Git diff could not be read for this task.",
        })

    paged = paginate_diff_lines(raw_diff, page, _DIFF_PAGE_LINES)
    truncated_note = paged.pop("truncated_note")
    return ToolResult(
        ok=True,
        data={
            "run_id": run_id,
            "task_id": task_id,
            "available": True,
            "worktree_active": worktree_active,
            "source": source,
            "status_entries": status_entries,
            "untracked_files": untracked_files,
            **paged,
        },
        truncated=str(truncated_note) if truncated_note else None,
    )


def _read_task_file(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Read one paginated file inside an active task worktree under repository security boundaries."""
    name = "read_task_file"
    problem = _reject_unknown(arguments, {"run_id", "task_id", "path", "start_line", "line_count"})
    if problem is not None:
        return reject(name, problem)
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        return reject(name, "task_id must be a non-empty string.")
    raw_path = arguments.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return reject(name, "`path` is required.")
    if "\x00" in raw_path:
        raise RepoPathError("Invalid repository path.")
    try:
        start_line = _integer_argument(arguments, "start_line", 1)
        line_count = _integer_argument(arguments, "line_count", 400)
    except _ArgumentError as exc:
        return reject(name, str(exc))

    store = _RunEvidenceStore(context.store)
    run = store.get_run(run_id)
    if run is None:
        return reject(name, f"Run {run_id!r} not found.")
    task = store.get_task(run_id, task_id)
    if task is None:
        return reject(name, f"Task {task_id!r} not found in run {run_id!r}.")

    try:
        worktree_dir = _validated_task_worktree(run, task)
    except ValueError as exc:
        return reject(name, str(exc))
    if worktree_dir is None:
        return reject(name, "Task worktree is not currently active.")

    target = resolve_repo_path(worktree_dir, raw_path)
    return read_text_file_page(
        worktree_dir,
        target,
        start_line,
        line_count,
        tool_name=name,
        dir_error="Path is a directory; use get_task_diff to inspect changed files.",
        extra_data={"run_id": run_id, "task_id": task_id},
    )


def _get_run_events(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Page through a run's full event ledger with optional kind, task, or milestone filters."""
    name = "get_run_events"
    problem = _reject_unknown(arguments, {"run_id", "after_id", "limit", "kind", "task_id", "milestone_id"})
    if problem is not None:
        return reject(name, problem)
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    after_id = arguments.get("after_id", 0)
    if type(after_id) is not int or after_id < 0:
        return reject(name, "after_id must be a non-negative integer.")
    limit = arguments.get("limit", 50)
    if type(limit) is not int or not 1 <= limit <= _EVENT_PAGE_MAX:
        return reject(name, f"limit must be an integer between 1 and {_EVENT_PAGE_MAX}.")

    filters: dict[str, str] = {}
    for key in ("kind", "task_id", "milestone_id"):
        if key in arguments:
            value = arguments.get(key)
            if not isinstance(value, str) or not value.strip():
                return reject(name, f"`{key}` must be a non-empty string.")
            filters[key] = value

    store = _RunEvidenceStore(context.store)
    if store.get_run(run_id) is None:
        return reject(name, f"Run {run_id!r} not found.")

    matching: list[dict[str, Any]] = []
    for event in store.get_events(run_id, limit=-1):
        if int(event["id"]) <= after_id:
            continue
        if "kind" in filters and event.get("kind") != filters["kind"]:
            continue
        if "task_id" in filters and event.get("task_id") != filters["task_id"]:
            continue
        if "milestone_id" in filters and event.get("milestone_id") != filters["milestone_id"]:
            continue
        matching.append(event)

    page = matching[:limit]
    has_more = len(matching) > limit
    next_after_id = int(page[-1]["id"]) if has_more and page else None
    return ToolResult(ok=True, data={
        "run_id": run_id,
        "after_id": after_id,
        "limit": limit,
        "total_matching": len(matching),
        "has_more": has_more,
        "next_after_id": next_after_id,
        "events": [
            {
                "event_id": event["id"],
                "kind": event["kind"],
                "actor": event["actor"],
                "task_id": event["task_id"],
                "milestone_id": event["milestone_id"],
                "message": event["message"],
                "created_at": event["created_at"],
                "payload": _payload(event),
            }
            for event in page
        ],
    })


_ARTIFACT_KINDS = frozenset({
    "artifact",
    "rfc",
    "panel_trace",
    "report",
    "evidence",
    "handoffs",
    "relay_timeline",
    "node_models",
})


def _get_run_artifact(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Read a run's non-sensitive artifacts, reports, handoffs, panel trace, evidence, or node models."""
    name = "get_run_artifact"
    problem = _reject_unknown(arguments, {"run_id", "kind", "artifact_key", "lang"})
    if problem is not None:
        return reject(name, problem)
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")
    kind = arguments.get("kind")
    if not isinstance(kind, str) or kind not in _ARTIFACT_KINDS:
        return reject(name, f"`kind` must be one of: {', '.join(sorted(_ARTIFACT_KINDS))}.")
    lang = arguments.get("lang", context.view.get("locale", "en"))
    if lang not in ("en", "zh"):
        return reject(name, "`lang` must be 'en' or 'zh'.")

    artifact_key: str | None = None
    if "artifact_key" in arguments:
        raw_key = arguments.get("artifact_key")
        if not isinstance(raw_key, str) or not raw_key.strip():
            return reject(name, "`artifact_key` must be a non-empty string.")
        artifact_key = raw_key
    if kind == "artifact" and artifact_key is None:
        return reject(name, "`artifact_key` is required when `kind` is 'artifact'.")

    store = _RunEvidenceStore(context.store)
    run = store.get_run(run_id)
    if run is None:
        return reject(name, f"Run {run_id!r} not found.")
    try:
        run_dir = run_directory(Path(run["repo_path"]), run_id)
    except (OSError, ValueError, RuntimeError):
        return reject(name, "Run storage is redirected outside its designated directory.")

    events = store.get_events(run_id, limit=-1)
    if kind == "artifact":
        assert artifact_key is not None
        artifact = evidence.read_artifact(run_dir, events, artifact_key)
        if artifact is None:
            return reject(name, f"Run {run_id!r} recorded no artifact {artifact_key!r}.")
        return ToolResult(ok=True, data={"run_id": run_id, "kind": kind, **artifact})
    if kind == "rfc":
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "kind": kind,
            "rfc": evidence.read_rfc_snapshot(run, run_dir),
        })
    if kind == "panel_trace":
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "kind": kind,
            **evidence.read_panel_trace(run_dir, events),
        })
    if kind == "report":
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "kind": kind,
            "lang": lang,
            "battle_report_markdown": report.generate_battle_report(store, run_id, lang=str(lang)),
        })
    if kind == "evidence":
        rfc_snap = evidence.read_rfc_snapshot(run, run_dir)
        rfc_text = rfc_snap.get("text") if isinstance(rfc_snap, dict) and isinstance(rfc_snap.get("text"), str) else None
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "kind": kind,
            **evidence.derive_evidence(rfc_text, events, run_dir=run_dir),
        })
    if kind == "handoffs":
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "kind": kind,
            "handoffs": evidence.derive_handoffs(events, store.get_milestones(run_id), store.get_tasks(run_id)),
            "receipts": evidence.gate_receipts(events),
        })
    if kind == "relay_timeline":
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "kind": kind,
            **evidence.derive_relay_timeline(events, run_id=run_id),
        })

    try:
        raw_overrides = json.loads(str(run.get("model_overrides_json") or "{}"))
    except ValueError:
        raw_overrides = {}
    overrides = raw_overrides if isinstance(raw_overrides, dict) else {}
    task_models: list[dict[str, object]] = []
    for task in store.get_tasks(run_id):
        try:
            spec = json.loads(str(task.get("spec_json") or "{}"))
        except ValueError:
            spec = {}
        if not isinstance(spec, dict):
            spec = {}
        task_models.append({
            "task_id": task["id"],
            "milestone_id": task["milestone_id"],
            "title": task["title"],
            "status": task["status"],
            "current_role": task["current_role"],
            "tier": spec.get("tier"),
            "assignee_role": spec.get("assignee_role"),
            "reviewer_role": spec.get("reviewer_role"),
            "assigned_model": spec.get("assigned_model"),
        })
    return ToolResult(ok=True, data={
        "run_id": run_id,
        "kind": kind,
        "model_overrides": overrides,
        "configured_roles": {
            role_name: {"provider": role.provider, "model": role.model}
            for role_name, role in context.config.roles.items()
        },
        "milestones": [
            {
                "milestone_id": milestone["id"],
                "title": milestone["title"],
                "reviewer_role": milestone["reviewer_role"],
                "status": milestone["status"],
            }
            for milestone in store.get_milestones(run_id)
        ],
        "tasks": task_models,
    })


def _approval_summary(
    store: StateStore,
    run_id: str,
    run: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    start = next((event for event in reversed(events) if event.get("kind") == "final_gate_started"), None)
    if start is None:
        return None
    started = _payload(start)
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
        payload = _payload(event)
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


def _get_run_diff(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Read a run's final sign-off diff (or one changed file) and approval gate status."""
    name = "get_run_diff"
    problem = _reject_unknown(arguments, {"run_id", "file"})
    if problem is not None:
        return reject(name, problem)
    run_id = _run_id_of(arguments)
    if run_id is None:
        return reject(name, "run_id must be a non-empty string.")

    target_file: str | None = None
    if "file" in arguments:
        raw_file = arguments.get("file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            return reject(name, "`file` must be a non-empty string.")
        target_file = validate_relative_filter_path(raw_file)

    store = _RunEvidenceStore(context.store)
    run = store.get_run(run_id)
    if run is None:
        return reject(name, f"Run {run_id!r} not found.")
    events = store.get_events(run_id, limit=-1)
    approval = _approval_summary(store, run_id, run, events)

    try:
        body = signoff_diff.run_diff(store, run, file=target_file)
    except signoff_diff.DiffUnavailable as exc:
        return ToolResult(ok=True, data={
            "run_id": run_id,
            "available": False,
            "reason": exc.reason,
            "message": str(exc),
            "approval": approval,
        })
    except signoff_diff.UnknownDiffFile as exc:
        return reject(name, str(exc))

    raw_files = body.get("files")
    if isinstance(raw_files, list):
        filtered_files = [
            entry for entry in raw_files
            if isinstance(entry, dict) and isinstance(entry.get("path"), str)
            and is_allowed_relative_path(entry["path"])
        ]
        if len(filtered_files) != len(raw_files):
            body["files"] = filtered_files
            body["totals"] = {
                "files": len(filtered_files),
                "additions": sum(int(entry.get("additions") or 0) for entry in filtered_files),
                "deletions": sum(int(entry.get("deletions") or 0) for entry in filtered_files),
            }
    return ToolResult(ok=True, data={**body, "available": True, "approval": approval})


def _read_workspace_briefing_cursor(credentials_path: Path | None, workspace: Path) -> dict[str, Any]:
    cursor_file = credentials.default_credentials_path(credentials_path).parent / "briefing_cursors.json"
    try:
        raw = json.loads(cursor_file.read_text(encoding="utf-8"))
        entry = raw.get(str(workspace.resolve())) if isinstance(raw, dict) else None
        if isinstance(entry, dict) and type(entry.get("event_id")) is int and isinstance(entry.get("at"), (int, float)):
            return entry
    except (OSError, ValueError, RecursionError):
        pass
    return {"event_id": 0, "at": 0.0}


def _get_inbox_and_briefing(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Read the Studio attention inbox, recent run briefing, and optional run scope deferrals."""
    name = "get_inbox_and_briefing"
    problem = _reject_unknown(arguments, {"run_id"})
    if problem is not None:
        return reject(name, problem)
    run_id: str | None = None
    if "run_id" in arguments:
        run_id = _run_id_of(arguments)
        if run_id is None:
            return reject(name, "run_id must be a non-empty string.")

    store = _RunEvidenceStore(context.store)
    deferrals: list[dict[str, Any]] | None = None
    if run_id is not None:
        if store.get_run(run_id) is None:
            return reject(name, f"Run {run_id!r} not found.")
        deferrals = report.list_scope_deferrals(store, run_id)

    cursor = _read_workspace_briefing_cursor(context.credentials_path, context.repo_root)
    data: dict[str, object] = {
        "inbox": report.derive_inbox(store),
        "briefing": report.derive_briefing(store, cursor),
    }
    if deferrals is not None:
        data["run_id"] = run_id
        data["scope_deferrals"] = deferrals
    return ToolResult(ok=True, data=data)


def _get_guided_blueprint(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Read the saved Blueprint guided-launch session draft and detected repo check commands."""
    name = "get_guided_blueprint"
    if arguments:
        return reject(name, "This tool takes no arguments.")
    root = resolve_repo_path(context.repo_root, ".")
    session: dict[str, Any] | None = None
    session_error: str | None = None
    try:
        session = dict(guided_session.load_session(root))
    except (OSError, ValueError) as exc:
        session_error = str(exc)

    hints = brainstorm.detect_repo_check_commands(root)
    data: dict[str, object] = {
        "session": session,
        "check_hints": hints,
    }
    if session_error is not None:
        data["session_error"] = session_error
    return ToolResult(ok=True, data=data)


def _list_runs(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """List this workspace's runs so a question or a link can name the right one."""
    if arguments:
        return reject("list_runs", "This tool takes no arguments.")
    return ToolResult(ok=True, data={"runs": run_overview(context.store)})


REGISTRY.update({
    "list_runs": ToolDef(
        name="list_runs",
        description=(
            "List this workspace's runs, active ones first, with status, current milestone, task progress and the "
            "Studio route to open each one. Use it to find a run the user mentions or wants to open."
        ),
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_list_runs,
    ),
    "get_run_state": ToolDef(
        name="get_run_state",
        description="Read a run's status, summary, milestone and task states, recent events, and limit usage.",
        parameters={
            "type": "object",
            "properties": {"run_id": _RUN_ID_SCHEMA},
            "required": ["run_id"],
            "additionalProperties": False,
        },
        handler=_get_run_state,
    ),
    "get_task_detail": ToolDef(
        name="get_task_detail",
        description=(
            "Read a task's allowed paths, verification command, attempts, last error, and gate receipts "
            "with their stored output tails and live-log keys."
        ),
        parameters={
            "type": "object",
            "properties": {"run_id": _RUN_ID_SCHEMA, "task_id": {"type": "string", "minLength": 1}},
            "required": ["run_id", "task_id"],
            "additionalProperties": False,
        },
        handler=_get_task_detail,
    ),
    "get_gate_log": ToolDef(
        name="get_gate_log",
        description=(
            "Page through a gate command's live log in 32 KB pages, or read the stored receipt tail when "
            "the live log is unavailable."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
                "log_key": {
                    "type": "string",
                    "pattern": "^(?:[A-Za-z0-9._-]+|event:[1-9][0-9]*)$",
                    "description": "The log key or event reference returned by get_task_detail.",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Start at zero or pass the previous page's next_offset (bytes).",
                },
            },
            "required": ["run_id", "log_key"],
            "additionalProperties": False,
        },
        handler=_get_gate_log,
    ),
    "get_plan_lint": ToolDef(
        name="get_plan_lint",
        description="Read the latest recorded plan-lint counts and findings for a run.",
        parameters={
            "type": "object",
            "properties": {"run_id": _RUN_ID_SCHEMA},
            "required": ["run_id"],
            "additionalProperties": False,
        },
        handler=_get_plan_lint,
    ),
    "get_failure_diagnosis": ToolDef(
        name="get_failure_diagnosis",
        description=(
            "Read the failure facts and any recorded diagnosis category and suggested action. "
            "Never starts a new diagnosis."
        ),
        parameters={
            "type": "object",
            "properties": {"run_id": _RUN_ID_SCHEMA},
            "required": ["run_id"],
            "additionalProperties": False,
        },
        handler=_get_failure_diagnosis,
    ),
    "get_live_output": ToolDef(
        name="get_live_output",
        description=(
            "Read readable live model output (agent messages, reasoning, tool calls, edited file paths) "
            "for the active or latest call of a run, task, or milestone in 32 KB pages."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
                "target_id": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional task or milestone ID; omit to read the latest active or recent call.",
                },
                "call_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional role_invoked event ID; cannot be combined with target_id.",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Start at zero or pass the previous page's next_offset (bytes).",
                },
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
        handler=_get_live_output,
    ),
    "get_task_diff": ToolDef(
        name="get_task_diff",
        description=(
            "Read a task worktree's git status, untracked files, and paginated unified diff "
            "(or its branch diff if the worktree was cleaned up)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
                "task_id": {"type": "string", "minLength": 1},
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional repository-relative file or directory path filter.",
                },
                "page": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1,
                    "description": f"1-based page of up to {_DIFF_PAGE_LINES} diff lines.",
                },
            },
            "required": ["run_id", "task_id"],
            "additionalProperties": False,
        },
        handler=_get_task_diff,
    ),
    "read_task_file": ToolDef(
        name="read_task_file",
        description=(
            "Read a paginated text file inside an active task worktree to inspect lines written so far."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
                "task_id": {"type": "string", "minLength": 1},
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Repository-relative file path inside the task worktree.",
                },
                "start_line": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1,
                    "description": "1-based first line of the page; defaults to 1.",
                },
                "line_count": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 400,
                    "description": "Number of lines in the page; defaults to 400.",
                },
            },
            "required": ["run_id", "task_id", "path"],
            "additionalProperties": False,
        },
        handler=_read_task_file,
    ),
    "get_run_events": ToolDef(
        name="get_run_events",
        description=(
            "Page through a run's full event history (beyond the latest 20 events), optionally filtered by "
            "kind, task_id, or milestone_id."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
                "after_id": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Return events strictly after this event ID.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _EVENT_PAGE_MAX,
                    "default": 50,
                    "description": f"Maximum events per page (1-{_EVENT_PAGE_MAX}).",
                },
                "kind": {"type": "string", "minLength": 1},
                "task_id": {"type": "string", "minLength": 1},
                "milestone_id": {"type": "string", "minLength": 1},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
        handler=_get_run_events,
    ),
    "get_run_artifact": ToolDef(
        name="get_run_artifact",
        description=(
            "Read a run's non-sensitive artifact prompt/output, frozen RFC snapshot, 00_PANEL trace, "
            "battle report, evidence matrix, handoffs, relay timeline, or per-node model assignments."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
                "kind": {
                    "type": "string",
                    "enum": sorted(_ARTIFACT_KINDS),
                    "description": "Which run view or artifact to read.",
                },
                "artifact_key": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Required when kind is 'artifact': the role_invoked artifact_key.",
                },
                "lang": {
                    "type": "string",
                    "enum": ["en", "zh"],
                    "description": "Optional language for kind='report'.",
                },
            },
            "required": ["run_id", "kind"],
            "additionalProperties": False,
        },
        handler=_get_run_artifact,
    ),
    "get_run_diff": ToolDef(
        name="get_run_diff",
        description=(
            "Read the whole-run Sign-off diff between start_sha and result_sha (or a single file's full hunks) "
            "plus final-gate approval progress."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
                "file": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional changed file path to fetch full hunks for.",
                },
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
        handler=_get_run_diff,
    ),
    "get_inbox_and_briefing": ToolDef(
        name="get_inbox_and_briefing",
        description=(
            "Read the Studio attention inbox, recent run briefing digest, and optional run scope deferrals."
        ),
        parameters={
            "type": "object",
            "properties": {
                "run_id": _RUN_ID_SCHEMA,
            },
            "additionalProperties": False,
        },
        handler=_get_inbox_and_briefing,
    ),
    "get_guided_blueprint": ToolDef(
        name="get_guided_blueprint",
        description=(
            "Read the current Blueprint guided-launch session draft and auto-detected repository check commands."
        ),
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_get_guided_blueprint,
    ),
})

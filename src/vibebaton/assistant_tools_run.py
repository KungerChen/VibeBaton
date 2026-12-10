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
import stat
import sys
from collections.abc import Mapping, Sequence
from itertools import islice
from pathlib import Path
from sqlite3 import Connection
from threading import Lock
from typing import Any, BinaryIO, TypedDict

from . import diagnosis
from .assistant_tools import REGISTRY, ToolContext, ToolDef, ToolResult, reject
from .case_export import redact_secrets
from .db import StateStore, run_directory
from .evidence import OUTPUT_TAIL_CHARS, gate_receipts
from .gate_log_io import open_gate_log
from .gates import read_gate_live_log
from .git_ops import _is_link_or_reparse
from .report import compute_run_limit_state
from .studio_locations import LOCATIONS, example_route, format_route

RECENT_EVENT_LIMIT = 20
GATE_LOG_PAGE_BYTES = 32 * 1024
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


def _validated_gate_log_path(run: Mapping[str, Any], log_key: str) -> Path | None:
    """The canonical log file inside the run's gates directory, or None when it is absent.

    Raises ValueError with a caller-safe reason when run storage or the log is redirected or
    is not a regular file.
    """
    try:
        run_dir = run_directory(Path(run["repo_path"]), str(run["id"]))
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValueError("Run storage is redirected outside its designated directory.") from exc
    gates_dir = run_dir / "gates"
    try:
        if _is_link_or_reparse(gates_dir) or gates_dir.resolve() != gates_dir:
            raise ValueError("Gate log storage is redirected outside the run directory.")
        gates_root = gates_dir.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("Gate log storage is unreadable.") from exc

    path = gates_dir / f"{log_key}.log"
    try:
        if _is_link_or_reparse(path):
            raise ValueError("Gate log file is redirected outside the run directory.")
        target = path.resolve(strict=True)
    except FileNotFoundError:
        return None
    except (OSError, RuntimeError) as exc:
        raise ValueError("Gate log file is unreadable.") from exc
    if target != path or target.parent != gates_root:
        raise ValueError("Gate log file is redirected outside the run directory.")
    try:
        if not stat.S_ISREG(target.stat().st_mode):
            raise ValueError("Gate log file is not a regular file.")
    except OSError as exc:
        raise ValueError("Gate log file is unreadable.") from exc
    return target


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
})

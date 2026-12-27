"""Recorded evidence of a run, derived on read from its events, plan rows and RFC snapshot.

A gate result comes from a ``gate_receipt`` event and a handoff comes from its backing event.
Criteria link to commands through a confirmed binding or a literal citation, and to changed files
through literal path citations.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping

from .git_ops import GitError, _check_sealed_candidate_checkout
from .regression_lock import STUDIO_MILESTONE, has_regression_runner, register_targeted
from .regression_commands import classify_regression, targeted_modules
from .regression_proof import verify_regression
from .review_repair import (
    AcceptedReview, Candidate, CandidateEvidence, CommandReceipt, CriterionRef, EvidenceRef, GateSuite, IssueImpact,
    IssueStatus, NodeKey, NodeState, Review, ReviewRequest, ValidationRound, _finding, _issue_index, _review_object,
    select_required_issues, validate_gate_suite,
)
from .rfc_checker import _BOUNDARY_HEADING, _closes_fence, _opening_fence, _parse_document, _parse_heading
from .schemas import (
    CriterionBinding, MilestoneSpec, SchemaValidationError, TaskSpec, is_panel_member_id, is_worktree_id,
)

OUTPUT_TAIL_CHARS = 4000
ARTIFACT_MAX_BYTES = 200_000
SUMMARY_MAX_CHARS = 500

_NUMBERED = re.compile(r"^[ \t]*(?P<index>\d+)[.)][ \t]+(?P<text>\S.*)$")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_INLINE_COMMAND_SPLIT = re.compile(r"\s*(?:;|&&|\|\|)\s*")
_REVIEWER_ROLES = frozenset({"micro_reviewer", "micro_orchestrator", "milestone_reviewer"})
_PANEL_EVENT_KINDS = frozenset({
    "panel_started", "panel_member_completed", "panel_synthesized", "panel_trace_recorded",
})
_TRACE_STATUSES = frozenset({"valid", "invalid_references", "missing", "malformed"})


def summarize_output_text(text: str, *, max_chars: int = SUMMARY_MAX_CHARS) -> str:
    """Extract a concise, human-readable summary from a model's output text or JSON payload."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("{"):
        try:
            parsed = json.loads(cleaned)
        except (TypeError, ValueError, RecursionError):
            parsed = None
        if isinstance(parsed, dict):
            for key in ("summary", "result", "message", "text"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    cleaned = val.strip()
                    break
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined
    return joined[: max_chars - 3].rstrip() + "..."


def task_deliverable_summaries(run_dir: Path | None, events: list[dict[str, Any]]) -> dict[str, str]:
    """Per-task deliverable summaries from ``task_passed`` payloads, falling back to execution output files."""
    summaries: dict[str, str] = {}
    for event in events:
        if event.get("kind") != "task_passed":
            continue
        task_id = event.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            continue
        raw = _payload(event).get("summary")
        if isinstance(raw, str) and raw.strip():
            summaries[task_id] = summarize_output_text(raw)

    if run_dir is not None:
        calls = _invocations(events)
        # Prefer the latest non-reviewer call per task (ideally one that completed ok).
        latest_key: dict[str, str] = {}
        latest_ok_key: dict[str, str] = {}
        for call in calls:
            task_id = call.get("task_id")
            artifact_key = call.get("artifact_key")
            role = call.get("role")
            if not isinstance(task_id, str) or not task_id or task_id in summaries:
                continue
            if not isinstance(artifact_key, str) or not is_worktree_id(artifact_key):
                continue
            purpose = call.get("purpose")
            if ((purpose and purpose not in ("task_execute", "task_repair"))
                    or (not purpose and role in _REVIEWER_ROLES)):
                continue
            latest_key[task_id] = artifact_key
            if call.get("status") == "ok":
                latest_ok_key[task_id] = artifact_key
        for task_id, artifact_key in {**latest_key, **latest_ok_key}.items():
            blob = _read_bounded(run_dir / "out" / f"{artifact_key}.json")
            if blob and blob.get("text"):
                summary = summarize_output_text(str(blob["text"]))
                if summary:
                    summaries[task_id] = summary
    return summaries


def _payload(event: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(event.get("payload_json") or "{}")
    except (TypeError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


_ZERO_TESTS = re.compile(
    r"(?im)^\s*(?:=+\s*)?(?:ran 0 tests?|no tests ran|collected 0 items|"
    r"(?:[#ℹ]\s*)?tests\s+0(?=\s|$)|tests:\s*0\s+total|no test files found|no tests found)\b"
    r"|^1\.\.0(?:[ \t]+#.*)?[ \t]*\r?$"
)


def zero_tests(output: str) -> bool:
    return bool(_ZERO_TESTS.search(re.sub(r"\x1b\[[0-9;]*m", "", output)))


def _successful(payload: Mapping[str, Any]) -> bool:
    if payload.get("regression_required"):
        proof = payload.get("regression")
        if (not isinstance(proof, dict) or not isinstance(payload.get("command"), str)
                or proof.get("command") != payload["command"]
                or not re.fullmatch("[a-f0-9]{64}", str(proof.get("sha256")))
                or any(type(proof.get(k)) is not int or proof[k] < 1 for k in ("tests", "modules"))):
            return False
    code = payload.get("exit_code")
    return (type(code) is int and code == 0 and payload.get("passed") is True
            and payload.get("environment_error") is None and not payload.get("zero_tests")
            and not zero_tests(str(payload.get("output_tail", ""))))


def gate_receipt_passed(payload: Mapping[str, Any]) -> bool:
    """Whether a recorded ``gate_receipt`` payload represents a passing gate."""
    # Only older standalone receipts can omit a verdict. Keep zero-test and failure evidence authoritative.
    if (
        "passed" not in payload
        and "gate_suite_id" not in payload
        and not payload.get("regression_required")
    ):
        payload = dict(payload, passed=payload.get("exit_code") == 0)
    return _successful(payload)


def _checkout_digest(common: Path, workdir: Path, attachment: str) -> str:
    return hashlib.sha256(json.dumps([str(common), str(workdir.resolve()), attachment]).encode()).hexdigest()


def check_gate_candidate(candidate: Candidate, workdir: Path, *,
                         expected_attachment: str | None = None) -> str:
    """Bind the source branch and root without exposing absolute paths in events."""
    try:
        attachment, common, _ = _check_sealed_candidate_checkout(workdir, candidate)
    except (GitError, OSError) as exc:
        raise SchemaValidationError("Changed gate candidate or dirty checkout") from exc
    if expected_attachment is not None and attachment != expected_attachment:
        raise GitError("Gate checkout or source branch changed")
    return _checkout_digest(common, workdir, attachment)


def _gate_metadata(validation: ValidationRound, index: int) -> dict[str, Any]:
    candidate = validation.candidate
    node = candidate.node
    if type(index) is not int or not 1 <= index <= len(validation.commands):
        raise SchemaValidationError("Invalid gate command index")
    key = hashlib.sha256(validation.gate_suite_id.encode()).hexdigest()
    return dict(scope=node.node_kind, target_id=node.target_id, candidate=asdict(candidate),
                gate_suite_id=validation.gate_suite_id, commands=list(validation.commands),
                commands_digest=validation.commands_digest, index=index, total=len(validation.commands),
                command=validation.commands[index - 1], log_key=f"gate-{key}-{index}")


def record_gate_started(store: Any, validation: ValidationRound, index: int, total: int,
                        command: str, *, workdir: Path, timeout_sec: float,
                        milestone_id: str | None = None, source: Path | None = None,
                        owner: str | None = None,
                        expected_attachment: str | None = None,
                        expected_source_attachment: str | None = None) -> str:
    """Use from run_gate_suite's one-based start callback. Return the live log key."""
    payload = _gate_metadata(validation, index)
    if owner:
        payload["execution_owner"] = owner
    node = validation.candidate.node
    if (type(total) is not int or total != payload["total"] or command != payload["command"]
            or node.node_kind == "milestone" and milestone_id not in (None, node.target_id)):
        raise SchemaValidationError("Gate dispatch does not match validation round")
    payload["checkout"] = (
        check_gate_candidate(validation.candidate, workdir, expected_attachment=expected_attachment)
        if expected_attachment is not None else check_gate_candidate(validation.candidate, workdir)
    )
    if source:
        payload["source"] = (
            check_gate_candidate(validation.candidate, source, expected_attachment=expected_source_attachment)
            if expected_source_attachment is not None else check_gate_candidate(validation.candidate, source)
        )
    else:
        payload["source"] = payload["checkout"]
    if has_regression_runner(workdir):
        if targeted_modules(command, workdir):
            payload["targeted"] = register_targeted(payload["log_key"])
        if "targeted" in payload or classify_regression(command, workdir) == "full":
            payload["regression_required"] = True
    store.log_event(node.run_id, "gate_started",
                    task_id=node.target_id if node.node_kind == "task" else None,
                    milestone_id=node.target_id if node.node_kind == "milestone" else milestone_id,
                    message=f"Gate {index}/{total} started: `{command[:200]}`",
                    payload=dict(payload, timeout_sec=timeout_sec))
    return payload["log_key"]


def receipt_payload(scope: str, target_id: str, result: Any) -> dict[str, Any]:
    """The ``gate_receipt`` payload for one gate command result (a ``GateCommandResult`` or its dict)."""
    field = result.get if isinstance(result, dict) else lambda name: getattr(result, name)
    # Leading indentation distinguishes nested TAP plans from the suite plan.
    output = "\n".join(part.rstrip() for part in (field("stdout"), field("stderr")) if part.strip())
    payload = {
        "scope": scope,
        "target_id": target_id,
        "command": field("command"),
        "exit_code": field("exit_code"),
        "passed": result.get("passed", True) if isinstance(result, dict) else result.passed,
        "duration_sec": round(float(field("duration_sec")), 3),
        "output_tail": output[-OUTPUT_TAIL_CHARS:],
    }
    environment_error = result.get("environment_error") if isinstance(result, dict) else getattr(
        result, "environment_error", None,
    )
    if environment_error is not None and environment_error is not False:
        payload["environment_error"] = environment_error
    if zero_tests(output):
        payload["zero_tests"] = True
    proof = result.get("regression") if isinstance(result, dict) else getattr(result, "regression", None)
    if proof is not None or payload["command"] == STUDIO_MILESTONE:
        payload.update(regression_required=True, regression=proof)
    payload["passed"] = _successful(payload)
    return payload


def record_gate_receipts(
    store: Any, run_id: str, scope: str, target_id: str, results: Iterable[Any],
    *, task_id: str | None = None, milestone_id: str | None = None, conn: sqlite3.Connection | None = None,
    suite: GateSuite | None = None, validation: ValidationRound | None = None, workdir: Path | None = None,
    _verified_checkout: str | None = None,
) -> None:
    """Write one ``gate_receipt`` per command, using the caller's transaction when supplied."""
    log_event = store.log_event if conn is None else partial(store._log_event_in_conn, conn)
    if suite is not None:
        raise SchemaValidationError("A frozen validation round and checkout are required")
    if validation is not None:
        node = validation.candidate.node
        if ((node.run_id, node.node_kind, node.target_id) != (run_id, scope, target_id)
                or task_id not in (None, target_id if scope == "task" else None)
                or scope == "milestone" and milestone_id not in (None, target_id)):
            raise SchemaValidationError("Incorrect gate suite target")
        if scope == "task":
            task_id = target_id
        else:
            milestone_id = target_id
    payloads = [receipt_payload(scope, target_id, r) for r in results]
    if validation is not None:
        if tuple(p["command"] for p in payloads) != validation.commands[:len(payloads)]:
            raise SchemaValidationError("Gate results do not match validation round")
        if workdir is None:
            raise SchemaValidationError("Missing gate checkout")
        if _verified_checkout is not None:
            if not isinstance(_verified_checkout, str) or not re.fullmatch(r"[0-9a-f]{64}", _verified_checkout):
                raise SchemaValidationError("Invalid gate checkout")
            checkout = _verified_checkout
        else:
            checkout = check_gate_candidate(validation.candidate, workdir)
        for index, payload in enumerate(payloads, 1):
            payload.update(_gate_metadata(validation, index), receipt_id=f"G{index}", checkout=checkout)
    for payload in payloads:
        verdict = "PASS" if payload["passed"] else f"FAIL (exit={payload['exit_code']})"
        log_event(
            run_id, "gate_receipt", task_id=task_id, milestone_id=milestone_id,
            message=f"Gate `{payload['command'][:200]}` -> {verdict}", payload=payload,
        )


@dataclass(frozen=True)
class GateEvidence:
    suite: GateSuite | None
    refs: tuple[EvidenceRef, ...]
    artifacts: Mapping[str, str]
    source: str | None = None

    @property
    def summary(self) -> str:
        return "机械验证通过" if self.suite else "无机械验证"


def live_gate_suites(candidate: Candidate, events: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Select still eligible validation rounds. A discarded prefix can never supply receipts."""
    suites = {}
    closed = set()
    identity = asdict(candidate)
    for event in events:
        if event.get("kind") not in ("gate_started", "gate_receipt", "gate_round_interrupted"):
            continue
        payload = _payload(event)
        if payload.get("candidate") != identity:
            continue
        key = payload.get("gate_suite_id")
        if (not isinstance(key, str) or not key or key in closed
                or event.get("run_id") != candidate.node.run_id
                or event.get(candidate.node.node_kind + "_id") != candidate.node.target_id):
            raise SchemaValidationError("Mismatched or retired gate round")
        if event["kind"] == "gate_started":
            suites[key] = payload
        elif key not in suites:
            raise SchemaValidationError("Unregistered gate round")
        elif event["kind"] == "gate_round_interrupted":
            closed.add(key)
            del suites[key]
    return suites


class IncompleteGateSuite(SchemaValidationError):
    """All observed receipts have valid bindings and passed, but some are still missing."""


def _index_gate_events(validation: ValidationRound, events: Iterable[dict[str, Any]], workdir: Path | None = None) -> GateEvidence:
    """Replay one run's ordered events against the caller's frozen manifest."""
    node = validation.candidate.node
    receipts = []
    refs = []
    artifacts = {}
    started = 0
    regression = {}
    source = checkout = None
    last_id = 0
    for event in events:
        kind = event.get("kind")
        if kind not in ("gate_started", "gate_receipt"):
            continue
        payload = _payload(event)
        if payload.get("gate_suite_id") != validation.gate_suite_id:
            continue
        event_id = event.get("id")
        if (type(event_id) is not int or event_id <= last_id or event.get("run_id") != node.run_id
                or event.get(f"{node.node_kind}_id") != node.target_id):
            raise SchemaValidationError("Wrong gate event owner or order")
        last_id = event_id
        index = (started if kind == "gate_started" else len(receipts)) + 1
        expected = _gate_metadata(validation, index)
        if checkout is None:
            checkout = payload.get("checkout")
        if not isinstance(checkout, str) or not checkout or payload.get("checkout") != checkout or "preindexed" in payload:
            raise SchemaValidationError("Invalid gate checkout")
        if kind == "gate_started":
            if source is None:
                source = payload.get("source")
            if not isinstance(source, str) or not source or payload.get("source") != source:
                raise SchemaValidationError("Changed gate source")
        # JSON type identity matters even for nested epoch and contract numbers (False == 0).
        actual = {key: payload.get(key) for key in expected}
        if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise SchemaValidationError("Invalid gate event binding")
        if kind == "gate_started":
            managed = workdir and has_regression_runner(workdir)
            modules = targeted_modules(payload["command"], workdir) if managed else []
            if (payload.get("regression_required") or modules or "targeted" in payload
                    or managed and classify_regression(payload["command"], workdir) == "full"):
                regression[index] = event_id, modules, payload.get("targeted")
            started += 1
            continue
        key = f"G{index}"
        if index in regression:
            start_id, modules, registration = regression[index]
            proof = payload.get("regression") or {}
            if (not payload.get("regression_required") or not isinstance(proof, dict)
                    or proof.get("suite") != validation.gate_suite_id or type(proof.get("gate")) is not int
                    or proof["gate"] != start_id
                    or proof.get("candidate") != validation.candidate.candidate_sha):
                raise SchemaValidationError(f"Wrong regression receipt {key}")
            if workdir:
                try:
                    ticket = proof["report"].partition("-")[2]
                    if modules or registration is not None:
                        if (not modules or registration["ticket"] != ticket
                                or registration["enabled"] is not proof["enabled"]
                                or payload["output_tail"].splitlines()[-1:] != ["VB-REGRESSION " + proof["sha256"]]):
                            raise ValueError("wrong targeted registration or completion digest")
                    if proof != verify_regression(dict(
                        root=workdir, sha=proof["candidate"], command=payload["command"], enabled=proof["enabled"],
                        modules=modules, index=index,
                        ticket=ticket, integrated=None, log=Path(node.run_id)/"gates"/(payload["log_key"]+".log"),
                    )):
                        raise ValueError("mismatch")
                except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                    raise SchemaValidationError(f"Invalid regression evidence {key}: {exc}") from exc
        if (payload.get("receipt_id") != key or not _successful(payload)
                or index > started):
            raise SchemaValidationError(f"Failed or unpaired gate receipt {key}")
        receipts.append(CommandReceipt(validation, index, payload["total"], payload["command"],
                                       payload["log_key"], payload["exit_code"]))
        refs.append(EvidenceRef(key, "gate", f"event/{event_id}"))
        artifacts[key] = json.dumps(payload, ensure_ascii=False)
    if started and len(receipts) < len(validation.commands):
        raise IncompleteGateSuite("Changed checkout or incomplete gate suite")
    suite = validate_gate_suite(validation, tuple(receipts), observed=validation.candidate, clean=True)
    return GateEvidence(suite, tuple(refs), artifacts, source)


def index_gate_suite(validation: ValidationRound, events: Iterable[dict[str, Any]], *,
                     workdir: Path, require_receipts: bool = False,
                     expected_attachment: str | None = None,
                     _verified_source: str | None = None) -> GateEvidence:
    """Index or reuse a completed round against the current candidate and plan, never a partial batch."""
    if require_receipts and not validation.commands:
        raise SchemaValidationError("Real gate receipts required")
    index = _index_gate_events(validation, events, workdir)
    if _verified_source is not None:
        if not isinstance(_verified_source, str) or not re.fullmatch(r"[0-9a-f]{64}", _verified_source):
            raise SchemaValidationError("Invalid gate source")
        source = _verified_source
    else:
        source = (
            check_gate_candidate(validation.candidate, workdir, expected_attachment=expected_attachment)
            if expected_attachment is not None else check_gate_candidate(validation.candidate, workdir)
        )
    if index.source and index.source != source:
        raise SchemaValidationError("Changed gate source")
    return index


def gate_receipts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every recorded gate command of a run, oldest first."""
    receipts: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "gate_receipt":
            continue
        payload = _payload(event)
        if not isinstance(payload.get("command"), str) or type(payload.get("exit_code")) is not int:
            continue
        receipt = {
            "event_id": event["id"],
            "scope": str(payload.get("scope") or ""),
            "target_id": str(payload.get("target_id") or ""),
            "command": payload["command"],
            "exit_code": payload["exit_code"],
            "passed": gate_receipt_passed(payload),
            "duration_sec": float(payload.get("duration_sec") or 0.0),
            "output_tail": str(payload.get("output_tail") or ""),
            "created_at": event["created_at"],
        }
        if isinstance(environment_error := payload.get("environment_error"), str):
            receipt["environment_error"] = environment_error
        for key in ("candidate", "gate_suite_id", "receipt_id", "commands", "commands_digest",
                    "index", "total", "log_key", "zero_tests"):
            if key in payload:
                receipt[key] = payload[key]
        receipts.append(receipt)
    return receipts


def recorded_artifact_keys(events: list[dict[str, Any]]) -> set[str]:
    return {
        key for event in events if event.get("kind") == "role_invoked"
        if isinstance(key := _payload(event).get("artifact_key"), str) and key
    }


def _read_bounded(
    path: Path, *, tail: bool = False, limit: int = ARTIFACT_MAX_BYTES, strict: bool = False,
) -> dict[str, Any] | None:
    """Read a bounded prefix or suffix of a UTF-8 artifact."""
    try:
        if path.resolve() != path.absolute() or not path.is_file():
            return None
        with path.open("rb") as handle:
            offset = 0
            if tail:
                end = handle.seek(0, os.SEEK_END)
                offset = max(0, end - limit)
                handle.seek(offset)
            data = handle.read(limit + 1)
            size = os.fstat(handle.fileno()).st_size
    except (OSError, RuntimeError, ValueError):
        return None
    truncated = offset > 0 or len(data) > limit
    if strict and truncated:
        return {"text": "", "truncated": True, "bytes": size}
    try:
        text = data[:limit].decode("utf-8", errors="strict" if strict else "replace")
    except UnicodeError:
        return None
    return {
        "text": text,
        "truncated": truncated,
        "bytes": size,
    }


def run_snapshot_path(run_dir: Path, recorded: str | None) -> Path | None:
    """Resolve the frozen input only within the directory of its owning run."""
    path = Path(recorded) if recorded else run_dir / "00_RFC.md"
    try:
        target = path.resolve()
        return target if target == path.absolute() and target.is_relative_to(run_dir.absolute()) else None
    except (OSError, RuntimeError, ValueError):
        return None


def read_rfc_snapshot(
    run: dict[str, Any] | str | Path | None, run_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Read the immutable RFC snapshot saved for a run."""
    if isinstance(run, dict):
        path = run.get("rfc_snapshot_path")
        if run_dir is not None:
            path = run_snapshot_path(Path(run_dir), path)
    else:
        path = run
    try:
        return _read_bounded(Path(path)) if path else None
    except ValueError:
        return None


def read_artifact(run_dir: Path, events: list[dict[str, Any]], artifact_key: str) -> dict[str, Any] | None:
    """Prompt and output behind a key this run recorded; ``None`` for any other key.

    The key is looked up among the run's ``role_invoked`` events, so a client can never name a path.
    """
    if not isinstance(artifact_key, str) or not is_worktree_id(artifact_key) or not any(
        e.get("kind") == "role_invoked" and e.get("run_id", run_dir.name) == run_dir.name
        and _payload(e).get("artifact_key") == artifact_key for e in events
    ):
        return None
    return {
        "artifact_key": artifact_key,
        "prompt": _read_bounded(run_dir / "prompts" / f"{artifact_key}.md"),
        "output": _read_bounded(run_dir / "out" / f"{artifact_key}.json"),
    }


class ReviewEvidence:
    """Index accepted calls once. Never derive findings from mutable output files."""

    def __init__(self, repo: Path, run_id: str, events: list[dict[str, Any]]) -> None:
        self.run_id = run_id
        self.directory = repo.resolve() / ".baton" / "runs" / run_id
        self.records: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
        self.calls: dict[str, list[str | None]] = {}
        for event in events:
            if event.get("run_id") != run_id or event["kind"] not in (
                "role_invoked", "role_completed", "review_issues_updated", "review_invalid", "repair_result_discarded",
            ):
                continue
            data = _payload(event)
            key = data.get("artifact_key")
            if isinstance(key, str) and key:
                self.records.setdefault(key.casefold(), []).append((event, data))
            if event["kind"] in ("role_invoked", "role_completed") and isinstance(data.get("call_id"), str):
                self.calls.setdefault(data["call_id"], []).append(key)

    def lookup(self, accepted: AcceptedReview, node: NodeKey, mid: str) -> dict[str, Any]:
        review = accepted.review
        req = review.request
        candidate = req.candidate
        key = review.artifact_key
        result: dict[str, Any] = dict(review_id=req.review_id, candidate_id=candidate.candidate_id,
                      cycle=candidate.cycle, correction=req.correction, status="unregistered")
        records = self.records.get(key.casefold(), [])
        if (node.run_id != self.run_id or candidate.node != node or not is_worktree_id(self.run_id)
                or not is_worktree_id(key) or [e["kind"] for e, _ in records] != [
                    "role_invoked", "role_completed", "review_issues_updated"]):
            return result
        (invoked, start), (completed, end), (updated, receipt) = records
        task = node.node_kind == "task"
        tid = node.target_id if task else None
        purpose = ("milestone_review" if not task else "task_scope_review"
                   if req.review_kind in ("scope", "scope_review", "task_scope_review") else "task_review")
        binding = dict(node_kind=node.node_kind, target_id=node.target_id, cycle=candidate.cycle,
                       candidate_id=candidate.candidate_id, review_id=req.review_id,
                       review_kind=req.review_kind, correction=req.correction, artifact_key=key)
        call_id = start.get("call_id")
        if (not isinstance(call_id, str) or not call_id or self.calls.get(call_id) != [key, key]
                or any(e.get("task_id") != tid for e, _ in records)
                or any(e.get("milestone_id") != mid for e in (invoked, completed))
                or updated.get("milestone_id") != (None if task else mid)
                or any(type(d.get(k)) is not type(v) or d[k] != v for _, d in records for k, v in binding.items())
                or any(end.get(k) != v for k, v in start.items())
                or start.get("purpose") != purpose or not start.get("role")
                or any(e.get("actor") != f"{start['role']}:{start.get('model')}" for e in (invoked, completed))
                or f"{start.get('provider')}:{start.get('model')}" != review.reviewer
                or any(start.get(k) != getattr(candidate, k) for k in ("base_sha", "candidate_sha", "tree_sha"))
                or end.get("status") != "ok" or type(end.get("exit_code")) is not int or end["exit_code"] != 0
                or receipt.get("operation_id") != "review-result/" + call_id
                or receipt.get("call_id", call_id) != call_id or receipt.get("request_id") != req.review_id
                or receipt.get("reviewed_candidate_id") != candidate.candidate_id
                or receipt.get("verdict") != accepted.effective_verdict.value):
            return result
        result.update(call_id=call_id, artifact_key=key, purpose=purpose, role=start["role"], reviewer=review.reviewer)
        result["status"] = self._output_status(review, call_id)
        return result

    def _output_status(self, review: Review, call_id: str) -> str:
        req = review.request
        candidate = req.candidate
        node = candidate.node
        blob = _read_bounded(self.directory / "out" / f"{review.artifact_key}.json", strict=True)
        if not blob or blob["truncated"]:
            return "truncated" if blob else "missing"
        try:
            text = blob["text"].strip()
            if text.startswith("```"):
                header, _, body = text.partition("\n")
                if header.strip().lower() not in ("```", "```json") or not body.endswith("```"):
                    raise ValueError
                text = body[:-3]
            raw = json.loads(text, object_pairs_hook=_review_object)
            criteria = {finding.criterion for finding in review.blocking_issues}
            checks = [dict(asdict(check), refs=list(check.refs)) for check in review.issue_checks]
            optional = dict(run_id=node.run_id, node_kind=node.node_kind, cycle=candidate.cycle,
                            correction=req.correction, call_id=call_id, artifact_key=review.artifact_key)
            if (isinstance(raw, dict) and raw.get("target_id") == node.target_id
                    and all(raw.get(k, v) == v for k, v in optional.items())
                    and raw.get("issue_checks", []) == checks
                    and isinstance(raw.get("blocking_issues", []), list)
                    and raw.get("candidate_id") == candidate.candidate_id
                    and raw.get("review_id", req.review_id) == req.review_id
                    and raw.get("verdict") == review.verdict.value
                    and raw.get("summary", raw.get("escalate_reason")) == review.summary
                    and tuple(_finding(item, criteria) for item in raw.get("blocking_issues", []))
                    == review.blocking_issues):
                return "available"
        except (ValueError, TypeError, AttributeError, RecursionError):
            pass
        return "mismatch"


def read_panel_trace(run_dir: Path, events: list[dict[str, Any]]) -> dict[str, Any]:
    """Read a recorded panel trace and only the report files authorized by its events."""
    empty = {
        "has_panel": False,
        "has_trace": False,
        "trace": None,
        "reports": {},
        "master_spec": None,
    }
    if not any(event.get("kind") in _PANEL_EVENT_KINDS for event in events):
        return empty

    old_run = {**empty, "has_panel": True}
    panel_dir = run_dir / "panel"
    try:
        panel_root = panel_dir.resolve()
        trace_target = (panel_dir / "trace.json").resolve()
    except (OSError, RuntimeError):
        return old_run
    if panel_root != panel_dir.absolute() or trace_target != panel_root / "trace.json":
        return old_run
    trace_blob = _read_bounded(trace_target)
    if trace_blob is None or trace_blob["truncated"]:
        return old_run
    try:
        trace = json.loads(trace_blob["text"])
    except (TypeError, ValueError, RecursionError):
        return old_run
    if (
        not isinstance(trace, dict)
        or trace.get("version") != 1
        or not isinstance(trace.get("members"), list)
        or not isinstance(trace.get("decisions"), list)
        or not isinstance(trace.get("decisions_status"), str)
        or trace["decisions_status"] not in _TRACE_STATUSES
    ):
        return old_run

    completed_members = {
        member_id
        for event in events
        if event.get("kind") == "panel_member_completed"
        if (_event_payload := _payload(event)).get("ok") is True
        if isinstance((member_id := _event_payload.get("member_id")), str)
    }

    def read_text(path: Path) -> dict[str, Any] | None:
        value = _read_bounded(path)
        if value is not None:
            value["text"] = value["text"].replace("\r\n", "\n").replace("\r", "\n")
        return value

    reports: dict[str, Any] = {}
    for member in trace["members"]:
        if not isinstance(member, dict) or member.get("ok") is not True:
            continue
        member_id = member.get("member_id")
        if (
            not isinstance(member_id, str)
            or not is_panel_member_id(member_id)
            or member_id not in completed_members
        ):
            continue
        try:
            target = (panel_dir / f"{member_id}.md").resolve()
        except (OSError, RuntimeError):
            continue
        if target != panel_root / f"{member_id}.md":
            continue
        reports[member_id] = read_text(target)

    try:
        master_target = (panel_dir / "master_spec.md").resolve()
    except (OSError, RuntimeError):
        master_target = None
    master_spec = read_text(master_target) if master_target == panel_root / "master_spec.md" else None
    return {
        "has_panel": True,
        "has_trace": True,
        "trace": trace,
        "reports": reports,
        "master_spec": master_spec,
    }


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


_CALL_FIELDS = ("purpose", "call_id", "provider", "cycle", "round", "attempt", "correction", "review_id")


def _invocations(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each ``role_invoked`` event with the outcome of the ``role_completed`` event that follows it."""
    calls: list[dict[str, Any]] = []
    open_calls: dict[tuple[str, ...], dict[str, Any]] = {}
    for event in events:
        kind = event.get("kind")
        if kind not in ("role_invoked", "role_completed"):
            continue
        actor = str(event.get("actor") or "")
        payload = _payload(event)
        key = (actor, str(event.get("task_id") or ""), str(event.get("milestone_id") or ""),
               str(payload.get("call_id") or ""))
        if kind == "role_invoked":
            role, _, model = actor.partition(":")
            if payload.get("purpose"):
                if isinstance(payload.get("role"), str):
                    role = payload["role"]
                if isinstance(payload.get("model"), str):
                    model = payload["model"]
            artifact_key = payload.get("artifact_key")
            call = {
                **{k: payload[k] for k in _CALL_FIELDS if k in payload and payload.get("purpose")},
                "event_id": event["id"],
                "artifact_key": artifact_key if isinstance(artifact_key, str) and artifact_key else None,
                "role": role,
                "model": model,
                "task_id": event.get("task_id"),
                "milestone_id": event.get("milestone_id"),
                "created_at": event["created_at"],
                "completed_at": None,
                "status": None,
                "duration_sec": None,
            }
            calls.append(call)
            open_calls[key] = call
        elif key in open_calls:
            call = open_calls.pop(key)
            call["completed_at"] = _float(event.get("created_at"))
            call["status"] = payload.get("status") if isinstance(payload.get("status"), str) else None
            call["duration_sec"] = _float(payload.get("duration_sec"))
            call["executor_exited"] = payload.get("failure_kind") == "executor_exited"
    return calls


def _task_dependencies(task: dict[str, Any]) -> list[str]:
    """A task's ``depends_on``, from the row or its plan spec (``spec_json``)."""
    deps = task.get("depends_on")
    if deps is None and isinstance(task.get("spec_json"), str):
        try:
            deps = json.loads(task["spec_json"]).get("depends_on")
        except (ValueError, AttributeError, RecursionError):
            deps = None
    return [str(dep) for dep in deps if isinstance(dep, str)] if isinstance(deps, list) else []


def _side(calls: list[dict[str, Any]], side: str) -> list[dict[str, Any]]:
    return [
        {key: call[key] for key in ("event_id", "artifact_key", "role", "model", "created_at", "status",
                                    "duration_sec", *_CALL_FIELDS) if key in call} | {"side": side}
        for call in calls
    ]


def derive_relay_timeline(events: list[dict[str, Any]], *, run_id: str | None = None) -> dict[str, Any]:
    """Group recorded role calls by model, in the order each model first appears."""
    calls = _invocations(events)
    by_model: dict[str, list[dict[str, Any]]] = {}
    for call in calls:
        start = float(call["created_at"])
        # After an executor exit the call is only closed when the run is next opened. Its own end is unknown.
        end = None if call.get("executor_exited") else call["completed_at"]
        bar = {
            key: call[key]
            for key in ("event_id", "artifact_key", "role", "model", "task_id", "milestone_id", "duration_sec", "status")
        }
        bar.update({k: call[k] for k in _CALL_FIELDS if k in call})
        bar.update(start=start, end=end, open=end is None)
        by_model.setdefault(call["model"], []).append(bar)

    time_range = None
    if calls:
        bars = [bar for lane in by_model.values() for bar in lane]
        last_start = max(bar["start"] for bar in bars)
        last_end = max((bar["end"] for bar in bars if bar["end"] is not None), default=last_start)
        time_range = {
            "start": min(bar["start"] for bar in bars),
            "end": max(last_start, last_end),
        }
    result: dict[str, Any] = {
        "calls": len(calls),
        "lanes": [{"model": model, "bars": bars} for model, bars in by_model.items()],
        "range": time_range,
    }
    if run_id is not None:
        result["run_id"] = run_id
    return result


def _review(events: list[dict[str, Any]], passed: str, rejected: str, **match: str) -> dict[str, Any] | None:
    for event in reversed(events):
        if event.get("kind") not in (passed, rejected):
            continue
        if any(event.get(column) != value for column, value in match.items()):
            continue
        return {
            "verdict": "PASS" if event["kind"] == passed else "REJECT",
            "summary": str(event.get("message") or ""),
            "reviewer": str(event.get("actor") or ""),
            "event_id": event["id"],
        }
    return None


def derive_handoffs(
    events: list[dict[str, Any]], milestones: list[dict[str, Any]], tasks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One entry per relay edge of the plan: who handed to whom and what the events recorded of it.

    The edges follow the plan (planner or previous milestone -> task -> milestone -> next task or
    final gate). ``recorded`` is true only when an event backs the handoff: a call to the receiving
    task, a ``task_passed`` merge, a ``milestone_passed`` merge. Every other field is a recorded value
    or empty; nothing is filled in from the plan.
    """
    calls = _invocations(events)
    receipts = gate_receipts(events)
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        by_kind.setdefault(str(event.get("kind")), []).append(event)

    def first(kind: str, **match: str) -> dict[str, Any] | None:
        return next((event for event in by_kind.get(kind, [])
                     if all(event.get(column) == value for column, value in match.items())), None)

    def latest(kind: str, **match: str) -> tuple[dict[str, Any] | None, int | None]:
        for index in range(len(events) - 1, -1, -1):
            event = events[index]
            if event.get("kind") != kind:
                continue
            if all(event.get(column) == value for column, value in match.items()):
                return event, index
        return None, None

    def latest_review_at(review_kinds: tuple[str, ...], **match: str) -> int | None:
        for index in range(len(events) - 1, -1, -1):
            event = events[index]
            if event.get("kind") not in review_kinds:
                continue
            if all(event.get(column) == value for column, value in match.items()):
                return index
        return None

    def current_pass(
        passed_kind: str, review_kinds: tuple[str, ...], retry_match: dict[str, Any], **match: str,
    ) -> dict[str, Any] | None:
        passed, pass_at = latest(passed_kind, **match)
        if passed is None or pass_at is None:
            return None
        review_at = latest_review_at(review_kinds, **match)
        if review_at is not None and pass_at < review_at:
            return None
        _retry, retry_at = latest("role_invoked", **retry_match)
        if retry_at is not None and pass_at < retry_at:
            return None
        return passed

    planner_calls = [call for call in calls if call["role"] == "tactical_planner"]
    milestone_ids = [str(m["id"]) for m in milestones]
    tasks_by_milestone: dict[str, list[dict[str, Any]]] = {mid: [] for mid in milestone_ids}
    for task in tasks:
        tasks_by_milestone.setdefault(str(task.get("milestone_id")), []).append(task)

    def milestone_out(mid: str) -> dict[str, Any]:
        """What a milestone hands on once its review passed and it merged."""
        passed = current_pass(
            "milestone_passed", ("milestone_passed", "milestone_rejected"),
            {"milestone_id": mid, "task_id": None}, milestone_id=mid,
        )
        own = [call for call in calls if call["milestone_id"] == mid and not call["task_id"]]
        task_ids = {task["id"] for task in tasks_by_milestone.get(mid, [])}
        changes = [event for event in by_kind.get("task_changes", []) if event.get("task_id") in task_ids]
        files = [str(item) for event in changes for item in _payload(event).get("changed_files") or []]
        return {
            "recorded": passed is not None,
            "event_ids": [passed["id"]] if passed else [],
            "at": passed["created_at"] if passed else None,
            "invocations": _side(own, "from"),
            "changed_files": list(dict.fromkeys(files)) if changes else None,
            "receipts": [r for r in receipts if (r["scope"], r["target_id"]) in (("milestone", mid), ("merge", f"milestone_{mid}"))],
            "review": _review(events, "milestone_passed", "milestone_rejected", milestone_id=mid),
        }

    handoffs: list[dict[str, Any]] = []
    previous: dict[str, Any] = {"kind": "planner", "id": None}
    for index, milestone in enumerate(milestones):
        mid = str(milestone["id"])
        upstream = milestone_out(milestone_ids[index - 1]) if index else None
        for task in tasks_by_milestone.get(mid, []):
            tid = str(task["id"])
            own = [call for call in calls if call["task_id"] == tid]
            into: dict[str, Any] = {
                "from": previous, "to": {"kind": "task", "id": tid},
                "recorded": bool(own),
                "event_ids": [own[0]["event_id"]] if own else [],
                "at": own[0]["created_at"] if own else None,
                "invocations": (_side(planner_calls, "from") if index == 0 else upstream["invocations"]) + _side(own[:1], "to"),
                "changed_files": upstream["changed_files"] if upstream else None,
                "receipts": upstream["receipts"] if upstream else [],
                "review": upstream["review"] if upstream else None,
                "takeover": {"status": task.get("status"), "holder": task.get("assigned_model") or task.get("current_role")
                             or task.get("assignee_role")},
                "blocked_reason": task.get("last_error") or None,
            }
            handoffs.append(into)

            passed = current_pass(
                "task_passed", ("task_review_passed", "task_review_rejected"),
                {"task_id": tid}, task_id=tid,
            )
            changes = [event for event in by_kind.get("task_changes", []) if event.get("task_id") == tid]
            files = [str(item) for event in changes for item in _payload(event).get("changed_files") or []]
            handoffs.append({
                "from": {"kind": "task", "id": tid}, "to": {"kind": "milestone", "id": mid},
                "recorded": passed is not None,
                "event_ids": [passed["id"]] if passed else [],
                "at": passed["created_at"] if passed else None,
                "invocations": _side(own, "from"),
                "changed_files": list(dict.fromkeys(files)) if changes else None,
                "receipts": [r for r in receipts if (r["scope"], r["target_id"]) in (("task", tid), ("merge", f"task_{tid}"))],
                "review": _review(events, "task_review_passed", "task_review_rejected", task_id=tid),
                "takeover": {"status": milestone.get("status"), "holder": milestone.get("reviewer_role")},
                "blocked_reason": task.get("last_error") or None,
            })
        here = {str(task["id"]) for task in tasks_by_milestone.get(mid, [])}
        for task in tasks_by_milestone.get(mid, []):
            tid = str(task["id"])
            own = [call for call in calls if call["task_id"] == tid]
            for dep in _task_dependencies(task):
                if dep == tid or dep not in here:
                    continue  # a dependency on another milestone is covered by that milestone's handoff
                handed = current_pass(
                    "task_passed", ("task_review_passed", "task_review_rejected"), {"task_id": dep}, task_id=dep,
                )
                dep_changes = [event for event in by_kind.get("task_changes", []) if event.get("task_id") == dep]
                dep_files = [str(item) for event in dep_changes for item in _payload(event).get("changed_files") or []]
                handoffs.append({
                    "from": {"kind": "task", "id": dep}, "to": {"kind": "task", "id": tid},
                    # Backed by events once the dependency merged and the receiving task was called.
                    "recorded": handed is not None and bool(own),
                    "event_ids": [handed["id"]] if handed else [],
                    "at": handed["created_at"] if handed else None,
                    "invocations": _side([call for call in calls if call["task_id"] == dep], "from") + _side(own[:1], "to"),
                    "changed_files": list(dict.fromkeys(dep_files)) if dep_changes else None,
                    "receipts": [r for r in receipts if (r["scope"], r["target_id"]) in (("task", dep), ("merge", f"task_{dep}"))],
                    "review": _review(events, "task_review_passed", "task_review_rejected", task_id=dep),
                    "takeover": {"status": task.get("status"), "holder": task.get("assigned_model")
                                 or task.get("current_role") or task.get("assignee_role")},
                    "blocked_reason": task.get("last_error") or None,
                })
        if not tasks_by_milestone.get(mid):
            handoffs.append({
                "from": previous, "to": {"kind": "milestone", "id": mid},
                "recorded": False, "event_ids": [], "at": None, "invocations": [], "changed_files": None,
                "receipts": [], "review": None,
                "takeover": {"status": milestone.get("status"), "holder": milestone.get("reviewer_role")},
                "blocked_reason": None,
            })
        previous = {"kind": "milestone", "id": mid}

    ready = first("ready_for_final_gate")
    approved = first("final_gate_approved")
    last = milestone_out(milestone_ids[-1]) if milestone_ids else None
    final_ready = ready if ready is not None and (last is None or last["recorded"]) else None
    handoffs.append({
        "from": previous, "to": {"kind": "final_gate", "id": None},
        "recorded": final_ready is not None,
        "event_ids": [final_ready["id"]] if final_ready else [],
        "at": final_ready["created_at"] if final_ready else None,
        "invocations": last["invocations"] if last else _side(planner_calls, "from"),
        "changed_files": last["changed_files"] if last else None,
        "receipts": (last["receipts"] if last else []) + [r for r in receipts if r["scope"] == "final"],
        "review": last["review"] if last else None,
        "takeover": {"status": "APPROVED" if approved else ("WAITING" if final_ready else None),
                     "holder": "human" if final_ready else None},
        "blocked_reason": None,
    })
    for handoff in handoffs:
        handoff["id"] = ">".join(
            ref["kind"] if ref["id"] is None else f"{ref['kind']}:{ref['id']}" for ref in (handoff["from"], handoff["to"])
        )
    return handoffs


def _numbered_clauses(lines: Iterable[str]) -> list[tuple[int, list[str]]]:
    """Group unfenced acceptance lines, retaining indentation and original line endings."""
    clauses: list[tuple[int, list[str]]] = []
    current = None
    for line in lines:
        body = line.rstrip("\r\n")
        if match := _NUMBERED.match(body):
            current = [match["text"] + line[len(body):]]
            clauses.append((int(match["index"]), current))
        elif not body.strip():
            current = None
        elif current is not None:
            current.append(line)
    return clauses


def acceptance_criteria(rfc_text: str, *, repair: bool = False) -> list[dict[str, Any]]:
    """The numbered acceptance criteria of an RFC, each with its own text (fenced blocks excluded)."""
    if repair:
        _, clauses = _repair_sections(rfc_text)
        return [{"index": index, "text": " ".join(line.strip() for line in text.splitlines())}
                for index, text in clauses.items()]
    lines = _parse_document(rfc_text)[0].get("acceptance", [])
    return [{"index": index, "text": " ".join(line.strip() for line in parts)}
            for index, parts in _numbered_clauses(lines)]


from .repair_material import (  # noqa: E402  repair material moved out; names re-exported
    MaterialNeedsSplit, MaterialTooLarge, RepairMaterial, ReviewSample, _repair_sections, build_repair_material,
    evidence_digest, freeze_repair_rfc, read_repair_rfc, repair_criteria,
)


def _command_ends_cleanly(text: str, end: int) -> bool:
    if end >= len(text):
        return True
    char = text[end]
    if char.isalnum() or char == "_":
        return False
    if char == ":":
        # npm script names such as test:e2e must match the whole command.
        return end + 1 == len(text) or text[end + 1].isspace()
    if char in "./\\-":
        if char != ".":
            return False
        following = text[end + 1:end + 2]
        return not following or following.isspace() or following in "\"'`)]}。，；："
    if char in " \t":
        rest = text[end:].lstrip(" \t")
        if rest.startswith("-"):
            return False
        if rest.startswith("."):
            following = rest[1:2]
            return not following or following.isspace()
    return True


def _cites_command(text: str, command: str) -> bool:
    command = command.strip()
    if not command:
        return False
    spans = _INLINE_CODE.findall(text)
    if any(span.strip() == command for span in spans):
        return True
    if any(part.strip() == command for span in spans for part in _INLINE_COMMAND_SPLIT.split(span)):
        return True
    if not any(char.isspace() for char in command):
        # One word could be ordinary prose ("make sure ..."); it counts only as inline code.
        return False
    plain = _INLINE_CODE.sub(" ", text)
    for match in re.finditer(rf"(?<![\w./\\-]){re.escape(command)}", plain):
        if _command_ends_cleanly(plain, match.end()):
            return True
    return False


def _cites_path(text: str, path: str) -> bool:
    path = path.strip()
    if not path:
        return False
    return re.search(rf"(?<![\w./\\-]){re.escape(path)}(?![\w/\\-])", text) is not None


def _confirmed_bindings(events: list[dict[str, Any]]) -> dict[tuple[int, str], dict[str, Any]]:
    launched: dict[tuple[int, str], dict[str, Any]] = {}
    confirmed: dict[tuple[int, str], dict[str, Any]] = {}
    for event in events:
        kind = event.get("kind")
        if kind == "guided_launch_selection":
            launched.clear()
            bindings = _payload(event).get("criterion_bindings")
            target, via = launched, "launch"
        elif kind == "criterion_binding_confirmed":
            bindings = [_payload(event)]
            target, via = confirmed, "event"
        else:
            continue
        if not isinstance(bindings, list):
            continue
        for binding in bindings:
            if not isinstance(binding, dict) or (via == "launch" and binding.get("confirmed") is not True):
                continue
            index, text = binding.get("criterion_index"), binding.get("criterion_text")
            commands, source = binding.get("gate_commands"), binding.get("source")
            if (type(index) is not int or index < 1 or not isinstance(text, str) or not text.strip()
                    or source not in ("human_confirmed", "human_edited")
                    or not isinstance(commands, list) or not commands
                    or any(not isinstance(command, str) or not command.strip() for command in commands)):
                continue
            text = text.strip()
            commands = [command.strip() for command in commands]
            target[index, text] = {"gate_commands": list(dict.fromkeys(commands)), "source": source,
                                   "confirmed": True, "via": via}
    return launched | confirmed


def _latest_gate_results(events: list[dict[str, Any]], receipts: list[dict[str, Any]]) -> dict[str, str]:
    """Historical display only. A newer incomplete round supersedes earlier green commands."""
    latest: dict[str, tuple[int, str]] = {}
    for receipt in receipts:
        result = "environment_error" if "environment_error" in receipt else "passed" if receipt["passed"] else "failed"
        latest[receipt["command"]] = receipt["event_id"], result
    rounds: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        if event.get("kind") not in ("gate_started", "gate_receipt"):
            continue
        payload = _payload(event)
        key = payload.get("gate_suite_id")
        if isinstance(key, str) and key:
            rounds.setdefault(key, []).append(event)
    for key, rows in rounds.items():
        first = _payload(rows[0])
        commands = first.get("commands")
        if not isinstance(commands, list) or not all(isinstance(c, str) for c in commands):
            commands = []
        # A suite initially covers its entire manifest. Later events advance only their own command
        # because another target or the final checks can run the same command in between.
        observed = dict.fromkeys(commands, rows[0]["id"])
        recorded = []
        for row in rows:
            payload = _payload(row)
            if row["kind"] == "gate_receipt":
                recorded.append(payload)
            if isinstance(command := payload.get("command"), str):
                observed[command] = row["id"]
        try:
            raw = dict(first["candidate"])
            candidate = Candidate(node=NodeKey(**raw.pop("node")), **raw)
            validation = ValidationRound(candidate, key, tuple(commands))
            _index_gate_events(validation, rows)
            result = "passed"
        except (KeyError, TypeError, AttributeError, SchemaValidationError):
            result = "incomplete"
            if any(r.get("environment_error") for r in recorded):
                result = "environment_error"
            elif any(not _successful(r) for r in recorded):
                result = "failed"
        for command, event_id in observed.items():
            if command not in latest or latest[command][0] <= event_id:
                latest[command] = event_id, result
    return {command: result for command, (_, result) in latest.items()}


def derive_evidence(
    rfc_text: str | None, events: list[dict[str, Any]], *, run_dir: Path | None = None,
    plan_bindings: Iterable[CriterionBinding] | None = None,
) -> dict[str, Any]:
    """Project criteria against recorded commands and files, with human bindings taking precedence."""
    receipts = gate_receipts(events)
    latest = _latest_gate_results(events, receipts)
    bindings = _confirmed_bindings(events)
    proposals = {(binding.criterion_index, binding.criterion_text): binding for binding in plan_bindings or ()
                 if binding.gate_commands}
    file_tasks: dict[str, list[str]] = {}
    for event in events:
        if event.get("kind") != "task_changes":
            continue
        files = _payload(event).get("changed_files")
        if not isinstance(files, list):
            continue
        task_id = event.get("task_id")
        for path in files:
            task_ids = file_tasks.setdefault(str(path), [])
            if isinstance(task_id, str) and task_id and task_id not in task_ids:
                task_ids.append(task_id)

    attributed_commands: set[str] = set()
    cited_files: set[str] = set()
    rows: list[dict[str, Any]] = []
    for criterion in acceptance_criteria(rfc_text or ""):
        text = criterion["text"]
        key = criterion["index"], text
        binding = bindings.get(key)
        proposed = proposals.get(key) if binding is None else None
        cited_commands = {command for command in latest if _cites_command(text, command)}
        commands = set(binding["gate_commands"]) if binding else cited_commands
        attributed_commands.update(commands)
        missing = [command for command in binding["gate_commands"]
                   if latest.get(command, "incomplete") == "incomplete"] if binding else []
        linked = [receipt for receipt in receipts if receipt["command"] in commands]
        files = [path for path in file_tasks if _cites_path(text, path)]
        cited_files.update(files)
        results = {latest[command] for command in commands if command in latest}
        result = None
        if "failed" in results:
            state, result = "receipt", "failed"
        elif "environment_error" in results:
            state, result = "receipt", "environment_error"
        elif missing or "incomplete" in results:
            state = "bound_not_run"
        elif linked:
            state, result = "receipt", "passed"
        else:
            state = "files_only" if files else "not_linked"
        rows.append({
            **criterion,
            "state": state,
            "result": result,
            "receipts": linked,
            "files": files,
            "source": "binding" if binding else "citation" if linked or files else None,
            "binding": binding,
            "proposal": {"gate_commands": list(proposed.gate_commands), "source": "model_proposed"} if proposed else None,
            "missing_commands": missing,
        })
    return {
        "rfc_available": rfc_text is not None,
        "criteria": rows,
        "run_level_receipts": [receipt for receipt in receipts if receipt["command"] not in attributed_commands],
        "file_tasks": file_tasks,
        "run_level_files": [path for path in file_tasks if path not in cited_files],
        "summary": {
            "criteria": len(rows),
            "passed": sum(row["result"] == "passed" for row in rows),
            "failed": sum(row["result"] == "failed" for row in rows),
            "environment_error": sum(row["result"] == "environment_error" for row in rows),
            "files_only": sum(row["state"] == "files_only" for row in rows),
            "not_linked": sum(row["state"] == "not_linked" for row in rows),
            "bound_not_run": sum(row["state"] == "bound_not_run" for row in rows),
            "proposals": sum(row["proposal"] is not None for row in rows),
            "receipts": len(receipts),
        },
        "task_summaries": task_deliverable_summaries(run_dir, events),
    }

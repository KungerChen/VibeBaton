"""Repair material for v1 reviews: frozen RFC sections, review samples and criteria (moved from evidence).

Names of ``vibebaton.evidence`` are looked up there when called, so patches of
``vibebaton.evidence.X`` still reach this code.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping

from .review_repair import CandidateEvidence, CriterionRef, IssueImpact, ReviewRequest
from .schemas import CriterionBinding, MilestoneSpec, SchemaValidationError, TaskSpec


def freeze_repair_rfc(run_dir: Path, source: Path) -> str:
    """First execution only, for v1 runs without a launch snapshot. Persist the returned SHA-256."""
    path = _evidence.run_snapshot_path(run_dir, None)
    if path is None:
        raise _evidence.SchemaValidationError("Unsafe RFC snapshot path")
    try:
        data = source.read_bytes()
        data.decode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
    except (OSError, UnicodeError) as exc:
        raise _evidence.SchemaValidationError(f"Cannot freeze RFC snapshot: {exc}") from exc
    return hashlib.sha256(data).hexdigest()


def read_repair_rfc(run_dir: Path, expected_hash: str, recorded: str | None = None) -> str:
    """Read the full launch or first-execution snapshot. Never recreate missing input on resume."""
    path = _evidence.run_snapshot_path(run_dir, recorded)
    if path is None:
        raise _evidence.SchemaValidationError("Unsafe RFC snapshot path")
    try:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_hash:
            raise _evidence.SchemaValidationError("RFC snapshot hash mismatch")
        return data.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise _evidence.SchemaValidationError(f"Cannot read RFC snapshot: {exc}") from exc


def _repair_sections(text: str) -> tuple[dict[str, list[str]], dict[int, str]]:
    """Keep raw sections, including fenced examples, blank lines and subordinate headings."""
    sections: dict[str, list[list[str]]] = {"acceptance": [], "constraints": []}
    acceptance_lines: list[str] = []
    section = fence = None
    depth = 0
    parents: list[tuple[str, int, list[str]]] = []
    block: list[str] = []
    lines = text.splitlines(keepends=True)
    headings = {}
    fenced = set()
    for pos, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if fence:
            fenced.add(pos)
            if _evidence._closes_fence(body, fence):
                fence = None
        elif fence := _evidence._opening_fence(body):
            fenced.add(pos)
        elif heading := _evidence._parse_heading(body):
            headings[pos] = heading

    ends = dict(zip(headings, [*list(headings)[1:], len(lines)]))
    for pos, line in enumerate(lines):
        if pos in headings:
            label, kind, inline = headings[pos]
            level = len(line.lstrip()) - len(line.lstrip().lstrip("#"))
            acceptance_lines.append("")
            # A declared section owns its subject, even when it discusses a boundary.
            limitation = kind is None and re.search(r"known\s+limitations?\b|已知限制", label, re.I)
            test_group = not limitation and re.search(r"tests?\b|testing|测试", label, re.I)
            if not level and parents and parents[-1][0] == "acceptance" and test_group:
                section, depth, block = parents.pop()
            if limitation:
                kind = "constraints"
            elif kind is None and _evidence._BOUNDARY_HEADING.search(label):
                # Keep test group labels in the acceptance section, but keep
                # independently numbered limitations out of the criterion sequence.
                group = not level and section == "acceptance" and (
                    test_group or not re.search(r"boundar|边界", label, re.IGNORECASE)
                )
                if not group:
                    kind = "constraints"
            # A bold root must retain ordinary Markdown subheadings. Within
            # a section a bold label is subordinate, never a new document root.
            level = level or depth + 1
            while parents and level <= depth:
                section, depth, block = parents.pop()
            nested = (section is not None and level > depth and kind != section
                      and kind in sections
                      and (headings[pos][1] is not None or not re.fullmatch(r"concurrency|并发", label, re.I)))
            if nested and re.match(r"tests?\b|testing\b", label, re.IGNORECASE):
                nested = bool(_evidence.acceptance_criteria("".join(lines[pos:ends[pos]])))
            if nested:
                parents.append((section, depth, block))
            if nested or not section or level <= depth:
                section = kind if kind in sections else None
                depth = level if section else 0
                if section:
                    block = []
                    sections[section].append(block)
            if section == "acceptance":
                acceptance_lines.append(inline + line[len(line.rstrip("\r\n")):])
        elif section == "acceptance" and pos not in fenced:
            acceptance_lines.append(line)
        if section:
            block.append(line)

    clauses = {}
    for index, parts in _evidence._numbered_clauses(acceptance_lines):
        if index in clauses:
            raise _evidence.SchemaValidationError(f"Ambiguous RFC criterion AC-{index}")
        clauses[index] = parts
    return ({key: ["".join(lines) for lines in blocks] for key, blocks in sections.items()},
            {index: "".join(lines).rstrip("\r\n") for index, lines in clauses.items()})


class MaterialNeedsSplit(SchemaValidationError):
    """The reviewer cannot receive the entire repair delta."""


class MaterialTooLarge(MaterialNeedsSplit):
    """Complete evidence cannot fit the selected review context."""


@dataclass(frozen=True)
class RepairMaterial:
    """Use criteria directly in ReviewContext and send the complete JSON to the selected role."""
    criteria: tuple[CriterionRef, ...]
    content: str
    context_hash: str


def evidence_digest(value: _evidence.CandidateEvidence) -> str:
    return hashlib.sha256(json.dumps(asdict(value), sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class ReviewSample:
    """Explicit v1 input from the candidate producer. Gate contents always come from the store."""
    request: ReviewRequest
    spec: TaskSpec | MilestoneSpec
    expected_hash: str
    evidence: CandidateEvidence
    artifacts: Mapping[str, str]
    max_chars: int
    impacts: Mapping[str, IssueImpact] = field(default_factory=dict)
    bindings: tuple[CriterionBinding, ...] = ()
    recorded: str | None = None
    known_limitations: tuple[str, ...] = ()

    workdir: Path | None = None
    approvals: tuple[str, ...] = ()

    def indexed_artifacts(
        self, events: list[dict[str, Any]], *, workdir: Path | None = None,
        _verified_source: str | None = None,
    ) -> dict[str, str]:
        candidate = self.evidence.candidate
        suite = self.evidence.gate_suite
        if (self.request.candidate != candidate or self.request.evidence != self.evidence.refs
                or candidate.node.target_id != self.spec.id
                or (candidate.node.node_kind == "milestone") != isinstance(self.spec, _evidence.MilestoneSpec)):
            raise _evidence.SchemaValidationError("Mismatched review evidence or target")
        required = tuple(self.spec.gate_commands if isinstance(self.spec, _evidence.MilestoneSpec)
                         else [self.spec.verify_cmd] if self.spec.verify_cmd else [])
        root = workdir or self.workdir
        if not root or self.request.no_commands != (not required) or bool(suite) != bool(required):
            raise _evidence.SchemaValidationError("Missing checkout or invalid gate plan")
        if suite and (not suite.passed or suite.candidate != candidate):
            raise _evidence.SchemaValidationError("Missing successful candidate gate suite")
        if not any(ref.kind in ("file", "change") for ref in self.evidence.refs):
            raise _evidence.SchemaValidationError("Missing candidate files or changes")
        if self.evidence.suspicious_ids and not self.evidence.delta_present:
            raise _evidence.SchemaValidationError("Flagged change without repair delta")
        sealed = [_evidence._payload(e) for e in events if e.get("kind") == "repair_scope_checked"
                  and _evidence._payload(e).get("candidate") == asdict(candidate)
                  and _evidence._payload(e).get("result") == "pending_review"]
        if sealed and (len(sealed) != 1 or sealed[0].get("evidence_digest") != _evidence.evidence_digest(self.evidence)):
            raise _evidence.SchemaValidationError("Changed repair evidence or validation round")
        artifacts = dict(self.artifacts)
        gates = tuple(ref for ref in self.evidence.refs if ref.kind == "gate")
        if suite:
            validation = _evidence.ValidationRound(candidate, suite.gate_suite_id, required)
            index = _evidence.index_gate_suite(validation, events, workdir=root, _verified_source=_verified_source)
            if gates != index.refs or index.suite != suite or artifacts.keys() & index.artifacts.keys():
                raise _evidence.SchemaValidationError("Conflicting gate receipts")
            artifacts.update(index.artifacts)
        elif gates:
            raise _evidence.SchemaValidationError("Unexpected gate receipts")
        elif _verified_source is None:
            _evidence.check_gate_candidate(candidate, root)
        elif not isinstance(_verified_source, str) or not re.fullmatch(r"[0-9a-f]{64}", _verified_source):
            raise _evidence.SchemaValidationError("Invalid gate source")
        for ref in self.evidence.refs:
            if ref.kind != "gate":
                digest = hashlib.sha256(artifacts.get(ref.id, "").encode()).hexdigest()
                if ref.artifact_key != f"{candidate.tree_sha}/{ref.kind}/{digest}":
                    raise _evidence.SchemaValidationError(f"Changed candidate artifact {ref.id}")
        for ref, command in zip(gates, required):
            coverage = self.evidence.bindings.get(ref.id)
            if coverage and coverage.command != command:
                raise _evidence.SchemaValidationError(f"Invalid candidate gate receipt {ref.id}")
        return artifacts


def repair_criteria(expected_hash: str, sections: dict[str, list[str]], clauses: dict[int, str],
                    specs: Iterable[_evidence.TaskSpec], constraints: Iterable[str] = ()) -> dict[str, _evidence.CriterionRef]:
    refs: dict[str, _evidence.CriterionRef] = {}

    def add(key: str, index: int, clause: str) -> None:
        if key in refs or index < 1 or not clause.strip():
            raise _evidence.SchemaValidationError(f"Invalid or ambiguous criterion {key}")
        refs[key] = _evidence.CriterionRef(key, expected_hash, index, clause)

    for index, clause in clauses.items():
        add(f"AC-{index}", index, clause)
    for index, section in enumerate(sections["acceptance"], 1):
        if not clauses or not _evidence.acceptance_criteria(section):
            add(f"acceptance/{index}", index, section)
    for task in specs:
        for index, clause in enumerate(task.acceptance_criteria, 1):
            add(f"task/{task.id}/{index}", index, clause)
    for index, clause in enumerate((*sections["constraints"], *constraints), 1):
        add(f"constraint/{index}", index, clause)

    return refs


def build_repair_material(
    purpose: Literal["initial", "rereview", "repair", "correction", "milestone"],
    *, run_dir: Path, expected_hash: str, state: _evidence.NodeState, spec: _evidence.TaskSpec | _evidence.MilestoneSpec,
    evidence: _evidence.CandidateEvidence, artifacts: Mapping[str, str], max_chars: int | None,
    recorded: str | None = None, tasks: tuple[_evidence.NodeState, ...] = (),
    bindings: Iterable[_evidence.CriterionBinding] = (), impacts: Mapping[str, _evidence.IssueImpact] | None = None,
    constraints: tuple[str, ...] = (), known_limitations: tuple[str, ...] = (),
    approvals: tuple[str, ...] = (), correction_errors: tuple[str, ...] = (),
    deferrals: tuple[dict[str, Any], ...] = (),
    handoffs: tuple[dict[str, Any], ...] = (),
) -> _evidence.RepairMaterial:
    """Build one independent v1 request. Artifacts are full contents keyed by evidence ID.

    Supply the frozen plan and all existing child states. Gate bindings annotate requirements,
    never narrow ownership. The caller reserves template overhead before passing max_chars.
    """
    text = _evidence.read_repair_rfc(run_dir, expected_hash, recorded)
    sections, clauses = _evidence._repair_sections(text)
    if not sections["acceptance"]:
        raise _evidence.SchemaValidationError("Missing RFC acceptance section")
    milestone = isinstance(spec, _evidence.MilestoneSpec)
    if (spec.id != state.node.target_id or milestone != (state.node.node_kind == "milestone")
            or purpose not in ("initial", "rereview", "repair", "correction", "milestone")
            or (purpose == "milestone" and not milestone)
            or (purpose == "correction") != bool(correction_errors)
            or any(not error.strip() for error in correction_errors)):
        raise _evidence.SchemaValidationError("Invalid repair material target or purpose")
    specs = spec.tasks if milestone else [spec]
    task_ids = {task.id for task in specs}
    child_ids = {t.node.target_id for t in tasks}
    reviewed = {task.id for task in specs if task.reviewer_role is not None}
    if len(task_ids) != len(specs) or (milestone and (
            len(child_ids) != len(tasks) or not reviewed <= child_ids <= task_ids)):
        raise _evidence.SchemaValidationError("Incomplete or duplicate milestone children")

    refs = _evidence.repair_criteria(expected_hash, sections, clauses, specs, constraints)
    normalized = {i: " ".join(line.strip() for line in clause.splitlines()) for i, clause in clauses.items()}
    confirmed = []
    bindings = tuple(bindings)
    for binding in bindings:
        if not binding.confirmed:
            continue
        ref = refs.get(binding.criterion_id)
        if (binding.confirmed is not True or not ref or binding.criterion_id != f"AC-{binding.criterion_index}"
                or normalized.get(ref.index) != binding.criterion_text
                or binding.source not in ("human_confirmed", "human_edited")
                or not binding.gate_commands or any(not cmd.strip() for cmd in binding.gate_commands)):
            raise _evidence.SchemaValidationError(f"Invalid confirmed binding {binding.criterion_id}")
        confirmed.append(asdict(binding))

    if evidence.candidate != state.candidate or evidence.gate_suite != state.gate_suite:
        raise _evidence.SchemaValidationError("Evidence belongs to another candidate or gate suite")
    changes = {r.id for r in evidence.refs if r.kind == "change"}
    repair = next((item for item in reversed(state.rounds)
                   if item.billing_status == "charged" and item.output_candidate == state.candidate), None)
    changed = repair and (repair.changed_paths or repair.input_candidate.tree_sha != state.candidate.tree_sha)
    if (not evidence.delta_complete or (evidence.delta_present and not changes)
            or (changed and not evidence.delta_present)):
        raise _evidence.MaterialNeedsSplit("Incomplete repair delta, manual split required")
    ids = {r.id for r in evidence.refs}
    gates = {r.id for r in evidence.refs if r.kind == "gate"}
    if deferrals and not evidence.receipts:
        raise _evidence.SchemaValidationError("Scope deferrals require real gate receipts")
    suite = evidence.gate_suite
    if (not ids or len(ids) != len(evidence.refs) or ids != set(artifacts)
            or any(r.kind not in ("file", "gate", "change") or not r.id.strip()
                   or not r.artifact_key.strip() or not artifacts[r.id].strip()
                   for r in evidence.refs)
            or gates != set(suite.receipt_ids if suite else ())
            or not changes.issuperset(evidence.suspicious_ids)):
        raise _evidence.SchemaValidationError("Missing or invalid candidate evidence reference")
    for receipt, coverage in evidence.bindings.items():
        if (receipt not in gates or refs.get(coverage.criterion.id) != coverage.criterion
                or not coverage.command.strip()):
            raise _evidence.SchemaValidationError(f"Invalid receipt criterion reference {receipt}")

        if any(b.confirmed and b.criterion_id == coverage.criterion.id and coverage.command not in b.gate_commands
               for b in bindings):
            raise _evidence.SchemaValidationError(f"Conflicting confirmed binding for {receipt}")

    issues = _evidence._issue_index(state, tasks)
    for key, issue in issues.items():
        if issue.finding.criterion not in refs or (issue.source_id and (
                not key.startswith("milestone/") or not issue.source_id.startswith("task/")
                or issue.source_id not in issues or issues[issue.source_id].finding != issue.finding)):
            raise _evidence.SchemaValidationError(f"Invalid issue reference {key}")
    selection = _evidence.select_required_issues(state, evidence, impacts or {}, tasks, bindings)
    required = selection.required_issue_ids
    priority = {issues[key].finding.criterion for key in required}
    criteria = tuple(sorted(refs.values(), key=lambda ref: ref.id not in priority))
    payload = {
        "cycle": state.cycle, "repair_round": repair.round if repair else 0,
        "changed_paths": repair.changed_paths if repair else (),
        "input_candidate": asdict(repair.input_candidate) if repair else None,
        "purpose": purpose, "target_id": spec.id, "candidate_id": state.candidate.candidate_id,
        "document_hash": expected_hash, "goal": spec.title,
        "tasks": [{"id": t.id, "title": t.title, "description": t.description,
                   "allowed_paths": t.allowed_paths, "verify_cmd": t.verify_cmd} for t in specs],
        "criteria": [asdict(ref) for ref in criteria], "acceptance_sections": sections["acceptance"],
        "criterion_bindings": confirmed, "known_limitations": known_limitations, "approvals": approvals,
        "issues": {key: asdict(issue) for key, issue in issues.items()},
        **asdict(selection), "evidence": asdict(evidence), "artifacts": dict(artifacts),
    }
    if not gates:
        payload["mechanical_verification"] = "无机械验证"
    if purpose == "repair":
        payload["must_fix"] = [key for key in required if issues[key].status != _evidence.IssueStatus.RESOLVED
                               and not key.startswith("task/")]
        payload["protect"] = [key for key in required if issues[key].status == _evidence.IssueStatus.RESOLVED]
    if state.pending:
        payload.update(review_id=state.pending.request.review_id, review_kind=state.pending.request.review_kind)
    if impacts:
        payload["impacts"] = {key: asdict(value) for key, value in impacts.items()}
    if deferrals:
        payload["pending_scope_deferrals"] = deferrals
    if handoffs:
        payload["manual_handoffs"] = handoffs
    # The correction may add diagnostics, but must not replace any original evidence.
    context = {k: v for k, v in payload.items() if k != "purpose"}
    context_hash = hashlib.sha256(json.dumps(context, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if purpose == "correction":
        payload["original_purpose"] = "milestone" if milestone else ("rereview" if issues else "initial")
        payload["correction_errors"] = correction_errors
        payload["instruction"] = "Correct the review response only. Do not edit code."
    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if max_chars is not None and len(content) > max_chars:
        raise _evidence.MaterialTooLarge(f"Complete material needs {len(content)} chars, manual split required")
    return _evidence.RepairMaterial(criteria, content, context_hash)


from . import evidence as _evidence  # noqa: E402  (evidence imports this module first)

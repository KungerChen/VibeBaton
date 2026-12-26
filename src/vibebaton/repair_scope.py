"""Repair worker scope, receipts, delta checks, artifacts and merge progress (moved from review_repair)."""
from __future__ import annotations

import ast
import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal, Mapping

from .schemas import CriterionBinding, SchemaValidationError, VerdictKind


RepairOperation = Literal["create", "modify", "delete", "rename"]
_OPERATIONS = ("create", "modify", "delete", "rename")


@dataclass(frozen=True)
class RepairBaseline:
    candidate: Candidate  # fixed input, including across self-heals
    round: int

    def __post_init__(self) -> None:
        if type(self.round) is not int or self.round < 1:
            raise SchemaValidationError("Invalid repair round")


@dataclass(frozen=True)
class ExactGrant:
    node: NodeKey
    cycle: int
    path: str
    operation: RepairOperation
    issue_id: str


@dataclass(frozen=True)
class OuterScope:
    """Caller supplies effective plan patterns and only live, approved grants.

    For a milestone union the effective task patterns and historical fallback
    files of tasks without a whitelist. Never inherit task grants.
    """
    allowed_paths: tuple[str, ...] = ()
    delivery_files: tuple[str, ...] = ()
    grants: tuple[ExactGrant, ...] = ()
    protected: tuple[str, ...] = ()  # preset files, shared roots, unsafe links

    def permits(self, candidate: Candidate, path: str, operation: RepairOperation, issue_id: str = "") -> bool:
        from .git_ops import _is_ephemeral_artifact, _matches_any_glob

        folded = _path(path, "scope").casefold()
        if _is_ephemeral_artifact(folded) or any(
            folded == p.casefold() or folded.startswith(p.casefold() + "/") for p in self.protected
        ):
            return False
        fallback = not self.allowed_paths or candidate.node.node_kind == "milestone"
        return (_matches_any_glob(path, list(self.allowed_paths))
                or (fallback and path in self.delivery_files)
                or (bool(issue_id) and ExactGrant(candidate.node, candidate.cycle, path, operation, issue_id) in self.grants))


@dataclass(frozen=True)
class RepairPath:
    issue_id: str
    path: str
    operation: RepairOperation
    reason: str


@dataclass(frozen=True)
class ScopeRequest:
    baseline: RepairBaseline
    missing: tuple[RepairPath, ...]


@dataclass(frozen=True)
class RepairScope:
    """All requested entries are necessary. Resolve missing authority before dispatch."""
    baseline: RepairBaseline
    outer: OuterScope
    issue_ids: tuple[str, ...]
    paths: tuple[RepairPath, ...]

    def __post_init__(self) -> None:
        ids = {_text(i, "issue_id") for i in self.issue_ids}
        if not ids or len(ids) != len(self.issue_ids) or ids != {p.issue_id for p in self.paths}:
            raise SchemaValidationError("Empty or incomplete repair scope")
        names: dict[str, str] = {}
        for p in self.paths:
            _text(p.reason, "path reason")
            if p.operation not in _OPERATIONS or not self.outer.permits(self.baseline.candidate, p.path, p.operation, p.issue_id):
                raise SchemaValidationError(f"Outside repair authority: {p.path}")
            if names.setdefault(p.path.casefold(), p.path) != p.path:
                raise SchemaValidationError(f"Ambiguous repair path: {p.path}")

    @property
    def allowed_files(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(p.path for p in self.paths))


def repair_worker_input(state: NodeState, scope: RepairScope, criteria: tuple[CriterionRef, ...],
                        *, goal: str, gate_result: str, children: tuple[NodeState, ...] = (),
                        bindings: tuple[CriterionBinding, ...] = (), approvals: tuple[str, ...] = (),
                        known_limitations: tuple[str, ...] = (), commands: tuple[str, ...] = (),
                        acceptance_sections: tuple[str, ...] = ()) -> dict[str, object]:
    """Include all resolved blockers conservatively. Never forward free-form review summaries."""
    blockers = [i for i in state.issues if i.finding.tier == "blocking"]
    required = [i for i in blockers if i.status != IssueStatus.RESOLVED]
    clauses = {c.id: c for c in criteria}
    last = state.rounds[-1] if state.rounds else None
    if registered_dispatch(state):
        if (scope.baseline != RepairBaseline(last.input_candidate, last.round)
                or scope.issue_ids != last.issue_ids or set(scope.allowed_files) != set(last.allowed_files)):
            raise SchemaValidationError("Repair input differs from registered round")
    elif scope.baseline.round != len(state.rounds) + 1:
        raise SchemaValidationError("Unexpected repair round")
    if (scope.baseline.candidate != state.candidate or len(clauses) != len(criteria)
            or set(scope.issue_ids) != {i.id for i in required}):
        raise SchemaValidationError("Stale or incomplete repair input")

    def item(issue: Issue) -> dict[str, object]:
        f = issue.finding
        clause = clauses.get(f.criterion)
        if not clause or not all(s.strip() for s in (
            clause.document_hash, clause.text, f.file, f.suggested_fix, f.verification
        )):
            raise SchemaValidationError(f"Incomplete repair evidence: {issue.id}")
        return {"id": issue.id, "finding": asdict(f), "clause": asdict(clause)}

    return {"candidate_id": state.candidate.candidate_id, "baseline": asdict(scope.baseline),
            "goal": goal, "gate_result": gate_result, "allowed_files": scope.allowed_files,
            "approved_scope": [asdict(p) for p in scope.paths],
            "read_only": dict(criteria=[asdict(c) for c in criteria], approvals=approvals,
                              acceptance_sections=acceptance_sections,
                              bindings=[asdict(b) for b in bindings if b.confirmed],
                              known_limitations=known_limitations, commands=commands),
            "must_fix": [item(i) for i in required],
            "must_preserve": [item(i) for i in blockers if i.status == IssueStatus.RESOLVED]
            + [dict(item(i), id=key) for key, i in _issue_index(state, children).items()
               if key.startswith("task/") and i.status == IssueStatus.RESOLVED]}


@dataclass(frozen=True)
class RepairItem:
    id: str
    action: Literal["as_suggested", "alternative", "blocked"]
    reason: str
    files: tuple[str, ...]
    verification: str


@dataclass(frozen=True)
class RepairReceipt:
    baseline: RepairBaseline
    repairs: tuple[RepairItem, ...]


_JSON_FENCE_RE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.IGNORECASE | re.DOTALL)


def _extract_unique_repair_json(text: str) -> dict[str, Any]:
    """Extract a single unambiguous JSON object from raw text, a fenced block, or prose-wrapped output."""
    stripped = text.strip()
    if not stripped:
        raise ValueError("empty repair output")
    try:
        parsed = json.loads(stripped, object_pairs_hook=_review_object)
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed

    fenced_objects: list[dict[str, Any]] = []
    for match in _JSON_FENCE_RE.finditer(stripped):
        try:
            candidate = json.loads(match.group(1).strip(), object_pairs_hook=_review_object)
        except (ValueError, RecursionError):
            continue
        if isinstance(candidate, dict):
            fenced_objects.append(candidate)
    if len(fenced_objects) == 1:
        return fenced_objects[0]
    if len(fenced_objects) > 1:
        raise ValueError("multiple JSON fences in repair output")

    decoder = json.JSONDecoder(object_pairs_hook=_review_object)
    found: list[dict[str, Any]] = []
    idx = 0
    length = len(stripped)
    while idx < length:
        brace = stripped.find("{", idx)
        if brace < 0:
            break
        try:
            candidate, end = decoder.raw_decode(stripped, brace)
        except (ValueError, RecursionError):
            idx = brace + 1
            continue
        if isinstance(candidate, dict):
            found.append(candidate)
            if len(found) > 1:
                raise ValueError("multiple JSON objects in repair output")
        idx = end
    if len(found) == 1:
        return found[0]
    raise ValueError("no valid JSON object in repair output")


def validate_repair_receipt(raw: str | dict[str, Any], scope: RepairScope) -> RepairReceipt:
    """Bind worker JSON to the dispatch input. Even a valid receipt requires delta check and review."""
    if isinstance(raw, str):
        try:
            raw.encode("utf-8")
            raw = _extract_unique_repair_json(raw)
        except (ValueError, RecursionError) as exc:
            raise SchemaValidationError("Invalid repair JSON") from exc
    try:
        json.dumps(raw, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise SchemaValidationError("Invalid repair JSON encoding") from exc
    if (not isinstance(raw, dict) or set(raw) != {"candidate_id", "repairs"}
            or raw["candidate_id"] != scope.baseline.candidate.candidate_id):
        raise SchemaValidationError("Missing or stale repair receipt")
    repairs = []
    for row in _objects(raw["repairs"], "repairs"):
        if set(row) != {"id", "action", "reason", "files", "verification"}:
            raise SchemaValidationError("Invalid repair fields")
        repairs.append(RepairItem(row["id"], row["action"], row["reason"],
                                  tuple(_array(row["files"], "files")), row["verification"]))
    receipt = RepairReceipt(scope.baseline, tuple(repairs))
    _check_declarations(receipt, scope)
    return receipt


def _check_declarations(receipt: RepairReceipt, scope: RepairScope) -> None:
    remaining = set(scope.issue_ids)
    for item in receipt.repairs:
        key = _text(item.id, "id")
        _text(item.reason, "reason")
        _text(item.verification, "verification")
        files = {_path(p, "files") for p in item.files}
        if (key not in remaining or item.action not in ("as_suggested", "alternative", "blocked")
                or len(files) != len(item.files) or (not files and item.action != "blocked")
                or not files <= {p.path for p in scope.paths if p.issue_id == key}):
            raise SchemaValidationError(f"Invalid repair declaration: {key}")
        remaining.remove(key)
    if remaining:
        raise SchemaValidationError(f"Missing repairs: {sorted(remaining)}")


@dataclass(frozen=True)
class ChangeBlock:
    id: str
    content: str  # complete hunk or metadata record
    suspicion: str = ""  # nonempty requires change_checks

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FileDelta:
    path: str
    operation: RepairOperation
    blocks: tuple[ChangeBlock, ...]
    source: str | None = None
    binary: bool = False
    mode_changed: bool = False
    original: str = ""
    revised: str = ""

    @property
    def paths(self) -> tuple[str, ...]:
        return (self.source, self.path) if self.source is not None else (self.path,)


@dataclass(frozen=True)
class DeltaManifest:
    """Trusted Git collector compares baseline.candidate.candidate_sha to candidate, never base_sha."""
    baseline: RepairBaseline
    candidate: Candidate
    files: tuple[FileDelta, ...]
    complete: bool  # includes physical safety, full diff and binary interpretability

    @property
    def suspicious_ids(self) -> tuple[str, ...]:
        return tuple(b.id for f in self.files for b in f.blocks if b.suspicion or f.mode_changed)


@dataclass(frozen=True)
class DeltaCheck:
    associations: tuple[tuple[str, str], ...]  # verified (issue_id, literal path)
    violations: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.violations


def check_repair_delta(scope: RepairScope, manifest: DeltaManifest, changes: RepairReceipt) -> DeltaCheck:
    """Check both directions. No Git, state transitions, billing or issue closure."""
    errors = []
    before, after = scope.baseline.candidate, manifest.candidate
    if (manifest.baseline != scope.baseline or changes.baseline != scope.baseline
            or (after.node, after.cycle) != (before.node, before.cycle)
            or after.candidate_id == before.candidate_id or after.candidate_sha == before.candidate_sha
            or after.tree_sha == before.tree_sha):
        errors.append("Stale candidate or baseline")
    if manifest.complete is not True or not manifest.files:
        errors.append("Incomplete or empty delta")
    try:
        _check_declarations(changes, scope)
    except SchemaValidationError as exc:
        return DeltaCheck((), (*errors, str(exc)))
    declared = {(r.id, path) for r in changes.repairs for path in r.files}
    errors.extend(f"Blocked: {r.id}" for r in changes.repairs if r.action == "blocked")
    allowed = {(p.issue_id, p.path, p.operation) for p in scope.paths}
    matched = set()
    seen = set()
    number = 0
    for f in manifest.files:
        if ((f.operation == "rename") != (f.source is not None) or not f.blocks
                or f.operation not in _OPERATIONS):
            errors.append(f"Invalid file record: {f.path}")
        for b in f.blocks:
            number += 1
            if b.id != f"H{number}" or not b.content:
                errors.append(f"Invalid block H{number}")
        owners = set(scope.issue_ids)
        for path in f.paths:
            if path in seen:
                errors.append(f"Duplicate path: {path}")
            seen.add(path)
            owners &= {i for i, p in declared if p == path and (i, p, f.operation) in allowed}
        if not owners:
            errors.append(f"Unauthorized or undeclared {f.operation}: {f.paths}")
        matched.update((i, p) for i in owners for p in f.paths)
    errors.extend(f"Unmatched declaration: {i} {p}" for i, p in sorted(declared - matched))
    return DeltaCheck(tuple(sorted(matched)), tuple(errors))


def _script_lines(source: str):
    """Hide non-structural braces without moving JavaScript source lines."""
    quote = ""
    for text in source.splitlines():
        code = []
        in_class = False
        i = 0
        while i < len(text):
            ch = text[i]
            i += 1
            if quote == "*/":
                if text.startswith("*/", i - 1):
                    i += 1
                    quote = ""
            elif quote:
                if ch == "\\":
                    i += 1
                elif quote == "/" and ch in "[]":
                    in_class = ch == "["
                elif ch == quote and not in_class:
                    quote = ""
            elif ch in ("'", '"', "`"):
                code.append(" ")
                quote = ch
            elif ch == "/" and text.startswith("/", i):
                break
            elif ch == "/" and text.startswith("*", i):
                code.append(" ")
                quote = "*/"
                i += 1
            elif ch == "/" and re.search(r"(?:^|[=(,:;!?&|{>\[]|\b(?:return|throw|yield|case|await))\s*$",
                                         "".join(code)):
                quote = "/"
                code.append(" ")
            else:
                code.append(ch)
        if quote in ("'", '"', "/"):
            quote = ""
        yield "".join(code)


def _function_map(source: str) -> dict[int, tuple[str, int]]:
    """Innermost Python definition per line, or lexical anchors for other sources."""
    result = {}
    try:
        module = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        anchor = None
        owner = ""
        depth = 0
        class_depth = None
        for line, clean in enumerate(_script_lines(source), 1):
            # Keep class names in method identities, including when different
            # components implement handlers with the same name.
            match = re.match(r"\s*(?:(?:export|default|async|public|static|abstract)\s+)*"
                             r"(def|function|class|func|fn|const|let)\s+(\w+)", clean)
            if match and match[1] == "class":
                owner, class_depth = match[2], depth + 1
                anchor = (owner, line)
            elif class_depth is not None and depth == class_depth:
                method = re.match(
                    r"\s*(?:(?:public|private|protected|static|async|override|abstract|get|set|readonly)\s+)*"
                    r"\*?([#$\w]+)\s*(?:<[^>]+>)?\s*(?:\(|=\s*(?:async\s+)?\()", clean)
                # Unknown class members get a separate anchor rather than
                # silently inheriting responsibility from the previous method.
                if method:
                    anchor = (owner + "." + method[1], line)
                elif clean.strip() and not clean.lstrip().startswith(("}", "@")):
                    anchor = (owner + ".<member>", line)
            elif match and class_depth is None:
                anchor = (match[2], line)
            if anchor:
                result[line] = anchor
            depth += clean.count("{") - clean.count("}")
            if class_depth is not None and depth < class_depth and "}" in clean:
                class_depth = anchor = None
                owner = ""
        return result
    pending = [(module, "")]
    while pending:
        node, parent = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            parent = f"{parent}.{node.name}" if parent else node.name
            first = min((d.lineno for d in node.decorator_list), default=node.lineno)
            for line in range(first, node.end_lineno + 1):
                result[line] = (parent, node.lineno)
        pending.extend((child, parent) for child in ast.iter_child_nodes(node))
    return result


def _outside_location(block: ChangeBlock, locations: list[Finding], old: dict, new: dict) -> bool:
    header = re.search(r"(?m)^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@.*$", block.content)
    if not header:
        return True
    left, right = int(header[1]), int(header[2])
    targets = {old[f.line] for f in locations if f.line in old}
    symbols = {f.symbol for f in locations if f.symbol and f.line not in old}
    for row in block.content[header.end():].splitlines()[1:]:
        if row.startswith(("-", "+")) and row[1:].strip():
            definition = old.get(left) if row.startswith("-") else new.get(right)
            if definition:
                if (not any(definition[0] == s or definition[0].endswith("." + s) for s in symbols)
                        and definition not in targets
                        and not (row.startswith("+") and any(name == definition[0] for name, _ in targets))):
                    return True
            elif not any(f.line in (left, right) for f in locations):
                return True
        left += row.startswith((" ", "-"))
        right += row.startswith((" ", "+"))
    return False


def repair_artifacts(state: NodeState, delta: DeltaManifest, receipt: RepairReceipt,
                     gates: GateSuite | None, gate_refs: tuple[EvidenceRef, ...], *,
                     candidate_files: Mapping[str, str] | None = None, delivery: tuple[str, ...] = (),
                     ) -> tuple[CandidateEvidence, dict[str, str]]:
    """Keep raw hunks intact. Suspicion requests explanation, never an automatic verdict."""
    artifacts = {}
    refs = []
    suspicious = set(delta.suspicious_ids)

    def add(key: str, kind: Literal["file", "change"], content: str) -> None:
        digest = hashlib.sha256(content.encode()).hexdigest()
        refs.append(EvidenceRef(key, kind, f"{delta.candidate.tree_sha}/{kind}/{digest}"))
        artifacts[key] = content

    records = []
    for file in delta.files:
        owners = [r.id for r in receipt.repairs if file.path in r.files]
        locations = [i.finding for i in state.issues if i.id in owners and i.finding.file in file.paths]
        records.append(dict(path=file.path, source=file.source, operation=file.operation, owners=owners,
                            mode_changed=file.mode_changed, blocks=[b.id for b in file.blocks]))
        old, new = _function_map(file.original), _function_map(file.revised)
        for block in file.blocks:
            add(block.id, "change", block.content)
            removed = [line[1:] for line in block.content.splitlines() if line.startswith("-")
                       and not line.startswith("--- ")]
            if (file.operation == "delete"
                    or any(re.search(r"\b(?:assert\w*|expect|verify|check|test_\w*)\b", line, re.I)
                           for line in removed)
                    or (removed and re.search(r"(^|[/_.-])tests?([/_.-]|$)", file.path, re.I))):
                suspicious.add(block.id)
            if locations and _outside_location(block, locations, old, new):
                suspicious.add(block.id)
    sources = dict(candidate_files or {})
    for file in delta.files:
        if file.revised:
            sources[file.path] = file.revised
    for index, (path, source) in enumerate(sorted(sources.items()), 1):
        add(f"F{index}", "file", json.dumps(dict(path=path, first_line=1, code=source,
                                                tree=delta.candidate.tree_sha), ensure_ascii=False))
    details = dict(receipt=asdict(receipt), files=records, delivery=delivery)
    return CandidateEvidence(delta.candidate, (*refs, *gate_refs), gates, {}, True,
                             tuple(r.id for r in refs if r.id in suspicious), delta.complete, details), artifacts


@dataclass(frozen=True)
class ValidationRound:
    """Same contract for sealed task, milestone, handoff and conflict-resolution commits."""
    candidate: Candidate
    gate_suite_id: str
    commands: tuple[str, ...]

    def __post_init__(self) -> None:
        _text(self.gate_suite_id, "gate_suite_id")
        for command in self.commands:
            _text(command, "command")

    @property
    def commands_digest(self) -> str:
        return hashlib.sha256(json.dumps(self.commands, ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CommandReceipt:
    validation: ValidationRound
    ordinal: int  # one-based, also the G number
    total: int
    command: str
    log_key: str
    exit_code: int
    environment_error: bool = False


def validate_gate_suite(validation: ValidationRound, receipts: tuple[CommandReceipt, ...],
                        *, observed: Candidate, clean: bool) -> GateSuite | None:
    """Compare post-run observation with the sealed candidate. None means no mechanical verification."""
    commands = validation.commands
    if observed != validation.candidate or clean is not True or len(receipts) != len(commands):
        raise SchemaValidationError("Changed checkout or incomplete gate suite")
    if not commands:
        return None
    logs = set()
    for n, (cmd, r) in enumerate(zip(commands, receipts), 1):
        _text(r.log_key, "log_key")
        if (r.validation != validation or type(r.ordinal) is not int or r.ordinal != n
                or type(r.total) is not int or r.total != len(commands) or r.command != cmd
                or r.log_key in logs
                or type(r.exit_code) is not int or r.exit_code != 0 or r.environment_error is not False):
            raise SchemaValidationError(f"Invalid or failed gate receipt G{n}")
        logs.add(r.log_key)
    return GateSuite(validation.gate_suite_id, observed, True,
                     tuple(f"G{n}" for n in range(1, len(commands) + 1)))


@dataclass(frozen=True)
class ProgressFacts:
    """Fresh observations at both merge boundaries. Gate evidence comes from validate_gate_suite."""
    candidate: Candidate
    commands: tuple[str, ...]
    gates: GateSuite | None
    open_decisions: tuple[str, ...]
    open_deferrals: tuple[str, ...]
    # Set only after validating the receipt AND delta for this sealed output.
    verified_repair: Candidate | None = None


def require_progress(state: NodeState, path: MergePath, facts: ProgressFacts) -> None:
    task = state.node.node_kind == "task"
    if (not isinstance(path, MergePath) or (path == MergePath.TASK) != task
            or facts.candidate != state.candidate or state.pending or facts.open_decisions):
        raise SchemaValidationError("Wrong candidate, merge path or pending work")
    last = next((r for r in reversed(state.current_rounds) if r.billing_status == "charged"), None)
    if last:
        if last.output_candidate is None:
            raise SchemaValidationError("Repair still in progress")
        merged = last.output_candidate != state.candidate and passed_repair(state, last.output_candidate)
        if last.issue_ids and (not last.receipt_key or facts.verified_repair != last.output_candidate and not merged):
            raise SchemaValidationError("Unverified repair output")
    if path == MergePath.INTERNAL:
        if last and last.output_candidate != state.candidate:
            raise SchemaValidationError("Stale internal repair")
        return  # integrated commit still needs milestone gates and review
    reviews = state.current_reviews
    confirmed = reviews[-1].review.resolved_deferral_ids if reviews and not task else ()
    if state.unresolved or set(facts.open_deferrals) != set(confirmed):
        raise SchemaValidationError("Outstanding issues or deferrals")
    gates = facts.gates
    if (state.gate_suite != gates or bool(facts.commands) != bool(gates)
            or gates and (not gates.passed or len(gates.receipt_ids) != len(facts.commands))):
        raise SchemaValidationError("Missing or changed gate evidence")
    if state.review_required or state.reviews:
        accepted = reviews[-1] if reviews else None
        kinds = (("task", "task_review", "scene_core", "scene_core_review", "task_scope_review")
                 if task else ("milestone", "milestone_review"))
        if accepted and accepted.review.request.review_kind == "task_scope_review":
            previous = reviews[-2] if len(reviews) >= 2 else None
            if (not task or not previous or previous.effective_verdict != VerdictKind.PLAN_AMENDMENT
                    or previous.review.request.candidate != state.candidate or previous.gate_suite != gates
                    or not accepted.review.deferred_items):
                raise SchemaValidationError("Unverified scope deferral")
        if (not accepted or accepted.effective_verdict != VerdictKind.PASS
                or accepted.review.request.candidate != state.candidate or accepted.gate_suite != gates
                or accepted.review.request.review_kind not in kinds
                or accepted.review.request.no_commands != (not facts.commands)):
            raise SchemaValidationError("Missing independent review for this candidate")


def prepare_merge(state: NodeState, facts: ProgressFacts, intent: MergeIntent) -> NodeState:
    require_progress(state, intent.path, facts)
    if state.merge_intent or intent.candidate != state.candidate:
        raise SchemaValidationError("Stale or duplicate merge intent")
    return replace(state, merge_intent=intent, revision=state.revision + 1)


def require_completion(state: NodeState, facts: ProgressFacts, *, intent: MergeIntent,
                       result_sha: str, target_sha: str, target_tree: str, handoff_sha: str | None = None) -> None:
    """A verified hand-back can follow an internal integration. Delivery still requires the exact result."""
    require_progress(state, intent.path, facts)
    handed_back = intent.path == MergePath.INTERNAL and bool(handoff_sha) and target_sha == handoff_sha
    if (state.merge_intent != intent or state.candidate != intent.candidate or not result_sha
            or (result_sha != target_sha and not handed_back) or target_tree != intent.expected_tree):
        raise SchemaValidationError("Merge result does not match intent")


# Define the exports before review_repair re-exports them, regardless of import order.
from .review_repair import (  # noqa: E402
    _array, _issue_index, _objects, _path, _review_object, _text, Candidate, CandidateEvidence,
    CriterionRef, EvidenceRef, Finding, GateSuite, Issue, IssueStatus, MergeIntent, MergePath, NodeKey, NodeState,
    passed_repair,
)
from .repair_recovery import registered_dispatch  # noqa: E402

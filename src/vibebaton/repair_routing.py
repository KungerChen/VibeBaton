"""Repair targets, seats, regression proof and route previews (moved from review_repair)."""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal, Mapping

from .allocation import _BUDGET_PREFERENCES, _EFFORT_ORDER
from .config import _LEGACY_CLAUDE_MODEL_IDS
from .model_catalog import CLAUDE_MODEL_ALIASES, find_catalog_model, ModelCatalogEntry
from .model_speed import split_speed, with_speed
from .panel_ranking import model_rank
from .schemas import SchemaValidationError, TaskTier


# Repair routing. The caller resolves roles and effective pins, supplies the
# workspace catalog and validates executable templates. No discovery or I/O.
def canonical_repair_model(provider: str, model: str) -> str:
    if provider == "claude_sub":
        return CLAUDE_MODEL_ALIASES.get(model, _LEGACY_CLAUDE_MODEL_IDS.get(model, model))
    return model


@dataclass(frozen=True)
class RepairTarget:
    role: str
    provider: str
    model: str
    effort: str = ""
    speed: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "model", canonical_repair_model(self.provider, self.model))
        if not all((self.role, self.provider, self.model)) or "@" in self.model or self.effort not in _EFFORT_ORDER:
            raise SchemaValidationError("Invalid repair target")
        if self.speed and (not self.effort or not re.fullmatch(r"[a-zA-Z0-9_-]+", self.speed)):
            raise SchemaValidationError("Speed requires an effort")

    @classmethod
    def from_spec(cls, role: str, provider: str, spec: str) -> RepairTarget:
        if not isinstance(spec, str) or not re.fullmatch(
                r"[A-Za-z0-9._:/+][A-Za-z0-9._:/+-]*(?:@[a-z]+(?:[+][A-Za-z0-9_-]+)?)?", spec):
            raise SchemaValidationError("Invalid repair target")
        base, speed = split_speed(spec)
        model, _, effort = base.partition("@")
        return cls(role, provider, model, effort, speed)

    @property
    def spec(self) -> str:
        return with_speed(self.model + ("@" + self.effort if self.effort else ""), self.speed)

    @property
    def level(self) -> tuple[str, str]:
        return self.model, self.effort


SeatSource = Literal["scene", "lineup", "default", "pinned", "node", "retry"]
AllocationSource = Literal["primary", "fallback", "plan"]
SeatPurpose = Literal["execute", "core", "expert", "review"]


@dataclass(frozen=True)
class RepairSeat:
    target: RepairTarget
    source: SeatSource
    purpose: SeatPurpose = "execute"
    fallback: bool = False
    allocated: bool = False
    allocation_source: AllocationSource = "primary"
    shadowed_pin: bool = False


@dataclass(frozen=True)
class RepairAuthorization:
    workspace: str
    seats: tuple[RepairSeat, ...]  # confirmed order, including fallback seats
    allow_repair_effort_step_up: bool = False
    escalate_role: str = "critical_executor"
    lineup_digest: str = ""
    scenes_digest: str = ""
    exclusions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.workspace or type(self.allow_repair_effort_step_up) is not bool:
            raise SchemaValidationError("Invalid repair authorization")


@dataclass(frozen=True)
class RepairCapability:
    """Provider-specific facts from one Studio directory and one resolved board."""
    tier: str = ""
    rank: int | None = None
    known: bool = False
    efforts: tuple[str, ...] = ()
    speeds: tuple[str, ...] = ()

    def supports(self, target: RepairTarget) -> bool:
        return (self.known and (not target.effort or target.effort in self.efforts)
                and (not target.speed or target.speed in self.speeds))


@dataclass(frozen=True)
class RegressionProof:
    """Engine-verified receipts or causal finding, bound to the accepted review."""
    review_id: str
    previous_pass: str = ""
    current_failure: str = ""
    changed_path: str = ""
    violation: str = ""

    def causal_issue(self, state: NodeState) -> str:
        """Resolve an accepted change explanation to one unresolved issue."""
        review = state.reviews[-1].review
        changes = {ref.id for ref in review.request.evidence if ref.kind == "change"}
        if self.changed_path not in state.rounds[-1].changed_paths or not changes:
            return ""
        # Bind the reviewer’s explanation to the finding, not just its file.
        # The change and the observed consequence must both be described.
        references = {ref.id for ref in review.request.evidence}
        token = r"[A-Za-z0-9_-]+"
        cited = changes.intersection(re.findall(token, self.violation))

        def detail(text: str) -> str:
            text = re.sub(token, lambda m: " " if m[0] in references else m[0], text)
            return " ".join(text.casefold().split()).strip(" .:,-，。：")

        explanation = detail(self.violation)
        if not re.search(r"[^\W\d_]{2,}", explanation):
            return ""
        matches = []
        for issue in state.unresolved:
            if issue.finding.file != self.changed_path:
                continue
            checked = any(check.id == issue.id and check.evidence == self.violation
                          and changes.intersection(check.refs) for check in review.issue_checks)
            statement = explanation
            if not checked:
                if not (cited and issue.finding in review.blocking_issues and review.escalate_reason == self.violation):
                    continue
                # An abbreviated reason may refer to a longer finding only if
                # that finding itself cites this exact change and explanation.
                message = issue.finding.message
                behavior = detail(message)
                if self.violation in message and explanation != behavior:
                    statement = behavior
                elif behavior not in statement:
                    # Allow active/passive phrasing, but preserve the concrete
                    # affected entity (including single-letter identifiers).
                    words = set(re.findall(r"\w+", behavior)) - {"is", "was", "are", "the", "be", "to"}
                    actual = set(re.findall(r"\w+", statement))
                    if len(words) < 2 or not all(w in actual or (len(w) >= 7 and any(
                            t.startswith(w[:6]) for t in actual)) for w in words):
                        continue
            relation = re.search(r"\b(?:caus(?:es|ed|ing)|leads? to|led to|so|allowing|because|"
                                 r"resulting in|therefore|and now|now)\b|导致|造成|从而|因此|使得|以致|->|→", statement)
            if not relation:
                continue
            cause, effect = statement[:relation.start()], statement[relation.end():]
            if relation[0] == "because":
                cause, effect = effect, cause
            # Require an action on the cited change, not merely a symptom
            # containing a causal connector ("is now broken").
            action = re.search(
                r"\b(?:(?:add|switch|reorder|invert|bypass|alter|clear|revert|start)(?:s|es|ed|ing)?|"
                r"(?:remov|delet|chang|replac|renam|mov|introduc|disabl|enabl|overrid)(?:e|es|ed|ing)|"
                r"(?:re)?set(?:s|ting)?|(?:drop|skip|stop)(?:s|ped|ping)?|omit(?:s|ted|ting)?|"
                r"modif(?:y|ies|ied|ying)|rewrit(?:e|es|ing|ten)|rewrote|overrode)\b"
                r"|新增|添加|移除|删除|删去|改为|更改|改动|修改|替换|引入|跳过|绕过|禁用|开启|调整|取消|移到|覆盖",
                cause)
            if (action and re.search(r"[^\W\d_]{2,}", cause[:action.start()] + cause[action.end():])
                    and re.search(r"[^\W\d_]{2,}", effect)):
                matches.append(issue.id)
        return matches[0] if len(matches) == 1 else ""

    def verified(self, state: NodeState, receipts: tuple[Mapping[str, Any], ...] = ()) -> bool:
        if not state.rounds or not state.reviews:
            return False
        review = state.reviews[-1].review
        item = state.rounds[-1]
        if (review.request.review_id != self.review_id or review.request.candidate != state.candidate
                or item.billing_status != "charged" or item.output_candidate != state.candidate
                or item.input_candidate.cycle != state.cycle
                or item.input_candidate.candidate_sha == state.candidate.candidate_sha):
            return False
        if self.changed_path or self.violation:
            return bool(self.causal_issue(state))
        if not self.previous_pass.strip() or not self.current_failure.strip():
            return False

        def command(candidate: Candidate, key: str, passed: bool) -> str:
            matches = [r for r in receipts if r.get("candidate") == asdict(candidate)
                       and r.get("scope") == state.node.node_kind and r.get("target_id") == state.node.target_id
                       and r.get("receipt_id") == key and r.get("gate_suite_id")]
            if len(matches) != 1:
                return ""
            result = matches[0]
            if not passed:
                suite = state.reviews[-1].gate_suite
                if (not suite or suite.passed or suite.gate_suite_id != result["gate_suite_id"]
                        or key not in suite.receipt_ids):
                    return ""
            code = result.get("exit_code")
            if (type(code) is not int or (code == 0) != passed or result.get("passed") is not passed
                    or result.get("environment_error")):
                return ""
            return result.get("command", "")

        previous = command(item.input_candidate, self.previous_pass, True)
        return bool(isinstance(previous, str) and previous.strip()
                    and previous == command(state.candidate, self.current_failure, False))


@dataclass(frozen=True)
class RepairOption:
    target: RepairTarget
    role_takeover: bool = False
    capability_upgrade: bool = False
    availability_fallback: bool = False


@dataclass(frozen=True)
class RepairSlot:
    start: RepairTarget
    upgrades: tuple[RepairOption, ...]
    takeovers: tuple[RepairOption, ...]
    fallbacks: tuple[RepairTarget, ...]
    highest_effort: str
    restriction: str = ""
    unavailable_reason: str = ""
    verified_capability: bool = False


@dataclass(frozen=True)
class RepairSnapshot:
    authorization: RepairAuthorization
    slots: tuple[RepairSlot, ...]
    version: int = 1
    generated_at: str = field(default="", compare=False)


def decode_repair_snapshot(raw: Mapping[str, Any]) -> RepairSnapshot:
    """Restore a server-generated preview from the run ledger."""
    def option(value: dict[str, Any]) -> RepairOption:
        return RepairOption(**{**value, "target": RepairTarget(**value["target"])})

    auth = raw["authorization"]
    seats = tuple(RepairSeat(**{**s, "target": RepairTarget(**s["target"])}) for s in auth["seats"])
    slots = tuple(RepairSlot(
        RepairTarget(**s["start"]), tuple(map(option, s["upgrades"])), tuple(map(option, s["takeovers"])),
        tuple(RepairTarget(**t) for t in s["fallbacks"]), s["highest_effort"], s["restriction"], s.get("unavailable_reason", ""),
        s.get("verified_capability", False),
    ) for s in raw["slots"])
    return RepairSnapshot(RepairAuthorization(**{**auth, "seats": seats, "exclusions": tuple(auth.get("exclusions", ()))}), slots, raw["version"])


def repair_snapshot_changed(previous: RepairSnapshot, current: RepairSnapshot) -> bool:
    """Compare independently rebuilt, typed previews; timestamps carry no authority."""
    return previous != current


@dataclass(frozen=True)
class RepairRouting:
    authorization: RepairAuthorization
    catalog: tuple[ModelCatalogEntry, ...]
    # Only template-validated, writable CLI targets appear here. Missing = unavailable.
    availability: Mapping[RepairTarget, Literal["ready", "cooldown", "busy", "unavailable"]]
    writer: RepairTarget | None = None  # actual last writer, never reviewer or planned target
    tried: tuple[RepairTarget, ...] = ()  # actual attempts in this cycle
    domain: str = ""  # empty for mixed/unknown domains
    ranking: Mapping[str, Any] | None = None
    budget_profile: Literal["eco", "balanced", "max_quality"] = "balanced"
    tier: TaskTier = TaskTier.ROUTINE
    control: Literal["stop", "pause", "permission", "limit", "unknown_write"] | None = None
    regression: RegressionProof | None = None
    confirmed: RepairSnapshot | None = None
    unverifiable: frozenset[RepairTarget] = frozenset()
    unavailable_reasons: Mapping[RepairTarget, str] = field(default_factory=dict)
    receipts: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class RepairDecision:
    action: Literal["dispatch", "wait", "stop"]
    reason: str
    option: RepairOption | None = None
    planned: RepairTarget | None = None
    wait_target: RepairTarget | None = None


def repair_capability(target: RepairTarget, routing: RepairRouting) -> RepairCapability:
    from .scene_mode import SCENE_BOARDS

    provider = target.provider
    entry = find_catalog_model(provider, target.model, routing.catalog)
    if not entry:
        return RepairCapability()
    board = SCENE_BOARDS.get(routing.domain)
    rank = model_rank(routing.ranking, board, entry) if board else None
    source = entry.get("effort_sources", {}).get(provider)
    efforts = entry.get("provider_efforts", {}).get(provider, []) if source in ("cli_models", "cli_declared") else []
    # Seats hold only models that were configured or confirmed at launch, so the provider need not list them itself.
    return RepairCapability(entry["cost_tier"], rank, True,
                            tuple(efforts), tuple(entry.get("provider_speeds", {}).get(provider, [])))


_SOURCE_ORDER = ("retry", "node", "scene", "lineup", "pinned", "default")
_COST_ORDER = ("eco", "standard", "flagship")


def _execution_seats(auth: RepairAuthorization) -> tuple[RepairSeat, ...]:
    return tuple(dict.fromkeys(sorted(
        (s for s in auth.seats if s.purpose != "review" and s.target.provider != "host_native"
         and s.target.role not in ("milestone_reviewer", "micro_orchestrator",
                                   "tactical_planner", "brainstorm_and_final_gate")
         and not s.target.provider.endswith("_http")),
        key=lambda s: _SOURCE_ORDER.index(s.source),
    )))


def _locked(seat: RepairSeat, seats: tuple[RepairSeat, ...], milestone: bool) -> bool:
    if seat.source == "retry":
        return milestone or any(s.source in ("node", "pinned") or s.shadowed_pin for s in seats)
    return seat.source in ("node", "pinned") or seat.shadowed_pin


def _primary_seat(auth: RepairAuthorization, milestone: bool) -> RepairSeat | None:
    seats = _execution_seats(auth)
    for seat in seats:
        if seat.fallback:
            continue
        if seat.source in ("node", "retry", "pinned"):
            return seat
        if milestone and seat.target.role == auth.escalate_role:
            return seat
        if not milestone and seat.purpose == "execute":
            return seat
    return None


def _repair_slot(seat: RepairSeat, seats: tuple[RepairSeat, ...], routing: RepairRouting,
                 milestone: bool) -> RepairSlot:
    start = seat.target
    auth = routing.authorization
    if _locked(seat, seats, milestone):
        return RepairSlot(start, (), (), (), start.effort, "locked")
    fixed = seat.source in ("scene", "lineup") or (
        seat.source == "retry" and any(s.source in ("scene", "lineup") and s.target.role == start.role
                                       for s in seats))
    expert = milestone or start.role == auth.escalate_role
    base = repair_capability(start, routing)
    upgrades: list[RepairOption] = []
    highest = start.effort
    restriction = ""
    if fixed and not auth.allow_repair_effort_step_up:
        restriction = "fixed_effort"
    elif not start.effort or start in routing.unverifiable:
        restriction = "unknown_effort"
    else:
        for effort in _EFFORT_ORDER[_EFFORT_ORDER.index(start.effort) + 1:]:
            target = replace(start, effort=effort)
            if target in routing.availability and target not in routing.unverifiable and base.supports(target):
                upgrades.append(RepairOption(target, capability_upgrade=True))
                highest = effort

    preferences, _ = _BUDGET_PREFERENCES[routing.budget_profile, routing.tier]
    ranked: list[tuple[tuple[int, float, int, int, str], RepairOption]] = []
    fallbacks: list[RepairTarget] = []
    for index, other in enumerate(seats):
        target = other.target
        if target == start or target not in routing.availability or other.source in ("node", "retry", "pinned"):
            continue
        same = target.model == start.model
        takeover = not expert and target.role == auth.escalate_role
        cap = repair_capability(target, routing)
        higher = same and target.effort != start.effort
        if (higher and seat.source == "scene" and other.source in ("lineup", "default")
                and target.role == start.role and cap.supports(target) and target not in routing.unverifiable):
            # A confirmed lineup can replace a revoked scene at its own configured effort.
            fallbacks.append(target)
            continue
        if higher and (not takeover or not start.effort or not cap.supports(target)
                       or target in routing.unverifiable or _EFFORT_ORDER.index(target.effort)
                       <= _EFFORT_ORDER.index(start.effort) or (start.speed and target.speed != start.speed)):
            continue
        if (not same or target.provider != start.provider) and (
                target in routing.unverifiable or not cap.supports(target)):
            continue
        if target.role == start.role and (other.fallback or (
                seat.source == "scene" and other.source in ("lineup", "default"))):
            fallbacks.append(target)
        if not takeover and other.purpose != "core" and not (expert and other.fallback and target.role == start.role):
            continue
        if expert and (fixed or target.role != start.role):
            continue
        if base.tier and cap.tier and _COST_ORDER.index(cap.tier) < _COST_ORDER.index(base.tier):
            continue
        stronger = higher
        if not same and base.rank is not None and cap.rank is not None:
            if cap.rank > base.rank:
                continue
            stronger = cap.rank < base.rank
        if not stronger and (not takeover or (other.purpose == "core" and not same)):
            continue
        option = RepairOption(target, takeover, stronger)
        priority = 0 if other.purpose == "core" else 2 if other.fallback else 1
        key = (priority, cap.rank if cap.rank is not None else math.inf,
               preferences.index(cap.tier) if cap.tier else len(preferences), index, target.spec)
        ranked.append((key, option))
    ordered = tuple(dict.fromkeys(option for _, option in sorted(ranked, key=lambda pair: pair[0])))
    takeovers = tuple(o for o in ordered if o.role_takeover)
    upgrades.extend(o for o in ordered if o.target.model != start.model or o.capability_upgrade)
    return RepairSlot(start, tuple(upgrades), takeovers,
                      tuple(dict.fromkeys(fallbacks)), highest, restriction)


def preview_repair(routing: RepairRouting, *, milestone: bool = False) -> RepairSnapshot:
    """Freeze each reachable starting level, including levels reached after a step."""
    auth = routing.authorization
    seats = _execution_seats(auth)
    slots: dict[RepairTarget, RepairSlot] = {}
    explicit = {s.target for s in seats}
    for seat in seats:
        if seat.target in slots:
            continue
        slot = _repair_slot(seat, seats, routing, milestone)
        slots[seat.target] = replace(
            slot, unavailable_reason=routing.unavailable_reasons.get(seat.target, ""),
            verified_capability=(seat.target not in routing.unverifiable
                                 and repair_capability(seat.target, routing).supports(seat.target)),
        )
        for option in slot.upgrades:
            if (option.target not in explicit and option.target not in slots
                    and option.target.role == seat.target.role and option.target.model == seat.target.model):
                raised = replace(seat, target=option.target)
                slots[raised.target] = _repair_slot(raised, seats, routing, milestone)
    return RepairSnapshot(auth, tuple(slots.values()))


def repair_start(state: NodeState, routing: RepairRouting, *, self_heal: bool = False) -> RepairTarget | None:
    """Identify the effective writer or overriding lock for both selection and evidence."""
    milestone = state.node.node_kind == "milestone"
    primary = _primary_seat(routing.authorization, milestone)
    if primary and (not routing.writer or _locked(primary, _execution_seats(routing.authorization), milestone)
                    or (primary.source == "retry" and not self_heal and not state.repairs_used)):
        return primary.target
    return routing.writer


# Define the exports before review_repair re-exports them, regardless of import order.
from .review_repair import Candidate, NodeState  # noqa: E402

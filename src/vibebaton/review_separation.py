"""审核职责分离。调用方提供发车检查和按事件顺序重建的账本。"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypedDict

from . import model_catalog

POLICY_VALUES = ("relaxed", "default", "strict")
EVENT_PREFIX = "review_separation_"
ERROR_UNSATISFIABLE = "review_separation_unsatisfiable"
HTTP_CONFLICT_CODE = "REVIEW_SEPARATION_CONFLICT"

Scope = Literal["task", "milestone"]
Source = Literal["execute", "fallback", "escalate", "expert", "repair", "round0_repair", "conflict_resolver"]
WriterPurpose = Literal["takeover", "repair", "repair_seat"]
ReviewPurpose = Literal["review", "milestone_reviewer"]
Models = Sequence[model_catalog.ModelCatalogEntry]


@dataclass(frozen=True)
class ActivationSnapshot:
    active: bool
    review_models: frozenset[str]
    exec_models: frozenset[str]
    excluded: dict[str, str]


class SnapshotDict(TypedDict):
    active: bool
    review_models: list[str]
    exec_models: list[str]
    excluded: dict[str, str]


def snapshot_to_dict(snapshot: ActivationSnapshot) -> SnapshotDict:
    return SnapshotDict(active=snapshot.active, review_models=sorted(snapshot.review_models),
                        exec_models=sorted(snapshot.exec_models), excluded=dict(snapshot.excluded))


def snapshot_from_dict(data: SnapshotDict | None) -> ActivationSnapshot:
    if data is None:
        return ActivationSnapshot(False, frozenset(), frozenset(), {})
    return ActivationSnapshot(data["active"], frozenset(data["review_models"]),
                              frozenset(data["exec_models"]), dict(data["excluded"]))


def identity_key(provider: str, model: str, *, models: Models) -> str:
    return model_catalog.canonical_model_key(provider, model, models=models)


def is_human_gate_role(role: str) -> bool:
    return role in ("brainstorm_and_final_gate", "human_gate_node")


# 与 dispatch_policy 的默认套餐名单一致。自定义渠道由发车方传入 billing_kind。
_SUBSCRIPTIONS = {"claude_sub", "codex_sub", "agy_sub", "gemini_sub",
                  "opencode_cli", "dsh_opencode"}


def compute_activation(
    lineup: Mapping[str, Sequence[tuple[str, str]]], *, models: Models,
    providers_cfg: Mapping[str, Mapping[str, object]], subscription_only: bool,
) -> ActivationSnapshot:
    """每个角色传入主备候选。渠道配置需合并发车检查的 ok 或 ready。"""
    review: set[str] = set()
    execute: set[str] = set()
    excluded: dict[str, str] = {}
    for role, candidates in lineup.items():
        if is_human_gate_role(role):
            continue
        if role in ("review", "reviewer", "micro_orchestrator", "milestone_reviewer"):
            pool = review
        elif role in ("exec", "execute", "executor", "critical_executor", "bulk_worker", "worker_node"):
            pool = execute
        else:
            continue
        for provider, model in candidates:
            cfg = providers_cfg.get(provider, {})
            spec = f"{provider}:{model}"
            key = identity_key(provider, model, models=models)
            billing = cfg.get("billing_kind", "subscription" if provider in _SUBSCRIPTIONS else "metered")
            if provider == "host_native":
                excluded[spec] = "host_native"
            elif cfg.get("ready", cfg.get("ok")) is not True:
                excluded[spec] = "provider_not_ready"
            elif (cfg.get("verified") is False or model_catalog.split_spec(model, provider)[0] != provider
                  or not model_catalog.find_catalog_model(provider, key, models)):
                excluded[spec] = "unverified_identity"
            elif subscription_only and billing != "subscription":
                excluded[spec] = "blocked_by_subscription_lock"
            else:
                pool.add(key)
    return ActivationSnapshot(len(review) >= 2 and bool(execute), frozenset(review), frozenset(execute), excluded)


@dataclass(frozen=True)
class WriterRecord:
    scope: Scope
    target_id: str
    model_key: str
    source: Source
    integrated: bool


@dataclass
class WriterLedger:
    """同次写入涉及任务和里程碑时分别记账。任务换候选时替换该任务的审核集合。"""

    records: list[WriterRecord] = field(default_factory=list)
    reviewers: dict[tuple[Scope, str], set[str]] = field(default_factory=dict)

    def writers(self, scope: Scope, target_id: str) -> set[str]:
        return {r.model_key for r in self.records if r.scope == scope and r.target_id == target_id}

    def last_integrated_writer(self, milestone_id: str) -> str | None:
        return next((r.model_key for r in reversed(self.records)
                     if r.scope == "milestone" and r.target_id == milestone_id and r.integrated), None)


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    reason_code: str | None = None
    reason_text_zh: str = ""
    reason_text_en: str = ""
    alternatives: list[str] = field(default_factory=list)
    preferred: list[str] = field(default_factory=list)


def evaluate_reviewer(
    policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger, *,
    scope: Scope, target_id: str, candidate_key: str, purpose: ReviewPurpose,
) -> Verdict:
    if not snapshot.active or policy == "relaxed" or is_human_gate_role(purpose):
        return Verdict(True)
    if policy == "default":
        if scope != "milestone" or purpose != "milestone_reviewer":
            return Verdict(True)
        last = ledger.last_integrated_writer(target_id)
        blocked = {last} if last else set()
    else:
        blocked = ledger.writers(scope, target_id)
    if candidate_key not in blocked:
        return Verdict(True)
    return Verdict(False, EVENT_PREFIX + "self_review", "请改由其他模型审核该写入。",
                   "Choose another model to review this change.", sorted(snapshot.review_models - blocked))


def evaluate_writer(
    policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger, *,
    scope: Scope, target_id: str, candidate_key: str, purpose: WriterPurpose,
) -> Verdict:
    seat = scope == "milestone" and purpose == "repair_seat"
    if not (snapshot.active and policy == "strict" and
            (seat or (scope == "task" and purpose in ("takeover", "repair")))):
        return Verdict(True)
    blocked = ledger.reviewers.get((scope, target_id), set())
    eligible = snapshot.exec_models - blocked
    preferred = sorted(eligible & ledger.writers(scope, target_id)) if seat else []
    if candidate_key not in blocked:
        return Verdict(True, preferred=preferred)
    return Verdict(False, EVENT_PREFIX + "prior_reviewer", "该模型已参与审核，请换用其他执行模型。",
                   "Choose a model that did not review this change.", sorted(eligible), preferred)


@dataclass(frozen=True)
class Assignment:
    """上游拟写入者由调用方加入临时账本，本节点可直接传入执行型号。"""

    node_id: str
    scope: Scope
    target_id: str
    candidate_key: str
    purpose: ReviewPurpose | WriterPurpose
    local_writer_key: str | None = None


@dataclass(frozen=True)
class Conflict:
    node_id: str
    kind: Literal["self_review", "cross_node", "unsatisfiable"]
    detail: str
    suggestions: list[str]


def find_unsatisfiable(
    policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger, assignments: Iterable[Assignment],
) -> list[Conflict]:
    conflicts = []
    for item in assignments:
        context = ledger
        if policy == "strict" and item.local_writer_key and item.purpose in ("review", "milestone_reviewer"):
            local = WriterRecord(item.scope, item.target_id, item.local_writer_key, "execute", False)
            context = WriterLedger([*ledger.records, local], ledger.reviewers)
        verdict = _evaluate(policy, snapshot, context, scope=item.scope, target_id=item.target_id,
                            candidate_key=item.candidate_key, purpose=item.purpose)
        if verdict.allowed:
            continue
        if item.candidate_key == item.local_writer_key:
            kind = "self_review"
        elif not verdict.alternatives:
            kind = "unsatisfiable"
        else:
            kind = "cross_node"
        conflicts.append(Conflict(item.node_id, kind, verdict.reason_text_zh, verdict.alternatives))
    return conflicts


def _evaluate(
    policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger, *,
    scope: Scope, target_id: str, candidate_key: str, purpose: ReviewPurpose | WriterPurpose,
) -> Verdict:
    if purpose in ("takeover", "repair", "repair_seat"):
        return evaluate_writer(policy, snapshot, ledger, scope=scope, target_id=target_id,
                               candidate_key=candidate_key, purpose=purpose)
    return evaluate_reviewer(policy, snapshot, ledger, scope=scope, target_id=target_id,
                             candidate_key=candidate_key, purpose=purpose)


def make_candidate_predicate(
    policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger, *,
    scope: Scope, target_id: str, purpose: ReviewPurpose | WriterPurpose,
    models: Models = model_catalog.BUNDLED_MODELS,
) -> Callable[[str, str], bool]:
    def allowed(provider: str, model: str) -> bool:
        return _evaluate(policy, snapshot, ledger, scope=scope, target_id=target_id,
                         candidate_key=identity_key(provider, model, models=models), purpose=purpose).allowed

    return allowed

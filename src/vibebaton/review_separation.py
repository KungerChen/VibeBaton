"""审核职责分离。调用方提供发车检查和按事件顺序重建的账本。"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from . import model_catalog
from .graph_schema import WorkflowGraph

if TYPE_CHECKING:
    from .config import BatonConfig, ProviderConfig
    from .db import StateStore
    from .schemas import PlanDAG
    from .scene_mode import SceneTable, SceneTargetOption
    from .workflow_recommend import ReadinessSnapshot

POLICY_VALUES = ("relaxed", "default", "strict")
EVENT_PREFIX = "review_separation_"
ERROR_UNSATISFIABLE = "review_separation_unsatisfiable"
HTTP_CONFLICT_CODE = "REVIEW_SEPARATION_CONFLICT"

Scope = Literal["task", "milestone"]
Source = Literal["execute", "fallback", "escalate", "expert", "repair", "round0_repair", "conflict_resolver"]
WriterPurpose = Literal["takeover", "repair", "repair_seat"]
ReviewPurpose = Literal["review", "milestone_reviewer"]


class WaiverBinding(TypedDict):
    run_id: str
    node_id: str
    candidate_sha: str
    round: int
    purpose: str


def waiver_matches(binding: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    return (type(binding.get("round")) is int and binding["round"] >= 0
            and type(current.get("round")) is int and binding["round"] == current["round"]
            and all(isinstance(binding.get(k), str) and binding[k] and binding[k] == current.get(k)
                    for k in ("run_id", "node_id", "candidate_sha", "purpose")))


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
    return model_catalog.canonical_model_key(provider, model, models=models).lower()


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


def blocked_reviewers(
    policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger, *, scope: Scope, target_id: str,
) -> set[str]:
    """Models that may not review this task or milestone, whatever seat they hold."""
    if not snapshot.active or policy == "relaxed":
        return set()
    if policy == "strict":
        return ledger.writers(scope, target_id)
    last = ledger.last_integrated_writer(target_id) if scope == "milestone" else None
    return {last} if last else set()


def evaluate_reviewer(
    policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger, *,
    scope: Scope, target_id: str, candidate_key: str, purpose: ReviewPurpose,
) -> Verdict:
    if is_human_gate_role(purpose) or (policy == "default" and purpose != "milestone_reviewer"):
        return Verdict(True)
    blocked = blocked_reviewers(policy, snapshot, ledger, scope=scope, target_id=target_id)
    if candidate_key not in blocked:
        return Verdict(True)
    return Verdict(False, EVENT_PREFIX + "self_review", "请改由其他模型评审该写入。",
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
    return Verdict(False, EVENT_PREFIX + "prior_reviewer", "该模型已参与评审，请换用其他执行模型。",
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
    blocked = blocked_reviewers(policy, snapshot, ledger, scope=scope, target_id=target_id)

    def allowed(provider: str, model: str) -> bool:
        # What a Claude short name starts depends on the installed tool, so it may be any model of its line.
        name = model_catalog.split_spec(model)[1].lower()
        if (purpose in ("review", "milestone_reviewer") and name in model_catalog.CLAUDE_MODEL_ALIASES
                and any(key.startswith(f"claude-{name}-") for key in blocked)):
            return False
        return _evaluate(policy, snapshot, ledger, scope=scope, target_id=target_id,
                         candidate_key=identity_key(provider, model, models=models), purpose=purpose).allowed

    return allowed


def launch_activation(cfg: "BatonConfig", specs: Mapping[str, str], ready: Sequence[str],
                      models: Models, subscription_only: bool) -> ActivationSnapshot:
    lineup = {}
    overrides = dict(specs)
    for name in specs:
        role, _ = cfg.resolve_role(name, overrides)
        lineup[name] = [(role.provider, role.model), *((f.provider, f.model) for f in role.fallback)]
    providers = {name: {"ready": name in ready, **({"billing_kind": p.billing_kind} if p.billing_kind else {})}
                 for name, p in cfg.providers.items()}
    return compute_activation(lineup, models=models, providers_cfg=providers, subscription_only=subscription_only)


EXCLUDED_REASONS = {
    "host_native": ("runs in the host chat", "在宿主对话中执行"),
    "provider_not_ready": ("not ready at launch (not installed, not signed in or missing its key)",
                           "发车时未就绪，可能没有安装、没有登录或缺少密钥"),
    "unverified_identity": ("not found in the model catalog at launch (open Studio to refresh it; some providers are "
                            "never listed)", "发车时在型号目录里没有查到。打开 Studio 可更新目录，有些渠道不收录"),
    "blocked_by_subscription_lock": ("excluded by the subscription-only lock", "被「仅用已确认套餐」排除"),
}


def excluded_specs(snapshot: ActivationSnapshot, lang: int) -> list[tuple[str, list[str]]]:
    """Models left out of the activation check, grouped under the reason in English (0) or Chinese (1)."""
    grouped: dict[str, list[str]] = {}
    for spec, reason in snapshot.excluded.items():
        grouped.setdefault(EXCLUDED_REASONS.get(reason, (reason, reason))[lang], []).append(spec)
    return list(grouped.items())


def inactive_notice(policy: str, snapshot: ActivationSnapshot) -> str:
    """Tell the launching terminal or host why a chosen policy has no effect; empty when it has."""
    if policy == "relaxed" or snapshot.active:
        return ""
    return (f"The '{policy}' review separation policy is not enforced in this run. It needs two different ready "
            f"review models and a ready executor; found reviewers: {', '.join(sorted(snapshot.review_models)) or 'none'}."
            + "".join(f" Not counted, {reason}: {', '.join(specs)}." for reason, specs in excluded_specs(snapshot, 0)))


def _key(spec: str | None, models: Models) -> str:
    if not spec:
        return ""
    provider, sep, model = spec.partition(":")
    return identity_key(provider if sep else "", model if sep else spec, models=models)


def trace_upstream_writers(graph: WorkflowGraph, node_id: str) -> list[str]:
    """沿正向数据流回溯，穿过中间审核，保留专家升档路径。"""
    parents: dict[str, list[str]] = {}
    for edge in graph.edges:
        if edge.source_handle != "escalate" and (edge.max_loops is not None or edge.target_handle == "fix"
                                                 or edge.source_handle in ("fail", "minor_fix", "retry")):
            continue
        parents.setdefault(edge.target, []).append(edge.source)
    types = {node.id: node.type for node in graph.nodes}
    seen, pending, writers = set(), [node_id], []
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        if types.get(current) == "worker_node":
            writers.append(current)
        if types.get(current) in ("reviewer_node", "gate_node", "merge_node", "router_node", "worker_node"):
            pending.extend(parents.get(current, ()))
    return sorted(writers)


def build_graph_validate_payload(graph: WorkflowGraph | None, policy: str, specs: Mapping[str, str],
                                 models: Models) -> dict[str, Any]:
    nodes = []
    evaluated = False
    if graph:
        keys = {}
        for n in graph.nodes:
            model, provider = n.config.get("model"), n.config.get("provider")
            if isinstance(model, str) and model and isinstance(provider, str):
                keys[n.id] = identity_key(provider, model, models=models)
            else:
                keys[n.id] = _key(specs.get(n.role) if isinstance(n.role, str) else None, models)
        evaluated = any(
            n.type in ("worker_node", "reviewer_node") and not is_human_gate_role(n.role or "")
            for n in graph.nodes
        ) or any(bool(k) for k in keys.values())
        for node in graph.nodes:
            if node.type != "reviewer_node" or is_human_gate_role(node.role or ""):
                continue
            writers = trace_upstream_writers(graph, node.id)
            if policy == "relaxed" or (policy == "default" and node.role != "milestone_reviewer"):
                status = "unrestricted"
            elif not writers or not keys[node.id] or not all(keys[w] for w in writers):
                status = "unknown"
            else:
                status = "conflict" if any(keys[w] == keys[node.id] for w in writers) else "ok"
            nodes.append(dict(node_id=node.id, upstream_writers=writers, status=status))
    return dict(policy=policy, evaluated=evaluated, nodes=nodes)


def build_preview_payload(
    policy: str, snapshot: ActivationSnapshot, changes: dict[str, Any], specs: Mapping[str, str],
    tasks: list[dict], milestones: list[dict], events: list[dict], models: Models,
) -> dict[str, Any]:
    """changes 可为单次 PUT 内容或按节点 ID 索引的局部修改。仅本节点冲突禁选。"""
    from . import diagnosis
    from .run_queries import event_payload

    rows = {row["id"]: (kind, row) for kind, group in (("task", tasks), ("milestone", milestones))
            for row in group}
    if "target_id" in changes and isinstance(changes["target_id"], str):
        target = changes["target_id"]
        kind = changes.get("node_kind")
        if not isinstance(kind, str) or kind not in diagnosis.NODE_MODEL_FIELDS:
            raise ValueError("Invalid node_kind")
        if target not in rows or rows[target][0] != kind:
            raise LookupError(f"Unknown {kind} {target!r}")
        changes = {target: {k: v for k, v in changes.items() if k not in ("node_kind", "target_id")}}
    for target, patch in changes.items():
        if target not in rows or not isinstance(patch, dict) or any(
            k not in diagnosis.NODE_MODEL_FIELDS[rows[target][0]] or (v is not None and not isinstance(v, str))
            for k, v in patch.items()
        ):
            raise ValueError("Invalid node model changes")

    ledger = WriterLedger()
    assignments = []
    local_writers: dict[str, set[str]] = {}
    for target, (kind, row) in rows.items():
        choice = {**asdict(diagnosis.node_models(events, kind, target)), **changes.get(target, {})}
        task = kind == "task"
        writer = _key((choice["execute_model"] or specs.get(row["current_role"])) if task
                      else choice["fix_model"], models)
        review = _key(choice["review_model"] or specs.get(row["reviewer_role"] if task else "milestone_reviewer"),
                      models)
        if task and writer:
            ledger.records.append(WriterRecord("milestone", row["milestone_id"], writer, "execute", False))
        local_writers[target] = {writer} if writer else set()
        assignments.append(Assignment(target, kind, target, review, "review" if task else "milestone_reviewer",
                                      writer or None))
    for event in events:
        if event["kind"] == "candidate_writer_recorded":
            data = event_payload(event)
            scope, target, key = data.get("scope"), data.get("target_id"), data.get("model_key")
            if scope in ("task", "milestone") and isinstance(target, str) and isinstance(key, str) and key:
                ledger.records.append(WriterRecord(scope, target, key,
                                                   data.get("source", "execute"), data.get("integrated") is True))
                if scope == "task" and target in local_writers:
                    local_writers[target].add(key)
    conflicts = find_unsatisfiable(policy, snapshot, ledger, assignments)
    disabled: dict[str, dict[str, str]] = {}
    reviewers = {item.node_id: item.candidate_key for item in assignments}
    for item in assignments:
        for key in sorted(local_writers[item.node_id]):
            for reason in find_unsatisfiable(policy, snapshot, ledger, [replace(item, candidate_key=key)]):
                disabled.setdefault(item.node_id, {})[key] = reason.detail
    conflicts = [replace(c, kind="self_review") if reviewers[c.node_id] in disabled.get(c.node_id, {}) else c
                 for c in conflicts]
    return dict(policy=policy, active=snapshot.active, conflicts=[asdict(c) for c in conflicts],
                alternatives={c.node_id: c.suggestions for c in conflicts}, disabled_reasons=disabled)


WRITER_EVENT = "candidate_writer_recorded"
REVIEWER_EVENT = "candidate_reviewer_recorded"
OPTIONS = ["reassign_reviewer", "waive_once", "redo", "abort"]


def decision_choices(
    store: "StateStore", decision: Mapping[str, Any], opening: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    """What a person can answer to a decision without an eligible model, and the models that may not review its node.

    A new reviewer helps when a review is blocked: a pending one, or one the plan check foresaw and named the
    model for. It does not help when every model that could write has already reviewed the code.
    """
    options, foreseen = list(opening.get("options", OPTIONS)), opening.get("model")
    if not foreseen and opening.get("purpose") != "review_retry":
        return [option for option in options if option != "reassign_reviewer"], []
    task_id = decision["task_id"]
    policy, snapshot = store.load_review_separation_snapshot(decision["run_id"])
    blocked = blocked_reviewers(policy, snapshot, store.writer_ledger(decision["run_id"]),
                                scope="task" if task_id else "milestone", target_id=task_id or decision["milestone_id"])
    return options, sorted(blocked.union(foreseen.split(", ") if foreseen else ()))


def _subscription_only(store: "StateStore", run_id: str, cfg: "BatonConfig") -> bool:
    from .run_queries import event_payload

    launch = next((event_payload(event) for event in reversed(store.get_events(run_id, limit=-1))
                   if event["kind"] == "guided_launch_selection"), {})
    return bool(launch.get("subscription_only", cfg.policies.subscription_only))


def _review_refusal(spec: str, provider: "ProviderConfig", subscription_only: bool) -> str | None:
    """Why the engine would never send a review to this model, by the checks it makes before each call."""
    from .cli_runner import review_template_error
    from .dispatch_policy import is_confirmed_subscription_provider
    from .panel_isolation import panel_read_only_provider, read_only_cli_flags

    if subscription_only and not is_confirmed_subscription_provider(provider.name, vars(provider)):
        return f"{spec} is billed by use, and this run only uses confirmed subscriptions."
    if provider.type != "http" and provider.command:
        provider = panel_read_only_provider(provider, read_only_cli_flags(provider.command[0]))
    error = review_template_error(provider, spec.partition(":")[2], workdir=Path(), prompt="",
                                  prompt_file=Path(), output_file=Path())
    return f"{spec} cannot review: {error}." if error else None


def option_spec(option: "SceneTargetOption") -> str:
    return f"{option['provider']}:{option['model']}" + (f"@{option['default_effort']}" if option["efforts"] else "")


def review_options(
    store: "StateStore", run_id: str, cfg: "BatonConfig", offered: Sequence["SceneTargetOption"],
) -> list["SceneTargetOption"]:
    """The offered models that a review of this run can go to."""
    locked = _subscription_only(store, run_id, cfg)
    return [option for option in offered
            if not _review_refusal(option_spec(option), cfg.providers[option["provider"]], locked)]


def check_new_reviewer(
    store: "StateStore", run_id: str, spec: object, cfg: "BatonConfig", readiness: "ReadinessSnapshot",
) -> str:
    """Accept a reviewer this computer offers now and the engine would really call; raise ValueError otherwise."""
    from . import diagnosis, scene_mode

    spec = diagnosis.validate_node_model(spec, cfg, needs_worktree_edits=False)
    provider = cfg.providers[spec.partition(":")[0]]
    diagnosis.validate_offered_model(spec, scene_mode.target_options(readiness), provider)
    if refusal := _review_refusal(spec, provider, _subscription_only(store, run_id, cfg)):
        raise ValueError(refusal)
    return spec


def replay(events: Iterable[tuple[str, dict[str, Any]]]) -> WriterLedger:
    ledger = WriterLedger()
    reviewed_sha: dict[str, str] = {}
    for kind, data in events:
        scope, target, key = data["scope"], data["target_id"], data["model_key"]
        if kind == WRITER_EVENT:
            ledger.records.append(WriterRecord(scope, target, key, data["source"], data["integrated"]))
        elif kind == REVIEWER_EVENT:
            if scope == "task" and data.get("candidate_sha") != reviewed_sha.get(target):
                ledger.reviewers.pop((scope, target), None)
                reviewed_sha[target] = data["candidate_sha"]
            ledger.reviewers.setdefault((scope, target), set()).add(key)
    return ledger


@dataclass
class DispatchGuard:
    scope: Scope
    target_id: str
    purpose: ReviewPurpose | WriterPurpose
    predicate: Callable[[str, str], bool]
    source: Source | None = None
    enforced: bool = False
    blocked: bool = False
    allow_same_model_once: bool = False
    blocked_models: set[str] = field(default_factory=set)

    def __call__(self, provider: str, model: str) -> bool:
        allowed = (self.allow_same_model_once and self.source is None) or self.predicate(provider, model)
        self.blocked |= not allowed
        return allowed


def dispatch_guard(policy: str, snapshot: ActivationSnapshot, ledger: WriterLedger,
                   task_id: str | None, milestone_id: str, source: Source | None) -> DispatchGuard:
    scope: Scope = "task" if task_id else "milestone"
    target = task_id or milestone_id
    purpose: ReviewPurpose | WriterPurpose
    if source is None:
        purpose = "review" if task_id else "milestone_reviewer"
    elif source == "execute":
        # 首次执行不属于接管。
        purpose = "takeover"
        ledger = WriterLedger(ledger.records)
    else:
        purpose = ("repair" if source == "repair" else "takeover") if task_id else "repair_seat"
    return DispatchGuard(scope, target, purpose, make_candidate_predicate(
        policy, snapshot, ledger, scope=scope, target_id=target, purpose=purpose), source, snapshot.active and policy != "relaxed",
        blocked_models=blocked_reviewers(policy, snapshot, ledger, scope=scope, target_id=target) if source is None else set())


def projected_reviews(plan: "PlanDAG", cfg: "BatonConfig", overrides: dict[str, str], events: list[dict],
                      ledger: WriterLedger, policy: str, snapshot: ActivationSnapshot,
                      scenes: "SceneTable | None") -> Iterable[tuple[str, list[tuple[str, str]], DispatchGuard]]:
    """首次派发前模拟计划中的写入，派发时重新检查。"""
    from . import diagnosis, scene_mode
    projected = WriterLedger(list(ledger.records), ledger.reviewers)
    for milestone in plan.milestones:
        for node in (*milestone.tasks, milestone):
            task = node is not milestone
            scope: Scope = "task" if task else "milestone"
            choice = diagnosis.node_models(events, scope, node.id)
            scene = None
            if task:
                role = node.assignee_role
                if scenes:
                    scene_id = scene_mode.scene_for(node.domain or "backend", role)
                    scene = scenes.get(scene_id) if scene_id else None
                preferred = scene["execute"] if scene else ()
                spec = choice.execute_model or (node.assigned_model if node.pinned else None)
                if not spec:
                    spec = next((s for s in preferred if s.partition(":")[0] in cfg.providers), None)
                if role in cfg.roles:
                    writer, provider = cfg.resolve_role(role, model_overrides={role: spec} if spec else overrides)
                    if provider:
                        key = identity_key(provider.name, writer.model, models=model_catalog.BUNDLED_MODELS)
                        projected.records.extend((WriterRecord("task", node.id, key, "execute", False),
                                                  WriterRecord("milestone", milestone.id, key, "execute", True)))
            role = node.reviewer_role
            if role not in cfg.roles or is_human_gate_role(role):
                continue
            spec = choice.review_model
            reviewer, provider = cfg.resolve_role(role, model_overrides={role: spec} if spec else overrides)
            if provider:
                seats = [(provider.name, reviewer.model)]
                seats.extend((f.provider, f.model) for f in reviewer.fallback if f.provider in cfg.providers)
                if scene and not spec:
                    for seat in scene["review"]:
                        name, _, model = seat.partition(":")
                        if name in cfg.providers:
                            seats.append((name, model))
                guard = dispatch_guard(policy, snapshot, projected, node.id if task else None, milestone.id, None)
                yield role, seats, guard


def repair_source(plan: dict[str, Any]) -> Source:
    if plan["candidate_target"] != plan["planned_target"]:
        return "fallback"
    if plan["reason"] in ("regression", "major_rework", "repeated_rejection"):
        origin = plan.get("original_target")
        if origin and origin["role"] != plan["candidate_target"]["role"]:
            return "expert"
        return "escalate"
    return "repair"

"""派发候选的费用锁与外部筛选规则。"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

SUBSCRIPTION_PROVIDERS = frozenset({
    "claude_sub", "codex_sub", "agy_sub", "gemini_sub", "opencode_cli", "dsh_opencode",
})
METERED_PROVIDERS = frozenset({"dsh_deepseek"})  # 另含所有 *_http 渠道

Candidate = tuple[str, str]
CandidatePredicate = Callable[[str, str], bool]
ProvidersConfig = Mapping[str, Mapping[str, Any]]


def is_confirmed_subscription_provider(
    provider_name: str, provider_cfg: Mapping[str, Any] | Any | None = None,
) -> bool:
    """显式计费类型优先，未知渠道默认按量处理。"""
    if provider_cfg is None:
        kind = None
    elif isinstance(provider_cfg, Mapping):
        kind = provider_cfg.get("billing_kind")
    else:
        kind = getattr(provider_cfg, "billing_kind", None)
    if kind in ("subscription", "metered"):
        return kind == "subscription"
    if provider_name.endswith("_http") or provider_name in METERED_PROVIDERS:
        return False
    return provider_name in SUBSCRIPTION_PROVIDERS


def subscription_only_predicate(providers_cfg: ProvidersConfig) -> CandidatePredicate:
    def allowed(provider: str, model: str) -> bool:
        return is_confirmed_subscription_provider(provider, providers_cfg.get(provider))

    return allowed


class _FilteredCandidates(list[Candidate]):
    """按输入下标记录拦截原因，避免日志重跑外部谓词。"""

    def __init__(self) -> None:
        super().__init__()
        self.blocked: dict[int, str] = {}


def filter_dispatch_candidates(
    candidates: Sequence[Candidate], *, subscription_only: bool, providers_cfg: ProvidersConfig,
    candidate_predicate: CandidatePredicate | None = None,
) -> list[Candidate]:
    """按原顺序筛选。外部谓词异常时拒绝该候选，继续检查后续候选。"""
    allowed = subscription_only_predicate(providers_cfg)
    kept = _FilteredCandidates()
    for index, candidate in enumerate(candidates):
        if subscription_only and not allowed(*candidate):
            kept.blocked[index] = "blocked_by_subscription_lock"
            continue
        if candidate_predicate is not None:
            try:
                accepted = bool(candidate_predicate(*candidate))
            except Exception:
                accepted = False
            if not accepted:
                kept.blocked[index] = "blocked_by_predicate"
                continue
        kept.append(candidate)
    return kept


def describe_filtered(
    candidates: Sequence[Candidate], kept: Sequence[Candidate],
) -> dict[str, list[str]]:
    """传入原始过滤结果可准确归因。普通列表按默认套餐名称规则推断。"""
    report: dict[str, list[str]] = {
        "kept": [], "blocked_by_subscription_lock": [], "blocked_by_predicate": [],
    }
    remaining = Counter(kept)
    for index, candidate in enumerate(candidates):
        provider, model = candidate
        if isinstance(kept, _FilteredCandidates):
            reason = kept.blocked.get(index, "kept")
        elif remaining[candidate]:
            remaining[candidate] -= 1
            reason = "kept"
        elif is_confirmed_subscription_provider(provider):
            reason = "blocked_by_predicate"
        else:
            reason = "blocked_by_subscription_lock"
        report[reason].append(f"{provider}:{model}")
    return report
